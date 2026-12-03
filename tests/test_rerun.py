"""The independent rerun of a fix: the level is what a run here showed, never more (SR-7)."""

import copy
import json
from pathlib import Path

import jsonschema
import pytest

from docproof.verify.rerun import PASSES, rerun

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
OUTCOMES = {"V0": "parses", "V1": "accepted_by_cli", "V2": "executed"}


def record(level="V1", **fix):
    return {
        "id": "widgets/create-widget.rst#0",
        "source": {"file": "widgets/create-widget.rst", "line": 5},
        "target": "awscli==1.46.3",
        "kind": "command",
        "code": "aws widgets create-widget --name bolt",
        "fix": {"code": "aws widgets create-widget --widget-name bolt", "level": level, **fix},
    }


def sandbox(**overrides):
    """A runner that passes every level, except where `overrides` names another outcome."""
    calls = []

    def run(code, level):
        calls.append((code, level))
        return {"level": level, "outcome": overrides.get(level, OUTCOMES[level]), "error": ""}

    run.calls = calls
    return run


def test_a_fix_that_passes_every_level_is_labeled_with_the_highest():
    snippet, run = record(), sandbox()
    verify = rerun(snippet, run)
    assert verify["level"] == snippet["fix"]["level"] == "V2"
    assert [entry["level"] for entry in verify["runs"]] == ["V0", "V1", "V2"]
    assert run.calls == [(snippet["fix"]["code"], level) for level in ("V0", "V1", "V2")]
    assert snippet["verify"] is verify
    jsonschema.validate(snippet, SCHEMA)


def test_the_climb_stops_at_the_first_level_that_does_not_pass():
    snippet, run = record(), sandbox(V1="rejected_unknown_option")
    verify = rerun(snippet, run)
    assert verify["level"] == snippet["fix"]["level"] == "V0"
    assert [level for _, level in run.calls] == ["V0", "V1"]  # V2 was never tried


@pytest.mark.parametrize("claimed", ["V1", "V2", "V3"])
def test_the_level_the_session_claimed_is_replaced_by_the_one_that_ran(claimed):
    snippet = record(claimed)
    rerun(snippet, sandbox(V2="missing_resource"))
    assert snippet["fix"]["level"] == "V1"


def test_a_lower_claim_is_raised_only_as_far_as_a_run_showed():
    snippet = record("V1")
    rerun(snippet, sandbox(), levels=("V0", "V1"))
    assert snippet["fix"]["level"] == "V1"
    rerun(snippet, sandbox())
    assert snippet["fix"]["level"] == "V2"


def test_a_fix_that_passes_no_level_is_taken_out_of_the_record():
    snippet = record()
    original = copy.deepcopy(snippet["fix"])
    verify = rerun(snippet, sandbox(V0="skipped_shell_features"))
    assert "fix" not in snippet
    assert verify == {
        "level": None,
        "runs": [{"level": "V0", "outcome": "skipped_shell_features", "error": ""}],
        "rejected": original,
    }
    jsonschema.validate(snippet, SCHEMA)


@pytest.mark.parametrize(
    "answer",
    [
        None,
        "accepted_by_cli",
        {"level": "V1"},
        {"level": "V1", "outcome": None},
        {"level": "V2", "outcome": "accepted_by_cli"},  # answered for another level
        {"outcome": "accepted_by_cli"},
    ],
)
def test_a_runner_that_does_not_answer_for_the_level_is_never_a_pass(answer):
    def run(code, level):
        return {"level": "V0", "outcome": "parses"} if level == "V0" else answer

    snippet = record()
    verify = rerun(snippet, run, levels=("V0", "V1"))
    assert verify["level"] == "V0" and verify["runs"][-1]["outcome"] == "sandbox_error"


def test_a_runner_that_raises_is_a_sandbox_error_not_a_crash():
    def run(code, level):
        raise RuntimeError("docker went away")

    snippet = record()
    verify = rerun(snippet, run)
    assert verify["level"] is None and "fix" not in snippet
    assert verify["runs"] == [
        {"level": "V0", "outcome": "sandbox_error", "error": "RuntimeError: docker went away"}
    ]


def test_only_passing_outcomes_pass():
    assert PASSES["V1"] == {"accepted_by_cli", "exit_zero_no_network"}
    for level, outcome in (("V1", "executed"), ("V2", "accepted_by_cli"), ("V0", "not_checked")):
        snippet = record()
        rerun(snippet, sandbox(**{level: outcome}))
        reached = (snippet.get("fix") or {}).get("level")
        assert reached != level and reached in (None, "V0", "V1")


def test_v3_is_never_tried_here():
    with pytest.raises(ValueError, match="cannot verify at V3"):
        rerun(record(), sandbox(), levels=("V0", "V1", "V3"))


@pytest.mark.parametrize("fix", [None, "a fix", {}, {"code": None, "level": "V1"}])
def test_a_record_without_a_fix_is_left_alone(fix):
    snippet = record()
    snippet["fix"] = fix
    before = copy.deepcopy(snippet)
    assert rerun(snippet, sandbox()) == {}
    assert snippet == before


def test_a_long_error_keeps_its_end():
    def run(code, level):
        return {"level": level, "outcome": "other", "error": "x" * 5000 + "the reason"}

    verify = rerun(record(), run)
    assert len(verify["runs"][0]["error"]) == 600
    assert verify["runs"][0]["error"].endswith("the reason")
