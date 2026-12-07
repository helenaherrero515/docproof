"""File fixtures (FR-3): which block on a page shows a command's `file://` file, which paths
are allowed, and how the files get into the container without a mount.

The first half needs no Docker. The tests marked `docker` skip when Docker or the sandbox
image is not available."""

import pytest

from docproof import sandbox
from docproof.ingest import rst
from docproof.sandbox import fixtures, levels, runner
from docproof.sandbox.fixtures import Fixture
from docproof.sandbox.runner import RunResult, SandboxConfig, SandboxError

PAGE = """\
**Example 1**

The following ``list-permissions`` example lists permissions. ::

    aws lakeformation list-permissions \\
        --cli-input-json file://input.json

Contents of ``input.json``::

    {
        "CatalogId": "111111111111"
    }

Output::

    {}

**Example 2**

The same file name, another file. ::

    aws lakeformation list-permissions --cli-input-json file://input.json

Contents of ``input.json``::

    {
        "CatalogId": "222222222222"
    }

**Example 3**

A file the page never shows, a path outside /work, and one shown above. ::

    aws dynamodb put-item --table-name T --item file://item.json \\
        --expression-attribute-values file://~/values.json \\
        --return-values file://input.json
"""


def page_records(text=PAGE, file="lakeformation/list-permissions.rst"):
    return rst.parse(text, file)


def by_id(records):
    return {record["id"]: record for record in records}


# --- paths --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "path"),
    [
        ("input.json", "input.json"),
        ("./input.json", "input.json"),
        ("PATH/TO/policy.json", "PATH/TO/policy.json"),
        ("my_file-1.0.json", "my_file-1.0.json"),
    ],
)
def test_plain_relative_paths_are_kept(ref, path):
    assert fixtures.work_path(ref) == path


@pytest.mark.parametrize(
    "ref",
    [
        "/etc/passwd",
        "../x.json",
        "a/../x.json",
        "a/./x.json",
        "~/config.json",
        "C:\\temp\\x.json",
        "c:/temp/x.json",
        ".\\x.json",
        "x.json'",
        "a b.json",
        "$HOME/x.json",
        "`id`.json",
        "-rf",
        ".hidden",
        "",
        "a//b.json",
        "a/",
        "a/b/c/d/e.json",
        "x" * 101,
    ],
)
def test_other_paths_are_refused(ref):
    assert fixtures.work_path(ref) is None


def test_file_refs_reads_whole_tokens_and_option_values():
    argv = [
        "aws", "s3api", "x", "--a", "file://a.json", "--b=file://b.json",
        "--c", "fileb://c.bin", "--d", "Key=file://d.json", "--e", "s3://bucket/key",
    ]  # fmt: skip
    assert fixtures.file_refs(argv) == ["a.json", "b.json", "c.bin"]


# --- finding the block that shows a file --------------------------------------------------


def test_intro_is_the_paragraph_above_a_block():
    lines = rst.split_lines(PAGE)
    config = next(r for r in page_records() if r["kind"] == "config")
    assert fixtures.intro(lines, config["source"]["line"]) == "Contents of ``input.json``::"


def test_intro_steps_over_a_markdown_fence():
    lines = ["Contents of `x.json`:", "", "```json", '{"A": 1}', "```"]
    assert fixtures.intro(lines, 4) == "Contents of `x.json`:"
    assert fixtures.intro(lines, 3) == "Contents of `x.json`:"


def test_names_file_wants_the_whole_name():
    assert fixtures.names_file("Contents of ``input.json``::", "input.json")
    assert fixtures.names_file("The file data/input.json holds:", "input.json")
    assert not fixtures.names_file("Contents of ``my-input.json``::", "input.json")
    assert not fixtures.names_file("Contents of ``input.json5``::", "input.json")
    assert not fixtures.names_file("Output::", "input.json")


def test_each_command_gets_the_block_its_example_shows():
    records = page_records()
    lines = rst.split_lines(PAGE)
    planned = fixtures.plan(records, lambda file: lines)
    first = planned["lakeformation/list-permissions.rst#0"]
    second = planned["lakeformation/list-permissions.rst#1"]
    assert [f.path for f in first] == ["input.json"]
    assert '"111111111111"' in first[0].content
    assert first[0].source == "lakeformation/list-permissions.rst#config0"
    assert '"222222222222"' in second[0].content
    assert second[0].source == "lakeformation/list-permissions.rst#config1"
    # No block shows item.json and ~/values.json is outside /work; input.json is shown
    # only above this command, so the last block before it is taken.
    third = planned["lakeformation/list-permissions.rst#2"]
    assert [(f.path, f.source) for f in third] == [
        ("input.json", "lakeformation/list-permissions.rst#config1")
    ]


def test_a_block_on_another_page_is_never_used():
    records = page_records()
    other = rst.parse("Example::\n\n    aws x y --z file://input.json\n", "other.rst")
    pages = {"lakeformation/list-permissions.rst": rst.split_lines(PAGE)}
    planned = fixtures.plan(records + other, pages.get)
    assert "other.rst#0" not in planned


def test_an_unreadable_page_gives_no_fixture():
    assert fixtures.plan(page_records(), lambda file: None) == {}


def test_files_too_big_are_left_out():
    big = "Contents of ``big.json``::\n\n    " + "x" * fixtures.MAX_FILE_CHARS + "\n"
    text = "Run::\n\n    aws x y --z file://big.json\n\n" + big
    planned = fixtures.plan(rst.parse(text, "p.rst"), lambda file: rst.split_lines(text))
    assert planned == {}


def test_reader_reads_pages_under_the_root(tmp_path):
    (tmp_path / "svc").mkdir()
    (tmp_path / "svc" / "a.rst").write_bytes(b"one\r\ntwo\n")
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4")
    read = fixtures.reader(tmp_path)
    assert read("svc/a.rst") == ["one", "two", ""]
    assert read("b.pdf") is None
    assert read("missing.rst") is None
    assert fixtures.reader(tmp_path / "svc" / "a.rst")("a.rst") == ["one", "two", ""]


# --- the argument list --------------------------------------------------------------------

HOSTILE = '{"A": "$(id) `id` ; rm -rf / && echo \\"$HOME\\" > /etc/x"}\n'
# Container start can be slow while other scans hold Docker.
SLOW = SandboxConfig(timeout_seconds=90)


def test_wrap_without_fixtures_is_the_argv():
    assert fixtures.wrap(["aws", "s3", "ls"]) == ["aws", "s3", "ls"]


def test_wrap_passes_paths_and_content_as_arguments_never_as_script():
    argv = ["aws", "x", "y", "--z", "file://in.json"]
    wrapped = fixtures.wrap(argv, [Fixture("in.json", HOSTILE, "p#config0")])
    assert wrapped == [
        "sh", "-c", fixtures.SCRIPT, fixtures.SCRIPT_NAME, "1", "in.json", HOSTILE, *argv,
    ]  # fmt: skip
    command = runner.build_command(wrapped, SandboxConfig(), "n", "cid")
    tail = command[command.index("docproof-sandbox") + 1 :]
    assert tail == wrapped
    assert not {"-v", "--volume", "--mount", "-e", "--env", "-i"} & set(command)
    assert "$(id)" not in fixtures.SCRIPT and "in.json" not in fixtures.SCRIPT


@pytest.mark.parametrize(
    "fixture",
    [
        Fixture("../x.json", "{}", ""),
        Fixture("/etc/x", "{}", ""),
        Fixture("./x.json", "{}", ""),
        Fixture("x.json", "a\x00b", ""),
        Fixture("x.json", "x" * (fixtures.MAX_FILE_CHARS + 1), ""),
    ],
)
def test_wrap_refuses_what_plan_would_never_make(fixture):
    with pytest.raises(ValueError):
        fixtures.wrap(["aws", "s3", "ls"], [fixture])


def test_wrap_refuses_too_much_in_total():
    many = [Fixture(f"f{n}.json", "x" * 5000, "") for n in range(3)]
    with pytest.raises(ValueError):
        fixtures.wrap(["aws", "s3", "ls"], many)


def test_run_v1_wraps_only_commands_with_fixtures_and_records_the_paths(monkeypatch):
    records = page_records()
    planned = fixtures.plan(records, lambda file: rst.split_lines(PAGE))
    del planned["lakeformation/list-permissions.rst#1"]
    seen = []

    def run_many(argvs, config, workers, on_result):
        seen.extend(argvs)
        return [RunResult(255, "", "Could not connect to the endpoint URL", 1.0, False)] * len(
            argvs
        )

    monkeypatch.setattr(runner, "run_many", run_many)
    sandbox.run_v1(records, files=planned)
    commands = by_id(records)
    assert commands["lakeformation/list-permissions.rst#0"]["run"]["fixtures"] == ["input.json"]
    assert "fixtures" not in commands["lakeformation/list-permissions.rst#1"]["run"]
    assert seen[0][:2] == ["sh", "-c"]
    assert seen[1][0] == "aws"
    assert seen[1] == levels.plan_v1(commands["lakeformation/list-permissions.rst#1"])[0]


def test_run_v1_without_files_runs_the_argv_as_before(monkeypatch):
    records = page_records()
    seen = []

    def run_many(argvs, config, workers, on_result):
        seen.extend(argvs)
        return [None] * len(argvs)

    monkeypatch.setattr(runner, "run_many", run_many)
    sandbox.run_v1(records)
    commands = [r for r in records if r["kind"] == "command"]
    assert seen == [levels.plan_v1(record)[0] for record in commands]
    assert all("fixtures" not in record["run"] for record in commands)


# --- real containers ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def sandbox_problem():
    try:
        runner.check_ready()
    except SandboxError as exc:
        return str(exc)
    return None


@pytest.fixture(autouse=True)
def _skip_docker_tests_without_docker(request):
    if request.node.get_closest_marker("docker"):
        problem = request.getfixturevalue("sandbox_problem")
        if problem:
            pytest.skip(problem)


@pytest.mark.docker
def test_a_fixture_gets_a_command_past_the_paramfile_error():
    records = page_records()
    planned = fixtures.plan(records, lambda file: rst.split_lines(PAGE))
    first = by_id(records)["lakeformation/list-permissions.rst#0"]
    without = runner.run_argv(levels.plan_v1(first)[0], SLOW)
    assert levels.classify_v1(without.returncode, without.stderr) == "needs_local_file"

    sandbox.run_v1([first], SLOW, workers=1, files=planned)
    assert first["run"]["outcome"] == "accepted_by_cli", first["run"]["error"]
    assert first["run"]["fixtures"] == ["input.json"]
    assert "ListPermissions" in first["run"]["error"]


@pytest.mark.docker
def test_content_reaches_the_file_byte_for_byte_and_is_never_run():
    read = "import sys; sys.stdout.write(open('sub/dir/in.json', encoding='utf-8').read())"
    wrapped = fixtures.wrap(["python", "-c", read], [Fixture("sub/dir/in.json", HOSTILE, "")])
    result = runner.run_argv(wrapped, SLOW)
    assert result.returncode == 0, result.stderr
    assert result.stdout == HOSTILE
