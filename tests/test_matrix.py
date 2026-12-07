"""The version matrix (FR-12): `docproof scan --also-target`, the routing in `docproof fix`
and the flag in the reports. The container runner is a fake except in the docker test."""

import json
from pathlib import Path

import jsonschema
import pytest

import docproof.agent.repair
from docproof import cli, sandbox
from docproof.report import html
from docproof.report.json_report import build_report, status_of, to_markdown
from docproof.sandbox import matrix, runner
from docproof.sandbox.runner import RunResult, SandboxConfig

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
V1, V2 = "awscli==1.46.3", "awscli==2.43.2"
ACCEPTED = 'Could not connect to the endpoint URL: "http://127.0.0.1:9/"'
# lambda/invoke.rst, Example 1, as the AWS CLI repository has it.
INVOKE = """\
aws lambda invoke \\
    --function-name my-function \\
    --cli-binary-format raw-in-base64-out \\
    --payload '{ "name": "Bob" }' \\
    response.json"""
PAGE = f"""\
**Example 1: To invoke a Lambda function synchronously**

The ``cli-binary-format`` option is required if you're using AWS CLI version 2. ::

{chr(10).join("    " + line for line in INVOKE.splitlines())}

**Example 2: To list functions**

The following example lists your functions. ::

    aws lambda list-functions

**Example 3: Old login**

The following example gets a login command. ::

    aws ecr get-login --no-include-email
"""


def fake_cli(argvs, config, workers, on_result):
    """Plays both CLIs, told apart by the image: v1 does not know `--cli-binary-format`,
    v2 no longer has `ecr get-login`, `--payload` without the option times out."""
    results = []
    for index, argv in enumerate(argvs):
        result = None
        if argv is not None:
            if config.image == cli.V2_IMAGE and "get-login" in argv:
                stderr = "aws: [ERROR]: argument operation: Found invalid choice 'get-login'"
            elif config.image != cli.V2_IMAGE and "--cli-binary-format" in argv:
                stderr = "aws: error: Unknown options: --cli-binary-format, raw-in-base64-out"
            else:
                stderr = ACCEPTED
            result = RunResult(255, "", stderr, 0.1, False)
        results.append(result)
        if on_result:
            on_result(index, result)
    return results


@pytest.fixture
def fake_sandbox(monkeypatch):
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    monkeypatch.setattr(runner, "run_many", fake_cli)


@pytest.fixture
def docs(tmp_path):
    (tmp_path / "docs" / "lambda").mkdir(parents=True)
    (tmp_path / "docs" / "lambda" / "invoke.rst").write_text(PAGE, encoding="utf-8")
    return tmp_path / "docs"


def read(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ({V1: "rejected_unknown_option", V2: "accepted_by_cli"}, [V2]),
        ({V1: "accepted_by_cli", V2: "rejected_unknown_command"}, [V1]),
        ({V1: "accepted_by_cli", V2: "exit_zero_no_network"}, []),
        ({V1: "rejected_unknown_option", V2: "rejected_unknown_option"}, []),
        # A timeout or a missing file under one version says nothing about versions.
        ({V1: "timeout", V2: "accepted_by_cli"}, []),
        ({V1: "needs_local_file", V2: "accepted_by_cli"}, []),
        ({V1: "accepted_by_cli"}, []),
    ],
)
def test_version_only_needs_a_pass_and_rejections_everywhere_else(versions, expected):
    assert matrix.version_only(versions) == expected


def test_the_matrix_reruns_what_ran_and_never_changes_run(fake_sandbox):
    records = [
        {"id": "a#0", "target": V1, "kind": "command", "language": "bash", "code": INVOKE},
        {"id": "a#1", "target": V1, "kind": "command", "language": "bash", "code": "echo hi"},
        {"id": "a#2", "target": V1, "kind": "output", "code": "{}"},
    ]
    sandbox.run_v1(records, SandboxConfig())
    before = [dict(record.get("run") or {}) for record in records]
    ran = matrix.run_matrix(records, {V2: SandboxConfig(image=cli.V2_IMAGE)})
    assert [record["id"] for record in ran] == ["a#0"]  # a#1 was skipped, a#2 is not a command
    assert records[0]["versions"] == {V1: "rejected_unknown_option", V2: "accepted_by_cli"}
    assert records[0]["version_only"] == [V2]
    assert [dict(record.get("run") or {}) for record in records] == before
    assert "versions" not in records[1] and "versions" not in records[2]


def test_scan_also_target_flags_the_v2_only_snippet(fake_sandbox, docs, tmp_path, capsys):
    out = tmp_path / "scan.jsonl"
    argv = ["scan", str(docs), "--target", V1, "--also-target", V2, "--out", str(out)]
    assert cli.main(argv + ["--no-models"]) == 0
    records = {record["id"]: record for record in read(out)}
    for record in records.values():
        jsonschema.validate(record, SCHEMA)
    invoke, listing, login = (records[f"lambda/invoke.rst#{n}"] for n in range(3))
    assert invoke["run"]["outcome"] == "rejected_unknown_option"
    assert invoke["versions"] == {V1: "rejected_unknown_option", V2: "accepted_by_cli"}
    assert invoke["version_only"] == [V2]
    assert listing["versions"] == {V1: "accepted_by_cli", V2: "accepted_by_cli"}
    assert "version_only" not in listing
    assert login["version_only"] == [V1]
    printed = capsys.readouterr().out
    assert f"ran 3 commands again at V1 under {V2}" in printed
    assert "2 valid only for some versions" in printed
    assert "1 of them fail under their own target and go to a person" in printed


def test_scan_without_also_target_writes_no_matrix(fake_sandbox, docs, tmp_path, capsys):
    out = tmp_path / "scan.jsonl"
    assert cli.main(["scan", str(docs), "--target", V1, "--out", str(out), "--no-models"]) == 0
    assert all("versions" not in record for record in read(out))
    assert "version matrix" not in capsys.readouterr().out


def test_scan_refuses_one_image_for_several_targets(fake_sandbox, docs, tmp_path, capsys):
    argv = ["scan", str(docs), "--target", V1, "--also-target", V2, "--image", "x"]
    assert cli.main(argv + ["--out", str(tmp_path / "s.jsonl"), "--no-models"]) == 1
    assert "--image names one image" in capsys.readouterr().err


def test_each_target_gets_its_own_image(monkeypatch, docs, tmp_path):
    seen = []
    monkeypatch.setattr(runner, "check_ready", lambda config: seen.append(config.image))
    monkeypatch.setattr(runner, "run_many", fake_cli)
    argv = ["scan", str(docs), "--target", V1, "--also-target", V2, "--also-target", V2]
    assert cli.main(argv + ["--out", str(tmp_path / "s.jsonl"), "--no-models"]) == 0
    assert seen == [SandboxConfig.image, cli.V2_IMAGE]


def versioned(snippet_id, outcome, only, triage=None):
    record = {
        "id": snippet_id,
        "source": {"file": "lambda/invoke.rst", "line": 5},
        "target": V1,
        "kind": "command",
        "language": "bash",
        "code": INVOKE,
        "run": {"level": "V1", "outcome": outcome, "error": ""},
        "versions": {V1: outcome, V2: "accepted_by_cli"},
        "version_only": only,
    }
    if triage:
        record["triage"] = {"class": triage, "classify_score": None, "decide_p": None,
                            "rule": "option_not_in_model"}  # fmt: skip
    return record


def test_fix_hands_a_version_only_snippet_to_a_person(tmp_path, monkeypatch, capsys):
    async def never(record, **kwargs):
        raise AssertionError(f"{record['id']} was sent to repair")

    monkeypatch.setattr(docproof.agent.repair, "repair", never)
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    records = [
        versioned("i#0", "rejected_unknown_option", [V2], triage="doc_bug"),
        versioned("i#1", "rejected_unknown_option", [V2]),
        versioned("i#2", "accepted_by_cli", [V1]),  # passes under its own target
    ]
    scan = tmp_path / "scan.jsonl"
    scan.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    out = tmp_path / "fixes.jsonl"
    assert cli.main(["fix", str(scan), "--out", str(out), "--no-models"]) == 0
    fixed = {record["id"]: record for record in read(out)}
    question = f"valid only for {V2}: which version does this page target?"
    for snippet_id in ("i#0", "i#1"):
        assert fixed[snippet_id]["repair"] == {
            "status": "needs_human", "reason": question, "attempts": 0, "cost": {}
        }  # fmt: skip
        assert "fix" not in fixed[snippet_id]
        jsonschema.validate(fixed[snippet_id], SCHEMA)
    assert "repair" not in fixed["i#2"]
    printed = capsys.readouterr().out
    assert "0 triaged for repair" in printed and f"i#0: needs_human ({question})" in printed


def test_reports_show_the_flag_per_snippet_and_in_total():
    records = [
        versioned("i#0", "rejected_unknown_option", [V2]),
        versioned("i#1", "accepted_by_cli", [V1]),
        {**versioned("i#2", "accepted_by_cli", []), "versions": {V1: "accepted_by_cli"}},
    ]
    del records[2]["version_only"]
    status = status_of(records[0])
    assert status.status == "needs_person" and V2 in status.reason
    assert status_of(records[1]).status == "passed"
    report = build_report(records, now="2026-12-07T00:00:00Z")
    entries = {entry["id"]: entry for entry in report["snippets"]}
    assert entries["i#0"]["version_only"] == [V2]
    assert entries["i#1"]["version_only"] == [V1]
    assert entries["i#2"]["version_only"] == []
    assert any(V2 in note for note in entries["i#0"]["notes"])
    assert report["totals"]["version_only"] == 2 and report["totals"]["version_matrix"] == 3
    markdown = to_markdown(report)
    assert "## Valid only for some versions" in markdown
    assert "| Valid only for some versions | 2 |" in markdown
    assert "`i#0`" in markdown.split("## Valid only for some versions")[1]
    page = html.render(report)
    assert "Valid only for some versions" in page and "which version does this page target" in page


def test_reports_without_a_matrix_say_nothing_about_versions():
    record = versioned("i#0", "accepted_by_cli", [V1])
    del record["versions"], record["version_only"]
    report = build_report([record], now="2026-12-07T00:00:00Z")
    assert "version_only" not in report["snippets"][0]
    assert "Valid only for some versions" not in to_markdown(report)
    assert "Valid only for some versions" not in html.render(report)


@pytest.mark.docker
def test_lambda_invoke_is_v2_only_under_the_real_images():
    configs = {
        V1: SandboxConfig(timeout_seconds=60),
        V2: SandboxConfig(image=cli.V2_IMAGE, timeout_seconds=60),
    }
    for config in configs.values():
        try:
            runner.check_ready(config)
        except runner.SandboxError as error:
            pytest.skip(str(error))
    record = {"id": "lambda/invoke.rst#0", "target": V1, "kind": "command",
              "language": "bash", "code": INVOKE}  # fmt: skip
    sandbox.run_v1([record], configs[V1], workers=1)
    matrix.run_matrix([record], {V2: configs[V2]}, workers=1)
    assert record["versions"] == {V1: "rejected_unknown_option", V2: "accepted_by_cli"}
    assert record["version_only"] == [V2]
    assert record["run"]["outcome"] == "rejected_unknown_option"  # the main run stands
