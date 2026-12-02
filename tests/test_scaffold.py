"""Checks on the scaffold: the package imports, the contracts parse, the golden cases hold."""

import importlib
import json
import pkgutil
from collections import Counter
from pathlib import Path

import jsonschema
import yaml

import docproof
from docproof import cli

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "golden"
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
TRIAGE_CLASSES = set(SCHEMA["properties"]["triage"]["properties"]["class"]["enum"])


def test_every_module_imports():
    names = [m.name for m in pkgutil.walk_packages(docproof.__path__, "docproof.")]
    assert "docproof.sandbox.runner" in names
    for name in names:
        if name != "docproof.__main__":
            importlib.import_module(name)


def test_cli_has_the_four_commands():
    assert set(cli.COMMANDS) == {"scan", "fix", "eval", "label"}


def test_cli_commands_are_stubs_that_fail_loudly(capsys):
    assert cli.main(["scan"]) == 2
    assert "not implemented yet" in capsys.readouterr().err


def test_schema_is_a_valid_json_schema():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


def test_example_record_validates_against_schema():
    record = json.loads((GOLDEN / "omics_create_share.record.json").read_text(encoding="utf-8"))
    jsonschema.validate(record, SCHEMA)


def test_schema_rejects_an_unknown_triage_class():
    record = json.loads((GOLDEN / "omics_create_share.record.json").read_text(encoding="utf-8"))
    record["triage"]["class"] = "fix_everything"
    assert list(jsonschema.Draft202012Validator(SCHEMA).iter_errors(record))


def test_golden_cases_are_the_21_pilot_rejections():
    lines = (GOLDEN / "pilot_rejected.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert len({r["id"] for r in rows}) == 21
    assert all(r["outcome"].startswith("rejected_") for r in rows)
    assert Counter(r["expected_class"] for r in rows) == {
        "doc_bug": 10,
        "placeholder": 5,
        "needs_fixture": 4,
        "environment_or_harness": 2,
    }
    assert {r["expected_class"] for r in rows} <= TRIAGE_CLASSES


def test_policy_denies_and_asks():
    policy = yaml.safe_load((ROOT / "policy.yaml").read_text(encoding="utf-8"))
    assert policy["sandbox"]["v0_v1_network"] == "none"
    assert policy["sandbox"]["credentials"] == "dummy"
    assert any("regex" in rule for rule in policy["deny"])
    assert {"tools": ["open_pr", "push_branch"]} in policy["ask"]


def test_manifest_pins_the_pilot_corpus():
    path = ROOT / "docproof" / "eval" / "manifests" / "aws-cli-v1.yaml"
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert manifest["sha"] == "f3362d8"
    assert manifest["tools"]["awscli"] == "1.46.3"
    assert (ROOT / manifest["sample"]["results"]).exists()
