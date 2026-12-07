"""PDF ingest: the plumbing around a conversion that is faked.

No test here converts a PDF. `field-guide.pdf` is a real two-page PDF written by hand
for this suite, and `field-guide.converted.md` is a hand-written stand-in for what a
conversion of it could return, in the shape Docling's Markdown serializer writes
(fences without a language, a block cut in two at the page break) and with the damage
a PDF does to code. What Docling really returns for this file is not known until a
live call is made.
"""

import hashlib
import json
import subprocess
import sys
import warnings
from pathlib import Path

import jsonschema
import pytest

from docproof.ingest import IngestWarning, ingest_path, markdown, pdf
from docproof.sie import SIEError, SIEUnavailable

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "pdf"
GUIDE_PDF = FIXTURES / "field-guide.pdf"
CONVERTED = (FIXTURES / "field-guide.converted.md").read_text(encoding="utf-8")
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)

LDQ, RDQ = "\N{LEFT DOUBLE QUOTATION MARK}", "\N{RIGHT DOUBLE QUOTATION MARK}"
LSQ, RSQ = "\N{LEFT SINGLE QUOTATION MARK}", "\N{RIGHT SINGLE QUOTATION MARK}"
EN_DASH = "\N{EN DASH}"
NBSP = "\N{NO-BREAK SPACE}"
FI = "\N{LATIN SMALL LIGATURE FI}"
ZWSP = "\N{ZERO WIDTH SPACE}"
SOFT_HYPHEN = "\N{SOFT HYPHEN}"


class FakeSIE:
    """Stands in for `docproof.sie.SIE`: `to_markdown` answers with a fixed text."""

    def __init__(self, answer=CONVERTED):
        self.answer = answer
        self.calls = []

    def to_markdown(self, document):
        self.calls.append(Path(document))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def fence(code, info=""):
    return f"Some prose.\n\n```{info}\n{code}\n```\n"


def one(text):
    """The only record of a converted document."""
    (record,) = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    return record


def summary(records):
    return [
        (
            r["id"],
            r["source"]["line"],
            r["kind"],
            r["language"],
            r.get("conversion", {}).get("confidence"),
            r.get("conversion", {}).get("flags"),
            r.get("conversion", {}).get("repairs"),
        )
        for r in records
    ]


# The fixture, end to end


def test_the_fixture_is_a_pdf():
    data = GUIDE_PDF.read_bytes()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")


def test_a_pdf_yields_the_records_of_its_markdown_with_damage_flagged(tmp_path):
    records = ingest_path(GUIDE_PDF, FakeSIE(), markdown_dir=tmp_path)
    assert summary(records) == [
        ("field-guide.pdf#0", 10, "command", "bash", "ok", [], []),
        ("field-guide.pdf#output0", 16, "output", "text", None, None, None),
        ("field-guide.pdf#1", 24, "command", "bash", "ok", [], ["typographic_quotes"]),
        ("field-guide.pdf#2", 33, "command", "bash", "low", ["dangling_continuation"], []),
        ("field-guide.pdf#output1", 37, "output", "text", None, None, None),
        ("field-guide.pdf#3", 43, "command", "bash", "low", ["typographic_dash"], []),
        ("field-guide.pdf#4", 49, "command", "python", "low", ["syntax_error"], []),
        ("field-guide.pdf#5", 60, "command", "bash", "ok", [], []),
        ("field-guide.pdf#6", 65, "command", "bash", "ok", [], []),
    ]
    assert all(r["source"]["file"] == "field-guide.pdf" for r in records)
    # The last block is an indented code block inside a list item, not a fence.
    assert records[-1]["code"] == "aws s3 rb s3://field-guide-archive"
    assert records[-2]["code"] == "aws s3 rm s3://field-guide-archive --recursive"
    # The prompt is part of the block as written; nothing here strips it.
    assert records[5]["code"].startswith("$ aws s3 ls ")


def test_the_converted_markdown_is_kept_where_the_record_says(tmp_path):
    records = ingest_path(GUIDE_PDF, FakeSIE(), markdown_dir=tmp_path / "markdown")
    digest = hashlib.sha256(GUIDE_PDF.read_bytes()).hexdigest()
    saved = tmp_path / "markdown" / f"{digest}.md"
    assert {r["source"]["markdown"] for r in records} == {saved.as_posix()}
    assert saved.read_bytes() == CONVERTED.encode("utf-8")
    # `source.line` is a line of that file: the first line of the block as converted.
    lines = saved.read_text(encoding="utf-8").split("\n")
    for record in records:
        as_converted = record.get("conversion", {}).get("original", record["code"])
        assert lines[record["source"]["line"] - 1].strip() == as_converted.split("\n")[0]


def test_the_default_markdown_directory_is_relative_and_gitignored(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    records = ingest_path(GUIDE_PDF, FakeSIE())
    digest = hashlib.sha256(GUIDE_PDF.read_bytes()).hexdigest()
    assert records[0]["source"]["markdown"] == f".docproof/markdown/{digest}.md"
    assert (tmp_path / ".docproof" / "markdown" / f"{digest}.md").is_file()
    assert ".docproof/" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()


def test_a_repair_keeps_the_block_as_converted(tmp_path):
    record = ingest_path(GUIDE_PDF, FakeSIE(), markdown_dir=tmp_path)[2]
    assert record["code"] == (
        "aws s3api put-bucket-tagging --bucket field-guide-archive \\\n"
        '    --tagging "TagSet=[{Key=team,Value=docs}]"'
    )
    original = record["conversion"]["original"]
    assert f"{LDQ}TagSet=[{{Key=team,Value=docs}}]{RDQ}" in original
    # Character for character, so a fix to `code` maps back onto what the reader sees.
    assert len(original) == len(record["code"])


def test_records_from_a_pdf_validate_against_the_schema(tmp_path):
    for record in ingest_path(GUIDE_PDF, FakeSIE(), markdown_dir=tmp_path):
        jsonschema.validate({**record, "target": "awscli==1.46.3"}, SCHEMA)


def test_a_saved_conversion_is_reused_and_needs_no_client(tmp_path):
    sie = FakeSIE()
    first = ingest_path(GUIDE_PDF, sie, markdown_dir=tmp_path)
    assert ingest_path(GUIDE_PDF, sie, markdown_dir=tmp_path) == first
    assert sie.calls == [GUIDE_PDF]
    assert ingest_path(GUIDE_PDF, markdown_dir=tmp_path) == first


def test_line_numbers_do_not_depend_on_the_line_endings_of_the_answer(tmp_path):
    crlf = FakeSIE(CONVERTED.replace("\n", "\r\n"))
    records = ingest_path(GUIDE_PDF, crlf, markdown_dir=tmp_path / "crlf")
    again = ingest_path(GUIDE_PDF, markdown_dir=tmp_path / "crlf")
    lf = ingest_path(GUIDE_PDF, FakeSIE(), markdown_dir=tmp_path / "lf")
    assert [r["source"]["line"] for r in records] == [r["source"]["line"] for r in lf]
    assert [r["code"] for r in records] == [r["code"] for r in again] == [r["code"] for r in lf]


# Without a client, and when the conversion fails


def test_a_pdf_without_a_client_is_refused_by_name(tmp_path):
    with pytest.raises(pdf.PDFError, match=r"field-guide\.pdf.*SIE") as caught:
        ingest_path(GUIDE_PDF, markdown_dir=tmp_path)
    assert isinstance(caught.value, ValueError)
    assert not list(tmp_path.iterdir())


def site(tmp_path):
    docs = tmp_path / "docs"
    (docs / "book").mkdir(parents=True)
    (docs / "a.md").write_text(fence("aws s3 ls", "bash"), encoding="utf-8")
    (docs / "book" / "guide.PDF").write_bytes(GUIDE_PDF.read_bytes())
    (docs / "z.md").write_text(fence("aws s3 mb s3://z", "bash"), encoding="utf-8")
    return docs


def test_a_directory_with_a_pdf_and_no_client_reads_the_rest_and_warns(tmp_path):
    docs = site(tmp_path)
    with pytest.warns(IngestWarning, match=r"skipped book/guide\.PDF: .*SIE"):
        records = ingest_path(docs, markdown_dir=tmp_path / "markdown")
    assert [r["id"] for r in records] == ["a.md#0", "z.md#0"]


def test_a_caller_that_asks_gets_the_skipped_files_as_rows_and_no_warning(tmp_path):
    skipped = []
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        records = ingest_path(site(tmp_path), markdown_dir=tmp_path / "markdown", skipped=skipped)
    assert [r["id"] for r in records] == ["a.md#0", "z.md#0"]
    assert [row["file"] for row in skipped] == ["book/guide.PDF"]
    assert "no client was given" in skipped[0]["reason"]


def test_a_directory_with_a_client_reads_the_pdf_in_path_order(tmp_path):
    records = ingest_path(site(tmp_path), FakeSIE(), markdown_dir=tmp_path / "markdown")
    files = [r["source"]["file"] for r in records]
    assert files == sorted(files)
    assert sorted(set(files)) == ["a.md", "book/guide.PDF", "z.md"]
    assert records[1]["id"] == "book/guide.PDF#0"


@pytest.mark.parametrize(
    "error",
    [
        SIEUnavailable("SIE_API_KEY is not set: export a US-region key"),
        SIEError("docling could not process the input (INPUT_TOO_LONG)"),
    ],
)
def test_a_failed_conversion_skips_that_pdf_and_says_why(tmp_path, error):
    skipped = []
    sie = FakeSIE(error)
    records = ingest_path(site(tmp_path), sie, markdown_dir=tmp_path / "markdown", skipped=skipped)
    assert [r["id"] for r in records] == ["a.md#0", "z.md#0"]
    assert skipped == [{"file": "book/guide.PDF", "reason": f"cannot ingest guide.PDF: {error}"}]
    assert not (tmp_path / "markdown").exists()  # nothing half-written is left to reuse
    with pytest.raises(pdf.PDFError, match="cannot ingest field-guide.pdf"):
        ingest_path(GUIDE_PDF, sie, markdown_dir=tmp_path / "markdown")


def test_saved_conversions_under_the_scanned_root_are_not_docs(tmp_path, monkeypatch):
    docs = site(tmp_path)
    monkeypatch.chdir(docs)
    first = ingest_path(Path("."), FakeSIE())
    assert (docs / ".docproof" / "markdown").is_dir()
    assert ingest_path(Path(".")) == first


def test_ingest_and_the_screen_import_without_the_sie_sdk():
    # None in sys.modules makes `import sie_sdk` raise ImportError, as if it were missing.
    code = "import sys; sys.modules['sie_sdk'] = None; import docproof.ingest.pdf"
    subprocess.run([sys.executable, "-c", code + ", docproof.extract.screen"], check=True, cwd=ROOT)


# Certain repairs


@pytest.mark.parametrize(
    ("converted", "code", "repairs"),
    [
        (f"aws s3 cp con{FI}g.json s3://b/", "aws s3 cp config.json s3://b/", ["ligatures"]),
        (f"aws{NBSP}s3 ls{NBSP}s3://b", "aws s3 ls s3://b", ["unicode_spaces"]),
        (
            f"aws s3 ls s3://field{SOFT_HYPHEN}guide{ZWSP}",
            "aws s3 ls s3://fieldguide",
            ["invisible_characters"],
        ),
        (
            f"aws s3api put-object --bucket b --key {LSQ}my key{RSQ} --body {LDQ}a b{RDQ}",
            "aws s3api put-object --bucket b --key 'my key' --body \"a b\"",
            ["typographic_quotes"],
        ),
        (
            f'aws s3api put-object --bucket b --key {LDQ}my key"',
            'aws s3api put-object --bucket b --key "my key"',
            ["typographic_quotes"],
        ),
    ],
)
def test_characters_no_command_contains_are_repaired(converted, code, repairs):
    record = one(fence(converted))
    assert (record["kind"], record["language"]) == ("command", "bash")
    assert record["code"] == code
    assert record["conversion"] == {
        "confidence": "ok",
        "flags": [],
        "repairs": repairs,
        "original": converted,
    }


def test_a_clean_command_has_no_original():
    record = one(fence("aws s3 ls s3://b --recursive"))
    assert record["conversion"] == {"confidence": "ok", "flags": [], "repairs": []}


@pytest.mark.parametrize(
    "converted",
    [
        # An apostrophe inside an ASCII-quoted string is text, not a delimiter.
        f'aws s3api put-bucket-tagging --bucket b --tagging "Value=Ana{RSQ}s"',
        # A quote that opens a string and never closes it: nothing certain to do.
        f"aws s3 cp notes.txt s3://b/Ana{RSQ}s-notes.txt",
        f"aws s3 cp {LDQ}my notes.txt s3://b/",
    ],
)
def test_a_typographic_quote_that_is_not_a_delimiter_is_flagged_not_changed(converted):
    record = one(fence(converted))
    assert record["code"] == converted
    assert record["conversion"]["confidence"] == "low"
    assert "typographic_quotes" in record["conversion"]["flags"]
    assert "original" not in record["conversion"]


def test_python_is_repaired_only_when_the_compiler_agrees():
    broken = f"print({LDQ}ready{RDQ})"
    record = one(fence(broken, "python"))
    assert record["code"] == 'print("ready")'
    assert record["conversion"]["repairs"] == ["typographic_quotes"]
    assert record["conversion"]["original"] == broken

    valid = f'print("She said {LDQ}ready{RDQ}")'
    record = one(fence(valid, "python"))
    assert record["code"] == valid
    assert record["conversion"] == {"confidence": "ok", "flags": [], "repairs": []}

    lost_indentation = f"if ready:\nprint({LDQ}go{RDQ})"
    record = one(fence(lost_indentation, "python"))
    assert record["code"] == lost_indentation
    assert record["conversion"] == {"confidence": "low", "flags": ["syntax_error"], "repairs": []}


def test_only_commands_are_examined():
    text = fence(f"{{{LDQ}Name{RDQ}: 1}}", "json") + fence(f"make_bucket: {LDQ}b{RDQ}")
    records = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    assert [r["kind"] for r in records] == ["config", "output"]
    assert all("conversion" not in r and LDQ in r["code"] for r in records)


# Damage that is flagged and left alone


@pytest.mark.parametrize(
    ("converted", "flag"),
    [
        (f"aws s3 ls s3://b {EN_DASH}recursive", "typographic_dash"),
        (f"aws s3 ls s3://b {EN_DASH}{EN_DASH}recursive", "typographic_dash"),
        ("aws s3 cp caf\N{LATIN SMALL LETTER E WITH ACUTE}.txt s3://b/", "non_ascii"),
        ("aws s3 cp 'my notes.txt s3://b/", "unbalanced_quotes"),
        ("aws s3 cp notes.txt s3://b/ \\", "dangling_continuation"),
        ("aws s3 sync . s3://b \\ --delete \\ --dryrun", "joined_lines"),
        ("aws s3api get-bucket-loca-\ntion --bucket b", "hyphen_break"),
        ("aws s3 cp notes.txt s3://b/ \\\n12\n    --storage-class STANDARD_IA", "page_break"),
        ("aws s3 cp notes.txt s3://b/ \\\nPage 3 of 40\n    --dryrun", "page_break"),
    ],
)
def test_damage_that_cannot_be_undone_for_certain_is_flagged(converted, flag):
    record = one(fence(converted))
    assert record["code"] == converted
    assert record["conversion"]["confidence"] == "low"
    assert flag in record["conversion"]["flags"]


@pytest.mark.parametrize(
    "code",
    [
        "aws s3 cp notes.txt s3://b/ \\\n    --storage-class STANDARD_IA \\\n    --dryrun",
        "aws s3 cp 'My\\ Documents/a b.txt' s3://b/ --metadata '{\"k\":\"it''s\"}'",
        "aws ec2 describe-instances --query 'Reservations[*].Instances[*].[InstanceId]'",
        "aws s3 cp - s3://b/from-stdin",
        "aws dynamodb scan --table-name t --max-items 12",
    ],
)
def test_ordinary_commands_are_not_flagged(code):
    assert one(fence(code))["conversion"] == {"confidence": "ok", "flags": [], "repairs": []}


def test_a_later_stage_can_add_its_own_reason():
    record = one(fence('{"Name": }', "json"))
    assert "conversion" not in record
    pdf.flag(record, "v0:syntax_error")
    pdf.flag(record, "v0:syntax_error")
    assert record["conversion"] == {
        "confidence": "low",
        "flags": ["v0:syntax_error"],
        "repairs": [],
    }
    command = one(fence("aws s3 ls"))
    pdf.flag(command, "v0:skipped_unparseable_quotes")
    assert command["conversion"]["confidence"] == "low"


# Blocks that are not fenced


def test_an_indented_block_is_code_and_is_classified_like_a_bare_fence():
    text = (
        "Create the bucket:\n\n"
        "    aws s3 mb s3://b \\\n"
        "        --region us-west-2\n\n"
        "It prints:\n\n"
        "\tmake_bucket: b\n\n"
        "Done.\n"
    )
    records = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    assert [(r["id"], r["source"]["line"], r["kind"], r["code"]) for r in records] == [
        ("book.pdf#0", 3, "command", "aws s3 mb s3://b \\\n    --region us-west-2"),
        ("book.pdf#output0", 8, "output", "make_bucket: b"),
    ]


def test_indented_text_that_continues_a_paragraph_or_a_list_item_is_not_code():
    text = (
        "A paragraph whose second line\n"
        "    is indented by the converter.\n\n"
        "1. Create the bucket, which\n"
        "   takes a moment.\n\n"
        "   The name must be unique.\n\n"
        "    - a nested item, four columns in\n\n"
        "- Remove it:\n\n"
        "      aws s3 rb s3://b\n\n"
        "- Done.\n"
    )
    records = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    assert [(r["source"]["line"], r["code"]) for r in records] == [(13, "aws s3 rb s3://b")]


def test_a_fenced_block_is_not_read_twice_as_an_indented_one():
    text = "- Step:\n\n      ```\n      aws s3 ls\n\n          --recursive\n      ```\n"
    records = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    assert [(r["source"]["line"], r["code"]) for r in records] == [
        (4, "aws s3 ls\n\n    --recursive")
    ]


def test_a_command_hidden_by_a_non_breaking_space_is_still_a_command():
    assert markdown.bare_block(f"aws{NBSP}s3 ls") == ("output", "text")
    record = one(fence(f"aws{NBSP}s3 ls"))
    assert (record["kind"], record["code"]) == ("command", "aws s3 ls")


# Commands the layout model took for text, as in a blog post printed to PDF


def test_a_prompted_aws_line_in_a_paragraph_or_a_list_item_is_a_command():
    text = (
        "Clone the repository:\n\n"
        "- $ git clone https://github.com/example/repo\n"
        "- $ aws cloudformation create-stack --stack-name job "
        "--capabilities CAPABILITY\\_NAMED\\_IAM\n\n"
        "#Get login credentials\n\n"
        "$ aws ecr get-login --region us-west-2 --no-include-email\n\n"
        "$ docker tag job &lt;YourAccountNumber&gt;.dkr.ecr.us-west-2.amazonaws.com/job\n"
    )
    records = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    assert summary(records) == [
        ("book.pdf#0", 4, "command", "bash", "ok", [], ["recovered_from_paragraph"]),
        ("book.pdf#1", 8, "command", "bash", "ok", [], ["recovered_from_paragraph"]),
    ]
    first, second = records
    assert first["code"] == (
        "$ aws cloudformation create-stack --stack-name job --capabilities CAPABILITY_NAMED_IAM"
    )
    assert first["conversion"]["original"] == (
        "$ aws cloudformation create-stack --stack-name job --capabilities CAPABILITY\\_NAMED\\_IAM"
    )
    assert second["code"] == "$ aws ecr get-login --region us-west-2 --no-include-email"
    assert "original" not in second["conversion"]
    for record in records:
        jsonschema.validate({**record, "target": "awscli==2.43.2"}, SCHEMA)


def test_html_entities_in_a_recovered_command_are_undone():
    record = one("Run:\n\n$ aws s3 cp a.txt s3://b/&lt;key&gt; --acl private\n")
    assert record["code"] == "$ aws s3 cp a.txt s3://b/<key> --acl private"
    assert record["conversion"]["original"] == "$ aws s3 cp a.txt s3://b/&lt;key&gt; --acl private"


def test_only_a_line_that_starts_with_the_prompt_is_recovered():
    text = "The command $ aws s3 ls lists your buckets.\n\nType aws s3 ls to list them.\n\n$ aws\n"
    assert pdf.parse_markdown(text, "book.pdf", Path("saved.md")) == []


def test_a_prompted_line_inside_a_block_is_not_read_twice():
    text = fence("$ aws s3 ls\n$ aws s3 mb s3://b") + "\n    $ aws s3 rb s3://b\n"
    records = pdf.parse_markdown(text, "book.pdf", Path("saved.md"))
    assert [(r["source"]["line"], r["code"]) for r in records] == [
        (4, "$ aws s3 ls\n$ aws s3 mb s3://b"),
        (8, "$ aws s3 rb s3://b"),
    ]
    assert all("recovered_from_paragraph" not in r["conversion"]["repairs"] for r in records)


def test_icon_glyphs_and_a_copy_button_label_are_taken_off_a_block():
    converted = "  Bash aws lambda invoke --function-name f out"
    record = one(fence(converted))
    assert (record["kind"], record["language"]) == ("command", "bash")
    assert record["code"] == "aws lambda invoke --function-name f out"
    assert record["conversion"]["repairs"] == ["copy_button_label"]
    assert record["conversion"]["original"] == converted
    assert record["conversion"]["confidence"] == "ok"


def test_a_label_without_icon_glyphs_is_left_alone():
    record = one(fence("bash aws s3 ls"))
    assert record["kind"] != "command" or record["code"] == "bash aws s3 ls"
