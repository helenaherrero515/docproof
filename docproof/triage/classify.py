"""Model triage through SIE, for failures the rules in ``rules.py`` left undecided (FR-5).

Classify sorts the error text plus snippet into one of the six classes with a score. The
second witness for a doc bug is the run itself: the tool's own parser rejected the command
as written (``parser_rejected``). Nothing goes to repair on the word of one model.

SIE Decide is not asked here (D-70). On 168 failures with known answers it gave real doc
bugs lower "doc bug" probabilities than failures that were not doc bugs (AUC 0.19 on the
calibration half, 0.09 on the test half), and no rewording of the question did better
than chance. Decide still runs the intent check in ``verify.intent``.

``route`` turns a section into the next step. A probability (``decide_p``) comes from the
triage model of ablation arms A0 and A1, or from SIE records written before D-70, and
keeps the thresholds of docs/ORCHESTRATION.md: 0.8 or more goes to repair, 0.4 to 0.8 to
the human queue, under 0.4 is not a doc bug. Without one, a rule decides; else a
``doc_bug`` goes to repair only when the parser rejected the command, and to a person
otherwise.

An ``SIEError`` propagates. The caller decides what an unavailable model means; it is
never read as a class.
"""

from collections.abc import Mapping

from docproof.triage.rules import CLASSES

# Triage class -> the label text the zero-shot model scores.
#
# The class names mean nothing to a model that has never seen them, and "doc bug" versus
# "placeholder" is a conclusion, not something visible in an error. So each label states
# where the fault lies in words that tend to appear in, or directly paraphrase, the error
# text: the command as written, an example value, a missing local file, the emulator, the
# harness, or the account. The six locations do not overlap, each label names one of
# them near its start, and the labels are close in length so none wins by being longer.
# All are under 128 characters, the cap SIE's release notes give for GLiNER-family labels.
# They are untested against a live model: tune them on the 200 labeled failures.
LABELS: Mapping[str, str] = {
    "doc_bug": (
        "the command as written is wrong: an option, argument or syntax the tool does not accept"
    ),
    "placeholder": (
        "a made-up example value, such as a fake ID, fails validation; the command form is valid"
    ),
    "needs_fixture": (
        "a local file or resource the command refers to does not exist on this machine"
    ),
    "emulator_gap": "the local emulator or mock service does not implement this API operation",
    "environment_or_harness": (
        "the test sandbox or its parser failed: tool missing, timeout, or the command was cut up"
    ),
    "needs_credentials": (
        "the command needs real account credentials, permissions or network access to run"
    ),
}

REPAIR_AT = 0.8
HUMAN_AT = 0.4
SECOND_OPINION_BELOW = 0.6

# Outcomes where the tool's parser rejected the command as written, before any network
# call: the second witness for a doc bug. `rejected_url_param_fetch` is left out: the CLI
# tried to fetch a parameter from a URL, and the sandbox has no network.
PARSER_REJECTIONS = frozenset(
    {
        "rejected_argument_syntax",
        "rejected_binary_format",
        "rejected_malformed_value",
        "rejected_missing_required",
        "rejected_param_validation",
        "rejected_unknown_command",
        "rejected_unknown_option",
    }
)

# How much of the run the models see. The error message is at the end of stderr, after the
# usage banner, so the error keeps its tail (the last 600 characters, as the runner's own
# classification reads) and the command keeps its head. Together they have to fit the
# Decide model's 512-token window with the question; a longer input is refused by SIE,
# never silently cut.
ERROR_CHARS = 600
CODE_CHARS = 400

_CLASS_BY_LABEL = {label: triage_class for triage_class, label in LABELS.items()}


def evidence(record: dict) -> str:
    """The text both models read: the error first, then the command that caused it."""
    run = record.get("run") or {}
    error = (run.get("error") or "").strip()[-ERROR_CHARS:].strip()
    code = (record.get("code") or "").strip()[:CODE_CHARS].strip()
    if not error and not code:
        raise ValueError("nothing to classify: the record has no code and no error text")
    return f"Error:\n{error or '(no error text)'}\n\nCommand:\n{code or '(no command)'}"


def classify(record: dict, sie) -> dict:
    """Triage section for a failed run that the rules left undecided.

    Reads record["code"] and record["run"]. ``sie`` is a ``docproof.sie.SIE``.
    Returns {"class": <one of CLASSES>, "classify_score": <top score>,
             "parser_rejected": <True when the tool's parser rejected the command>}.
    Raises ``SIEError`` when the model cannot answer.
    """
    text = evidence(record)
    label, score = sie.classify(text, list(LABELS.values()))[0]
    outcome = (record.get("run") or {}).get("outcome")
    return {
        "class": _CLASS_BY_LABEL[label],
        "classify_score": score,
        "parser_rejected": outcome in PARSER_REJECTIONS,
    }


def route(triage: dict) -> str:
    """Where a triaged failure goes next: "repair", "human" or "report".

    With a probability (``decide_p``: the triage model's own in arms A0 and A1, or SIE
    Decide's in records written before D-70) the table decides: under 0.4 is reported as
    not a doc bug, 0.8 or more is repaired, anything between goes to a person. Repair also
    needs the class to be ``doc_bug``; a high probability on any other class is a
    disagreement and goes to a person.

    Without a probability, a class a rule decided is final: a ``doc_bug`` is repaired and
    any other class is reported, because a rule fires only when the error leaves one
    reading. Without a rule, a ``doc_bug`` is repaired when the tool's parser rejected the
    command (``parser_rejected``, the second witness) and goes to a person otherwise. Any
    other class is reported when Classify was confident (0.6 or more) and goes to a person
    otherwise.
    """
    triage_class = triage.get("class")
    if triage_class not in CLASSES:
        raise ValueError(f"unknown triage class: {triage_class!r}")
    decide_p = _probability(triage.get("decide_p"), "decide_p")
    score = _probability(triage.get("classify_score"), "classify_score")
    if decide_p is None:
        if triage.get("rule"):
            return "repair" if triage_class == "doc_bug" else "report"
        if triage_class == "doc_bug":
            return "repair" if triage.get("parser_rejected") is True else "human"
        if score is not None and score >= SECOND_OPINION_BELOW:
            return "report"
        return "human"
    if decide_p < HUMAN_AT:
        return "report"
    if decide_p >= REPAIR_AT and triage_class == "doc_bug":
        return "repair"
    return "human"


def _probability(value, name: str) -> float | None:
    """``value`` if it is None or a number from 0 to 1. Anything else, NaN included, raises."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} must be a number from 0 to 1 or None, not {value!r}")
    return float(value)
