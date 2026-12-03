"""Model triage: every branch of classify and route, with a stand-in for SIE.

No network and no SDK: ``StubSIE`` has the two methods of ``docproof.sie.SIE`` that triage
uses. One test at the end runs the golden record through the real wrapper.
"""

import json
from pathlib import Path

import jsonschema
import pytest

from docproof.sie import SIE, SIEError, SIEUnavailable
from docproof.triage import rules
from docproof.triage.classify import (
    CODE_CHARS,
    DECIDE_QUESTION,
    ERROR_CHARS,
    HUMAN_AT,
    LABELS,
    REPAIR_AT,
    SECOND_OPINION_BELOW,
    classify,
    evidence,
    route,
)
from docproof.triage.rules import CLASSES

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
GOLDEN = [
    json.loads(line)
    for line in (ROOT / "tests" / "golden" / "pilot_rejected.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
    if line.strip()
]
RECORD = {
    "code": 'aws omics create-share --resource-arn "arn:aws:omics:..." --name "my_Share-123"',
    "run": {
        "level": "V1",
        "outcome": "rejected_unknown_option",
        "error": "usage: aws [options] <command>\n\nUnknown options: --name, my_Share-123\n",
    },
}


class StubSIE:
    """``classify`` ranks ``top`` first with ``score``; ``decide`` answers ``decide_p``."""

    def __init__(self, top, score, decide_p=None):
        self.top, self.score, self.decide_p = top, score, decide_p
        self.calls = []

    def classify(self, text, labels):
        self.calls.append(("classify", text, list(labels)))
        if isinstance(self.score, Exception):
            raise self.score
        rest = [(label, 0.01) for label in labels if label != LABELS[self.top]]
        return [(LABELS[self.top], self.score), *rest]

    def decide(self, question, context):
        self.calls.append(("decide", question, context))
        if isinstance(self.decide_p, Exception):
            raise self.decide_p
        if self.decide_p is None:
            raise AssertionError("Decide was asked but should not have been")
        return self.decide_p


# Labels and thresholds


def test_there_is_one_label_text_per_triage_class():
    assert set(LABELS) == set(CLASSES)
    assert len(set(LABELS.values())) == len(CLASSES)


def test_label_texts_fit_what_the_model_accepts():
    for label in LABELS.values():
        assert 20 <= len(label) <= 128
        assert label == label.strip()


def test_thresholds_are_the_ones_in_the_orchestration_doc():
    doc = (ROOT / "docs" / "ORCHESTRATION.md").read_text(encoding="utf-8")
    assert (REPAIR_AT, HUMAN_AT, SECOND_OPINION_BELOW) == (0.8, 0.4, 0.6)
    assert "Top score under 0.6, or a top class of `doc_bug`, gets a Decide second opinion" in doc
    assert "0.8 or more: repair. 0.4 to 0.8: human queue. Under 0.4: not a doc bug" in doc
    assert DECIDE_QUESTION in doc


# The text the models read


def test_evidence_is_the_error_then_the_command():
    text = evidence(RECORD)
    assert text.index("Unknown options: --name") < text.index("aws omics create-share")
    assert text.startswith("Error:\n") and "\n\nCommand:\n" in text


def test_evidence_keeps_the_end_of_the_error_and_the_start_of_the_command():
    record = {
        "code": "aws s3api put-object " + "--metadata x=y " * 100 + "--the-end",
        "run": {"error": "usage: aws [options]\n" * 100 + "Unknown options: --bucket-name"},
    }
    text = evidence(record)
    assert "Unknown options: --bucket-name" in text
    assert "aws s3api put-object" in text and "--the-end" not in text
    assert len(text) <= ERROR_CHARS + CODE_CHARS + len("Error:\n\n\nCommand:\n")


def test_evidence_of_every_golden_row_stays_inside_the_budget():
    for row in GOLDEN:
        text = evidence({"code": row["cmd"], "run": {"error": row["err"]}})
        assert len(text) <= ERROR_CHARS + CODE_CHARS + 20
        assert row["err"].strip()[-40:] in text  # the message itself is at the end of stderr


@pytest.mark.parametrize("record", [{}, {"code": " ", "run": {"error": ""}}, {"run": None}])
def test_a_record_with_nothing_to_read_is_refused(record):
    with pytest.raises(ValueError, match="nothing to classify"):
        evidence(record)


def test_one_missing_half_is_named_not_hidden():
    assert "(no error text)" in evidence({"code": "aws s3 ls"})
    assert "(no command)" in evidence({"run": {"error": "boom"}})


# classify


def test_a_confident_class_that_is_not_a_doc_bug_needs_no_second_opinion():
    sie = StubSIE("needs_fixture", 0.93)
    assert classify(RECORD, sie) == {
        "class": "needs_fixture",
        "classify_score": 0.93,
        "decide_p": None,
    }
    assert [call[0] for call in sie.calls] == ["classify"]


def test_a_score_of_exactly_point_six_is_confident():
    sie = StubSIE("placeholder", SECOND_OPINION_BELOW)
    assert classify(RECORD, sie)["decide_p"] is None


@pytest.mark.parametrize("top", [c for c in CLASSES if c != "doc_bug"])
def test_an_unsure_class_gets_a_second_opinion(top):
    sie = StubSIE(top, 0.59, decide_p=0.2)
    assert classify(RECORD, sie) == {"class": top, "classify_score": 0.59, "decide_p": 0.2}
    assert [call[0] for call in sie.calls] == ["classify", "decide"]


@pytest.mark.parametrize("score", [0.31, 0.6, 0.97])
def test_a_doc_bug_always_gets_a_second_opinion(score):
    sie = StubSIE("doc_bug", score, decide_p=0.85)
    assert classify(RECORD, sie) == {"class": "doc_bug", "classify_score": score, "decide_p": 0.85}


def test_both_models_read_the_same_evidence_and_the_documented_question():
    sie = StubSIE("doc_bug", 0.9, decide_p=0.9)
    classify(RECORD, sie)
    (_, text, labels), (_, question, context) = sie.calls
    assert text == context == evidence(RECORD)
    assert labels == list(LABELS.values())
    assert question == "Would this fail for a reader who swapped in real values?"


def test_the_result_is_a_valid_triage_section_with_no_rule():
    for sie in (StubSIE("emulator_gap", 0.8), StubSIE("doc_bug", 0.5, decide_p=1.0)):
        section = classify(RECORD, sie)
        assert set(section) == {"class", "classify_score", "decide_p"}
        jsonschema.validate(section, SCHEMA["properties"]["triage"] | {"$defs": SCHEMA["$defs"]})


@pytest.mark.parametrize(
    "error", [SIEError("rate limit"), SIEUnavailable("SIE_API_KEY is not set")]
)
def test_a_failed_classify_call_propagates_and_is_never_a_class(error):
    sie = StubSIE("doc_bug", error)
    with pytest.raises(type(error)) as caught:
        classify(RECORD, sie)
    assert caught.value is error


def test_a_failed_decide_call_propagates_instead_of_a_half_filled_section():
    error = SIEError("the input is longer than the model reads")
    with pytest.raises(SIEError) as caught:
        classify(RECORD, StubSIE("doc_bug", 0.95, decide_p=error))
    assert caught.value is error


# route


def section(triage_class, score=None, decide_p=None, rule=None):
    built = {"class": triage_class, "classify_score": score, "decide_p": decide_p}
    if rule:
        built["rule"] = rule
    return built


@pytest.mark.parametrize(
    "triage_section, expected",
    [
        # What the table says: Decide's probability decides.
        (section("doc_bug", 0.9, 0.8), "repair"),
        (section("doc_bug", 0.9, 1.0), "repair"),
        (section("doc_bug", 0.45, 0.92), "repair"),
        (section("doc_bug", 0.9, 0.79), "human"),
        (section("doc_bug", 0.9, 0.4), "human"),
        (section("doc_bug", 0.9, 0.39), "report"),
        (section("doc_bug", 0.3, 0.0), "report"),
        (section("placeholder", 0.5, 0.39), "report"),
        (section("placeholder", 0.5, 0.4), "human"),
        (section("needs_fixture", 0.5, 0.79), "human"),
        # Decide says doc bug, Classify says something else: the models disagree.
        (section("placeholder", 0.55, 0.95), "human"),
        (section("environment_or_harness", 0.2, 0.8), "human"),
        # No Decide probability and no rule: never repair.
        (section("needs_fixture", 0.6), "report"),
        (section("emulator_gap", 0.99), "report"),
        (section("needs_credentials", 0.59), "human"),
        (section("placeholder"), "human"),
        (section("doc_bug", 0.99), "human"),
        (section("doc_bug"), "human"),
        # Decided by a rule, so no scores at all.
        (section("needs_fixture", rule="missing_paramfile"), "report"),
        (section("placeholder", rule="placeholder_min_length"), "report"),
        # A rule fires only when the error leaves one reading, so its doc bugs are repaired.
        (section("doc_bug", rule="slash_continuation"), "repair"),
        (section("doc_bug", rule="option_not_in_model"), "repair"),
    ],
)
def test_route(triage_section, expected):
    assert route(triage_section) == expected


def test_only_a_doc_bug_a_rule_or_a_high_decide_probability_stands_behind_is_repaired():
    scores = [None, 0.0, 0.39, 0.4, 0.59, 0.6, 0.79, 0.8, 1.0]
    for triage_class in CLASSES:
        for score in scores:
            for decide_p in scores:
                for rule in (None, "some_rule"):
                    went = route(section(triage_class, score, decide_p, rule))
                    sure = bool(rule) if decide_p is None else decide_p >= 0.8
                    wanted = triage_class == "doc_bug" and sure
                    assert (went == "repair") is wanted
                    assert went in ("repair", "human", "report")


def test_route_reads_what_the_rules_return():
    for row in GOLDEN:
        decided = rules.classify(
            {"code": row["cmd"], "run": {"outcome": row["outcome"], "error": row["err"]}}
        )
        if decided is not None:
            assert route(decided) == ("repair" if decided["class"] == "doc_bug" else "report")


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"class": None},
        {"class": "not_a_class", "decide_p": 0.9},
        section("doc_bug", 0.9, float("nan")),
        section("doc_bug", 0.9, 1.5),
        section("doc_bug", 0.9, -0.1),
        section("doc_bug", 0.9, True),
        section("doc_bug", 0.9, "0.9"),
        section("placeholder", float("nan")),
        section("placeholder", 7),
    ],
)
def test_route_refuses_a_section_it_cannot_read(bad):
    with pytest.raises(ValueError):
        route(bad)


# With the real wrapper


def test_the_golden_record_goes_through_the_real_wrapper_to_repair():
    pytest.importorskip("sie_sdk")
    from sie_sdk.client._shared import parse_extract_results
    from sie_sdk.systemone import system_one_result

    record = json.loads(
        (ROOT / "tests" / "golden" / "omics_create_share.record.json").read_text(encoding="utf-8")
    )
    seen = []

    class Client:
        def extract(self, model, items, *, labels=None, options=None, provision_timeout_s=None):
            seen.append(("extract", items["text"]))
            rows = [{"label": label, "score": 0.02} for label in labels]
            rows[labels.index(LABELS["doc_bug"])]["score"] = 0.9
            return parse_extract_results([{"classifications": rows}])[0]

        def system_one(self, model, state, questions, *, provision_timeout_s=None):
            seen.append(("system_one", state))
            answer = {"q": {"type": "noul", "noul": 0.88, "answer": True, "confidence": 0.76}}
            return system_one_result(model, parse_extract_results([{"data": answer}])[0], questions)

    sie = SIE(Client())
    result = classify(record, sie)
    assert result == {"class": "doc_bug", "classify_score": 0.9, "decide_p": 0.88}
    assert route(result) == "repair"
    assert "Unknown options: --name" in seen[0][1] and seen[0][1] == seen[1][1]
    assert classify(record, sie) == result and len(seen) == 2  # the second run is all cache
