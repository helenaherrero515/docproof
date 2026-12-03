"""The recorded human approval: nothing is pushed, no PR is opened and no V3 run starts
until a person has seen what will happen and typed "yes" (SR-2).

`request_approval` shows the action, the destination, the verification level, the diff and
its evidence, asks who is answering, asks for the answer and returns an `Approval`. It
writes two audit lines per action, both with decision `ask` and the same `tool_use_id`:
one before anything is shown, and one with the answer, where `approver` is
"<name> <UTC time> approved" or "... declined" and `result` says why when it is not a yes.

It fails closed and never raises. Only the exact word "yes" approves. No terminal, the end
of input, an interrupt, an empty or unclear answer, no name, a request too long to show in
full, any error, and an audit line that cannot be written (before or after the answer) all
return `approved=False`.

The name is asked for or passed in by the caller; it is never taken from the environment.

The diff and the evidence come partly from other people's docs, so they are data on the
way to the screen too. Every character a terminal would act on (escape sequences, carriage
returns, bidirectional overrides, invisible spaces) is shown as its escape, every line of
such text sits behind a gutter that the prompt's own lines never carry, long lines are cut
at the terminal width with the gutter repeated, and a diff too long to show is refused
instead of shortened. The question itself is printed last and names the action and the
destination again."""

import shutil
import sys
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

YES = "yes"
NO = ("no", "n")
MAX_DIFF_LINES = 1000  # on screen, after wrapping; a longer diff is refused, never cut
MAX_NOTE_LINES = 60  # of evidence and of the summary; the rest is counted, not shown
MAX_FIELD_CHARS = 300  # action, destination and level must fit, or nothing is asked
MAX_NAME_CHARS = 80
MAX_WIDTH = 120
RULE = "=" * 64
GUTTER = "   | "
WRAPPED = " ..| "  # the rest of a line that did not fit

Read = Callable[[str], str]  # shows a prompt and returns the line typed, like `input`
Write = Callable[[str], None]


@dataclass(frozen=True)
class Approval:
    approved: bool
    approver: str  # the name given; "" when the prompt never got one
    time: str  # UTC, when the answer was recorded
    answer: str  # what was typed, cleaned; "" when nothing was read
    reason: str  # why this is not an approval; "" when it is one
    id: str  # the `tool_use_id` of this approval's audit lines

    @property
    def stamp(self) -> str:
        """Who and when, the form `fix.approved_by` keeps: "<name> <time>"."""
        return f"{self.approver} {self.time}"


class _NotApproved(Exception):
    """A reason to stop before, or instead of, an answer."""


def request_approval(
    action: str | Sequence[str],
    *,
    destination: str,
    diff: str,
    evidence: str | Sequence[str],
    level: str,
    audit,
    summary: str = "",
    approver: str | None = None,
    tool_input: Mapping | None = None,
    reason: str | Mapping[str, str] = "",
    rule: str = "ask.tool",
    read: Read | None = None,
    write: Write | None = None,
    width: int | None = None,
) -> Approval:
    """Ask a person to approve `action` (one name, or several that one answer covers).

    `audit` is a `docproof.agent.audit.AuditLog`. `tool_input` is what the audit lines
    hash: pass the exact thing being approved (commit, branch, repository). `reason` (one
    text, or one per action) and `rule` are the policy verdict that led here. `approver`
    skips the name question.
    `read` and `write` default to the terminal, and without a terminal nothing is approved.
    """
    approval_id = f"approval-{uuid.uuid4().hex[:12]}"
    name = answer = ""
    try:
        actions = _actions(action)
        logged = _logged(tool_input, destination, level, diff, evidence, summary)
    except Exception as exc:
        return Approval(False, "", _now(), "", _why(exc), approval_id)

    def log(stamp: str | None, result: str | None) -> bool:
        try:
            for tool in actions:
                audit.write(
                    tool=tool,
                    tool_input=logged,
                    decision="ask",
                    reason=_reason(reason, tool),
                    rule=rule,
                    tool_use_id=approval_id,
                    approver=stamp,
                    result=result,
                )
        except Exception:
            return False
        return True

    if not log(None, None):
        problem = "the audit log could not be written, so nothing was asked"
        return Approval(False, "", _now(), "", problem, approval_id)
    try:
        read, write = _terminal(read, write)
        screen = render(
            actions,
            destination=destination,
            level=level,
            diff=diff,
            evidence=evidence,
            summary=summary,
            width=_width(width),
        )
        name = _name(approver) if approver is not None else ""
        write(screen + (f"\nAnswering as: {name}" if name else ""))
        if approver is None:
            name = _name(read("Your name, for the audit log: "))
        if not name:
            raise _NotApproved("no name was given")
        where = _field(destination, "destination")
        typed = read(f'Approve {", ".join(actions)} to {where}? Type "yes" to approve: ')
        answer = _shorten(" ".join(_visible(typed).split()), MAX_NAME_CHARS)
        problem = _problem(answer)
    except (Exception, KeyboardInterrupt) as exc:
        problem = _why(exc)
    time = _now()
    verdict = "declined" if problem else "approved"
    result = f"not approved: {problem}" if problem else "approved"
    if not log(f"{name or '(no name)'} {time} {verdict}", result):
        problem = problem or "the answer could not be written to the audit log"
    return Approval(not problem, name, time, answer, problem, approval_id)


def render(
    actions: Sequence[str],
    *,
    destination: str,
    level: str,
    diff: str,
    evidence: str | Sequence[str],
    summary: str = "",
    width: int = 100,
) -> str:
    """What the person is shown before the questions. Raises when it cannot be shown whole."""
    notes = evidence if isinstance(evidence, str) else "\n".join(evidence)
    changed = _quote(diff, width)
    if len(changed) > MAX_DIFF_LINES:
        raise _NotApproved(
            f"the diff is too long to review here ({len(changed)} lines on screen, "
            f"the limit is {MAX_DIFF_LINES})"
        )
    lines = [
        RULE,
        "APPROVAL NEEDED. Nothing has left this machine.",
        "Lines that start with '   |' or ' ..|' are quoted text, never a question.",
        RULE,
        f"Action:       {', '.join(_field(name, 'action') for name in actions)}",
        f"Destination:  {_field(destination, 'destination')}",
        f"Verified at:  {_field(level, 'verification level')}",
    ]
    if summary.strip():
        lines += ["Summary:", *_capped(_quote(summary, width))]
    lines += [f"Diff ({len(changed)} lines):", *(changed or [GUTTER + "(empty)"])]
    lines += ["Evidence:", *(_capped(_quote(notes, width)) or [GUTTER + "(none)"])]
    lines.append(RULE)
    return "\n".join(lines)


def _actions(action: str | Sequence[str]) -> tuple[str, ...]:
    actions = (action,) if isinstance(action, str) else tuple(action)
    if not actions or not all(isinstance(name, str) and name.strip() for name in actions):
        raise _NotApproved("no action was named")
    return actions


def _reason(reason: str | Mapping[str, str], tool: str) -> str:
    given = reason.get(tool) if isinstance(reason, Mapping) else reason
    return str(given) if given else f"{tool} needs a person's approval."


def _logged(tool_input, destination, level, diff, evidence, summary) -> dict:
    if tool_input is not None:
        return dict(tool_input)
    return {
        "destination": destination,
        "level": level,
        "diff": diff,
        "evidence": evidence if isinstance(evidence, str) else list(evidence),
        "summary": summary,
    }


def _terminal(read: Read | None, write: Write | None) -> tuple[Read, Write]:
    if read is None:
        if not _is_terminal(sys.stdin):
            raise _NotApproved("there is no terminal to ask on")
        read = input
    if write is None:
        if not _is_terminal(sys.stdout):
            raise _NotApproved("there is no terminal to show the request on")
        write = _print
    return read, write


def _is_terminal(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _print(text: str) -> None:
    # A console that cannot encode a character must show its escape, not fail or drop it.
    encoding = getattr(sys.stdout, "encoding", None) or "ascii"
    print(text.encode(encoding, "backslashreplace").decode(encoding), flush=True)


def _width(width: int | None) -> int:
    if width is None:
        width = shutil.get_terminal_size((80, 24)).columns - 1
    return max(40, min(width, MAX_WIDTH))


def _why(error: BaseException) -> str:
    if isinstance(error, _NotApproved):
        return str(error)
    if isinstance(error, EOFError):
        return "the input ended before an answer"
    if isinstance(error, KeyboardInterrupt):
        return "the prompt was interrupted"
    return f"the prompt failed ({type(error).__name__})"


def _problem(answer: str) -> str:
    """Why `answer` is not an approval, or "" when it is the word yes."""
    word = answer.strip().casefold()
    if word == YES:
        return ""
    if not word:
        return "no answer was given"
    if word in NO:
        return "the person declined"
    return "the answer was not a clear yes"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _visible(text: str) -> str:
    """`text` with nothing a terminal acts on. Every control, format, private-use and
    unassigned character, and every space other than the ASCII one, becomes its escape.
    Line feeds are kept; a CRLF counts as one."""
    if not isinstance(text, str):
        raise _NotApproved("a value that must be text is not text")
    return "".join(
        char if char == "\n" or char.isprintable() else _escape(char)
        for char in text.replace("\r\n", "\n")
    )


def _escape(char: str) -> str:
    return char.encode("unicode_escape", "backslashreplace").decode("ascii")


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text)} characters]"


def _field(text: str, what: str) -> str:
    """One line of the request's own header. It must be there and must fit."""
    shown = " ".join(_visible(text).split())
    if not shown:
        raise _NotApproved(f"the {what} is missing")
    if len(shown) > MAX_FIELD_CHARS:
        raise _NotApproved(f"the {what} is too long to show ({len(shown)} characters)")
    return shown


def _name(text: str) -> str:
    """The name as one clean line, or "" when what was typed holds no letter or digit."""
    shown = _shorten(" ".join(_visible(text).split()), MAX_NAME_CHARS)
    return shown if any(char.isalnum() for char in text) else ""


def _columns(char: str) -> int:
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def _quote(text: str, width: int) -> list[str]:
    """Quoted text as screen lines: each behind a gutter, none wider than `width`, so the
    terminal never wraps one to the left edge where it could pass for the prompt."""
    shown = _visible(text).strip("\n")
    if not shown:
        return []
    room = max(width - len(GUTTER), 20)
    lines = []
    for line in shown.split("\n"):
        gutter, piece, used = GUTTER, [], 0
        for char in line:
            if used + _columns(char) > room:
                lines.append(gutter + "".join(piece))
                gutter, piece, used = WRAPPED, [], 0
            piece.append(char)
            used += _columns(char)
        lines.append(gutter + "".join(piece))
    return lines


def _capped(lines: list[str]) -> list[str]:
    if len(lines) <= MAX_NOTE_LINES:
        return lines
    return lines[:MAX_NOTE_LINES] + [f"   [{len(lines) - MAX_NOTE_LINES} more lines not shown]"]
