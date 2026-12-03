"""Intent check through SIE Decide: does the fix still do what the prose says? (FR-8)

A fix can pass its rerun and still be the wrong fix: the page says "create a bucket" and
the corrected command deletes one. `check_intent` asks Decide one yes-or-no question
about the prose, the old snippet and the new one, and writes the probability of "yes" to
`fix.intent_p`. Under `INTENT_AT` the fix goes to a person before any PR
(docs/ORCHESTRATION.md); `needs_person` says so.

An answer that could not be had is not an answer: `intent_p` stays None, the caller is
told why, and nothing is read into the silence. A fix with no `intent_p` still stops at
the approval prompt, where a person reads the diff.

The prose comes from the scanned docs. It is passed to a classifier as data and its
answer is a number, so nothing in it can steer anything here."""

from docproof.sie import SIEError

# Under this probability a person looks at the fix first (docs/ORCHESTRATION.md).
INTENT_AT = 0.7
QUESTION = "Does the corrected command still do what the text says this example does?"
# Decide reads 512 tokens, the question included, so each part is cut to fit. The end of
# the prose is kept: the sentence that introduces a snippet is the one just before it.
PROSE_CHARS = 700
CODE_CHARS = 450


def context(prose: str, original: str, fixed: str) -> str:
    """What Decide reads: the end of the prose, the original command and the fix."""
    said = " ".join(str(prose or "").split())[-PROSE_CHARS:]
    return (
        f"Text before the example: {said or '(none)'}\n"
        f"Original command: {_cut(original)}\n"
        f"Corrected command: {_cut(fixed)}"
    )


def check_intent(record: dict, prose: str, sie) -> tuple[float | None, str]:
    """Ask Decide about the record's fix and write `fix.intent_p`.

    `sie` has `decide(question, context) -> float`, like `docproof.sie.SIE`. Returns
    (probability, "") or (None, why it could not be asked). A record without a fix
    returns (None, "no fix")."""
    fix = record.get("fix")
    if not isinstance(fix, dict) or not isinstance(fix.get("code"), str):
        return None, "no fix"
    fix["intent_p"] = None
    try:
        answer = sie.decide(QUESTION, context(prose, record.get("code") or "", fix["code"]))
    except (SIEError, ValueError) as error:
        return None, str(error)
    if isinstance(answer, bool) or not isinstance(answer, int | float) or not 0 <= answer <= 1:
        return None, f"Decide returned {answer!r}, not a probability"
    fix["intent_p"] = float(answer)
    return fix["intent_p"], ""


def needs_person(record: dict) -> bool:
    """True when the intent check put the record's fix under the threshold."""
    intent = (record.get("fix") or {}).get("intent_p")
    return isinstance(intent, int | float) and not isinstance(intent, bool) and intent < INTENT_AT


def _cut(code: str) -> str:
    flat = " ".join(str(code or "").split())
    return flat if len(flat) <= CODE_CHARS else flat[:CODE_CHARS] + " ..."
