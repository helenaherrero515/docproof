"""Step 3, sandbox: the only package that executes snippet code (FR-4, SR-4).

One container per run, dummy credentials, no network at V0 and V1, emulator only at V2."""

import queue
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed

from docproof.sandbox import fixtures, levels, moto, runner, v2
from docproof.sandbox.fixtures import Fixture
from docproof.sandbox.runner import RunResult, SandboxConfig, SandboxError

# Command id -> the files to write under /work before it runs (`fixtures.plan`).
Fixtures = Mapping[str, Sequence[Fixture]]

# How much of stderr a record keeps. Classification reads less (levels.STDERR_TAIL).
ERROR_TAIL = 2000
# How much of stdout a V2 record keeps, for the output shape check.
OUTPUT_CAP = 20_000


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
    files: Fixtures | None = None,
) -> None:
    """Run every command record at V1 and write its `run` section, in place.

    Records of other kinds are left alone. `on_result` is called as each run finishes.
    `files` (FR-3) are written under /work before the commands they belong to run, and
    `run.fixtures` lists their paths."""
    commands = [record for record in records if record["kind"] == "command"]
    plans = [levels.plan_v1(record) for record in commands]
    written = [
        _written(record, argv, files) for record, (argv, _) in zip(commands, plans, strict=True)
    ]
    argvs = [
        None if argv is None else fixtures.wrap(argv, these)
        for (argv, _skip), these in zip(plans, written, strict=True)
    ]
    results = runner.run_many(argvs, config or SandboxConfig(), workers, on_result)
    for record, (_, skip), result, these in zip(commands, plans, results, written, strict=True):
        record["run"] = _run_section(skip, result)
        if these:
            record["run"]["fixtures"] = [fixture.path for fixture in these]


def _written(record: dict, argv: list[str] | None, files: Fixtures | None) -> Sequence[Fixture]:
    if argv is None or not files:
        return ()
    return files.get(record["id"], ())


def _v2_not_run(outcome: str, error: str = "") -> dict:
    return {"level": "V2", "outcome": outcome, "error": error.strip()[-ERROR_TAIL:], "output": ""}


def _v2_section(result: RunResult, emulator: moto.MotoServer) -> dict:
    error = result.stderr.strip()[-ERROR_TAIL:]
    if result.returncode is None and not result.timed_out:
        outcome = "sandbox_error"
    else:
        log = ""
        if v2.wants_emulator_log(result.returncode, result.stderr):
            log = emulator.request_log()
            error = f"{error}\n[moto] {v2.emulator_reason(log)}".strip()
        outcome = v2.classify_v2(
            result.returncode, result.stdout, result.stderr, result.timed_out, log
        )
    return {
        "level": "V2",
        "outcome": outcome,
        "error": error,
        "output": result.stdout[:OUTPUT_CAP],
        "returncode": result.returncode,
        "duration": round(result.duration, 3),
    }


def _clean_emulator(
    emulator: moto.MotoServer | None,
    config: SandboxConfig,
    server: Callable[[SandboxConfig], moto.MotoServer],
) -> moto.MotoServer:
    """An emulator with no state: the one given after a reset, or else a new one.

    Measured, a reset takes 0.4 seconds and starting and removing an emulator 4, so a
    worker keeps its emulator from page to page. One that does not confirm the reset is
    thrown away."""
    if emulator is not None:
        try:
            emulator.reset()
            return emulator
        except SandboxError:
            emulator.stop()
    emulator = server(config)
    emulator.start()
    return emulator


def run_v2(
    records: list[dict],
    config: SandboxConfig | None = None,
    workers: int = 4,
    on_result: Callable[[int, RunResult | None], None] | None = None,
    *,
    server: Callable[[SandboxConfig], moto.MotoServer] = moto.MotoServer,
    files: Fixtures | None = None,
) -> None:
    """Run every command record against the emulator and write its `v2` section, in place.
    `files` are written before a command runs, as in `run_v1`, and `v2.fixtures` lists them.

    Commands on one page build on each other, so the records of one `source.file` run in
    file order against the same emulator state. No state passes from page to page: each
    worker owns one emulator, on its own network, and resets it before every page. Pages
    run in parallel, `workers` at a time.

    Records of other kinds and the `run` section are left alone. `on_result(index, result)`
    is called once per command record, where `index` counts the command records; it is
    never called by two threads at once. A page whose emulator could not be started gets
    `sandbox_error`. `SandboxError` is raised only when nothing can run at all."""
    if workers < 1:
        raise ValueError("workers must be at least 1")
    config = config or SandboxConfig()
    commands = [record for record in records if record["kind"] == "command"]
    plans = [v2.plan_v2(record, moto.ENDPOINT) for record in commands]
    written = [
        _written(record, argv, files) for record, (argv, _) in zip(commands, plans, strict=True)
    ]
    argvs = [
        None if argv is None else fixtures.wrap(argv, these)
        for (argv, _skip), these in zip(plans, written, strict=True)
    ]
    reporting = threading.Lock()

    def finish(index: int, result: RunResult | None, section: dict) -> None:
        if written[index] and result is not None:
            section["fixtures"] = [fixture.path for fixture in written[index]]
        commands[index]["v2"] = section
        if on_result is not None:
            with reporting:
                on_result(index, result)

    for argv in argvs:
        if argv is not None:
            runner._check_argv(argv)  # bad input raises ValueError before anything starts
    pages: dict[str, list[int]] = {}
    for index, (argv, skip) in enumerate(plans):
        if argv is None:
            finish(index, None, _v2_not_run(skip or "sandbox_error"))
        else:
            pages.setdefault(commands[index]["source"]["file"], []).append(index)
    if not pages:
        return
    runner.check_ready(config)
    moto.check_ready()

    todo: queue.SimpleQueue[list[int]] = queue.SimpleQueue()
    for page in pages.values():
        todo.put(sorted(page, key=lambda index: commands[index]["source"].get("line") or 0))
    stop = threading.Event()

    def work() -> None:
        emulator = None
        try:
            while not stop.is_set():
                try:
                    page = todo.get_nowait()
                except queue.Empty:
                    return
                try:
                    emulator = _clean_emulator(emulator, config, server)
                except SandboxError as exc:
                    emulator = None
                    for index in page:
                        finish(index, None, _v2_not_run("sandbox_error", str(exc)))
                    continue
                for index in page:
                    if stop.is_set():
                        return
                    result = runner.run_argv(argvs[index], emulator.config)
                    finish(index, result, _v2_section(result, emulator))
        finally:
            if emulator is not None:
                emulator.stop()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work) for _ in range(min(workers, len(pages)))]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            # Ctrl+C or a worker that raised: each worker finishes the command it is on,
            # removes its emulator and its network, and takes no further page.
            stop.set()
            raise
