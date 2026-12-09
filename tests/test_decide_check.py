"""D-70's measurement, with a stand-in for SIE: the split, the AUC, and what is counted."""

import pytest

from docproof.eval import decide_check
from docproof.eval.decide_check import QUESTIONS, auc, measure, split
from docproof.triage.classify import LABELS


def test_auc_is_the_share_of_pairs_ordered_right():
    assert auc([0.9, 0.8], [0.1, 0.2]) == 1.0
    assert auc([0.1], [0.9]) == 0.0
    assert auc([0.5], [0.5]) == 0.5
    assert auc([0.9, 0.1], [0.5]) == 0.5
    assert auc([], [0.5]) is None and auc([0.5], []) is None


def test_the_split_is_half_of_each_group_and_the_same_every_time():
    groups = {"a": [f"a{i}" for i in range(10)], "b": [f"b{i}" for i in range(5)]}
    side = split(groups)
    assert side == split({"b": list(reversed(groups["b"])), "a": groups["a"]})
    assert sum(1 for i in groups["a"] if side[i] == "calibration") == 5
    assert sum(1 for i in groups["b"] if side[i] == "calibration") == 2  # the odd one is test
    assert split(groups, seed=8) != side


def record(rid, outcome="rejected_unknown_option", error="Unknown options: --name"):
    return {"id": rid, "code": "aws widgets create-widget --name x", "target": "awscli==1.46.3",
            "run": {"level": "V1", "outcome": outcome, "error": error}}  # fmt: skip


class StubSIE:
    """Decide answers a fixed probability per record; Classify ranks doc_bug by `bug`."""

    def __init__(self, decide_by_code, bug_score):
        self.decide_by_code, self.bug_score = decide_by_code, bug_score
        self.questions = set()

    def decide(self, question, text):
        self.questions.add(question)
        return self.decide_by_code[text.split("Command:\n")[1]]

    def classify(self, text, labels):
        score = self.bug_score[text.split("Command:\n")[1]]
        other = [label for label in labels if label != LABELS["doc_bug"]]
        return sorted([(LABELS["doc_bug"], score), (other[0], 1 - score)], key=lambda x: -x[1])


def test_measure_scores_every_question_and_the_shipped_routing():
    records = {}
    for rid, code in (("bug1", "aws a"), ("bug2", "aws b"), ("ok1", "aws c"), ("ok2", "aws d")):
        records[rid] = record(rid) | {"code": code}
    truth = {"bug1": True, "bug2": True, "ok1": False, "ok2": False}
    side = {"bug1": "calibration", "ok1": "calibration", "bug2": "test", "ok2": "test"}
    # Decide backwards (doc bugs low), Classify right (doc bugs high).
    sie = StubSIE({"aws a": 0.3, "aws b": 0.4, "aws c": 0.6, "aws d": 0.7},
                  {"aws a": 0.9, "aws b": 0.8, "aws c": 0.2, "aws d": 0.1})  # fmt: skip
    result = measure(records, truth, side, sie, lookup=None)
    assert sie.questions == set(QUESTIONS.values())
    assert result["decide_auc"]["before_d70"] == {"calibration": 0.0, "test": 0.0}
    assert result["classify_doc_bug_auc"] == {"calibration": 1.0, "test": 1.0}
    assert result["decide_highest_on_a_doc_bug"] == 0.4
    assert result["records"] == {"calibration": {"doc_bugs": 1, "other": 1},
                                 "test": {"doc_bugs": 1, "other": 1}}  # fmt: skip
    # Classify says doc bug and the parser rejected it: repair. Otherwise a confident
    # other class is reported.
    assert result["routes"] == {
        "calibration|doc_bug|repair": 1,
        "calibration|other|report": 1,
        "test|doc_bug|repair": 1,
        "test|other|report": 1,
    }
    # Before D-70 Decide's low probability on the doc bugs (0.3, 0.4) kept them from repair.
    assert result["routes_before_d70"] == {
        "calibration|doc_bug|report": 1,
        "calibration|other|report": 1,
        "test|doc_bug|human": 1,
        "test|other|report": 1,
    }


def test_without_a_key_nothing_is_measured(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    monkeypatch.setattr("docproof.cli.load_env", lambda: None)
    out = tmp_path / "out.json"
    assert decide_check.main(["--scan", str(tmp_path / "scan.jsonl"), "--out", str(out)]) == 2
    assert "SIE_API_KEY is not set" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("missing", ["pairs", "scan"])
def test_an_unreadable_input_is_refused(monkeypatch, tmp_path, capsys, missing):
    monkeypatch.setenv("SIE_API_KEY", "test-key")
    monkeypatch.setattr("docproof.cli.load_env", lambda: None)
    (tmp_path / "pairs.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "scan.jsonl").write_text("", encoding="utf-8")
    (tmp_path / f"{missing}.jsonl").unlink()
    argv = ["--pairs", str(tmp_path / "pairs.jsonl"), "--scan", str(tmp_path / "scan.jsonl"),
            "--out", str(tmp_path / "out.json")]  # fmt: skip
    assert decide_check.main(argv) == 1
    assert not (tmp_path / "out.json").exists()
