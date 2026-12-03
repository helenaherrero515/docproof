"""Markdown and MDX ingest.

Emits one inventory entry per fenced code block with file, line and language (FR-1).
The fence's info string decides the kind: shell and Python are commands, data formats
are config, a fence with no language is output. A language outside the project's scope
is recorded as written and marked pseudo-code, so nothing downstream tries to run it.

One fence with no language is not output: a block that starts with `aws `, with or
without a `$ ` prompt, is a command, as it is for the RST ingester. Converted documents
(`docproof.ingest.pdf`) and hand-written pages both leave the language off such blocks.
The code is still kept as written, prompt included."""

import re

from docproof.ingest.rst import split_lines, to_records

_FENCE = re.compile(r"([ \t]*)(`{3,}|~{3,})(.*)")
_LANGUAGE = re.compile(r"\{?\.?([\w+#-]+)")

_ALIASES = {
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "console": "bash",
    "py": "python",
    "python3": "python",
}
_KINDS = {
    "bash": "command",
    "python": "command",
    "json": "config",
    "jsonc": "config",
    "yaml": "config",
    "yml": "config",
    "toml": "config",
    "ini": "config",
    "cfg": "config",
    "xml": "config",
    "text": "output",
    "txt": "output",
    "plaintext": "output",
    "output": "output",
}


def _language(info: str) -> str:
    """The language named by an info string such as `bash title="x"` or `{.python}`."""
    match = _LANGUAGE.match(info.strip())
    name = match[1].lower() if match else "text"
    return _ALIASES.get(name, name)


def bare_block(code: str) -> tuple[str, str]:
    """Kind and language of a code block that names no language."""
    if code.lstrip().startswith(("aws ", "$ aws ")):
        # A line ending in ^ is a Windows cmd continuation: the block is not bash.
        windows = any(line.rstrip().endswith("^") for line in code.splitlines())
        return "command", "cmd" if windows else "bash"
    return "output", "text"


def parse(text: str, file: str) -> list[dict]:
    """Return one partial snippet record per fenced code block in a Markdown document."""
    lines = split_lines(text)
    blocks = []
    i = 0
    while i < len(lines):
        opener = _FENCE.fullmatch(lines[i])
        i += 1
        if not opener:
            continue
        indent, fence, info = opener.groups()
        if fence[0] == "`" and "`" in info:
            continue  # inline code that happens to start the line
        closer = re.compile(rf"[ \t]*{fence[0]}{{{len(fence)},}}[ \t]*")
        start = i
        while i < len(lines) and not closer.fullmatch(lines[i]):
            i += 1
        body = [_strip_indent(line, len(indent)).rstrip() for line in lines[start:i]]
        i += 1  # step over the closing fence
        first = next((n for n, line in enumerate(body) if line), None)
        if first is None:
            continue
        last = max(n for n, line in enumerate(body) if line)
        code = "\n".join(body[first : last + 1])
        if info.strip():
            language = _language(info)
            kind = _KINDS.get(language, "pseudo-code")
        else:
            kind, language = bare_block(code)
        blocks.append((start + first + 1, kind, language, code))
    return to_records(file, blocks)


def _strip_indent(line: str, width: int) -> str:
    """Drop the fence's own indentation, and no more, from a line of the block."""
    head = line[:width]
    return head.lstrip(" \t") + line[width:]
