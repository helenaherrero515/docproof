"""Verification levels V0 to V2 and the outcome each run maps to.

V0 parses the snippet. V1 runs the AWS CLI against a dead endpoint with networking off
and checks Python imports and signature binding. V2 runs against the emulator. V3 is
never run from here without a recorded approval. Port of `classify()` in
pilot/run_examples.py (FR-4).

This module only decides: what counts as valid syntax, which argument list a V1 run
uses, and which outcome a finished run gets. `docproof.sandbox.runner` does the running."""

import json
import warnings

import yaml

from docproof.extract import shell

LEVELS = ("V0", "V1", "V2", "V3")
DEAD_ENDPOINT = "http://127.0.0.1:9"
# The pilot classified the last 600 characters of stderr; classify_v1 looks at the same.
STDERR_TAIL = 600

_SHELL = {"bash", "sh", "shell"}
_WINDOWS = {"cmd", "bat", "batch", "powershell", "ps1"}


def _check_python(code: str) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        compile(code, "<snippet>", "exec", dont_inherit=True)


def _check_yaml(code: str) -> None:
    # Compose without constructing, so custom tags such as !Ref are not errors.
    for _ in yaml.compose_all(code, Loader=yaml.SafeLoader):
        pass


_SYNTAX = {
    "python": _check_python,
    "py": _check_python,
    "json": json.loads,
    "yaml": _check_yaml,
    "yml": _check_yaml,
}


def v0(record: dict) -> str:
    """Syntax check by record["language"].

    Returns "parses", "syntax_error", "not_checked" for a language with no parser here,
    or for bash one of the skipped_* outcomes of `shell.parse`. Bash never gives
    "syntax_error": bashlex also fails on valid input, so its failure proves nothing."""
    language = (record.get("language") or "").lower()
    code = record.get("code") or ""
    if language in _SHELL:
        return shell.parse(code).skip or "parses"
    check = _SYNTAX.get(language)
    if check is None:
        return "not_checked"
    try:
        check(code)
    except (SyntaxError, ValueError, yaml.YAMLError):
        return "syntax_error"
    except RecursionError:
        return "not_checked"
    return "parses"


def plan_v1(record: dict) -> tuple[list[str] | None, str | None]:
    """What to execute for the V1 check. Returns (argv, None) or (None, skip_outcome).

    The argv is the doc's AWS CLI command with any --endpoint-url it supplies removed
    and the dead endpoint appended, so no request can reach a real service."""
    language = (record.get("language") or "").lower()
    if language in _SYNTAX:
        return None, "skipped_not_aws"
    if language in _WINDOWS:
        # Running a Windows block through a POSIX parser reports bugs that are not there.
        return None, "skipped_windows_shell"
    command = shell.parse(record.get("code") or "")
    if command.skip:
        return None, command.skip
    tokens = command.argv or ()
    if len(tokens) < 2 or tokens[0] != "aws":
        return None, "skipped_not_aws"
    argv = ["aws"]
    skip_next = False
    for token in tokens[1:]:
        if skip_next:
            skip_next = False
        elif token == "--endpoint-url":
            skip_next = True
        elif not token.startswith("--endpoint-url="):
            argv.append(token)
    return argv + ["--endpoint-url", DEAD_ENDPOINT, "--cli-connect-timeout", "1"], None


def classify_v1(returncode: int | None, stderr: str, timed_out: bool = False) -> str:
    """Name what the AWS CLI said. Port of classify() in pilot/run_examples.py.

    The order of the checks is the pilot's and matters. An outcome is what the tool
    said; what it means is decided by triage."""
    if timed_out:
        return "timeout"
    e = stderr[-STDERR_TAIL:]
    if "Error parsing parameter" in e and "Unable to retrieve" in e:
        # CLI v1 fetches a parameter value that starts with http:// or https://. The pilot
        # counted the failed fetch as acceptance because the message mentions the endpoint.
        return "rejected_url_param_fetch"
    if "Could not connect to the endpoint URL" in e or "Connect timeout" in e:
        return "accepted_by_cli"
    if "Unknown options" in e:
        return "rejected_unknown_option"
    if "Invalid choice" in e or "invalid choice" in e:
        return "rejected_unknown_command"
    if "Parameter validation failed" in e:
        return "rejected_param_validation"
    if "the following arguments are required" in e:
        return "rejected_missing_required"
    if "Invalid base64" in e:
        return "rejected_binary_format"
    if "Unable to load paramfile" in e or "does not exist" in e or "No such file" in e:
        return "needs_local_file"
    if "Error parsing parameter" in e:
        return "rejected_malformed_value"
    if "expected one argument" in e or ("argument" in e and "expected" in e):
        return "rejected_argument_syntax"
    if returncode == 0:
        return "exit_zero_no_network"
    return "other"
