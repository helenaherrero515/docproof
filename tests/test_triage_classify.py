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
    ERROR_CHARS,
    HUMAN_AT,
    LABELS,
    PARSER_REJECTIONS,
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
    """``classify`` ranks ``top`` first with ``score``. Triage never asks ``decide``
    (D-70), so the stub fails a test that does."""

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
    assert "A `doc_bug` goes to repair only when the tool's parser rejected the command" in doc
    assert "another class at 0.6 or more is reported, under 0.6 goes to a person" in doc
    assert "0.8 or more: repair. 0.4 to 0.8: human queue. Under 0.4: not a doc bug" in doc


def test_parser_rejections_are_outcomes_the_runner_can_return():
    from docproof.sandbox import levels

    source = Path(levels.__file__).read_text(encoding="utf-8")
    for outcome in PARSER_REJECTIONS:
        assert f'"{outcome}"' in source
    assert "rejected_url_param_fetch" not in PARSER_REJECTIONS  # the sandbox has no network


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


@pytest.mark.parametrize("top", CLASSES)
@pytest.mark.parametrize("score", [0.31, 0.59, 0.6, 0.97])
def test_classify_asks_classify_only(top, score):
    sie = StubSIE(top, score)
    assert classify(RECORD, sie) == {"class": top, "classify_score": score, "parser_rejected": True}
    assert [call[0] for call in sie.calls] == ["classify"]


def test_classify_reads_the_evidence_with_every_label():
    sie = StubSIE("doc_bug", 0.9)
    classify(RECORD, sie)
    ((_, text, labels),) = sie.calls
    assert text == evidence(RECORD)
    assert labels == list(LABELS.values())


@pytest.mark.parametrize(
    "run, rejected",
    [
        ({"outcome": "rejected_unknown_option", "error": "Unknown options: --name"}, True),
        ({"outcome": "rejected_param_validation", "error": "Invalid length"}, True),
        ({"outcome": "rejected_missing_required", "error": "required: --name"}, True),
        ({"outcome": "rejected_url_param_fetch", "error": "Unable to retrieve"}, False),
        ({"outcome": "needs_local_file", "error": "No such file"}, False),
        ({"outcome": "timeout", "error": "timed out"}, False),
        ({"error": "no outcome recorded"}, False),
    ],
)
def test_parser_rejected_is_the_run_outcome(run, rejected):
    record = {"code": RECORD["code"], "run": run}
    assert classify(record, StubSIE("doc_bug", 0.9))["parser_rejected"] is rejected


def test_the_result_is_a_valid_triage_section_with_no_rule():
    for sie in (StubSIE("emulator_gap", 0.8), StubSIE("doc_bug", 0.5)):
        section = classify(RECORD, sie)
        assert set(section) == {"class", "classify_score", "parser_rejected"}
        jsonschema.validate(section, SCHEMA["properties"]["triage"] | {"$defs": SCHEMA["$defs"]})


@pytest.mark.parametrize(
    "error", [SIEError("rate limit"), SIEUnavailable("SIE_API_KEY is not set")]
)
def test_a_failed_classify_call_propagates_and_is_never_a_class(error):
    sie = StubSIE("doc_bug", error)
    with pytest.raises(type(error)) as caught:
        classify(RECORD, sie)
    assert caught.value is error


# route


def section(triage_class, score=None, decide_p=None, rule=None, parser_rejected=None):
    built = {"class": triage_class, "classify_score": score, "decide_p": decide_p}
    if rule:
        built["rule"] = rule
    if parser_rejected is not None:
        built["parser_rejected"] = parser_rejected
    return built


@pytest.mark.parametrize(
    "triage_section, expected",
    [
        # What the table says: a probability (arms A0 and A1, or SIE before D-70) decides.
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
        # No probability and no rule: a doc bug needs the parser as its second witness.
        (section("needs_fixture", 0.6), "report"),
        (section("emulator_gap", 0.99), "report"),
        (section("needs_credentials", 0.59), "human"),
        (section("placeholder"), "human"),
        (section("doc_bug", 0.99), "human"),
        (section("doc_bug"), "human"),
        (section("doc_bug", 0.3, parser_rejected=True), "repair"),
        (section("doc_bug", 0.99, parser_rejected=False), "human"),
        (section("doc_bug", 0.99, parser_rejected="yes"), "human"),
        (section("placeholder", 0.9, parser_rejected=True), "report"),
        (section("placeholder", 0.5, parser_rejected=True), "human"),
        # A probability outranks the parser: the table still decides.
        (section("doc_bug", 0.9, 0.5, parser_rejected=True), "human"),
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


def test_only_a_doc_bug_with_a_second_witness_is_repaired():
    scores = [None, 0.0, 0.39, 0.4, 0.59, 0.6, 0.79, 0.8, 1.0]
    for triage_class in CLASSES:
        for score in scores:
            for decide_p in scores:
                for rule in (None, "some_rule"):
                    for parser in (None, False, True):
                        went = route(section(triage_class, score, decide_p, rule, parser))
                        if decide_p is not None:
                            sure = decide_p >= 0.8
                        else:
                            sure = bool(rule) or parser is True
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
    assert result == {"class": "doc_bug", "classify_score": 0.9, "parser_rejected": True}
    assert route(result) == "repair"
    assert [call for call, _ in seen] == ["extract"]  # Decide is not asked (D-70)
    assert "Unknown options: --name" in seen[0][1]
    assert classify(record, sie) == result and len(seen) == 1  # the second run is all cache
