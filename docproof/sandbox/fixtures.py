"""Dummy files a command needs before it can run, taken from the page that documents it
(FR-3, P1).

What is built: for each command that reads a file through `file://` or `fileb://`, the
block on the same page that shows that file. The AWS CLI examples introduce it with a
line such as "Contents of ``input.json``::" before a literal block. Ingest keeps only the
block, so the line that introduces each block is read again from the page here. With
`docproof scan --fixtures`, the file is written into the container's `/work` before the
command runs, and the record says which paths were written (`run.fixtures`).

Out of scope for now: grouping a page's snippets into sessions, emulator resources, and
files a page names but never shows. A file the page does not show gets no fixture, so the
command still ends as `needs_local_file`.

How a file gets in: `wrap` puts a fixed `sh -c` script in front of the command. Each
(path, content) pair is a positional argument of that script and is never part of the
script text, so nothing from a doc is parsed by a shell; the script writes the files and
`exec`s the command's own argument list. Nothing is mounted. Paths are relative, inside
`/work`, without `..`, from a plain character set. A file or the total that is too big
gets no fixture, because a Windows command line stops near 32,000 characters. The content
is data (rule 8): it is written to a file and never read as an instruction."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from docproof.ingest.rst import split_lines
from docproof.sandbox import levels

# Characters, before quoting. Docker's command line doubles a quote at worst, and the
# command and the docker options need the rest of the ~32,000 a Windows command line holds.
MAX_FILE_CHARS = 6_000
MAX_TOTAL_CHARS = 12_000
MAX_FILES = 8
MAX_DEPTH = 4
# Reports a failed write as exit 125, which the runner reads as "the command never ran".
SCRIPT = (
    'n=$1; shift; while [ "$n" -gt 0 ]; do '
    'case $1 in */*) mkdir -p -- "${1%/*}" || exit 125;; esac; '
    'printf "%s" "$2" > "$1" || exit 125; '
    "shift 2; n=$((n - 1)); done; "
    'exec "$@"'
)
SCRIPT_NAME = "docproof-fixtures"
# Only plain names: no `~`, `$`, quotes, spaces, backslashes or drive letters.
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
# `file://x` as a whole token or as the value of `--option=file://x`.
_REF = re.compile(r"(?:--[\w-]+=)?fileb?://(.+)")
_FENCE = re.compile(r"\s*(?:`{3,}|~{3,})")
# How far up from a block the line that introduces it is looked for.
_INTRO_LINES = 6


@dataclass(frozen=True)
class Fixture:
    path: str  # relative to /work, checked by work_path
    content: str
    source: str  # id of the block it was taken from


def work_path(ref: str) -> str | None:
    """The path under /work that a `file://` reference names, or None when it is not a
    plain relative path inside /work (absolute, `~`, `..`, Windows, odd characters)."""
    parts = ref.split("/")
    while len(parts) > 1 and parts[0] == ".":
        parts.pop(0)
    if len(parts) > MAX_DEPTH or not all(_SEGMENT.fullmatch(part) for part in parts):
        return None
    if any(part in (".", "..") for part in parts):
        return None
    return "/".join(parts)


def file_refs(argv: Sequence[str]) -> list[str]:
    """The `file://` and `fileb://` references of an argument list, as written."""
    return [match[1] for arg in argv if (match := _REF.fullmatch(arg))]


def names_file(intro: str, name: str) -> bool:
    """Whether the text that introduces a block names the file `name` (a base name)."""
    return re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", intro) is not None


def intro(lines: Sequence[str], line: int) -> str:
    """The paragraph just above the block that starts at 1-based `line`: blank lines,
    a Markdown fence and RST directive lines are stepped over."""
    i = line - 2
    while i >= 0 and (
        not lines[i].strip() or _FENCE.match(lines[i]) or lines[i].lstrip().startswith((".. ", ":"))
    ):
        i -= 1
    paragraph: list[str] = []
    while i >= 0 and lines[i].strip() and len(paragraph) < _INTRO_LINES:
        paragraph.insert(0, lines[i].strip())
        i -= 1
    return " ".join(paragraph)


def reader(root: Path) -> Callable[[str], list[str] | None]:
    """Read a page by its `source.file`, as lines, from the scanned `root` (a directory or
    one file). None for a PDF or a page that cannot be read."""
    root = Path(root)
    cache: dict[str, list[str] | None] = {}

    def read(file: str) -> list[str] | None:
        if file not in cache:
            path = root if root.is_file() else root / file
            try:
                if path.suffix.lower() == ".pdf":
                    raise ValueError("a PDF has no line that introduces a block")
                # Read as ingest reads it, so that `source.line` points at the same line.
                cache[file] = split_lines(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                cache[file] = None
        return cache[file]

    return read


def plan(
    records: list[dict], read_page: Callable[[str], list[str] | None]
) -> dict[str, list[Fixture]]:
    """Map the id of each command record that reads a file shown on its page to the files
    to write before it runs.

    `records` are every record of the scan in file order, so that the blocks of a page are
    there even when only some of its commands run. For each reference the block taken is
    the first one after the command whose introduction names the file, else the last one
    before it: pages reuse one name (`input.json`) for a different file in each example."""
    shown: dict[str, list[tuple[int, str, dict]]] = {}
    for record in records:
        if record.get("kind") != "config":
            continue
        source = record.get("source") or {}
        lines = read_page(source.get("file", ""))
        if lines is None or not source.get("line"):
            continue
        text = intro(lines, source["line"])
        if text:
            shown.setdefault(source["file"], []).append((source["line"], text, record))

    planned: dict[str, list[Fixture]] = {}
    for record in records:
        if record.get("kind") != "command":
            continue
        source = record.get("source") or {}
        blocks = shown.get(source.get("file", ""))
        argv, _skip = levels.plan_v1(record)
        if not blocks or argv is None:
            continue
        files = _files(file_refs(argv), source.get("line") or 0, blocks)
        if files:
            planned[record["id"]] = files
    return planned


def _files(refs: list[str], line: int, blocks: list[tuple[int, str, dict]]) -> list[Fixture]:
    files: list[Fixture] = []
    total = 0
    for ref in refs:
        path = work_path(ref)
        if path is None or any(fixture.path == path for fixture in files):
            continue
        name = path.rsplit("/", 1)[-1]
        naming = [(at, block) for at, text, block in blocks if names_file(text, name)]
        after = [block for at, block in naming if at > line]
        before = [block for at, block in naming if at < line]
        block = after[0] if after else before[-1] if before else None
        if block is None:
            continue
        content = (block.get("code") or "").rstrip("\n") + "\n"
        if "\x00" in content or len(content) > MAX_FILE_CHARS:
            continue
        if total + len(content) > MAX_TOTAL_CHARS or len(files) == MAX_FILES:
            continue
        total += len(content)
        files.append(Fixture(path, content, block.get("id", "")))
    return files


def wrap(argv: Sequence[str], fixtures: Sequence[Fixture] = ()) -> list[str]:
    """The argument list that writes `fixtures` under /work and then runs `argv`.

    Without fixtures it is `argv` unchanged. Raises ValueError for a path or a size that
    `plan` would not have produced, so a caller that builds fixtures by hand fails closed."""
    if not fixtures:
        return list(argv)
    if len(fixtures) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} fixtures per command")
    if sum(len(fixture.content) for fixture in fixtures) > MAX_TOTAL_CHARS:
        raise ValueError(f"fixtures hold more than {MAX_TOTAL_CHARS} characters")
    wrapped = ["sh", "-c", SCRIPT, SCRIPT_NAME, str(len(fixtures))]
    for fixture in fixtures:
        if work_path(fixture.path) != fixture.path:
            raise ValueError(f"fixture path is not a plain path inside /work: {fixture.path!r}")
        if len(fixture.content) > MAX_FILE_CHARS or "\x00" in fixture.content:
            raise ValueError(f"fixture {fixture.path!r} is too big or holds a NUL character")
        wrapped += [fixture.path, fixture.content]
    return [*wrapped, *argv]
