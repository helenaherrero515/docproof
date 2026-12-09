"""The metrics of docs/EVALUATION.md: Wilson intervals, each metric on records built by
hand, what is reported when an input is missing, a fix that claims more than its rerun
showed, and the Markdown and SVG that carry the numbers."""

import csv
import json
import re
import xml.etree.ElementTree as ElementTree

import pytest

from docproof.eval import metrics
from docproof.eval.label import COLUMNS, load_labels
from docproof.eval.metrics import (
    NOT_MEASURED,
    RATE_METRICS,
    REVIEW_COLUMNS,
    TARGETS,
    abstention_quality,
    chart_svg,
    cost_and_speed,
    false_fix_rate,
    load_reviews,
    maintainer_agreement,
    rate,
    summarize,
    to_markdown,
    triage_accuracy,
    verified_fix_rate,
    wilson,
    write_results,
)
from docproof.report.json_report import verified_level

TARGET = "awscli==1.46.3"
SVG = "{http://www.w3.org/2000/svg}"
HOSTILE = '<script>alert("x")</script> | `tick` @someone [link](http://x) & more'


def failure(snippet_id, triage_class="doc_bug", **sections):
    """A command that failed V1. `triage_class` of None leaves it undecided."""
    record = {
        "id": snippet_id,
        "source": {"file": snippet_id.split("#")[0], "line": 5},
        "target": TARGET,
        "kind": "command",
        "language": "bash",
        "code": "aws widgets create-widget --name bolt",
        "run": {"level": "V1", "outcome": "rejected_unknown_option", "error": "Unknown options"},
    }
    if triage_class is not None:
        record["triage"] = {
            "class": triage_class,
            "classify_score": None,
            "decide_p": None,
            "rule": "some_rule",
        }
    record.update(sections)
    return record


def repaired(snippet_id, claimed="V1", proven="V1", cost=None, triage_class="doc_bug"):
    """A failure with a fix: `claimed` is `fix.level`, `proven` is what the rerun showed."""
    return failure(
        snippet_id,
        triage_class,
        repair={"status": "fixed", "reason": "", "attempts": 1, "cost": cost or {}},
        fix={"code": "aws widgets create-widget --widget-name bolt", "level": claimed},
        verify={"level": proven, "runs": []},
    )


def gave_up(snippet_id, cost=None):
    return failure(
        snippet_id,
        repair={"status": "needs_human", "reason": "not sure", "attempts": 2, "cost": cost or {}},
    )


def hand(triage_class, doc_bug=None, target=TARGET):
    """One row of the label CSV, as `load_labels` returns it."""
    answer = doc_bug or ("yes" if triage_class == "doc_bug" else "no")
    return {"class": triage_class, "doc_bug": answer, "note": "", "target": target, "outcome": ""}


def labels_of(**rows):
    return {snippet_id: {"id": snippet_id, **row} for snippet_id, row in rows.items()}


def review(snippet_id, kind, agree, note=""):
    return {"id": snippet_id, "kind": kind, "agree": agree, "note": note}


def measured(**rates):
    """Results in which the named metrics hold `rate(k, n)` and nothing else is measured."""
    results = summarize([])
    for name, (k, n) in rates.items():
        results["metrics"][name].update(rate(k, n))
    return results


def table_row(markdown, label):
    """The cells of the table row that starts with `label`."""
    line = next(line for line in markdown.splitlines() if line.startswith(f"| {label} |"))
    return [cell.strip() for cell in line.strip("|").split(" | ")]


# Wilson intervals


def test_wilson_gives_the_interval_quoted_in_the_evaluation_doc():
    low, high = wilson(10, 800)
    assert round(low * 100, 2) == 0.68
    assert round(high * 100, 2) == 2.29


def test_wilson_at_the_edges():
    low, high = wilson(0, 20)
    assert low == 0.0
    assert 0.0 < high < 0.2
    low, high = wilson(20, 20)
    assert high == 1.0
    assert 0.8 < low < 1.0
    assert wilson(0, 0) == (0.0, 1.0)
    assert wilson(1, 1) == (pytest.approx(0.2065, abs=1e-4), 1.0)


def test_wilson_is_symmetric_and_narrows_with_n():
    low, high = wilson(30, 100)
    mirrored_low, mirrored_high = wilson(70, 100)
    assert low == pytest.approx(1 - mirrored_high)
    assert high == pytest.approx(1 - mirrored_low)
    wide, narrow = wilson(5, 10), wilson(500, 1000)
    assert narrow[1] - narrow[0] < wide[1] - wide[0]
    assert wilson(5, 10, z=2.576)[0] < wide[0]


@pytest.mark.parametrize(("successes", "n"), [(-1, 10), (11, 10), (0, -1), (1, 0)])
def test_wilson_refuses_counts_that_make_no_rate(successes, n):
    with pytest.raises(ValueError, match="successes"):
        wilson(successes, n)


def test_rate_carries_the_counts_the_share_and_the_interval():
    assert rate(10, 800) == {"k": 10, "n": 800, "rate": 0.0125, "low": 0.006804, "high": 0.022856}
    assert rate(0, 0) == {"k": 0, "n": 0, "rate": None, "low": 0.0, "high": 1.0}
    assert rate(3, 3)["high"] == 1.0
    assert rate(0, 3)["low"] == 0.0


# Triage accuracy


def test_triage_accuracy_scores_the_class_and_the_doc_bug_answer():
    records = [
        failure("a#0", "doc_bug"),
        failure("b#0", "doc_bug"),
        failure("c#0", "placeholder"),
        failure("d#0", "needs_fixture"),
        failure("e#0", "placeholder"),
        failure("f#0", "doc_bug"),
    ]
    labels = labels_of(
        **{
            "a#0": hand("doc_bug"),
            "b#0": hand("doc_bug"),
            "c#0": hand("placeholder"),
            "d#0": hand("placeholder"),  # wrong class, right answer on doc bug
            "e#0": hand("doc_bug"),  # a doc bug triage missed
            "f#0": hand("needs_fixture"),  # a false alarm
        }
    )
    result = triage_accuracy(records, labels)
    assert result["class_accuracy"] == rate(3, 6)
    assert {key: result[key] for key in rate(0, 0)} == rate(3, 6)  # the headline
    assert result["doc_bug_accuracy"] == rate(4, 6)
    assert result["precision"] == rate(2, 3)
    assert result["recall"] == rate(2, 3)
    assert result["doc_bug_counts"] == {
        "tp": 2,
        "fp": 1,
        "fn": 1,
        "tn": 2,
        "undecided_doc_bug": 0,
        "undecided_other": 0,
    }
    assert result["confusion"] == {
        "doc_bug": {"doc_bug": 2, "placeholder": 1},
        "placeholder": {"placeholder": 1, "needs_fixture": 1},
        "needs_fixture": {"doc_bug": 1},
    }
    assert result["of_decided"]["class_accuracy"] == result["class_accuracy"]
    assert (result["labels"], result["no_triage"], result["no_record"]) == (6, 0, 0)


def test_a_failure_with_no_triage_counts_as_not_labeled_correctly():
    records = [
        failure("a#0", "doc_bug"),
        failure("b#0", None),  # undecided, and a person says doc bug
        failure("c#0", None),  # undecided, and a person says placeholder
        {"id": "d#0", "kind": "command", "code": "aws s3 ls", "triage": "not a mapping"},
    ]
    labels = labels_of(
        **{
            "a#0": hand("doc_bug"),
            "b#0": hand("doc_bug"),
            "c#0": hand("placeholder"),
            "d#0": hand("placeholder"),
        }
    )
    result = triage_accuracy(records, labels)
    assert result["no_triage"] == 3
    assert result["class_accuracy"] == rate(1, 4)
    assert result["doc_bug_accuracy"] == rate(1, 4)
    assert result["recall"] == rate(1, 2)  # the undecided doc bug is a miss
    assert result["precision"] == rate(1, 1)
    assert result["confusion"]["doc_bug"] == {"doc_bug": 1, "undecided": 1}
    assert result["confusion"]["placeholder"] == {"undecided": 2}
    assert result["of_decided"] == {
        "class_accuracy": rate(1, 1),
        "doc_bug_accuracy": rate(1, 1),
        "recall": rate(1, 1),
    }


def test_labels_that_do_not_fit_the_records_are_left_out_and_counted():
    records = [failure("a#0", "doc_bug"), failure("b#0", "doc_bug"), failure("c#0", "doc_bug")]
    labels = labels_of(
        **{
            "a#0": hand("doc_bug"),
            "gone#0": hand("doc_bug"),  # not in this scan
            "b#0": hand("doc_bug", target="awscli==2.43.2"),  # labeled under another version
            "c#0": hand("something else"),  # not one of the six classes
        }
    )
    result = triage_accuracy(records, labels)
    assert result["n"] == 1
    assert result["labels"] == 4
    assert result["no_record"] == 1
    assert result["other_target"] == 1
    assert result["unreadable_labels"] == 1
    # A label or a record that names no target cannot be for another one.
    no_target = labels_of(**{"b#0": hand("doc_bug", target="")})
    assert triage_accuracy(records, no_target)["other_target"] == 0
    bare = [{"id": "b#0", "kind": "command", "code": "aws s3 ls"}]
    assert triage_accuracy(bare, labels_of(**{"b#0": hand("doc_bug")}))["no_triage"] == 1


def test_the_doc_bug_column_is_the_truth_for_the_yes_or_no_rates():
    # A person can call a placeholder failure a doc bug all the same: the column decides.
    records = [failure("a#0", "doc_bug")]
    result = triage_accuracy(records, labels_of(**{"a#0": hand("placeholder", doc_bug="yes")}))
    assert result["class_accuracy"] == rate(0, 1)
    assert result["doc_bug_accuracy"] == rate(1, 1)
    # A row without the column falls back on its class.
    bare = {"a#0": {"id": "a#0", "class": "doc_bug"}}
    assert triage_accuracy(records, bare)["recall"] == rate(1, 1)


def test_triage_accuracy_reads_the_label_file_as_written(tmp_path):
    path = tmp_path / "labels.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerow({"id": "a#0", **hand("doc_bug")})
        writer.writerow({"id": "b#0", **hand("placeholder")})
    records = [failure("a#0", "doc_bug"), failure("b#0", "doc_bug")]
    result = triage_accuracy(records, load_labels(path))
    assert result["class_accuracy"] == rate(1, 2)
    assert result["precision"] == rate(1, 2)


def test_triage_accuracy_with_no_labels_measures_nothing():
    result = triage_accuracy([failure("a#0")], {})
    assert result["n"] == 0
    assert result["rate"] is None
    assert result["confusion"] == {}


# Verified fix rate


def test_verified_fix_rate_counts_fixes_on_triaged_doc_bugs():
    records = [
        repaired("a#0"),
        repaired("b#0", claimed="V2", proven="V2"),
        gave_up("c#0"),
        failure("d#0"),  # a doc bug nobody tried to repair
        failure("e#0", "placeholder"),
        {"id": "a#output0", "kind": "output", "code": "{}"},
    ]
    result = verified_fix_rate(records)
    assert {key: result[key] for key in rate(0, 0)} == rate(2, 4)
    assert result["by_level"] == {"V1": 1, "V2": 1}
    assert result["unverified_fixes"] == 0
    assert result["fixes_outside_triage"] == 0
    assert result["labeled"] is None


def test_a_fix_that_claims_more_than_its_rerun_showed_counts_at_the_lower_level():
    overclaim = repaired("a#0", claimed="V2", proven="V1")
    assert verified_level(overclaim) == "V1"
    result = verified_fix_rate([overclaim])
    assert result["by_level"] == {"V1": 1}
    assert result["k"] == 1


def test_a_fix_that_nothing_proved_to_v1_is_not_a_fix():
    records = [
        repaired("a#0", claimed="V1", proven="V0"),  # the rerun only parsed it
        repaired("b#0", claimed="V1", proven=None),  # the rerun passed nothing
        repaired("c#0", claimed="V0", proven="V0"),
        failure("d#0", repair={"status": "needs_human"}, fix={"code": "aws x", "level": "V1"}),
        failure("e#0", fix={"code": "aws x", "level": "V9"}),
    ]
    result = verified_fix_rate(records)
    assert {key: result[key] for key in rate(0, 0)} == rate(0, 5)
    assert result["by_level"] == {}
    assert result["unverified_fixes"] == 5
    assert cost_and_speed(records)["verified_fixes"] == 0


def test_a_fix_on_a_record_triage_did_not_call_a_doc_bug_is_never_counted():
    records = [
        repaired("a#0", triage_class="placeholder"),
        repaired("b#0", triage_class=None),
        repaired("c#0"),
    ]
    result = verified_fix_rate(records)
    assert {key: result[key] for key in rate(0, 0)} == rate(1, 1)
    assert result["fixes_outside_triage"] == 2
    assert cost_and_speed(records)["verified_fixes"] == 1


def test_verified_fix_rate_over_the_doc_bugs_a_person_labeled():
    records = [
        repaired("a#0"),  # a real doc bug, fixed
        failure("b#0", "placeholder"),  # a real doc bug that triage missed
        repaired("c#0"),  # fixed, but a person says it was no doc bug
        gave_up("d#0"),  # a real doc bug, not fixed
        repaired("e#0", triage_class="placeholder"),  # real, "fixed" outside triage
    ]
    labels = labels_of(
        **{
            "a#0": hand("doc_bug"),
            "b#0": hand("doc_bug"),
            "c#0": hand("placeholder"),
            "d#0": hand("doc_bug"),
            "e#0": hand("doc_bug"),
            "gone#0": hand("doc_bug"),
        }
    )
    result = verified_fix_rate(records, labels)
    assert {key: result[key] for key in rate(0, 0)} == rate(2, 3)
    assert {key: result["labeled"][key] for key in rate(0, 0)} == rate(1, 4)
    assert result["labeled"]["no_record"] == 1


def test_verified_fix_rate_with_no_doc_bugs_measures_nothing():
    result = verified_fix_rate([failure("a#0", "placeholder"), failure("b#0", None)])
    assert (result["n"], result["rate"]) == (0, None)


def test_a_scan_that_never_went_through_fix_measures_no_fix_rate():
    # Triage called two failures doc bugs, but no record has a repair or a fix: the file
    # is a scan, and 0 of 2 would be read as two failed repairs.
    records = [failure("a#0"), failure("b#0"), failure("c#0", "placeholder")]
    labels = labels_of(**{"a#0": hand("doc_bug"), "b#0": hand("doc_bug")})
    result = verified_fix_rate(records, labels)
    assert (result["n"], result["rate"], result["repair_ran"]) == (0, None, False)
    assert (result["labeled"]["n"], result["labeled"]["rate"]) == (0, None)
    table = metrics.to_markdown(metrics.summarize(records, labels=labels))
    assert "Verified fix rate: not measured. It needs a records file that `docproof fix`" in table
    assert verified_fix_rate([*records, gave_up("d#0")])["repair_ran"] is True


def test_the_arm_notes_say_which_model_calls_failed():
    arms = {
        "A1": {"snippets": 106, "triage": {"errors": 103}, "repair": {"sessions": 0}},
        "A2": {
            "snippets": 106,
            "triage": {"errors": 0},
            "repair": {"sessions": 28},
            "metrics": {"verified_fix_rate": {"k": 0, "n": 40, "model_unavailable": 28}},
        },
        "A0": {"snippets": 106, "triage": {"errors": 0}, "repair": {"sessions": 3}},
    }
    table = metrics.to_markdown(metrics.summarize([], arms=arms))
    assert "- `A1`: 103 of 106 triage calls got no usable answer" in table
    assert "- `A2`: 28 of 28 repair sessions were not attempted" in table
    assert "`A0`:" not in table


def refused(snippet_id, attempts=0):
    """A doc bug whose repair session the model API refused (a 429, say)."""
    reason = "the model call failed: ClientError: 429 RESOURCE_EXHAUSTED"
    repair = {"status": "failed", "reason": reason, "attempts": attempts, "cost": {}}
    if attempts == 0:
        repair["model_unavailable"] = True
    return failure(snippet_id, repair=repair)


def test_a_doc_bug_the_model_api_refused_is_counted_apart_not_as_missed():
    records = [repaired("a#0"), gave_up("b#0"), refused("c#0"), refused("d#0")]
    result = verified_fix_rate(records)
    assert {key: result[key] for key in rate(0, 0)} == rate(1, 2)
    assert result["model_unavailable"] == 2
    labels = labels_of(**{name: hand("doc_bug") for name in ("a#0", "b#0", "c#0")})
    labeled = verified_fix_rate(records, labels)["labeled"]
    assert {key: labeled[key] for key in rate(0, 0)} == rate(1, 2)


def test_a_session_cut_off_after_a_proposal_still_counts_as_not_fixed():
    result = verified_fix_rate([refused("a#0", attempts=1)])
    assert {key: result[key] for key in rate(0, 0)} == rate(0, 1)
    assert result["model_unavailable"] == 0


def test_the_table_says_why_doc_bugs_were_left_out_of_the_fix_rate():
    table = metrics.to_markdown(metrics.summarize([refused("a#0"), refused("b#0")]))
    assert "2 doc bugs were not attempted because the model API refused" in table
    assert "It needs a records file in which triage called" not in table
    row = next(line for line in table.splitlines() if "Verified fix rate (triaged" in line)
    assert "not measured" in row


# Maintainer agreement


def test_maintainer_agreement_over_fixes_produced_and_over_all_pairs():
    scored = [
        {"id": "p1", "agreed": True, "how": "canonical"},
        {"id": "p2", "agreed": True, "how": "canonical"},
        {"id": "p3", "agreed": True, "how": "request"},
        {"id": "p4", "agreed": True, "how": "judged"},
        {"id": "p5", "agreed": False, "how": "judged"},
        {"id": "p6", "agreed": False, "how": None},
        {"id": "p7", "agreed": None, "how": None},
        {"id": "p8", "agreed": None, "how": None},
    ]
    result = maintainer_agreement(scored)
    assert {key: result[key] for key in rate(0, 0)} == rate(4, 6)
    assert result["of_fixes_produced"] == rate(4, 6)
    assert result["of_all_pairs"] == rate(4, 8)
    assert (result["pairs"], result["fixes_produced"], result["no_fix"]) == (8, 6, 2)
    assert result["by_how"] == {"canonical": 2, "request": 1, "judged": 1}
    assert result["disagreed_by_how"] == {"canonical": 0, "request": 0, "judged": 1, "unstated": 1}


def test_an_unsure_judge_is_a_fix_that_does_not_agree_not_a_missing_fix():
    scored = [
        {"id": "p1", "agreed": True, "how": "canonical"},
        {"id": "p2", "agreed": None, "how": "judged"},
        {"id": "p3", "agreed": None, "how": None},
    ]
    result = maintainer_agreement(scored)
    assert {key: result[key] for key in rate(0, 0)} == rate(1, 2)
    assert result["of_all_pairs"] == rate(1, 3)
    assert (result["fixes_produced"], result["no_fix"], result["judge_unsure"]) == (2, 1, 1)
    assert result["disagreed_by_how"]["judged"] == 0  # unsure is not a judged disagreement


def test_maintainer_agreement_counts_only_true_and_false_as_answers():
    scored = [
        {"id": "p1", "agreed": True, "how": "a method nobody defined"},
        {"id": "p2", "agreed": "yes", "how": "canonical"},
        {"id": "p3", "agreed": 1, "how": "canonical"},
        "not a pair",
    ]
    result = maintainer_agreement(scored)
    assert {key: result[key] for key in rate(0, 0)} == rate(1, 1)
    assert result["unreadable"] == 3
    assert result["by_how"] == {"canonical": 0, "request": 0, "judged": 0, "unstated": 1}


def test_maintainer_agreement_with_no_pairs_measures_nothing():
    result = maintainer_agreement([])
    assert (result["n"], result["rate"], result["of_all_pairs"]["n"]) == (0, None, 0)


# The review file, false fix rate and abstention quality


def write_reviews(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_load_reviews_reads_the_csv_and_a_missing_file_is_no_reviews(tmp_path):
    path = tmp_path / "reviews.csv"
    write_reviews(
        path,
        [
            review("a#0", "fix", "yes"),
            review("b#0", "fix", "no", 'drops "--dry-run", so it now deletes'),
            review("", "fix", "no"),
            review("c#0", "abstention", "yes"),
        ],
    )
    reviews = load_reviews(path)
    assert [row["id"] for row in reviews] == ["a#0", "b#0", "c#0"]
    assert reviews[1]["note"] == 'drops "--dry-run", so it now deletes'
    assert load_reviews(tmp_path / "none.csv") == []
    assert false_fix_rate(reviews)["ids"] == ["b#0"]


def test_false_fix_rate_is_the_fixes_a_person_says_changed_the_snippet():
    reviews = [
        review("a#0", "fix", "yes"),
        review("b#0", "fix", "no"),
        review("c#0", "fix", "Yes "),
        review("d#0", "fix", "N"),
        review("e#0", "abstention", "no"),  # not a fix: no part of this rate
    ]
    result = false_fix_rate(reviews)
    assert {key: result[key] for key in rate(0, 0)} == rate(2, 4)
    assert result["ids"] == ["b#0", "d#0"]
    assert (result["unreadable"], result["other_kind"]) == (0, 0)


def test_abstention_quality_is_the_not_sure_cases_a_person_agrees_with():
    reviews = [
        review("a#0", "abstention", "yes"),
        review("b#0", "abstention", "yes"),
        review("c#0", "abstention", "no"),
        review("d#0", "fix", "no"),
    ]
    result = abstention_quality(reviews)
    assert {key: result[key] for key in rate(0, 0)} == rate(2, 3)


def test_review_rows_that_cannot_be_read_are_counted_not_guessed():
    reviews = [
        review("a#0", "fix", "maybe"),
        review("b#0", "fix", ""),
        review("c#0", "fixes", "no"),  # a kind that is neither
        review("d#0", "fix", "no"),
        review("d#0", "fix", "yes"),  # answered twice: the last row wins
        "not a row",
    ]
    result = false_fix_rate(reviews)
    assert {key: result[key] for key in rate(0, 0)} == rate(0, 1)
    assert result["unreadable"] == 2
    assert result["other_kind"] == 2
    assert abstention_quality(reviews)["n"] == 0


# Cost and speed


def cost(usd=0.02, **more):
    numbers = {
        "usd": usd,
        "turns": 4,
        "input_tokens": 9000,
        "output_tokens": 600,
        "thinking_tokens": 200,
        "cached_input_tokens": 3000,
        "seconds": 20.0,
    }
    numbers.update(more)
    return numbers


def test_cost_and_speed_totals_every_session_and_divides_by_the_verified_fixes():
    records = [
        repaired("a#0", cost=cost(usd=0.02)),
        repaired("b#0", cost=cost(usd=0.03, seconds=30.0)),
        gave_up("c#0", cost=cost(usd=0.05, input_tokens=12000, seconds=40.0)),
        failure("d#0"),  # no repair session
    ]
    result = cost_and_speed(records)
    assert (result["n"], result["sessions"], result["verified_fixes"]) == (3, 3, 2)
    assert result["totals"] == {
        "usd": 0.1,
        "turns": 12,
        "input_tokens": 30000,
        "output_tokens": 1800,
        "thinking_tokens": 600,
        "cached_input_tokens": 9000,
        "seconds": 90.0,
        "tokens": 31800,
    }
    # The session that fixed nothing was paid for too.
    assert result["per_verified_fix"]["usd"] == 0.05
    assert result["per_verified_fix"]["tokens"] == 15900
    assert result["per_verified_fix"]["seconds"] == 45.0
    assert result["sessions_without_price"] == 0
    assert set(result["sessions_without"].values()) == {0}


def test_a_session_with_no_price_makes_the_dollar_total_unknown_not_smaller():
    records = [
        repaired("a#0", cost=cost(usd=0.02)),
        repaired("b#0", cost=cost(usd=None)),  # the model's price is unknown
        repaired("c#0", cost={"turns": 2}),  # the key is not there at all
    ]
    result = cost_and_speed(records)
    assert result["totals"]["usd"] is None
    assert result["per_verified_fix"]["usd"] is None
    assert result["sessions_without_price"] == 2
    assert result["known"]["usd"] == 0.02
    # The same holds for every number: one session without it and there is no total.
    assert result["totals"]["input_tokens"] is None
    assert result["totals"]["tokens"] is None
    assert result["sessions_without"]["input_tokens"] == 1
    assert result["known"]["input_tokens"] == 18000
    assert result["totals"]["turns"] == 10


def test_cost_numbers_that_are_not_amounts_count_as_missing():
    odd = {"usd": float("inf"), "turns": True, "input_tokens": -5, "output_tokens": "600"}
    result = cost_and_speed(
        [repaired("a#0", cost=odd), failure("b#0", repair={"status": "failed"})]
    )
    assert result["sessions"] == 2
    assert result["totals"] == dict.fromkeys(result["totals"])
    assert result["known"] == dict.fromkeys(result["known"])
    assert result["sessions_without_price"] == 2
    json.dumps(result, allow_nan=False)


def test_cost_and_speed_with_no_sessions_or_no_fixes():
    nothing = cost_and_speed([failure("a#0")])
    assert (nothing["n"], nothing["verified_fixes"]) == (0, 0)
    assert nothing["totals"]["usd"] is None
    assert nothing["per_verified_fix"]["usd"] is None
    no_fix = cost_and_speed([gave_up("a#0", cost=cost(usd=0.04))])
    assert no_fix["totals"]["usd"] == 0.04
    assert no_fix["per_verified_fix"] == dict.fromkeys(no_fix["per_verified_fix"])


# The summary


def test_summarize_without_inputs_has_every_metric_with_n_zero_and_what_it_needs():
    results = summarize([])
    assert set(results["metrics"]) == set(TARGETS)
    for name, metric in results["metrics"].items():
        assert metric["n"] == 0, name
        assert metric.get("rate") is None, name
        assert metric["missing"], name
        assert metric["target"] == TARGETS[name]
    assert "docproof label" in results["metrics"]["triage_accuracy"]["missing"]
    assert "backtest" in results["metrics"]["maintainer_agreement"]["missing"]
    assert "review CSV" in results["metrics"]["false_fix_rate"]["missing"]
    assert "review CSV" in results["metrics"]["abstention_quality"]["missing"]
    assert "arms" not in results
    json.dumps(results, allow_nan=False)


def test_summarize_measures_what_it_is_given():
    records = [repaired("a#0", cost=cost()), gave_up("b#0", cost=cost()), failure("c#0", None)]
    results = summarize(
        records,
        labels=labels_of(**{"a#0": hand("doc_bug"), "c#0": hand("placeholder")}),
        scored=[{"id": "p1", "agreed": True, "how": "canonical"}],
        reviews=[review("a#0", "fix", "yes"), review("b#0", "abstention", "yes")],
    )
    measured_metrics = results["metrics"]
    assert all("missing" not in metric for metric in measured_metrics.values())
    assert measured_metrics["triage_accuracy"]["k"] == 1
    assert measured_metrics["triage_accuracy"]["n"] == 2
    assert measured_metrics["verified_fix_rate"]["rate"] == 0.5
    assert measured_metrics["verified_fix_rate"]["labeled"]["n"] == 1
    assert measured_metrics["maintainer_agreement"]["rate"] == 1.0
    assert measured_metrics["false_fix_rate"]["rate"] == 0.0
    assert measured_metrics["abstention_quality"]["rate"] == 1.0
    assert measured_metrics["cost_and_speed"]["per_verified_fix"]["usd"] == 0.04
    assert measured_metrics["false_fix_rate"]["target"]["better"] == "lower"


def test_summarize_passes_the_arms_through_untouched():
    arms = {"A0": {"anything": [1, 2, 3]}, "A2": {"metrics": {}}}
    before = json.dumps(arms)
    results = summarize([], arms=arms)
    assert results["arms"] is arms
    assert json.dumps(arms) == before


def test_summarize_does_not_change_the_records():
    records = [repaired("a#0", cost=cost())]
    before = json.dumps(records)
    summarize(records, labels=labels_of(**{"a#0": hand("doc_bug")}))
    assert json.dumps(records) == before


# The Markdown table


def test_the_table_shows_each_rate_with_its_interval_n_and_target():
    results = measured(triage_accuracy=(176, 200), false_fix_rate=(1, 30))
    markdown = to_markdown(results)
    assert table_row(markdown, "Triage accuracy (class)") == [
        "Triage accuracy (class)",
        "88.0% (82.8% to 91.8%)",
        "200",
        "85% or better",
    ]
    assert table_row(markdown, "False fix rate") == [
        "False fix rate",
        "3.3% (0.6% to 16.7%)",
        "30",
        "Under 5%",
    ]
    assert markdown.endswith("|\n") or markdown.endswith(".\n")


def test_the_table_never_prints_a_rate_for_n_zero():
    markdown = to_markdown(summarize([]))
    rows = [line for line in markdown.splitlines() if line.startswith("| ")][2:]
    assert len(rows) == 13
    for row in rows:
        cells = [cell.strip() for cell in row.strip("|").split(" | ")]
        assert cells[1] == NOT_MEASURED, row
        assert cells[2] == "0", row
        assert not re.search(r"\d%", cells[1]), row
    assert "- Triage accuracy: not measured. It needs the hand-label CSV" in markdown
    assert "- Cost and speed: not measured." in markdown


def test_the_table_reads_not_measured_for_a_rate_it_cannot_trust():
    results = summarize([])
    # A results file edited by hand: a share with no n, and text where a number belongs.
    results["metrics"]["triage_accuracy"].update({"n": 0, "rate": 0.99, "low": 0.9, "high": 1.0})
    results["metrics"]["false_fix_rate"].update({"k": 1, "n": 30, "rate": HOSTILE})
    results["metrics"]["abstention_quality"].update({"k": 5, "n": "many", "rate": 0.5})
    markdown = to_markdown(results)
    assert "99.0%" not in markdown
    for label in ("Triage accuracy (class)", "False fix rate", "Abstention quality"):
        assert table_row(markdown, label)[1] == NOT_MEASURED


def test_the_table_carries_the_cost_per_verified_fix_and_says_when_a_price_is_missing():
    priced = summarize([repaired("a#0", cost=cost(usd=0.0312)), gave_up("b#0", cost=cost(usd=0))])
    markdown = to_markdown(priced)
    assert table_row(markdown, "Dollars per verified fix")[1:3] == ["$0.0312", "1"]
    assert table_row(markdown, "Tokens per verified fix")[1] == "19,200"
    assert table_row(markdown, "Seconds per verified fix")[1] == "40.0"
    unpriced = summarize([repaired("a#0", cost=cost(usd=None)), repaired("b#0", cost=cost())])
    markdown = to_markdown(unpriced)
    assert table_row(markdown, "Dollars per verified fix")[1] == NOT_MEASURED
    assert "$" not in markdown
    assert "- Dollars: 1 of 2 repair sessions reported no price" in markdown


def test_the_table_says_how_many_labels_were_undecided_or_left_out():
    records = [failure("a#0", "doc_bug"), failure("b#0", None)]
    labels = labels_of(
        **{"a#0": hand("doc_bug"), "b#0": hand("doc_bug"), "gone#0": hand("doc_bug")}
    )
    markdown = to_markdown(summarize(records, labels=labels))
    assert "1 of 2 labeled failures had no triage and count as not labeled correctly" in markdown
    assert "1 labels are left out" in markdown


def test_the_table_compares_the_arms_and_quotes_their_names_safely():
    arm = summarize([repaired("a#0", cost=cost())], scored=[{"id": "p", "agreed": True}])
    results = summarize([], arms={"A2, SIE": arm, HOSTILE: {"metrics": "unreadable"}, "A9": 7})
    markdown = to_markdown(results)
    assert "Per ablation arm:" in markdown
    row = table_row(markdown, "`A2, SIE`")
    assert row[1] == NOT_MEASURED  # no labels in that arm
    assert row[2] == "100.0% (20.7% to 100.0%), n = 1"
    assert row[4] == "$0.0200"
    # The hostile name is one code span: its pipes cannot end the cell, its backticks
    # cannot end the span, and nothing in it is markup.
    hostile = next(line for line in markdown.splitlines() if "script" in line)
    assert hostile.startswith("| ``<script>")
    assert r"\| `tick` @someone [link](http://x) & more`` |" in hostile
    assert len(re.split(r"(?<!\\)\|", hostile.strip("|"))) == 7
    assert table_row(markdown, "`A9`")[1:] == [NOT_MEASURED] * 6


def test_an_arms_dollars_per_fix_include_its_triage_when_it_says_so():
    metrics = summarize([repaired("a#0", cost=cost())])["metrics"]
    arms = {
        "A0": {"metrics": metrics, "usd_per_verified_fix": 0.0377},  # triage and repair
        "A2": {"metrics": metrics, "usd_per_verified_fix": None},  # no total: repair alone
        "A9": {"metrics": metrics, "usd_per_verified_fix": True},
    }
    markdown = to_markdown(summarize([], arms=arms))
    assert table_row(markdown, "`A0`")[4] == "$0.0377"
    assert table_row(markdown, "`A2`")[4] == "$0.0200"
    assert table_row(markdown, "`A9`")[4] == "$0.0200"
    assert table_row(markdown, "`A0`")[5] == table_row(markdown, "`A2`")[5]  # tokens: repair


def test_the_table_takes_its_words_from_the_module_not_from_the_results():
    results = summarize([])
    for metric in results["metrics"].values():
        metric["missing"] = HOSTILE
        metric["target"]["text"] = HOSTILE
    markdown = to_markdown(results)
    assert "script" not in markdown
    assert "@someone" not in markdown


# The chart


def drawn(svg):
    """The parsed chart and its text, one string per text element."""
    root = ElementTree.fromstring(svg)
    return root, ["".join(node.itertext()) for node in root.iter(f"{SVG}text")]


def test_the_chart_has_one_bar_a_whisker_and_a_target_tick_for_each_measured_rate():
    results = measured(
        triage_accuracy=(176, 200), verified_fix_rate=(41, 60), false_fix_rate=(1, 30)
    )
    root, texts = drawn(chart_svg(results))
    assert root.tag == f"{SVG}svg"
    rows = root.findall(f"{SVG}g")
    assert len(rows) == len(RATE_METRICS) == 5
    bars = [row.findall(f"{SVG}path[@class='bar']") for row in rows]
    assert [len(found) for found in bars] == [1, 1, 0, 1, 0]
    # Every row has its target tick, measured or not: one triangle each.
    assert [len(row.findall(f"{SVG}polygon")) for row in rows] == [1] * 5
    assert "88.0%" in texts
    assert "82.8% to 91.8%, n = 200" in texts
    assert "target: 85% or better" in texts
    assert "target: under 5%" in texts
    assert texts.count(NOT_MEASURED) == 2
    assert "Wilson 95% interval" in texts


def test_the_chart_places_the_bar_the_whisker_and_the_tick_on_one_axis():
    root, _ = drawn(chart_svg(measured(triage_accuracy=(50, 100))))
    row = root.findall(f"{SVG}g")[0]
    start, width = metrics._PLOT_X, metrics._PLOT_W
    bar = row.find(f"{SVG}path[@class='bar']").get("d")
    assert bar.startswith(f"M{start},")
    assert f"{start + width / 2:g}," in bar  # the bar ends at 50%
    low, high = wilson(50, 100)
    whisker = row.findall(f"{SVG}line[@class='mark']")[0]
    assert float(whisker.get("x1")) == pytest.approx(start + width * low, abs=0.06)
    assert float(whisker.get("x2")) == pytest.approx(start + width * high, abs=0.06)
    tick = row.findall(f"{SVG}line[@class='mark']")[-1]
    assert float(tick.get("x1")) == pytest.approx(start + width * 0.85, abs=0.06)
    assert tick.get("x1") == tick.get("x2")


def test_the_chart_draws_no_bar_and_no_number_for_n_zero():
    root, texts = drawn(chart_svg(summarize([])))
    assert root.findall(f".//{SVG}path") == []
    assert texts.count(NOT_MEASURED) == 5
    # The only percentages left are the targets, the axis and the legend.
    fixed = {"0%", "25%", "50%", "75%", "100%", "Wilson 95% interval"}
    values = [text for text in texts if re.search(r"\d%", text)]
    assert all(text.startswith("target:") or text in fixed for text in values)
    assert f"Triage accuracy: {NOT_MEASURED}" in root.find(f"{SVG}desc").text


def test_the_chart_handles_a_rate_of_zero_and_of_one():
    results = measured(false_fix_rate=(0, 30), maintainer_agreement=(12, 12))
    root, texts = drawn(chart_svg(results))
    assert len(root.findall(f".//{SVG}path[@class='bar']")) == 1  # 0% has no bar to draw
    assert "0.0%" in texts
    assert "100.0%" in texts


def test_every_text_in_the_chart_is_escaped(monkeypatch):
    monkeypatch.setitem(metrics.LABELS, "triage_accuracy", HOSTILE + " \x00\x1b[31m")
    svg = chart_svg(measured(triage_accuracy=(9, 10)))
    assert "<script>" not in svg
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in svg
    assert "\x00" not in svg
    assert "\x1b" not in svg
    root, texts = drawn(svg)  # still one well-formed document
    assert any(text.startswith(HOSTILE) for text in texts)
    assert root.findall(f".//{SVG}script") == []


def test_the_chart_takes_no_text_from_the_results():
    results = measured(triage_accuracy=(9, 10))
    results["arms"] = {HOSTILE: {}}
    results["title"] = HOSTILE
    for metric in results["metrics"].values():
        metric["missing"] = HOSTILE
        metric["target"]["text"] = HOSTILE
    results["metrics"]["false_fix_rate"].update({"k": HOSTILE, "n": HOSTILE, "rate": HOSTILE})
    svg = chart_svg(results)
    assert "script" not in svg
    assert "someone" not in svg
    ElementTree.fromstring(svg)


def test_the_chart_needs_nothing_from_outside():
    svg = chart_svg(measured(triage_accuracy=(9, 10)))
    assert "href" not in svg
    assert "url(" not in svg
    assert "@import" not in svg
    assert svg.count("http") == 1  # the SVG namespace


# The files


def test_write_results_writes_the_three_files_with_unix_line_ends(tmp_path):
    arms = {"A0": {"note": "café → ok"}}
    results = summarize([repaired("a#0", cost=cost())], arms=arms)
    paths = write_results(results, tmp_path / "eval" / "out")
    assert set(paths) == {"json", "md", "svg"}
    assert [path.name for path in paths.values()] == ["results.json", "results.md", "results.svg"]
    for path in paths.values():
        raw = path.read_bytes()
        assert b"\r" not in raw
        assert raw.endswith(b"\n")
        raw.decode("utf-8")
    assert json.loads(paths["json"].read_text(encoding="utf-8")) == results
    assert "café → ok".encode() in paths["json"].read_bytes()
    assert paths["md"].read_text(encoding="utf-8") == to_markdown(results)
    assert paths["svg"].read_text(encoding="utf-8") == chart_svg(results)


def test_write_results_writes_nothing_when_the_results_cannot_be_saved(tmp_path):
    results = summarize([], arms={"A0": {"when": object()}})
    with pytest.raises(TypeError):
        write_results(results, tmp_path / "out")
    assert not (tmp_path / "out").exists()
