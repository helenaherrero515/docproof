"""`docproof fix` end to end, with the repair session and the sandbox replaced by fakes."""

import json
import shutil
from pathlib import Path

import jsonschema
import pytest

import docproof.agent.repair
from docproof import cli, sandbox
from docproof.agent.repair import RepairResult
from docproof.sandbox import runner
from docproof.sandbox.runner import RunResult

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "tests" / "fixtures" / "botocore"
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
PAGE = """\
**To create a widget**

The following ``create-widget`` example creates a widget named bolt. ::

    aws widgets create-widget --name bolt --dry-run
"""


def command(snippet_id, code, outcome, triage=None, line=5):
    record = {
        "id": snippet_id,
        "source": {"file": "create-widget.rst", "line": line},
        "target": "awscli==1.46.3",
        "kind": "command",
        "language": "bash",
        "code": code,
        "run": {"level": "V1", "outcome": outcome, "error": "Unknown options: --name, bolt"},
    }
    if triage:
        record["triage"] = {"class": triage[0], "classify_score": None, "decide_p": None}
        if triage[1]:
            record["triage"]["rule"] = triage[1]
    return record


WRONG = command(
    "create-widget.rst#0",
    "aws widgets create-widget --name bolt --dry-run",
    "rejected_unknown_option",
    ("doc_bug", "option_not_in_model"),
)
NEEDS_FILE = command(
    "create-widget.rst#1",
    "aws widgets create-widget --cli-input-json file://w.json",
    "needs_local_file",
    ("needs_fixture", "missing_paramfile"),
)
UNSURE = command(
    "create-widget.rst#2", "aws widgets create-widget --nme x", "rejected_unknown_option"
)
MODEL_SAID_SO = command(
    "create-widget.rst#3",
    "aws widgets create-widget --nme x",
    "rejected_unknown_option",
    ("doc_bug", None),
)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A directory with a scan file, the policy and the page; the sandbox is always ready."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    shutil.copy(ROOT / "policy.yaml", tmp_path / "policy.yaml")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "create-widget.rst").write_text(PAGE, encoding="utf-8")
    records = [WRONG, NEEDS_FILE, UNSURE, MODEL_SAID_SO]
    lines = [json.dumps(record) for record in records]
    (tmp_path / "scan.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def sessions(monkeypatch):
    """Replaces the repair session. Each call is recorded; the fix is the option renamed."""
    calls = []

    async def fake_repair(record, **kwargs):
        calls.append({"record": record, **kwargs})
        fix = {
            "code": record["code"].replace("--name", "--widget-name"),
            "level": "V1",
            "evidence": kwargs["evidence"][0],
            "attempts": 1,
            "approved_by": None,
        }
        return RepairResult(record["id"], "fixed", fix, "", 1, {"total_cost_usd": 0.02})

    monkeypatch.setattr(docproof.agent.repair, "repair", fake_repair)
    return calls


def fix(*extra):
    return cli.main(["fix", "scan.jsonl", "--models", str(MODELS), "--docs", "docs", *extra])


def read(path="fixes.jsonl"):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return {record["id"]: record for record in map(json.loads, lines)}


def test_fix_repairs_only_what_triage_sent_to_repair(workspace, sessions, capsys):
    assert fix() == 0
    assert [call["record"]["id"] for call in sessions] == ["create-widget.rst#0"]
    records = read()
    assert list(records) == [WRONG["id"], NEEDS_FILE["id"], UNSURE["id"], MODEL_SAID_SO["id"]]
    for record in records.values():
        jsonschema.validate(record, SCHEMA)
    fixed = records["create-widget.rst#0"]
    assert fixed["fix"]["code"] == "aws widgets create-widget --widget-name bolt --dry-run"
    assert fixed["fix"]["level"] == "V1" and fixed["fix"]["approved_by"] is None
    assert fixed["repair"] == {
        "status": "fixed",
        "reason": "",
        "attempts": 1,
        "cost": {"total_cost_usd": 0.02},
    }
    for untouched in (NEEDS_FILE, UNSURE, MODEL_SAID_SO):
        assert records[untouched["id"]] == untouched
    printed = capsys.readouterr().out
    assert "read 4 records, 1 triaged for repair" in printed
    assert "create-widget.rst#0: fixed (verified at V1)" in printed
    assert "nothing was pushed and no PR was opened" in printed


def test_the_session_gets_the_prose_the_evidence_and_the_real_policy(workspace, sessions):
    assert fix("--model", "some-model", "--max-attempts", "2") == 0
    call = sessions[0]
    assert "creates a widget named bolt" in call["prose"]
    assert "aws widgets create-widget --name" not in call["prose"]
    assert call["evidence"][0].startswith("widgets create-widget (CreateWidget) input: ")
    assert "--widget-name widgetName" in call["evidence"][0]
    assert read()["create-widget.rst#0"]["evidence"] == call["evidence"]
    assert call["model"] == "some-model" and call["max_attempts"] == 2
    assert call["policy"].check("Bash", {"command": "ls"}).decision == "deny"
    assert call["audit"].path.resolve() == workspace / "audit" / "actions.jsonl"
    found = call["search"]("list widgets by status")
    assert found and found[0].startswith("widgets list-widgets ")


def test_the_sessions_runner_goes_through_the_sandbox(workspace, sessions, monkeypatch):
    ran = []

    def fake_run_many(argvs, config, workers, on_result):
        ran.append((argvs, config))
        return [RunResult(255, "", "Could not connect to the endpoint URL", 0.1, False)]

    monkeypatch.setattr(runner, "run_many", fake_run_many)
    assert fix("--image", "some-image") == 0
    run = sessions[0]["runner"]
    assert run("aws widgets list-widgets", "V1")["outcome"] == "accepted_by_cli"
    argvs, config = ran[0]
    assert argvs[0][:3] == ["aws", "widgets", "list-widgets"]
    assert "http://127.0.0.1:9" in argvs[0]
    assert config.image == "some-image" and config.network == "none"
    assert run("aws widgets list-widgets", "V0") == {"level": "V0", "outcome": "parses"}
    assert len(ran) == 1


def test_naming_an_id_does_not_skip_triage(workspace, sessions, capsys):
    assert fix("--id", UNSURE["id"], "--id", NEEDS_FILE["id"], "--id", MODEL_SAID_SO["id"]) == 0
    assert sessions == []
    assert "0 triaged for repair" in capsys.readouterr().out
    assert not Path("fixes.jsonl").exists()


def test_an_id_that_is_not_in_the_scan_is_an_error(workspace, sessions, capsys):
    assert fix("--id", "nowhere.rst#0") == 1
    assert "not in scan.jsonl: nowhere.rst#0" in capsys.readouterr().err


def test_a_session_that_asks_for_a_person_writes_no_fix(workspace, monkeypatch, capsys):
    async def unsure(record, **kwargs):
        return RepairResult(record["id"], "needs_human", None, "which CLI version?", 0, {})

    monkeypatch.setattr(docproof.agent.repair, "repair", unsure)
    assert fix() == 0
    record = read()["create-widget.rst#0"]
    assert "fix" not in record
    assert record["repair"]["status"] == "needs_human"
    jsonschema.validate(record, SCHEMA)
    printed = capsys.readouterr().out
    assert "needs_human (which CLI version?)" in printed
    assert "fixed 0, needs a person 1, failed 0" in printed


def test_fix_stops_without_an_api_key(workspace, sessions, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert fix() == 1
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err
    assert sessions == []


def test_fix_reads_the_api_key_from_dot_env_without_replacing_one_that_is_set(
    workspace, sessions, monkeypatch
):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    Path(".env").write_text(
        "# keys\nANTHROPIC_API_KEY='from-file'\nSIE_API_KEY=\nnot a line\n", encoding="utf-8"
    )
    import os

    assert fix() == 0
    assert os.environ["ANTHROPIC_API_KEY"] == "from-file"
    assert "SIE_API_KEY" not in os.environ
    monkeypatch.setenv("ANTHROPIC_API_KEY", "already-set")
    cli.load_env()
    assert os.environ["ANTHROPIC_API_KEY"] == "already-set"
    monkeypatch.delenv("ANTHROPIC_API_KEY")


def test_fix_stops_when_the_policy_cannot_be_loaded(workspace, sessions, capsys):
    Path("policy.yaml").write_text("allow: everything\n", encoding="utf-8")
    assert fix() == 1
    assert "policy.yaml" in capsys.readouterr().err
    assert sessions == []


def test_fix_stops_when_the_sandbox_is_not_ready(workspace, sessions, monkeypatch, capsys):
    def not_ready(config):
        raise runner.SandboxError("Docker is not running")

    monkeypatch.setattr(runner, "check_ready", not_ready)
    assert fix() == 1
    assert "Docker is not running" in capsys.readouterr().err
    assert sessions == []


def test_the_runner_never_reports_a_pass_the_sandbox_did_not_give(monkeypatch):
    def never_ran(argvs, config, workers, on_result):
        return [RunResult(None, "", "docker: daemon error", 0.0, False)]

    monkeypatch.setattr(runner, "run_many", never_ran)
    run = cli._sandbox_runner(sandbox.SandboxConfig())
    assert run("aws widgets list-widgets", "V1")["outcome"] == "sandbox_error"
