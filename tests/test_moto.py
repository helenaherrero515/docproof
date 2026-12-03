"""The emulator lifecycle: what Docker is told, and what the real network allows.

The first half needs no Docker: a fake stands in for the docker client. The second half is
marked `docker` and is skipped when Docker, the sandbox image or the Moto image is missing.
"""

import json
import subprocess

import pytest

from docproof.sandbox import moto, runner
from docproof.sandbox.moto import MotoServer
from docproof.sandbox.runner import SandboxConfig, SandboxError

DEFAULT_REPLIES = {
    "image inspect": (0, b"sha256:abc\n", b""),
    "network inspect": (0, b"true\n", b""),
}
# A real Moto log: two requests that worked, then one for a service Moto lacks.
MOTO_LOG = """\
 * Running on all addresses (0.0.0.0)
\x1b[33mPress CTRL+C to quit\x1b[0m
172.18.0.2 - - [03/Dec/2026 09:21:30] "GET /moto-api/ HTTP/1.1" 200 -
172.18.0.3 - - [03/Dec/2026 09:23:35] "GET http://123456789012.moto:5000/v20180820/accesspoint HTTP/1.1" 200 -
Unable to find appropriate backend for omics.us-east-1.amazonaws.com.Remember to add the URL to urls.py, and run scripts/update_backend_index.py to index it.
172.18.0.3 - - [03/Dec/2026 09:23:39] "\x1b[35m\x1b[1mPOST http://analytics-moto:5000/variantStores HTTP/1.1\x1b[0m" 500 -
Error on request:
Traceback (most recent call last):
  File "/usr/local/lib/python3.12/site-packages/moto/backends.py", line 844, in get_backend
    safe_name = name.replace("-", "")
AttributeError: 'NoneType' object has no attribute 'replace'
"""  # noqa: E501


class FakeDocker:
    """Stands in for the docker client. Records each command; `replies` maps a verb such as
    "run" or "network create" to a reply tuple or to a function of the command."""

    def __init__(self, **replies):
        self.replies = DEFAULT_REPLIES | {
            key.replace("_", " "): reply for key, reply in replies.items()
        }
        self.calls = []

    def __call__(self, command, timeout):
        command = list(command)
        self.calls.append(command)
        reply = self.replies.get(verb(command), (0, b"", b""))
        return reply(command) if callable(reply) else reply

    @property
    def verbs(self):
        return [verb(command) for command in self.calls]


def verb(command):
    return " ".join(command[1:3]) if command[1] in ("network", "image") else command[1]


def option(command, flag):
    return command[command.index(flag) + 1]


def failing(message):
    return 1, b"", message.encode()


# --- no Docker needed ---------------------------------------------------------------------


def test_start_tells_docker_exactly_this():
    fake = FakeDocker()
    server = MotoServer(launch=fake)
    server.start()
    network, name = server.network, server.name
    assert fake.calls == [
        ["docker", "network", "create", "--internal", network],
        ["docker", "image", "inspect", "--format", "{{.Id}}", "--", "docproof-sandbox"],
        ["docker", "network", "inspect", "--format", "{{.Internal}}", "--", network],
        [
            "docker", "run", "--detach", "--name", name, "--pull", "never",
            "--network", network, "--network-alias", "moto",
            "--cpus", "1.0", "--memory", "1g", "--memory-swap", "1g",
            "--pids-limit", "128",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64m",
            "--user", "moto", "--log-opt", "max-size=2m", "--log-opt", "max-file=1",
            "--", "docproof-moto",
        ],
        [
            "docker", "exec", name, "python", "-c", moto._REQUEST,
            "GET", "http://moto:5000/moto-api/", "30",
        ],
    ]  # fmt: skip


def test_moto_gets_nothing_from_the_host_and_publishes_nothing(monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "host-secret-value")
    fake = FakeDocker()
    MotoServer(launch=fake).start()
    (run,) = [command for command in fake.calls if command[1] == "run"]
    options = run[: run.index("--")]
    forbidden = {
        "-v", "--volume", "--mount", "--volumes-from", "-e", "--env", "--env-file",
        "-i", "--interactive", "-t", "--tty", "--privileged", "--cap-add", "--device",
        "-p", "--publish", "-P", "--publish-all", "--add-host", "--pid", "--ipc",
    }  # fmt: skip
    assert forbidden.isdisjoint(options)
    assert not any(part.startswith(("-v=", "-e=", "--env=", "--mount=", "-p=")) for part in options)
    assert "host-secret-value" not in " ".join(run)


def test_each_server_has_its_own_names_and_a_config_for_its_network():
    sandbox = SandboxConfig(image="img", timeout_seconds=7, cpus=0.5, memory="256m")
    first, second = MotoServer(sandbox, launch=FakeDocker()), MotoServer(launch=FakeDocker())
    assert first.network.startswith("docproof-emulator-")
    assert first.name.startswith("docproof-moto-")
    assert (first.network, first.name) != (second.network, second.name)
    assert first.config == SandboxConfig("img", first.network, 7, 0.5, "256m")
    assert second.config == SandboxConfig(network=second.network)
    assert first.endpoint == second.endpoint == "http://moto:5000"
    runner.build_command(["true"], first.config, "n", "c")  # the runner accepts the network


def test_context_manager_removes_container_then_network():
    fake = FakeDocker()
    with MotoServer(launch=fake) as server:
        started = len(fake.calls)
    assert fake.calls[started:] == [
        ["docker", "rm", "--force", "--volumes", server.name],
        ["docker", "network", "rm", server.network],
    ]


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_context_manager_cleans_up_after_an_error_or_ctrl_c(error):
    fake = FakeDocker()
    with pytest.raises(error):
        with MotoServer(launch=fake):
            raise error
    assert fake.verbs[-2:] == ["rm", "network rm"]


@pytest.mark.parametrize(
    ("replies", "message", "reached"),
    [
        ({"network_create": failing("daemon is not running")}, "network create", 1),
        ({"image_inspect": failing("No such image: docproof-sandbox")}, "docker build", 2),
        ({"network_inspect": (0, b"false\n", b"")}, "--internal", 3),
        ({"run": (125, b"", b"No such image: docproof-moto:latest")}, "No such image", 4),
        ({"run": (None, b"", b"")}, "timed out", 4),
        ({"exec": failing("GET http://moto:5000/moto-api/: refused")}, "did not become ready", 6),
    ],
)
def test_a_failed_start_raises_and_leaves_nothing_behind(replies, message, reached):
    fake = FakeDocker(logs=(0, b"", b"ImportError: no flask\n"), **replies)
    server = MotoServer(launch=fake)
    with pytest.raises(SandboxError, match=message) as raised:
        server.start()
    assert len(fake.calls) == reached + 2
    assert fake.calls[-2:] == [
        ["docker", "rm", "--force", "--volumes", server.name],
        ["docker", "network", "rm", server.network],
    ]
    if "exec" in replies:
        assert "ImportError: no flask" in str(raised.value)  # Moto's own log says why


def test_ctrl_c_while_waiting_removes_container_and_network():
    def interrupted(command):
        raise KeyboardInterrupt

    fake = FakeDocker(exec=interrupted)
    with pytest.raises(KeyboardInterrupt):
        MotoServer(launch=fake).start()
    assert fake.verbs[-2:] == ["rm", "network rm"]


def test_missing_docker_client_is_a_sandbox_error(monkeypatch):
    monkeypatch.setattr(moto, "DOCKER", "docproof-no-such-docker-client")
    with pytest.raises(SandboxError, match="not installed"):
        MotoServer().start()
    with pytest.raises(SandboxError, match="not installed"):
        moto.check_ready()
    with pytest.raises(SandboxError, match="not installed"):
        moto.remove_leftovers()
    MotoServer().stop()  # best effort, does not raise


def test_reset_posts_to_moto_from_inside_its_container():
    fake = FakeDocker()
    server = MotoServer(launch=fake)
    server.reset()
    assert fake.calls == [
        [
            "docker", "exec", server.name, "python", "-c", moto._REQUEST,
            "POST", "http://moto:5000/moto-api/reset", "0",
        ]
    ]  # fmt: skip


@pytest.mark.parametrize("reply", [failing("container is not running"), (None, b"", b"")])
def test_reset_that_is_not_confirmed_raises(reply):
    with pytest.raises(SandboxError, match="docker exec"):
        MotoServer(launch=FakeDocker(exec=reply)).reset()


def test_request_log_keeps_only_the_last_request():
    fake = FakeDocker(logs=(0, MOTO_LOG.encode(), b""))
    server = MotoServer(launch=fake)
    log = server.request_log()
    assert fake.calls == [["docker", "logs", "--tail", "200", server.name]]
    assert log.startswith("Unable to find appropriate backend for omics.us-east-1.amazonaws.com")
    assert log.endswith("AttributeError: 'NoneType' object has no attribute 'replace'")
    assert "accesspoint" not in log
    assert "\x1b" not in log


def test_request_log_is_empty_when_docker_cannot_give_it():
    assert MotoServer(launch=FakeDocker(logs=failing("No such container"))).request_log() == ""


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        ("", ""),
        (" * Running on all addresses (0.0.0.0)\n", "* Running on all addresses (0.0.0.0)"),
        ('1.2.3.4 - - [x] "GET / HTTP/1.1" 200 -\n', '1.2.3.4 - - [x] "GET / HTTP/1.1" 200 -'),
        (
            '1.2.3.4 - - [x] "GET /a HTTP/1.1" 200 -\nnoise\n'
            "1.2.3.4 - - [x] \"GET /b HTTP/1.1\" 500 -\nError on request:\nKeyError: 'b'\n",
            "noise\n1.2.3.4 - - [x] \"GET /b HTTP/1.1\" 500 -\nError on request:\nKeyError: 'b'",
        ),
    ],
)
def test_last_request(log, expected):
    assert moto.last_request(log) == expected


def test_check_ready_asks_for_the_moto_image():
    fake = FakeDocker()
    moto.check_ready(launch=fake)
    assert fake.calls == [
        ["docker", "image", "inspect", "--format", "{{.Id}}", "--", "docproof-moto"]
    ]


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            failing("Error response from daemon: No such image: docproof-moto:latest"),
            "moto.Dockerfile",
        ),
        (failing("failed to connect to the docker API at npipe:////./pipe/x"), "not reachable"),
        ((None, b"", b""), "not reachable"),
    ],
)
def test_check_ready_says_what_is_wrong(reply, message):
    with pytest.raises(SandboxError, match=message):
        moto.check_ready(launch=FakeDocker(image_inspect=reply))


def test_remove_leftovers_removes_only_names_with_the_prefixes():
    def attached(command):
        stuck = b"docproof-run-stuck \n" if command[-1] == "docproof-emulator-bbb" else b"\n"
        return 0, stuck, b""

    fake = FakeDocker(
        ps=(0, b"docproof-moto-aaa\nsupabase_db\ndocproof-run-123\nmy-docproof-moto-x\n", b""),
        network_ls=(0, b"bridge\ndocproof-emulator-aaa\ndocproof-emulator-bbb\nhost\nnone\n", b""),
        network_inspect=attached,
    )
    assert moto.remove_leftovers(launch=fake) == [
        "docproof-moto-aaa", "docproof-emulator-aaa", "docproof-emulator-bbb",
    ]  # fmt: skip
    changes = [command[1:] for command in fake.calls if "rm" in command[1:3]]
    assert changes == [
        ["rm", "--force", "--volumes", "docproof-moto-aaa"],
        ["network", "rm", "docproof-emulator-aaa"],
        ["rm", "--force", "docproof-run-stuck"],  # it would keep the network alive
        ["network", "rm", "docproof-emulator-bbb"],
    ]


def test_remove_leftovers_with_nothing_left_removes_nothing():
    fake = FakeDocker(ps=(0, b"supabase_db\n", b""), network_ls=(0, b"bridge\nhost\n", b""))
    assert moto.remove_leftovers(launch=fake) == []
    assert fake.verbs == ["ps", "network ls"]


# --- real containers ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def docker_problem():
    try:
        runner.check_ready()
        moto.check_ready()
    except SandboxError as exc:
        return str(exc)
    return None


@pytest.fixture(scope="module")
def emulator(docker_problem):
    # Module fixtures are set up before the autouse skip below, so this one skips itself.
    if docker_problem:
        pytest.skip(docker_problem)
    with MotoServer() as server:
        yield server


@pytest.fixture(autouse=True)
def _skip_docker_tests_without_docker(request):
    if request.node.get_closest_marker("docker"):
        problem = request.getfixturevalue("docker_problem")
        if problem:
            pytest.skip(problem)


def docker(*args):
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL
    )
    return done.stdout.strip()


def existing(server):
    """Which of the server's container and network Docker still knows."""
    names = docker("ps", "--all", "--format", "{{.Names}}").split()
    names += docker("network", "ls", "--format", "{{.Name}}").split()
    return sorted({server.name, server.network} & set(names))


def aws(server, *args):
    argv = ["env", f"HTTP_PROXY={server.endpoint}", "aws", *args, "--endpoint-url", server.endpoint]
    return runner.run_argv(argv, server.config)


REACH_PROBE = """
import json, os, socket
found = {"interfaces": sorted(os.listdir("/sys/class/net"))}
targets = {"emulator": ("moto", 5000), "outside": ("1.1.1.1", 443), "name": ("example.com", 443)}
for name, target in targets.items():
    try:
        socket.create_connection(target, timeout=5).close()
        found[name] = "reached"
    except OSError as exc:
        found[name] = type(exc).__name__
print(json.dumps(found))
"""


@pytest.mark.docker
def test_only_the_emulator_is_reachable_from_a_run_container(emulator):
    result = runner.run_argv(["python", "-c", REACH_PROBE], emulator.config)
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert found["emulator"] == "reached"
    assert found["outside"] != "reached"
    assert found["name"] != "reached"
    assert len(found["interfaces"]) == 2  # loopback and the emulator network, nothing else


@pytest.mark.docker
def test_the_network_is_internal_and_moto_publishes_no_port(emulator):
    assert docker("network", "inspect", "--format", "{{.Internal}}", emulator.network) == "true"
    assert docker("port", emulator.name) == ""
    bindings = docker("inspect", "--format", "{{json .HostConfig.PortBindings}}", emulator.name)
    assert json.loads(bindings) in ({}, None)
    mounts = docker("inspect", "--format", "{{json .Mounts}}", emulator.name)
    assert json.loads(mounts) == []
    members = docker(
        "network", "inspect", "--format", "{{range .Containers}}{{.Name}} {{end}}", emulator.network
    )
    assert members.split() == [emulator.name]


MOTO_PROBE = """
import json, os
found = {"uid": os.getuid(), "write": {}, "aws_env": sorted(k for k in os.environ if "AWS" in k)}
for folder in ["/tmp", "/", "/home/moto", "/usr/local/lib"]:
    try:
        with open(os.path.join(folder, "probe"), "w") as handle:
            handle.write("x")
        found["write"][folder] = "ok"
    except OSError as exc:
        found["write"][folder] = type(exc).__name__
status = dict(line.split(":\\t", 1) for line in open("/proc/self/status").read().splitlines())
for key in ["CapEff", "CapPrm", "CapBnd", "NoNewPrivs"]:
    found[key] = int(status[key], 16)
for key in ["memory.max", "memory.swap.max", "pids.max", "cpu.max"]:
    found[key] = open("/sys/fs/cgroup/" + key).read().strip()
print(json.dumps(found))
"""


@pytest.mark.docker
def test_the_moto_container_is_hardened(emulator):
    found = json.loads(docker("exec", emulator.name, "python", "-c", MOTO_PROBE))
    assert found["uid"] != 0
    assert found["write"] == {
        "/tmp": "ok", "/": "OSError", "/home/moto": "OSError", "/usr/local/lib": "OSError",
    }  # fmt: skip
    assert (found["CapEff"], found["CapPrm"], found["CapBnd"]) == (0, 0, 0)
    assert found["NoNewPrivs"] == 1
    assert found["memory.max"] == str(1024 * 1024 * 1024)
    assert found["memory.swap.max"] == "0"
    assert found["pids.max"] == "128"
    assert found["cpu.max"] == "100000 100000"
    assert found["aws_env"] == []  # no credentials, real or dummy, in the emulator


@pytest.mark.docker
def test_reset_erases_what_a_command_created(emulator):
    emulator.reset()
    assert aws(emulator, "s3api", "create-bucket", "--bucket", "docproof-reset").returncode == 0
    listed = aws(emulator, "s3api", "list-buckets", "--query", "Buckets[].Name", "--output", "json")
    assert json.loads(listed.stdout) == ["docproof-reset"]
    emulator.reset()
    listed = aws(emulator, "s3api", "list-buckets", "--query", "Buckets[].Name", "--output", "json")
    assert json.loads(listed.stdout) == []


@pytest.mark.docker
def test_request_log_says_why_moto_failed(emulator):
    result = aws(
        emulator, "ec2", "describe-fleet-history",
        "--fleet-id", "fleet-1", "--start-time", "2020-01-01T00:00:00Z",
    )  # fmt: skip
    assert result.returncode == 255
    assert "500 Internal Server Error" in result.stderr
    log = emulator.request_log()
    assert "The describe_fleet_history action has not been implemented" in log


@pytest.mark.docker
def test_stop_and_remove_leftovers_leave_nothing(docker_problem, monkeypatch):
    # Prefixes of this test's own, so that a V2 run going on elsewhere is not touched.
    monkeypatch.setattr(moto, "NAME_PREFIX", "docproof-test-moto-")
    monkeypatch.setattr(moto, "NETWORK_PREFIX", "docproof-test-emulator-")
    try:
        with pytest.raises(RuntimeError):
            with MotoServer() as stopped:
                assert existing(stopped) == sorted([stopped.name, stopped.network])
                raise RuntimeError("the body failed")
        assert existing(stopped) == []

        crashed = MotoServer()
        crashed.start()  # and never stopped, as after a kill
        removed = moto.remove_leftovers()
        assert {crashed.name, crashed.network} <= set(removed)
        assert existing(crashed) == []
    finally:
        moto.remove_leftovers()


@pytest.mark.docker
def test_a_moto_image_that_is_missing_is_a_sandbox_error(docker_problem):
    with pytest.raises(SandboxError, match="moto.Dockerfile"):
        moto.check_ready("docproof-no-such-image")
    server = MotoServer(image="docproof-no-such-image")
    with pytest.raises(SandboxError, match="docker run"):
        server.start()
    assert existing(server) == []
