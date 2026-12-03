"""`docproof scan` end to end, with the container runner replaced by a fake."""

import json
from pathlib import Path

import jsonschema
import pytest

from docproof import cli, sandbox
from docproof.sandbox import runner
from docproof.sandbox.runner import RunResult

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "tests" / "fixtures" / "ingest" / "site"
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
ACCEPTED = 'Could not connect to the endpoint URL: "http://127.0.0.1:9/"'
MISSING_FILE = (
    "Error parsing parameter '--cli-input-json': Unable to load paramfile file://widget.json: "
    "[Errno 2] No such file or directory: 'widget.json'"
)


def fake_run_many(argvs, config, workers, on_result):
    """Plays the CLI: commands that name a local file fail, the rest are accepted."""
    results = []
    for index, argv in enumerate(argvs):
        result = None
        if argv is not None:
            stderr = MISSING_FILE if any("file://" in arg for arg in argv) else ACCEPTED
            result = RunResult(255, "", stderr, 0.1, False)
        results.append(result)
        if on_result:
            on_result(index, result)
    return results


@pytest.fixture
def fake_sandbox(monkeypatch):
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    monkeypatch.setattr(runner, "run_many", fake_run_many)


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_scan_writes_schema_valid_records_and_triages_failures(fake_sandbox, tmp_path, capsys):
    out = tmp_path / "scan.jsonl"
    assert cli.main(["scan", str(SITE), "--target", "awscli==1.46.3", "--out", str(out)]) == 0
    records = read(out)
    for record in records:
        jsonschema.validate(record, SCHEMA)
    commands = [r for r in records if r["kind"] == "command"]
    assert commands and all(r["target"] == "awscli==1.46.3" for r in records)
    assert all("run" not in r for r in records if r["kind"] != "command")

    needs_file = [r for r in commands if r["run"]["outcome"] == "needs_local_file"]
    assert needs_file and all(r["triage"]["class"] == "needs_fixture" for r in needs_file)
    passed = [r for r in commands if r["run"]["outcome"] == "accepted_by_cli"]
    assert passed and all("triage" not in r for r in passed)
    assert "needs_fixture" in capsys.readouterr().out


def test_scan_runs_only_the_sampled_commands(fake_sandbox, tmp_path):
    wanted = tmp_path / "sample.jsonl"
    wanted.write_text('{"file": "cli/create-widget.rst", "idx": 0}\n', encoding="utf-8")
    out = tmp_path / "scan.jsonl"
    args = ["scan", str(SITE), "--target", "awscli==1.46.3", "--out", str(out)]
    assert cli.main(args + ["--sample-from", str(wanted)]) == 0
    assert [r["id"] for r in read(out)] == ["cli/create-widget.rst#0"]


def test_scan_fails_when_a_sampled_id_is_missing(fake_sandbox, tmp_path):
    wanted = tmp_path / "sample.jsonl"
    wanted.write_text('{"id": "nowhere.rst#0"}\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="1 sampled ids not found"):
        cli.main(["scan", str(SITE), "--target", "x", "--sample-from", str(wanted)])


def test_scan_stops_before_running_anything_when_the_sandbox_is_not_ready(
    monkeypatch, tmp_path, capsys
):
    def not_ready(config):
        raise runner.SandboxError("Docker is not running")

    monkeypatch.setattr(runner, "check_ready", not_ready)
    out = tmp_path / "scan.jsonl"
    assert cli.main(["scan", str(SITE), "--target", "x", "--out", str(out)]) == 1
    assert "Docker is not running" in capsys.readouterr().err
    assert not out.exists()


def test_a_run_that_never_started_is_a_sandbox_error_not_a_doc_result(monkeypatch):
    def never_ran(argvs, config, workers, on_result):
        return [RunResult(None, "", "docker: daemon error", 0.0, False) for _ in argvs]

    monkeypatch.setattr(runner, "run_many", never_ran)
    record = {"kind": "command", "language": "bash", "code": "aws s3 ls"}
    sandbox.run_v1([record])
    assert record["run"]["outcome"] == "sandbox_error"


def test_a_windows_block_is_skipped_not_run_through_bash(monkeypatch):
    monkeypatch.setattr(runner, "run_many", fake_run_many)
    record = {"kind": "command", "language": "cmd", "code": "aws ec2 create-ipam ^\n  --x y"}
    sandbox.run_v1([record])
    assert record["run"]["outcome"] == "skipped_windows_shell"
