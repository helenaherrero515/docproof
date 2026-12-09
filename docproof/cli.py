"""Command line entry point: scan | fix | report | pr | eval | label."""

import argparse
import asyncio
import json
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

from docproof import __version__, sandbox
from docproof.agent.gemini import API_KEY_ENV, JUDGE_MODEL, REPAIR_MODEL, requests_per_minute
from docproof.extract import facts, shell
from docproof.ingest import ingest_path
from docproof.retrieve.sources import anthropic_models, aws
from docproof.sandbox import levels, matrix, runner
from docproof.triage import classify as model_triage
from docproof.triage import model_ids, rules
from docproof.verify import shape

COMMANDS = {
    "scan": "Extract every snippet from a docs source, run it and triage the failures.",
    "fix": "Repair confirmed doc bugs and verify each fix by running it again.",
    "report": "Write the JSON report and its Markdown summary for a scan or a fix run.",
    "pr": "Commit verified fixes to a branch and, once a person approves, open a PR in a fork.",
    "eval": "Compute every metric with its interval, run the ablation arms and update the "
    "README table.",
    "label": "Hand-label sampled failures to build the triage answer key.",
}
PASSED = {"accepted_by_cli", "exit_zero_no_network"}
PROSE_LINES = 40  # lines of the page before a snippet that the repair agent is shown
V2_IMAGE = "docproof-sandbox-v2"  # docker/sandbox-v2.Dockerfile, for awscli==2.x targets
V2_WORKERS = 4  # emulators in parallel; each is a container and a network of its own


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docproof",
        description="Find broken code in docs, fix it, and prove each fix by running it.",
    )
    parser.add_argument("--version", action="version", version=f"docproof {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, summary in COMMANDS.items():
        sub = subparsers.add_parser(name, help=summary, description=summary)
        if name == "scan":
            _add_scan_arguments(sub)
        elif name == "fix":
            _add_fix_arguments(sub)
        elif name == "report":
            _add_report_arguments(sub)
        elif name == "pr":
            _add_pr_arguments(sub)
        elif name == "label":
            _add_label_arguments(sub)
        elif name == "eval":
            _add_eval_arguments(sub)
    return parser


def _add_scan_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("path", type=Path, help="docs directory or a single file")
    sub.add_argument(
        "--target", required=True, help="tool version the docs must work with, e.g. awscli==1.46.3"
    )
    sub.add_argument("--out", type=Path, default=Path("scan.jsonl"), help="records, one per line")
    sub.add_argument(
        "--also-target",
        action="append",
        default=[],
        metavar="TARGET",
        help="run every command that ran at V1 again under this tool version too, and flag "
        "the commands only some versions accept (repeatable, e.g. awscli==2.43.2)",
    )
    sub.add_argument(
        "--sample-from",
        type=Path,
        help="run only the commands listed in this JSONL file (rows with file and idx, or id)",
    )
    sub.add_argument("--limit", type=int, help="run a random sample of this many commands")
    sub.add_argument("--seed", type=int, default=7, help="seed for --limit (default 7)")
    sub.add_argument("--workers", type=int, default=8, help="containers in parallel (default 8)")
    _add_sandbox_arguments(sub)
    sub.add_argument(
        "--timeout", type=float, default=runner.SandboxConfig.timeout_seconds, help="per run"
    )
    _add_models_arguments(sub)
    sub.add_argument(
        "--model-triage",
        action="store_true",
        help="send the failures the rules leave undecided to SIE (needs SIE_API_KEY)",
    )
    sub.add_argument(
        "--fixtures",
        action="store_true",
        help="before a command runs, write the files it reads with file:// into /work, "
        "when its page shows them (FR-3)",
    )


def _add_sandbox_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--image",
        help=f"sandbox image (default: {runner.SandboxConfig.image}, "
        f"or {V2_IMAGE} for an awscli==2.x target)",
    )
    sub.add_argument(
        "--level",
        choices=("V1", "V2"),
        default="V1",
        help="how far to check: V1 stops at the tool's own parser with networking off, "
        "V2 also runs what passed against the Moto emulator (default V1)",
    )


def _add_models_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--models",
        type=Path,
        help="botocore data directory with the service models "
        "(default: .docproof/models/<target>, copied out of the sandbox image on first use)",
    )
    sub.add_argument("--no-models", action="store_true", help="skip the service model checks")


def _add_fix_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("scan", type=Path, help="records written by `docproof scan`")
    sub.add_argument("--out", type=Path, default=Path("fixes.jsonl"), help="records, one per line")
    sub.add_argument("--id", action="append", default=[], help="repair only this snippet id")
    sub.add_argument("--docs", type=Path, help="the scanned docs, to show the agent the prose")
    sub.add_argument("--policy", type=Path, default=Path("policy.yaml"), help="the policy file")
    sub.add_argument("--model", default=REPAIR_MODEL, help="the Gemini model that repairs")
    sub.add_argument("--max-attempts", type=int, default=3, help="proposals per snippet")
    _add_sandbox_arguments(sub)
    _add_models_arguments(sub)


def _add_report_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("records", type=Path, help="records written by `docproof scan` or `fix`")
    sub.add_argument("--out-dir", type=Path, default=Path("report"), help="where to write")
    sub.add_argument(
        "--audit",
        type=Path,
        default=Path("audit/actions.jsonl"),
        help="the audit log to summarize, when it exists (default audit/actions.jsonl)",
    )


def _add_pr_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("records", type=Path, help="records written by `docproof fix`")
    sub.add_argument("--clone", type=Path, required=True, help="working copy of the fork")
    sub.add_argument("--fork", required=True, help="the fork on GitHub, as owner/name")
    sub.add_argument("--branch", required=True, help="the new branch that takes the fixes")
    sub.add_argument("--docs-root", default="", help="the scanned directory, inside the clone")
    sub.add_argument("--remote", default="origin", help="the clone's remote for the fork")
    sub.add_argument("--base", help="the fork's branch the PR targets (default: its default)")
    sub.add_argument("--approver", help="who is answering; asked for when not given")
    sub.add_argument("--policy", type=Path, default=Path("policy.yaml"), help="the policy file")
    sub.add_argument("--out", type=Path, help="records, one per line (default: in place)")


def _add_label_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("scan", type=Path, help="records written by `docproof scan`")
    sub.add_argument("--out", type=Path, default=Path("labels.csv"), help="the label file")
    sub.add_argument("--size", type=int, default=100, help="failures to sample (default 100)")
    sub.add_argument("--seed", type=int, default=7, help="seed for the sample (default 7)")


def _add_eval_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("records", type=Path, help="records written by `docproof scan` or `fix`")
    sub.add_argument("--labels", type=Path, help="hand labels from `docproof label`")
    sub.add_argument("--reviews", type=Path, help="review CSV: id,kind,agree,note")
    sub.add_argument(
        "--pairs",
        type=Path,
        help="branch-drift pairs from `python -m docproof.eval.backtest`; their broken "
        "sides join the ablation, and maintainer agreement is scored on them",
    )
    sub.add_argument(
        "--arms",
        default="",
        help="ablation arms to run, comma separated (A0,A1,A2). Each one calls the Gemini "
        "API and A2 also SIE; without this nothing is spent",
    )
    sub.add_argument("--limit", type=int, help="failures per arm, drawn with --seed")
    sub.add_argument("--seed", type=int, default=7, help="seed for --limit (default 7)")
    sub.add_argument(
        "--arms-from",
        type=Path,
        help="results.json of an earlier `docproof eval`: its arms are shown beside any "
        "arm run now, which replaces the earlier one of the same name",
    )
    sub.add_argument("--docs", type=Path, help="the scanned docs, to show the agent the prose")
    sub.add_argument(
        "--trees",
        type=Path,
        default=Path(".docproof/eval/trees"),
        help="the exported trees of the backtest, for the prose of a pair",
    )
    sub.add_argument("--out-dir", type=Path, default=Path("eval"), help="where results go")
    sub.add_argument(
        "--readme",
        type=Path,
        help="replace the table between the `docproof eval` markers in this file",
    )
    sub.add_argument("--policy", type=Path, default=Path("policy.yaml"), help="the policy file")
    sub.add_argument("--model", default=REPAIR_MODEL, help="the Gemini model that repairs")
    sub.add_argument("--max-attempts", type=int, default=3, help="proposals per snippet")
    sub.add_argument("--concurrency", type=int, default=4, help="sessions at once per arm")
    sub.add_argument(
        "--judge-model",
        default=JUDGE_MODEL,
        help="the Gemini model that judges a backtest fix the canonical test did not match",
    )
    sub.add_argument(
        "--no-judge",
        action="store_true",
        help="score the backtest with the canonical and request tests only",
    )
    sub.add_argument("--image", help="sandbox image (default: by target)")
    _add_models_arguments(sub)


def _wanted_ids(path: Path) -> set[str]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return {row.get("id") or f"{row['file']}#{row['idx']}" for row in rows}


def _select(commands: list[dict], args: argparse.Namespace) -> list[dict]:
    if args.sample_from:
        wanted = _wanted_ids(args.sample_from)
        missing = wanted - {record["id"] for record in commands}
        if missing:
            raise SystemExit(f"docproof scan: {len(missing)} sampled ids not found in {args.path}")
        commands = [record for record in commands if record["id"] in wanted]
    if args.limit is not None and args.limit < len(commands):
        commands = random.Random(args.seed).sample(commands, args.limit)
    return commands


def load_env(path: Path = Path(".env")) -> None:
    """Read KEY=VALUE lines of a .env file into the environment. A variable that is already
    set wins, and a missing file is fine."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, equals, value = line.strip().partition("=")
        if equals and name and not name.startswith("#") and value.strip():
            os.environ.setdefault(name.strip(), value.strip().strip("'\""))


def _image(args: argparse.Namespace, target: str) -> str:
    """The sandbox image for a target: `--image` when given, else the one that carries
    that major version of the AWS CLI."""
    if args.image:
        return args.image
    return V2_IMAGE if target.startswith("awscli==2.") else runner.SandboxConfig.image


def _read_records(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _write_records(path: Path, records: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _has_pdf(path: Path) -> bool:
    if path.is_file():
        return path.suffix.lower() == ".pdf"
    return any(found.suffix.lower() == ".pdf" for found in path.rglob("*.[pP][dD][fF]"))


def _service_models(args: argparse.Namespace, target: str) -> aws.ServiceModels | None:
    """The service models for the target, or None (with a note) when there are none."""
    if args.no_models:
        return None
    try:
        image = _image(args, target)
        data_dir = args.models or aws.export_models(image, aws.default_cache(target))
    except (aws.ExportError, OSError) as error:
        print(f"docproof: no service models, their checks are skipped ({error})", file=sys.stderr)
        return None
    models = aws.ServiceModels(data_dir)
    if not models.services():
        print(f"docproof: no service models in {data_dir}, their checks are skipped",
              file=sys.stderr)  # fmt: skip
        return None
    return models


def _check_shapes(records: list[dict], models: aws.ServiceModels) -> int:
    """Compare each command's documented JSON output with its operation's output shape and
    write the `shape` section. Returns how many outputs were compared."""
    outputs = {record["id"]: record for record in records if record["kind"] == "output"}
    compared = 0
    for record in records:
        output = outputs.get((record.get("facts") or {}).get("output_id"))
        if record["kind"] != "command" or output is None:
            continue
        command = shell.parse(record["code"])
        if command.skip or not command.argv or shape.output_is_reshaped(command.argv):
            continue
        found = aws.inspect_command(models, command.argv)
        documented = facts.output_json(output["code"])
        if found["status"] != "ok" or not isinstance(documented, dict):
            continue
        operation = models.operation(found["service"], found["operation"])
        record["shape"] = {"unknown_keys": shape.unknown_keys(documented, operation.output)}
        compared += 1
    return compared


def _check_model_ids(records: list[dict]) -> str:
    """FR-13: write `facts.model_ids` on every Python snippet that passes a Claude model id
    to the Anthropic SDK, whether it ran or only parsed, and triage a retired one as a doc
    bug. The replacement is a proposal: no `fix` is written. The Models API is read only
    when `ANTHROPIC_API_KEY` is in the environment and some snippet names an id. Returns
    the line for the scan summary, or "" when no snippet names one."""
    python = [
        record
        for record in records
        if (record.get("language") or "").lower() in model_ids.PYTHON
        and model_ids.find(record.get("code") or "")
    ]
    if not python:
        return ""
    lookup, source = anthropic_models.from_env()
    found = retired = flagged = 0
    for record in python:
        entries = model_ids.check(record, lookup)
        record.setdefault("facts", {})["model_ids"] = entries
        found += len(entries)
        retired += sum(1 for entry in entries if entry["status"] == "retired")
        triage = model_ids.classify(entries)
        if triage and "triage" not in record:
            record["triage"] = triage
            flagged += 1
    where = "the Models API" if source == "models_api" else "the pinned table"
    return (
        f"Claude model ids: {found} in {len(python)} Python snippets, checked against {where}; "
        f"{retired} retired, {flagged} snippets triaged doc_bug ({model_ids.RULE}), "
        "replacements proposed, not verified"
    )


def _triage_with_models(undecided: list[dict]) -> None:
    """Model triage through SIE for the failures no rule settled. Stops at the first error:
    an unavailable model is never read as a class."""
    from docproof.sie import SIE, SIEError

    client = SIE()
    for done, record in enumerate(undecided):
        try:
            record["triage"] = model_triage.classify(record, client)
        except (SIEError, ValueError) as error:
            left = len(undecided) - done
            print(f"docproof scan: model triage stopped, {left} left undecided ({error})",
                  file=sys.stderr)  # fmt: skip
            return


def _summary(selected: list[dict]) -> str:
    outcomes = Counter(record["run"]["outcome"] for record in selected)
    lines = ["outcomes:"] + [f"  {name:<28}{count:>6}" for name, count in outcomes.most_common()]
    failed = [
        r
        for r in selected
        if r["run"]["outcome"] not in PASSED and not r["run"]["outcome"].startswith("skipped_")
    ]
    classes = Counter(r["triage"]["class"] if "triage" in r else "undecided" for r in failed)
    lines.append(f"triage of the {len(failed)} that ran and did not pass:")
    lines += [f"  {name:<28}{count:>6}" for name, count in classes.most_common()]
    routes = Counter(model_triage.route(r["triage"]) for r in failed if "triage" in r)
    lines.append(
        f"next step: {routes['repair']} to repair, {routes['human']} to a person, "
        f"{routes['report']} reported as not a doc bug, {classes['undecided']} undecided"
    )
    return "\n".join(lines)


def _matrix_summary(ran: list[dict], targets: list[str], elapsed: float) -> str:
    flagged = [record for record in ran if record.get("version_only")]
    lines = [
        f"version matrix: ran {len(ran)} commands again at V1 under {', '.join(targets)} "
        f"in {elapsed:.0f}s; {len(flagged)} valid only for some versions"
    ]
    only = Counter(", ".join(record["version_only"]) for record in flagged)
    lines += [f"  valid only for {name:<28}{count:>6}" for name, count in only.most_common()]
    asked = sum(1 for record in flagged if record["target"] not in record["version_only"])
    if flagged:
        lines.append(f"{asked} of them fail under their own target and go to a person")
    return "\n".join(lines)


def _v2_summary(ran: list[dict]) -> str:
    outcomes = Counter(record["v2"]["outcome"] for record in ran)
    lines = [f"V2 outcomes of the {len(ran)} that passed V1:"]
    lines += [f"  {name:<28}{count:>6}" for name, count in outcomes.most_common()]
    unexplained = sum(
        1 for r in ran if r["v2"]["outcome"] != "executed" and rules.classify_v2(r) is None
    )
    lines.append(
        f"verified at V2: {outcomes['executed']}; the rest stay at V1, "
        f"{unexplained} of them for a reason no rule names"
    )
    return "\n".join(lines)


def _ingest(args: argparse.Namespace) -> list[dict] | None:
    """The inventory of `args.path`, or None (with the reason printed) when it cannot be
    read. A PDF goes through SIE, so a client is made only when there is one."""
    sie = None
    if _has_pdf(args.path):
        from docproof.sie import SIE

        load_env()
        sie = SIE()
    skipped: list[dict] = []
    try:
        records = ingest_path(args.path, sie, skipped=skipped)
    except (ValueError, OSError) as error:
        print(f"docproof scan: {error}", file=sys.stderr)
        return None
    for row in skipped:
        print(f"docproof scan: skipped {row['file']}: {row['reason']}", file=sys.stderr)
    return records


def _run_v2(
    selected: list[dict],
    config: runner.SandboxConfig,
    workers: int,
    files: sandbox.Fixtures | None = None,
) -> list[dict]:
    """Run what passed V1 against the emulator, write the `v2` sections and triage what
    the emulator could not run. Returns the records that ran."""
    passed = [record for record in selected if record["run"]["outcome"] in PASSED]
    done = 0

    def progress(_index: int, _result: object) -> None:
        nonlocal done
        done += 1
        if done % 50 == 0 or done == len(passed):
            print(f"  ran {done}/{len(passed)} at V2", file=sys.stderr)

    sandbox.run_v2(passed, config, max(1, min(workers, V2_WORKERS)), progress, files=files)
    for record in passed:
        triage = rules.classify_v2(record)
        if triage:
            # These records passed V1, so there is no V1 triage to overwrite.
            record["triage"] = triage
    return passed


def scan(args: argparse.Namespace) -> int:
    records = _ingest(args)
    if records is None:
        return 1
    for record in records:
        record["target"] = args.target
    facts.attach_outputs(records)
    commands = [record for record in records if record["kind"] == "command"]
    selected = _select(commands, args)
    sampled = len(selected) < len(commands)
    files = len({record["source"]["file"] for record in records})
    print(f"ingested {len(records)} blocks from {files} files, {len(commands)} of them commands")
    unsure = sum(1 for r in commands if (r.get("conversion") or {}).get("confidence") == "low")
    if unsure:
        print(f"{unsure} commands come from a low-confidence conversion and go to a person")

    config = runner.SandboxConfig(image=_image(args, args.target), timeout_seconds=args.timeout)
    if args.also_target and args.image:
        print("docproof scan: --image names one image, so it cannot be used with --also-target",
              file=sys.stderr)  # fmt: skip
        return 1
    matrix_configs = {
        target: runner.SandboxConfig(image=_image(args, target), timeout_seconds=args.timeout)
        for target in dict.fromkeys(args.also_target)
        if target != args.target
    }
    try:
        for ready in (config, *matrix_configs.values()):
            runner.check_ready(ready)
        if args.level == "V2":
            sandbox.moto.check_ready()
    except runner.SandboxError as error:
        print(f"docproof scan: {error}", file=sys.stderr)
        return 1

    done = 0

    def progress(_index: int, _result: object) -> None:
        nonlocal done
        done += 1
        if done % 50 == 0 or done == len(selected):
            print(f"  ran {done}/{len(selected)}", file=sys.stderr)

    files = None
    if args.fixtures:
        files = sandbox.fixtures.plan(records, sandbox.fixtures.reader(args.path))
        given = sum(1 for record in selected if record["id"] in files)
        print(f"fixtures: {given} of the {len(selected)} commands get files their page shows")
    started = time.monotonic()
    sandbox.run_v1(selected, config, args.workers, progress, files)
    elapsed = time.monotonic() - started
    models = _service_models(args, args.target)
    lookup = (lambda argv: aws.inspect_command(models, argv)) if models else None
    undecided = []
    for record in selected:
        triage = rules.classify(record, lookup)
        if triage:
            record["triage"] = triage
        elif not _passed_or_skipped(record):
            undecided.append(record)
    model_id_line = _check_model_ids(selected)
    if args.model_triage:
        load_env()
        _triage_with_models(undecided)
    compared = _check_shapes(records, models) if models else 0

    ran_matrix: list[dict] | None = None
    if matrix_configs:
        matrix_started = time.monotonic()
        try:
            ran_matrix = matrix.run_matrix(selected, matrix_configs, args.workers, files=files)
        except runner.SandboxError as error:
            print(f"docproof scan: the version matrix did not run ({error})", file=sys.stderr)
        matrix_elapsed = time.monotonic() - matrix_started

    ran_v2: list[dict] | None = None
    if args.level == "V2":
        v2_started = time.monotonic()
        try:
            ran_v2 = _run_v2(selected, config, args.workers, files)
        except runner.SandboxError as error:
            # The V1 results stand; nothing is claimed at V2.
            print(f"docproof scan: V2 did not run ({error})", file=sys.stderr)
        v2_elapsed = time.monotonic() - v2_started

    written = selected if sampled else records
    _write_records(args.out, written)

    per_command = elapsed / len(selected) if selected else 0.0
    print(
        f"ran {len(selected)} commands at {levels.LEVELS[1]} against {args.target} "
        f"in {elapsed:.0f}s ({per_command:.2f} s per command, {args.workers} workers)"
    )
    print(_summary(selected))
    if ran_matrix is not None:
        print(_matrix_summary(ran_matrix, list(matrix_configs), matrix_elapsed))
    if ran_v2 is not None:
        print(f"ran {len(ran_v2)} commands at V2 against the emulator in {v2_elapsed:.0f}s")
        print(_v2_summary(ran_v2))
    if models:
        drifted = sum(1 for r in records if (r.get("shape") or {}).get("unknown_keys"))
        print(
            f"documented outputs compared with the service model: {compared}, "
            f"{drifted} with keys the model does not have"
        )
    if model_id_line:
        print(model_id_line)
    print(f"wrote {len(written)} records to {args.out}")
    return 0


def _passed_or_skipped(record: dict) -> bool:
    outcome = record["run"]["outcome"]
    return outcome in PASSED or outcome.startswith("skipped_")


def _prose(docs: Path | None, record: dict) -> tuple[str, int]:
    """The lines of the page just before the snippet and the 1-based line they start at,
    or ("", 1) when the page is not at hand. For a converted document the page is its
    saved Markdown, which is what `source.line` counts in."""
    source = record.get("source") or {}
    if source.get("markdown"):
        page = Path(source["markdown"])
    elif docs is None or not source.get("file"):
        return "", 1
    else:
        page = docs / source["file"] if docs.is_dir() else docs
    try:
        lines = page.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "", 1
    end = max(int(source.get("line") or 1) - 1, 0)
    start = max(end - PROSE_LINES, 0)
    return "\n".join(lines[start:end]), start + 1


def _sandbox_runner(config: runner.SandboxConfig):
    """(code, level) -> a run section, for the repair agent's tools and the rerun.

    A V2 run gets an emulator of its own with no state, so it shows only what the
    command does alone."""

    def run(code: str, level: str) -> dict:
        record = {"kind": "command", "language": "bash", "code": code}
        if level == "V0":
            return {"level": "V0", "outcome": levels.v0(record)}
        if level == "V2":
            record["source"] = {"file": "fix", "line": 1}
            sandbox.run_v2([record], config, workers=1)
            return record["v2"]
        sandbox.run_v1([record], config, workers=1)
        return record["run"]

    return run


def _version_question(record: dict) -> str:
    """The question for a person when the version matrix found that the command passes
    only under other targets than its own, else ""."""
    only = record.get("version_only")
    if not isinstance(only, list) or not only or record.get("target") in only:
        return ""
    return f"valid only for {', '.join(map(str, only))}: which version does this page target?"


def _retired_model_proposal(record: dict) -> str:
    """For a snippet triaged by `retired_model_id` (FR-13): the replacements to propose to
    a person, else "". The replacement is known, and a Python snippet is checked only at V0,
    so no repair session could verify it: a person applies it."""
    if (record.get("triage") or {}).get("rule") != "retired_model_id":
        return ""
    found = (record.get("facts") or {}).get("model_ids") or []
    pairs = [
        f"{entry.get('id')} -> {entry.get('replacement') or 'no known replacement'}"
        for entry in found
        if isinstance(entry, dict) and entry.get("status") == "retired"
    ]
    return f"retired model id ({'; '.join(pairs) or 'see facts.model_ids'}): a person applies it"


def _person_question(record: dict) -> str:
    """Why a person decides this record instead of a repair session, else ""."""
    return _version_question(record) or _retired_model_proposal(record)


def _hand_over(record: dict, reason: str) -> None:
    """Send a snippet to a person without starting a repair session."""
    record["repair"] = {"status": "needs_human", "reason": reason, "attempts": 0, "cost": {}}


def _log_unsure(audit, record: dict, intent_p: float) -> None:
    """The audit line for a fix whose intent check came back under the threshold."""
    from docproof.verify.intent import INTENT_AT

    audit.write(
        tool="verify_intent",
        tool_input={"snippet_id": record["id"], "code": record["fix"]["code"]},
        decision="ask",
        reason=f"not sure the fix still does what the page says (intent_p {intent_p:.2f}, "
        f"under {INTENT_AT:.2f}): a person decides before any PR",
        rule="verify.intent",
        result="sent to a person",
    )


def fix(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from docproof.agent.audit import AuditError, AuditLog
    from docproof.agent.policy import Policy, PolicyError
    from docproof.agent.repair import repair
    from docproof.extract.screen import log_withheld, screen_record
    from docproof.retrieve import index as retrieval
    from docproof.retrieve import rerank
    from docproof.verify import intent
    from docproof.verify.rerun import guarded, rerun

    load_env()
    try:
        records = _read_records(args.scan)
    except (OSError, ValueError) as error:
        print(f"docproof fix: cannot read {args.scan} ({error})", file=sys.stderr)
        return 1
    wanted = set(args.id)
    missing = wanted - {record["id"] for record in records}
    if missing:
        print(f"docproof fix: not in {args.scan}: {', '.join(sorted(missing))}", file=sys.stderr)
        return 1
    # FR-12: a command that only another tool version accepts is a question for a person,
    # whatever triage said. It is never repaired.
    # FR-13: a retired model id has a known replacement that only a person can apply.
    versioned = [
        record
        for record in records
        if _person_question(record) and (not wanted or record["id"] in wanted)
    ]
    # Rule 1: only what triage sends to repair. Naming an id does not skip triage.
    chosen = [
        record
        for record in records
        if "triage" in record
        and model_triage.route(record["triage"]) == "repair"
        and (not wanted or record["id"] in wanted)
        and not _person_question(record)
    ]
    print(f"read {len(records)} records, {len(chosen)} triaged for repair")
    for record in versioned:
        _hand_over(record, _person_question(record))
        print(f"  {record['id']}: needs_human ({_person_question(record)})")
    if not chosen:
        if versioned:
            _write_records(args.out, records)
            print(f"{len(versioned)} handed to a person without a repair session; "
                  f"wrote {len(records)} records to {args.out}")  # fmt: skip
        return 0
    if not os.environ.get(API_KEY_ENV, "").strip():
        print(f"docproof fix: {API_KEY_ENV} is not set (see .env.example)", file=sys.stderr)
        return 1
    try:
        requests_per_minute()
    except ValueError as error:
        print(f"docproof fix: {error}", file=sys.stderr)
        return 1
    try:
        policy = Policy.load(args.policy)
    except PolicyError as error:
        print(f"docproof fix: {error}", file=sys.stderr)
        return 1  # no policy, no agent: every guard fails closed
    configs = {
        target: replace(policy.sandbox_config(), image=_image(args, target))
        for target in sorted({record["target"] for record in chosen})
    }
    try:
        for config in configs.values():
            runner.check_ready(config)
        if args.level == "V2":
            sandbox.moto.check_ready()
    except runner.SandboxError as error:
        print(f"docproof fix: {error}", file=sys.stderr)
        return 1
    verify_levels = ("V0", "V1", "V2") if args.level == "V2" else ("V0", "V1")
    sie = None
    if os.environ.get("SIE_API_KEY", "").strip():
        from docproof.sie import SIE

        sie = SIE()
    else:
        print(
            "docproof fix: SIE_API_KEY is not set, so the injection screen uses its rules "
            "only and no fix gets an intent check",
            file=sys.stderr,
        )
    audit = AuditLog(policy.audit_log)
    statuses: Counter = Counter(needs_human=len(versioned))
    indexes: dict = {}  # target -> the SIE index over its service models
    for record in chosen:
        conversion = record.get("conversion") or {}
        if conversion.get("confidence") == "low":
            flags = ", ".join(conversion.get("flags") or []) or "no reason recorded"
            _hand_over(record, f"the conversion of this block is low confidence ({flags})")
            statuses["needs_human"] += 1
            print(f"  {record['id']}: needs_human (low-confidence conversion)")
            continue
        prose, first_line = _prose(args.docs, record)
        screened = screen_record(record, prose, guard=sie, first_line=first_line)
        try:
            log_withheld(audit, record, screened)
        except AuditError as error:
            _hand_over(record, f"not repaired: the audit log could not be written ({error})")
            statuses["needs_human"] += 1
            print(f"  {record['id']}: needs_human (audit log)")
            continue
        if screened.code_flagged:
            rules_hit = ", ".join(sorted({w.rule for w in screened.withheld if w.where != "prose"}))
            _hand_over(record, f"the injection screen flagged the snippet itself ({rules_hit})")
            statuses["needs_human"] += 1
            print(f"  {record['id']}: needs_human (injection screen: {rules_hit})")
            continue
        config = configs[record["target"]]
        run = _sandbox_runner(config)
        models = _service_models(args, record["target"])
        argv = shell.parse(record["code"]).argv or ()
        service = aws.inspect_command(models, argv)["service"] if models else None
        if sie is not None and models is not None:
            index = indexes.get(record["target"])
            if index is None:
                index = indexes[record["target"]] = retrieval.for_models(
                    sie, models, record["target"]
                )
            error = (record.get("run") or {}).get("error")
            evidence = rerank.evidence(index, sie, models, argv, error)
            evidence_from = index.stats.source
            search = rerank.searcher(index, sie, service, models=models)
        else:
            evidence = aws.evidence_for(models, argv) if models else []
            evidence_from = "models"

            def search(query: str, models=models, service=service) -> list[str]:
                return aws.search(models, service, query) if models and service else []

        result = asyncio.run(
            repair(
                record,
                prose=screened.prose,
                evidence=evidence,
                policy=policy,
                audit=audit,
                search=search,
                runner=run,
                model=args.model,
                max_attempts=args.max_attempts,
            )
        )
        record["evidence"] = evidence
        record["repair"] = {
            "status": result.status,
            "reason": result.reason,
            "attempts": result.attempts,
            "cost": result.cost,
        }
        if result.model_unavailable:
            record["repair"]["model_unavailable"] = True
        note = result.reason
        status = result.status
        if result.fix:
            record["fix"] = result.fix
            # The session's own rerun is not taken on trust: the level comes from this one.
            checked = guarded(run, policy, audit, record["id"])
            verified = rerun(record, checked, levels=verify_levels)
            if verified["level"] in (None, "V0"):
                # Parsing alone proves nothing about a command: no run accepted the fix.
                last = verified["runs"][-1]
                status = "unverified"
                note = f"the fix did not pass its rerun ({last['level']}: {last['outcome']})"
            else:
                note = f"verified at {verified['level']}"
                if sie is not None:
                    intent_p, why = intent.check_intent(record, screened.prose, sie)
                    if intent_p is None:
                        note += f", intent not checked ({why})"
                    elif intent.needs_person(record):
                        status = "unsure"
                        note += f", intent_p {intent_p:.2f}: a person decides"
                        try:
                            _log_unsure(audit, record, intent_p)
                        except AuditError as error:
                            note += f" (audit log not written: {error})"
                    else:
                        note += f", intent_p {intent_p:.2f}"
        statuses[status] += 1
        print(f"  {record['id']}: {status} ({note}) [evidence: {evidence_from}]")
    _write_records(args.out, records)
    for target, index in indexes.items():
        stats = index.stats
        print(
            f"evidence for {target}: {stats.calls} SIE calls, answers by source "
            f"{dict(sorted(stats.answers.items()))}, {stats.widened} widened"
        )
    print(
        f"fixed {statuses['fixed']}, fixed but a person decides {statuses['unsure']}, "
        f"not verified {statuses['unverified']}, needs a person {statuses['needs_human']}, "
        f"failed {statuses['failed']}; audit log: {policy.audit_log}"
    )
    print(f"wrote {len(records)} records to {args.out}; nothing was pushed and no PR was opened")
    return 0


def report(args: argparse.Namespace) -> int:
    from docproof.report.html import write_html
    from docproof.report.json_report import write_report

    try:
        records = _read_records(args.records)
    except (OSError, ValueError) as error:
        print(f"docproof report: cannot read {args.records} ({error})", file=sys.stderr)
        return 1
    audit_log = args.audit if args.audit.is_file() else None
    json_path, md_path = write_report(records, args.out_dir, audit_log=audit_log)
    built = json.loads(json_path.read_text(encoding="utf-8"))
    html_path = write_html(built, args.out_dir / "report.html")
    totals = built["totals"]
    for name, count in totals["by_status"].items():
        print(f"  {name:<28}{count:>6}")
    if audit_log is None:
        print(f"no audit log at {args.audit}, so the report has no audit section")
    print(f"wrote {json_path}, {md_path} and {html_path}")
    return 0


def pull_request(args: argparse.Namespace) -> int:
    from docproof.agent.audit import AuditLog
    from docproof.agent.policy import Policy, PolicyError
    from docproof.report import pr

    try:
        records = _read_records(args.records)
        policy = Policy.load(args.policy)
    except (OSError, ValueError, PolicyError) as error:
        print(f"docproof pr: {error}", file=sys.stderr)
        return 1  # no policy, no push: every guard fails closed
    try:
        prepared = pr.prepare_branch(
            args.clone, records, branch=args.branch, docs_root=args.docs_root
        )
    except pr.PrError as error:
        print(f"docproof pr: {error}", file=sys.stderr)
        return 1
    print(
        f"committed {len(prepared.applied)} fixes in {len(prepared.files)} files to branch "
        f"{prepared.branch} of {args.clone}; nothing has been pushed"
    )
    for snippet_id, reason in prepared.skipped.items():
        print(f"  left out {snippet_id}: {reason}")
    outcome = pr.open_pull_request(
        prepared,
        records,
        fork=pr.Fork(args.fork, remote=args.remote, base=args.base),
        policy=policy,
        audit=AuditLog(policy.audit_log),
        approver=args.approver,
    )
    _write_records(args.out or args.records, records)
    detail = outcome.url or outcome.reason
    print(f"pull request: {outcome.status}" + (f" ({detail})" if detail else ""))
    print(f"audit log: {policy.audit_log}")
    return 0 if outcome.status in ("opened", "declined") else 1


def label(args: argparse.Namespace) -> int:
    from docproof.eval import label as labeling

    try:
        records = _read_records(args.scan)
    except (OSError, ValueError) as error:
        print(f"docproof label: cannot read {args.scan} ({error})", file=sys.stderr)
        return 1
    failures = len(labeling.candidates(records))
    if not failures:
        print(f"docproof label: no failure to label in {args.scan}")
        return 0
    print(
        f"{failures} failures in {args.scan}; "
        f"sampling {min(args.size, failures)} (seed {args.seed})"
    )
    try:
        labeled, left = labeling.label(records, args.out, size=args.size, seed=args.seed)
    except KeyboardInterrupt:
        print(f"\nstopped; what was labeled is in {args.out}")
        return 130
    print(f"{labeled} labels in {args.out}, {left} of the sample still to do")
    return 0


README_START = "<!-- docproof eval: start -->"
README_END = "<!-- docproof eval: end -->"
ARMS_DIR = Path(".docproof/eval/arms")  # arm records hold snippet text: never committed


def _replace_table(readme: Path, table: str) -> bool:
    """Put `table` between the two markers of `readme`. False when the markers are not
    both there, once each and in order; the file is then left as it was."""
    text = readme.read_text(encoding="utf-8")
    start, end = text.find(README_START), text.find(README_END)
    if start < 0 or end < start or text.count(README_START) + text.count(README_END) != 2:
        return False
    head = text[: start + len(README_START)]
    with readme.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{head}\n{table.rstrip()}\n{text[end:]}")
    return True


def _arm_inputs(args: argparse.Namespace, records: list[dict], pairs: list[dict] | None):
    """The failures every arm gets, and the prose for each. A pair's broken side gets an
    id of its own (`drift:<id>`), so it cannot be mistaken for a scanned snippet."""
    from docproof.eval import ablate, backtest

    chosen = ablate.failures(records)
    if args.limit is not None and args.limit < len(chosen):
        picked = set(random.Random(args.seed).sample(range(len(chosen)), args.limit))
        chosen = [record for number, record in enumerate(chosen) if number in picked]
    drift = []
    for pair in pairs or []:
        record = backtest.to_record(pair)
        record["id"] = f"drift:{record['id']}"
        drift.append(record)

    def prose(record: dict) -> tuple[str, int]:
        if record["id"].startswith("drift:"):
            source = record["source"]
            return _prose(args.trees / source["sha"] / "awscli" / "examples", record)
        return _prose(args.docs, record)

    return chosen + drift, prose


def _run_arms(args, names, inputs, prose, labels, pairs) -> dict:
    """Run the arms that can run and say why the others did not."""
    from dataclasses import replace

    from docproof.agent import gemini
    from docproof.agent.audit import AuditLog
    from docproof.agent.policy import Policy, PolicyError
    from docproof.eval import ablate, backtest, judge
    from docproof.retrieve import index as retrieval

    if not os.environ.get(API_KEY_ENV, "").strip():
        return {name: {"skipped": f"{API_KEY_ENV} is not set"} for name in names}
    try:
        gemini.requests_per_minute()
        policy = Policy.load(args.policy)
    except (ValueError, PolicyError) as error:
        return {name: {"skipped": str(error)} for name in names}
    sie = None
    if os.environ.get("SIE_API_KEY", "").strip():
        from docproof.sie import SIE

        sie = SIE()
    targets = sorted({record["target"] for record in inputs})
    configs = {t: replace(policy.sandbox_config(), image=_image(args, t)) for t in targets}
    try:
        for config in configs.values():
            runner.check_ready(config)
    except runner.SandboxError as error:
        return {name: {"skipped": f"the sandbox is not ready ({error})"} for name in names}
    models = {t: _service_models(args, t) for t in targets}
    indexes = {t: retrieval.for_models(sie, models[t], t) if sie and models[t] else None
               for t in targets}  # fmt: skip
    args.out_dir.mkdir(parents=True, exist_ok=True)
    client = gemini.client()
    harness = ablate.Harness(
        client=client,
        sie=sie,
        policy=policy,
        audit=AuditLog(args.out_dir / "audit.jsonl"),
        runner=lambda target: _sandbox_runner(configs[target]),
        models=lambda target: models.get(target),
        index=lambda target: indexes.get(target),
        prose=prose,
        repair_model=args.model,
        max_attempts=args.max_attempts,
        concurrency=args.concurrency,
    )

    judged: dict[str, dict] = {}  # arm -> what the judge did

    def score(arm_records: list[dict], arm: str):
        fixed = {
            record["id"].removeprefix("drift:"): record
            for record in arm_records
            if record["id"].startswith("drift:")
        }
        if args.no_judge:
            return backtest.score_all(pairs, fixed)
        return with_judge(fixed, arm)

    async def with_judge(fixed: dict, arm: str) -> list[dict]:
        rows, judged[arm] = await judge.score(
            pairs, fixed, client, model=args.judge_model, concurrency=args.concurrency
        )
        return rows

    runnable = [name for name in names if name != "A2" or sie is not None]
    results = {name: {"skipped": "SIE_API_KEY is not set"} for name in names}

    async def go():
        try:
            return await ablate.run_arms(
                runnable, inputs, harness, labels=labels, score=score if pairs else None
            )
        finally:
            await gemini.close(client)

    ran, outputs = asyncio.run(go())
    results.update(ran)
    ARMS_DIR.mkdir(parents=True, exist_ok=True)
    for name, arm_records in outputs.items():
        _write_records(ARMS_DIR / f"{name}.jsonl", arm_records)
    for name, done in judged.items():
        # The judged cases quote the docs, so they stay beside the arm's records.
        cases = ARMS_DIR / f"{name}-judged.jsonl"
        _write_records(cases, done.pop("judged"))
        results[name]["judge"] = {**done, "cases_file": str(cases)}
    return {name: results[name] for name in names}


def evaluate(args: argparse.Namespace) -> int:
    from docproof.eval import ablate, backtest, metrics
    from docproof.eval import label as labeling

    load_env()
    names = [name.strip().upper() for name in args.arms.split(",") if name.strip()]
    unknown = [name for name in names if name not in ablate.ARMS]
    if unknown:
        print(f"docproof eval: unknown arm {', '.join(unknown)}; the arms are "
              f"{', '.join(ablate.ARMS)}", file=sys.stderr)  # fmt: skip
        return 1
    try:
        records = _read_records(args.records)
        pairs = backtest.read_pairs(args.pairs) if args.pairs else None
    except (OSError, ValueError) as error:
        print(f"docproof eval: {error}", file=sys.stderr)
        return 1
    labels = labeling.load_labels(args.labels) if args.labels else None
    reviews = metrics.load_reviews(args.reviews) if args.reviews else None
    arms = None
    if args.arms_from:
        try:
            arms = json.loads(args.arms_from.read_text(encoding="utf-8")).get("arms")
        except (OSError, ValueError, AttributeError) as error:
            print(f"docproof eval: cannot read arms from {args.arms_from}: {error}",
                  file=sys.stderr)  # fmt: skip
            return 1
        if not isinstance(arms, dict) or not arms:
            print(f"docproof eval: {args.arms_from} holds no arm results", file=sys.stderr)
            return 1
        print(f"arms {', '.join(arms)} read from {args.arms_from}")
    if names:
        inputs, prose = _arm_inputs(args, records, pairs)
        print(f"running {', '.join(names)} on {len(inputs)} failures")
        ran = _run_arms(args, names, inputs, prose, labels, pairs)
        arms = {**(arms or {}), **ran}
        for name, arm in ran.items():
            if "skipped" in arm:
                print(f"  {name}: not run ({arm['skipped']})")
            else:
                repaired, sie_calls = arm["repair"], arm["sie_calls"]["total"]
                print(
                    f"  {name}: {repaired['verified']} verified fixes of "
                    f"{repaired['sessions']} sessions in {arm['seconds']}s, "
                    f"{sie_calls} SIE calls, usd {arm['usd']['total']}"
                )
                if "judge" in arm:
                    done = arm["judge"]
                    print(f"      judge {done['model']}: {done['cases']} cases, "
                          f"{done['verdicts']}, usd {done['cost'].get('usd')}")  # fmt: skip
    results = metrics.summarize(records, labels=labels, reviews=reviews, arms=arms)
    paths = metrics.write_results(results, args.out_dir)
    for name, metric in results["metrics"].items():
        shown = "not measured" if not metric["n"] else f"{metric.get('k')} of {metric['n']}"
        print(f"  {name:<24}{shown}")
    print(f"wrote {paths['json']}, {paths['md']} and {paths['svg']}")
    if args.readme:
        table = paths["md"].read_text(encoding="utf-8")
        if not _replace_table(args.readme, table):
            print(f"docproof eval: {args.readme} has no `{README_START}` and "
                  f"`{README_END}` pair; it was not changed", file=sys.stderr)  # fmt: skip
            return 1
        print(f"updated the table in {args.readme}")
    return 0


RUN = {
    "scan": scan,
    "fix": fix,
    "report": report,
    "pr": pull_request,
    "eval": evaluate,
    "label": label,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return RUN[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
