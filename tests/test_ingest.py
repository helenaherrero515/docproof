"""Ingest: doc files become an inventory of code blocks with stable ids (FR-1)."""

from pathlib import Path
from textwrap import dedent

import pytest

from docproof.ingest import ingest_path, markdown, rst

SITE = Path(__file__).resolve().parent / "fixtures" / "ingest" / "site"
WIDGET_RST = (SITE / "cli" / "create-widget.rst").read_text(encoding="utf-8")
GUIDE_MD = (SITE / "guide.md").read_text(encoding="utf-8")


def summary(records):
    return [(r["id"], r["source"]["line"], r["kind"], r["language"]) for r in records]


# RST


def test_rst_classifies_numbers_and_locates_every_literal_block():
    records = rst.parse(WIDGET_RST, "cli/create-widget.rst")
    assert summary(records) == [
        ("cli/create-widget.rst#0", 5, "command", "bash"),
        ("cli/create-widget.rst#config0", 10, "config", "json"),
        ("cli/create-widget.rst#output0", 17, "output", "json"),
        ("cli/create-widget.rst#1", 26, "command", "bash"),
        ("cli/create-widget.rst#output1", 36, "output", "json"),
        ("cli/create-widget.rst#2", 44, "command", "bash"),
        ("cli/create-widget.rst#output2", 48, "output", "text"),
    ]
    assert all(r["source"]["file"] == "cli/create-widget.rst" for r in records)
    assert all(set(r) == {"id", "source", "kind", "language", "code"} for r in records)


def test_rst_code_is_the_text_as_written_dedented():
    records = rst.parse(WIDGET_RST, "f.rst")
    assert records[0]["code"] == (
        "aws widgets create-widget \\\n    --cli-input-json file://widget.json"
    )
    assert records[1]["code"] == '{\n    "Name": "first",\n    "Size": 2\n}'
    assert records[6]["code"] == "WIDGETS    first    2\nWIDGETS    second   2"


def test_rst_block_that_the_source_runs_together_stays_one_block():
    """The shape of `ec2/create-fleet.rst` example 4 in the aws-cli corpus.

    The doc lost a line break, so `Contents of widget.json::` is indented text inside
    the command's literal block. docutils reads one block there, and so must we: the
    record keeps the text as written, so the sandbox rejects what a reader would copy
    and the repair can restore the line break as a minimal diff. Splitting it here
    would be an unverified fix made before triage."""
    records = rst.parse(WIDGET_RST, "f.rst")
    merged = records[3]
    assert merged["id"] == "f.rst#1"
    assert merged["kind"] == "command"
    assert merged["code"].split("\n") == [
        "aws widgets create-widget \\",
        "    --cli-input-json file://widget.jsonContents of widget.json::",
        "",
        "{",
        '    "Name": "second",',
        '    "Size": 2',
        "}",
    ]
    # The lost line break costs example 2 its config block and nothing else.
    assert [r["id"] for r in records if r["kind"] == "config"] == ["f.rst#config0"]
    assert records[4]["code"] == '{\n    "WidgetId": "widget-5678EXAMPLE"\n}'


def test_rst_block_ends_where_the_indentation_returns_to_its_paragraph():
    """The pilot ended a block only at column 0, which swallowed indented prose."""
    text = dedent("""\
        1. Create the widget::

               aws widgets create-widget --name one

           Then wait. This sentence is prose inside the list item, not code.

        2. Delete it. ::

            aws widgets delete-widget --name one
        """)
    records = rst.parse(text, "f.rst")
    assert [(r["id"], r["source"]["line"], r["code"]) for r in records] == [
        ("f.rst#0", 3, "aws widgets create-widget --name one"),
        ("f.rst#1", 9, "aws widgets delete-widget --name one"),
    ]


def test_rst_block_keeps_lines_indented_less_than_its_first_line():
    text = "Run it. ::\n\n     aws widgets run \\\n        --name one\n    --fast\n\nDone.\n"
    (record,) = rst.parse(text, "f.rst")
    assert record["code"] == " aws widgets run \\\n    --name one\n--fast"
    assert record["kind"] == "command"


def test_rst_list_items_and_whitespace_only_lines():
    text = "- Command::\n \n    aws widgets ping\n\n- Output::\n\n    None\n"
    assert summary(rst.parse(text, "f.rst")) == [
        ("f.rst#0", 3, "command", "bash"),
        ("f.rst#output0", 7, "output", "text"),
    ]


def test_rst_output_wins_over_a_body_that_looks_like_a_command():
    text = "OUTPUT of the dry run::\n\n    aws widgets would-run\n"
    assert summary(rst.parse(text, "f.rst")) == [("f.rst#output0", 3, "output", "text")]


def test_rst_directives_only_code_holds_a_block():
    text = dedent("""\
        .. note::

            aws widgets is not a command here, this is a note.

        .. code::

          aws widgets list-widgets

        A paragraph ending in two colons with nothing indented after it::

        Plain text.
        """)
    assert summary(rst.parse(text, "f.rst")) == [("f.rst#0", 7, "command", "bash")]


def test_rst_crlf_input_gives_the_same_records():
    crlf = WIDGET_RST.replace("\n", "\r\n")
    assert "\r\n" in crlf
    assert rst.parse(crlf, "f.rst") == rst.parse(WIDGET_RST, "f.rst")
    assert rst.parse("\ufeff" + crlf, "f.rst") == rst.parse(WIDGET_RST, "f.rst")


def test_rst_tabs_indent_a_block_and_stay_inside_the_code():
    text = 'Output::\n\n\t{\n\t    "Names":\t["a"]\n\t}  \n\nNext paragraph.\n'
    (record,) = rst.parse(text, "f.rst")
    assert record["code"] == '{\n    "Names":\t["a"]\n}'
    assert (record["kind"], record["language"]) == ("output", "json")


def test_rst_line_numbers_count_only_real_line_breaks():
    # str.splitlines() would also break at the form feed and shift the line number.
    text = "Intro with a form feed \x0c here. ::\n\n    aws widgets ping\n"
    (record,) = rst.parse(text, "f.rst")
    assert record["source"]["line"] == 3


# Markdown and MDX


def test_markdown_fences_with_and_without_a_language():
    records = markdown.parse(GUIDE_MD, "guide.md")
    assert summary(records) == [
        ("guide.md#0", 6, "command", "bash"),
        ("guide.md#output0", 13, "output", "text"),
        ("guide.md#config0", 19, "config", "yaml"),
        ("guide.md#1", 26, "command", "python"),
        ("guide.md#pseudo-code0", 34, "pseudo-code", "pseudocode"),
    ]
    assert all(set(r) == {"id", "source", "kind", "language", "code"} for r in records)
    assert records[0]["code"] == "pip install widgets\nwidgets --version"
    # A fence inside a list item loses the item's indentation and keeps its blank line.
    assert records[3]["code"] == 'import widgets\n\nwidgets.create(name="first")'


@pytest.mark.parametrize(
    ("info", "kind", "language"),
    [
        ("bash", "command", "bash"),
        ("Shell", "command", "bash"),
        ("zsh", "command", "bash"),
        ("console", "command", "bash"),
        ("py", "command", "python"),
        ("{.python .numberLines}", "command", "python"),
        ("JSON", "config", "json"),
        ("toml", "config", "toml"),
        ("ini", "config", "ini"),
        ("xml", "config", "xml"),
        ("text", "output", "text"),
        ("output", "output", "output"),
        ("", "output", "text"),
        ("pseudo", "pseudo-code", "pseudo"),
        ("javascript", "pseudo-code", "javascript"),
    ],
)
def test_markdown_info_string_decides_kind_and_language(info, kind, language):
    (record,) = markdown.parse(f"```{info}\nbody\n```\n", "f.md")
    assert (record["kind"], record["language"]) == (kind, language)


@pytest.mark.parametrize(
    ("info", "body", "kind", "language"),
    [
        ("", "aws s3 ls s3://bucket", "command", "bash"),
        ("", "$ aws s3 ls s3://bucket\n2026-01-01 notes.txt", "command", "bash"),
        ("", "\naws s3 cp a s3://bucket/a \\\n    --dryrun", "command", "bash"),
        ("", "aws s3 cp a s3://bucket/a ^\n    --dryrun", "command", "cmd"),
        ("", "awscli 1.46.3", "output", "text"),
        ("", "$ ls\naws s3 ls", "output", "text"),
        ("", '{\n    "Name": "aws s3"\n}', "output", "text"),
        # A fence that names a language is taken at its word.
        ("text", "aws s3 ls s3://bucket", "output", "text"),
        ("json", "aws s3 ls s3://bucket", "config", "json"),
    ],
)
def test_markdown_fence_with_no_language_that_starts_with_aws_is_a_command(
    info, body, kind, language
):
    (record,) = markdown.parse(f"~~~{info}\n{body}\n~~~\n", "f.md")
    assert (record["kind"], record["language"]) == (kind, language)
    # The block is kept as written, prompt included: nothing is normalized at ingest.
    assert record["code"] == body.strip("\n")
    assert record["id"] == ("f.md#0" if kind == "command" else f"f.md#{kind}0")


def test_markdown_fence_closes_only_on_a_matching_fence():
    text = dedent("""\
        ````md
        ```bash
        echo nested
        ```
        ````

        ~~~
        ``` not a fence inside tildes
        ~~~

        ```code``` is inline code, not a block.

        ```bash

        echo unclosed

        """)
    records = markdown.parse(text, "f.md")
    assert [(r["id"], r["source"]["line"], r["code"]) for r in records] == [
        ("f.md#pseudo-code0", 2, "```bash\necho nested\n```"),
        ("f.md#output0", 8, "``` not a fence inside tildes"),
        ("f.md#0", 15, "echo unclosed"),
    ]


def test_markdown_crlf_and_tabs():
    text = "```python\nif ready:\n\tgo()\n```\n"
    (record,) = markdown.parse(text.replace("\n", "\r\n"), "f.md")
    assert record["code"] == "if ready:\n\tgo()"
    assert record["source"]["line"] == 2


# Walking a path


def test_ingest_path_walks_a_directory_in_sorted_order_with_posix_paths():
    records = ingest_path(SITE)
    files = [r["source"]["file"] for r in records]
    assert sorted(set(files)) == ["cli/create-widget.rst", "guide.md", "tutorial/setup.mdx"]
    assert files == sorted(files)
    assert "\\" not in "".join(r["id"] for r in records)
    assert len({r["id"] for r in records}) == len(records) == 13
    assert records[-1] == {
        "id": "tutorial/setup.mdx#0",
        "source": {"file": "tutorial/setup.mdx", "line": 8},
        "kind": "command",
        "language": "bash",
        "code": 'export WIDGETS_HOME="$HOME/.widgets"',
    }


def test_ingest_path_reads_crlf_files_from_disk(tmp_path):
    (tmp_path / "Deep" / "er").mkdir(parents=True)
    (tmp_path / "Deep" / "er" / "page.RST").write_bytes(WIDGET_RST.replace("\n", "\r\n").encode())
    records = ingest_path(tmp_path)
    assert records == rst.parse(WIDGET_RST, "Deep/er/page.RST")


def test_ingest_path_takes_a_single_file():
    records = ingest_path(SITE / "cli" / "create-widget.rst")
    assert records == rst.parse(WIDGET_RST, "create-widget.rst")
    assert records[0]["id"] == "create-widget.rst#0"


def test_ingest_path_rejects_what_it_cannot_read(tmp_path):
    with pytest.raises(ValueError, match="notes.txt"):
        ingest_path(SITE / "notes.txt")
    with pytest.raises(FileNotFoundError):
        ingest_path(tmp_path / "missing")


def test_rst_block_with_caret_continuations_is_a_windows_block():
    text = dedent(
        """\
        (Linux)::

            aws ec2 create-ipam \\
                --description x

        (Windows)::

            aws ec2 create-ipam ^
                --description x
        """
    )
    records = rst.parse(text, "ec2/create-ipam.rst")
    assert [(r["id"], r["language"]) for r in records] == [
        ("ec2/create-ipam.rst#0", "bash"),
        ("ec2/create-ipam.rst#1", "cmd"),
    ]
