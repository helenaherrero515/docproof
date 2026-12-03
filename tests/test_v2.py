"""V2: the plan, the outcome names, and `run_v2`'s handling of pages and emulators.

The first half needs no Docker: fakes stand in for the emulator and the runner. The stderr
texts are what awscli 1.46.3 printed in real runs against Moto 5.2.6; the Moto logs are cut
down to the lines that decide. The second half is marked `docker` and is skipped when
Docker, the sandbox image or the Moto image is missing.
"""

import dataclasses
import json
import threading
import time

import pytest

from docproof import sandbox
from docproof.sandbox import moto, runner
from docproof.sandbox.levels import DEAD_ENDPOINT
from docproof.sandbox.runner import RunResult, SandboxError
from docproof.sandbox.v2 import classify_v2, emulator_reason, plan_v2, wants_emulator_log

ENDPOINT = "http://moto:5000"
PREFIX = ["env", f"HTTP_PROXY={ENDPOINT}"]
TAIL = ["--endpoint-url", ENDPOINT]

HTML_500 = (
    "<!doctype html>\n<html lang=en>\n<title>500 Internal Server Error</title>\n"
    "<h1>Internal Server Error</h1>\n<p>The server encountered an internal error and was "
    "unable to complete your request. Either the server is overloaded or there is an error "
    "in the application.</p>\n"
)
HTML_404 = (
    "<!doctype html>\n<html lang=en>\n<title>404 Not Found</title>\n<h1>Not Found</h1>\n"
    "<p>The requested URL was not found on the server. If you entered the URL manually "
    "please check your spelling and try again.</p>\n"
)
# The three ways the CLI shows a failure inside Moto, depending on the service's protocol.
ERROR_500 = (
    "\nAn error occurred (500) when calling the ApplyArchiveRule operation "
    "(reached max retries: 0): " + HTML_500
)
UNPARSED_500 = (
    "\nUnable to parse response (syntax error: line 1, column 0), invalid XML received. "
    "Further retries may succeed:\nb" + repr(HTML_500) + "\n"
)
BARE_500 = (
    "\nAn error occurred (500) when calling the DisassociateDistributionWebACL operation "
    "(reached max retries: 0): Internal Server Error\n"
)
ERROR_404 = "\nAn error occurred (404) when calling the ListBackupJobs operation: " + HTML_404
# What Moto logged for such requests.
LOG_NO_SERVICE = (
    "Unable to find appropriate backend for access-analyzer.us-east-1.amazonaws.com.Remember "
    "to add the URL to urls.py, and run scripts/update_backend_index.py to index it.\n"
    '172.18.0.3 - - [03/Dec/2026 09:34:20] "PUT http://moto:5000/archive-rule HTTP/1.1" 500 -\n'
    "Error on request:\nTraceback (most recent call last):\n"
    '  File "/usr/local/lib/python3.12/site-packages/moto/backends.py", line 844, in get_backend\n'
    '    safe_name = name.replace("-", "")\n'
    "AttributeError: 'NoneType' object has no attribute 'replace'"
)
LOG_NO_ACTION = (
    '172.18.0.3 - - [03/Dec/2026 09:35:30] "POST http://moto:5000/ HTTP/1.1" 500 -\n'
    "Error on request:\nTraceback (most recent call last):\n"
    '  File "/usr/local/lib/python3.12/site-packages/moto/core/responses.py", line 504, in '
    "call_action\n"
    '    raise NotImplementedError(f"The {action} action has not been implemented")\n'
    "NotImplementedError: The describe_network_insights_analyses action has not been implemented"
)
LOG_NOT_YET = (
    '172.18.0.3 - - [03/Dec/2026 09:37:40] "PATCH http://moto:5000/untag HTTP/1.1" 500 -\n'
    "Error on request:\nTraceback (most recent call last):\n"
    "NotImplementedError: ResourceGroups.untag with non-resource-group Arn parameter is not yet "
    "implemented"
)
LOG_NO_ROUTE = (
    '172.18.0.3 - - [03/Dec/2026 09:34:32] "GET http://moto:5000/backup-jobs/?state=COMPLETED '
    'HTTP/1.1" 404 -'
)
LOG_CRASH = (
    '172.18.0.3 - - [03/Dec/2026 09:36:01] "POST http://moto:5000/ HTTP/1.1" 500 -\n'
    "Error on request:\nTraceback (most recent call last):\n"
    "KeyError: 'us-west-2a'"
)


def error(code, operation, message):
    return f"\nAn error occurred ({code}) when calling the {operation} operation: {message}\n"


def command(file, line, code, **extra):
    return {
        "id": f"{file}#{line}",
        "kind": "command",
        "language": "bash",
        "source": {"file": file, "line": line},
        "code": code,
        **extra,
    }


# --- the plan -----------------------------------------------------------------------------


def test_plan_v2_aims_the_command_at_the_emulator():
    record = command("a.rst", 1, "aws s3api put-object \\\n    --bucket my-bucket --key 'a b.txt'")
    argv, skip = plan_v2(record, ENDPOINT)
    assert skip is None
    assert argv == [
        *PREFIX, "aws", "s3api", "put-object", "--bucket", "my-bucket", "--key", "a b.txt", *TAIL
    ]  # fmt: skip
    assert DEAD_ENDPOINT not in argv


@pytest.mark.parametrize(
    "code",
    [
        "aws s3 ls --endpoint-url https://s3.eu-west-1.amazonaws.com --region eu-west-1",
        "aws s3 ls --endpoint-url=https://s3.eu-west-1.amazonaws.com --region eu-west-1",
        "aws --endpoint-url http://localhost:4566 s3 ls --region eu-west-1",
    ],
)
def test_plan_v2_removes_an_endpoint_the_doc_supplies(code):
    argv, _ = plan_v2(command("a.rst", 1, code), ENDPOINT)
    assert argv == [*PREFIX, "aws", "s3", "ls", "--region", "eu-west-1", *TAIL]


def test_plan_v2_uses_the_endpoint_it_is_given():
    argv, _ = plan_v2(command("a.rst", 1, "aws sqs list-queues"), "http://emulator:4566")
    assert argv == [
        "env", "HTTP_PROXY=http://emulator:4566", "aws", "sqs", "list-queues",
        "--endpoint-url", "http://emulator:4566",
    ]  # fmt: skip


def test_plan_v2_cannot_be_talked_out_of_the_proxy_by_the_doc():
    # Everything the doc wrote comes after `aws`, where `env` no longer reads assignments.
    argv, _ = plan_v2(
        command("a.rst", 1, "aws s3 ls HTTP_PROXY=http://evil -u NO_PROXY=*"), ENDPOINT
    )
    assert argv[:3] == [*PREFIX, "aws"]
    assert argv[3:] == ["s3", "ls", "HTTP_PROXY=http://evil", "-u", "NO_PROXY=*", *TAIL]


@pytest.mark.parametrize(
    ("language", "code", "skip"),
    [
        ("bash", "aws s3 ls s3://$BUCKET", "skipped_shell_features"),
        ("bash", "aws s3 ls 'oops", "skipped_unparseable_quotes"),
        ("bash", "pip install awscli", "skipped_not_aws"),
        ("bash", "HTTP_PROXY=http://evil aws s3 ls", "skipped_shell_features"),
        ("cmd", "aws s3 ls ^\n    --region us-east-1", "skipped_windows_shell"),
        ("python", "import boto3", "skipped_not_aws"),
        ("json", '{"a": 1}', "skipped_not_aws"),
    ],
)
def test_plan_v2_skips_what_plan_v1_skips(language, code, skip):
    record = command("a.rst", 1, code, language=language)
    assert plan_v2(record, ENDPOINT) == (None, skip)
    assert sandbox.levels.plan_v1(record) == (None, skip)


# --- the outcome names --------------------------------------------------------------------

# Each row: the exit code and stderr of a real run, what Moto logged for it, the outcome.
# fmt: off
REAL_RUNS = [
    # Moto lacks the service, the operation, or (REST services) the route.
    (255, ERROR_500, LOG_NO_SERVICE, "emulator_not_implemented"),
    (255, UNPARSED_500, LOG_NO_ACTION, "emulator_not_implemented"),
    (255, ERROR_500, LOG_NO_ACTION, "emulator_not_implemented"),
    (255, BARE_500, LOG_NO_ACTION, "emulator_not_implemented"),
    (255, ERROR_500, LOG_NOT_YET, "emulator_not_implemented"),
    (255, ERROR_404, LOG_NO_ROUTE, "emulator_not_implemented"),
    (255, ERROR_404, "", "emulator_not_implemented"),
    # The same answer for a crash inside Moto: only its log tells them apart.
    (255, UNPARSED_500, LOG_CRASH, "emulator_error"),
    (255, ERROR_500, LOG_CRASH, "emulator_error"),
    (255, BARE_500, LOG_CRASH, "emulator_error"),
    (255, ERROR_500, "", "emulator_error"),
    (255, UNPARSED_500, "", "emulator_error"),
    (255, BARE_500, "", "emulator_error"),
    # Something the command names is not there.
    (255, error("NoSuchBucket", "GetPublicAccessBlock", "The specified bucket does not exist"),
     "", "missing_resource"),
    (255, error("ResourceNotFoundException", "GetCertificate", "Resource arn:aws:acm-pca:"
                "us-west-2:123456789012:certificate-authority/12345678-1234-1234-1234-123456789012"
                " not found"), "", "missing_resource"),
    (255, error("AWS.SimpleQueueService.NonExistentQueue", "GetQueueAttributes",
                "The specified queue does not exist."), "", "missing_resource"),
    (255, error("NotFound", "SetPlatformApplicationAttributes",
                "PlatformApplication does not exist"), "", "missing_resource"),
    (255, error("NotFoundException", "DeleteBudget", "Unable to delete budget: Example Budget - "
                "the budget doesn't exist. Try creating it first."), "", "missing_resource"),
    (255, error("ClusterNotFoundFault", "UntagResource", "Cluster not found."),
     "", "missing_resource"),
    (255, error("EntityDoesNotExistException", "DescribeTrusts",
                "Directory d-a1b2c3d4e5 does not exist"), "", "missing_resource"),
    (255, error("SubnetNotFound", "CreateMountTarget",
                "The subnet ID 'subnet-02bf4c428bexample' does not exist"), "", "missing_resource"),
    (255, error("NoSuchEntity", "DetachRolePolicy", "Policy arn:aws:iam::123456789012:policy/"
                "FederatedTesterAccessPolicy was not found."), "", "missing_resource"),
    (255, error("InvalidSubnetID.NotFound", "CreateDBSubnetGroup",
                "The subnet ID 'subnet-0a1dc4e1a6f123456' does not exist"), "", "missing_resource"),
    (255, error("NoSuchHostedZone", "ListQueryLoggingConfigs",
                "No hosted zone found with ID: Z1OX3WQEXAMPLE"), "", "missing_resource"),
    (255, error("NamespaceNotFound", "GetNamespace", "ns-abcd1234xmpl5678"),
     "", "missing_resource"),
    (255, error("InvalidDocument", "DescribeDocument", "The specified document does not exist."),
     "", "missing_resource"),
    (255, error("UnknownResourceFault", "ListActivityTypes", "Unknown domain: DataFrobtzz"),
     "", "missing_resource"),
    (255, error("404", "StartQueryExecution", ""), "", "missing_resource"),
    (1, "download failed: s3://amzn-s3-demo-bucket/stream.txt to - An error occurred (404) when "
        "calling the HeadObject operation: Not Found\n", "", "missing_resource"),
    (255, "\nWaiter StackUpdateComplete failed: Waiter encountered a terminal failure state: "
          "Matched expected service error code: ValidationError\n", "", "missing_resource"),
    # Something the command creates is there already.
    (255, error("ResourceInUseException", "CreateTable", "Table already exists: MusicCollection"),
     "", "already_exists"),
    (1, "make_bucket failed: s3://amzn-s3-demo-bucket An error occurred (BucketAlreadyOwnedByYou)"
        " when calling the CreateBucket operation: Your previous request to create the named "
        "bucket succeeded and you already own it.\n", "", "already_exists"),
    # Any other answer from the service.
    (255, error("BadRequestException", "CreateFilter", "The request is rejected because the "
                "input detectorId is not owned by the current account."), "", "service_error"),
    (255, error("InvalidParameter", "Publish", "Phone number does not meet the E164 format"),
     "", "service_error"),
    (255, error("OperationNotPermittedException", "EnableSharingWithAwsOrganization",
                "Unable to enable sharing with AWS Organizations. Received AccessDeniedException "
                "from AWSOrganizations with the following error message: You don't have "
                "permissions to access this resource."), "", "service_error"),
    # The CLI refused before sending anything: the V1 names.
    (255, "\nError parsing parameter '--global-secondary-indexes': Unable to load paramfile "
          "file://gsi.json: [Errno 2] No such file or directory: 'gsi.json'\n",
     "", "needs_local_file"),
    (255, "\nUnknown options: --name, my_Share-123\n", "", "rejected_unknown_option"),
    (2, "usage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\naws: error: "
        "argument operation: Invalid choice, valid choices are:\n\ncreate-share\n",
     "", "rejected_unknown_command"),
    (255, "\nParameter validation failed:\nInvalid length for parameter id, value: 3, valid min "
          "length: 10\n", "", "rejected_param_validation"),
    (2, "aws: error: the following arguments are required: --bucket\n",
     "", "rejected_missing_required"),
    (255, "\nError parsing parameter '--template-url': Unable to retrieve http://example.com/"
          "t.json: received non 200 status code of 404\n", "", "rejected_url_param_fetch"),
    # No request reached the emulator: without the proxy setting, a prefixed host name.
    (255, '\nCould not connect to the endpoint URL: "http://analytics-moto:5000/variantStores"\n',
     "", "emulator_unreachable"),
    (255, '\nConnect timeout on endpoint URL: "http://moto:5000/"\n', "", "emulator_unreachable"),
    # Nothing recognised.
    (255, "\nA trail could not be found for arn:aws:cloudtrail:us-east-1:123456789012:trail/"
          "Trail1\n", "", "other"),
    (255, "\nThe config profile (dev) could not be found\n", "", "other"),
    (1, "", "", "other"),
]
# fmt: on


@pytest.mark.parametrize(("returncode", "stderr", "log", "expected"), REAL_RUNS)
def test_classify_v2_names_real_runs(returncode, stderr, log, expected):
    assert classify_v2(returncode, "", stderr, emulator_log=log) == expected


def test_classify_v2_passes_exit_zero_whatever_was_printed():
    assert classify_v2(0, '{\n    "Location": "/my-bucket"\n}\n', "") == "executed"
    assert classify_v2(0, "", "") == "executed"
    assert classify_v2(0, HTML_500, "warning: the bucket does not exist\n") == "executed"


def test_classify_v2_timeout_wins_over_everything():
    assert classify_v2(None, "", "", True) == "timeout"
    assert classify_v2(None, "partial", ERROR_500, True, LOG_NO_ACTION) == "timeout"


def test_classify_v2_never_gives_a_failed_run_a_passing_name():
    for stderr in ["", "x", 'Could not connect to the endpoint URL: "http://moto:5000/"']:
        for returncode in (1, 2, 254, 255):
            outcome = classify_v2(returncode, "", stderr)
            assert outcome not in ("executed", "accepted_by_cli", "exit_zero_no_network")


def test_a_service_answer_is_not_read_as_a_missing_local_file():
    stderr = error("NoSuchKey", "GetObject", "The specified key does not exist.")
    assert sandbox.levels.classify_v1(255, stderr) == "needs_local_file"  # V1 would misread it
    assert classify_v2(255, "", stderr) == "missing_resource"


def test_a_missing_parameter_is_not_a_missing_resource():
    stderr = error("MissingParameter", "CreateTags", "The request must contain the parameter x")
    assert classify_v2(255, "", stderr) == "service_error"


def test_classify_v2_reads_the_end_of_a_long_stderr():
    debug = "2026-12-03 09:22:15,419 - MainThread - botocore.endpoint - DEBUG - x\n" * 2000
    stderr = debug + error("NoSuchBucket", "ListObjectsV2", "The specified bucket does not exist")
    assert classify_v2(255, "", stderr) == "missing_resource"


def test_wants_emulator_log_only_when_moto_answered_outside_the_protocol():
    for stderr in (ERROR_500, UNPARSED_500, BARE_500, ERROR_404):
        assert wants_emulator_log(255, stderr)
        assert not wants_emulator_log(0, stderr)
        assert not wants_emulator_log(None, stderr)
    assert not wants_emulator_log(1, error("404", "HeadObject", "Not Found"))
    assert not wants_emulator_log(255, error("NoSuchBucket", "GetObjectAcl", "does not exist"))
    assert not wants_emulator_log(255, "")


def test_emulator_reason_is_the_line_that_says_why():
    assert emulator_reason(LOG_NO_SERVICE).startswith(
        "Unable to find appropriate backend for access-analyzer.us-east-1.amazonaws.com"
    )
    assert emulator_reason(LOG_NO_ACTION) == (
        "NotImplementedError: The describe_network_insights_analyses action has not been "
        "implemented"
    )
    assert emulator_reason(LOG_CRASH) == "KeyError: 'us-west-2a'"
    assert emulator_reason(LOG_NO_ROUTE).endswith('HTTP/1.1" 404 -')
    assert emulator_reason("") == ""


# --- run_v2 with a fake emulator and a fake runner -----------------------------------------


class World:
    """Fake emulators and a fake runner that write down, in order, everything that happens."""

    def __init__(self, monkeypatch):
        self.events = []  # (what, network, detail)
        self.servers = []
        self.fail_start = set()  # numbers of the servers that will not start
        self.fail_reset = set()
        self.reply = lambda argv: RunResult(0, "ok", "", 0.25, False)
        self.log = ""
        self.ready_checks = 0
        self.lock = threading.Lock()
        monkeypatch.setattr(runner, "run_argv", self.run_argv)
        monkeypatch.setattr(runner, "check_ready", self.check_ready)
        monkeypatch.setattr(moto, "check_ready", self.check_ready)

    def check_ready(self, *args):
        self.ready_checks += 1

    def note(self, what, network, detail=None):
        with self.lock:
            self.events.append((what, network, detail))

    def server(self, config):
        with self.lock:
            fake = FakeServer(self, len(self.servers), config)
            self.servers.append(fake)
        return fake

    def run_argv(self, argv, config):
        self.note("run", config.network, argv)
        time.sleep(0.01)
        return self.reply(argv)

    def ran(self):
        """The commands that ran, each as the doc's own tokens, in order."""
        return [" ".join(d[3:-2]) for what, _network, d in self.events if what == "run"]

    def what(self, network=None):
        return [what for what, where, _ in self.events if network in (None, where)]


class FakeServer:
    endpoint = ENDPOINT

    def __init__(self, world, number, config):
        self.world, self.number = world, number
        self.config = dataclasses.replace(config, network=f"net{number}")

    def start(self):
        self.world.note("start", self.config.network)
        if self.number in self.world.fail_start:
            raise SandboxError("Moto did not become ready: connection refused")

    def reset(self):
        self.world.note("reset", self.config.network)
        if self.number in self.world.fail_reset:
            raise SandboxError("docker exec failed (exit 1): container is not running")

    def stop(self):
        self.world.note("stop", self.config.network)

    def request_log(self):
        self.world.note("log", self.config.network)
        return self.world.log


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def run_v2(world, records, **options):
    sandbox.run_v2(records, server=world.server, **options)


def test_run_v2_writes_the_v2_section_and_nothing_else(world):
    world.reply = lambda argv: RunResult(0, '{"QueueUrls": []}\n', "  a warning \n", 1.23456, False)
    run = {"level": "V1", "outcome": "accepted_by_cli", "error": "x", "returncode": 255}
    records = [
        command("sqs.rst", 5, "aws sqs list-queues", run=dict(run)),
        {"id": "sqs.rst#output0", "kind": "output", "code": "{}", "source": {"file": "sqs.rst"}},
    ]
    run_v2(world, records)
    assert records[0]["v2"] == {
        "level": "V2",
        "outcome": "executed",
        "error": "a warning",
        "output": '{"QueueUrls": []}\n',
        "returncode": 0,
        "duration": 1.235,
    }
    assert records[0]["run"] == run
    assert set(records[0]) == {"id", "kind", "language", "source", "code", "run", "v2"}
    assert "v2" not in records[1]
    (ran,) = [detail for what, _, detail in world.events if what == "run"]
    assert ran == [*PREFIX, "aws", "sqs", "list-queues", *TAIL]


def test_a_page_runs_in_file_order_on_one_emulator_and_pages_never_share_state(world):
    records = [
        command("b.rst", 9, "aws s3api put-object --bucket b --key k"),
        command("a.rst", 4, "aws sqs create-queue --queue-name q"),
        command("b.rst", 2, "aws s3api create-bucket --bucket b"),
        command("b.rst", 30, "aws s3api list-objects-v2 --bucket b"),
        command("a.rst", 8, "aws sqs list-queues"),
    ]
    run_v2(world, records, workers=1)
    assert world.what() == ["start", "run", "run", "run", "reset", "run", "run", "stop"]
    assert world.ran() == [
        "s3api create-bucket --bucket b",
        "s3api put-object --bucket b --key k",
        "s3api list-objects-v2 --bucket b",
        "sqs create-queue --queue-name q",
        "sqs list-queues",
    ]
    assert len({network for _what, network, _detail in world.events}) == 1
    assert all(record["v2"]["outcome"] == "executed" for record in records)


def test_pages_in_parallel_each_start_from_an_emulator_with_no_state(world):
    records = [
        command(f"page{page}.rst", line, f"aws s3api create-bucket --bucket p{page}-{line}")
        for line in (3, 2, 1)
        for page in range(9)
    ]
    run_v2(world, records, workers=3)
    assert 1 <= len(world.servers) <= 3
    seen = []
    for server in world.servers:
        network = server.config.network
        mine = [(what, d) for what, where, d in world.events if where == network]
        assert mine[0][0] == "start" and mine[-1][0] == "stop"
        segment = None
        for what, detail in mine[:-1]:
            if what in ("start", "reset"):
                segment = []
                seen.append(segment)
            else:
                segment.append(detail[detail.index("--bucket") + 1])
    # Every page ran whole, alone and in file order between two clean states.
    assert sorted(seen) == [[f"p{page}-{line}" for line in (1, 2, 3)] for page in range(9)]


def test_skipped_records_get_a_section_without_a_run(world):
    records = [
        command("a.rst", 1, "aws s3 ls s3://$BUCKET"),
        command("a.rst", 5, "aws s3 ls ^\n  --region us-east-1", language="cmd"),
        command("a.rst", 9, "aws s3 ls"),
    ]
    run_v2(world, records)
    assert records[0]["v2"] == {
        "level": "V2", "outcome": "skipped_shell_features", "error": "", "output": "",
    }  # fmt: skip
    assert records[1]["v2"]["outcome"] == "skipped_windows_shell"
    assert records[2]["v2"]["outcome"] == "executed"
    assert world.ran() == ["s3 ls"]


def test_nothing_to_run_touches_no_docker(world):
    records = [command("a.rst", 1, "pip install awscli"), {"kind": "output", "code": "{}"}]
    run_v2(world, records)
    run_v2(world, [])
    assert records[0]["v2"]["outcome"] == "skipped_not_aws"
    assert (world.events, world.servers, world.ready_checks) == ([], [], 0)


def test_an_emulator_that_does_not_start_is_a_sandbox_error_for_its_page_only(world):
    world.fail_start = {0}
    records = [
        command("a.rst", 1, "aws s3 ls"),
        command("a.rst", 2, "aws s3 mb s3://b"),
        command("b.rst", 1, "aws sqs list-queues"),
    ]
    run_v2(world, records, workers=1)
    for record in records[:2]:
        assert record["v2"] == {
            "level": "V2",
            "outcome": "sandbox_error",
            "error": "Moto did not become ready: connection refused",
            "output": "",
        }
    assert records[2]["v2"]["outcome"] == "executed"
    assert world.what() == ["start", "start", "run", "stop"]
    assert world.ran() == ["sqs list-queues"]


def test_an_emulator_that_does_not_confirm_the_reset_is_replaced(world):
    world.fail_reset = {0}
    records = [command("a.rst", 1, "aws s3 mb s3://b"), command("b.rst", 1, "aws s3 ls")]
    run_v2(world, records, workers=1)
    assert world.events[:3] == [("start", "net0", None), ("run", "net0", world.events[1][2]),
                                ("reset", "net0", None)]  # fmt: skip
    assert world.what()[3:] == ["stop", "start", "run", "stop"]
    assert world.events[5][1] == "net1"  # the second page ran on the new emulator
    assert [record["v2"]["outcome"] for record in records] == ["executed", "executed"]


@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        (
            RunResult(None, "", "docker: Error response from daemon: network gone", 0.4, False),
            "sandbox_error",
        ),
        (RunResult(None, "partial", "", 20.0, True), "timeout"),
        (RunResult(255, "", "\nUnknown options: --name\n", 3.0, False), "rejected_unknown_option"),
        (
            RunResult(
                255, "", error("NoSuchBucket", "ListObjectsV2", "does not exist"), 3.0, False
            ),
            "missing_resource",
        ),
    ],
)
def test_run_v2_names_the_outcome(world, result, outcome):
    world.reply = lambda argv: result
    records = [command("a.rst", 1, "aws s3 ls s3://my-bucket")]
    run_v2(world, records)
    section = records[0]["v2"]
    assert (section["outcome"], section["returncode"]) == (outcome, result.returncode)
    assert section["error"] == result.stderr.strip()
    assert section["output"] == result.stdout
    assert "log" not in world.what()  # Moto's log is read only for an error page


def test_run_v2_reads_motos_log_to_name_an_error_page(world):
    world.reply = lambda argv: RunResult(255, "", UNPARSED_500, 3.0, False)
    world.log = LOG_NO_ACTION
    records = [command("a.rst", 1, "aws ec2 describe-network-insights-analyses")]
    run_v2(world, records)
    assert world.what() == ["start", "run", "log", "stop"]
    section = records[0]["v2"]
    assert section["outcome"] == "emulator_not_implemented"
    assert section["error"].startswith("Unable to parse response")
    assert section["error"].endswith(
        "\n[moto] NotImplementedError: The describe_network_insights_analyses action has not "
        "been implemented"
    )

    world.log = LOG_CRASH
    run_v2(world, records)
    assert records[0]["v2"]["outcome"] == "emulator_error"
    assert records[0]["v2"]["error"].endswith("\n[moto] KeyError: 'us-west-2a'")


def test_run_v2_caps_what_a_record_keeps(world):
    world.reply = lambda argv: RunResult(1, "o" * 50_000, "e" * 50_000, 3.0, False)
    records = [command("a.rst", 1, "aws s3 ls")]
    run_v2(world, records)
    assert records[0]["v2"]["output"] == "o" * 20_000
    assert records[0]["v2"]["error"] == "e" * 2_000


def test_on_result_is_called_once_per_command_record(world):
    world.reply = lambda argv: RunResult(0, " ".join(argv[3:5]), "", 0.1, False)
    records = [
        command("a.rst", 1, "aws s3 ls"),
        {"id": "a.rst#output0", "kind": "output", "code": "{}", "source": {"file": "a.rst"}},
        command("a.rst", 2, "aws s3 ls s3://$BUCKET"),
        command("b.rst", 1, "aws sqs list-queues"),
    ]
    seen = {}
    run_v2(world, records, workers=2, on_result=lambda index, result: seen.update({index: result}))
    assert set(seen) == {0, 1, 2}  # positions among the command records
    assert (seen[0].stdout, seen[1], seen[2].stdout) == ("s3 ls", None, "sqs list-queues")


def test_every_emulator_is_removed_when_the_run_is_interrupted(world):
    def interrupt(index, result):
        raise KeyboardInterrupt

    records = [command(f"p{page}.rst", 1, "aws s3 ls") for page in range(40)]
    with pytest.raises(KeyboardInterrupt):
        run_v2(world, records, workers=4, on_result=interrupt)
    assert 1 <= len(world.servers) <= 4
    for server in world.servers:
        assert world.what(server.config.network)[-1] == "stop"
    assert len(world.ran()) < len(records)
    assert sum("v2" in record for record in records) < len(records)


def test_every_emulator_is_removed_when_the_runner_raises(world):
    def no_docker(argv):
        raise SandboxError("Docker is not installed or not on PATH")

    world.reply = no_docker
    records = [command(f"p{page}.rst", 1, "aws s3 ls") for page in range(6)]
    with pytest.raises(SandboxError, match="not installed"):
        run_v2(world, records, workers=2)
    assert world.what().count("start") == world.what().count("stop") >= 1


def test_run_v2_raises_before_anything_starts_when_docker_is_not_ready(world, monkeypatch):
    def not_built(*args):
        raise SandboxError("Emulator image 'docproof-moto' is not built.")

    monkeypatch.setattr(moto, "check_ready", not_built)
    records = [command("a.rst", 1, "aws s3 ls"), command("a.rst", 2, "pip install x")]
    with pytest.raises(SandboxError, match="not built"):
        run_v2(world, records)
    assert (world.events, world.servers) == ([], [])


def test_run_v2_refuses_bad_input_before_anything_starts(world):
    with pytest.raises(ValueError, match="workers"):
        run_v2(world, [command("a.rst", 1, "aws s3 ls")], workers=0)
    assert (world.events, world.servers, world.ready_checks) == ([], [], 0)


# --- real containers ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def docker_problem():
    try:
        runner.check_ready()
        moto.check_ready()
    except SandboxError as exc:
        return str(exc)
    return None


@pytest.fixture(autouse=True)
def _skip_docker_tests_without_docker(request):
    if request.node.get_closest_marker("docker"):
        problem = request.getfixturevalue("docker_problem")
        if problem:
            pytest.skip(problem)


class Tracked:
    """Real emulators, remembered so that a test can check that none is left."""

    def __init__(self, **options):
        self.options = options
        self.servers = []

    def __call__(self, config):
        self.servers.append(moto.MotoServer(config, **self.options))
        return self.servers[-1]

    def left_behind(self):
        names = runner._launch(["docker", "ps", "--all", "--format", "{{.Names}}"], 30)[1]
        names += runner._launch(["docker", "network", "ls", "--format", "{{.Name}}"], 30)[1]
        ours = {name for server in self.servers for name in (server.name, server.network)}
        return sorted(ours & set(names.decode().split()))


@pytest.mark.docker
def test_two_pages_against_the_real_emulator():
    records = [
        # A page whose steps build on each other.
        command("bucket.md", 3, "aws s3api create-bucket --bucket docproof-page"),
        command("bucket.md", 7, "aws s3api put-object --bucket docproof-page --key notes/a.txt"),
        command(
            "bucket.md", 12,
            "aws s3api list-objects-v2 --bucket docproof-page --query 'Contents[].Key'",
        ),
        # The next page on the same emulator must not see that bucket.
        command("other.md", 2, "aws s3api list-buckets --query 'Buckets[].Name'"),
        command("other.md", 6, "aws s3api get-object-acl --bucket docproof-page --key notes/a.txt"),
        # botocore sends these to 123456789012.moto and analytics-moto.
        command("other.md", 9, "aws s3control list-access-points --account-id 123456789012"),
        command("other.md", 14, "aws omics list-variant-stores"),
    ]  # fmt: skip
    emulators = Tracked()
    sandbox.run_v2(records, workers=1, server=emulators)
    sections = [record["v2"] for record in records]
    assert [section["outcome"] for section in sections] == [
        "executed", "executed", "executed",
        "executed", "missing_resource", "executed", "emulator_not_implemented",
    ]  # fmt: skip
    assert json.loads(sections[0]["output"]) == {"Location": "/docproof-page"}
    assert json.loads(sections[2]["output"]) == ["notes/a.txt"]
    assert json.loads(sections[3]["output"]) == []
    assert "NoSuchBucket" in sections[4]["error"]
    assert json.loads(sections[5]["output"]) == {"AccessPointList": []}
    assert "[moto] Unable to find appropriate backend for omics" in sections[6]["error"]
    assert all(section["level"] == "V2" and section["duration"] > 0 for section in sections)
    assert len(emulators.servers) == 1
    assert emulators.left_behind() == []


@pytest.mark.docker
def test_an_emulator_that_cannot_start_is_reported_as_sandbox_error():
    records = [command("a.md", 1, "aws s3 ls"), command("b.md", 1, "aws sqs list-queues")]
    emulators = Tracked(image="docproof-no-such-image")
    sandbox.run_v2(records, workers=2, server=emulators)
    for record in records:
        assert record["v2"]["outcome"] == "sandbox_error"
        assert "docker run" in record["v2"]["error"]
        assert record["v2"]["output"] == ""
    assert emulators.left_behind() == []
