"""Deterministic triage rules against the pilot's real error text.

The golden rows fix what each rule settles; the 800 pilot rows show no rule overreaches.
"""

import json
from pathlib import Path

import pytest

from docproof.triage import rules
from docproof.triage.rules import CLASSES, classify

ROOT = Path(__file__).resolve().parents[1]

USAGE = (
    "usage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\n"
    "To see help text, you can run:\n\n  aws help\n\n"
)


def load(path: str) -> list[dict]:
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def record(code: str, outcome: str, error: str) -> dict:
    return {"code": code, "run": {"level": "V1", "outcome": outcome, "error": error}}


def from_row(row: dict) -> dict:
    return record(row["cmd"], row["outcome"], row["err"])


GOLDEN = load("tests/golden/pilot_rejected.jsonl")
PILOT = load("pilot/v1_sample.jsonl")
GOLDEN_DOC_BUGS = {
    (row["file"], row["idx"]) for row in GOLDEN if row["expected_class"] == "doc_bug"
}

# Exactly which golden rows each rule settles. A rule change must show up here.
SETTLED = {
    "blob_needs_file": {
        "cloudsearchdomain/upload-documents.rst#0",
        "mediastore-data/put-object.rst#0",
        "s3api/put-object.rst#0",
        "s3api/put-object.rst#1",
    },
    "placeholder_min_length": {
        "iam/get-access-key-last-used.rst#0",
        "iot/update-audit-suppression.rst#0",
        "kendra/describe-index.rst#0",
        "ssm/describe-maintenance-window-executions.rst#0",
        "ssm/describe-maintenance-window-tasks.rst#1",
    },
    "slash_continuation": {"redshift/accept-reserved-node-exchange.rst#0"},
}

# Golden rows no rule may settle from the error text alone.
UNDECIDED = {
    # "^" is a correct continuation in Windows cmd, and in the corpus these three
    # blocks sit under a "(Windows)::" label that a rule on code and error cannot see.
    "ec2/create-ipam.rst#1",
    "ec2/describe-ipam-pool-allocations.rst#3",
    "ec2/get-ipam-pool-cidrs.rst#1",
    # Unknown options that need the operation's real parameter list.
    "codecommit/batch-disassociate-approval-rule-template-from-repositories.rst#0",
    "codecommit/merge-pull-request-by-squash.rst#0",
    "lakeformation/get-work-unit-results.rst#0",
    "lambda/invoke.rst#1",
    "omics/create-share.rst#0",
    # Invalid JSON: a doc error here, but elisions and damaged blocks read the same.
    "ivs-realtime/update-stage.rst#0",
    # Harness artifacts that look like unknown options.
    "directconnect/describe-connection-loa.rst#0",
    "ec2/create-fleet.rst#3",
}


@pytest.mark.parametrize("row", GOLDEN, ids=lambda row: row["id"])
def test_golden_row_is_undecided_or_right(row):
    result = classify(from_row(row))
    assert result is None or result["class"] == row["expected_class"]


def test_each_rule_settles_exactly_these_golden_rows():
    settled: dict[str, set[str]] = {}
    undecided = set()
    for row in GOLDEN:
        result = classify(from_row(row))
        if result is None:
            undecided.add(row["id"])
        else:
            settled.setdefault(result["rule"], set()).add(row["id"])
    assert settled == SETTLED
    assert undecided == UNDECIDED


def test_harness_artifacts_are_never_doc_bugs():
    for row in GOLDEN:
        if row["expected_class"] == "environment_or_harness":
            assert classify(from_row(row)) is None


def test_pilot_sample_counts():
    assert len(PILOT) == 800
    assert sum(row["outcome"] == "needs_local_file" for row in PILOT) == 55


def test_pilot_missing_files_need_a_fixture():
    for row in PILOT:
        if row["outcome"] == "needs_local_file":
            result = classify(from_row(row))
            assert result is not None, row["file"]
            assert (result["class"], result["rule"]) == ("needs_fixture", "missing_paramfile")


def test_pilot_passed_and_skipped_rows_have_no_triage():
    for row in PILOT:
        if row["outcome"] == "accepted_by_cli" or row["outcome"].startswith("skipped_"):
            assert classify(from_row(row)) is None, row["file"]


def test_pilot_doc_bug_only_on_golden_doc_bugs():
    for row in PILOT:
        result = classify(from_row(row))
        if result is not None and result["class"] == "doc_bug":
            assert (row["file"], row["idx"]) in GOLDEN_DOC_BUGS, row["file"]


def test_pilot_results_are_well_formed():
    decided = 0
    for row in PILOT:
        result = classify(from_row(row))
        if result is None:
            continue
        decided += 1
        assert set(result) == {"class", "classify_score", "decide_p", "rule"}
        assert result["class"] in CLASSES
        assert isinstance(result["rule"], str) and result["rule"]
        assert result["classify_score"] is None and result["decide_p"] is None
    # 55 paramfiles, 4 blobs, 5 placeholders, 1 slash continuation.
    assert decided == 65


def test_slash_continuation_on_code_that_keeps_its_line_breaks():
    code = (
        "aws elasticache test-failover /\n"
        "    --replication-group-id mycluster /\n"
        "    --node-group-id 0001"
    )
    result = classify(record(code, "rejected_unknown_option", USAGE + "Unknown options: /, /\n"))
    assert result == {
        "class": "doc_bug",
        "classify_score": None,
        "decide_p": None,
        "rule": "slash_continuation",
    }


def test_placeholder_inside_json_value():
    code = """aws kendra describe-index --cli-input-json '{"Id": "exampleindex1"}'"""
    error = (
        "\nParameter validation failed:\n"
        "Invalid length for parameter Id, value: 13, valid min length: 36\n"
    )
    assert classify(record(code, "rejected_param_validation", error))["class"] == "placeholder"


def test_every_too_short_value_must_be_an_example():
    code = "aws ssm describe-maintenance-window-tasks --window-id mw-ab12cd34eEXAMPLE --filters "
    error = (
        "\nParameter validation failed:\n"
        "Invalid length for parameter WindowId, value: 19, valid min length: 20\n"
        "Invalid length for parameter Filters[0].Key, value: {}, valid min length: 9\n"
    )
    two_examples = record(code + "Key=EXAMPLE", "rejected_param_validation", error.format(7))
    assert classify(two_examples)["class"] == "placeholder"
    one_plain_value = record(code + "Key=TaskArn", "rejected_param_validation", error.format(7))
    assert classify(one_plain_value) is None


MIN_LENGTH = (
    "\nParameter validation failed:\n"
    "Invalid length for parameter {}, value: {}, valid min length: {}\n"
)

NOT_CERTAIN = {
    "unknown option that is an ordinary word": record(
        "aws codecommit get-repository --repository-name My Demo Repo",
        "rejected_unknown_option",
        USAGE + "Unknown options: Demo, Repo\n",
    ),
    "unknown option that looks like a real flag": record(
        "aws omics create-share --name my_Share-123",
        "rejected_unknown_option",
        USAGE + "Unknown options: --name, my_Share-123\n",
    ),
    "caret continuation, which Windows cmd accepts": record(
        "aws ec2 create-ipam ^\n    --description example ^\n    --tag-specifications a=b",
        "rejected_unknown_option",
        USAGE + "Unknown options: ^, ^\n",
    ),
    "slash among other unknown options": record(
        "aws redshift describe-clusters / --cluster-identifier a b",
        "rejected_unknown_option",
        USAGE + "Unknown options: /, b\n",
    ),
    "unknown slash that is not standing before an option": record(
        "aws s3api list-objects --bucket amzn-s3-demo-bucket --prefix a /",
        "rejected_unknown_option",
        USAGE + "Unknown options: /\n",
    ),
    "slash inside a path is not a continuation": record(
        "aws s3 ls s3://amzn-s3-demo-bucket/ --recursive extra",
        "rejected_unknown_option",
        USAGE + "Unknown options: extra\n",
    ),
    "too-short value with no example marker": record(
        "aws kendra describe-index --id 1234",
        "rejected_param_validation",
        MIN_LENGTH.format("Id", 4, 36),
    ),
    "too few list items reads like a too-short string": record(
        "aws rds create-db-subnet-group --db-subnet-group-name example --subnet-ids subnet-1",
        "rejected_param_validation",
        MIN_LENGTH.format("SubnetIds", 1, 2),
    ),
    "example marker on a value of another length": record(
        "aws iam get-access-key-last-used --access-key-id ABCDEXAMPLE",
        "rejected_param_validation",
        MIN_LENGTH.format("AccessKeyId", 5, 16),
    ),
    "min length next to another validation error": record(
        "aws iam get-access-key-last-used --access-key-id ABCDEXAMPLE",
        "rejected_param_validation",
        MIN_LENGTH.format("AccessKeyId", 11, 16)
        + 'Missing required parameter in input: "UserName"\n',
    ),
    "value that is too long": record(
        "aws iam get-user --user-name EXAMPLE",
        "rejected_param_validation",
        "\nParameter validation failed:\n"
        "Invalid length for parameter UserName, value: 7, valid max length: 5\n",
    ),
    "validation error with its header cut off": record(
        "aws iam get-access-key-last-used --access-key-id ABCDEXAMPLE",
        "rejected_param_validation",
        "Invalid length for parameter AccessKeyId, value: 11, valid min length: 16\n",
    ),
    "paramfile that exists but cannot be read": record(
        "aws iam create-role --assume-role-policy-document file://policy.json",
        "needs_local_file",
        "\nError parsing parameter '--assume-role-policy-document': Unable to load paramfile "
        "file://policy.json: [Errno 13] Permission denied: 'policy.json'\n",
    ),
    "missing program, not a missing fixture": record(
        "aws emr ssh --cluster-id j-EXAMPLE --key-pair-file key.pem",
        "needs_local_file",
        "\n[Errno 2] No such file or directory: 'ssh'\n",
    ),
    "malformed JSON": record(
        "aws ivs-realtime update-stage --arn a "
        """--auto-participant-recording-configuration '{"a": 1}}'""",
        "rejected_malformed_value",
        "\nError parsing parameter '--auto-participant-recording-configuration': Invalid JSON: "
        'Extra data: line 1 column 9 (char 8)\nJSON received: {"a": 1}}\n',
    ),
    "accepted run, whatever its stderr says": record(
        "aws s3api put-object --bucket b --key k --body f",
        "accepted_by_cli",
        "\nError parsing parameter '--body': Blob values must be a path to a file.\n",
    ),
    "skipped run": record("aws s3 ls $BUCKET", "skipped_shell_features", ""),
    "timeout with no error text": record("aws s3 sync . s3://b", "timeout", ""),
    "record with no run section": {"code": "aws s3 ls"},
    "run with a null error": {"code": "aws s3 ls", "run": {"level": "V1", "outcome": "other"}},
}


@pytest.mark.parametrize("case", NOT_CERTAIN.values(), ids=NOT_CERTAIN.keys())
def test_rules_do_not_overreach(case):
    assert classify(case) is None


# --- the rule that reads the operation's parameter list -------------------------------------

OMICS = next(row for row in GOLDEN if row["id"] == "omics/create-share.rst#0")
LAMBDA = next(row for row in GOLDEN if row["id"] == "lambda/invoke.rst#1")


def lookup_saying(unknown, other_version=(), status="ok"):
    def lookup(argv):
        assert argv[0] == "aws"
        return {
            "status": status,
            "unknown_options": list(unknown),
            "other_version_options": list(other_version),
        }

    return lookup


def test_an_option_the_run_and_the_model_both_reject_is_a_doc_bug():
    result = classify(from_row(OMICS), lookup_saying(["--name"]))
    assert result == {
        "class": "doc_bug",
        "classify_score": None,
        "decide_p": None,
        "rule": "option_not_in_model",
    }


def test_without_a_lookup_an_unknown_option_stays_undecided():
    assert classify(from_row(OMICS)) is None
    assert classify(from_row(OMICS), None) is None


def test_an_option_of_another_cli_version_is_left_to_a_person():
    lookup = lookup_saying(["--cli-binary-format"], other_version=["--cli-binary-format"])
    assert classify(from_row(LAMBDA), lookup) is None


@pytest.mark.parametrize(
    "lookup",
    [
        # The model knows every option: what the CLI rejected was not an option.
        lookup_saying([]),
        # The model and the run disagree about which option is wrong.
        lookup_saying(["--principal-subscriber"]),
        lookup_saying(["--name", "--resource-arn"]),
        # No modeled operation to check against.
        lookup_saying(["--name"], status="custom_command"),
        lookup_saying(["--name"], status="unknown_operation"),
    ],
)
def test_the_rule_needs_the_run_and_the_model_to_agree(lookup):
    assert classify(from_row(OMICS), lookup) is None


def test_a_lookup_that_fails_decides_nothing():
    def broken(argv):
        raise RuntimeError("no models")

    assert classify(from_row(OMICS), broken) is None


def test_the_lookup_never_overrides_an_earlier_rule_or_a_passing_run():
    everything = lookup_saying(["--name", "--anything"])
    for row in GOLDEN:
        before, after = classify(from_row(row)), classify(from_row(row), everything)
        if before is not None:
            assert after == before
    passed = record("aws omics create-share --name x", "accepted_by_cli", "")
    assert classify(passed, everything) is None


# --- V2: what the emulator's answer settles -------------------------------------------------


@pytest.mark.parametrize(
    "outcome, triage_class",
    [
        ("emulator_not_implemented", "emulator_gap"),
        ("emulator_error", "emulator_gap"),
        ("missing_resource", "needs_fixture"),
        ("already_exists", "needs_fixture"),
        ("emulator_unreachable", "environment_or_harness"),
        ("sandbox_error", "environment_or_harness"),
    ],
)
def test_a_v2_outcome_with_one_reading_is_settled_by_a_rule(outcome, triage_class):
    record = {"code": "aws s3 ls", "v2": {"level": "V2", "outcome": outcome, "error": ""}}
    assert rules.classify_v2(record) == {
        "class": triage_class,
        "classify_score": None,
        "decide_p": None,
        "rule": f"v2_{outcome}",
    }
    assert triage_class in rules.CLASSES


@pytest.mark.parametrize(
    "v2",
    [
        None,
        {},
        {"outcome": "executed"},
        {"outcome": "service_error"},  # the emulator refused it: doc bug, fixture or Moto
        {"outcome": "timeout"},
        {"outcome": "other"},
        {"outcome": "rejected_unknown_option"},
        {"outcome": None},
    ],
)
def test_a_v2_outcome_with_more_than_one_reading_is_left_undecided(v2):
    assert rules.classify_v2({"code": "aws s3 ls", "v2": v2}) is None


def test_no_v2_rule_ever_calls_a_doc_bug():
    assert all(triage_class != "doc_bug" for _, triage_class in rules._V2_RULES.values())
