"""Command line entry point: scan | fix | eval | label."""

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
from docproof.extract import facts, shell
from docproof.ingest import ingest_path
from docproof.retrieve.sources import aws
from docproof.sandbox import levels, runner
from docproof.triage import classify as model_triage
from docproof.triage import rules
from docproof.verify import shape

COMMANDS = {
    "scan": "Extract every snippet from a docs source, run it and triage the failures.",
    "fix": "Repair confirmed doc bugs, verify each fix and open a PR after approval.",
    "eval": "Rebuild every README number from pinned manifests.",
    "label": "Hand-label sampled failures to build the triage answer key.",
}
PASSED = {"accepted_by_cli", "exit_zero_no_network"}
PROSE_LINES = 40  # lines of the page before a snippet that the repair agent is shown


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
    return parser


def _add_scan_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("path", type=Path, help="docs directory or a single file")
    sub.add_argument(
        "--target", required=True, help="tool version the docs must work with, e.g. awscli==1.46.3"
    )
    sub.add_argument("--out", type=Path, default=Path("scan.jsonl"), help="records, one per line")
    sub.add_argument(
        "--sample-from",
        type=Path,
        help="run only the commands listed in this JSONL file (rows with file and idx, or id)",
    )
    sub.add_argument("--limit", type=int, help="run a random sample of this many commands")
    sub.add_argument("--seed", type=int, default=7, help="seed for --limit (default 7)")
    sub.add_argument("--workers", type=int, default=8, help="containers in parallel (default 8)")
    sub.add_argument("--image", default=runner.SandboxConfig.image, help="sandbox image")
    sub.add_argument(
        "--timeout", type=float, default=runner.SandboxConfig.timeout_seconds, help="per run"
    )
    _add_models_arguments(sub)
    sub.add_argument(
        "--model-triage",
        action="store_true",
        help="send the failures the rules leave undecided to SIE (needs SIE_API_KEY)",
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
    sub.add_argument("--model", default="claude-sonnet-5-5", help="the repair model")
    sub.add_argument("--max-attempts", type=int, default=3, help="proposals per snippet")
    sub.add_argument("--image", default=runner.SandboxConfig.image, help="sandbox image")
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


def _service_models(args: argparse.Namespace, target: str) -> aws.ServiceModels | None:
    """The service models for the target, or None (with a note) when there are none."""
    if args.no_models:
        return None
    try:
        data_dir = args.models or aws.export_models(args.image, aws.default_cache(target))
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


def scan(args: argparse.Namespace) -> int:
    records = ingest_path(args.path)
    for record in records:
        record["target"] = args.target
    facts.attach_outputs(records)
    commands = [record for record in records if record["kind"] == "command"]
    selected = _select(commands, args)
    sampled = len(selected) < len(commands)
    files = len({record["source"]["file"] for record in records})
    print(f"ingested {len(records)} blocks from {files} files, {len(commands)} of them commands")

    config = runner.SandboxConfig(image=args.image, timeout_seconds=args.timeout)
    try:
        runner.check_ready(config)
    except runner.SandboxError as error:
        print(f"docproof scan: {error}", file=sys.stderr)
        return 1

    done = 0

    def progress(_index: int, _result: object) -> None:
        nonlocal done
        done += 1
        if done % 50 == 0 or done == len(selected):
            print(f"  ran {done}/{len(selected)}", file=sys.stderr)

    started = time.monotonic()
    sandbox.run_v1(selected, config, args.workers, progress)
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
    if args.model_triage:
        load_env()
        _triage_with_models(undecided)
    compared = _check_shapes(records, models) if models else 0

    written = selected if sampled else records
    with args.out.open("w", encoding="utf-8", newline="\n") as handle:
        for record in written:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    per_command = elapsed / len(selected) if selected else 0.0
    print(
        f"ran {len(selected)} commands at {levels.LEVELS[1]} against {args.target} "
        f"in {elapsed:.0f}s ({per_command:.2f} s per command, {args.workers} workers)"
    )
    print(_summary(selected))
    if models:
        drifted = sum(1 for r in records if (r.get("shape") or {}).get("unknown_keys"))
        print(
            f"documented outputs compared with the service model: {compared}, "
            f"{drifted} with keys the model does not have"
        )
    print(f"wrote {len(written)} records to {args.out}")
    return 0


def _passed_or_skipped(record: dict) -> bool:
    outcome = record["run"]["outcome"]
    return outcome in PASSED or outcome.startswith("skipped_")


def _prose(docs: Path | None, record: dict) -> str:
    """The lines of the page just before the snippet, or "" when the page is not at hand."""
    source = record.get("source") or {}
    if docs is None or not source.get("file"):
        return ""
    page = docs / source["file"] if docs.is_dir() else docs
    try:
        lines = page.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    end = max(int(source.get("line") or 1) - 1, 0)
    return "\n".join(lines[max(end - PROSE_LINES, 0) : end]).strip()


def _sandbox_runner(config: runner.SandboxConfig):
    """(code, level) -> a `run` section, for the repair agent's tools."""

    def run(code: str, level: str) -> dict:
        record = {"kind": "command", "language": "bash", "code": code}
        if level == "V0":
            return {"level": "V0", "outcome": levels.v0(record)}
        sandbox.run_v1([record], config, workers=1)
        return record["run"]

    return run


def fix(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from docproof.agent.audit import AuditLog
    from docproof.agent.policy import Policy, PolicyError
    from docproof.agent.repair import repair

    load_env()
    lines = args.scan.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    wanted = set(args.id)
    missing = wanted - {record["id"] for record in records}
    if missing:
        print(f"docproof fix: not in {args.scan}: {', '.join(sorted(missing))}", file=sys.stderr)
        return 1
    # Rule 1: only what triage sends to repair. Naming an id does not skip triage.
    chosen = [
        record
        for record in records
        if "triage" in record
        and model_triage.route(record["triage"]) == "repair"
        and (not wanted or record["id"] in wanted)
    ]
    print(f"read {len(records)} records, {len(chosen)} triaged for repair")
    if not chosen:
        return 0
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("docproof fix: ANTHROPIC_API_KEY is not set (see .env.example)", file=sys.stderr)
        return 1
    try:
        policy = Policy.load(args.policy)
    except PolicyError as error:
        print(f"docproof fix: {error}", file=sys.stderr)
        return 1  # no policy, no agent: every guard fails closed
    config = replace(policy.sandbox_config(), image=args.image)
    try:
        runner.check_ready(config)
    except runner.SandboxError as error:
        print(f"docproof fix: {error}", file=sys.stderr)
        return 1
    audit = AuditLog(policy.audit_log)
    statuses: Counter = Counter()
    for record in chosen:
        models = _service_models(args, record["target"])
        argv = shell.parse(record["code"]).argv or ()
        service = aws.inspect_command(models, argv)["service"] if models else None
        evidence = aws.evidence_for(models, argv) if models else []

        def search(query: str, models=models, service=service) -> list[str]:
            return aws.search(models, service, query) if models and service else []

        result = asyncio.run(
            repair(
                record,
                prose=_prose(args.docs, record),
                evidence=evidence,
                policy=policy,
                audit=audit,
                search=search,
                runner=_sandbox_runner(config),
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
        if result.fix:
            record["fix"] = result.fix
        statuses[result.status] += 1
        note = f"verified at {result.fix['level']}" if result.fix else result.reason
        print(f"  {record['id']}: {result.status} ({note})")
    with args.out.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(
        f"fixed {statuses['fixed']}, needs a person {statuses['needs_human']}, "
        f"failed {statuses['failed']}; audit log: {policy.audit_log}"
    )
    print(f"wrote {len(records)} records to {args.out}; nothing was pushed and no PR was opened")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "scan":
        return scan(args)
    if args.command == "fix":
        return fix(args)
    print(
        f"docproof {args.command}: not implemented yet, see docs/IMPLEMENTATION_PLAN.md",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
