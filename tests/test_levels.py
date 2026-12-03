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


# --- CLI v2 ---------------------------------------------------------------------------------
# stderr exactly as AWS CLI 2.43.2 printed it in the docproof-sandbox-v2 image with networking
# off, and the exit code it returned.

CLI_V2_USAGE = (
    "usage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\n"
    "To see help text, you can run:\n\n"
    "  aws help\n  aws <command> help\n  aws <command> <subcommand> help\n"
)
CLI_V2_PARSE = "\naws: [ERROR]: An error occurred (ParamValidation): "
CLI_V2_CASES = [
    # aws s3api list-buckets
    (
        255,
        '\naws: [ERROR]: Could not connect to the endpoint URL: "http://127.0.0.1:9/"\n',
        "accepted_by_cli",
    ),
    # aws s3 sync . s3://bucket --delete, aws s3 mb s3://bucket: no marker, as in v1
    (
        1,
        'fatal error: Could not connect to the endpoint URL: "http://127.0.0.1:9/bucket'
        '?list-type=2&prefix=&encoding-type=url"\n',
        "accepted_by_cli",
    ),
    (
        1,
        "make_bucket failed: s3://bucket Could not connect to the endpoint URL: "
        '"http://127.0.0.1:9/bucket"\n',
        "accepted_by_cli",
    ),
    # aws omics create-share ... --name my_Share-123
    (
        252,
        f"\nusage: {CLI_V2_USAGE}\n\naws: [ERROR]: Unknown options: --name, my_Share-123\n",
        "rejected_unknown_option",
    ),
    # aws ec2 describe-instances --instance-idz i-1 --filterz a --regoin us-west-2
    (
        252,
        f"\nusage: {CLI_V2_USAGE}\n\naws: [ERROR]: Unknown options: --instance-idz, --filterz, a, "
        "--regoin, us-west-2, i-1\n\nMaybe you meant:\n"
        "  * --instance-ids (instead of --instance-idz)\n"
        "  * --filters (instead of --filterz)\n  * --region (instead of --regoin)\n",
        "rejected_unknown_option",
    ),
    # aws s3 ls --nope: a command written in the CLI reports it as a parse error
    (252, CLI_V2_PARSE + "Unknown options: --nope\n", "rejected_unknown_option"),
    # aws ecr get-login --no-include-email --region us-east-1: removed in v2
    (
        252,
        CLI_V2_PARSE
        + f"argument operation: Found invalid choice 'get-login'\n\n\nusage: {CLI_V2_USAGE}",
        "rejected_unknown_command",
    ),
    # aws lakeformation get-work-unit --query-id x
    (
        252,
        CLI_V2_PARSE + "argument operation: Found invalid choice 'get-work-unit'\n\n"
        f"Maybe you meant:\n\n  * get-work-units\n\nusage: {CLI_V2_USAGE}",
        "rejected_unknown_command",
    ),
    # aws s33 ls
    (
        252,
        CLI_V2_PARSE + "argument command: Found invalid choice 's33'\n\n"
        f"Maybe you meant:\n\n  * s3\n\nusage: {CLI_V2_USAGE}",
        "rejected_unknown_command",
    ),
    # aws iam create-access-key --user-name ""
    (
        252,
        CLI_V2_PARSE + "Parameter validation failed:\n"
        "Invalid length for parameter UserName, value: 0, valid min length: 1\n",
        "rejected_param_validation",
    ),
    # aws s3api put-object --bucket b
    (
        252,
        CLI_V2_PARSE + f"the following arguments are required: --key\n\nusage: {CLI_V2_USAGE}",
        "rejected_missing_required",
    ),
    # aws lambda invoke --function-name my-function --payload '{ "name": "Bob" }' response.json
    (255, '\naws: [ERROR]: Invalid base64: "{ "name": "Bob" }"\n', "rejected_binary_format"),
    # aws kms encrypt --key-id ... --plaintext "hello world"
    (255, '\naws: [ERROR]: Invalid base64: "hello world"\n', "rejected_binary_format"),
    # aws iam create-policy --policy-name p --policy-document file://policy.json
    (
        252,
        CLI_V2_PARSE + "Error parsing parameter '--policy-document': Unable to load paramfile "
        "file://policy.json: [Errno 2] No such file or directory: 'policy.json'\n",
        "needs_local_file",
    ),
    # aws s3 cp nofile.txt s3://bucket/key
    (
        255,
        "\naws: [ERROR]: The user-provided path nofile.txt does not exist.\n",
        "needs_local_file",
    ),
    # aws dynamodb put-item --table-name t --item '{"a": {"S": "x"'
    (
        252,
        CLI_V2_PARSE + "Error parsing parameter '--item': Invalid JSON: Expecting ',' delimiter: "
        'line 1 column 16 (char 15)\nJSON received: {"a": {"S": "x"\n',
        "rejected_malformed_value",
    ),
    # aws ec2 describe-instances --filters Name
    (
        252,
        CLI_V2_PARSE + "Error parsing parameter '--filters': Expected: '=', received: 'EOF' "
        "for input:\n Name\n    ^\n",
        "rejected_malformed_value",
    ),
    # aws s3api put-object --bucket b --key k --body MySampleImage.png (triage: a fixture)
    (
        252,
        CLI_V2_PARSE + "Error parsing parameter '--body': Blob values must be a path to a file.\n",
        "rejected_malformed_value",
    ),
    # aws s3api list-objects --bucket b --max-items
    (
        252,
        CLI_V2_PARSE + f"argument --max-items: expected one argument\n\nusage: {CLI_V2_USAGE}",
        "rejected_argument_syntax",
    ),
    # aws s3api put-object --bucket b --cli-error-format json: no marker, the tail is read
    (
        252,
        '{\n    "Code": "ParamValidation",\n    "Message": "the following arguments are '
        'required: --key\\n\\nusage: aws [options] <command> <subcommand> ..."\n}\n',
        "rejected_missing_required",
    ),
    # Named "other" in v1 too: an ambiguous prefix, and a prompt with no terminal to show it
    # on (aws s3api list-buckets --cli-auto-prompt, aws configure sso, aws iam wizard new-role).
    (
        252,
        CLI_V2_PARSE + "ambiguous option: --max could match --max-results, --max-items\n\n"
        f"usage: {CLI_V2_USAGE}",
        "other",
    ),
    (255, "Warning: Input is not a terminal (fd=0).\n\naws: [ERROR]:\n", "other"),
    # aws sso login
    (
        253,
        "\naws: [ERROR]: An error occurred (Configuration): Missing the following required "
        "SSO configuration values: sso_start_url, sso_region. To make sure this profile is "
        "properly configured to use SSO, please run: aws configure sso\n",
        "other",
    ),
]


@pytest.mark.parametrize(("returncode", "stderr", "outcome"), CLI_V2_CASES)
def test_classify_v1_names_what_cli_v2_says(returncode, stderr, outcome):
    assert classify_v1(returncode, stderr) == outcome


def test_classify_v1_reads_a_v2_message_from_its_marker_not_from_the_tail():
    # v2 lists up to three suggestions per unknown option after the message, so the words
    # "Unknown options" can be more than STDERR_TAIL characters from the end.
    names = [f"--instance-idz{n}" for n in range(12)]
    stderr = f"\nusage: {CLI_V2_USAGE}\n\naws: [ERROR]: Unknown options: {', '.join(names)}\n"
    stderr += "\nMaybe you meant:\n"
    stderr += "".join(f"  * --instance-ids (instead of {name})\n" for name in names)
    assert "Unknown options" not in stderr[-levels.STDERR_TAIL :]
    assert classify_v1(252, stderr) == "rejected_unknown_option"
    # The same holds for a long list of validation errors under one heading.
    problems = "Invalid length for parameter Name, value: 0, valid min length: 1\n" * 12
    assert classify_v1(252, CLI_V2_PARSE + "Parameter validation failed:\n" + problems) == (
        "rejected_param_validation"
    )


def test_classify_v1_reads_the_last_v2_message():
    # With --debug the log comes first and the message last (aws s3api list-buckets --debug).
    log = (
        "2026-12-03 09:34:41,512 - MainThread - awscli.clidriver - DEBUG - Arguments entered "
        "to CLI: ['s3api', 'list-buckets', '--debug']\n"
        'botocore.exceptions.EndpointConnectionError: Could not connect to the endpoint URL: "'
        'http://127.0.0.1:9/"\n'
    )
    assert classify_v1(252, log + CLI_V2_PARSE + "Unknown options: --nope\n") == (
        "rejected_unknown_option"
    )
    accepted = '\naws: [ERROR]: Could not connect to the endpoint URL: "http://127.0.0.1:9/"\n'
    assert (
        classify_v1(255, CLI_V2_PARSE + "Unknown options: --nope\n" + accepted) == "accepted_by_cli"
    )


def test_the_v2_marker_is_not_in_any_v1_run_of_the_pilot():
    # So reading from the marker cannot change how a CLI v1 run is named.
    assert not [row for row in PILOT_ROWS if levels.CLI_V2_ERROR_PREFIX in (row["err"] or "")]
    assert classify_v1(2, "aws: error: argument --max-items: expected one argument") == (
        "rejected_argument_syntax"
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


# --- CLI v2's S3 transfers, through the Common Runtime ---------------------------------------

CRT_REFUSED = (
    "download failed: s3://amzn-s3-demo-bucket/stream.txt to - "
    "AWS_IO_SOCKET_CONNECTION_REFUSED: socket connection refused."
)
CRT_DNS = (
    "delete failed: s3://arn:aws:s3:us-west-2:123456789012:accesspoint/myaccesspoint/mykey "
    "AWS_IO_DNS_QUERY_FAILED: A nonrecoverable failure when query to dns occurred."
)


@pytest.mark.parametrize("stderr", [CRT_REFUSED, CRT_DNS])
def test_a_crt_transfer_stopped_by_the_dead_network_was_accepted_by_the_cli(stderr):
    # Both texts are what 2.43.2 printed for s3/cp.rst#14 and s3/rm.rst#4 with networking off.
    assert levels.classify_v1(1, stderr) == "accepted_by_cli"


def test_a_crt_error_that_is_not_about_the_network_is_not_a_pass():
    stderr = "upload failed: ./a to s3://b/a AWS_ERROR_FILE_INVALID_PATH: Invalid file path."
    assert levels.classify_v1(1, stderr) == "other"
