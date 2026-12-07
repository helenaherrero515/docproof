"""PDF ingest through SIE document-to-markdown (Docling), FR-1.

`SIE.to_markdown` turns the PDF into Markdown. That Markdown is saved, handed to the
Markdown ingester, and every command that comes back is checked for conversion damage.

What a record from a PDF carries beyond a Markdown record:

- `source.file` is the PDF. `source.line` counts lines in the converted Markdown, and
  `source.markdown` is where that Markdown was saved: `<markdown_dir>/<sha256 of the
  PDF's bytes>.md`, as a POSIX path. Later stages read the prose around a snippet from
  that file, and a person can open it. A saved file is reused, so a PDF is converted
  once, its line numbers stay put, and a second run needs no SIE client. Delete the file
  to convert again.
- `conversion`, on command records only: `confidence` ("ok" or "low"), `flags` (why it
  is low), `repairs` (what was changed) and `original` (the block as converted, present
  only when `code` differs from it).

Repairs are limited to characters that cannot be meant in a command: ligatures, Unicode
spaces, invisible characters, and typographic quotes where they open or close a string.
In Python any of these may be text inside a string, so there the compiler decides: a
repair is kept only when the block did not compile before it and does after.
`code` is the repaired text, because that is what every later stage runs; `original` is
what the reader of the PDF sees, so a fix can still be shown as a diff against it. A
repair changes characters within a line and never adds, removes or moves a line.

Everything else is flagged and left alone: a dash that may have been `--`, a word
hyphenated at a line end, a page number inside a command, a command cut off at a page
break, lines run together, lost indentation. A flagged command still runs, but its
failure says nothing certain about the doc, so it must not be repaired as a doc bug.

The check is made here and not with `docproof.sandbox.levels.v0`: `ingest` comes before
`sandbox` and `extract` in the pipeline and may not import them, and V0 never calls a
bash block a syntax error, so on its own it would flag almost nothing. The quote scan
below is the condition `extract.shell.parse` reports as `skipped_unparseable_quotes`;
Python goes through the compiler, as V0 does. A later stage that learns more (for
example a V0 `syntax_error` on a config block) adds its reason with `flag`.

Docling writes code as a fenced block, with a language only when it recognised one.
Indented code blocks are read as well, classified like a fence with no language. Code
that the layout model took for a paragraph is found only in one case: a line of text or
a list item that starts with a `$ aws ` prompt, outside any block. A blog post's
commands often come out that way. Such a line becomes a one-line command with Docling's
Markdown escapes (`\\_`, `&lt;`) undone, the repair `recovered_from_paragraph`, and the
line as converted in `original`. Two more repairs come from web pages printed to PDF: a
block that starts with icon glyphs (Unicode private use) and a copy button's label
("Bash") loses them, as `copy_button_label`."""

import hashlib
import html
import re
import warnings
from pathlib import Path

from docproof.ingest import markdown
from docproof.ingest.rst import split_lines, to_records
from docproof.sie import SIEError

MARKDOWN_DIR = Path(".docproof") / "markdown"

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
}
_SPACES = re.compile("[\u00a0\u2000-\u200a\u202f\u205f\u3000]")
# Soft hyphen, zero-width space, non-joiner and joiner, word joiner, byte order mark.
_INVISIBLE = re.compile("[\u00ad\u200b\u200c\u200d\u2060\ufeff]")
_DOUBLE = "\u201c\u201d\u201e\u201f"
_SINGLE = "\u2018\u2019\u201a\u201b"
_QUOTES = _DOUBLE + _SINGLE
_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_OPTION_DASH = re.compile(rf"(?<![\w-])[{_DASHES}]+(?=[A-Za-z])")
# A backslash in the middle of a line with only blanks before the next word: the line
# break that followed it is gone.
_JOINED = re.compile(r"(?<=\s)\\[ \t]+\S")
_HYPHEN_END = re.compile(r"\w-$")
_FURNITURE = re.compile(r"(?:page\s+)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?|-\s*\d{1,4}\s*-", re.I)
_LIST_ITEM = re.compile(r" *(?:[-*+]|\d{1,9}[.)]) +")
_FENCE_LINE = re.compile(r"[ \t]*(?:`{3,}|~{3,})")
# Icon glyphs (private use area) at the very start of a block, then the label of the copy
# button a web page put over its code, as a page printed to PDF shows them.
_COPY_BUTTON = re.compile(
    r"\A[\ue000-\uf8ff][\ue000-\uf8ff \t]*(?:(?:bash|shell|console|terminal|sh)\b[ \t]*)?",
    re.I,
)
# A Markdown backslash escape: Docling escapes `_`, `*` and the like in paragraph text.
_MD_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
_PROMPT_LINE = re.compile(r"\$ aws \S")


class PDFError(ValueError):
    """A PDF could not be turned into Markdown. The message says what to do."""


def flag(record: dict, reason: str) -> None:
    """Mark a converted record low confidence for `reason`. For later stages too."""
    section = record.setdefault("conversion", {"confidence": "ok", "flags": [], "repairs": []})
    if reason not in section["flags"]:
        section["flags"].append(reason)
    section["confidence"] = "low"


def convert(path: Path, sie=None, markdown_dir: Path = MARKDOWN_DIR) -> tuple[str, Path]:
    """The Markdown for a PDF and the file it is kept in.

    `sie` is a `docproof.sie.SIE` (anything with `to_markdown(path)`). It is only asked
    when the Markdown for these exact bytes is not on disk yet."""
    path = Path(path)
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise PDFError(f"cannot read {path.name}: {exc.strerror or exc}") from exc
    saved = Path(markdown_dir) / f"{digest}.md"
    if saved.is_file():
        return saved.read_bytes().decode("utf-8", errors="replace"), saved
    if sie is None:
        raise PDFError(
            f"cannot ingest {path.name}: a PDF is converted by SIE (Docling) and no client "
            "was given. Pass sie=docproof.sie.SIE() with SIE_API_KEY set"
        )
    try:
        text = sie.to_markdown(path)
    except SIEError as exc:
        raise PDFError(f"cannot ingest {path.name}: {exc}") from exc
    saved.parent.mkdir(parents=True, exist_ok=True)
    # Bytes as returned: `source.line` must count the same lines on every platform.
    saved.write_bytes(text.encode("utf-8"))
    return text, saved


def parse(path: Path, file: str, sie=None, *, markdown_dir: Path = MARKDOWN_DIR) -> list[dict]:
    """Return one partial snippet record per code block in a PDF. Raises `PDFError`."""
    text, saved = convert(path, sie, markdown_dir)
    return parse_markdown(text, file, saved)


def parse_markdown(text: str, file: str, saved: Path) -> list[dict]:
    """Records for Markdown that came out of a conversion and is kept in `saved`."""
    fenced = markdown.parse(text, file)
    lines = split_lines(text)
    blocks = [(r["source"]["line"], r["kind"], r["language"], r["code"]) for r in fenced]
    blocks += _indented_blocks(lines, blocks)
    recovered = _paragraph_commands(lines, blocks)
    blocks += [(line, "command", "bash", code) for line, (code, _raw) in recovered.items()]
    blocks = [_reclassify(block) for block in sorted(blocks)]
    records = to_records(file, blocks)
    for record in records:
        record["source"]["markdown"] = Path(saved).as_posix()
        _examine(record)
        if record["source"]["line"] in recovered and record["kind"] == "command":
            raw = recovered[record["source"]["line"]][1]
            section = record["conversion"]
            section["repairs"].insert(0, "recovered_from_paragraph")
            if record["code"] != raw:
                section["original"] = raw
    return records


def _paragraph_commands(lines: list[str], blocks: list) -> dict[int, tuple[str, str]]:
    """Lines of text outside every block that start with a `$ aws ` prompt, by line
    number: (the command with Markdown escapes undone, the text as converted)."""
    inside = set()
    for line, _kind, _language, code in blocks:
        # A fence's own lines are outside its code; a line or two of slack covers them.
        inside.update(range(line - 1, line + code.count("\n") + 2))
    found = {}
    fenced = False
    for number, line in enumerate(lines, start=1):
        if _FENCE_LINE.match(line):
            fenced = not fenced
            continue
        if fenced or number in inside:
            continue
        item = _LIST_ITEM.match(line)
        text = line[item.end() :] if item else line
        text = text.strip()
        if _PROMPT_LINE.match(text):
            found[number] = (html.unescape(_MD_ESCAPE.sub(r"\1", text)), text)
    return found


def _plain(code: str) -> tuple[str, list[str]]:
    """`code` without the characters no command contains, and the repairs that made."""
    repairs = []
    for name, repair in (
        ("copy_button_label", lambda text: _COPY_BUTTON.sub("", text)),
        ("ligatures", lambda text: "".join(_LIGATURES.get(ch, ch) for ch in text)),
        ("unicode_spaces", lambda text: _SPACES.sub(" ", text)),
        ("invisible_characters", lambda text: _INVISIBLE.sub("", text)),
    ):
        fixed = repair(code)
        if fixed != code:
            repairs.append(name)
            code = fixed
    return code, repairs


def _reclassify(block: tuple[int, str, str, str]) -> tuple[int, str, str, str]:
    """A block read as output only because a non-breaking space hid its `aws `."""
    line, kind, language, code = block
    if (kind, language) == ("output", "text"):
        kind, language = markdown.bare_block(_plain(code)[0])
    return line, kind, language, code


def _quotes(code: str, *, straighten: bool) -> str | None:
    """Scan the quoting of a block. None when a quote is left open.

    With `straighten`, a typographic quote that opens a string, or closes one it opened,
    becomes its ASCII form. Inside a string opened by an ASCII quote it is text, and it
    stays as it is. Without `straighten` only ASCII quotes count."""
    out = []
    quote = ""
    typographic = False  # whether the open string was opened by a typographic quote
    escaped = False
    for ch in code:
        plain = ch
        if straighten:
            plain = '"' if ch in _DOUBLE else "'" if ch in _SINGLE else ch
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True  # bash takes a backslash literally inside single quotes
        elif quote:
            if plain == quote and (ch == quote or typographic):
                quote = ""
                ch = plain
        elif plain in "'\"":
            quote, typographic, ch = plain, ch != plain, plain
        out.append(ch)
    return None if quote else "".join(out)


def _compiles(code: str) -> bool:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(code, "<snippet>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError):
        return False
    return True


def _repair(code: str, language: str) -> tuple[str, list[str]]:
    """The certain repairs: (repaired code, names of the repairs made)."""
    plain, repairs = _plain(code)
    if language == "python":
        # The compiler is the judge: only a change that turns a syntax error into valid
        # Python is kept, so a character inside a string literal is never touched.
        table = {ord(ch): '"' for ch in _DOUBLE} | {ord(ch): "'" for ch in _SINGLE}
        fixed = plain.translate(table)
        if fixed != plain:
            repairs.append("typographic_quotes")
        if fixed != code and not _compiles(code) and _compiles(fixed):
            return fixed, repairs
        return code, []
    fixed = _quotes(plain, straighten=True) if any(ch in _QUOTES for ch in plain) else None
    if fixed is not None and fixed != plain:
        return fixed, repairs + ["typographic_quotes"]
    return plain, repairs


def _flags(code: str, language: str) -> list[str]:
    """Signs that the conversion damaged a command, after the certain repairs."""
    if language == "python":
        # Lost indentation, lost line breaks and quotes that could not be repaired all
        # end here. Valid Python may hold any character in a string.
        return [] if _compiles(code) else ["syntax_error"]
    flags = []
    lines = code.split("\n")
    if language == "bash":
        if _quotes(code, straighten=False) is None:
            flags.append("unbalanced_quotes")
        if lines[-1].rstrip().endswith("\\"):
            flags.append("dangling_continuation")
        if _JOINED.search(code):
            flags.append("joined_lines")
        if any(_HYPHEN_END.search(line.rstrip()) for line in lines[:-1]):
            flags.append("hyphen_break")
        if any(
            before.rstrip().endswith("\\") and _FURNITURE.fullmatch(line.strip())
            for before, line in zip(lines, lines[1:], strict=False)
        ):
            flags.append("page_break")
    if any(ch in _QUOTES for ch in code):
        flags.append("typographic_quotes")
    if _OPTION_DASH.search(code):
        flags.append("typographic_dash")
    if any(ord(ch) > 127 and ch not in _QUOTES for ch in _OPTION_DASH.sub("", code)):
        flags.append("non_ascii")
    return flags


def _examine(record: dict) -> None:
    """Repair what is certain in a command and write its `conversion` section."""
    if record["kind"] != "command":
        return
    original = record["code"]
    code, repairs = _repair(original, record["language"])
    flags = _flags(code, record["language"])
    section = {"confidence": "low" if flags else "ok", "flags": flags, "repairs": repairs}
    if code != original:
        section["original"] = original
        record["code"] = code
    record["conversion"] = section


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _indented_blocks(
    lines: list[str], fenced: list[tuple[int, str, str, str]]
) -> list[tuple[int, str, str, str]]:
    """Indented code blocks, which the Markdown ingester does not read.

    As in CommonMark: lines indented four columns past the text they belong to (the
    margin, or the text of the enclosing list item), after a blank line. Text indented
    that far right under a paragraph continues the paragraph, and is not code."""
    inside = set()
    for line, _kind, _language, code in fenced:
        inside.update(range(line - 1, line + code.count("\n")))
    lines = [line.expandtabs(4) for line in lines]
    blocks = []
    margins = [0]  # text column of each open list item, innermost last
    in_paragraph = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or i in inside or _FENCE_LINE.match(line):
            in_paragraph = False
            i += 1
            continue
        indent = _indent(line)
        if indent >= margins[-1] + 4 and not in_paragraph:
            start = i
            while (
                i < len(lines)
                and i not in inside
                and (not lines[i].strip() or _indent(lines[i]) >= margins[-1] + 4)
            ):
                i += 1
            body = [line[margins[-1] + 4 :].rstrip() for line in lines[start:i]]
            while not body[-1]:
                body.pop()
            code = "\n".join(body)
            blocks.append((start + 1, *markdown.bare_block(code), code))
            continue
        while len(margins) > 1 and indent < margins[-1]:
            margins.pop()
        item = _LIST_ITEM.match(line)
        if item:
            margins.append(item.end())
        in_paragraph = True
        i += 1
    return blocks
