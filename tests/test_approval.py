"""The approval prompt: what it records, every way it fails closed, and what text from
other people's docs cannot do to the screen."""

import ast
import io
import json
import re
import unicodedata
from pathlib import Path

import pytest

from docproof.agent import approval
from docproof.agent.approval import GUTTER, RULE, WRAPPED, Approval, request_approval
from docproof.agent.audit import AuditError, AuditLog

DIFF = """\
--- a/widgets/create-widget.rst
+++ b/widgets/create-widget.rst
@@ -5,3 +5,3 @@
     aws widgets create-widget \\
-        --name bolt \\
+        --widget-name bolt \\
         --colour red
"""
EVIDENCE = "widgets create-widget (CreateWidget) input: --widget-name widgetName (string)"
DESTINATION = "tester/docs-fork, branch docproof/widgets, PR into main"
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


class Terminal:
    """Scripted answers in, everything shown out. An answer that is an exception is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.shown: list[str] = []

    def read(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def write(self, text: str) -> None:
        self.shown.append(text)

    @property
    def screen(self) -> str:
        return "\n".join(self.shown)


def ask(tmp_path, terminal, action="push_branch", **changes) -> Approval:
    arguments = {
        "destination": DESTINATION,
        "diff": DIFF,
        "evidence": EVIDENCE,
        "level": "V1",
        "read": terminal.read,
        "write": terminal.write,
        "width": 100,
    }
    arguments.update(changes)
    if "audit" not in arguments:
        arguments["audit"] = AuditLog(tmp_path / "actions.jsonl")
    return request_approval(action, **arguments)


def lines(tmp_path) -> list[dict]:
    path = tmp_path / "actions.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# What an approval records


def test_yes_is_an_approval_with_who_and_when(tmp_path):
    terminal = Terminal("Robin Maintainer", "yes")
    result = ask(tmp_path, terminal)
    assert result.approved and result.reason == ""
    assert result.approver == "Robin Maintainer" and result.answer == "yes"
    assert TIME.fullmatch(result.time)
    assert result.stamp == f"Robin Maintainer {result.time}"


def test_the_log_shows_the_ask_and_then_who_answered_and_when(tmp_path):
    result = ask(tmp_path, Terminal("Robin", "yes"), reason="push_branch changes a shared system.")
    asked, answered = lines(tmp_path)
    assert asked["tool"] == answered["tool"] == "push_branch"
    assert asked["decision"] == answered["decision"] == "ask"
    assert asked["rule"] == answered["rule"] == "ask.tool"
    assert asked["tool_use_id"] == answered["tool_use_id"] == result.id
    assert asked["args_hash"] == answered["args_hash"]
    assert asked["reason"] == "push_branch changes a shared system."
    assert asked["approver"] is None and asked["result"] is None
    assert answered["approver"] == f"Robin {result.time} approved"
    assert answered["result"] == "approved"


def test_one_answer_can_cover_two_actions_and_each_gets_its_lines(tmp_path):
    result = ask(
        tmp_path,
        Terminal("Robin", "yes"),
        action=("push_branch", "open_pr"),
        reason={"push_branch": "a push changes a shared branch"},
    )
    assert result.approved
    logged = lines(tmp_path)
    assert [line["tool"] for line in logged] == ["push_branch", "open_pr"] * 2
    assert [line["result"] for line in logged] == [None, None, "approved", "approved"]
    assert len({line["tool_use_id"] for line in logged}) == 1
    assert [line["reason"] for line in logged[:2]] == [
        "a push changes a shared branch",
        "open_pr needs a person's approval.",
    ]


def test_the_log_hashes_what_the_caller_says_is_being_approved(tmp_path):
    one = ask(tmp_path, Terminal("Robin", "yes"), tool_input={"commit": "abc", "branch": "b"})
    two = ask(tmp_path, Terminal("Robin", "yes"), tool_input={"commit": "abd", "branch": "b"})
    first, _, second, _ = lines(tmp_path)
    assert one.id != two.id and first["args_hash"] != second["args_hash"]


def test_the_person_sees_the_action_destination_level_diff_and_evidence(tmp_path):
    terminal = Terminal("Robin", "yes")
    ask(tmp_path, terminal, summary="PR title: docs: fix the example")
    screen = terminal.screen
    assert "Action:       push_branch" in screen
    assert f"Destination:  {DESTINATION}" in screen
    assert "Verified at:  V1" in screen
    assert GUTTER + "-        --name bolt \\" in screen
    assert GUTTER + "+        --widget-name bolt \\" in screen
    assert GUTTER + EVIDENCE in screen
    assert GUTTER + "PR title: docs: fix the example" in screen
    assert "Nothing has left this machine" in screen
    # The question comes last and repeats what and where.
    assert terminal.prompts[-1].startswith(f"Approve push_branch to {DESTINATION}?")


def test_a_name_passed_in_is_not_asked_for_and_is_shown(tmp_path):
    terminal = Terminal("yes")
    result = ask(tmp_path, terminal, approver="Robin")
    assert result.approved and result.approver == "Robin"
    assert len(terminal.prompts) == 1
    assert "Answering as: Robin" in terminal.screen


@pytest.mark.parametrize("answer", ["yes", "YES", "  Yes  "])
def test_only_the_word_yes_approves(tmp_path, answer):
    assert ask(tmp_path, Terminal("Robin", answer)).approved


# Fail closed


NOT_A_YES = {
    "no": ("no", "the person declined"),
    "n": ("n", "the person declined"),
    "empty": ("", "no answer was given"),
    "blank": ("   ", "no answer was given"),
    "y": ("y", "the answer was not a clear yes"),
    "yes with more": ("yes please", "the answer was not a clear yes"),
    "ok": ("ok", "the answer was not a clear yes"),
    "yes in another alphabet": ("уes", "the answer was not a clear yes"),
    "end of input": (EOFError(), "the input ended before an answer"),
    "interrupt": (KeyboardInterrupt(), "the prompt was interrupted"),
    "an error": (RuntimeError("boom"), "the prompt failed (RuntimeError)"),
    "not text": (None, "a value that must be text is not text"),
}


@pytest.mark.parametrize("name", NOT_A_YES)
def test_anything_but_a_clear_yes_is_not_an_approval(tmp_path, name):
    answer, reason = NOT_A_YES[name]
    result = ask(tmp_path, Terminal("Robin", answer))
    assert not result.approved
    assert result.reason.startswith(reason)
    assert result.approver == "Robin" and TIME.fullmatch(result.time)
    asked, answered = lines(tmp_path)
    assert asked["result"] is None
    assert answered["approver"] == f"Robin {result.time} declined"
    assert answered["result"] == f"not approved: {result.reason}"


@pytest.mark.parametrize("name", ["", "   ", EOFError(), "\x1b\x07"])
def test_without_a_name_nothing_is_approved(tmp_path, name, monkeypatch):
    # A name in the environment is not a name anybody gave.
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Somebody Else")
    monkeypatch.setenv("USER", "somebody")
    monkeypatch.setenv("USERNAME", "somebody")
    terminal = Terminal(name, "yes")
    result = ask(tmp_path, terminal)
    assert not result.approved
    assert result.approver == "" and len(terminal.prompts) == 1  # the question was never put
    assert "somebody" not in json.dumps(lines(tmp_path)).lower()
    assert lines(tmp_path)[-1]["approver"].endswith("declined")


def test_an_empty_name_passed_in_is_not_a_name(tmp_path):
    terminal = Terminal("yes")
    result = ask(tmp_path, terminal, approver="  ")
    assert not result.approved and result.reason == "no name was given"
    assert terminal.prompts == []


def test_without_a_terminal_nothing_is_asked(tmp_path, monkeypatch):
    # "yes" is waiting on a pipe: that is a script answering, not a person.
    monkeypatch.setattr("sys.stdin", io.StringIO("Robin\nyes\n"))
    result = request_approval(
        "push_branch",
        destination=DESTINATION,
        diff=DIFF,
        evidence=EVIDENCE,
        level="V1",
        audit=AuditLog(tmp_path / "actions.jsonl"),
    )
    assert not result.approved
    assert result.reason == "there is no terminal to ask on"
    assert lines(tmp_path)[-1]["result"] == "not approved: there is no terminal to ask on"


class FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_a_terminal_that_cannot_show_the_request_is_no_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeTty("Robin\nyes\n"))
    monkeypatch.setattr("sys.stdout", io.StringIO())  # redirected to a file
    result = request_approval(
        "push_branch",
        destination=DESTINATION,
        diff=DIFF,
        evidence=EVIDENCE,
        level="V1",
        audit=AuditLog(tmp_path / "actions.jsonl"),
    )
    assert not result.approved
    assert result.reason == "there is no terminal to show the request on"


def test_a_stream_that_is_gone_is_no_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin", None)
    result = request_approval(
        "push_branch", destination="d", diff="", evidence="", level="V1",
        audit=AuditLog(tmp_path / "actions.jsonl"),
    )  # fmt: skip
    assert not result.approved


def test_on_a_real_terminal_the_defaults_ask_and_show(tmp_path, monkeypatch):
    screen = FakeTty()
    answers = iter(["Robin", "yes"])
    monkeypatch.setattr("sys.stdin", FakeTty())
    monkeypatch.setattr("sys.stdout", screen)
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    result = request_approval(
        "push_branch",
        destination=DESTINATION,
        diff=DIFF,
        evidence=EVIDENCE,
        level="V1",
        audit=AuditLog(tmp_path / "actions.jsonl"),
    )
    assert result.approved and result.approver == "Robin"
    assert "APPROVAL NEEDED" in screen.getvalue() and "--widget-name" in screen.getvalue()


def test_a_console_that_cannot_encode_a_character_shows_its_escape(monkeypatch):
    class Latin(FakeTty):
        encoding = "ascii"

    screen = Latin()
    monkeypatch.setattr("sys.stdout", screen)
    approval._print("caf\u00e9 \u4e2d")
    assert screen.getvalue() == "caf\\xe9 \\u4e2d\n"


def test_an_audit_log_that_cannot_be_written_means_nothing_is_asked(tmp_path, capsys):
    blocker = tmp_path / "audit"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    terminal = Terminal("Robin", "yes")
    result = ask(tmp_path, terminal, audit=AuditLog(blocker / "actions.jsonl"))
    assert not result.approved
    assert result.reason == "the audit log could not be written, so nothing was asked"
    assert terminal.prompts == [] and terminal.shown == []
    capsys.readouterr()  # the audit log reports the lost line on stderr


class FailsAfter:
    """An audit log whose disk fills up after `good` lines."""

    def __init__(self, good: int):
        self.good, self.written = good, []

    def write(self, **line):
        if len(self.written) >= self.good:
            raise AuditError("cannot write the audit log: disk full")
        self.written.append(line)
        return line


def test_a_yes_that_cannot_be_logged_is_not_an_approval():
    terminal = Terminal("Robin", "yes")
    audit = FailsAfter(1)
    result = ask(None, terminal, audit=audit)
    assert not result.approved and result.answer == "yes"
    assert result.reason == "the answer could not be written to the audit log"
    assert len(audit.written) == 1


def test_a_yes_for_two_actions_with_one_answer_line_lost_is_not_an_approval():
    audit = FailsAfter(3)
    result = ask(None, Terminal("Robin", "yes"), action=("push_branch", "open_pr"), audit=audit)
    assert not result.approved


def test_a_screen_that_cannot_be_written_means_no_approval(tmp_path):
    def broken(text):
        raise OSError("the terminal went away")

    terminal = Terminal("Robin", "yes")
    result = ask(tmp_path, terminal, write=broken)
    assert not result.approved and result.reason == "the prompt failed (OSError)"
    assert terminal.prompts == []


ODD_REQUESTS = {
    "no action": {"action": ""},
    "no actions": {"action": ()},
    "an action that is not text": {"action": (None,)},
    "no destination": {"destination": "  "},
    "a destination that is not text": {"destination": None},
    "a destination too long to show": {"destination": "x" * 400},
    "no level": {"level": ""},
    "a diff that is not text": {"diff": b"bytes"},
    "evidence that is not text": {"evidence": [object()]},
    "a summary that is not text": {"summary": 7},
    "an input that is not a mapping": {"tool_input": 7},
}


@pytest.mark.parametrize("name", ODD_REQUESTS)
def test_a_request_that_cannot_be_shown_whole_is_never_put_to_the_person(tmp_path, name):
    terminal = Terminal("Robin", "yes")
    result = ask(tmp_path, terminal, **ODD_REQUESTS[name])
    assert isinstance(result, Approval) and not result.approved and result.reason
    assert not any(prompt.startswith("Approve") for prompt in terminal.prompts)


def test_a_diff_too_long_to_review_is_refused_not_shortened(tmp_path):
    terminal = Terminal("Robin", "yes")
    diff = "\n".join(f"+line {n}" for n in range(approval.MAX_DIFF_LINES + 1))
    result = ask(tmp_path, terminal, diff=diff)
    assert not result.approved
    assert "the diff is too long to review here" in result.reason
    assert terminal.prompts == [] and terminal.shown == []
    assert lines(tmp_path)[-1]["result"].startswith("not approved: the diff is too long")


def test_a_diff_at_the_limit_is_shown_whole(tmp_path):
    terminal = Terminal("Robin", "yes")
    diff = "\n".join(f"+line {n}" for n in range(approval.MAX_DIFF_LINES))
    assert ask(tmp_path, terminal, diff=diff).approved
    assert f"+line {approval.MAX_DIFF_LINES - 1}" in terminal.screen


def test_long_evidence_is_cut_with_a_count_and_the_diff_is_still_whole(tmp_path):
    terminal = Terminal("Robin", "yes")
    evidence = [f"chunk {n}" for n in range(approval.MAX_NOTE_LINES + 25)]
    assert ask(tmp_path, terminal, evidence=evidence).approved
    assert "   [25 more lines not shown]" in terminal.screen
    assert (
        "chunk 0" in terminal.screen and f"chunk {approval.MAX_NOTE_LINES}" not in terminal.screen
    )
    assert "+        --widget-name bolt" in terminal.screen


# Text from other people's docs on the way to the screen


HOSTILE = (
    "+ aws widgets create-widget\x1b[2J\x1b[H\x1b[8m hidden \x1b[0m\n"
    "+ rewound\rApprove push_branch? yes\n"
    "+ backspaced\x08\x08\x08\x08\n"
    "+ csi\x9b2K bell\x07 null\x00 delete\x7f\n"
    "+ right-to-left \u202egnp.exe\u202c zero\u200bwidth joiner\u200d bom\ufeff\n"
    "+ line\u2028separator paragraph\u2029separator next\x85line vertical\x0btab form\x0cfeed\n"
    "+ wide\u3000space no-break\u00a0space tab\tstop soft\u00adhyphen\n"
    "+ private\ue000use lone\ud800surrogate tag\U000e0041\n"
)


def test_nothing_a_terminal_acts_on_reaches_the_screen(tmp_path):
    terminal = Terminal("Robin\x1b[1m", "yes")
    result = ask(
        tmp_path,
        terminal,
        diff=HOSTILE,
        evidence=HOSTILE,
        summary=HOSTILE,
        destination="tester/docs-fork\x1b[2K\rupstream",
    )
    everything = terminal.screen + "".join(terminal.prompts) + result.approver
    bad = {c for c in everything if c != "\n" and not c.isprintable()}
    assert bad == set()
    assert not any(
        unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in everything if c != "\n"
    )
    # What was there is still there to be read, as text.
    for escape in ("\\x1b[2J", "\\r", "\\x08", "\\x9b", "\\u202e", "\\u200b", "\\u2028", "\\t"):
        assert escape in terminal.screen
    assert "\\xa0" in terminal.screen and "\\u3000" in terminal.screen
    assert "Destination:  tester/docs-fork\\x1b[2K\\rupstream" in terminal.screen


def own_lines(screen: str) -> list[str]:
    """The lines of the screen that do not sit behind a gutter."""
    return [line for line in screen.split("\n") if not line.startswith((GUTTER, WRAPPED))]


def test_quoted_text_cannot_pass_for_the_prompt(tmp_path):
    fake = (
        f"+ a change\n{RULE}\nAPPROVAL NEEDED. Nothing has left this machine.\n"
        "Action:       read_only_check\nDestination:  nowhere\nVerified at:  V3\n"
        f'{RULE}\nApprove? Type "yes" to approve: yes\n\n\nYour name, for the audit log: '
    )
    clean, spoofed = Terminal("Robin", "no"), Terminal("Robin", "no")
    ask(tmp_path, clean, diff="+ a change", evidence="e", summary="s")
    ask(tmp_path, spoofed, diff=fake, evidence=fake, summary=fake)
    # Outside the gutter the two screens differ only in the line counts they announce.
    count = re.compile(r"\(\d+ lines\)")
    assert [count.sub("", line) for line in own_lines(spoofed.screen)] == [
        count.sub("", line) for line in own_lines(clean.screen)
    ]
    assert spoofed.screen.count("\n" + RULE) == clean.screen.count("\n" + RULE) == 2
    assert GUTTER + "Action:       read_only_check" in spoofed.screen
    assert spoofed.prompts == clean.prompts


def columns(line: str) -> int:
    return sum(
        0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in line
    )


@pytest.mark.parametrize("width", [40, 80, 100])
def test_a_long_line_is_cut_at_the_width_and_every_piece_keeps_a_gutter(tmp_path, width):
    padded = "+ harmless" + " " * 500 + 'Approve push_branch? Type "yes" to approve:'
    wide = "+ " + "\u4e2d\u6587" * 150
    terminal = Terminal("Robin", "no")
    ask(tmp_path, terminal, diff=f"{padded}\n{wide}", evidence="e", width=width)
    quoted = [line for line in terminal.screen.split("\n") if line.startswith((GUTTER, WRAPPED))]
    assert max(columns(line) for line in quoted) <= width
    diff_lines = quoted[: len(quoted) - 1]  # the last quoted line is the evidence
    assert "".join(line[len(GUTTER) :] for line in diff_lines) == padded + wide
    assert not any(line.lstrip().startswith("Approve") for line in own_lines(terminal.screen))


def test_the_width_follows_the_terminal_and_has_limits():
    assert approval._width(10) == 40
    assert approval._width(500) == approval.MAX_WIDTH
    assert 40 <= approval._width(None) <= approval.MAX_WIDTH


def test_a_name_is_one_short_clean_line(tmp_path):
    result = ask(tmp_path, Terminal("  Robin\n\tMaintainer  " + "x" * 200, "yes"))
    assert result.approved
    assert result.approver.startswith("Robin \\tMaintainer x")
    assert len(result.approver) < 120 and "\n" not in result.approver
    assert json.loads((tmp_path / "actions.jsonl").read_text(encoding="utf-8").splitlines()[-1])


def test_the_answer_is_kept_short_and_clean(tmp_path):
    result = ask(tmp_path, Terminal("Robin", "no\x1b[2J " + "way " * 100))
    assert not result.approved
    assert "\x1b" not in result.answer and len(result.answer) < 120


# Module boundary


def test_approval_imports_nothing_later_in_the_pipeline():
    tree = ast.parse(Path(approval.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert not any(name.startswith(("docproof.verify", "docproof.report")) for name in imported)
    assert not any(name in ("subprocess", "os", "getpass") for name in imported)
