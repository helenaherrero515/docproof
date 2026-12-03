"""V2: which argument list runs against the emulator, and the name of what came back (FR-4).

Like `levels`, this module only decides. `docproof.sandbox.runner` does the running and
`docproof.sandbox.moto` owns the emulator.

A V2 outcome is what the CLI and the emulator said. What it means is decided by triage:

- `executed`: the command ran against the emulator and exited 0.
- `missing_resource`: the service answered that something the command names does not exist
  (NoSuchBucket, ResourceNotFoundException), or a waiter gave up on it. The page's earlier
  steps or a fixture are missing; this is not evidence of a doc bug.
- `already_exists`: the command creates something an earlier command on the page created.
  Examples on one page often reuse a name. Not evidence of a doc bug either.
- `service_error`: the service answered with any other error.
- `emulator_not_implemented`: Moto has no such service, operation or route (class
  `emulator_gap`).
- `emulator_error`: Moto failed with an internal error of its own.
- `emulator_unreachable`: no request reached the emulator. A harness failure.
- the `rejected_*` outcomes and `needs_local_file` of V1: the CLI refused the command
  before sending anything.
- `timeout`, `other`, and the `skipped_*` outcomes of `levels.plan_v1`.

The patterns come from what awscli 1.46.3 and Moto 5.2.6 printed for 182 commands of the
AWS CLI examples; tests/test_v2.py keeps the texts.
"""

import re

from docproof.sandbox import levels

# A response the CLI could read as a service error:
#   An error occurred (NoSuchBucket) when calling the GetObjectAcl operation: The specified ...
_SERVICE_ERROR = re.compile(
    r"An error occurred \((?P<code>[^)]*)\) when calling the \S+ operation"
    r"(?: \(reached max retries: \d+\))?: (?P<message>.*)",
    re.DOTALL,
)
# Werkzeug's own error page, sent when Moto raised (500) or has no route for the request (404).
_HTML_PAGE = re.compile(r"<!doctype html>.*?<title>(?P<status>\d{3}) ", re.DOTALL | re.IGNORECASE)
# What Moto logs when it lacks the service or the operation.
_NOT_IMPLEMENTED = ("NotImplementedError", "Unable to find appropriate backend")
_MISSING_CODE = re.compile(
    r"NotFound|NoSuch|NonExistent|DoesNotExist|NotExist|UnknownResource|^404$", re.IGNORECASE
)
_MISSING_MESSAGE = re.compile(
    r"\b(does not exist|doesn't exist|not found|cannot be found|could not be found"
    r"|can't find|could not find)\b",
    re.IGNORECASE,
)
_EXISTS_CODE = re.compile(r"AlreadyExists|AlreadyOwnedByYou|Duplicate", re.IGNORECASE)
_EXISTS_MESSAGE = re.compile(r"\balready exists?\b", re.IGNORECASE)
_WAITER_FAILED = re.compile(r"^Waiter \w+ failed:", re.MULTILINE)
_V1_REFUSALS = ("rejected_", "needs_local_file")
# Classification reads the end of stderr, where the CLI prints its one error.
_TAIL = 4 * levels.STDERR_TAIL


def plan_v2(record: dict, endpoint: str) -> tuple[list[str] | None, str | None]:
    """What to execute for the V2 check. Returns (argv, None) or (None, skip_outcome).

    The argv is the doc's AWS CLI command with any --endpoint-url it supplies removed and
    the emulator's endpoint appended. It starts with `env HTTP_PROXY=<endpoint>`, because
    the runner passes no environment. botocore puts a prefix on the host for some APIs
    (`analytics-moto`, `123456789012.moto`), and the emulator network has no DNS for those
    names; with the emulator as HTTP proxy the CLI sends every request to it, whatever the
    host, and resolves nothing else."""
    argv, skip = levels.plan_v1(record)
    if argv is None:
        return None, skip
    # plan_v1 drops every --endpoint-url of the doc, so the one left starts its own tail.
    command = argv[: argv.index("--endpoint-url")]
    return ["env", f"HTTP_PROXY={endpoint}", *command, "--endpoint-url", endpoint], None


def classify_v2(
    returncode: int | None,
    stdout: str,
    stderr: str,
    timed_out: bool = False,
    emulator_log: str = "",
) -> str:
    """Name what happened in a V2 run. The order of the checks matters.

    `emulator_log` is what Moto logged for this request (`MotoServer.request_log`). The
    client sees the same "500 Internal Server Error" for an operation Moto lacks and for a
    crash inside Moto; only the log tells them apart. `stdout` is not read today: a
    command that exits 0 passes whatever it printed."""
    if timed_out:
        return "timeout"
    if returncode == 0:
        return "executed"
    said = stderr[-_TAIL:]
    status = _unhandled_status(said)
    if status:
        return _emulator_failure(status, emulator_log)
    error = _SERVICE_ERROR.search(said)
    if error:
        return _service_answer(error["code"], error["message"])
    if _WAITER_FAILED.search(said):
        return "missing_resource"
    outcome = levels.classify_v1(returncode, stderr)
    if outcome == "accepted_by_cli":
        # At V1 "could not connect" is the pass. Here the emulator should have answered.
        return "emulator_unreachable"
    if outcome.startswith(_V1_REFUSALS):
        return outcome
    return "other"


def wants_emulator_log(returncode: int | None, stderr: str) -> bool:
    """True when only Moto's own log can say why the run failed."""
    return returncode not in (0, None) and _unhandled_status(stderr[-_TAIL:]) is not None


def emulator_reason(emulator_log: str) -> str:
    """The one line of Moto's log that says why a request failed, or ""."""
    lines = [line.strip() for line in emulator_log.splitlines() if line.strip()]
    # From the end: a traceback names the exception last, after the source line that raised.
    for line in reversed(lines):
        if any(phrase in line for phrase in _NOT_IMPLEMENTED):
            return line
    return lines[-1] if lines else ""


def _unhandled_status(stderr: str) -> str | None:
    """The HTTP status of an answer that is not an AWS error: Werkzeug's page, or a bare 5xx
    where the CLI found no error code in the body. None for anything else."""
    page = _HTML_PAGE.search(stderr)
    if page:
        return page["status"]
    error = _SERVICE_ERROR.search(stderr)
    if error and re.fullmatch(r"5\d\d", error["code"]):
        return error["code"]
    return None


def _emulator_failure(status: str, emulator_log: str) -> str:
    if any(phrase in emulator_log for phrase in _NOT_IMPLEMENTED):
        return "emulator_not_implemented"
    if status == "404" and "Traceback" not in emulator_log:
        # Werkzeug found no route: Moto has not registered this REST operation.
        return "emulator_not_implemented"
    return "emulator_error"


def _service_answer(code: str, message: str) -> str:
    if _MISSING_CODE.search(code) or _MISSING_MESSAGE.search(message):
        return "missing_resource"
    if _EXISTS_CODE.search(code) or _EXISTS_MESSAGE.search(message):
        return "already_exists"
    return "service_error"
