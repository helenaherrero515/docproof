"""Level logic: the V0 syntax check, the V1 plan and the V1 outcome names.

The pilot checks at the bottom replay pilot/v1_sample.jsonl, the 800 commands the pilot
ran, so a change in what gets skipped or how stderr is named shows up here."""

import json
import shlex
from pathlib import Path

import pytest

from docproof.sandbox import levels
from docproof.sandbox.levels import DEAD_ENDPOINT, classify_v1, plan_v1, v0

ROOT = Path(__file__).resolve().parent.parent
PILOT_ROWS = [
    json.loads(line)
    for line in (ROOT / "pilot" / "v1_sample.jsonl").read_text(encoding="utf-8").splitlines()
]
TAIL = ["--endpoint-url", DEAD_ENDPOINT, "--cli-connect-timeout", "1"]

# Rows whose skip decision differs from the pilot's: (file, idx) -> (skip now, reason).
SKIP_CHANGES = {
    ("autoscaling/describe-auto-scaling-groups.rst", 5): (
        None,
        "backticks inside single quotes are literal; the pilot's regex saw a substitution",
    ),
    ("autoscaling/create-auto-scaling-group.rst", 2): (
        None,
        "'$Latest' in single quotes is literal; the pilot's regex saw a variable",
    ),
    ("athena/create-named-query.rst", 0): (
        None,
        "the pilot cut the command at a ' > ' inside a double-quoted SQL string",
    ),
    ("comprehend/classify-document.rst", 0): (
        "skipped_shell_features",
        'a shell expands $5 in "... to win $5000"; the pilot\'s regex only knew $name',
    ),
}
# Rows the pilot ran with a different argument list: (file, idx) -> reason.
ARGV_CHANGES = {
    ("directconnect/describe-connection-loa.rst", 0): (
        "pipe written without spaces; the pilot passed 'loa.loaContent|base64 --decode' on"
    ),
}


def test_constants():
    assert levels.LEVELS == ("V0", "V1", "V2", "V3")
    assert DEAD_ENDPOINT == "http://127.0.0.1:9"


@pytest.mark.parametrize(
    ("language", "code", "expected"),
    [
        ("bash", "aws s3 ls", "parses"),
        ("sh", "aws s3 ls | sort > out.txt", "parses"),
        ("bash", "aws s3 ls s3://$BUCKET", "skipped_shell_features"),
        ("bash", "aws s3 ls 'oops", "skipped_unparseable_quotes"),
        ("python", "import boto3\nclient = boto3.client('s3')\n", "parses"),
        ("python", "def f(:\n    pass\n", "syntax_error"),
        ("python", "print 'python 2'", "syntax_error"),
        ("Python", "x = 1", "parses"),
        ("json", '{"a": [1, 2]}', "parses"),
        ("json", "{'a': 1}", "syntax_error"),
        ("json", '{"a": 1,}', "syntax_error"),
        ("yaml", "a: 1\nb:\n  - 2\n", "parses"),
        ("yaml", "Resources:\n  Bucket: !Ref Name\n---\nb: !GetAtt x.y\n", "parses"),
        ("yaml", "a: [1, 2\nb: 3\n", "syntax_error"),
        ("yml", "a: b: c", "syntax_error"),
        ("ruby", "puts 1", "not_checked"),
        ("", "anything", "not_checked"),
    ],
)
def test_v0(language, code, expected):
    assert v0({"code": code, "language": language}) == expected


def test_v0_without_a_language_is_not_checked():
    assert v0({"code": "aws s3 ls"}) == "not_checked"


def test_v0_does_not_execute_python(tmp_path):
    marker = tmp_path / "ran"
    assert v0({"language": "python", "code": f"open({str(marker)!r}, 'w')"}) == "parses"
    assert not marker.exists()


def test_plan_v1_appends_the_dead_endpoint():
    code = "aws s3api list-buckets \\\n    --max-items 1"
    argv, skip = plan_v1({"code": code, "language": "bash"})
    assert skip is None
    assert argv == ["aws", "s3api", "list-buckets", "--max-items", "1"] + TAIL


@pytest.mark.parametrize(
    "code",
    [
        "aws s3 ls --endpoint-url https://real.example.com --page-size 1",
        "aws s3 ls --endpoint-url=https://real.example.com --page-size 1",
        "aws --endpoint-url https://real.example.com s3 ls --page-size 1",
    ],
)
def test_plan_v1_removes_the_endpoint_the_doc_supplies(code):
    argv, skip = plan_v1({"code": code, "language": "bash"})
    assert skip is None
    assert argv == ["aws", "s3", "ls", "--page-size", "1"] + TAIL
    assert not any("real.example.com" in token for token in argv)


def test_plan_v1_cuts_a_pipeline_and_drops_redirects():
    argv, skip = plan_v1({"code": "aws s3 ls|sort > out.txt", "language": "bash"})
    assert (argv, skip) == (["aws", "s3", "ls"] + TAIL, None)


@pytest.mark.parametrize(
    ("record", "skip"),
    [
        ({"code": "aws s3 ls s3://$BUCKET", "language": "bash"}, "skipped_shell_features"),
        ({"code": "aws s3 mb s3://b && aws s3 ls", "language": "bash"}, "skipped_shell_features"),
        ({"code": "aws s3 ls 'oops", "language": "bash"}, "skipped_unparseable_quotes"),
        ({"code": "pip install awscli", "language": "bash"}, "skipped_not_aws"),
        ({"code": "sudo aws s3 ls", "language": "bash"}, "skipped_not_aws"),
        ({"code": "aws", "language": "bash"}, "skipped_not_aws"),
        ({"code": "", "language": "bash"}, "skipped_not_aws"),
        ({"code": "aws = make_client()", "language": "python"}, "skipped_not_aws"),
    ],
)
def test_plan_v1_skips(record, skip):
    assert plan_v1(record) == (None, skip)


CLASSIFY_CASES = [
    ('Could not connect to the endpoint URL: "http://127.0.0.1:9/"', "accepted_by_cli"),
    ('Connect timeout on endpoint URL: "http://127.0.0.1:9/"', "accepted_by_cli"),
    ("Unknown options: --name, my_Share-123", "rejected_unknown_option"),
    ("aws: error: argument operation: Invalid choice, valid choices", "rejected_unknown_command"),
    ("aws: error: argument command: invalid choice: 's33'", "rejected_unknown_command"),
    ("Parameter validation failed: Invalid length for x", "rejected_param_validation"),
    ("aws: error: the following arguments are required: --bucket", "rejected_missing_required"),
    ('Invalid base64: "abc"', "rejected_binary_format"),
    ("Error parsing parameter '--x': Unable to load paramfile file://a", "needs_local_file"),
    ("The user-provided path a.txt does not exist.", "needs_local_file"),
    ("[Errno 2] No such file or directory: 'a.txt'", "needs_local_file"),
    ("Error parsing parameter '--x': Expected: '=', received: 'EOF'", "rejected_malformed_value"),
    # Left as the pilot named it; triage decides this one needs a fixture.
    (
        "Error parsing parameter '--d': Blob values must be a path to a file.",
        "rejected_malformed_value",
    ),
    ("aws: error: argument --max-items: expected one argument", "rejected_argument_syntax"),
    ("aws: error: argument --ids: expected at least one argument", "rejected_argument_syntax"),
    ("Unable to locate credentials", "other"),
    ("", "other"),
]


@pytest.mark.parametrize(("stderr", "outcome"), CLASSIFY_CASES)
def test_classify_v1_names(stderr, outcome):
    assert classify_v1(255, stderr) == outcome


def test_classify_v1_exit_zero_and_timeout():
    assert classify_v1(0, "") == "exit_zero_no_network"
    assert classify_v1(0, "Unknown options: --x") == "rejected_unknown_option"
    assert classify_v1(None, "", timed_out=True) == "timeout"
    assert classify_v1(255, "Unknown options: --x", timed_out=True) == "timeout"
    assert classify_v1(None, "") == "other"


def test_classify_v1_keeps_the_pilot_order():
    assert classify_v1(255, "Unknown options: -x\nCould not connect to the endpoint URL") == (
        "accepted_by_cli"
    )
    assert classify_v1(255, "Error parsing parameter '--x': a.json does not exist") == (
        "needs_local_file"
    )
    assert classify_v1(255, "Error parsing parameter '--x': expected one argument") == (
        "rejected_malformed_value"
    )


def test_classify_v1_reads_the_same_stderr_tail_as_the_pilot():
    usage = "Unknown options: shown in a long usage text\n" + "x" * levels.STDERR_TAIL
    assert classify_v1(255, usage + "\nParameter validation failed:\n") == (
        "rejected_param_validation"
    )


def test_pilot_sample_is_the_800_commands():
    assert len(PILOT_ROWS) == 800
    assert len({(row["file"], row["idx"]) for row in PILOT_ROWS}) == 800


def test_classify_v1_agrees_with_every_pilot_run_but_one():
    ran = [row for row in PILOT_ROWS if row["rc"] is not None]
    assert len(ran) == 796
    changed = {
        (row["file"], row["idx"]): classify_v1(row["rc"], row["err"])
        for row in ran
        if classify_v1(row["rc"], row["err"]) != row["outcome"]
    }
    # CLI v1 tried to fetch the https:// value of --xks-proxy-uri-endpoint. The pilot counted
    # the failed fetch as acceptance because the message mentions the endpoint URL.
    assert changed == {("kms/update-custom-key-store.rst", 4): "rejected_url_param_fetch"}


def test_plan_v1_skips_windows_blocks():
    record = {"language": "cmd", "code": "aws ec2 create-ipam ^\n    --description x"}
    assert plan_v1(record) == (None, "skipped_windows_shell")


def _pilot_skip(row):
    return row["outcome"] if row["outcome"].startswith("skipped_") else None


def _pilot_args(cmd):
    """The arguments the pilot's prepare() passed to the CLI for a command it ran."""
    for op in (" | ", " > ", " >> ", " 2>"):
        cmd = cmd.split(op)[0]
    args = []
    tokens = iter(shlex.split(cmd)[1:])
    for token in tokens:
        if token == "--endpoint-url":
            next(tokens, None)
        elif not token.startswith("--endpoint-url="):
            args.append(token)
    return args


def test_plan_v1_skips_what_the_pilot_skipped_except_the_listed_rows():
    changed = {}
    for row in PILOT_ROWS:
        argv, skip = plan_v1({"code": row["cmd"], "language": "bash"})
        assert (argv is None) == (skip is not None)
        if skip != _pilot_skip(row):
            changed[(row["file"], row["idx"])] = skip
    assert changed == {key: skip for key, (skip, _reason) in SKIP_CHANGES.items()}


def test_plan_v1_builds_the_pilot_argv_except_the_listed_rows():
    compared = 0
    changed = set()
    for row in PILOT_ROWS:
        key = (row["file"], row["idx"])
        argv, skip = plan_v1({"code": row["cmd"], "language": "bash"})
        if skip or _pilot_skip(row):
            continue
        compared += 1
        assert argv[0] == "aws"
        assert argv[-4:] == TAIL
        if argv[1:-4] != _pilot_args(row["cmd"]):
            changed.add(key)
    assert compared == 795
    assert changed == set(ARGV_CHANGES)


def test_plan_v1_fixes_the_pipe_the_pilot_passed_to_the_cli():
    row = next(
        row
        for row in PILOT_ROWS
        if (row["file"], row["idx"]) == ("directconnect/describe-connection-loa.rst", 0)
    )
    assert row["outcome"] == "rejected_unknown_option"
    argv, _skip = plan_v1({"code": row["cmd"], "language": "bash"})
    assert argv[-6:-4] == ["--query", "loa.loaContent"]
    assert "--decode" not in argv
