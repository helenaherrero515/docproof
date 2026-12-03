"""The Moto emulator for V2 runs: one server on a network that holds nothing else (SR-4).

`MotoServer` is a context manager. Entering it creates a Docker `--internal` network with a
unique name, starts one hardened `docproof-moto` container on it under the alias `moto`,
and waits until the server answers. Inside the block it offers:

- `config`: a `SandboxConfig` whose `network` is that network. Hand it to the runner.
- `endpoint`: the URL a run container uses, `http://moto:5000`.
- `reset()`: make Moto forget all state, so the next page starts from nothing.
- `request_log()`: what Moto logged for the request it served last.

Leaving the block removes the container and the network, also after an error or Ctrl-C.
`remove_leftovers` removes what a killed process left behind.

An internal network has no route out and publishes no ports, so the host cannot reach Moto
either. The readiness check and the reset therefore run inside the Moto container, through
`docker exec`, against the network alias. The network is never opened to make them easier.

Whatever goes wrong here raises `SandboxError`: it is a failure of the harness and says
nothing about a doc. Only `docproof.sandbox.runner` executes snippet code; this module
starts the emulator the snippets talk to.
"""

import dataclasses
import re
import uuid
from collections.abc import Sequence

from docproof.sandbox import runner
from docproof.sandbox.runner import DOCKER, Launcher, SandboxConfig, SandboxError

IMAGE = "docproof-moto"
NETWORK_PREFIX = "docproof-emulator-"
NAME_PREFIX = "docproof-moto-"
ALIAS = "moto"
PORT = 5000
ENDPOINT = f"http://{ALIAS}:{PORT}"
# The user is created in docker/moto.Dockerfile.
USER = "moto"
# Measured: Moto idles at about 45 MB, and a server that had served about 45 commands of
# as many services held 285 MB. A reset erases state but not the backends Moto has loaded,
# so a long scan needs the room.
MEMORY = "1g"
CPUS = 1.0
# Werkzeug serves each request on its own thread.
PIDS_LIMIT = 128
TMPFS = "/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64m"
LOG_OPTIONS = ("--log-opt", "max-size=2m", "--log-opt", "max-file=1")
READY_TIMEOUT = 30  # seconds; Moto answers about 2 seconds after its container starts
LOG_LINES = 200  # a traceback from Moto runs to about 60 lines

# Runs inside the Moto container: one request, repeated until it succeeds or time is up.
_REQUEST = """
import sys, time, urllib.request
method, url, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
deadline = time.monotonic() + seconds
while True:
    try:
        urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=5).close()
        break
    except OSError as exc:
        if time.monotonic() >= deadline:
            sys.exit(f"{method} {url}: {exc}")
        time.sleep(0.1)
"""
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# Werkzeug's access log: `172.18.0.3 - - [03/Dec/2026 09:23:39] "POST /x HTTP/1.1" 500 -`
_ACCESS_LINE = re.compile(r'^\S+ - - \[[^\]]*\] ".*" \d{3} -$')


class MotoServer:
    """One Moto server on its own internal network. Not safe to share between threads."""

    endpoint = ENDPOINT

    def __init__(
        self,
        sandbox: SandboxConfig | None = None,
        *,
        image: str = IMAGE,
        ready_timeout: float = READY_TIMEOUT,
        launch: Launcher = runner._launch,
    ):
        token = uuid.uuid4().hex
        self.network = NETWORK_PREFIX + token
        self.name = NAME_PREFIX + token
        self.image = image
        self.ready_timeout = ready_timeout
        self.config = dataclasses.replace(sandbox or SandboxConfig(), network=self.network)
        self._launch = launch

    def __enter__(self) -> "MotoServer":
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def start(self) -> None:
        """Create the network, start Moto and wait for it. Leaves nothing behind on failure."""
        try:
            self._docker("network", "create", "--internal", self.network)
            # Fails closed: the sandbox image must exist and the network must be internal.
            runner.check_ready(self.config, launch=self._launch)
            self._docker(*self._run_options(), "--", self.image)
            self._wait_until_ready()
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Remove the container and the network. Best effort: either may already be gone."""
        _quiet(self._launch, "rm", "--force", "--volumes", self.name)
        _quiet(self._launch, "network", "rm", self.network)

    def reset(self) -> None:
        """Erase all emulator state. Raises SandboxError if Moto does not confirm."""
        self._request("POST", "/moto-api/reset", 0, runner.DOCKER_CALL_TIMEOUT)

    def request_log(self) -> str:
        """What Moto logged for the request it served last, traceback included.

        Only meaningful while one client at a time talks to this server. Returns "" when
        the log cannot be read."""
        return last_request(self._logs(LOG_LINES))

    def _run_options(self) -> list[str]:
        """`docker run` for Moto, hardened like a run container (runner.build_command).

        Nothing from the host goes in: no mounts, no environment, no published port."""
        options = ["run", "--detach", "--name", self.name, "--pull", "never"]
        options += ["--network", self.network, "--network-alias", ALIAS]
        options += ["--cpus", str(CPUS), "--memory", MEMORY, "--memory-swap", MEMORY]
        options += ["--pids-limit", str(PIDS_LIMIT)]
        options += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only"]
        options += ["--tmpfs", TMPFS, "--user", USER, *LOG_OPTIONS]
        return options

    def _wait_until_ready(self) -> None:
        try:
            self._request("GET", "/moto-api/", self.ready_timeout, self.ready_timeout + 15)
        except SandboxError as exc:
            log = self._logs(20).strip()
            raise SandboxError(f"Moto did not become ready: {exc}\n{log}".strip()) from exc

    def _request(self, method: str, path: str, seconds: float, timeout: float) -> None:
        # Through the alias, so that the name and the port the run containers use are checked.
        url = self.endpoint + path
        self._docker(
            "exec", self.name, "python", "-c", _REQUEST, method, url, str(seconds), timeout=timeout
        )

    def _docker(self, *args: str, timeout: float = runner.DOCKER_CALL_TIMEOUT) -> str:
        return _docker(self._launch, *args, timeout=timeout)

    def _logs(self, lines: int) -> str:
        """The end of Moto's log without colour codes, or "" when Docker cannot give it."""
        command = [DOCKER, "logs", "--tail", str(lines), self.name]
        try:
            returncode, out, err = self._launch(command, runner.DOCKER_CALL_TIMEOUT)
        except OSError:
            return ""
        if returncode != 0:
            return ""
        return _ANSI.sub("", runner._text(out) + runner._text(err))


def check_ready(image: str = IMAGE, *, launch: Launcher = runner._launch) -> None:
    """Raise SandboxError with a clear message if Docker or the Moto image is not available."""
    try:
        returncode, _, err = launch(
            [DOCKER, "image", "inspect", "--format", "{{.Id}}", "--", image],
            runner.DOCKER_CALL_TIMEOUT,
        )
    except OSError as exc:
        raise SandboxError(f"Docker is not installed or not on PATH ({exc})") from exc
    message = runner._text(err).strip()
    if returncode != 0 and "No such image" in message:
        raise SandboxError(
            f"Emulator image {image!r} is not built. "
            f"Run: docker build -f docker/moto.Dockerfile -t {image} ."
        )
    if returncode != 0:
        raise SandboxError(f"Docker daemon is not reachable: {message or 'no answer'}")


def remove_leftovers(*, launch: Launcher = runner._launch) -> list[str]:
    """Remove every emulator container and network a crashed run left behind, by prefix.

    Returns the names removed. It cannot tell a crashed run from a live one, so do not call
    it while another V2 run is using this Docker daemon."""
    removed = []
    containers = _listed(launch, NAME_PREFIX, "ps", "--all", "--format", "{{.Names}}")
    if containers:
        _docker(launch, "rm", "--force", "--volumes", *containers)
        removed += containers
    for network in _listed(launch, NETWORK_PREFIX, "network", "ls", "--format", "{{.Name}}"):
        # A run container that outlived its run would keep the network from being removed.
        attached = _docker(
            launch, "network", "inspect", "--format", "{{range .Containers}}{{.Name}} {{end}}",
            network,
        ).split()  # fmt: skip
        if attached:
            _docker(launch, "rm", "--force", *attached)
        _docker(launch, "network", "rm", network)
        removed.append(network)
    return removed


def last_request(log: str) -> str:
    """Cut a Moto log down to the lines about the last request it served.

    Werkzeug writes a request's access line when it answers and the traceback of a failed
    request after that, so the lines kept are those after the access line before the last."""
    lines = log.splitlines()
    access = [index for index, line in enumerate(lines) if _ACCESS_LINE.match(line)]
    if not access:
        return "\n".join(lines).strip()
    start = access[-2] + 1 if len(access) > 1 else 0
    return "\n".join(lines[start:]).strip()


def _listed(launch: Launcher, prefix: str, *args: str) -> list[str]:
    """The names a docker listing prints that start with `prefix`."""
    return [name for name in _docker(launch, *args).split() if name.startswith(prefix)]


def _docker(launch: Launcher, *args: str, timeout: float = runner.DOCKER_CALL_TIMEOUT) -> str:
    """Run one docker client command and return its stdout. Any failure is a SandboxError."""
    try:
        returncode, out, err = launch([DOCKER, *args], timeout)
    except OSError as exc:
        raise SandboxError(f"Docker is not installed or not on PATH ({exc})") from exc
    if returncode != 0:
        said = (runner._text(err).strip() or runner._text(out).strip())[-500:]
        reason = "timed out" if returncode is None else f"exit {returncode}"
        raise SandboxError(f"docker {_summary(args)} failed ({reason}): {said}".strip())
    return runner._text(out).strip()


def _summary(args: Sequence[str]) -> str:
    # The probe script is long; a message needs only the docker subcommand.
    return " ".join(args[:2])


def _quiet(launch: Launcher, *args: str) -> None:
    try:
        launch([DOCKER, *args], runner.DOCKER_CALL_TIMEOUT)
    except OSError:
        pass
