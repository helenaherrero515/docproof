"""FR-13: retired Claude model ids in Python snippets, with the replacement proposed."""

import json
from datetime import date
from pathlib import Path

import jsonschema
import pytest

from docproof import cli
from docproof.report import json_report
from docproof.retrieve.sources import anthropic_models
from docproof.sandbox import runner
from docproof.triage import classify as model_triage
from docproof.triage import model_ids

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "tests" / "fixtures" / "claude_models"
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
TODAY = date(2026, 12, 7)
PINNED = anthropic_models.make_lookup(None, TODAY)


def ids(code: str) -> list[str]:
    return [hit["id"] for hit in model_ids.find(code)]


# Extraction


def test_finds_the_model_of_a_client_call_with_its_line():
    code = (
        "import anthropic\n"
        "client = anthropic.Anthropic()\n"
        "client.messages.create(\n"
        '    model="claude-3-opus-20240229",\n'
        "    max_tokens=10,\n"
        ")\n"
    )
    assert model_ids.find(code) == [{"id": "claude-3-opus-20240229", "line": 4}]


def test_an_id_in_a_comment_a_string_or_a_docstring_is_not_a_model_argument():
    code = (
        '"""Uses claude-3-opus-20240229."""\n'
        "import anthropic\n"
        "client = anthropic.Anthropic()\n"
        "# model='claude-2.1' was the old default\n"
        'print("claude-3-haiku-20240307")\n'
        'client.messages.create(model="claude-opus-5-5", max_tokens=10, messages=[])\n'
    )
    assert ids(code) == ["claude-opus-5-5"]


def test_another_librarys_call_is_not_checked():
    code = (
        "import litellm\n"
        "import openai\n"
        "from anthropic import AnthropicBedrock\n"
        'litellm.completion(model="claude-3-opus-20240229", messages=[])\n'
        "other = openai.OpenAI()\n"
        'other.chat.completions.create(model="claude-2.1", messages=[])\n'
        'other.messages.create(model="claude-2.0")\n'
        "bedrock = AnthropicBedrock()\n"
        'bedrock.messages.create(model="claude-3-haiku-20240307", max_tokens=1, messages=[])\n'
    )
    assert ids(code) == []


def test_imported_client_class_async_client_constant_and_with_block():
    code = (
        "from anthropic import AsyncAnthropic as Claude\n"
        'MODEL = "claude-3-5-haiku-20241022"\n'
        "async def main():\n"
        "    async with Claude() as client:\n"
        "        await client.messages.create(model=MODEL, max_tokens=1, messages=[])\n"
    )
    assert model_ids.find(code) == [{"id": "claude-3-5-haiku-20241022", "line": 2}]


def test_a_chained_constructor_and_a_fragment_without_imports():
    chained = 'import anthropic\nanthropic.Anthropic().messages.create(model="claude-2.1")\n'
    fragment = 'message = client.messages.create(model="claude-sonnet-4-20250514", max_tokens=1)\n'
    assert ids(chained) == ["claude-2.1"]
    assert ids(fragment) == ["claude-sonnet-4-20250514"]


def test_code_that_does_not_parse_and_non_claude_ids_give_nothing():
    assert ids('client.messages.create(model="claude-2.1"\n') == []
    assert ids('client.messages.create(model="gpt-4o")\n') == []
    assert ids('client.messages.create(model="claude-3-5-sonnet@20240620")\n') == []


# Status and replacement


@pytest.mark.parametrize(
    ("model_id", "status", "replacement"),
    [
        ("claude-3-opus-20240229", "retired", "claude-opus-5-5"),
        ("claude-3-5-sonnet-latest", "retired", "claude-sonnet-5-5"),
        ("claude-3-haiku-20240307", "retired", "claude-haiku-5-5"),
        ("claude-2.1", "retired", "claude-opus-5-5"),
        ("claude-opus-4-1", "retired", "claude-opus-5-5"),
        ("claude-sonnet-4-5", "retired", "claude-sonnet-5-5"),  # retired 2026-11-30
        ("claude-mythos-preview", "deprecated", "claude-mythos-5-2"),
        ("claude-opus-5-5", "active", None),
        ("claude-haiku-4-5-20251001", "active", None),
        ("claude-made-up-9", "unknown", None),
    ],
)
def test_pinned_status_and_replacement(model_id, status, replacement):
    found = PINNED(model_id)
    assert (found["status"], found["replacement"], found["source"]) == (
        status,
        replacement,
        "pinned",
    )


def test_a_deprecated_id_is_retired_only_after_its_date():
    before = anthropic_models.pinned_status("claude-sonnet-4-5", date(2026, 11, 29))
    assert before["status"] == "deprecated"
    assert before["replacement"] == "claude-sonnet-5-5"


def test_the_live_list_decides_what_is_active():
    live = frozenset({"claude-opus-5-5", "claude-sonnet-4-5-20250929", "claude-3-opus-20240229"})
    lookup = anthropic_models.make_lookup(live, TODAY)
    # Listed by the API: active, whatever the pinned table says.
    assert lookup("claude-3-opus-20240229")["status"] == "active"
    # The alias of a listed dated snapshot is active too.
    assert lookup("claude-sonnet-4-5")["status"] == "active"
    # Not listed and in the retired table: retired, with the table's replacement.
    assert lookup("claude-2.1") == {
        "status": "retired",
        "replacement": "claude-opus-5-5",
        "source": "models_api",
    }
    # Not listed and not in the table: unknown, never flagged.
    assert lookup("claude-made-up-9")["status"] == "unknown"


def test_without_a_key_the_models_api_is_not_called(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("the Models API was called without a key")

    monkeypatch.setattr(anthropic_models, "list_live", no_network)
    lookup, source = anthropic_models.from_env(TODAY)
    assert source == "pinned"
    assert lookup("claude-3-opus-20240229")["status"] == "retired"


def test_an_unreadable_models_api_falls_back_to_the_pinned_table(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-key")

    def down(key, timeout=10.0):
        raise OSError("the Models API answered HTTP 401")

    monkeypatch.setattr(anthropic_models, "list_live", down)
    lookup, source = anthropic_models.from_env(TODAY)
    assert source == "pinned"
    assert lookup("claude-2.1")["status"] == "retired"
    assert "sk-ant-test-not-a-key" not in capsys.readouterr().err


# The check on a record


def record(code: str, language: str = "python") -> dict:
    return {"id": "page.md#0", "kind": "command", "language": language, "code": code}


def test_check_and_classify_a_retired_id():
    code = 'client.messages.create(model="claude-3-opus-20240229", max_tokens=1)\n'
    found = model_ids.check(record(code), PINNED)
    assert found == [
        {
            "id": "claude-3-opus-20240229",
            "line": 1,
            "status": "retired",
            "replacement": "claude-opus-5-5",
            "source": "pinned",
        }
    ]
    triage = model_ids.classify(found)
    assert triage == {
        "class": "doc_bug",
        "classify_score": None,
        "decide_p": None,
        "rule": "retired_model_id",
    }
    assert model_triage.route(triage) == "repair"


def test_an_active_or_deprecated_id_is_not_a_doc_bug():
    code = (
        'client.messages.create(model="claude-mythos-preview")\n'
        'client.messages.create(model="claude-opus-5-5")\n'
    )
    found = model_ids.check(record(code), PINNED)
    assert [entry["status"] for entry in found] == ["deprecated", "active"]
    assert model_ids.classify(found) is None


def test_a_broken_lookup_decides_nothing_and_bash_is_not_checked():
    def broken(model_id):
        raise RuntimeError("down")

    code = 'client.messages.create(model="claude-2.1")\n'
    found = model_ids.check(record(code), broken)
    assert found[0]["status"] == "unknown" and found[0]["replacement"] is None
    assert model_ids.classify(found) is None
    assert model_ids.check(record(code, "bash"), PINNED) == []


# docproof scan and the report


def no_commands_run(argvs, config, workers, on_result):
    results = [None for _ in argvs]  # every Python block is skipped before a run
    for index, result in enumerate(results):
        if on_result:
            on_result(index, result)
    return results


@pytest.fixture
def scanned(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    monkeypatch.setattr(runner, "run_many", no_commands_run)
    out = tmp_path / "scan.jsonl"
    argv = ["scan", str(DOCS), "--target", "awscli==1.46.3", "--out", str(out), "--no-models"]
    assert cli.main(argv) == 0
    records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    return records, capsys.readouterr().out


def test_scan_flags_the_retired_id_and_proposes_its_replacement(scanned):
    records, printed = scanned
    for each in records:
        jsonschema.validate(each, SCHEMA)
    python = [r for r in records if r.get("language") == "python"]
    assert len(python) == 3
    retired, current, router = python

    assert retired["run"]["outcome"] == "skipped_not_aws"  # only parsed, never ran
    assert retired["facts"]["model_ids"] == [
        {
            "id": "claude-3-opus-20240229",
            "line": 7,
            "status": "retired",
            "replacement": "claude-opus-5-5",
            "source": "pinned",
        }
    ]
    assert retired["triage"]["class"] == "doc_bug"
    assert retired["triage"]["rule"] == "retired_model_id"
    assert "fix" not in retired  # a proposal, never a verified fix

    assert current["facts"]["model_ids"][0]["status"] == "active"
    assert "triage" not in current
    assert "model_ids" not in (router.get("facts") or {})
    assert "triage" not in router
    assert "1 retired, 1 snippets triaged doc_bug (retired_model_id)" in printed


def test_the_report_shows_the_flag_and_the_proposal(scanned):
    records, _ = scanned
    report = json_report.build_report(records, now="2026-12-07T00:00:00Z")
    flagged = [entry for entry in report["snippets"] if entry["rule"] == "retired_model_id"]
    assert len(flagged) == 1
    entry = flagged[0]
    assert entry["status"] == "doc_bug"
    assert entry["level"] is None and "fix" not in entry
    assert "claude-3-opus-20240229" in entry["reason"]
    assert "proposed claude-opus-5-5, not verified" in entry["reason"]
    assert entry["model_ids"][0]["replacement"] == "claude-opus-5-5"

    markdown = json_report.to_markdown(report)
    assert "## Claude model ids" in markdown
    assert "| `claude-3-opus-20240229` | retired | `claude-opus-5-5` | pinned table |" in markdown
    # The current id and the router call stay out of the table.
    assert "`claude-opus-5-5` | active" not in markdown
    assert "claude-3-5-sonnet-20240620" not in markdown


def test_fix_hands_the_proposal_to_a_person_without_a_repair_session(
    scanned, tmp_path, monkeypatch, capsys
):
    import docproof.agent.repair

    async def never(record, **kwargs):
        raise AssertionError(f"{record['id']} was sent to repair")

    monkeypatch.setattr(docproof.agent.repair, "repair", never)
    records, _ = scanned
    scan = tmp_path / "flagged.jsonl"
    scan.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    out = tmp_path / "fixes.jsonl"
    assert cli.main(["fix", str(scan), "--out", str(out), "--no-models"]) == 0
    fixed = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    (handed,) = [r for r in fixed if (r.get("triage") or {}).get("rule") == "retired_model_id"]
    assert handed["repair"]["status"] == "needs_human"
    assert handed["repair"]["reason"] == (
        "retired model id (claude-3-opus-20240229 -> claude-opus-5-5): a person applies it"
    )
    assert "fix" not in handed
    jsonschema.validate(handed, SCHEMA)
    assert "0 triaged for repair" in capsys.readouterr().out
