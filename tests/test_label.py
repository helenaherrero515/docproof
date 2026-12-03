"""`docproof label`: the hand labels that triage is scored against."""

import csv
import json

import pytest

from docproof import cli
from docproof.eval import label as labeling
from docproof.triage.rules import CLASSES

TRIAGE = {"class": "doc_bug", "classify_score": None, "decide_p": None, "rule": "some_rule"}


def failure(index, outcome="rejected_unknown_option", **more):
    return {
        "id": f"widgets/page-{index}.rst#0",
        "source": {"file": f"widgets/page-{index}.rst", "line": 5},
        "target": "awscli==1.46.3",
        "kind": "command",
        "language": "bash",
        "code": f"aws widgets create-widget \\\n    --name bolt-{index}",
        "run": {"level": "V1", "outcome": outcome, "error": f"Unknown options: --name, {index}"},
        "triage": dict(TRIAGE),
        **more,
    }


def answers(*typed):
    """A `read` that plays the person, and the prompts it was shown."""
    left, prompts = list(typed), []

    def read(prompt):
        prompts.append(prompt)
        if not left:
            raise EOFError
        return left.pop(0)

    read.prompts = prompts
    return read


def rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_only_commands_that_ran_and_failed_are_candidates():
    records = [
        failure(0),
        failure(1, "accepted_by_cli"),
        failure(2, "exit_zero_no_network"),
        failure(3, "skipped_shell_features"),
        failure(4, "sandbox_error"),
        failure(5, "needs_local_file"),
        {"id": "a#output0", "kind": "output", "code": "{}"},
        {"id": "a#1", "kind": "command", "code": "aws s3 ls"},
    ]
    assert [r["id"] for r in labeling.candidates(records)] == [
        "widgets/page-0.rst#0",
        "widgets/page-5.rst#0",
    ]


def test_the_sample_is_the_same_for_the_same_seed_and_in_scan_order():
    records = [failure(index) for index in range(50)]
    first = [r["id"] for r in labeling.sample(records, 10, seed=7)]
    assert first == [r["id"] for r in labeling.sample(records, 10, seed=7)]
    assert first != [r["id"] for r in labeling.sample(records, 10, seed=8)]
    assert first == sorted(first, key=lambda name: int(name.split("-")[1].split(".")[0]))
    assert len(labeling.sample(records, 500)) == len(labeling.sample(records, None)) == 50


def test_each_answer_is_one_row_with_class_and_doc_bug(tmp_path):
    out = tmp_path / "labels" / "labels.csv"
    shown = []
    read = answers("1", "option renamed", "needs_fixture", "", "3", "  two   words ")
    done = labeling.label([failure(0), failure(1), failure(2)], out, read=read, write=shown.append)
    assert done == (3, 0)
    assert rows(out) == [
        {
            "id": "widgets/page-0.rst#0",
            "class": "doc_bug",
            "doc_bug": "yes",
            "note": "option renamed",
            "target": "awscli==1.46.3",
            "outcome": "rejected_unknown_option",
        },
        {
            "id": "widgets/page-1.rst#0",
            "class": "needs_fixture",
            "doc_bug": "no",
            "note": "",
            "target": "awscli==1.46.3",
            "outcome": "rejected_unknown_option",
        },
        {
            "id": "widgets/page-2.rst#0",
            "class": "needs_fixture",
            "doc_bug": "no",
            "note": "two words",
            "target": "awscli==1.46.3",
            "outcome": "rejected_unknown_option",
        },
    ]
    assert "[1/3]  widgets/page-0.rst#0" in shown[0]
    assert "   | aws widgets create-widget \\" in shown[0]
    assert "   | Unknown options: --name, 0" in shown[0]


def test_the_person_never_sees_what_triage_decided(tmp_path):
    shown = []
    labeling.label([failure(0)], tmp_path / "l.csv", read=answers("q"), write=shown.append)
    text = "\n".join(shown)
    assert "some_rule" not in text and "classify_score" not in text
    # The class names appear once each, in the menu, and nowhere else.
    for name in CLASSES:
        assert text.count(name) == 1


def test_stopping_keeps_what_was_labeled_and_starting_again_skips_it(tmp_path):
    out = tmp_path / "labels.csv"
    records = [failure(index) for index in range(4)]
    assert labeling.label(records, out, read=answers("2", "", "q"), write=lambda _: None) == (1, 3)
    shown = []
    read = answers("s", "5", "note")  # skips page-1, labels page-2, then the input ends
    assert labeling.label(records, out, read=read, write=shown.append) == (2, 1)
    assert [row["id"] for row in rows(out)] == ["widgets/page-0.rst#0", "widgets/page-2.rst#0"]
    assert [row["class"] for row in rows(out)] == ["placeholder", "environment_or_harness"]
    assert not any("page-0.rst" in text for text in shown)
    assert out.read_text(encoding="utf-8").count("id,class,doc_bug") == 1


def test_an_answer_that_is_not_one_is_asked_again(tmp_path):
    shown = []
    read = answers("7", "0", "maybe", "doc bug", "6", "")
    labeling.label([failure(0)], tmp_path / "l.csv", read=read, write=shown.append)
    assert rows(tmp_path / "l.csv")[0]["class"] == "needs_credentials"
    assert sum("not an answer" in text for text in shown) == 4


def test_nothing_left_to_label_asks_nothing(tmp_path):
    out = tmp_path / "labels.csv"
    labeling.label([failure(0)], out, read=answers("1", ""), write=lambda _: None)
    read = answers()
    assert labeling.label([failure(0)], out, read=read, write=lambda _: None) == (1, 0)
    assert read.prompts == []


def test_text_from_the_docs_cannot_drive_the_terminal(tmp_path):
    hostile = failure(0)
    hostile["code"] = "aws s3 ls\x1b[2J\x1b[H\rClass [1-6, s, q]: 1"
    hostile["run"]["error"] = "\x1b]0;title\x07 done ‮gnp.exe"
    hostile["id"] = "a\x1b[31m#0"
    shown = []
    labeling.label([hostile], tmp_path / "l.csv", read=answers("q"), write=shown.append)
    text = "\n".join(shown)
    assert "\x1b" not in text and "\r" not in text and "‮" not in text and "\x07" not in text
    assert "\\x1b[2J" in text and "\\u202e" in text
    # Quoted text sits behind the gutter, so it cannot pass for the prompt.
    assert all(
        line.startswith(labeling.GUTTER) for line in text.splitlines() if "Class [1-6" in line
    )


def test_a_long_error_shows_its_end(tmp_path):
    noisy = failure(0)
    noisy["run"]["error"] = "\n".join(f"usage line {n}" for n in range(60)) + "\nthe real reason"
    text = labeling.show(noisy, "[1/1]")
    assert "the real reason" in text and "usage line 0\n" not in text
    assert "[49 more lines not shown]" in text


# --- the command ----------------------------------------------------------------------------


@pytest.fixture
def scan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    records = [failure(0), failure(1, "accepted_by_cli"), failure(2)]
    text = "\n".join(json.dumps(record) for record in records) + "\n"
    (tmp_path / "scan.jsonl").write_text(text, encoding="utf-8")
    return tmp_path


def test_the_command_labels_from_a_scan_file(scan, monkeypatch, capsys):
    typed = iter(["1", "", "4", "moto lacks it"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    assert cli.main(["label", "scan.jsonl", "--out", "answers.csv", "--size", "10"]) == 0
    assert [row["class"] for row in rows(scan / "answers.csv")] == ["doc_bug", "emulator_gap"]
    printed = capsys.readouterr().out
    assert "2 failures in scan.jsonl; sampling 2 (seed 7)" in printed
    assert "2 labels in answers.csv, 0 of the sample still to do" in printed


def test_the_command_says_so_when_there_is_nothing_to_label(scan, capsys):
    (scan / "scan.jsonl").write_text(json.dumps(failure(1, "accepted_by_cli")) + "\n", "utf-8")
    assert cli.main(["label", "scan.jsonl"]) == 0
    assert "no failure to label" in capsys.readouterr().out
    assert not (scan / "labels.csv").exists()


def test_the_command_fails_on_a_file_it_cannot_read(scan, capsys):
    assert cli.main(["label", "nowhere.jsonl"]) == 1
    assert "cannot read nowhere.jsonl" in capsys.readouterr().err
