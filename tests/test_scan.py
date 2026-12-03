"""`docproof scan` end to end, with the container runner replaced by a fake."""

import json
from pathlib import Path

import jsonschema
import pytest

from docproof import cli, sandbox
from docproof.retrieve.sources import aws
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
    assert (
        cli.main(
            ["scan", str(SITE), "--target", "awscli==1.46.3", "--out", str(out), "--no-models"]
        )
        == 0
    )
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
    args = ["scan", str(SITE), "--target", "awscli==1.46.3", "--out", str(out), "--no-models"]
    assert cli.main(args + ["--sample-from", str(wanted)]) == 0
    assert [r["id"] for r in read(out)] == ["cli/create-widget.rst#0"]


def test_scan_fails_when_a_sampled_id_is_missing(fake_sandbox, tmp_path):
    wanted = tmp_path / "sample.jsonl"
    wanted.write_text('{"id": "nowhere.rst#0"}\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="1 sampled ids not found"):
        cli.main(["scan", str(SITE), "--target", "x", "--no-models", "--sample-from", str(wanted)])


def test_scan_stops_before_running_anything_when_the_sandbox_is_not_ready(
    monkeypatch, tmp_path, capsys
):
    def not_ready(config):
        raise runner.SandboxError("Docker is not running")

    monkeypatch.setattr(runner, "check_ready", not_ready)
    out = tmp_path / "scan.jsonl"
    assert cli.main(["scan", str(SITE), "--target", "x", "--no-models", "--out", str(out)]) == 1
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


# --- with the service models ----------------------------------------------------------------

MODELS = ROOT / "tests" / "fixtures" / "botocore"
WRONG_OPTION = r"""**To create a widget**

The following ``create-widget`` example creates a widget. ::

    aws widgets create-widget \
        --name bolt \
        --dry-run

Output::

    {
        "widgetId": "w-1234EXAMPLE",
        "name": "bolt"
    }

**To list widgets**

The following ``list-widgets`` example lists widgets. ::

    aws widgets list-widgets

Output::

    {
        "widgets": []
    }
"""
UNKNOWN_OPTIONS = "usage: aws [options] ...\n\nUnknown options: --name, bolt"


def cli_with_a_parameter_list(argvs, config, workers, on_result):
    """Plays the CLI: `--name` is not an option of create-widget."""
    results = []
    for index, argv in enumerate(argvs):
        stderr = UNKNOWN_OPTIONS if "--name" in argv else ACCEPTED
        results.append(RunResult(255, "", stderr, 0.1, False))
        if on_result:
            on_result(index, results[-1])
    return results


@pytest.fixture
def widget_docs(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "create-widget.rst").write_text(WRONG_OPTION, encoding="utf-8")
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    monkeypatch.setattr(runner, "run_many", cli_with_a_parameter_list)
    return docs


def scan_widgets(docs, out, *extra):
    args = ["scan", str(docs), "--target", "awscli==1.46.3", "--out", str(out), *extra]
    return cli.main(args)


def test_scan_with_models_settles_a_wrong_option_and_checks_the_output(
    widget_docs, tmp_path, capsys
):
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--models", str(MODELS)) == 0
    records = {record["id"]: record for record in read(out)}
    for record in records.values():
        jsonschema.validate(record, SCHEMA)
    wrong = records["create-widget.rst#0"]
    assert wrong["triage"] == {
        "class": "doc_bug",
        "classify_score": None,
        "decide_p": None,
        "rule": "option_not_in_model",
    }
    assert wrong["facts"] == {
        "output_id": "create-widget.rst#output0",
        "output_keys": ["widgetId", "name"],
    }
    assert wrong["shape"] == {"unknown_keys": ["name"]}
    right = records["create-widget.rst#1"]
    assert "triage" not in right and right["shape"] == {"unknown_keys": []}
    printed = capsys.readouterr().out
    assert "next step: 1 to repair, 0 to a person" in printed
    assert "compared with the service model: 2, 1 with keys the model does not have" in printed


def test_scan_without_models_leaves_the_wrong_option_undecided(widget_docs, tmp_path, capsys):
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models") == 0
    wrong = read(out)[0]
    assert "triage" not in wrong and "shape" not in wrong
    assert wrong["facts"]["output_id"] == "create-widget.rst#output0"
    assert "1 undecided" in capsys.readouterr().out


def test_scan_goes_on_without_models_when_they_cannot_be_exported(
    widget_docs, tmp_path, monkeypatch, capsys
):
    def no_image(image, dest):
        raise aws.ExportError("docker create failed: no such image")

    monkeypatch.setattr(aws, "export_models", no_image)
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out) == 0
    assert "triage" not in read(out)[0]
    assert "no service models, their checks are skipped" in capsys.readouterr().err


class FakeSIE:
    def classify(self, text, labels):
        return [(labels[0], 0.9)]

    def decide(self, question, text):
        return 0.95


def test_model_triage_is_asked_only_about_what_the_rules_left_undecided(
    widget_docs, tmp_path, monkeypatch
):
    import docproof.sie

    asked = []

    class Recording(FakeSIE):
        def classify(self, text, labels):
            asked.append(text)
            return super().classify(text, labels)

    monkeypatch.setattr(docproof.sie, "SIE", Recording)
    monkeypatch.setattr(cli, "load_env", lambda: None)
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models", "--model-triage") == 0
    wrong = read(out)[0]
    assert wrong["triage"] == {"class": "doc_bug", "classify_score": 0.9, "decide_p": 0.95}
    assert len(asked) == 1 and "Unknown options: --name, bolt" in asked[0]


def test_an_unavailable_model_leaves_failures_undecided(widget_docs, tmp_path, monkeypatch, capsys):
    import docproof.sie

    class Down:
        def classify(self, text, labels):
            raise docproof.sie.SIEUnavailable("SIE_API_KEY is not set")

    monkeypatch.setattr(docproof.sie, "SIE", Down)
    monkeypatch.setattr(cli, "load_env", lambda: None)
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models", "--model-triage") == 0
    assert "triage" not in read(out)[0]
    assert "model triage stopped, 1 left undecided" in capsys.readouterr().err
