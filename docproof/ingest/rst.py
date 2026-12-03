"""RST ingest.

Emits one inventory entry per literal block (the lines after a `::`), with file, line
and language. Command blocks start with `aws `; blocks after `Output::` are output
blocks; any other literal block is config. Port of `parse()` in pilot/compare_trees.py
(FR-1).

Block boundaries follow docutils: a literal block is every line indented deeper than the
paragraph that introduced it, and it ends at the first non-blank line that is not. A
line ending in `::` inside a literal block is block text, not a new block. The code is
kept as written, so a doc that runs two blocks together yields one merged block."""

import re
from collections import Counter

# Directives written without an argument also end in `::`. Only these hold code.
_DIRECTIVE = re.compile(r"\.\. ([\w-]+)::$")
_CODE_DIRECTIVES = {"code", "code-block", "sourcecode"}
# A list marker moves the left edge of its paragraph to the start of the item text.
_LIST_MARKER = re.compile(r" *(?:[-*+]|(?:\d+|[A-Za-z]|#)[.)]) +")


def split_lines(text: str) -> list[str]:
    """Lines as an editor counts them: only CRLF, LF and CR end a line."""
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def to_records(file: str, blocks: list[tuple[int, str, str, str]]) -> list[dict]:
    """Turn (line, kind, language, code) blocks into partial snippet records with ids.

    Command blocks are numbered `<file>#<n>`, the numbering the pilot used. The other
    kinds are numbered apart, `<file>#<kind><n>`, so they never shift a command's id."""
    seen: Counter[str] = Counter()
    records = []
    for line, kind, language, code in blocks:
        n = seen[kind]
        seen[kind] += 1
        tag = str(n) if kind == "command" else f"{kind}{n}"
        records.append(
            {
                "id": f"{file}#{tag}",
                "source": {"file": file, "line": line},
                "kind": kind,
                "language": language,
                "code": code,
            }
        )
    return records


def _clean(line: str) -> str:
    """Expand tabs in the indentation (8 columns, as docutils does); strip the right."""
    body = line.lstrip(" \t")
    return (line[: len(line) - len(body)].expandtabs(8) + body).rstrip()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _margin(line: str) -> int:
    """Left edge of the paragraph that the `::` line belongs to."""
    marker = _LIST_MARKER.match(line)
    return marker.end() if marker else _indent(line)


def _classify(intro: str, code: str) -> tuple[str, str]:
    is_output = intro.lower().startswith("output")
    if code.lstrip().startswith("aws ") and not is_output:
        # A line ending in ^ is a Windows cmd continuation: the block is not bash.
        windows = any(line.rstrip().endswith("^") for line in code.splitlines())
        return "command", "cmd" if windows else "bash"
    language = "json" if code.lstrip()[0] in "{[" else "text"
    return ("output" if is_output else "config"), language


def parse(text: str, file: str) -> list[dict]:
    """Return one partial snippet record per literal block in an RST document."""
    lines = [_clean(line) for line in split_lines(text)]
    blocks = []
    i = 0
    while i < len(lines):
        margin = _margin(lines[i])
        intro = lines[i][margin:].strip()
        i += 1
        if not intro.endswith("::"):
            continue
        directive = _DIRECTIVE.match(intro)
        if directive and directive[1].lower() not in _CODE_DIRECTIVES:
            continue
        start = i
        while i < len(lines) and (not lines[i] or _indent(lines[i]) > margin):
            i += 1
        body = [(n, lines[n]) for n in range(start, i) if lines[n]]
        if not body:
            continue
        first, last = body[0][0], body[-1][0]
        dedent = min(_indent(line) for _, line in body)
        code = "\n".join(line[dedent:] for line in lines[first : last + 1])
        blocks.append((first + 1, *_classify(intro, code), code))
    return to_records(file, blocks)
