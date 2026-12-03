"""The sandbox runner: what it tells Docker, and what really happens in the container.

The first half needs no Docker: a fake stands in for the docker client. The second half is
marked `docker` and is skipped when Docker or the sandbox image is not available.
"""

import json
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from docproof.sandbox import runner
from docproof.sandbox.runner import RunResult, SandboxConfig, SandboxError

ACCEPTED = [
    "aws", "ecs", "describe-task-definition", "--task-definition", "hello_world:8",
    "--endpoint-url", "http://127.0.0.1:9", "--cli-connect-timeout", "1",
]  # fmt: skip
REJECTED = [
    "aws", "omics", "create-share",
    "--resource-arn", "arn:aws:omics:us-west-2:555555555555:variantStore/omics_dev_var_store",
    "--principal-subscriber", "123456789012", "--name", "my_Share-123",
    "--endpoint-url", "http://127.0.0.1:9", "--cli-connect-timeout", "1",
]  # fmt: skip
# Everything a doc snippet might contain that a shell, cmd.exe or Docker could mangle.
AWKWARD = [
    "two words", 'say "hi"', "it's", "back\\slash", "trailing\\", "trailing space\\",
    'q\\"q', '\\\\"', "^caret^", "%PATH%", "%USERPROFILE%", "*", "*.py", "$HOME", "${HOME}",
    "`id`", "$(id)", "a&b", "a|b", "a;b", "a<b", "a>b", "&&", "||", "2>&1", "!", "~", "#x",
    '{"Key": "a b", "List": [1, 2], "Quote": "it\'s \\"q\\""}', "", " ", "\t",
    "line one\nline two", "\n", "cr\r\nlf", "naïve café", "日本語", "emoji 🙂", "\u00a0",
    "--privileged", "-v", "/work", "C:\\Users\\x", "file://x.json", "'", '"', "\\", "\x1b[31m",
]  # fmt: skip
ECHO_ARGV = "import sys, json; print(json.dumps(sys.argv[1:]))"


class FakeDocker:
    """Stands in for the docker client. Records each command and answers `docker run`."""

    def __init__(self, reply=(0, b"", b""), created=True):
        self.reply = reply  # a tuple, or a function of the command
        self.created = created  # whether Docker got as far as creating the container
        self.calls = []
        self.on_remove = None

    def __call__(self, command, timeout):
        command = list(command)
        self.calls.append(command)
        if command[1] == "rm" and self.on_remove:
            self.on_remove()
        if command[1] != "run":
            return 0, b"", b""
        if self.created:
            Path(option(command, "--cidfile")).write_text("0" * 64)
        return self.reply(command) if callable(self.reply) else self.reply

    @property
    def runs(self):
        return [command for command in self.calls if command[1] == "run"]

    @property
    def removed(self):
        return [name for command in self.calls if command[1] == "rm" for name in command[3:]]


def option(command, flag):
    return command[command.index(flag) + 1]


# --- no Docker needed ---------------------------------------------------------------------


def test_build_command_is_exactly_this():
    config = SandboxConfig(image="img", timeout_seconds=5, cpus=0.5, memory="256m")
    assert runner.build_command(["aws", "s3", "ls"], config, "the-name", "the-cidfile") == [
        "docker", "run", "--rm", "--name", "the-name", "--cidfile", "the-cidfile",
        "--pull", "never", "--log-driver", "none",
        "--network", "none",
        "--cpus", "0.5",
        "--memory", "256m", "--memory-swap", "256m",
        "--pids-limit", "128",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
        "--tmpfs", "/work:rw,noexec,nosuid,nodev,mode=1777,size=64m",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64m",
        "--tmpfs", "/home/runner:rw,noexec,nosuid,nodev,mode=1777,size=16m",
        "--user", "runner", "--workdir", "/work",
        "--", "img", "aws", "s3", "ls",
    ]  # fmt: skip


def test_defaults_match_the_safety_doc():
    assert SandboxConfig() == SandboxConfig("docproof-sandbox", "none", 20, 1.0, "512m")


def test_build_command_passes_nothing_from_the_host(monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "host-secret-value")
    command = runner.build_command(["aws", "s3", "ls"], SandboxConfig(), "n", "c")
    options = command[: command.index("--")]
    forbidden = {
        "-v", "--volume", "--mount", "--volumes-from", "-e", "--env", "--env-file",
        "-i", "--interactive", "-t", "--tty", "--privileged", "--cap-add", "--device",
        "-p", "--publish", "-P", "--publish-all", "--add-host", "--pid", "--ipc",
    }  # fmt: skip
    assert forbidden.isdisjoint(options)
    assert not any(part.startswith(("-v=", "-e=", "--env=", "--mount=")) for part in options)
    assert option(options, "--network") == "none"
    assert "host-secret-value" not in " ".join(command)


def test_argv_items_follow_the_image_untouched():
    command = runner.build_command(AWKWARD, SandboxConfig(image="img"), "n", "c")
    assert command[command.index("--") :] == ["--", "img", *AWKWARD]


@pytest.mark.parametrize("argv", [[], (), "aws s3 ls", ["a\x00b"], ["aws", 1], ["\udc80"]])
def test_bad_argv_is_refused(argv):
    fake = FakeDocker()
    with pytest.raises(ValueError):
        runner.run_argv(argv, launch=fake)
    assert fake.calls == []


@pytest.mark.parametrize("network", ["host", "bridge", "default", "", "container:abc"])
def test_a_network_that_reaches_out_is_refused(network):
    fake = FakeDocker()
    config = SandboxConfig(network=network)
    with pytest.raises(ValueError, match="not isolated"):
        runner.run_argv(["true"], config, launch=fake)
    with pytest.raises(ValueError, match="not isolated"):
        runner.check_ready(config, launch=fake)
    with pytest.raises(ValueError, match="not isolated"):
        runner.run_many([["true"]], config, launch=fake)
    assert fake.calls == []


def test_run_argv_returns_what_the_command_did():
    fake = FakeDocker((3, b"out \xff\xfe", b"caf\xc3\xa9 \x80"))
    result = runner.run_argv(["aws", "s3", "ls"], launch=fake)
    assert result == RunResult(3, "out \ufffd\ufffd", "café \ufffd", result.duration, False)
    assert result.duration >= 0
    (command,) = fake.calls
    assert command[-4:] == ["docproof-sandbox", "aws", "s3", "ls"]
    assert option(command, "--name").startswith("docproof-run-")
    assert not Path(option(command, "--cidfile")).exists()  # the temp dir is gone


def test_each_run_gets_its_own_container_name():
    fake = FakeDocker()
    for _ in range(3):
        runner.run_argv(["true"], launch=fake)
    assert len({option(command, "--name") for command in fake.runs}) == 3


def test_timeout_kills_and_removes_the_container():
    fake = FakeDocker((None, b"partial", b""))
    result = runner.run_argv(["sleep", "30"], SandboxConfig(timeout_seconds=2), launch=fake)
    assert (result.returncode, result.timed_out, result.stdout) == (None, True, "partial")
    run, remove = fake.calls
    assert remove == ["docker", "rm", "--force", option(run, "--name")]


def test_interrupt_removes_the_container():
    def interrupted(command):
        raise KeyboardInterrupt

    fake = FakeDocker(interrupted)
    with pytest.raises(KeyboardInterrupt):
        runner.run_argv(["sleep", "30"], launch=fake)
    assert fake.removed == [option(fake.runs[0], "--name")]


DAEMON_ERROR = b"docker: Error response from daemon: "


@pytest.mark.parametrize(
    ("created", "reply", "expected"),
    [
        # Docker never created the container: daemon down, image missing, bad flag.
        (False, (1, b"", b"failed to connect to the docker API at npipe:////./pipe/x"), None),
        (False, (125, b"", DAEMON_ERROR + b"No such image: x:latest"), None),
        (False, (0, b"", b""), None),
        # Created but not started.
        (True, (125, b"", DAEMON_ERROR + b"network nope not found"), None),
        (True, (125, b"", b""), None),
        (True, (127, b"", DAEMON_ERROR + b'exec: "jq": executable file not found'), None),
        (True, (126, b"", DAEMON_ERROR + b'exec: "/tmp": permission denied'), None),
        # The command ran and these are its own exit codes.
        (True, (127, b"", b"sh: 1: jq: not found\n"), 127),
        (True, (126, b"", b"sh: 1: ./x: Permission denied\n"), 126),
        (True, (1, b"", b"error during connect: said the snippet\n"), 1),
        (True, (255, b"", b"Unknown options: --name\n"), 255),
        (True, (0, b"ok", b""), 0),
    ],
)
def test_docker_failures_are_never_reported_as_exit_codes(created, reply, expected):
    result = runner.run_argv(["jq"], launch=FakeDocker(reply, created=created))
    assert result.returncode == expected
    assert result.timed_out is False
    assert result.stderr == reply[2].decode()  # Docker's message is kept for the caller


def test_missing_docker_client_raises(monkeypatch):
    monkeypatch.setattr(runner, "DOCKER", "docproof-no-such-docker-client")
    with pytest.raises(SandboxError, match="not installed"):
        runner.run_argv(["true"])
    with pytest.raises(SandboxError, match="not installed"):
        runner.check_ready()
    with pytest.raises(SandboxError, match="not installed"):
        runner.run_many([["true"], ["true"]])


def test_client_that_cannot_start_is_not_a_result(monkeypatch):
    def too_long(command):
        raise OSError("The filename or extension is too long")

    monkeypatch.setattr(runner, "DOCKER", sys.executable)  # something that does exist
    result = runner.run_argv(["x" * 40000], launch=FakeDocker(too_long, created=False))
    assert (result.returncode, result.timed_out) == (None, False)
    assert "could not start the docker client" in result.stderr


def test_launch_closes_stdin_and_keeps_bytes():
    code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read() + b'\\xff|'); sys.exit(7)"
    assert runner._launch([sys.executable, "-c", code], 30) == (7, b"\xff|", b"")


def test_launch_caps_runaway_output(monkeypatch):
    monkeypatch.setattr(runner, "MAX_OUTPUT_BYTES", 1000)
    code = "import sys; sys.stdout.write('o' * 5000); sys.stderr.write('e' * 1000)"
    returncode, out, err = runner._launch([sys.executable, "-c", code], 30)
    assert returncode == 0
    assert out == b"o" * 1000 + runner.TRUNCATED
    assert err == b"e" * 1000


def test_launch_times_out_and_keeps_partial_output():
    code = "import time; print('before', flush=True); time.sleep(60)"
    started = time.monotonic()
    returncode, out, _ = runner._launch([sys.executable, "-c", code], 1.5)
    assert returncode is None
    assert out.strip() == b"before"
    assert time.monotonic() - started < 15


def echo_last(command):
    index = int(command[-1])
    time.sleep(0.02 * (9 - index))  # later entries finish first
    return index, command[-1].encode(), b""


def test_run_many_keeps_order_and_passes_none_through():
    argvs = [None if index in (2, 5) else ["echo", str(index)] for index in range(10)]
    seen = []
    fake = FakeDocker(echo_last)
    results = runner.run_many(
        argvs, workers=4, on_result=lambda i, r: seen.append((i, r)), launch=fake
    )
    assert [None if r is None else r.stdout for r in results] == [
        None if argv is None else argv[1] for argv in argvs
    ]
    assert [r.returncode for r in results if r is not None] == [0, 1, 3, 4, 6, 7, 8, 9]
    assert sorted(i for i, _ in seen) == list(range(10))
    assert all(result is results[index] for index, result in seen)
    assert seen[:2] == [(2, None), (5, None)]
    assert [i for i, _ in seen[2:]] != sorted(i for i, _ in seen[2:])  # completion order
    assert len(fake.runs) == 8
    assert len({option(command, "--name") for command in fake.runs}) == 8


def test_run_many_never_exceeds_workers():
    lock = threading.Lock()
    active = peak = 0

    def busy(command):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return 0, b"", b""

    runner.run_many([["true"]] * 12, workers=3, launch=FakeDocker(busy))
    assert peak == 3


def test_run_many_with_nothing_to_run_starts_nothing():
    fake = FakeDocker()
    assert runner.run_many([], launch=fake) == []
    assert runner.run_many([None, None], launch=fake) == [None, None]
    assert fake.calls == []


def test_run_many_checks_all_input_before_starting_anything():
    fake = FakeDocker()
    with pytest.raises(ValueError):
        runner.run_many([["true"], None, []], launch=fake)
    with pytest.raises(ValueError):
        runner.run_many([["true"]], workers=0, launch=fake)
    assert fake.calls == []


def test_run_many_stops_before_any_run_when_docker_is_not_ready():
    calls = []

    def image_missing(command, timeout):
        calls.append(list(command))
        return 1, b"", b"Error response from daemon: No such image: docproof-sandbox:latest"

    with pytest.raises(SandboxError, match="docker build"):
        runner.run_many([["true"]] * 5, launch=image_missing)
    assert [command[1] for command in calls] == ["image"]


def test_run_many_interrupt_kills_running_containers_and_starts_no_more():
    blocked_started = threading.Event()
    release = threading.Event()

    def reply(command):
        if command[-1] == "first":
            blocked_started.wait(5)
            return 0, b"", b""
        blocked_started.set()
        release.wait(5)
        return 137, b"", b""

    def interrupt(index, result):
        raise KeyboardInterrupt

    fake = FakeDocker(reply)
    fake.on_remove = release.set
    argvs = [["first"], *[["blocked"]] * 19]
    with pytest.raises(KeyboardInterrupt):
        runner.run_many(argvs, workers=2, on_result=interrupt, launch=fake)
    blocked = [option(command, "--name") for command in fake.runs if command[-1] == "blocked"]
    assert blocked[0] in fake.removed
    assert len(fake.runs) < len(argvs)


def test_check_ready_passes_with_image_and_no_network():
    fake = FakeDocker()
    runner.check_ready(launch=fake)
    assert fake.calls == [
        ["docker", "image", "inspect", "--format", "{{.Id}}", "--", "docproof-sandbox"]
    ]


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ((1, b"", b"Error response from daemon: No such image: img:latest"), "docker build"),
        ((1, b"", b"failed to connect to the docker API at npipe:////./pipe/x"), "not reachable"),
        ((None, b"", b""), "not reachable"),
    ],
)
def test_check_ready_says_what_is_wrong(reply, message):
    with pytest.raises(SandboxError, match=message):
        runner.check_ready(SandboxConfig(image="img"), launch=lambda command, timeout: reply)


@pytest.mark.parametrize("answer", [(0, b"false\n", b""), (1, b"", b"network emu not found")])
def test_check_ready_wants_a_named_network_to_be_internal(answer):
    def docker(command, timeout):
        return answer if command[1] == "network" else (0, b"sha256:abc\n", b"")

    with pytest.raises(SandboxError, match="--internal"):
        runner.check_ready(SandboxConfig(network="emu"), launch=docker)
    runner.check_ready(SandboxConfig(network="emu"), launch=lambda c, t: (0, b"true\n", b""))


# --- real containers ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def sandbox_problem():
    try:
        runner.check_ready()
    except SandboxError as exc:
        return str(exc)
    return None


@pytest.fixture(autouse=True)
def _skip_docker_tests_without_docker(request):
    if request.node.get_closest_marker("docker"):
        problem = request.getfixturevalue("sandbox_problem")
        if problem:
            pytest.skip(problem)


def run_python(code, *args, config=None):
    """Run Python code in the sandbox and return the JSON it prints."""
    result = runner.run_argv(["python", "-c", code, *args], config or SandboxConfig())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def recording(names):
    """The real launcher, noting the name of every container it starts."""

    def launch(command, timeout):
        if command[1] == "run":
            names.append(option(command, "--name"))
        return runner._launch(command, timeout)

    return launch


def still_there(names):
    done = subprocess.run(
        ["docker", "ps", "--all", "--format", "{{.Names}}"],
        capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    return sorted(set(names) & set(done.stdout.split()))


@pytest.mark.docker
def test_accepted_command_fails_only_to_connect():
    result = runner.run_argv(ACCEPTED)
    assert result.returncode == 255
    assert result.stderr.strip() == 'Could not connect to the endpoint URL: "http://127.0.0.1:9/"'
    assert result.stdout == ""
    assert result.timed_out is False
    assert 0 < result.duration < 20


@pytest.mark.docker
def test_rejected_command_reports_unknown_options():
    result = runner.run_argv(REJECTED)
    assert result.returncode == 255
    assert "Unknown options: --name, my_Share-123" in result.stderr
    assert result.timed_out is False


@pytest.mark.docker
def test_argv_survives_the_trip_into_the_container():
    assert run_python(ECHO_ARGV, *AWKWARD) == AWKWARD

    rng = random.Random(7)
    alphabet = " \t\n\r\"'\\^%*$`&|;<>(){}[]!~#=,:@/.-_aZ09éß日🙂"
    fuzz = ["".join(rng.choices(alphabet, k=rng.randint(0, 24))) for _ in range(400)]
    assert run_python(ECHO_ARGV, *fuzz) == fuzz


@pytest.mark.docker
def test_timeout_kills_the_container():
    names = []
    started = time.monotonic()
    result = runner.run_argv(
        ["sleep", "30"], SandboxConfig(timeout_seconds=2), launch=recording(names)
    )
    elapsed = time.monotonic() - started
    assert (result.returncode, result.timed_out) == (None, True)
    assert 2 <= result.duration < 4
    assert elapsed < 10
    assert len(names) == 1
    assert still_there(names) == []


@pytest.mark.docker
def test_container_is_gone_after_a_normal_run():
    names = []
    assert runner.run_argv(["true"], launch=recording(names)).returncode == 0
    assert len(names) == 1
    assert still_there(names) == []


NETWORK_PROBE = """
import json, os, socket
found = {"interfaces": sorted(os.listdir("/sys/class/net"))}
for name, target in [("connect", ("1.1.1.1", 443)), ("resolve", ("example.com", 443))]:
    try:
        socket.create_connection(target, timeout=5).close()
        found[name] = "reached"
    except OSError as exc:
        found[name] = type(exc).__name__
print(json.dumps(found))
"""


@pytest.mark.docker
def test_container_has_no_network():
    found = run_python(NETWORK_PROBE)
    assert found["interfaces"] == ["lo"]
    assert found["connect"] != "reached"
    assert found["resolve"] != "reached"


@pytest.mark.docker
def test_a_command_that_needs_the_internet_fails():
    code = "import urllib.request; urllib.request.urlopen('https://aws.amazon.com', timeout=5)"
    result = runner.run_argv(["python", "-c", code])
    assert result.returncode == 1
    assert "URLError" in result.stderr


HARDENING_PROBE = """
import json, os, subprocess
found = {"uid": os.getuid(), "cwd": os.getcwd(), "home": os.environ["HOME"], "write": {}}
for folder in ["/work", "/tmp", os.environ["HOME"], "/", "/etc", "/usr/local/bin", "/home"]:
    try:
        with open(os.path.join(folder, "probe"), "w") as handle:
            handle.write("x")
        found["write"][folder] = "ok"
    except OSError as exc:
        found["write"][folder] = type(exc).__name__
with open("/work/script", "w") as handle:
    handle.write("#!/bin/sh\\necho ran\\n")
os.chmod("/work/script", 0o755)
try:
    subprocess.run(["/work/script"], check=True)
    found["exec"] = "ran"
except OSError as exc:
    found["exec"] = type(exc).__name__
status = dict(line.split(":\\t", 1) for line in open("/proc/self/status").read().splitlines())
for key in ["CapEff", "CapPrm", "CapBnd", "NoNewPrivs"]:
    found[key] = int(status[key], 16)
for key in ["memory.max", "memory.swap.max", "pids.max", "cpu.max"]:
    found[key] = open("/sys/fs/cgroup/" + key).read().strip()
print(json.dumps(found))
"""


@pytest.mark.docker
def test_filesystem_and_privilege_hardening_holds():
    found = run_python(HARDENING_PROBE)
    assert found["uid"] != 0
    assert (found["cwd"], found["home"]) == ("/work", "/home/runner")
    assert found["write"] == {
        "/work": "ok", "/tmp": "ok", "/home/runner": "ok",
        "/": "OSError", "/etc": "OSError", "/usr/local/bin": "OSError", "/home": "OSError",
    }  # fmt: skip
    assert found["exec"] == "PermissionError"  # the writable places are noexec
    assert (found["CapEff"], found["CapPrm"], found["CapBnd"]) == (0, 0, 0)
    assert found["NoNewPrivs"] == 1
    assert found["memory.max"] == str(512 * 1024 * 1024)
    assert found["memory.swap.max"] == "0"
    assert found["pids.max"] == "128"
    assert found["cpu.max"] == "100000 100000"


@pytest.mark.docker
def test_nothing_from_the_host_environment_gets_in(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAHOSTKEYHOSTKEY00")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "host-secret-value")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "host-session-token")
    monkeypatch.setenv("AWS_PROFILE", "host-profile")
    monkeypatch.setenv("DOCPROOF_HOST_MARKER", "host-marker")
    env = run_python("import os, json; print(json.dumps(dict(os.environ)))")
    assert env["AWS_ACCESS_KEY_ID"] == "AKIAEXAMPLE"
    assert env["AWS_SECRET_ACCESS_KEY"] == "example"
    assert env["AWS_EC2_METADATA_DISABLED"] == "true"
    assert not {"AWS_SESSION_TOKEN", "AWS_PROFILE", "DOCPROOF_HOST_MARKER"} & set(env)
    assert not any("host-" in value or "HOSTKEY" in value for value in env.values())
    assert set(env) <= {
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION", "AWS_MAX_ATTEMPTS",
        "AWS_PAGER", "AWS_EC2_METADATA_DISABLED", "HOME", "HOSTNAME", "PATH", "LANG",
        "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "LC_CTYPE",
    }  # fmt: skip


@pytest.mark.docker
def test_stdin_is_closed():
    assert run_python("import sys, json; print(json.dumps(sys.stdin.read()))") == ""


@pytest.mark.docker
def test_odd_bytes_in_output_do_not_raise():
    code = "import sys; sys.stdout.buffer.write(bytes([111, 107, 255, 254, 10])); sys.exit(3)"
    result = runner.run_argv(["python", "-c", code])
    assert (result.returncode, result.stdout) == (3, "ok\ufffd\ufffd\n")


@pytest.mark.docker
def test_endless_output_is_cut_and_the_container_killed():
    names = []
    result = runner.run_argv(["yes"], SandboxConfig(timeout_seconds=3), launch=recording(names))
    assert (result.returncode, result.timed_out) == (None, True)
    assert result.stdout.startswith("y\ny\n")
    assert result.stdout.endswith(runner.TRUNCATED.decode())
    assert len(result.stdout) == runner.MAX_OUTPUT_BYTES + len(runner.TRUNCATED)
    assert still_there(names) == []


@pytest.mark.docker
def test_missing_command_is_not_an_exit_code_but_a_shell_127_is():
    missing = runner.run_argv(["docproof-no-such-command", "--flag"])
    assert (missing.returncode, missing.timed_out) == (None, False)
    assert "executable file not found" in missing.stderr

    not_executable = runner.run_argv(["/etc/passwd"])
    assert (not_executable.returncode, not_executable.timed_out) == (None, False)
    assert "permission denied" in not_executable.stderr

    inside = runner.run_argv(["sh", "-c", "docproof-no-such-command"])
    assert inside.returncode == 127
    assert "not found" in inside.stderr

    assert runner.run_argv(["sh", "-c", "exit 125"]).returncode is None  # reserved by Docker


@pytest.mark.docker
def test_missing_image_is_not_a_result():
    config = SandboxConfig(image="docproof-no-such-image")
    with pytest.raises(SandboxError, match="docker build"):
        runner.check_ready(config)
    with pytest.raises(SandboxError, match="docker build"):
        runner.run_many([["true"]], config)
    result = runner.run_argv(["true"], config)
    assert (result.returncode, result.timed_out) == (None, False)
    assert "No such image" in result.stderr


@pytest.mark.docker
def test_unreachable_daemon_is_not_a_result(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    with pytest.raises(SandboxError, match="not reachable"):
        runner.check_ready()
    result = runner.run_argv(["true"])  # the docker client itself exits 1 here
    assert (result.returncode, result.timed_out) == (None, False)
    assert result.stderr


@pytest.mark.docker
def test_a_named_network_must_exist_and_be_internal():
    with pytest.raises(SandboxError, match="--internal"):
        runner.check_ready(SandboxConfig(network="docproof-no-such-network"))


@pytest.mark.docker
def test_run_many_runs_real_containers_in_order():
    argvs = [["python", "-c", f"print({index} * 7)"] for index in range(5)]
    argvs[3] = None
    argvs.append(["sleep", "30"])
    seen, names = [], []
    results = runner.run_many(
        argvs,
        SandboxConfig(timeout_seconds=6),
        workers=3,
        on_result=lambda index, result: seen.append(index),
        launch=recording(names),
    )
    assert [r and r.stdout.strip() for r in results[:5]] == ["0", "7", "14", None, "28"]
    assert [r.returncode for r in results if r is not None] == [0, 0, 0, 0, None]
    assert results[5].timed_out is True
    assert sorted(seen) == list(range(6))
    assert len(names) == 5
    assert still_there(names) == []
