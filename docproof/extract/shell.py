"""Shell parsing with bashlex.

Turns one command block into the argument list of its first simple command, and records
the shell features around it: pipelines, redirects, variables, substitutions, lists,
here-documents and background jobs. Replaces the regex handling in pilot/run_examples.py,
which misread a pipe written without spaces and treated text in single quotes as live.

Nothing here runs a command. A block that a real shell would expand or sequence is
reported as a skip, never guessed at.

Words are taken as written: globs, braces and a leading `~` are not expanded. An unquoted
`<name>` is read as a doc placeholder and kept as a literal word, not as two redirections."""

import re
import shlex
from dataclasses import dataclass

import bashlex

SKIP_FEATURES = "skipped_shell_features"
SKIP_QUOTES = "skipped_unparseable_quotes"

# Features that need a shell to reproduce. The others are dropped or cut off safely.
_NEEDS_SHELL = {"variable", "substitution", "list", "heredoc"}
_PLACEHOLDER = re.compile(r"<[A-Za-z][\w.-]*>")
_PROMPT = re.compile(r"\s*\$ +(?=\S)")
_EXPANSIONS = {
    "parameter": "variable",
    "commandsubstitution": "substitution",
    "processsubstitution": "substitution",
}


@dataclass(frozen=True)
class ShellCommand:
    """The first simple command of a block, or the reason it cannot be run without a shell."""

    argv: tuple[str, ...] | None
    skip: str | None
    features: tuple[str, ...]


def normalize(code: str) -> str:
    """Join backslash-newline continuations and collapse whitespace runs to one space.

    Same result as the pilot's normalize_cmd for the same input."""
    joined = re.sub(r"\\\s*\n\s*", " ", code)
    return re.sub(r"\s+", " ", joined).strip()


def strip_prompt(code: str) -> str:
    """The command of a console-style block, or `code` unchanged when it is not one.

    A block whose first line starts with `$ ` shows a prompt: that line and the lines its
    backslashes continue are the command, and what follows is the output it printed or a
    further command. Only the first command is kept."""
    lines = code.strip("\n").splitlines()
    if not lines or not _PROMPT.match(lines[0]):
        return code
    kept = [_PROMPT.sub("", lines[0], count=1)]
    for line in lines[1:]:
        if not kept[-1].rstrip().endswith("\\"):
            break
        kept.append(line)
    return "\n".join(kept)


def parse(code: str) -> ShellCommand:
    """Parse one command block (it drops a `$ ` prompt and normalizes first). Never raises."""
    text = normalize(strip_prompt(code))
    quoting = _quoting(text)
    if quoting is None:
        return ShellCommand(None, SKIP_QUOTES, ())
    text = _protect_placeholders(text, quoting)
    quoting = _quoting(text) or []
    try:
        return _from_trees(bashlex.parse(text), text, quoting)
    except Exception:
        # bashlex rejects some valid input (a "}" argument, `time`, arithmetic) and
        # raises odd errors on empty input, so its failure is not a syntax verdict.
        return _fallback(text, quoting)


def _quoting(text: str) -> list[str] | None:
    """The quoting each character is under: "" for none, "'", '"', or "\\" when escaped.

    None when a quote is left open."""
    out = []
    quote = ""
    escaped = False
    for ch in text:
        if escaped:
            out.append("\\")
            escaped = False
        elif quote == "'":
            quote = "" if ch == "'" else quote
            out.append(quote)
        elif ch == "\\":
            escaped = True
            out.append(quote)
        elif ch == quote:
            quote = ""
            out.append("")
        elif not quote and ch in "'\"":
            quote = ch
            out.append("")
        else:
            out.append(quote)
    return None if quote else out


def _protect_placeholders(text: str, quoting: list[str]) -> str:
    """Escape the angle brackets of each unquoted `<name>` so it stays one literal word."""

    def escape(match: re.Match) -> str:
        if any(quoting[match.start() : match.end()]):
            return match.group()
        return "\\" + match.group()[:-1] + "\\>"

    return _PLACEHOLDER.sub(escape, text)


def _from_trees(trees: list, text: str, quoting: list[str]) -> ShellCommand:
    features: set[str] = set()
    for tree in trees:
        _collect(tree, text, quoting, features)
    if len(trees) > 1:
        features.add("list")
    command = _first_command(trees[0])
    found = tuple(sorted(features))
    if command is None or features & _NEEDS_SHELL:
        return ShellCommand(None, SKIP_FEATURES, found)
    return ShellCommand(tuple(p.word for p in command.parts if p.kind == "word"), None, found)


def _first_command(node):
    """The first simple command of a command, pipeline or background job, else None."""
    if node.kind == "command":
        return node
    if node.kind in ("pipeline", "list"):
        for part in node.parts:
            if part.kind not in ("pipe", "operator", "reservedword"):
                return _first_command(part)
    return None


def _collect(node, text: str, quoting: list[str], features: set[str]) -> None:
    kind = node.kind
    if kind in _EXPANSIONS:
        if _is_live(node, text, quoting):
            features.add(_EXPANSIONS[kind])
        return
    if kind == "pipe":
        features.add("pipeline")
    elif kind == "redirect":
        features.add("heredoc" if str(node.type).startswith("<<") else "redirect")
    elif kind == "assignment":
        features.add("variable")
    elif kind == "operator":
        features.add("background" if node.op == "&" else "list")
    elif kind == "list" and sum(p.kind != "operator" for p in node.parts) > 1:
        features.add("list")
    for value in vars(node).values():
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, bashlex.ast.node):
                _collect(child, text, quoting, features)


def _is_live(node, text: str, quoting: list[str]) -> bool:
    """Whether a shell would expand this node. bashlex also reports `$x` inside single
    quotes that start in the middle of a word, and a `$` that has no name after it."""
    start, end = node.pos
    if quoting[start] == "'":
        return False
    if node.kind == "parameter" and not node.value:
        # A bare "$" is literal, except in front of a quote: $'...' and $"..." are
        # quoting forms that bashlex does not decode.
        return not quoting[start] and text[end : end + 1] in ("'", '"')
    return True


def _fallback(text: str, quoting: list[str]) -> ShellCommand:
    """What to do when bashlex fails: split plain text with shlex, skip the rest.

    Plain means no shell operator outside quotes and no `$` or backtick outside single
    quotes. For such text, shell word splitting and shlex agree."""
    bare = "".join(ch if not q else " " for ch, q in zip(text, quoting, strict=True))
    expands = any(ch in "$`" and q != "'" for ch, q in zip(text, quoting, strict=True))
    if expands or any(ch in "|&;()<>" for ch in bare):
        return ShellCommand(None, SKIP_FEATURES, ("heredoc",) if "<<" in bare else ())
    try:
        return ShellCommand(tuple(shlex.split(text)), None, ())
    except ValueError:
        return ShellCommand(None, SKIP_QUOTES, ())
