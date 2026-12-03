"""Step 3, sandbox: the only package that executes snippet code (FR-4, SR-4).

One container per run, dummy credentials, no network at V0 and V1, emulator only at V2."""

from collections.abc import Callable

from docproof.sandbox import levels, runner
from docproof.sandbox.runner import RunResult, SandboxConfig

# How much of stderr a record keeps. Classification reads less (levels.STDERR_TAIL).
ERROR_TAIL = 2000


def _run_section(skip: str | None, result: RunResult | None) -> dict:
    if skip or result is None:
        return {"level": "V1", "outcome": skip or "sandbox_error", "error": ""}
    if result.returncode is None and not result.timed_out:
        # The container never ran the command, so there is nothing to say about the doc.
        outcome = "sandbox_error"
    else:
        outcome = levels.classify_v1(result.returncode, result.stderr, result.timed_out)
    return {
        "level": "V1",
        "outcome": outcome,
        "error": result.stderr.strip()[-ERROR_TAIL:],
        "returncode": result.returncode,
        "duration": round(result.duration, 3),
    }


def run_v1(
    records: list[dict],
    config: SandboxConfig | None = None,
    workers: int = 8,
    on_result: Callable[[int, RunResult | None], None] | None = None,
) -> None:
    """Run every command record at V1 and write its `run` section, in place.

    Records of other kinds are left alone. `on_result` is called as each run finishes."""
    commands = [record for record in records if record["kind"] == "command"]
    plans = [levels.plan_v1(record) for record in commands]
    results = runner.run_many(
        [argv for argv, _skip in plans], config or SandboxConfig(), workers, on_result
    )
    for record, (_argv, skip), result in zip(commands, plans, results, strict=True):
        record["run"] = _run_section(skip, result)
