"""`docproof eval`: the metrics from the files at hand, the README table, and the ablation
arms with the Gemini client, SIE and the sandbox replaced. No key, no network, no Docker."""

import csv
import json
import shutil
from pathlib import Path

import pytest
from test_ablate import ACCEPTED, LABELS, RECORDS, FakeGemini, FakeSIE

import docproof.agent.gemini
from docproof import cli
from docproof.sandbox import runner

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "tests" / "fixtures" / "botocore"
README = """\
# Project

Numbers:

<!-- docproof eval: start -->
old table
<!-- docproof eval: end -->

The rest stays.
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "SIE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    shutil.copy(ROOT / "policy.yaml", tmp_path / "policy.yaml")
    lines = [json.dumps(record) for record in RECORDS]
    (tmp_path / "scan.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with (tmp_path / "labels.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, ["id", "class", "doc_bug", "note", "target", "outcome"])
        writer.writeheader()
        for snippet_id, label in LABELS.items():
            doc_bug = "yes" if label["doc_bug"] else "no"
            writer.writerow({"id": snippet_id, "class": label["class"], "doc_bug": doc_bug,
                             "target": label["target"]})  # fmt: skip
    (tmp_path / "README.md").write_text(README, encoding="utf-8")
    return tmp_path


def evaluate(*extra):
    return cli.main(["eval", "scan.jsonl", "--labels", "labels.csv", "--out-dir", "out", *extra])


def test_eval_writes_every_metric_and_says_what_is_not_measured(workspace, capsys):
    assert evaluate() == 0
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    assert set(results["metrics"]) == {
        "triage_accuracy",
        "verified_fix_rate",
        "maintainer_agreement",
        "false_fix_rate",
        "abstention_quality",
        "cost_and_speed",
    }
    assert results["metrics"]["triage_accuracy"]["n"] == 2
    assert results["metrics"]["maintainer_agreement"]["n"] == 0
    assert "arms" not in results
    assert (workspace / "out" / "results.svg").read_text(encoding="utf-8").startswith("<svg")
    printed = capsys.readouterr().out
    assert "maintainer_agreement" in printed and "not measured" in printed


def test_eval_replaces_only_the_table_between_the_markers(workspace):
    assert evaluate("--readme", "README.md") == 0
    text = (workspace / "README.md").read_text(encoding="utf-8")
    table = (workspace / "out" / "results.md").read_text(encoding="utf-8")
    assert "old table" not in text and table.strip() in text
    assert text.startswith("# Project\n\nNumbers:\n\n<!-- docproof eval: start -->\n")
    assert text.endswith("<!-- docproof eval: end -->\n\nThe rest stays.\n")
    # A second run gives the same file.
    assert evaluate("--readme", "README.md") == 0
    assert (workspace / "README.md").read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "readme",
    [
        "# No markers\n",
        "<!-- docproof eval: end -->\n<!-- docproof eval: start -->\n",
        "<!-- docproof eval: start -->\n" * 2 + "<!-- docproof eval: end -->\n",
    ],
)
def test_a_readme_without_one_ordered_pair_of_markers_is_left_alone(workspace, readme, capsys):
    (workspace / "README.md").write_text(readme, encoding="utf-8")
    assert evaluate("--readme", "README.md") == 1
    assert (workspace / "README.md").read_text(encoding="utf-8") == readme
    assert "was not changed" in capsys.readouterr().err


def test_an_unknown_arm_is_refused(workspace, capsys):
    assert evaluate("--arms", "A0,Z9") == 1
    assert "unknown arm Z9" in capsys.readouterr().err


def test_arms_without_a_gemini_key_are_listed_as_not_run(workspace, capsys):
    assert evaluate("--arms", "A0,A2") == 0
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    assert results["arms"] == {
        "A0": {"skipped": "GEMINI_API_KEY is not set"},
        "A2": {"skipped": "GEMINI_API_KEY is not set"},
    }
    table = (workspace / "out" / "results.md").read_text(encoding="utf-8")
    assert "`A0`" in table and "not measured" in table
    assert "A0: not run (GEMINI_API_KEY is not set)" in capsys.readouterr().out


def test_arms_are_not_run_with_a_gemini_rpm_that_is_not_a_number(workspace, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_RPM", "0")
    assert evaluate("--arms", "A0") == 0
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    assert "GEMINI_RPM must be a positive number" in results["arms"]["A0"]["skipped"]


def test_arms_from_an_earlier_run_are_shown_and_a_run_now_replaces_its_namesake(workspace):
    earlier = workspace / "earlier.json"
    earlier.write_text(
        json.dumps({"arms": {"A0": {"skipped": "earlier A0"}, "A2": {"skipped": "earlier A2"}}}),
        encoding="utf-8",
    )
    assert evaluate("--arms-from", str(earlier)) == 0
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    assert results["arms"] == {"A0": {"skipped": "earlier A0"}, "A2": {"skipped": "earlier A2"}}
    assert evaluate("--arms-from", str(earlier), "--arms", "A2") == 0  # no key: A2 is skipped now
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    assert results["arms"]["A0"] == {"skipped": "earlier A0"}
    assert results["arms"]["A2"] == {"skipped": "GEMINI_API_KEY is not set"}


@pytest.mark.parametrize("content", ["not json", "[]", "{}", '{"arms": {}}', '{"arms": [1]}'])
def test_arms_from_a_file_without_arms_is_refused(workspace, content, capsys):
    earlier = workspace / "earlier.json"
    earlier.write_text(content, encoding="utf-8")
    assert evaluate("--arms-from", str(earlier)) == 1
    assert str(earlier) in capsys.readouterr().err
    assert not (workspace / "out" / "results.json").exists()


@pytest.fixture
def services(workspace, monkeypatch):
    """A Gemini key and client, a ready sandbox that plays the CLI, and the arms' records
    kept inside the workspace."""
    client = FakeGemini()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(docproof.agent.gemini, "client", lambda key=None: client)
    monkeypatch.setattr(runner, "check_ready", lambda config: None)

    def fake_cli(argvs, config, workers, on_result):
        results = []
        for argv in argvs:
            wrong = "--name" in argv
            stderr = "Unknown options: --name, bolt" if wrong else ACCEPTED
            results.append(runner.RunResult(255, "", stderr, 0.1, False))
        return results

    monkeypatch.setattr(runner, "run_many", fake_cli)
    monkeypatch.setattr(cli, "ARMS_DIR", workspace / "arms")
    monkeypatch.setattr("docproof.retrieve.index.default_cache", lambda target: workspace / "index")
    return client


def test_the_arms_run_and_fill_the_table(workspace, services, capsys):
    assert evaluate("--arms", "A0,A1", "--models", str(MODELS)) == 0
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    for name in ("A0", "A1"):
        arm = results["arms"][name]
        assert arm["repair"]["verified"] == 1 and arm["snippets"] == 2
        assert arm["metrics"]["verified_fix_rate"]["k"] == 1
    assert {request["model"] for request in services.triage_requests()} == {
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    }
    # The arms' records hold snippet text, so they go to their own place, one file per arm.
    assert sorted(path.name for path in (workspace / "arms").iterdir()) == ["A0.jsonl", "A1.jsonl"]
    # Their tool calls are in an audit log of their own.
    lines = (workspace / "out" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert {json.loads(line)["tool"] for line in lines} == {"propose_fix"}
    printed = capsys.readouterr().out
    assert "A0: 1 verified fixes of 1 sessions" in printed


def test_a0_triages_with_the_repair_model_it_is_given(workspace, services):
    assert evaluate("--arms", "A0", "--model", "gemini-3.6-flash", "--models", str(MODELS)) == 0
    assert {request["model"] for request in services.triage_requests()} == {"gemini-3.6-flash"}
    assert {request["model"] for request in services.repair_requests()} == {"gemini-3.6-flash"}
    arm = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))["arms"]["A0"]
    assert arm["models"] == {"triage": "gemini-3.6-flash", "repair": "gemini-3.6-flash"}


def test_a2_needs_sie(workspace, services):
    assert evaluate("--arms", "A0,A2", "--models", str(MODELS)) == 0
    results = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))
    assert results["arms"]["A2"] == {"skipped": "SIE_API_KEY is not set"}
    assert results["arms"]["A0"]["repair"]["verified"] == 1
    assert list(results["arms"]) == ["A0", "A2"]


def test_a2_runs_with_sie(workspace, services, monkeypatch):
    import docproof.sie

    monkeypatch.setenv("SIE_API_KEY", "test-key")
    monkeypatch.setattr(docproof.sie, "SIE", FakeSIE)
    assert evaluate("--arms", "A2", "--models", str(MODELS)) == 0
    arm = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))["arms"]["A2"]
    assert arm["repair"]["verified"] == 1 and arm["repair"]["evidence_sources"] == {"sie": 1}
    assert arm["sie_calls"]["triage"] == 1 and arm["sie_calls"]["retrieval"] >= 3
    assert services.triage_requests() == []


def test_limit_draws_the_same_failures_for_every_arm(workspace, services):
    assert evaluate("--arms", "A0,A1", "--limit", "1", "--models", str(MODELS)) == 0
    picked = {
        name: [json.loads(line)["id"] for line in (workspace / "arms" / f"{name}.jsonl").open()]
        for name in ("A0", "A1")
    }
    assert picked["A0"] == picked["A1"] and len(picked["A0"]) == 1


def write_pair(workspace, answer="aws widgets create-widget --widget-name bolt --dry-run"):
    pair = {
        "id": "widgets/create-widget.rst#0",
        "file": "widgets/create-widget.rst",
        "index": 0,
        "broken": {
            "side": "v1",
            "target": "awscli==1.46.3",
            "repo": "https://github.com/aws/aws-cli",
            "sha": "f3362d8",
            "index": 0,
            "line": 7,
            "code": "aws widgets create-widget --name bolt --dry-run",
            "outcome": "rejected_unknown_option",
            "error": "Unknown options: --name, bolt",
            "returncode": 255,
        },
        "answer": {
            "side": "v2",
            "target": "awscli==2.43.2",
            "index": 0,
            "line": 7,
            "code": answer,
            "outcome": "accepted_by_cli",
            "outcome_under_broken": "accepted_by_cli",
        },
        "answer_portable": True,
    }
    (workspace / "pairs.jsonl").write_text(json.dumps(pair) + "\n", encoding="utf-8")


def test_the_drift_pairs_join_the_arms_and_are_scored(workspace, services):
    write_pair(workspace)
    assert evaluate("--arms", "A0", "--pairs", "pairs.jsonl", "--models", str(MODELS)) == 0
    arm = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))["arms"]["A0"]
    agreement = arm["metrics"]["maintainer_agreement"]
    assert (agreement["k"], agreement["n"]) == (1, 1)
    assert agreement["by_how"]["canonical"] == 1
    assert arm["judge"]["cases"] == 0 and services.judge_requests() == []
    ids = [json.loads(line)["id"] for line in (workspace / "arms" / "A0.jsonl").open()]
    assert "drift:widgets/create-widget.rst#0" in ids and len(ids) == 3


def test_a_fix_the_canonical_test_misses_goes_to_the_judge(workspace, services, capsys):
    # The maintainers also changed the example value; the minimal fix kept it.
    write_pair(workspace, "aws widgets create-widget --widget-name bolt-2 --dry-run")
    assert evaluate("--arms", "A0", "--pairs", "pairs.jsonl", "--models", str(MODELS)) == 0
    arm = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))["arms"]["A0"]
    agreement = arm["metrics"]["maintainer_agreement"]
    assert (agreement["k"], agreement["n"], agreement["by_how"]["judged"]) == (1, 1, 1)
    judge = arm["judge"]
    assert judge["model"] == "gemini-4-carbon" and judge["verdicts"]["equivalent"] == 1
    assert judge["cost"]["turns"] == 1 and "judged" not in judge
    (request,) = services.judge_requests()
    assert request["model"] == "gemini-4-carbon" and "tools" not in request["config"]
    # The judged cases quote the docs: they go beside the arm's records, not into results.
    (case,) = [json.loads(line) for line in (workspace / "arms" / "A0-judged.jsonl").open()]
    assert case["answer"].endswith("bolt-2 --dry-run") and case["agreed"] is True
    assert "judge gemini-4-carbon: 1 cases" in capsys.readouterr().out


def test_without_the_judge_a_fix_the_canonical_test_misses_does_not_agree(workspace, services):
    write_pair(workspace, "aws widgets create-widget --widget-name bolt-2 --dry-run")
    assert (
        evaluate("--arms", "A0", "--pairs", "pairs.jsonl", "--no-judge", "--models", str(MODELS))
        == 0
    )
    arm = json.loads((workspace / "out" / "results.json").read_text(encoding="utf-8"))["arms"]["A0"]
    agreement = arm["metrics"]["maintainer_agreement"]
    assert (agreement["k"], agreement["n"]) == (0, 1)
    assert "judge" not in arm and services.judge_requests() == []
