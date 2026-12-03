"""Runs one argument list in one fresh, locked-down container and captures what happened.

This is the only module that executes snippet code (FR-4, SR-4). It is handed an argument
list that another module has already prepared. It does no shell parsing, no policy checks
and no outcome classification, and it does not read policy.yaml: the caller builds the
`SandboxConfig`.

What a `RunResult` means:

- `returncode` is an int only when the command itself ran in the container and exited.
- `returncode` is None with `timed_out` True when the run hit the timeout. The container
  is killed and removed; `stdout` and `stderr` hold whatever was printed before that.
- `returncode` is None with `timed_out` False when the command never ran: Docker could not
  create or start the container, or could not find or execute `argv[0]` in the image.
  `stderr` holds Docker's own message. Docker reports these as exit 125, 126 and 127; they
  are never passed on as the command's exit code.

`SandboxError` is raised only when nothing can run at all: by `check_ready`, by `run_many`
(which calls `check_ready` first), and by `run_argv` when the docker client is missing.
"""

import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import IO

DOCKER = "docker"
NAME_PREFIX = "docproof-run-"
# The user and its home directory are created in docker/sandbox.Dockerfile.
USER = "runner"
WORKDIR = "/work"
# The root filesystem is read-only. These are the only writable places, all in memory.
WRITABLE = (("/work", "64m"), ("/tmp", "64m"), ("/home/runner", "16m"))
TMPFS_OPTIONS = "rw,noexec,nosuid,nodev,mode=1777"
PIDS_LIMIT = 128
# Networks that can reach the host or the internet. A named network must be `--internal`.
OPEN_NETWORKS = frozenset({"", "host", "bridge", "default"})
DOCKER_CALL_TIMEOUT = 30  # seconds, for docker's own housekeeping commands
# A snippet that prints without end must not fill the host's memory. Each of stdout and
# stderr is cut here; the rest is read and thrown away, and TRUNCATED is appended.
MAX_OUTPUT_BYTES = 1_000_000
TRUNCATED = b"\n[docproof: output truncated at %d bytes]\n" % MAX_OUTPUT_BYTES

# Starts one docker client process and waits for it: (command, timeout in seconds) ->
# (exit code or None on timeout, stdout, stderr). Tests replace it with a fake; a fake that
# plays a container that ran must also write something to the `--cidfile` path.
Launcher = Callable[[Sequence[str], float], tuple[int | None, bytes, bytes]]


@dataclass(frozen=True)
class SandboxConfig:
    image: str = "docproof-sandbox"
    network: str = "none"  # V0 and V1. Never a network with internet access.
    timeout_seconds: float = 20
    cpus: float = 1.0
    memory: str = "512m"


@dataclass(frozen=True)
class RunResult:
    returncode: int | None  # None when the run timed out or the command never ran
    stdout: str
    stderr: str
    duration: float  # seconds, wall clock, including container start
    timed_out: bool


class SandboxError(RuntimeError):
    """Docker is missing, the daemon is down, or the image or network is not usable."""


def _launch(command: Sequence[str], timeout: float) -> tuple[int | None, bytes, bytes]:
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as process:
        kept = (bytearray(), bytearray())
        readers = [
            threading.Thread(target=_drain, args=pair, daemon=True)
            for pair in zip((process.stdout, process.stderr), kept, strict=True)
        ]
        for reader in readers:
            reader.start()
        try:
            returncode = process.wait(timeout)
        except subprocess.TimeoutExpired:
            returncode = None
        finally:
            process.kill()  # does nothing if the process has already exited
            for reader in readers:
                reader.join()
    return returncode, _capped(kept[0]), _capped(kept[1])


def _drain(stream: IO[bytes], kept: bytearray) -> None:
    """Read a pipe to its end, keeping one byte more than the cap so a cut can be seen."""
    while chunk := stream.read1(65536):
        kept += chunk[: MAX_OUTPUT_BYTES + 1 - len(kept)]


def _capped(kept: bytearray) -> bytes:
    if len(kept) <= MAX_OUTPUT_BYTES:
        return bytes(kept)
    return bytes(kept[:MAX_OUTPUT_BYTES]) + TRUNCATED


def build_command(
    argv: Sequence[str], config: SandboxConfig, name: str, cidfile: str | Path
) -> list[str]:
    """Return the full `docker run` argument list. Raises ValueError for input it will not run.

    Nothing from the host goes in: no mounts, no environment, no stdin. Each element of
    `argv` is passed on as its own argument, untouched.
    """
    _check_argv(argv)
    _check_network(config)
    command = [DOCKER, "run", "--rm", "--name", name, "--cidfile", str(cidfile)]
    command += ["--pull", "never", "--log-driver", "none"]
    command += ["--network", config.network]
    command += ["--cpus", str(config.cpus)]
    command += ["--memory", config.memory, "--memory-swap", config.memory]
    command += ["--pids-limit", str(PIDS_LIMIT)]
    command += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only"]
    for path, size in WRITABLE:
        command += ["--tmpfs", f"{path}:{TMPFS_OPTIONS},size={size}"]
    command += ["--user", USER, "--workdir", WORKDIR]
    return [*command, "--", config.image, *argv]


def check_ready(config: SandboxConfig = SandboxConfig(), *, launch: Launcher = _launch) -> None:
    """Raise SandboxError with a clear message if Docker or the image is not available.

    A network other than "none" must exist and be internal. One docker call, about 0.5 s.
    """

    def docker(*args: str) -> tuple[int | None, str, str]:
        try:
            returncode, out, err = launch([DOCKER, *args], DOCKER_CALL_TIMEOUT)
        except OSError as exc:
            raise SandboxError(f"Docker is not installed or not on PATH ({exc})") from exc
        return returncode, _text(out).strip(), _text(err).strip()

    _check_network(config)
    returncode, _, err = docker("image", "inspect", "--format", "{{.Id}}", "--", config.image)
    if returncode != 0 and "No such image" in err:
        raise SandboxError(
            f"Sandbox image {config.image!r} is not built. "
            f"Run: docker build -f docker/sandbox.Dockerfile -t {config.image} ."
        )
    if returncode != 0:
        raise SandboxError(f"Docker daemon is not reachable: {err or 'no answer'}")
    if config.network != "none":
        returncode, out, err = docker(
            "network", "inspect", "--format", "{{.Internal}}", "--", config.network
        )
        if returncode != 0 or out != "true":
            raise SandboxError(
                f"Docker network {config.network!r} must exist and be created with "
                f"--internal, so that it has no route to the internet. {err}".strip()
            )


def run_argv(
    argv: Sequence[str], config: SandboxConfig = SandboxConfig(), *, launch: Launcher = _launch
) -> RunResult:
    """Run one argument list in one fresh container."""
    return _run(argv, config, launch, _new_name())


def run_many(
    argvs: Sequence[Sequence[str] | None],
    config: SandboxConfig = SandboxConfig(),
    workers: int = 8,
    on_result: Callable[[int, RunResult | None], None] | None = None,
    *,
    launch: Launcher = _launch,
) -> list[RunResult | None]:
    """Run many in a thread pool, one container each. A None entry is passed through as None
    (the caller uses it for snippets it decided to skip). Results keep input order.
    on_result(index, result) is called as each finishes, for progress output.

    on_result runs in the calling thread, first for every None entry, then in completion
    order. Bad input raises ValueError before any container starts.
    """
    if workers < 1:
        raise ValueError("workers must be at least 1")
    todo = [index for index, argv in enumerate(argvs) if argv is not None]
    for index in todo:
        _check_argv(argvs[index])
    _check_network(config)
    results: list[RunResult | None] = [None] * len(argvs)
    if on_result is not None:
        for index, argv in enumerate(argvs):
            if argv is None:
                on_result(index, None)
    if not todo:
        return results
    check_ready(config, launch=launch)

    names = {index: _new_name() for index in todo}
    futures: dict[Future[RunResult], int] = {}
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        for index in todo:
            futures[pool.submit(_run, argvs[index], config, launch, names[index])] = index
        for future in as_completed(futures):
            index = futures[future]
            results[index] = future.result()
            if on_result is not None:
                on_result(index, results[index])
    except BaseException:
        # Ctrl+C or a run that raised: start nothing new, then kill what is still running
        # until every worker has returned. Nothing is left behind.
        pool.shutdown(wait=False, cancel_futures=True)
        while unfinished := [names[i] for future, i in futures.items() if not future.done()]:
            _remove(unfinished, launch)
        raise
    finally:
        pool.shutdown(wait=True)
    return results


def _run(argv: Sequence[str], config: SandboxConfig, launch: Launcher, name: str) -> RunResult:
    with tempfile.TemporaryDirectory(prefix="docproof-", ignore_cleanup_errors=True) as tmp:
        # Docker writes the container ID here once the container exists. An empty or
        # missing file means Docker failed before that, whatever its exit code was.
        cidfile = Path(tmp) / "cid"
        command = build_command(argv, config, name, cidfile)
        start = time.monotonic()
        try:
            returncode, out, err = launch(command, config.timeout_seconds)
        except OSError as exc:
            if shutil.which(DOCKER) is None:
                raise SandboxError(f"Docker is not installed or not on PATH ({exc})") from exc
            # For example an argument list longer than the operating system allows.
            message = f"docproof: could not start the docker client: {exc}"
            return RunResult(None, "", message, time.monotonic() - start, False)
        except BaseException:
            _remove([name], launch)
            raise
        duration = time.monotonic() - start
        created = cidfile.is_file() and cidfile.stat().st_size > 0

    stdout, stderr = _text(out), _text(err)
    if returncode is None:
        # The timeout killed only the docker client. Kill and remove the container too.
        _remove([name], launch)
        return RunResult(None, stdout, stderr, duration, True)
    if not created or returncode == 125:
        returncode = None
    elif returncode in (126, 127) and stderr.startswith("docker: "):
        returncode = None
    return RunResult(returncode, stdout, stderr, duration, False)


def _check_argv(argv: Sequence[str]) -> None:
    if isinstance(argv, str) or not argv:
        raise ValueError("argv must be a non-empty list of strings")
    for arg in argv:
        if not isinstance(arg, str) or "\x00" in arg:
            raise ValueError(f"argv items must be strings without NUL characters: {arg!r}")
        try:
            arg.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(f"argv item is not valid Unicode text: {arg!r}") from None


def _check_network(config: SandboxConfig) -> None:
    if config.network in OPEN_NETWORKS or config.network.startswith("container:"):
        raise ValueError(f"network {config.network!r} is not isolated; the sandbox refuses it")


def _remove(names: Sequence[str], launch: Launcher) -> None:
    """Kill and remove containers by name. Best effort: a container already gone is fine."""
    if not names:
        return
    try:
        launch([DOCKER, "rm", "--force", *names], DOCKER_CALL_TIMEOUT)
    except OSError:
        pass


def _new_name() -> str:
    return NAME_PREFIX + uuid.uuid4().hex


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")
