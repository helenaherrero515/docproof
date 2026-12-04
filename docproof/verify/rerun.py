"""Reruns a recorded fix in the sandbox and records the level it reached (FR-8, SR-7).

The repair session reran its own proposal before it recorded it. This step does not take
that on trust: it runs `fix.code` again, level by level from V0 up, and stops at the first
level that does not pass. Afterwards:

- `verify.level` is the highest level that passed, or None when not even V0 did;
- `verify.runs` holds one entry per level tried, with its outcome and error;
- `fix.level` is set to `verify.level`, whatever the repair session wrote. It can only
  be what a run here showed, so a label never exceeds the verified level;
- a fix that passed no level is taken out of `fix` and kept as `verify.rejected`, so
  nothing downstream can commit it.

A level that could not run (no emulator, a sandbox error) is not a pass and ends the climb:
the fix keeps the level below it. V3 is never tried here: it needs a recorded approval."""

from collections.abc import Callable, Sequence

from docproof.agent.tools import PASSING

# (code, level) -> a run section: {"level", "outcome", "error"?}. Raises nothing it can catch.
Runner = Callable[[str, str], dict]

# What counts as a pass at each level. V1 is the repair session's own set.
PASSES = {
    "V0": frozenset({"parses"}),
    "V1": PASSING,
    "V2": frozenset({"executed"}),
}
DEFAULT_LEVELS = ("V0", "V1", "V2")
ERROR_CHARS = 600


def guarded(run: Runner, policy, audit, snippet_id: str) -> Runner:
    """The runner a rerun uses: every run first passes the policy as the `run_snippet`
    call it is, and one the policy does not allow is logged and not made. The code is the
    model's, so it gets the same check here as when the model asked to run it.

    `policy` has `check(tool_name, tool_input)`; `audit` has the keyword-only `write` of
    `docproof.agent.audit`. A line that cannot be written raises, and `rerun` reads any
    error from its runner as "nothing shown at this level"."""

    def checked(code: str, level: str) -> dict:
        tool_input = {"snippet_id": snippet_id, "code": code, "level": level}
        verdict = policy.check("run_snippet", tool_input)
        if verdict.decision == "allow":
            return run(code, level)
        audit.write(
            tool="run_snippet",
            tool_input=tool_input,
            decision="deny",
            reason=f"the rerun of the fix was not allowed: {verdict.reason}",
            rule=str(verdict.rule),
            result="blocked",
        )
        return {"level": level, "outcome": "blocked_by_policy", "error": str(verdict.reason)}

    return checked


def rerun(record: dict, run: Runner, *, levels: Sequence[str] = DEFAULT_LEVELS) -> dict:
    """Rerun `record["fix"]["code"]` and write the `verify` section, in place.

    `levels` are tried in the order given and must be in rising order. Returns the
    `verify` section. A record without a fix is left alone and gets no section."""
    fix = record.get("fix")
    if not isinstance(fix, dict) or not isinstance(fix.get("code"), str):
        return {}
    unknown = [level for level in levels if level not in PASSES]
    if unknown:
        raise ValueError(f"cannot verify at {', '.join(unknown)}: only {', '.join(PASSES)}")
    reached = None
    runs = []
    for level in levels:
        outcome, error = _one(run, fix["code"], level)
        runs.append({"level": level, "outcome": outcome, "error": error[-ERROR_CHARS:]})
        if outcome not in PASSES[level]:
            break
        reached = level
    verify: dict = {"level": reached, "runs": runs}
    if reached is None:
        verify["rejected"] = record.pop("fix")
    else:
        fix["level"] = reached
    record["verify"] = verify
    return verify


def _one(run: Runner, code: str, level: str) -> tuple[str, str]:
    """One run's outcome and error. A runner that raises, or answers for another level,
    did not show anything at this one."""
    try:
        section = run(code, level)
        if not isinstance(section, dict) or not isinstance(section.get("outcome"), str):
            raise TypeError("the runner returned no run section")
    except Exception as exc:
        return "sandbox_error", f"{type(exc).__name__}: {exc}"
    if section.get("level") != level:
        return "sandbox_error", f"asked for {level}, the runner answered for {section.get('level')}"
    return section["outcome"], str(section.get("error") or "")
