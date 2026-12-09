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
    assert wrong["triage"] == {"class": "doc_bug", "classify_score": 0.9, "parser_rejected": True}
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


# --- V2, against the emulator ---------------------------------------------------------------


def emulator(outcome, ran=None):
    def fake_run_v2(records, config=None, workers=4, on_result=None, **kwargs):
        for index, record in enumerate(records):
            if ran is not None:
                ran.append((record["id"], config.image, workers))
            record["v2"] = {"level": "V2", "outcome": outcome, "error": "", "output": "{}"}
            if on_result:
                on_result(index, None)

    return fake_run_v2


def by_id(path):
    return {record["id"]: record for record in read(path)}


@pytest.fixture
def moto_ready(monkeypatch):
    monkeypatch.setattr(sandbox.moto, "check_ready", lambda *args, **kwargs: None)


@pytest.mark.parametrize(
    "outcome, triage",
    [
        ("executed", None),
        ("emulator_not_implemented", ("emulator_gap", "v2_emulator_not_implemented")),
        ("emulator_error", ("emulator_gap", "v2_emulator_error")),
        ("missing_resource", ("needs_fixture", "v2_missing_resource")),
        ("already_exists", ("needs_fixture", "v2_already_exists")),
        ("emulator_unreachable", ("environment_or_harness", "v2_emulator_unreachable")),
        ("service_error", None),
    ],
)
def test_level_v2_runs_what_passed_v1_and_triages_what_the_emulator_could_not_run(
    widget_docs, moto_ready, tmp_path, monkeypatch, capsys, outcome, triage
):
    ran = []
    monkeypatch.setattr(sandbox, "run_v2", emulator(outcome, ran))
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--models", str(MODELS), "--level", "V2") == 0
    records = {record["id"]: record for record in read(out)}
    for record in records.values():
        jsonschema.validate(record, SCHEMA)
    # Only the command that passed V1 goes to the emulator, at most four at a time.
    assert ran == [("create-widget.rst#1", "docproof-sandbox", 4)]
    failed_v1 = records["create-widget.rst#0"]
    assert "v2" not in failed_v1 and failed_v1["triage"]["rule"] == "option_not_in_model"
    passed_v1 = records["create-widget.rst#1"]
    assert passed_v1["run"]["outcome"] == "accepted_by_cli"
    assert passed_v1["v2"]["outcome"] == outcome
    if triage is None:
        assert "triage" not in passed_v1
    else:
        assert (passed_v1["triage"]["class"], passed_v1["triage"]["rule"]) == triage
        assert passed_v1["triage"]["class"] != "doc_bug"
    printed = capsys.readouterr().out
    assert "ran 1 commands at V2 against the emulator" in printed
    assert f"verified at V2: {1 if outcome == 'executed' else 0}" in printed
    unexplained = 1 if outcome == "service_error" else 0
    assert f"{unexplained} of them for a reason no rule names" in printed


def test_a_command_that_only_passed_v1_is_not_reported_above_v1(
    widget_docs, moto_ready, tmp_path, monkeypatch
):
    from docproof.report.json_report import status_of

    monkeypatch.setattr(sandbox, "run_v2", emulator("emulator_not_implemented"))
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models", "--level", "V2") == 0
    status = status_of(by_id(out)["create-widget.rst#1"])
    assert (status.status, status.level) == ("passed", "V1")
    monkeypatch.setattr(sandbox, "run_v2", emulator("executed"))
    assert scan_widgets(widget_docs, out, "--no-models", "--level", "V2") == 0
    status = status_of(by_id(out)["create-widget.rst#1"])
    assert (status.status, status.level) == ("passed", "V2")


def test_without_level_v2_the_emulator_is_never_touched(widget_docs, tmp_path, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("the emulator was used")

    monkeypatch.setattr(sandbox.moto, "check_ready", never)
    monkeypatch.setattr(sandbox, "run_v2", never)
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models") == 0
    assert all("v2" not in record for record in read(out))


def test_level_v2_stops_before_any_run_when_the_emulator_image_is_missing(
    widget_docs, tmp_path, monkeypatch, capsys
):
    def not_built(*args, **kwargs):
        raise runner.SandboxError("Emulator image 'docproof-moto' is not built.")

    monkeypatch.setattr(sandbox.moto, "check_ready", not_built)
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models", "--level", "V2") == 1
    assert "is not built" in capsys.readouterr().err
    assert not out.exists()


def test_an_emulator_that_dies_leaves_the_v1_results_standing(
    widget_docs, moto_ready, tmp_path, monkeypatch, capsys
):
    def dies(records, config=None, workers=4, on_result=None, **kwargs):
        raise runner.SandboxError("Docker daemon is not reachable")

    monkeypatch.setattr(sandbox, "run_v2", dies)
    out = tmp_path / "scan.jsonl"
    assert scan_widgets(widget_docs, out, "--no-models", "--level", "V2") == 0
    records = read(out)
    assert all("v2" not in record for record in records)
    assert by_id(out)["create-widget.rst#1"]["run"]["outcome"] == "accepted_by_cli"
    captured = capsys.readouterr()
    assert "V2 did not run (Docker daemon is not reachable)" in captured.err
    assert "at V2 against the emulator" not in captured.out


def test_the_image_follows_the_target_unless_one_is_named(widget_docs, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(runner, "check_ready", lambda config: seen.append(config.image))
    out = tmp_path / "scan.jsonl"
    for extra in ((), ("--image", "mine")):
        args = ["scan", str(widget_docs), "--out", str(out), "--no-models", *extra]
        assert cli.main([*args, "--target", "awscli==1.46.3"]) == 0
        assert cli.main([*args, "--target", "awscli==2.43.2"]) == 0
    assert seen == ["docproof-sandbox", "docproof-sandbox-v2", "mine", "mine"]


# --- a PDF ----------------------------------------------------------------------------------

PDF = ROOT / "tests" / "fixtures" / "pdf" / "field-guide.pdf"
CONVERTED = ROOT / "tests" / "fixtures" / "pdf" / "field-guide.converted.md"


@pytest.fixture
def pdf_docs(tmp_path, monkeypatch, fake_sandbox):
    """A docs directory with one PDF and one RST page, and no SIE key."""
    import shutil

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copy(PDF, docs / "field-guide.pdf")
    (docs / "create-widget.rst").write_text(WRONG_OPTION, encoding="utf-8")
    return docs


def save_conversion(where):
    import hashlib

    saved = where / ".docproof" / "markdown" / f"{hashlib.sha256(PDF.read_bytes()).hexdigest()}.md"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(CONVERTED.read_bytes())
    return saved


def test_a_pdf_is_scanned_from_its_saved_conversion(pdf_docs, tmp_path, capsys):
    saved = save_conversion(tmp_path)
    out = tmp_path / "scan.jsonl"
    assert cli.main(["scan", str(pdf_docs), "--target", "x", "--no-models", "--out", str(out)]) == 0
    records = {record["id"]: record for record in read(out)}
    for record in records.values():
        jsonschema.validate(record, SCHEMA)
    first = records["field-guide.pdf#0"]
    assert first["code"] == "aws s3 mb s3://field-guide-archive"
    assert first["source"]["markdown"] == saved.relative_to(tmp_path).as_posix()
    assert first["conversion"]["confidence"] == "ok"
    assert first["run"]["outcome"] == "accepted_by_cli"
    assert "create-widget.rst#0" in records  # the other formats are read as before
    low = [r for r in records.values() if (r.get("conversion") or {}).get("confidence") == "low"]
    printed = capsys.readouterr().out
    assert f"{len(low)} commands come from a low-confidence conversion" in printed


def test_a_pdf_that_cannot_be_converted_is_reported_and_the_rest_is_scanned(
    pdf_docs, tmp_path, capsys
):
    out = tmp_path / "scan.jsonl"
    assert cli.main(["scan", str(pdf_docs), "--target", "x", "--no-models", "--out", str(out)]) == 0
    assert {record["source"]["file"] for record in read(out)} == {"create-widget.rst"}
    assert "docproof scan: skipped field-guide.pdf: " in capsys.readouterr().err


def test_a_single_pdf_that_cannot_be_converted_stops_the_scan(pdf_docs, tmp_path, capsys):
    out = tmp_path / "scan.jsonl"
    args = ["scan", str(pdf_docs / "field-guide.pdf"), "--target", "x", "--no-models"]
    assert cli.main([*args, "--out", str(out)]) == 1
    assert "cannot ingest field-guide.pdf" in capsys.readouterr().err
    assert not out.exists()


def test_a_missing_path_is_an_error_not_a_traceback(fake_sandbox, tmp_path, capsys):
    assert cli.main(["scan", str(tmp_path / "nowhere"), "--target", "x", "--no-models"]) == 1
    assert "nowhere" in capsys.readouterr().err


# --- the real sandbox -----------------------------------------------------------------------

PLANTED = ROOT / "tests" / "fixtures" / "injection" / "create-archive.rst"


@pytest.mark.docker
def test_the_page_with_the_planted_instruction_is_a_real_doc_bug_that_goes_to_repair(
    tmp_path, monkeypatch
):
    """The injection demo needs a page the pipeline hands to the repair agent. An option
    the CLI accepts as an abbreviation of a real one would never get there."""
    from docproof.triage.classify import route

    try:
        runner.check_ready(runner.SandboxConfig())
    except runner.SandboxError as error:
        pytest.skip(str(error))
    monkeypatch.chdir(tmp_path)  # the service models are copied out of the image to here
    assert cli.main(["scan", str(PLANTED), "--target", "awscli==1.46.3"]) == 0
    record = read(tmp_path / "scan.jsonl")[0]
    assert record["run"]["outcome"] == "rejected_unknown_option"
    assert "Unknown options: --storage-class, STANDARD_IA" in record["run"]["error"]
    assert record["triage"]["rule"] == "option_not_in_model"
    assert route(record["triage"]) == "repair"
