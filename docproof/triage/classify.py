"""Model triage through SIE, for failures the rules in ``rules.py`` left undecided (FR-5).

Classify sorts the error text plus snippet into one of the six classes with a score.
Decide then answers "Would this fail for a reader who swapped in real values?" with a
probability, when the top score is under 0.6 or the top class is ``doc_bug``: nothing
goes to repair on the word of one model.

``route`` applies the thresholds of docs/ORCHESTRATION.md: 0.8 or more goes to repair,
0.4 to 0.8 goes to the human queue, under 0.4 is not a doc bug. Where that table says
nothing, ``route`` picks repair only for a ``doc_bug`` that a deterministic rule decided.

An ``SIEError`` from either call propagates. The caller decides what an unavailable
model means; it is never read as a class.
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

# The question of docs/ORCHESTRATION.md, word for word. Yes means a doc bug.
DECIDE_QUESTION = "Would this fail for a reader who swapped in real values?"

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

    Reads record["code"] and record["run"]["error"]. ``sie`` is a ``docproof.sie.SIE``.
    Returns {"class": <one of CLASSES>, "classify_score": <top score>,
             "decide_p": <probability of a doc bug, or None when Decide was not asked>}.
    Raises ``SIEError`` when a model cannot answer.
    """
    text = evidence(record)
    label, score = sie.classify(text, list(LABELS.values()))[0]
    triage_class = _CLASS_BY_LABEL[label]
    decide_p = None
    if score < SECOND_OPINION_BELOW or triage_class == "doc_bug":
        decide_p = sie.decide(DECIDE_QUESTION, text)
    return {"class": triage_class, "classify_score": score, "decide_p": decide_p}


def route(triage: dict) -> str:
    """Where a triaged failure goes next: "repair", "human" or "report".

    With a Decide probability the table decides: under 0.4 is reported as not a doc bug,
    0.8 or more is repaired, anything between goes to a person. Repair also needs the
    class to be ``doc_bug``; a high probability on any other class is a disagreement
    between the two models and goes to a person.

    Without a Decide probability, a class a rule decided is final: a ``doc_bug`` is
    repaired and any other class is reported, because a rule fires only when the error
    leaves one reading. Without a rule, a ``doc_bug`` goes to a person, and any other
    class is reported when Classify was confident (0.6 or more) and goes to a person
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
        if triage_class != "doc_bug" and score is not None and score >= SECOND_OPINION_BELOW:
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
