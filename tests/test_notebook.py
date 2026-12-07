"""Notebook ingest: code cells become inventory entries with file, line, cell (FR-1)."""

import json
import shutil
from pathlib import Path

import jsonschema
import pytest

from docproof import cli
from docproof.ingest import IngestWarning, ingest_path, notebook
from docproof.sandbox import runner
from docproof.sandbox.runner import RunResult

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "notebook"
WALKTHROUGH = FIXTURES / "walkthrough.ipynb"
# Not named .ipynb, because `ruff check .` lints notebooks and this one is not JSON.
BROKEN = FIXTURES / "broken.ipynb.txt"
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)


def summary(records):
    return [
        (r["id"], r["source"]["line"], r["source"]["cell"], r["kind"], r["language"])
        for r in records
    ]


def notebook_text(cells, metadata=None, nbformat=4):
    """A notebook as Jupyter writes it: one-space indent, a source line per string."""
    return json.dumps(
        {
            "cells": [
                {"cell_type": kind, "metadata": {}, "source": source} for kind, source in cells
            ],
            "metadata": metadata if metadata is not None else {},
            "nbformat": nbformat,
            "nbformat_minor": 5,
        },
        indent=1,
    )


def lines_of(text, needle):
    """The 1-based line numbers of `text` that contain `needle`."""
    return [n for n, line in enumerate(text.splitlines(), start=1) if needle in line]


# The fixture, end to end


def test_every_code_cell_and_markdown_fence_is_one_record_with_line_and_cell():
    records = notebook.parse(WALKTHROUGH, "walkthrough.ipynb")
    assert summary(records) == [
        ("walkthrough.ipynb#0", 12, 0, "command", "bash"),  # a fence in a markdown cell
        ("walkthrough.ipynb#config0", 18, 0, "config", "json"),
        ("walkthrough.ipynb#1", 29, 1, "command", "bash"),  # %%bash, the magic line dropped
        ("walkthrough.ipynb#2", 39, 2, "command", "bash"),  # every line a `!` escape
        ("walkthrough.ipynb#3", 58, 3, "command", "python"),
        ("walkthrough.ipynb#4", 83, 6, "command", "bash"),  # source stored as one string
        ("walkthrough.ipynb#5", 91, 7, "command", "python"),  # `!` and python mixed
    ]
    assert all(r["source"]["file"] == "walkthrough.ipynb" for r in records)
    assert all(set(r) == {"id", "source", "kind", "language", "code"} for r in records)


def test_source_line_is_the_line_of_the_notebook_file_that_holds_the_code():
    text = WALKTHROUGH.read_text(encoding="utf-8")
    lines = text.splitlines()
    for record in notebook.parse(text, "walkthrough.ipynb"):
        line = lines[record["source"]["line"] - 1].strip().rstrip(",")
        stored = json.loads(line.removeprefix('"source": '))
        assert record["code"].split("\n")[0] in stored, record["id"]


def test_code_is_the_cell_source_without_magic_or_bang():
    records = {r["id"]: r for r in notebook.parse(WALKTHROUGH, "nb.ipynb")}
    assert records["nb.ipynb#0"]["code"] == "aws s3 mb s3://widget-bucket"
    assert records["nb.ipynb#config0"]["code"] == '{"Location": "/widget-bucket"}'
    assert records["nb.ipynb#1"]["code"] == "aws s3 ls s3://widget-bucket \\\n    --recursive"
    assert records["nb.ipynb#2"]["code"] == "aws configure list\n\naws sts get-caller-identity"
    assert records["nb.ipynb#3"]["code"].startswith("import boto3\n\ns3 = boto3.client")
    assert records["nb.ipynb#4"]["code"] == "aws s3 rb s3://widget-bucket"
    assert records["nb.ipynb#5"]["code"] == "!echo start\ncount = 1"


def test_parse_takes_text_or_a_path_and_ids_are_stable():
    text = WALKTHROUGH.read_text(encoding="utf-8")
    first = notebook.parse(text, "walkthrough.ipynb")
    assert notebook.parse(WALKTHROUGH, "walkthrough.ipynb") == first
    assert notebook.parse(text, "walkthrough.ipynb") == first


def test_raw_cells_outputs_and_empty_cells_are_not_read():
    codes = [r["code"] for r in notebook.parse(WALKTHROUGH, "nb.ipynb")]
    assert not any("not-read" in code for code in codes)  # the raw cell
    assert not any(code == "widget-bucket" for code in codes)  # the stream output


def test_records_from_a_notebook_validate_against_the_schema():
    for record in notebook.parse(WALKTHROUGH, "walkthrough.ipynb"):
        jsonschema.validate({**record, "target": "awscli==1.46.3"}, SCHEMA)


# Cells


def test_cell_magic_bash_and_sh_drop_the_magic_line_and_keep_the_line_numbers():
    text = notebook_text(
        [
            ("code", ["%%bash\n", "aws s3 ls\n"]),
            ("code", ["%%sh --no-raise-error\n", "\n", "aws ec2 describe-regions"]),
            ("code", ["%%time\n", "total = 1"]),
        ]
    )
    records = notebook.parse(text, "nb.ipynb")
    assert summary(records) == [
        ("nb.ipynb#0", lines_of(text, '"aws s3 ls')[0], 0, "command", "bash"),
        ("nb.ipynb#1", lines_of(text, '"aws ec2')[0], 1, "command", "bash"),
        ("nb.ipynb#2", lines_of(text, '"%%time')[0], 2, "command", "python"),
    ]
    assert [r["code"] for r in records[:2]] == ["aws s3 ls", "aws ec2 describe-regions"]


def test_bang_cells_are_bash_with_continuations_and_only_in_python():
    cells = [("code", ["!aws s3 cp a.txt s3://b/ \\\n", "    --sse AES256\n", "!ls -l"])]
    (record,) = notebook.parse(notebook_text(cells), "nb.ipynb")
    assert (record["kind"], record["language"]) == ("command", "bash")
    assert record["code"] == "aws s3 cp a.txt s3://b/ \\\n    --sse AES256\nls -l"
    r_kernel = {"kernelspec": {"display_name": "R", "language": "R", "name": "ir"}}
    (record,) = notebook.parse(notebook_text(cells, r_kernel), "nb.ipynb")
    assert (record["kind"], record["language"]) == ("pseudo-code", "r")
    assert record["code"].startswith("!aws s3 cp")


def test_language_comes_from_language_info_then_kernelspec_then_python():
    cells = [("code", ["x = 1"])]
    both = {"language_info": {"name": "bash"}, "kernelspec": {"language": "python"}}
    spec = {"kernelspec": {"language": "Python"}}
    kinds = [
        (r["kind"], r["language"])
        for metadata in (both, spec, {}, {"language_info": "junk"})
        for r in notebook.parse(notebook_text(cells, metadata), "nb.ipynb")
    ]
    assert kinds == [("command", "bash"), *[("command", "python")] * 3]


def test_markdown_cell_fences_are_classified_as_in_markdown_files():
    # The second fence is never closed: as in a Markdown file, it runs to the end.
    text = notebook_text(
        [("markdown", ["Run:\n", "\n", "```\n", "$ aws s3 ls\n", "```\n", "\n", "```\n", "ok"])]
    )
    records = notebook.parse(text, "nb.ipynb")
    assert summary(records) == [
        ("nb.ipynb#0", lines_of(text, '"$ aws s3 ls')[0], 0, "command", "bash"),
        ("nb.ipynb#output0", lines_of(text, '"ok"')[0], 0, "output", "text"),
    ]


def test_ids_count_kinds_across_all_cells():
    text = notebook_text(
        [
            ("markdown", ["```yaml\n", "a: 1\n", "```"]),
            ("code", ["!aws s3 ls"]),
            ("markdown", ["```yaml\n", "b: 2\n", "```"]),
            ("code", ["print(1)"]),
        ]
    )
    assert [r["id"] for r in notebook.parse(text, "nb.ipynb")] == [
        "nb.ipynb#config0",
        "nb.ipynb#0",
        "nb.ipynb#config1",
        "nb.ipynb#1",
    ]


def test_a_source_string_with_line_breaks_is_on_one_file_line():
    text = notebook_text([("markdown", "Intro\n\n```bash\naws s3 ls\n```\n")])
    (record,) = notebook.parse(text, "nb.ipynb")
    assert record["source"]["line"] == lines_of(text, '"source"')[0]


def test_crlf_and_a_byte_order_mark_change_nothing():
    text = WALKTHROUGH.read_text(encoding="utf-8")
    crlf = "﻿" + text.replace("\n", "\r\n")
    assert notebook.parse(crlf, "nb.ipynb") == notebook.parse(text, "nb.ipynb")


# Notebooks that cannot be read


def test_a_notebook_that_is_not_json_or_not_nbformat_4_is_refused():
    with pytest.raises(notebook.NotebookError, match="not valid JSON"):
        notebook.parse(BROKEN, "broken.ipynb")
    with pytest.raises(notebook.NotebookError, match="nbformat 3"):
        notebook.parse(notebook_text([], nbformat=3), "old.ipynb")
    with pytest.raises(notebook.NotebookError, match="no list of cells"):
        notebook.parse('{"worksheets": []}', "older.ipynb")
    assert issubclass(notebook.NotebookError, ValueError)


@pytest.fixture
def docs(tmp_path):
    """A docs tree with a good notebook, a broken one and a Markdown page."""
    (tmp_path / "nb").mkdir()
    shutil.copy(WALKTHROUGH, tmp_path / "nb" / "walkthrough.ipynb")
    shutil.copy(BROKEN, tmp_path / "nb" / "broken.ipynb")
    (tmp_path / "page.md").write_text("```bash\naws s3 ls\n```\n", encoding="utf-8")
    return tmp_path


def test_a_directory_ingest_reads_notebooks_and_reports_a_broken_one(docs):
    skipped = []
    records = ingest_path(docs, skipped=skipped)
    assert {r["source"]["file"] for r in records} == {"nb/walkthrough.ipynb", "page.md"}
    assert records[0]["id"] == "nb/walkthrough.ipynb#0"
    assert [row["file"] for row in skipped] == ["nb/broken.ipynb"]
    assert skipped[0]["reason"].startswith("not valid JSON")
    with pytest.warns(IngestWarning, match="skipped nb/broken.ipynb: not valid JSON"):
        ingest_path(docs)


def test_a_single_broken_notebook_raises(docs):
    with pytest.raises(notebook.NotebookError):
        ingest_path(docs / "nb" / "broken.ipynb")


def fake_run_many(argvs, config, workers, on_result):
    """Plays the CLI: every command it is handed is accepted."""
    results = []
    for index, argv in enumerate(argvs):
        result = None if argv is None else RunResult(255, "", "Could not connect", 0.1, False)
        results.append(result)
        if on_result:
            on_result(index, result)
    return results


def test_scan_picks_notebooks_up_from_a_directory(docs, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "check_ready", lambda config: None)
    monkeypatch.setattr(runner, "run_many", fake_run_many)
    out = tmp_path / "scan.jsonl"
    argv = ["scan", str(docs), "--target", "awscli==1.46.3", "--out", str(out), "--no-models"]
    assert cli.main(argv) == 0
    records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    for record in records:
        jsonschema.validate(record, SCHEMA)
    ids = {record["id"] for record in records}
    assert {"nb/walkthrough.ipynb#0", "nb/walkthrough.ipynb#4", "page.md#0"} <= ids
    assert "docproof scan: skipped nb/broken.ipynb: not valid JSON" in capsys.readouterr().err
