"""The branch-drift backtest, on small temporary trees and fake runners.

Nothing here needs the aws-cli clone, the exported trees or Docker."""

import json
from collections import Counter
from pathlib import Path

import jsonschema
import pytest
import yaml

from docproof.eval import backtest
from docproof.sandbox import runner

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
ACCEPTED = {"level": "V1", "outcome": "accepted_by_cli", "error": "", "returncode": 255}
UNKNOWN = {
    "level": "V1",
    "outcome": "rejected_unknown_option",
    "error": "Unknown options: --repo",
    "returncode": 252,
}
SIDES = {
    side: {
        "repo": "https://example.com/docs",
        "branch": branch,
        "sha": sha,
        "docs_path": "examples",
        "target": f"awscli=={version}",
        "image": f"image-{side}",
    }
    for side, branch, sha, version in (
        ("v1", "develop", "aaaaaaa", "1.0.0"),
        ("v2", "v2", "bbbbbbb", "2.0.0"),
    )
}


# --- canonical command ----------------------------------------------------------------------


def test_canon_ignores_option_order_spacing_and_equals_signs():
    first = "aws ec2 describe-images --owners self --max-items 5"
    second = "$ aws ec2 describe-images \\\n    --max-items=5 \\\n    --owners self"
    assert backtest.canon(first) == backtest.canon(second)


def test_canon_compares_json_values_as_json():
    first = """aws s3api put-x --body '{"a": 1, "b": 2}'"""
    second = """aws s3api put-x --body '{"b":2,"a":1}'"""
    assert backtest.canon(first) == backtest.canon(second)


def test_canon_tells_renamed_options_and_swapped_arguments_apart():
    assert backtest.canon("aws cc get-x --repo r") != backtest.canon("aws cc get-x --repository r")
    assert backtest.canon("aws s3 cp a b") != backtest.canon("aws s3 cp b a")


@pytest.mark.parametrize(
    "code",
    [
        "pip install awscli",
        "aws help",
        "aws ec2 describe-images --owners $OWNER",
        "aws ec2 describe-images --filters 'unclosed",
        "aws ec2 stop-instances --instance-ids i-1\n\naws ec2 start-instances --instance-ids i-1",
    ],
)
def test_canon_has_no_form_for_what_is_not_one_aws_command(code):
    assert backtest.canon(code) is None


def test_canon_reads_a_line_starting_with_aws_inside_quotes_as_part_of_the_value():
    code = "aws ec2 run-instances --user-data '#!/bin/sh\naws s3 ls'"
    assert backtest.canon(code) is not None


# --- drift ----------------------------------------------------------------------------------


def page(*blocks: str) -> str:
    parts = ["**An example**"]
    for block in blocks:
        body = "\n".join("    " + line for line in block.split("\n"))
        parts.append(f"Run this::\n\n{body}")
    return "\n\n".join(parts) + "\n"


def tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def trees(tmp_path: Path, old: dict[str, str], new: dict[str, str]) -> tuple[Path, Path]:
    return tree(tmp_path / "v1", old), tree(tmp_path / "v2", new)


def test_drift_of_identical_files_is_empty(tmp_path):
    files = {"cc/get.rst": page("aws cc get-x --repo r")}
    counts = Counter()
    assert backtest.drift(*trees(tmp_path, files, files), counts) == []
    assert counts["files_shared"] == 1
    assert counts["files_differ"] == 0
    assert counts["files_commands_differ"] == 0


def test_drift_gives_one_pair_for_one_changed_option(tmp_path):
    keep = "aws cc list-x --name n"
    old = {"cc/get.rst": page(keep, "aws cc get-x --repo r --id 1")}
    # The unchanged command moved: it must not be paired with the changed one.
    new = {"cc/get.rst": page("aws cc get-x --repository r --id 1", keep)}
    counts = Counter()
    pairs = backtest.drift(*trees(tmp_path, old, new), counts)
    assert [pair["id"] for pair in pairs] == ["cc/get.rst#1"]
    assert pairs[0]["v1"]["code"] == "aws cc get-x --repo r --id 1"
    assert pairs[0]["v2"]["code"] == "aws cc get-x --repository r --id 1"
    assert pairs[0]["v2"]["index"] == 0
    assert counts["pairs_option_names_differ"] == counts["files_option_names_differ"] == 1


def test_drift_ignores_a_file_only_one_tree_has(tmp_path):
    old = {"cc/old-only.rst": page("aws cc get-x --repo r")}
    new = {"cc/new-only.rst": page("aws cc get-x --repository r")}
    counts = Counter()
    assert backtest.drift(*trees(tmp_path, old, new), counts) == []
    assert (counts["files_v1"], counts["files_v2"], counts["files_shared"]) == (1, 1, 0)


def test_drift_does_not_pair_unrelated_commands(tmp_path):
    old = {"a.rst": page("aws cc delete-branch --repository-name r --branch-name b")}
    new = {"a.rst": page("aws s3api put-object --bucket b --key k --body f")}
    counts = Counter()
    assert backtest.drift(*trees(tmp_path, old, new), counts) == []
    assert (counts["unpaired_v1"], counts["unpaired_v2"]) == (1, 1)


def test_drift_leaves_out_a_block_that_holds_several_commands(tmp_path):
    merged = "aws ec2 stop-instances --ids i\n\naws ec2 modify-x --id i --group g"
    old = {"a.rst": page(merged)}
    new = {"a.rst": page("aws ec2 modify-x --id i --group g")}
    counts = Counter()
    assert backtest.drift(*trees(tmp_path, old, new), counts) == []
    assert counts["pairs_not_runnable"] + counts["unpaired_v1"] == 1


# --- build ----------------------------------------------------------------------------------


def pair(name: str, old: str, new: str) -> dict:
    return {
        "id": f"{name}.rst#0",
        "file": f"{name}.rst",
        "index": 0,
        "v1": {"index": 0, "line": 5, "code": old},
        "v2": {"index": 0, "line": 7, "code": new},
    }


def fake_runner(sections: dict[str, dict], seen: list[str] | None = None) -> backtest.Runner:
    """Answers each command from `sections`, and accepts any it does not name."""

    def run(codes: list[str]) -> list[dict]:
        if seen is not None:
            seen.extend(codes)
        return [dict(sections.get(code, ACCEPTED)) for code in codes]

    return run


def test_build_keeps_the_pairs_where_exactly_one_side_passes():
    pairs = [
        pair("old-broken", "aws a b --x 1", "aws a b --y 1"),
        pair("new-broken", "aws c d --x 1", "aws c d --y 1"),
        pair("both-pass", "aws e f --x 1", "aws e f --y 1"),
        pair("both-fail", "aws g h --x 1", "aws g h --y 1"),
    ]
    under_v1 = {"aws a b --x 1": UNKNOWN, "aws g h --x 1": UNKNOWN}
    under_v2 = {"aws c d --y 1": UNKNOWN, "aws g h --y 1": UNKNOWN}
    counts = Counter()
    seen_v1: list[str] = []
    kept = backtest.build(
        pairs,
        fake_runner(under_v1, seen_v1),
        fake_runner(under_v2),
        sides=SIDES,
        counts=counts,
    )
    assert [(p["id"], p["broken"]["side"], p["answer"]["side"]) for p in kept] == [
        ("old-broken.rst#0", "v1", "v2"),
        ("new-broken.rst#0", "v2", "v1"),
    ]
    assert kept[0]["broken"]["code"] == "aws a b --x 1"
    assert kept[0]["broken"]["error"] == "Unknown options: --repo"
    assert kept[0]["broken"]["target"] == "awscli==1.0.0"
    assert kept[0]["answer"]["code"] == "aws a b --y 1"
    assert (counts["ran"], counts["both_pass"], counts["both_fail"]) == (4, 1, 1)
    assert (counts["broken_v1"], counts["broken_v2"]) == (1, 1)
    # The v2 answer was also run under v1, the CLI of the doc it answers.
    assert "aws a b --y 1" in seen_v1


@pytest.mark.parametrize(
    "section",
    [
        {"level": "V1", "outcome": "skipped_shell_features", "error": ""},
        {"level": "V1", "outcome": "timeout", "error": "", "returncode": None},
        {"level": "V1", "outcome": "sandbox_error", "error": ""},
        {"level": "V1", "outcome": "needs_local_file", "error": "x does not exist"},
        {
            "level": "V1",
            "outcome": "rejected_malformed_value",
            "error": "Error parsing parameter '--b': Blob values must be a path to a file.",
        },
    ],
    ids=["skipped", "timeout", "sandbox_error", "needs_local_file", "blob_needs_file"],
)
@pytest.mark.parametrize("other", [ACCEPTED, UNKNOWN], ids=["other_passes", "other_fails"])
def test_build_drops_a_pair_with_a_side_that_gave_no_verdict(section, other):
    counts = Counter()
    kept = backtest.build(
        [pair("a", "aws a b --x 1", "aws a b --y 1")],
        fake_runner({"aws a b --x 1": section}),
        fake_runner({"aws a b --y 1": other}),
        sides=SIDES,
        counts=counts,
    )
    assert kept == []
    assert counts["no_verdict"] == 1
    assert counts[f"no_verdict_{section['outcome']}"] == 1
    assert counts["both_pass"] == counts["both_fail"] == 0


@pytest.mark.parametrize(
    "under_broken, portable",
    [(ACCEPTED, True), (UNKNOWN, False), ({"level": "V1", "outcome": "timeout"}, False)],
    ids=["passes", "fails", "timeout"],
)
def test_build_marks_the_answer_by_its_run_under_the_broken_sides_cli(under_broken, portable):
    counts = Counter()
    kept = backtest.build(
        [pair("a", "aws a b --x 1", "aws a b --y 1")],
        fake_runner({"aws a b --x 1": UNKNOWN, "aws a b --y 1": under_broken}),
        fake_runner({}),  # the answer passes under its own CLI
        sides=SIDES,
        counts=counts,
    )
    answer = kept[0]["answer"]
    assert kept[0]["answer_portable"] is portable
    assert answer["outcome"] == "accepted_by_cli"
    assert answer["outcome_under_broken"] == under_broken["outcome"]
    assert "request" not in answer
    assert counts["answer_portable" if portable else "answer_not_portable"] == 1


def test_build_keeps_a_request_the_runner_recorded():
    with_request = {**ACCEPTED, "request": "PutThing {}"}
    kept = backtest.build(
        [pair("a", "aws a b --x 1", "aws a b --y 1")],
        fake_runner({"aws a b --x 1": UNKNOWN, "aws a b --y 1": with_request}),
        fake_runner({}),
        sides=SIDES,
    )
    assert kept[0]["answer"]["request"] == "PutThing {}"


def test_build_of_nothing_runs_nothing():
    def never(codes):
        raise AssertionError(f"ran {codes}")

    assert backtest.build([], never, never, sides=SIDES) == []


def test_build_refuses_a_runner_that_loses_a_run():
    with pytest.raises(ValueError, match="returned 0 runs"):
        backtest.build(
            [pair("a", "aws a b --x 1", "aws a b --y 1")],
            lambda codes: [],
            fake_runner({}),
            sides=SIDES,
        )


# --- records and scores ---------------------------------------------------------------------


def key_pair(portable: bool = True, name: str = "a", **answer) -> dict:
    return {
        "id": f"{name}.rst#0",
        "file": f"{name}.rst",
        "index": 0,
        "broken": {
            "side": "v1",
            "target": "awscli==1.0.0",
            "repo": "https://example.com/docs",
            "sha": "aaaaaaa",
            "index": 0,
            "line": 5,
            "code": "aws cc get-x --repo r --id 1",
            "outcome": "rejected_unknown_option",
            "error": "Unknown options: --repo",
            "returncode": 252,
        },
        "answer": {
            "side": "v2",
            "target": "awscli==2.0.0",
            "index": 0,
            "line": 7,
            "code": "aws cc get-x --repository r --id 1",
            "outcome": "accepted_by_cli",
            "outcome_under_broken": "accepted_by_cli" if portable else "rejected_unknown_option",
            **answer,
        },
        "answer_portable": portable,
    }


def test_to_record_is_a_schema_valid_snippet_record_without_triage():
    record = backtest.to_record(key_pair())
    jsonschema.validate(record, SCHEMA)
    assert record["id"] == "a.rst#0"
    assert record["code"] == "aws cc get-x --repo r --id 1"
    assert record["target"] == "awscli==1.0.0"
    assert record["source"]["line"] == 5
    assert record["run"]["outcome"] == "rejected_unknown_option"
    assert "triage" not in record and "fix" not in record


def test_score_agrees_on_the_same_canonical_command():
    row = backtest.score(key_pair(), "aws cc get-x --id=1 --repository r")
    assert row == {"id": "a.rst#0", "agreed": True, "how": "canonical"}


def test_score_agrees_on_the_same_request():
    row = backtest.score(
        key_pair(request="GetX {id: 1}"), "aws cc get-x --other 1", "GetX {id: 1}\n"
    )
    assert (row["agreed"], row["how"]) == (True, "request")


@pytest.mark.parametrize("first, second", [(None, None), ("", ""), ("GetX", None), ("A", "B")])
def test_same_request_needs_two_equal_recorded_requests(first, second):
    assert backtest.same_request(first, second) is False


@pytest.mark.parametrize("verdict", [True, False, None])
def test_score_asks_the_judge_only_when_the_other_tests_fail(verdict):
    cases = []

    def judge(case):
        cases.append(case)
        return verdict

    assert backtest.score(key_pair(), key_pair()["answer"]["code"], judge=judge)["how"] == (
        "canonical"
    )
    assert cases == []
    row = backtest.score(key_pair(), "aws cc get-x --id 1", judge=judge)
    assert (row["agreed"], row["how"]) == (verdict, "judged")
    assert cases == [
        {
            "id": "a.rst#0",
            "target": "awscli==1.0.0",
            "broken": "aws cc get-x --repo r --id 1",
            "error": "Unknown options: --repo",
            "answer": "aws cc get-x --repository r --id 1",
            "fix": "aws cc get-x --id 1",
        }
    ]


def test_score_without_a_judge_or_a_fix():
    assert backtest.score(key_pair(), "aws cc get-x --id 1") == {
        "id": "a.rst#0",
        "agreed": False,
        "how": None,
    }
    assert backtest.score(key_pair(), None) == {"id": "a.rst#0", "agreed": None, "how": None}


def test_score_all_reads_records_and_fix_sections_and_skips_answers_that_do_not_port():
    answer = key_pair()["answer"]["code"]
    names = ["record", "section", "unfixed", "missing"]
    pairs = [key_pair(name=name) for name in names] + [key_pair(False, name="not-portable")]
    fixed = {**backtest.to_record(pairs[0]), "fix": {"code": answer, "level": "V1"}}
    fixes = {
        "record.rst#0": fixed,
        "section.rst#0": {"code": answer},
        # A record with no fix: its own `code`, the broken command, is not a fix.
        "unfixed.rst#0": backtest.to_record(pairs[2]),
        "not-portable.rst#0": {"code": answer},
    }
    rows = backtest.score_all(pairs, fixes)
    assert [(row["id"], row["agreed"]) for row in rows] == [
        ("record.rst#0", True),
        ("section.rst#0", True),
        ("unfixed.rst#0", None),
        ("missing.rst#0", None),
    ]


# --- files ----------------------------------------------------------------------------------


def test_pairs_survive_a_write_and_a_read(tmp_path):
    odd = key_pair()
    odd["broken"]["code"] = 'aws a b --text "one two"\r\n--more'
    path = tmp_path / "out" / "pairs.jsonl"
    backtest.write_pairs([odd, key_pair(name="b")], path)
    assert backtest.read_pairs(path) == [odd, key_pair(name="b")]
    assert path.read_bytes().count(b"\n") == 2


def test_manifest_holds_ids_and_counts_and_no_snippet_text(tmp_path):
    path = tmp_path / "drift.yaml"
    backtest.write_manifest(path, SIDES, Counter(ran=1, broken_v1=1), [key_pair()], None)
    text = path.read_text(encoding="utf-8")
    assert "aws cc" not in text and "Unknown options" not in text and "--repo" not in text
    data = yaml.safe_load(text)
    assert data["counts"] == {"broken_v1": 1, "ran": 1}
    assert data["pairs"] == [
        {
            "id": "a.rst#0",
            "broken": "v1",
            "outcome": "rejected_unknown_option",
            "answer_under_broken": "accepted_by_cli",
            "answer_portable": True,
        }
    ]
    assert data["sides"]["v2"]["sha"] == "bbbbbbb"


# --- the real sandbox -----------------------------------------------------------------------


@pytest.mark.docker
def test_sandbox_runner_gives_a_verdict_for_each_command_and_records_no_request():
    config = runner.SandboxConfig()
    try:
        runner.check_ready(config)
    except runner.SandboxError as error:
        pytest.skip(str(error))
    run = backtest.sandbox_runner(config.image, workers=2, timeout=60)
    passed, failed = run(["aws sts get-caller-identity", "aws sts get-caller-identity --nope x"])
    assert passed["outcome"] == "accepted_by_cli"
    assert failed["outcome"] == "rejected_unknown_option"
    assert "request" not in passed
