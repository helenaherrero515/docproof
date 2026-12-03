"""Deterministic triage rules, tried before any model (FR-5, first layer).

A rule fires only when the error text, checked against the snippet, leaves one reading.
Everything else returns None and goes on to model triage: a wrong class is worse than
no class.

Rules, in order:

- ``missing_paramfile``: the CLI could not open a ``file://`` or ``fileb://`` argument
  because the sandbox does not have it: ``needs_fixture``.
- ``blob_needs_file``: "Blob values must be a path to a file". The runner labels it a
  malformed value, but it is the same missing file: ``needs_fixture``.
- ``placeholder_min_length``: every validation error is a value shorter than the
  schema's minimum, and each such value is visibly an example: ``placeholder``.
- ``slash_continuation``: the only unknown options are ``/``, written at the end of a
  line where ``\\`` was meant: ``doc_bug``.

- ``option_not_in_model``: the CLI reported unknown options, and the operation's own
  parameter list (the ``lookup`` passed to ``classify``) has no option for one or more of
  the ``--`` tokens the snippet uses: ``doc_bug``. Needs two witnesses, the run and the
  model, and does not fire when one of those options exists in another CLI version.

Left undecided on purpose:

- ``^`` continuations. A ``^`` block is correct in Windows cmd, and whether the page
  presents it as a Windows example is in the prose, which a rule here cannot see.
- Unknown options that are not ``--`` tokens (a value with a space in it, a block that
  swallowed the next paragraph), and any unknown option when no ``lookup`` is given. An
  option the doc got wrong and one the parser cut wrong give the same error; telling
  them apart needs the operation's parameter list.
- An option that only another CLI version has (``--cli-binary-format``). The doc may be
  right for that version, and which version a page targets is a question for a person.
- Invalid JSON. It can be a doc error, an elision such as ``...`` or a damaged block.
"""

import re
from collections.abc import Callable, Sequence

from docproof.extract import shell

# argv -> what the tool's own parameter lists say about the command: a dict with
# "status" ("ok" when the operation is known), "unknown_options" and
# "other_version_options". `docproof.retrieve.sources.aws.inspect_command` is one.
Lookup = Callable[[Sequence[str]], dict]

CLASSES = (
    "doc_bug",
    "placeholder",
    "needs_fixture",
    "emulator_gap",
    "environment_or_harness",
    "needs_credentials",
)

# Runs with nothing to triage: these passed, and any "skipped_*" outcome never ran.
_PASSED = ("accepted_by_cli", "exit_zero_no_network")

_MIN_LENGTH = re.compile(r"Invalid length for parameter \S+, value: (\d+), valid min length: \d+")
# The corpus marks invented values with "example" (ABCDEXAMPLE) or an elision (<shortened>).
_EXAMPLE_VALUE = re.compile(r"example|<[^<>]*>", re.IGNORECASE)
_VALUE_SEPARATORS = re.compile(r"""[\s=,\[\]{}"']+""")
_UNKNOWN_OPTIONS = re.compile(r"Unknown options: (.+)")
_SLASH_BEFORE_OPTION = re.compile(r"(?<!\S)/\s+--")


def _missing_paramfile(code: str, error: str) -> bool:
    return "Unable to load paramfile" in error and "No such file or directory" in error


def _blob_needs_file(code: str, error: str) -> bool:
    return "Blob values must be a path to a file" in error


def _placeholder_min_length(code: str, error: str) -> bool:
    """True when nothing failed but example values that are too short.

    botocore reports a string that is too short and a list with too few items in the
    same words, and the second is a real doc bug. So the reported length must belong to
    a value in the snippet that marks itself as an example. A short value with no such
    marker is left to model triage.
    """
    _, header, body = error.partition("Parameter validation failed:")
    problems = [line.strip() for line in body.splitlines() if line.strip()]
    if not header or not problems:
        return False
    values = _VALUE_SEPARATORS.split(code)
    for problem in problems:
        match = _MIN_LENGTH.fullmatch(problem)
        if not match:
            return False
        length = int(match.group(1))
        if not any(len(v) == length and _EXAMPLE_VALUE.search(v) for v in values):
            return False
    return True


def _slash_continuation(code: str, error: str) -> bool:
    """True when ``/`` stands alone before an option and is all the CLI objected to.

    A lone ``/`` between arguments means nothing in any shell, so the doc is wrong
    whichever shell it was written for. That is not true of ``^``.
    """
    unknown = _UNKNOWN_OPTIONS.findall(error)
    if not unknown or set(unknown[-1].strip().split(", ")) != {"/"}:
        return False
    return bool(_SLASH_BEFORE_OPTION.search(code))


def _option_not_in_model(code: str, error: str, lookup: Lookup | None) -> bool:
    """True when the run and the parameter list agree that an option does not exist."""
    reported = _UNKNOWN_OPTIONS.findall(error)
    if lookup is None or not reported:
        return False
    command = shell.parse(code)
    if command.skip or not command.argv:
        return False
    try:
        found = lookup(command.argv)
    except Exception:
        return False  # a broken lookup decides nothing
    unknown = found.get("unknown_options") or []
    if found.get("status") != "ok" or not unknown or found.get("other_version_options"):
        return False
    return set(unknown) <= set(reported[-1].strip().split(", "))


# (rule id, class, test). Order matters only for the rule id reported: no two rules
# match the same error.
_RULES = (
    ("missing_paramfile", "needs_fixture", _missing_paramfile),
    ("blob_needs_file", "needs_fixture", _blob_needs_file),
    ("placeholder_min_length", "placeholder", _placeholder_min_length),
    ("slash_continuation", "doc_bug", _slash_continuation),
)


def classify(record: dict, lookup: Lookup | None = None) -> dict | None:
    """Return the record's triage section, or None when no rule is certain.

    Reads record["code"] and record["run"] ({"level", "outcome", "error"}). `lookup`
    answers from the tool's parameter lists; without it `option_not_in_model` never fires.
    Returns {"class": <one of CLASSES>, "classify_score": None, "decide_p": None,
             "rule": "<short stable rule id>"}.
    Returns None for runs that passed or were skipped (nothing to triage).
    """
    run = record.get("run") or {}
    outcome = run.get("outcome") or ""
    if outcome in _PASSED or outcome.startswith("skipped_"):
        return None
    code = record.get("code") or ""
    error = run.get("error") or ""
    for rule, triage_class, matches in _RULES:
        if matches(code, error):
            return {
                "class": triage_class,
                "classify_score": None,
                "decide_p": None,
                "rule": rule,
            }
    if _option_not_in_model(code, error, lookup):
        return {
            "class": "doc_bug",
            "classify_score": None,
            "decide_p": None,
            "rule": "option_not_in_model",
        }
    return None


# V2 outcome -> (rule id, class). The emulator's own answer names these without a second
# reading. `service_error` is left out on purpose: the emulator validated the request and
# refused it, which can be a doc bug, a missing fixture or Moto being stricter than AWS.
_V2_RULES = {
    "emulator_not_implemented": ("v2_emulator_not_implemented", "emulator_gap"),
    "emulator_error": ("v2_emulator_error", "emulator_gap"),
    "missing_resource": ("v2_missing_resource", "needs_fixture"),
    "already_exists": ("v2_already_exists", "needs_fixture"),
    "emulator_unreachable": ("v2_emulator_unreachable", "environment_or_harness"),
    "sandbox_error": ("v2_sandbox_error", "environment_or_harness"),
}


def classify_v2(record: dict) -> dict | None:
    """The triage section for a command that did not execute against the emulator, or
    None when it executed, never ran at V2, or the outcome leaves more than one reading.

    Reads record["v2"]["outcome"]. None of these classes is `doc_bug`: an emulator that
    cannot run a command says nothing about the doc."""
    outcome = (record.get("v2") or {}).get("outcome") or ""
    found = _V2_RULES.get(outcome)
    if found is None:
        return None
    rule, triage_class = found
    return {"class": triage_class, "classify_score": None, "decide_p": None, "rule": rule}
