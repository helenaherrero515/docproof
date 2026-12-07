"""Version matrix (FR-12): the same commands at V1 under more than one tool version.

A command that passes under some targets and that the CLI rejects under all the others is
valid only for the targets it passes under. Which version a page targets is a question for
a person (docs/ORCHESTRATION.md, "Where a person steps in"), never a repair.

Each extra target runs through `docproof.sandbox.run_v1`, the code the main run uses, on
copies of the records: a record's own `run` is never changed."""

from collections.abc import Callable

from docproof.sandbox import Fixtures, run_v1
from docproof.sandbox.runner import RunResult, SandboxConfig

PASSED = ("accepted_by_cli", "exit_zero_no_network")


def ran(record: dict) -> bool:
    """True for a command whose V1 run reached the tool: not skipped, not a sandbox failure."""
    outcome = (record.get("run") or {}).get("outcome") or ""
    return (
        record.get("kind") == "command"
        and bool(outcome)
        and not outcome.startswith("skipped_")
        and outcome != "sandbox_error"
    )


def version_only(versions: dict[str, str]) -> list[str]:
    """The targets a command passes under, when it passes under some and every other
    outcome is a rejection by the CLI; else []. A timeout, a missing local file or a
    sandbox failure under one target says nothing about versions."""
    passed = sorted(target for target, outcome in versions.items() if outcome in PASSED)
    others = [outcome for outcome in versions.values() if outcome not in PASSED]
    if passed and others and all(outcome.startswith("rejected_") for outcome in others):
        return passed
    return []


def run_matrix(
    records: list[dict],
    configs: dict[str, SandboxConfig],
    workers: int = 8,
    on_result: Callable[[int, RunResult | None], None] | None = None,
    files: Fixtures | None = None,
) -> list[dict]:
    """Run every command in `records` that ran at V1 again at V1 under each target of
    `configs` (target -> sandbox config), and write its `versions` section and, when it
    applies, `version_only`, in place. The record's own `target` and `run` outcome are the
    matrix's first column. `files` are the fixtures of the main run, written the same way
    under every target. Returns the records that ran again."""
    chosen = [record for record in records if ran(record)]
    outcomes: dict[str, list[str]] = {}
    for target, config in configs.items():
        copies = [
            {key: record.get(key) for key in ("id", "kind", "language", "code")}
            for record in chosen
        ]
        run_v1(copies, config, workers, on_result, files)
        outcomes[target] = [copy["run"]["outcome"] for copy in copies]
    for index, record in enumerate(chosen):
        versions = {record["target"]: record["run"]["outcome"]}
        for target, found in outcomes.items():
            versions.setdefault(target, found[index])
        record["versions"] = versions
        only = version_only(versions)
        if only:
            record["version_only"] = only
        else:
            record.pop("version_only", None)
    return chosen
