"""Hand labeling: walks through sampled failures and records each one's class, and doc
bug yes or no, to a CSV. 200 labels form the triage answer key (docs/EVALUATION.md).

The person labeling sees the snippet, where it is and what the tool said. They do not see
what DocProof's own triage decided: the labels are the answer key that triage is scored
against, so they must not lean on it.

The CSV is appended to, one row per answer, so stopping loses nothing and starting again
skips what is already labeled. The sample is drawn with a seed from every failure in the
scan, labeled or not, so the same scan, seed and size always give the same sample.

Snippets and errors are other people's text. Each line is shown behind a gutter with
every character a terminal would act on written as its escape."""

import csv
import random
from collections.abc import Callable
from pathlib import Path

from docproof.triage.rules import CLASSES

COLUMNS = ("id", "class", "doc_bug", "note", "target", "outcome")
PASSED = ("accepted_by_cli", "exit_zero_no_network")
ERROR_LINES = 12
CODE_LINES = 40
GUTTER = "   | "
HELP = {
    "doc_bug": "the doc is wrong for this tool version",
    "placeholder": "an example value the reader is meant to replace",
    "needs_fixture": "needs a file or a resource that the page does not create",
    "emulator_gap": "the emulator does not support it",
    "environment_or_harness": "our sandbox or parser got it wrong",
    "needs_credentials": "cannot be checked without real credentials",
}

Read = Callable[[str], str]
Write = Callable[[str], None]


def candidates(records: list[dict]) -> list[dict]:
    """The commands that ran and did not pass: what there is to label."""
    found = []
    for record in records:
        outcome = (record.get("run") or {}).get("outcome")
        if record.get("kind") != "command" or not isinstance(outcome, str):
            continue
        if outcome in PASSED or outcome.startswith("skipped_") or outcome == "sandbox_error":
            continue
        found.append(record)
    return found


def sample(records: list[dict], size: int | None, seed: int = 7) -> list[dict]:
    """`size` failures drawn with `seed`, in scan order; all of them when `size` is None
    or there are no more than that."""
    failures = candidates(records)
    if size is None or size >= len(failures):
        return failures
    chosen = set(random.Random(seed).sample(range(len(failures)), size))
    return [record for index, record in enumerate(failures) if index in chosen]


def load_labels(path: Path | str) -> dict[str, dict]:
    """The rows already in the CSV, by snippet id. A missing file is no labels."""
    path = Path(path)
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8", newline="") as handle:
        return {row["id"]: row for row in csv.DictReader(handle) if row.get("id")}


def show(record: dict, position: str) -> str:
    """What the person is shown for one failure. Never includes the triage section."""
    source, run = record.get("source") or {}, record.get("run") or {}
    code = _quoted(record.get("code") or "", CODE_LINES)
    error = _quoted(run.get("error") or "", ERROR_LINES, from_end=True)
    return "\n".join(
        [
            "=" * 64,
            f"{position}  {_flat(record.get('id'))}",
            f"File:    {_flat(source.get('file'))}, line {source.get('line')}",
            f"Target:  {_flat(record.get('target'))}",
            f"Outcome: {_flat(run.get('outcome'))}",
            "Snippet:",
            *(code or [GUTTER + "(empty)"]),
            "The tool said:",
            *(error or [GUTTER + "(nothing)"]),
        ]
    )


def menu() -> str:
    lines = [f"  {number}  {name:<24}{HELP[name]}" for number, name in enumerate(CLASSES, 1)]
    return "\n".join([*lines, "  s  skip for now          q  stop and keep what is labeled"])


def label(
    records: list[dict],
    path: Path | str,
    *,
    size: int | None = 100,
    seed: int = 7,
    read: Read | None = None,
    write: Write | None = None,
) -> tuple[int, int]:
    """Ask for a class for each sampled failure not yet in the CSV at `path`.

    Returns (labels in the CSV afterwards, sampled failures still unlabeled). The end of
    input stops it like `q` does."""
    read, write = read or input, write or print
    path = Path(path)
    chosen = sample(records, size, seed)
    done = load_labels(path)
    todo = [record for record in chosen if record.get("id") not in done]
    labeled = len(done)
    if not todo:
        return labeled, 0
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.is_file() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        if is_new:
            writer.writeheader()
        for index, record in enumerate(todo):
            write(show(record, f"[{len(chosen) - len(todo) + index + 1}/{len(chosen)}]"))
            write(menu())
            answer = _ask(read, write)
            if answer is None:
                return labeled, len(todo) - index
            if answer == "skip":
                continue
            try:
                note = " ".join(read("Note (optional): ").split())
            except EOFError:
                note = ""
            writer.writerow(
                {
                    "id": record.get("id"),
                    "class": answer,
                    "doc_bug": "yes" if answer == "doc_bug" else "no",
                    "note": note,
                    "target": record.get("target") or "",
                    "outcome": (record.get("run") or {}).get("outcome") or "",
                }
            )
            handle.flush()
            labeled += 1
    left = sum(1 for record in chosen if record.get("id") not in load_labels(path))
    return labeled, left


def _ask(read: Read, write: Write) -> str | None:
    """A class name, "skip", or None to stop. Asks again until the answer is one of them."""
    while True:
        try:
            typed = read(f"Class [1-{len(CLASSES)}, s, q]: ").strip().casefold()
        except EOFError:
            return None
        if typed in ("q", "quit"):
            return None
        if typed in ("s", "skip", ""):
            return "skip"
        if typed in CLASSES:
            return typed
        if typed.isdecimal() and 1 <= int(typed) <= len(CLASSES):
            return CLASSES[int(typed) - 1]
        write(f"  not an answer: type a number from 1 to {len(CLASSES)}, s or q")


def _flat(value: object) -> str:
    return " ".join(_visible(str(value if value is not None else "")).split())


def _visible(text: str) -> str:
    return "".join(
        char
        if char == "\n" or char.isprintable()
        else char.encode("unicode_escape", "backslashreplace").decode("ascii")
        for char in text.replace("\r\n", "\n")
    )


def _quoted(text: str, limit: int, *, from_end: bool = False) -> list[str]:
    lines = [GUTTER + line for line in _visible(text).strip("\n").split("\n") if line.strip()]
    if len(lines) <= limit:
        return lines
    cut = f"   [{len(lines) - limit} more lines not shown]"
    return [cut, *lines[-limit:]] if from_end else [*lines[:limit], cut]
