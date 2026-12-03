"""Pairing a command with its documented output, and reading that output as JSON."""

from pathlib import Path
from textwrap import dedent

import pytest

from docproof.extract.facts import attach_outputs, output_json
from docproof.ingest import ingest_path

SITE = Path(__file__).parent / "fixtures" / "ingest" / "site"


def block(kind, n, file="a.rst", code=""):
    block_id = f"{file}#{n}" if kind == "command" else f"{file}#{kind}{n}"
    return {"id": block_id, "kind": kind, "source": {"file": file, "line": 1}, "code": code}


def test_a_command_gets_the_output_block_that_follows_it():
    records = [block("command", 0), block("output", 0, code='{"shareId": "1", "name": "n"}')]
    attach_outputs(records)
    assert records[0]["facts"] == {"output_id": "a.rst#output0", "output_keys": ["shareId", "name"]}
    assert "facts" not in records[1]


def test_only_the_first_output_after_a_command_is_its_result():
    records = [
        block("command", 0),
        block("output", 0, code='{"first": 1}'),
        block("output", 1, code='{"second": 2}'),
    ]
    attach_outputs(records)
    assert records[0]["facts"]["output_id"] == "a.rst#output0"


def test_an_output_belongs_to_the_nearest_command_before_it():
    records = [
        block("command", 0),
        block("command", 1),
        block("config", 0, code="{}"),
        block("output", 0, code='{"k": 1}'),
    ]
    attach_outputs(records)
    assert "facts" not in records[0]
    assert records[1]["facts"]["output_keys"] == ["k"]


def test_an_output_in_another_file_is_not_this_commands_result():
    records = [block("command", 0, file="a.rst"), block("output", 0, file="b.rst", code="{}")]
    attach_outputs(records)
    assert "facts" not in records[0]


def test_output_that_is_not_a_json_object_gives_no_keys_and_existing_facts_are_kept():
    records = [block("command", 0), block("output", 0, code="WIDGETS  first  2")]
    records[0]["facts"] = {"files": ["widget.json"]}
    attach_outputs(records)
    assert records[0]["facts"] == {
        "files": ["widget.json"],
        "output_id": "a.rst#output0",
        "output_keys": [],
    }


def test_it_pairs_the_blocks_of_an_ingested_page():
    records = ingest_path(SITE)
    attach_outputs(records)
    by_id = {record["id"]: record for record in records}
    first = by_id["cli/create-widget.rst#0"]
    assert by_id[first["facts"]["output_id"]]["kind"] == "output"
    assert first["facts"]["output_keys"] == ["WidgetId"]
    text = by_id["cli/create-widget.rst#2"]
    assert text["facts"]["output_keys"] == []


def test_output_json_reads_plain_json():
    assert output_json('{"a": [1, 2]}') == {"a": [1, 2]}


@pytest.mark.parametrize(
    "code, expected",
    [
        # A line that is only an ellipsis, with the comma it leaves dangling.
        ('{\n    "a": 1,\n    ...\n}', {"a": 1}),
        ('{\n    "a": 1,\n    ... output omitted ...\n    "b": 2\n}', {"a": 1, "b": 2}),
        # Elided bodies and values.
        ('{"a": {...}, "b": [...]}', {"a": {}, "b": []}),
        ('{\n    "a": ...,\n    "b": 2\n}', {"a": None, "b": 2}),
        ('{"items": [\n    {"id": 1},\n    ...\n]}', {"items": [{"id": 1}]}),
    ],
)
def test_output_json_repairs_elisions_only(code, expected):
    assert output_json(code) == expected


@pytest.mark.parametrize(
    "code",
    [
        "WIDGETS    first    2",
        '{"a": 1',
        '{"a" 1}',
        '{"a": 1,\n ...\n "b" 2}',
        "",
    ],
)
def test_output_json_is_none_for_anything_else(code):
    assert output_json(code) is None


def test_output_json_reads_a_real_shortened_output():
    code = dedent(
        """\
        {
            "Reservations": [
                {
                    "Instances": [
                        {
                            "InstanceId": "i-1234567890abcdef0",
                            ...
                        }
                    ]
                }
            ]
        }"""
    )
    assert output_json(code) == {
        "Reservations": [{"Instances": [{"InstanceId": "i-1234567890abcdef0"}]}]
    }
