"""Command line entry point: scan | fix | eval | label."""

import argparse
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path

from docproof import __version__, sandbox
from docproof.ingest import ingest_path
from docproof.sandbox import levels, runner
from docproof.triage import rules

COMMANDS = {
    "scan": "Extract every snippet from a docs source, run it and triage the failures.",
    "fix": "Repair confirmed doc bugs, verify each fix and open a PR after approval.",
    "eval": "Rebuild every README number from pinned manifests.",
    "label": "Hand-label sampled failures to build the triage answer key.",
}
PASSED = {"accepted_by_cli", "exit_zero_no_network"}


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


def _summary(selected: list[dict]) -> str:
    outcomes = Counter(record["run"]["outcome"] for record in selected)
    lines = ["outcomes:"] + [f"  {name:<28}{count:>6}" for name, count in outcomes.most_common()]
    failed = [
        r
        for r in selected
        if r["run"]["outcome"] not in PASSED and not r["run"]["outcome"].startswith("skipped_")
    ]
    classes = Counter(r["triage"]["class"] if "triage" in r else "undecided" for r in failed)
    lines.append(f"triage of the {len(failed)} that ran and did not pass (rules only):")
    lines += [f"  {name:<28}{count:>6}" for name, count in classes.most_common()]
    return "\n".join(lines)


def scan(args: argparse.Namespace) -> int:
    records = ingest_path(args.path)
    for record in records:
        record["target"] = args.target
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
    for record in selected:
        triage = rules.classify(record)
        if triage:
            record["triage"] = triage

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
    print(f"wrote {len(written)} records to {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "scan":
        return scan(args)
    print(
        f"docproof {args.command}: not implemented yet, see docs/IMPLEMENTATION_PLAN.md",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
