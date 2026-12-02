"""Command line entry point: scan | fix | eval | label."""

import argparse
import sys

from docproof import __version__

COMMANDS = {
    "scan": "Extract every snippet from a docs source, run it and triage the failures.",
    "fix": "Repair confirmed doc bugs, verify each fix and open a PR after approval.",
    "eval": "Rebuild every README number from pinned manifests.",
    "label": "Hand-label sampled failures to build the triage answer key.",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docproof",
        description="Find broken code in docs, fix it, and prove each fix by running it.",
    )
    parser.add_argument("--version", action="version", version=f"docproof {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, summary in COMMANDS.items():
        subparsers.add_parser(name, help=summary, description=summary)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    print(
        f"docproof {args.command}: not implemented yet, see docs/IMPLEMENTATION_PLAN.md",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
