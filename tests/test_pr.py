"""Fixes on their way out: the block replacement, the branch in a local clone, the PR text,
and the push that waits for a person. Git runs for real on repositories in `tmp_path`;
`gh` is always a fake, and nothing here can reach the network."""

import copy
import dataclasses
import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest

from docproof.agent.approval import GUTTER, WRAPPED
from docproof.agent.audit import AuditLog
from docproof.agent.policy import Policy, Verdict
from docproof.ingest import PARSERS
from docproof.report import pr
from docproof.report.pr import Completed, FixError, Fork, PrError

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "report"
CORPUS = ROOT / "corpora" / "aws-cli" / "awscli" / "examples"
SCHEMA = json.loads(
    (ROOT / "docproof" / "schemas" / "snippet.schema.json").read_text(encoding="utf-8")
)
RST, MD = "widgets/create-widget.rst", "guide.md"
RULE = {"class": "doc_bug", "classify_score": None, "decide_p": None, "rule": "option_not_in_model"}
EVIDENCE = "widgets create-widget (CreateWidget) input: --widget-name widgetName (string)"
TOKEN = "ghp_" + "Zz9" * 12
LINES = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")
FORK = "tester/docs-fork"
BRANCH = "docproof/widgets"


def source(name: str, eol: str = "\n") -> str:
    text = (FIXTURES / name).read_bytes().decode("utf-8")
    assert "\r" not in text
    return text.replace("\n", eol)


def blocks(text: str, name: str) -> dict[str, dict]:
    """The file as `docproof scan` records it, by snippet id."""
    records = PARSERS[Path(name).suffix](text, name)
    for record in records:
        record["target"] = "awscli==1.46.3"
    return {record["id"]: record for record in records}


def fixed(record: dict, new_code: str, level: str | None = "V1", **more) -> dict:
    """The record as `docproof fix` leaves it when the repair was verified."""
    record = copy.deepcopy(record)
    error = "usage: aws [options] <command>\n\nUnknown options: --name, bolt"
    record["run"] = {"level": "V1", "outcome": "rejected_unknown_option", "error": error}
    record["triage"] = dict(RULE)
    record["repair"] = {"status": "fixed", "reason": "", "attempts": 1, "cost": {}}
    record["fix"] = {"code": new_code, "level": level, "evidence": EVIDENCE, "attempts": 1}
    record["fix"]["approved_by"] = None
    record["fix"].update(more)
    return record


def swap(record: dict, old: str, new: str, **more) -> dict:
    assert old in record["code"]
    return fixed(record, record["code"].replace(old, new), **more)


def assert_only_the_block_changed(before: str, after: str, record: dict, new_code: str) -> None:
    """Byte for byte: every line above and below the block is what it was, and the block
    holds the new code with the indentation and line ending of the old one."""
    old_lines, new_lines = LINES.findall(before), LINES.findall(after)
    assert "".join(old_lines) == before and "".join(new_lines) == after
    first = record["source"]["line"] - 1
    old, new = record["code"].split("\n"), new_code.split("\n")
    assert new_lines[:first] == old_lines[:first]
    assert new_lines[first + len(new) :] == old_lines[first + len(old) :]
    block, originals = new_lines[first : first + len(new)], old_lines[first : first + len(old)]
    assert [line.strip() for line in block] == [line.strip() for line in new]

    def ending(line: str) -> str:
        return line[len(line.rstrip("\r\n")) :]

    # A file may mix line endings (one corpus page does): a written line ends like a line
    # the block already had, and the block ends the way it did before.
    known = {ending(line) for line in originals} - {""} or {re.search(r"\r\n|\r|\n", before)[0]}
    assert ending(block[-1]) == ending(originals[-1])
    indent = originals[0][: len(originals[0]) - len(originals[0].lstrip())]
    untouched = [line.rstrip("\r\n") for line in originals]
    for line, code in zip(block[:-1], new[:-1], strict=True):
        assert ending(line) in known
        if code in old:
            assert line.rstrip("\r\n") in untouched
        elif code:
            assert line.startswith(indent)


# Replacing a block in the doc source


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_a_fix_changes_the_lines_that_differ_and_nothing_else(eol):
    text = source(RST, eol)
    record = swap(blocks(text, RST)[f"{RST}#0"], "--name bolt", "--widget-name bolt")
    result = pr.apply_fix(text, record)
    old_line = "        --name bolt \\" + eol
    assert text.count(old_line) == 1
    assert result == text.replace(old_line, "        --widget-name bolt \\" + eol)
    assert_only_the_block_changed(text, result, record, record["fix"]["code"])
    assert result.count(eol) == text.count(eol)
    if eol == "\r\n":
        assert "\n" not in result.replace("\r\n", "")


EDITS = {
    "one line changed": lambda lines: [lines[0] + " --debug", *lines[1:]],
    "a line added at the end": lambda lines: [
        *lines[:-1],
        lines[-1] + " \\",
        "    --region eu-west-1",
    ],
    "a line added in the middle": lambda lines: [lines[0], "    --dry-run \\", *lines[1:]],
    "the last line dropped": lambda lines: lines[:-1] if len(lines) > 1 else [lines[0] + " x"],
    "every line changed": lambda lines: [line + " #" for line in lines],
    "collapsed to one line": lambda lines: [" ".join(line.rstrip("\\ ") for line in lines) + " -v"],
}


@pytest.mark.parametrize("edit", EDITS)
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("name", [RST, MD])
def test_any_edit_of_any_block_leaves_the_rest_of_the_file_alone(name, eol, edit):
    text = source(name, eol)
    records = blocks(text, name)
    assert len(records) >= 5
    for record in records.values():
        new_code = "\n".join(EDITS[edit](record["code"].split("\n")))
        try:
            result = pr.replace_block(text, record, new_code)
        except FixError:
            # Refused because the edit changes what the block is (JSON no longer a
            # command, a line that closes the fence): refusing is the safe answer.
            assert record["kind"] != "command" or record["language"] == "python"
            continue
        assert_only_the_block_changed(text, result, record, new_code)
        again = blocks(result, name)
        assert again[record["id"]]["code"] == new_code
        for other in records.values():
            if other["id"] != record["id"]:
                assert again[other["id"]]["code"] == other["code"]


@pytest.mark.parametrize("name", [RST, MD])
@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_replacing_a_block_with_itself_gives_the_file_back_byte_for_byte(name, eol):
    text = "﻿" + source(name, eol)
    for record in blocks(text, name).values():
        assert pr.replace_block(text, record, record["code"]) == text


def test_a_markdown_fence_inside_a_list_keeps_its_indentation():
    text = source(MD)
    record = swap(
        blocks(text, MD)[f"{MD}#1"], "--name bolt", "--widget-name bolt \\\n    --dry-run"
    )
    result = pr.apply_fix(text, record)
    assert (
        "   aws widgets create-widget \\\n       --widget-name bolt \\\n       --dry-run\n   ```"
        in result
    )
    assert_only_the_block_changed(text, result, record, record["fix"]["code"])


def test_several_fixes_in_one_file_all_apply_though_the_lines_shift():
    text = source(RST, "\r\n")
    records = blocks(text, RST)
    grows = swap(
        records[f"{RST}#0"], "--colour red", "--colour red \\\n    --size 3 \\\n    --dry-run"
    )
    shrinks = fixed(records[f"{RST}#1"], "aws widgets create-widget --from-file widget.json")
    same_size = swap(records[f"{RST}#2"], "--shop-id", "--shop")
    expected = (
        text.replace(
            "--colour red\r\n", "--colour red \\\r\n        --size 3 \\\r\n        --dry-run\r\n"
        )
        .replace(
            "    aws widgets create-widget \\\r\n        --cli-input-json file://widget.json\r\n",
            "    aws widgets create-widget --from-file widget.json\r\n",
        )
        .replace("--shop-id shop-1", "--shop shop-1")
    )
    assert expected != text
    for order in (
        [grows, shrinks, same_size],
        [same_size, grows, shrinks],
        [shrinks, same_size, grows],
    ):
        assert pr.apply_fixes(text, order) == expected
    after = blocks(expected, RST)
    assert [after[key]["code"] for key in after if "output" in key] == [
        records[key]["code"] for key in records if "output" in key
    ]


def test_two_fixes_for_one_snippet_are_refused():
    text = source(RST)
    record = swap(blocks(text, RST)[f"{RST}#0"], "--name", "--widget-name")
    with pytest.raises(FixError, match="two fixes for one snippet"):
        pr.apply_fixes(text, [record, copy.deepcopy(record)])


STALE = {
    "a line was added above": lambda text: "A new first line.\n" + text,
    "the block was already edited": lambda text: text.replace("--name bolt", "--widget-name bolt"),
    "the block lost a line": lambda text: text.replace("        --colour red\n", ""),
    "the block is gone": lambda text: text.replace("aws widgets", "awsx widgets"),
    "the file is empty": lambda text: "",
}


@pytest.mark.parametrize("change", STALE)
def test_a_file_that_changed_since_the_scan_is_refused(change):
    text = source(RST)
    record = swap(blocks(text, RST)[f"{RST}#0"], "--name bolt", "--widget-name bolt")
    with pytest.raises(FixError, match="the file is not what was scanned"):
        pr.apply_fix(STALE[change](text), record)


def test_a_record_that_points_at_the_wrong_place_is_refused():
    text = source(RST)
    record = swap(blocks(text, RST)[f"{RST}#0"], "--name bolt", "--widget-name bolt")
    for wrong in ({"line": 6}, {"line": None}, {"line": 10_000}):
        moved = copy.deepcopy(record)
        moved["source"].update(wrong)
        with pytest.raises(FixError):
            pr.apply_fix(text, moved)
    other = dict(record, id=f"{RST}#7")
    with pytest.raises(FixError):
        pr.apply_fix(text, other)


BAD_FIXES = {
    "no fix section": None,
    "a fix that is not a mapping": "aws widgets create-widget",
    "no code": {"level": "V1"},
    "empty code": {"code": " \n ", "level": "V1"},
    "the same code": {"code": "aws widgets create-widget --name nut --shop-id shop-1\n"},
    "no longer a command": {"code": "echo aws widgets create-widget"},
    "indented more than the block": {"code": "    aws widgets create-widget --name nut"},
}


@pytest.mark.parametrize("name", BAD_FIXES)
def test_a_fix_that_is_missing_or_would_change_what_the_block_is_is_refused(name):
    text = source(RST)
    record = copy.deepcopy(blocks(text, RST)[f"{RST}#2"])
    if BAD_FIXES[name] is not None:
        record["fix"] = BAD_FIXES[name]
    with pytest.raises(FixError):
        pr.apply_fix(text, record)


def test_a_fix_that_would_close_the_fence_is_refused():
    text = source(MD)
    record = fixed(blocks(text, MD)[f"{MD}#0"], "aws widgets list-widgets\n```\n# Injected heading")
    with pytest.raises(FixError, match="more than its own block"):
        pr.apply_fix(text, record)


def test_a_fix_is_cleaned_of_line_endings_and_trailing_blanks_before_it_is_written():
    text = source(RST, "\r\n")
    record = blocks(text, RST)[f"{RST}#2"]
    messy = fixed(record, "\n\naws widgets create-widget --name nut --shop shop-1   \r\n\n")
    result = pr.apply_fix(text, messy)
    assert result == text.replace("--shop-id shop-1", "--shop shop-1")


def test_a_block_that_ends_the_file_without_a_newline_still_does():
    text = "The example. ::\r\n\r\n    aws widgets list-widgets \\\r\n        --max 5"
    record = blocks(text, "list.rst")["list.rst#0"]
    one = pr.apply_fix(text, swap(record, "--max 5", "--max-items 5"))
    assert one == text.replace("--max 5", "--max-items 5") and not one.endswith("\n")
    more = pr.apply_fix(text, swap(record, "--max 5", "--max-items 5 \\\n    --dry-run"))
    assert more.endswith("        --max-items 5 \\\r\n        --dry-run")
    less = pr.apply_fix(text, fixed(record, "aws widgets list-widgets --max-items 5"))
    assert less.endswith("::\r\n\r\n    aws widgets list-widgets --max-items 5")


def test_tabs_and_trailing_blanks_on_untouched_lines_are_kept():
    text = "The example. ::\n\n\taws widgets create-widget \\   \n\t    --name bolt\n\nDone.\n"
    record = blocks(text, "tabs.rst")["tabs.rst#0"]
    assert record["code"] == "aws widgets create-widget \\\n    --name bolt"
    result = pr.apply_fix(text, swap(record, "--name", "--widget-name"))
    assert result == text.replace("--name", "--widget-name")


def test_only_rst_and_markdown_sources_can_be_patched():
    scanned = {"id": "tutorial.pdf#0", "source": {"file": "tutorial.pdf", "line": 3}}
    record = fixed({**scanned, "code": "aws s3 ls", "kind": "command"}, "aws s3 ls --recursive")
    with pytest.raises(FixError, match="not a block of an RST or Markdown file"):
        pr.apply_fix("aws s3 ls\n", record)


# The real corpus, when it is checked out


@pytest.mark.skipif(not CORPUS.is_dir(), reason="corpora/aws-cli is not checked out")
def test_every_block_of_300_corpus_files_round_trips_byte_for_byte(tmp_path):
    files = sorted(CORPUS.rglob("*.rst"))
    sample = files[:: max(len(files) // 320, 1)][:320]
    assert len(sample) >= 300
    commands = 0
    for path in sample:
        copied = tmp_path / "copy.rst"
        shutil.copyfile(path, copied)  # the checkout itself is never written to
        text = copied.read_bytes().decode("utf-8")
        name = path.relative_to(CORPUS).as_posix()
        for record in PARSERS[".rst"](text, name):
            assert pr.replace_block(text, record, record["code"]) == text, record["id"]
            if record["kind"] != "command":
                continue
            commands += 1
            lines = record["code"].split("\n")
            new_code = "\n".join([*lines[:-1], lines[-1] + " --debug"])
            result = pr.replace_block(text, record, new_code)
            assert_only_the_block_changed(text, result, record, new_code)
    assert commands >= 300


# The four doc bugs of the 800-command sample, each with the smallest correct change.
DOC_BUGS = {
    "omics/create-share.rst#0": ("--name ", "--share-name ", 1),
    "lakeformation/get-work-unit-results.rst#0": ("get-work-units", "get-work-unit-results", 1),
    "codecommit/merge-pull-request-by-squash.rst#0": ("--name ", "--author-name ", 1),
    "redshift/accept-reserved-node-exchange.rst#0": (" /\n", " \\\n", 2),
}


@pytest.mark.skipif(not CORPUS.is_dir(), reason="corpora/aws-cli is not checked out")
def test_the_four_known_doc_bugs_are_fixed_in_the_real_files_and_nothing_else_moves(tmp_path):
    clone, _ = make_repos(tmp_path, docs={})
    records = []
    for snippet_id, (old, new, _) in DOC_BUGS.items():
        name = snippet_id.split("#")[0]
        target = clone / "awscli" / "examples" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(CORPUS / name, target)
        text = target.read_bytes().decode("utf-8")
        record = swap(blocks(text, name)[snippet_id], old, new)
        result = pr.apply_fix(text, record)
        assert_only_the_block_changed(text, result, record, record["fix"]["code"])
        assert blocks(result, name)[snippet_id]["code"] == record["fix"]["code"]
        assert result.count("\r\n") == text.count("\r\n")  # CRLF on Windows, LF elsewhere
        records.append(record)
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", "docs: add four pages")
    git(clone, "push", "--quiet", "origin", "main")
    prepared = pr.prepare_branch(
        clone, records, branch="docproof/four", docs_root="awscli/examples"
    )
    assert sorted(prepared.applied) == sorted(DOC_BUGS)
    numstat = git(clone, "diff", "--numstat", prepared.base_sha, prepared.head_sha).split("\n")
    changed = {line.split("\t")[2]: line.split("\t")[:2] for line in numstat if line}
    assert changed == {
        f"awscli/examples/{snippet_id.split('#')[0]}": [str(n), str(n)]
        for snippet_id, (_, _, n) in DOC_BUGS.items()
    }


# Git repositories for the tests


TEMPLATES: dict = {}  # repositories built once and copied for each test: git is slow to start


@pytest.fixture(autouse=True)
def isolated(tmp_path, tmp_path_factory, monkeypatch):
    """No global git configuration and no real token: the tests bring their own."""
    config = tmp_path / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    if "root" not in TEMPLATES:
        TEMPLATES["root"] = tmp_path_factory.mktemp("pr-templates")


def git(cwd: Path, *arguments: str) -> str:
    done = subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def build_repos(where: Path, docs: dict[str, str]) -> tuple[Path, Path]:
    fork, clone = where / "fork.git", where / "clone"
    git(where, "init", "--quiet", "--bare", "--initial-branch=main", str(fork))
    git(where, "clone", "--quiet", str(fork), str(clone))
    for key, value in (
        ("user.name", "Test Writer"),
        ("user.email", "writer@example.com"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
    ):
        git(clone, "config", key, value)  # local to the clone, never global
    git(clone, "checkout", "--quiet", "-B", "main")
    (clone / "README.md").write_bytes(b"# Docs\n")
    for name, text in docs.items():
        path = clone / "docs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", "docs: add the widget pages")
    git(clone, "push", "--quiet", "origin", "main")
    return clone, fork


def copy_repos(template: str, where: Path) -> tuple[Path, Path]:
    fork, clone = where / "fork.git", where / "clone"
    shutil.copytree(TEMPLATES["root"] / template / "fork.git", fork)
    shutil.copytree(TEMPLATES["root"] / template / "clone", clone)
    git(clone, "remote", "set-url", "origin", str(fork))
    return clone, fork


def make_repos(tmp_path: Path, docs: dict[str, str] | None = None) -> tuple[Path, Path]:
    """A bare repository standing in for the fork, and a clone of it with the docs pushed."""
    if docs is not None:
        return build_repos(tmp_path, docs)
    if "fresh" not in TEMPLATES:
        (TEMPLATES["root"] / "fresh").mkdir()
        build_repos(TEMPLATES["root"] / "fresh", {RST: source(RST), MD: source(MD, "\r\n")})
        TEMPLATES["fresh"] = True
    return copy_repos("fresh", tmp_path)


def prepared_repos(tmp_path: Path) -> tuple[Path, Path, list[dict], pr.Prepared]:
    """The same, with the three fixes already committed on their branch."""
    if "prepared" not in TEMPLATES:
        (TEMPLATES["root"] / "prepared").mkdir()
        clone, _ = make_repos(TEMPLATES["root"] / "prepared")
        records = fixes_for(clone)
        prepared = pr.prepare_branch(clone, records, branch=BRANCH, docs_root="docs")
        TEMPLATES["prepared"] = (records, prepared)
    clone, fork = copy_repos("prepared", tmp_path)
    records, prepared = TEMPLATES["prepared"]
    return clone, fork, copy.deepcopy(records), dataclasses.replace(prepared, clone=clone)


def fixes_for(clone: Path) -> list[dict]:
    """Three verified fixes in two files, as records."""
    rst = blocks((clone / "docs" / RST).read_bytes().decode("utf-8"), RST)
    md = blocks((clone / "docs" / MD).read_bytes().decode("utf-8"), MD)
    return [
        swap(rst[f"{RST}#0"], "--name bolt", "--widget-name bolt"),
        swap(rst[f"{RST}#2"], "--shop-id", "--shop"),
        swap(md[f"{MD}#1"], "--name bolt", "--widget-name bolt"),
    ]


def subcommand(argv: list[str]) -> str:
    rest = argv[1:]
    while rest and rest[0] == "-c":
        rest = rest[2:]
    return rest[0] if rest else ""


class Run:
    """The runner the code under test gets. Git works on the local repositories for real;
    `gh` is recorded and answered from a script; a canned answer replaces a git command."""

    def __init__(self, gh: Completed | None = None, canned: dict[str, Completed] | None = None):
        self.calls: list[list[str]] = []
        self.bodies: list[str] = []
        self.gh = gh or Completed(0, f"https://github.com/{FORK}/pull/7\n", "")
        self.canned = canned or {}

    def __call__(self, argv, cwd=None) -> Completed:
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "gh":
            body_file = Path(argv[argv.index("--body-file") + 1])
            self.bodies.append(body_file.read_bytes().decode("utf-8"))
            return self.gh
        if subcommand(argv) in self.canned:
            return self.canned[subcommand(argv)]
        assert "github.com" not in " ".join(argv), "a test must never reach the network"
        return pr.run_command(argv, cwd)

    def ran(self, name: str) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "git" and subcommand(call) == name]

    @property
    def gh_calls(self) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "gh"]


class Terminal:
    """Scripted answers in, everything shown out. An answer that is an exception is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.shown: list[str] = []

    def read(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def write(self, text: str) -> None:
        self.shown.append(text)

    @property
    def screen(self) -> str:
        return "\n".join(self.shown)


class Setup:
    """Everything one push test needs: repositories, records, a prepared branch, the real
    policy file, an audit log in `tmp_path` and a scripted terminal."""

    def __init__(self, tmp_path: Path, *answers, run: Run | None = None, prepare: bool = True):
        self.tmp_path = tmp_path
        if prepare:
            self.clone, self.fork_path, self.records, self.prepared = prepared_repos(tmp_path)
        else:
            self.clone, self.fork_path = make_repos(tmp_path)
            self.records, self.prepared = fixes_for(self.clone), None
        self.run = run or Run()
        self.terminal = Terminal(*answers)
        self.policy = Policy.load(ROOT / "policy.yaml")
        self.audit_path = tmp_path / "audit" / "actions.jsonl"
        self.fork = Fork(FORK, base="main", url=str(self.fork_path))

    def open(self, **changes) -> pr.PrOutcome:
        arguments = {
            "fork": self.fork,
            "policy": self.policy,
            "audit": AuditLog(self.audit_path),
            "read": self.terminal.read,
            "write": self.terminal.write,
            "run": self.run,
        }
        arguments.update(changes)
        return pr.open_pull_request(self.prepared, self.records, **arguments)

    def audit(self) -> list[dict]:
        if not self.audit_path.is_file():
            return []
        text = self.audit_path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def fork_branches(self) -> dict[str, str]:
        listed = git(self.fork_path, "for-each-ref", "--format=%(refname:short) %(objectname)")
        return dict(line.split() for line in listed.splitlines())

    def nothing_left_the_machine(self) -> bool:
        main = git(self.clone, "rev-parse", "origin/main")
        return (
            self.fork_branches() == {"main": main} and not self.run.ran("push") + self.run.gh_calls
        )


# Preparing the branch


def test_the_branch_holds_one_commit_per_file_with_only_the_fixes(tmp_path):
    setup = Setup(tmp_path)
    prepared, clone = setup.prepared, setup.clone
    assert prepared.branch == BRANCH and git(clone, "branch", "--show-current") == BRANCH
    assert prepared.files == (f"docs/{RST}", f"docs/{MD}")
    assert prepared.applied == (f"{RST}#0", f"{RST}#2", f"{MD}#1") and prepared.skipped == {}
    assert len(prepared.commits) == 2 and prepared.commits[-1] == prepared.head_sha
    assert prepared.base_sha == git(clone, "rev-parse", "main")
    assert git(clone, "status", "--porcelain") == ""
    numstat = git(clone, "diff", "--numstat", prepared.base_sha, prepared.head_sha)
    assert numstat.split("\n") == [f"1\t1\tdocs/{MD}", f"2\t2\tdocs/{RST}"]
    assert (
        prepared.diff
        == pr.run_command(
            ["git", "diff", "--no-color", "--no-ext-diff", prepared.base_sha, prepared.head_sha],
            clone,
        ).stdout
    )
    assert "+        --widget-name bolt \\" in prepared.diff
    # The Markdown page was CRLF and still is, in every line.
    page = (clone / "docs" / MD).read_bytes()
    assert page.count(b"\r\n") == page.count(b"\n") == source(MD).count("\n")
    assert setup.nothing_left_the_machine()


def test_commit_messages_are_conventional_and_carry_no_trailers(tmp_path):
    setup = Setup(tmp_path)
    for sha in setup.prepared.commits:
        message = git(setup.clone, "log", "-1", "--format=%B", sha)
        subject = message.split("\n")[0]
        assert re.fullmatch(r"docs: fix (the example|\d+ examples) in docs/[\w./-]+", subject)
        assert len(subject) <= 72 and message.split("\n")[1] == ""
        assert git(setup.clone, "log", "-1", "--format=%(trailers)", sha) == ""
        for word in ("co-authored", "signed-off", "generated", "claude", "assistant", " ai "):
            assert word not in message.lower()
        assert (
            git(setup.clone, "log", "-1", "--format=%an <%ae>", sha)
            == "Test Writer <writer@example.com>"
        )
    first = git(setup.clone, "log", "-1", "--format=%B", setup.prepared.commits[0])
    assert first.startswith(f"docs: fix 2 examples in docs/{RST}\n\n")
    assert f'Snippet {RST}#0 failed with "Unknown options: --name, bolt".' in first
    assert "verified at V1: the tool accepted it with networking off" in first


def test_a_long_path_still_gives_a_subject_under_72_characters():
    name = "a-very-long-directory-name/another-long-directory/" + "create-something-" * 3 + "x.rst"
    record = fixed({"id": f"{name}#0", "source": {"file": name, "line": 1}, "code": "a"}, "b")
    for count in (1, 3):
        subject, body = pr.commit_message(name, [record] * count)
        assert len(subject) <= 72 and subject.startswith("docs: fix ")
        assert "\n\n" in body or count == 1
    hostile = fixed({"id": "x.rst#0", "code": "a", "source": {"line": 1}}, "b")
    hostile["run"]["error"] = "boom\nCo-authored-by: Mallory <m@example.com>\n\nSigned-off-by: x"
    subject, body = pr.commit_message("x\ny.rst", [hostile])
    assert "\n" not in subject and "\n" not in body  # one paragraph, so nothing reads as a trailer
    assert "Co-authored-by" not in body


def test_only_verified_fixes_for_triaged_doc_bugs_are_committed(tmp_path):
    clone, _ = make_repos(tmp_path)
    good, second, third = fixes_for(clone)
    second["fix"]["level"] = None  # nothing verified it
    third["triage"] = {"class": "needs_fixture", "rule": "missing_paramfile"}  # rule 1
    rst = blocks(source(RST), RST)
    handed_over = fixed(rst[f"{RST}#1"], "aws widgets create-widget --from-file w.json")
    handed_over["repair"] = {"status": "needs_human", "reason": "3 proposals rejected"}
    no_fix = copy.deepcopy(rst[f"{RST}#1"])
    prepared = pr.prepare_branch(
        clone, [good, second, third, handed_over, no_fix], branch=BRANCH, docs_root="docs"
    )
    assert prepared.applied == (f"{RST}#0",)
    assert prepared.skipped == {
        f"{RST}#2": "can't verify: a fix was proposed but nothing verified it",
        f"{MD}#1": "needs a person: a fix exists but triage did not call it a doc bug",
        f"{RST}#1": "can't verify: a fix was proposed but nothing verified it",
    }
    assert git(clone, "diff", "--numstat", "main", BRANCH) == f"1\t1\tdocs/{RST}"


def test_a_file_that_changed_since_the_scan_is_skipped_whole(tmp_path):
    clone, _ = make_repos(tmp_path)
    records = fixes_for(clone)
    page = clone / "docs" / RST
    page.write_bytes(b"A line that was not there.\n" + page.read_bytes())
    git(clone, "commit", "--quiet", "-am", "docs: a new first line")
    git(clone, "push", "--quiet", "origin", "main")
    prepared = pr.prepare_branch(clone, records, branch=BRANCH, docs_root="docs")
    assert prepared.applied == (f"{MD}#1",)
    assert set(prepared.skipped) == {f"{RST}#0", f"{RST}#2"}
    assert "the file is not what was scanned" in prepared.skipped[f"{RST}#0"]


NOTHING_TO_COMMIT = {
    "no record has a fix": lambda records: [dict(r, fix=None) for r in records],
    "no fix is verified": lambda records: [
        dict(r, fix=dict(r["fix"], level="V0")) for r in records
    ],
    "the docs are not where they should be": lambda records: [
        dict(r, source=dict(r["source"], file="missing/" + r["source"]["file"])) for r in records
    ],
    "the paths leave the clone": lambda records: [
        dict(r, source=dict(r["source"], file="../../" + r["source"]["file"])) for r in records
    ],
    "the source is a pdf": lambda records: [
        dict(r, source=dict(r["source"], file="tutorial.pdf")) for r in records
    ],
}


@pytest.mark.parametrize("name", NOTHING_TO_COMMIT)
def test_with_nothing_to_commit_no_branch_is_made(tmp_path, name):
    clone, _ = make_repos(tmp_path)
    records = NOTHING_TO_COMMIT[name](fixes_for(clone))
    with pytest.raises(PrError, match="no verified fix to commit"):
        pr.prepare_branch(clone, records, branch=BRANCH, docs_root="docs")
    assert git(clone, "branch", "--format=%(refname:short)") == "main"
    assert git(clone, "status", "--porcelain") == ""


def test_a_path_cannot_reach_a_file_outside_the_clone(tmp_path):
    clone, _ = make_repos(tmp_path)
    outside = tmp_path / "outside.rst"
    outside.write_bytes(source(RST).encode("utf-8"))
    record = swap(blocks(source(RST), RST)[f"{RST}#0"], "--name bolt", "--widget-name bolt")
    for file in ("../../outside.rst", str(outside), outside.as_posix()):
        aimed = dict(record, source=dict(record["source"], file=file))
        with pytest.raises(PrError, match="no verified fix to commit"):
            pr.prepare_branch(clone, [aimed], branch=BRANCH, docs_root="docs")
    assert outside.read_bytes() == source(RST).encode("utf-8")


def test_a_working_copy_with_uncommitted_changes_is_left_alone(tmp_path):
    clone, _ = make_repos(tmp_path)
    records = fixes_for(clone)
    (clone / "README.md").write_bytes(b"# Docs, edited by hand\n")
    with pytest.raises(PrError, match="uncommitted changes"):
        pr.prepare_branch(clone, records, branch=BRANCH, docs_root="docs")
    assert git(clone, "branch", "--show-current") == "main"
    assert (clone / "README.md").read_bytes() == b"# Docs, edited by hand\n"


@pytest.mark.parametrize(
    "branch", ["main", "master", "develop", "Main", "", "-f", "a..b", "a b", "x.lock", "x/", None]
)
def test_a_branch_name_that_is_shared_or_unusable_is_refused(tmp_path, branch):
    clone, _ = make_repos(tmp_path)
    with pytest.raises(PrError):
        pr.prepare_branch(clone, fixes_for(clone), branch=branch, docs_root="docs")
    assert git(clone, "branch", "--show-current") == "main"


def test_a_branch_that_already_exists_is_not_reused(tmp_path):
    setup = Setup(tmp_path)
    git(setup.clone, "checkout", "--quiet", "main")
    with pytest.raises(PrError, match="git switch failed"):
        pr.prepare_branch(setup.clone, fixes_for(setup.clone), branch=BRANCH, docs_root="docs")


def test_a_directory_that_is_not_a_repository_is_an_error(tmp_path):
    with pytest.raises(PrError, match="git status failed"):
        pr.prepare_branch(tmp_path, [], branch=BRANCH)


# The PR text


def spans_removed(line: str) -> str:
    """A line of Markdown with its code spans cut out, as CommonMark finds them."""
    out, i = [], 0
    while i < len(line):
        if line[i] != "`":
            out.append(line[i])
            i += 1
            continue
        run = len(line[i:]) - len(line[i:].lstrip("`"))
        close = re.search(rf"(?<!`)`{{{run}}}(?!`)", line[i + run :])
        if close is None:
            out.append(line[i : i + run])
            i += run
        else:
            i += run + close.end()
    return "".join(out)


def cells(row: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", row.strip())[1:-1]]


def table_rows(body: str) -> list[list[str]]:
    return [cells(line) for line in body.splitlines() if line.startswith("|")][2:]


def test_the_body_has_one_row_per_fix_with_the_evidence(tmp_path):
    clone, _ = make_repos(tmp_path)
    records = fixes_for(clone)
    body = pr.build_pr_body(records)
    rows = table_rows(body)
    assert len(rows) == 3 and all(len(row) == 7 for row in rows)
    snippet, wrong, change, verified, evidence, before, after = rows[0]
    assert snippet == f"`{RST}#0` (line 5)"
    assert wrong == "`Unknown options: --name, bolt`"
    assert change == "`- --name bolt \\`<br>`+ --widget-name bolt \\`"
    assert verified == "V1: the tool accepted it with networking off; no request reached a service"
    assert evidence == f"`{EVIDENCE}`"
    assert (before, after) == ("`V1 rejected_unknown_option`", "`V1 passed`")
    assert "3 documentation examples that" in body and "Checked against `awscli==1.46.3`." in body
    assert "## Not in this PR" not in body
    for word in ("generated", "claude", "assistant", "co-authored", "🤖"):
        assert word not in body.lower()


def test_the_run_after_the_fix_is_quoted_when_the_record_has_it(tmp_path):
    clone, _ = make_repos(tmp_path)
    record = fixes_for(clone)[0]
    record["fix"]["run"] = {"level": "V1", "outcome": "accepted_by_cli"}
    assert table_rows(pr.build_pr_body([record]))[0][6] == "`V1 accepted_by_cli`"


@pytest.mark.parametrize("claimed", ["V1", "V2", "V3"])
def test_the_body_never_labels_a_fix_above_the_level_it_was_verified_at(tmp_path, claimed):
    clone, _ = make_repos(tmp_path)
    record = fixes_for(clone)[0]
    record["fix"]["level"] = claimed
    runs = [
        {"level": "V1", "outcome": "accepted_by_cli", "error": ""},
        {"level": "V2", "outcome": "emulator_error", "error": "no such API"},
    ]
    record["verify"] = {"level": "V1", "runs": runs}
    row = table_rows(pr.build_pr_body([record]))[0]
    assert row[3].startswith("V1: ") and row[6] == "`V1 accepted_by_cli`"
    assert not re.search(r"V[23]", row[3])
    runs[1] = {"level": "V2", "outcome": "executed", "error": ""}
    record["verify"] = {"level": "V2", "runs": runs}
    row = table_rows(pr.build_pr_body([record]))[0]
    expected = "V1" if claimed == "V1" else "V2"  # never above the claim or the rerun
    assert row[3].startswith(f"{expected}: ")
    # The scan's own V2 run of the broken snippet says nothing about the fix.
    record["v2"] = {"level": "V2", "outcome": "executed", "error": "", "output": "{}"}
    del record["verify"]
    record["fix"]["level"] = "V1"
    assert table_rows(pr.build_pr_body([record]))[0][3].startswith("V1: ")


def test_a_fix_that_was_not_verified_is_listed_as_cant_verify_never_as_fixed(tmp_path):
    clone, _ = make_repos(tmp_path)
    good, no_level, only_parses = fixes_for(clone)
    no_level["fix"]["level"] = None
    only_parses["fix"]["level"] = "V0"
    wrong_class = copy.deepcopy(good)
    wrong_class.update(id="other.rst#0", triage={"class": "placeholder", "rule": "example_value"})
    wrong_class["fix"]["approved_by"] = "Robin 2026-12-05T10:00:00Z"
    body = pr.build_pr_body([good, no_level, only_parses, wrong_class])
    assert len(table_rows(body)) == 1 and "1 documentation example that" in body
    table, listed = body.split("## Not in this PR")
    for record in (no_level, only_parses, wrong_class):
        assert record["id"] not in table
    assert f"- `{RST}#2`: can't verify `a fix was proposed but nothing verified it`" in listed
    assert f"- `{MD}#1`: can't verify `the proposed fix parses (V0) but no run took it`" in listed
    assert (
        "- `other.rst#0`: needs a person `a fix exists but triage did not call it a doc bug`"
        in listed
    )
    assert "fixed" not in listed


def test_only_the_committed_fixes_get_a_row(tmp_path):
    clone, _ = make_repos(tmp_path)
    records = fixes_for(clone)
    body = pr.build_pr_body(records, included=[f"{RST}#0"])
    assert len(table_rows(body)) == 1
    assert f"- `{RST}#2`: proposed fix awaiting approval (V1)" in body


HOSTILE = (
    "Unknown options: | pipe || `tick` ``two`` @octocat [link](https://evil.example) "
    "<img src=x onerror=alert(1)> https://evil.example/x #1 **bold** \\| end\\\n"
    "| new | row | of | the | table | x | y |\n\n## A heading\n\x1b[31m<!-- comment"
)


def test_text_from_the_docs_cannot_break_the_table_link_or_mention_anyone(tmp_path):
    clone, _ = make_repos(tmp_path)
    good, hostile, unverified = fixes_for(clone)
    hostile["run"]["error"] = HOSTILE
    hostile["run"]["outcome"] = "rejected|`@octocat`"
    hostile["fix"]["evidence"] = HOSTILE
    hostile["fix"]["code"] = hostile["code"] + " # @octocat | `x` [l](https://evil.example)"
    hostile["target"] = "awscli==1.46.3 @octocat"
    unverified["repair"] = {"status": "needs_human", "reason": HOSTILE}
    del unverified["fix"]["level"]
    body = pr.build_pr_body([good, hostile, unverified])
    assert len(table_rows(body)) == 2 and all(len(row) == 7 for row in table_rows(body))
    assert [line for line in body.splitlines() if line.startswith("#")] == [
        "## What this changes",
        "## Not in this PR",
    ]
    for line in body.splitlines():
        bare = spans_removed(line)
        for unsafe in ("@", "evil.example", "<img", "<!--", "[link]", "[l]", "**bold**", "http"):
            assert unsafe not in bare, line
        assert "\x1b" not in line
    assert pr.pr_title([hostile]).isprintable()


def test_the_title_is_conventional_and_short(tmp_path):
    clone, _ = make_repos(tmp_path)
    records = fixes_for(clone)
    assert pr.pr_title(records[:1]) == f"docs: fix the example in {RST}"
    assert pr.pr_title(records) == "docs: fix 3 broken examples in 2 files"
    long = dict(records[0], source={"file": "d/" * 40 + "x.rst", "line": 5})
    assert pr.pr_title([long]) == "docs: fix one broken example"


# Where a push may go


SAME_FORK = [
    f"https://github.com/{FORK}.git",
    f"https://github.com/{FORK}",
    f"https://github.com/{FORK}/",
    "https://github.com/Tester/Docs-Fork.git",
    f"git@github.com:{FORK}.git",
    f"ssh://git@github.com/{FORK}.git",
    f"https://x-access-token:{TOKEN}@github.com/{FORK}.git",
]


@pytest.mark.parametrize("url", SAME_FORK)
def test_every_spelling_of_the_forks_url_is_the_fork(url):
    pr.check_destination(url, Fork(FORK))
    assert pr.repo_of(url) == FORK


ELSEWHERE = {
    "upstream over https": ("https://github.com/aws/aws-cli.git", Fork(FORK), "upstream"),
    "upstream over ssh": ("git@github.com:aws/aws-cli.git", Fork(FORK), "upstream"),
    "upstream in capitals": ("https://github.com/AWS/AWS-CLI", Fork(FORK), "upstream"),
    "upstream as the configured fork": (
        "https://github.com/aws/aws-cli.git",
        Fork("aws/aws-cli"),
        "upstream",
    ),
    "upstream configured with .git": (
        f"https://github.com/{FORK}",
        Fork("AWS/aws-cli.git"),
        "upstream",
    ),
    "another repository": ("https://github.com/someone/else.git", Fork(FORK), "not the configured"),
    "the same name under another owner": (
        "https://github.com/mallory/docs-fork.git",
        Fork(FORK),
        "not the configured",
    ),
    "another host": (
        "https://gitlab.example/tester/docs-fork.git",
        Fork(FORK),
        "not the configured",
    ),
    "a lookalike host": (
        "https://github.com.evil.example/tester/docs-fork",
        Fork(FORK),
        "not the configured",
    ),
    "github in the path": (
        "https://evil.example/github.com/tester/docs-fork",
        Fork(FORK),
        "not the configured",
    ),
    "a path under the fork": (
        f"https://github.com/{FORK}/../../aws/aws-cli",
        Fork(FORK),
        "not the",
    ),
    "a local path nobody configured": ("/srv/git/fork.git", Fork(FORK), "not the configured"),
    "nothing": ("", Fork(FORK), "not the configured"),
    "a fork that is not owner/name": (
        f"https://github.com/{FORK}",
        Fork("docs-fork"),
        "owner/name",
    ),
    "a fork with a path": (f"https://github.com/{FORK}", Fork("a/b/c"), "owner/name"),
    "a fork written with .git": (f"https://github.com/{FORK}", Fork(FORK + ".git"), "without .git"),
    "no fork": (f"https://github.com/{FORK}", Fork(""), "owner/name"),
    "a fork that is not text": (f"https://github.com/{FORK}", Fork(None), "owner/name"),
    "a mirror url that is another github repository": (
        "https://github.com/someone/else.git",
        Fork(FORK, url="https://github.com/someone/else.git"),
        "not the configured",
    ),
}


@pytest.mark.parametrize("name", ELSEWHERE)
def test_a_destination_that_is_not_the_configured_fork_is_refused(name):
    url, fork, why = ELSEWHERE[name]
    with pytest.raises(pr.DestinationError, match=why):
        pr.check_destination(url, fork)


def test_the_repository_the_docs_were_scanned_from_is_never_the_destination():
    scanned = [{"source": {"repo": "Tester/Docs-Fork", "line": 5}}]
    with pytest.raises(pr.DestinationError, match="where the docs were scanned from"):
        pr.check_destination(f"https://github.com/{FORK}", Fork(FORK), scanned)
    pr.check_destination(
        f"https://github.com/{FORK}", Fork(FORK), [{"source": {"repo": "aws/aws-cli"}}]
    )


def test_a_local_mirror_counts_only_when_it_is_the_one_configured(tmp_path):
    mirror, other = tmp_path / "fork.git", tmp_path / "other.git"
    mirror.mkdir()
    other.mkdir()
    pr.check_destination(str(mirror), Fork(FORK, url=str(mirror)))
    pr.check_destination(mirror.as_posix(), Fork(FORK, url=str(mirror)))
    with pytest.raises(pr.DestinationError):
        pr.check_destination(str(other), Fork(FORK, url=str(mirror)))
    with pytest.raises(pr.DestinationError, match="upstream"):
        pr.check_destination(str(mirror), Fork("aws/aws-cli", url=str(mirror)))
    with pytest.raises(pr.DestinationError):
        pr.check_destination("https://github.com/aws/aws-cli", Fork(FORK, url=str(mirror)))


def test_a_refused_destination_does_not_show_the_login_in_its_url():
    with pytest.raises(pr.DestinationError) as caught:
        pr.check_destination(f"https://robin:{TOKEN}@github.com/someone/else.git", Fork(FORK))
    assert TOKEN not in str(caught.value) and "[masked]@github.com/someone/else.git" in str(
        caught.value
    )


# Pushing and opening the PR


def test_an_approved_push_reaches_the_fork_and_opens_the_pr_there(tmp_path):
    setup = Setup(tmp_path, "Robin Maintainer", "yes")
    outcome = setup.open()
    prepared = setup.prepared
    assert (outcome.status, outcome.pushed, outcome.reason) == ("opened", True, "")
    assert outcome.url == f"https://github.com/{FORK}/pull/7"
    assert outcome.approval.approved and outcome.approval.approver == "Robin Maintainer"
    # The fork got exactly the prepared commit on the new branch, and main did not move.
    assert setup.fork_branches() == {"main": prepared.base_sha, BRANCH: prepared.head_sha}
    (push,) = setup.run.ran("push")
    assert push[-1] == f"{prepared.head_sha}:refs/heads/{BRANCH}"
    assert Path(push[-2]).resolve() == setup.fork_path.resolve() and "--force" not in push
    (gh,) = setup.run.gh_calls
    assert gh[:7] == ["gh", "pr", "create", "--repo", FORK, "--head", BRANCH]
    assert gh[7:9] == ["--title", "docs: fix 3 broken examples in 2 files"]
    assert gh[9] == "--body-file" and gh[11:] == ["--base", "main"]
    assert setup.run.bodies == [pr.build_pr_body(setup.records, prepared.applied)]
    assert not Path(gh[10]).exists()  # the temporary body file is gone


def test_the_records_say_who_approved_and_where_the_pr_is(tmp_path):
    setup = Setup(tmp_path, "Robin Maintainer", "yes")
    untouched = copy.deepcopy(blocks(source(RST), RST)[f"{RST}#1"])
    setup.records.append(untouched)
    outcome = setup.open()
    stamp = f"Robin Maintainer {outcome.approval.time}"
    for record in setup.records[:3]:
        assert record["fix"]["approved_by"] == stamp
        assert record["pr"] == {
            "status": "opened",
            "repo": FORK,
            "branch": BRANCH,
            "commit": setup.prepared.head_sha,
            "reason": "",
            "url": outcome.url,
            "approver": "Robin Maintainer",
            "time": outcome.approval.time,
        }
        jsonschema.validate(record, SCHEMA)
    assert "pr" not in setup.records[3] and "fix" not in setup.records[3]


def test_the_audit_log_shows_the_ask_the_answer_the_push_and_the_pr(tmp_path):
    setup = Setup(tmp_path, "Robin Maintainer", "yes")
    outcome = setup.open()
    logged = setup.audit()
    assert [(line["tool"], line["decision"]) for line in logged] == [
        ("push_branch", "ask"),
        ("open_pr", "ask"),
        ("push_branch", "ask"),
        ("open_pr", "ask"),
        ("push_branch", "ask"),
        ("open_pr", "ask"),
    ]
    stamp = f"Robin Maintainer {outcome.approval.time} approved"
    assert [line["approver"] for line in logged] == [None, None, stamp, stamp, stamp, stamp]
    assert [line["result"] for line in logged] == [
        None,
        None,
        "approved",
        "approved",
        f"pushed {setup.prepared.head_sha[:12]} to {FORK} {BRANCH}",
        f"opened {outcome.url}",
    ]
    assert {line["tool_use_id"] for line in logged} == {outcome.approval.id}
    assert len({line["args_hash"] for line in logged}) == 1  # one thing asked, approved and done
    assert {line["rule"] for line in logged} == {"ask.tool"}
    for line in logged[:4]:  # each action with the policy's own reason for asking
        assert (
            line["reason"] == f"{line['tool']} changes a shared system; a person must approve it."
        )


def test_the_person_is_shown_exactly_what_will_be_pushed_and_where(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes")
    setup.open()
    screen = setup.terminal.screen
    assert "Action:       push_branch, open_pr" in screen
    assert f"Destination:  {FORK} (" in screen and f"), branch {BRANCH}, PR into main" in screen
    assert "Verified at:  V1 (3 fixes)" in screen
    assert f"head {setup.prepared.head_sha[:12]}" in screen
    # Quoted text sits behind a gutter, and a line wider than the terminal is cut in pieces.
    quoted: list[str] = []
    for line in screen.split("\n"):
        if line.startswith(GUTTER):
            quoted.append(line[len(GUTTER) :])
        elif line.startswith(WRAPPED):
            quoted[-1] += line[len(WRAPPED) :]
    assert "PR title: docs: fix 3 broken examples in 2 files" in quoted
    shown = iter(quoted)
    for line in setup.prepared.diff.splitlines():
        assert line in shown  # every line of the diff, whole and in order
    assert f"{RST}#0: {EVIDENCE}" in quoted
    assert f"{RST}#0 was: Unknown options: --name, bolt" in quoted
    assert len(setup.terminal.prompts) == 2  # the name and one question for both actions
    assert setup.terminal.prompts[1].startswith(f"Approve push_branch, open_pr to {FORK} (")


def test_a_name_passed_in_is_recorded_and_only_the_answer_is_asked(tmp_path):
    setup = Setup(tmp_path, "yes")
    outcome = setup.open(approver="Robin")
    assert outcome.status == "opened" and len(setup.terminal.prompts) == 1
    assert setup.records[0]["fix"]["approved_by"] == f"Robin {outcome.approval.time}"


NOT_APPROVED = {
    "no": (("Robin", "no"), "the person declined"),
    "an empty answer": (("Robin", ""), "no answer was given"),
    "an unclear answer": (("Robin", "y"), "the answer was not a clear yes"),
    "a yes with more": (("Robin", "yes, go"), "the answer was not a clear yes"),
    "the end of input": (("Robin",), "the input ended before an answer"),
    "no input at all": ((), "the input ended before an answer"),
    "no name": (("", "yes"), "no name was given"),
    "an interrupt": (("Robin", KeyboardInterrupt()), "the prompt was interrupted"),
    "an error in the prompt": (("Robin", OSError("gone")), "the prompt failed (OSError)"),
}


@pytest.mark.parametrize("name", NOT_APPROVED)
def test_without_a_clear_yes_nothing_leaves_the_machine_and_the_records_say_so(tmp_path, name):
    answers, reason = NOT_APPROVED[name]
    setup = Setup(tmp_path, *answers)
    outcome = setup.open()
    assert (outcome.status, outcome.pushed, outcome.url) == ("declined", False, None)
    assert outcome.reason == reason
    assert setup.nothing_left_the_machine()
    for record in setup.records:
        assert record["fix"]["approved_by"] is None
        assert record["pr"]["status"] == "declined" and record["pr"]["reason"] == reason
        assert record["pr"]["url"] is None
        jsonschema.validate(record, SCHEMA)
    logged = setup.audit()
    assert [line["result"] for line in logged] == [None, None] + [f"not approved: {reason}"] * 2
    assert all(line["approver"].endswith(" declined") for line in logged[2:])


def test_an_earlier_approval_does_not_survive_a_later_no(tmp_path):
    setup = Setup(tmp_path, "Robin", "no")
    for record in setup.records:
        record["fix"]["approved_by"] = "Robin 2026-12-01T09:00:00Z"
    assert setup.open().status == "declined"
    assert [record["fix"]["approved_by"] for record in setup.records] == [None] * 3


def test_without_a_terminal_nothing_is_pushed(tmp_path, monkeypatch):
    setup = Setup(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("Robin\nyes\n"))
    outcome = setup.open(read=None, write=None)
    assert outcome.status == "declined" and outcome.reason == "there is no terminal to ask on"
    assert setup.nothing_left_the_machine()


def test_an_audit_log_that_cannot_be_written_stops_the_push(tmp_path, capsys):
    setup = Setup(tmp_path, "Robin", "yes")
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    outcome = setup.open(audit=AuditLog(blocker / "actions.jsonl"))
    assert outcome.status == "declined"
    assert outcome.reason == "the audit log could not be written, so nothing was asked"
    assert setup.terminal.prompts == [] and setup.nothing_left_the_machine()
    capsys.readouterr()


class FailsAfter:
    """An audit log that stops taking lines after `good` of them."""

    def __init__(self, good: int):
        self.good, self.written = good, []

    def write(self, **line):
        if len(self.written) >= self.good:
            raise OSError("disk full")
        self.written.append(line)
        return line


def test_a_yes_that_cannot_be_logged_pushes_nothing(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes")
    outcome = setup.open(audit=FailsAfter(2))
    assert outcome.status == "declined"
    assert outcome.reason == "the answer could not be written to the audit log"
    assert setup.nothing_left_the_machine()


def test_a_push_that_cannot_be_logged_opens_no_pr(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes")
    outcome = setup.open(audit=FailsAfter(4))
    assert (outcome.status, outcome.pushed) == ("pr_failed", True)
    assert "could not be written to the audit log" in outcome.reason
    assert setup.run.gh_calls == [] and BRANCH in setup.fork_branches()


def remote_is(url: str) -> Run:
    return Run(canned={"remote": Completed(0, url + "\n", "")})


@pytest.mark.parametrize(
    ("url", "fork", "why"),
    [
        ("https://github.com/aws/aws-cli.git", Fork(FORK, base="main"), "aws/aws-cli is upstream"),
        ("git@github.com:aws/aws-cli.git", Fork("aws/aws-cli", base="develop"), "is upstream"),
        ("https://github.com/someone/else.git", Fork(FORK, base="main"), "not the configured fork"),
        (f"https://github.com/{FORK}.git", Fork("someone/else", base="main"), "not the configured"),
    ],
)
def test_a_push_that_would_not_go_to_the_fork_is_blocked_before_anyone_is_asked(
    tmp_path, url, fork, why
):
    setup = Setup(tmp_path, "Robin", "yes", run=remote_is(url))
    outcome = setup.open(fork=fork)
    assert outcome.status == "blocked" and why in outcome.reason
    assert setup.terminal.prompts == [] and setup.terminal.shown == []
    assert setup.nothing_left_the_machine()
    (line,) = setup.audit()
    assert (line["tool"], line["decision"], line["rule"]) == (
        "push_branch",
        "deny",
        "deny.destination",
    )
    assert line["result"] == "blocked" and why in line["reason"]
    for record in setup.records:
        assert record["fix"]["approved_by"] is None
        assert record["pr"]["status"] == "blocked" and why in record["pr"]["reason"]


def test_the_clones_own_remote_is_what_gets_checked(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes")
    git(setup.clone, "remote", "set-url", "--push", "origin", str(tmp_path / "elsewhere.git"))
    outcome = setup.open()
    assert outcome.status == "blocked" and "not the configured fork" in outcome.reason
    assert setup.nothing_left_the_machine()
    assert setup.open(fork=Fork(FORK, remote="nowhere")).status == "blocked"


class Says:
    def __init__(self, decision, rule="test.rule", only=None):
        self.decision, self.rule, self.only, self.asked = decision, rule, only, []

    def check(self, tool, tool_input):
        self.asked.append(tool)
        if self.only and tool != self.only:
            return Verdict("ask", f"{tool} needs a person", "ask.tool")
        if isinstance(self.decision, Exception):
            raise self.decision
        return Verdict(self.decision, f"the policy says {self.decision}", self.rule)


@pytest.mark.parametrize(
    ("policy", "tool", "rule"),
    [
        (Says("deny", "deny.unknown_tool"), "push_branch", "deny.unknown_tool"),
        (Says("deny", "deny.unknown_tool", only="open_pr"), "open_pr", "deny.unknown_tool"),
        (Says("allow", "allow.tool"), "push_branch", "allow.tool"),
        (Says("perhaps"), "push_branch", "test.rule"),
        (Says(RuntimeError("the policy file is gone")), "push_branch", "guard_error"),
        (None, "push_branch", "guard_error"),
    ],
)
def test_only_a_policy_that_says_ask_lets_a_person_be_asked(tmp_path, policy, tool, rule):
    setup = Setup(tmp_path, "Robin", "yes")
    outcome = setup.open(policy=policy)
    assert outcome.status == "blocked"
    assert setup.terminal.prompts == [] and setup.nothing_left_the_machine()
    (line,) = setup.audit()
    assert (line["tool"], line["decision"], line["rule"], line["result"]) == (
        tool,
        "deny",
        rule,
        "blocked",
    )
    assert all(record["pr"]["status"] == "blocked" for record in setup.records)


def test_a_policy_file_without_the_ask_section_blocks_the_push(tmp_path):
    text = (ROOT / "policy.yaml").read_text(encoding="utf-8")
    ask = text[text.index("\nask:") : text.index("\naudit_log:")]
    stripped = tmp_path / "policy.yaml"
    stripped.write_text(text.replace(ask, ""), encoding="utf-8")
    setup = Setup(tmp_path, "Robin", "yes")
    outcome = setup.open(policy=Policy.load(stripped))
    assert outcome.status == "blocked" and "not a tool the policy lists" in outcome.reason
    assert setup.audit()[0]["rule"] == "deny.unknown_tool" and setup.nothing_left_the_machine()


def test_the_real_policy_file_asks_for_both_actions():
    policy = Policy.load(ROOT / "policy.yaml")
    for tool in ("push_branch", "open_pr"):
        assert policy.check(tool, {"repo": FORK, "branch": BRANCH}).decision == "ask"


def test_a_branch_that_moved_after_it_was_prepared_is_not_pushed(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes")
    (setup.clone / "README.md").write_bytes(b"# Docs\n\nOne more line, not a fix.\n")
    git(setup.clone, "commit", "--quiet", "-am", "docs: something else")
    outcome = setup.open()
    assert outcome.status == "blocked" and "has moved since it was prepared" in outcome.reason
    assert setup.audit()[0]["rule"] == "deny.push"
    assert setup.terminal.prompts == [] and setup.nothing_left_the_machine()


def test_commits_that_are_not_the_fixes_are_never_carried_along(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes", prepare=False)
    (setup.clone / "notes.txt").write_bytes(b"local work nobody reviewed\n")
    git(setup.clone, "add", "notes.txt")
    git(setup.clone, "commit", "--quiet", "-m", "chore: local notes")  # never pushed to the fork
    setup.prepared = pr.prepare_branch(setup.clone, setup.records, branch=BRANCH, docs_root="docs")
    outcome = setup.open()
    assert outcome.status == "blocked"
    assert "the push would carry 1 commits that are not these fixes" in outcome.reason
    assert setup.terminal.prompts == [] and not setup.run.ran("push")


def test_a_branch_with_no_matching_record_is_not_pushed(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes")
    setup.records = [dict(record, id="another.rst#0") for record in setup.records]
    outcome = setup.open()
    assert outcome.status == "blocked" and "none of the records" in outcome.reason
    assert setup.terminal.prompts == [] and setup.nothing_left_the_machine()


def test_a_push_that_fails_is_reported_and_no_pr_is_opened(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    refused = Completed(
        128,
        "",
        f"remote: Permission denied\nfatal: unable to access 'https://x:{TOKEN}@github.com/'",
    )
    setup = Setup(tmp_path, "Robin", "yes", run=Run(canned={"push": refused}))
    outcome = setup.open()
    assert (outcome.status, outcome.pushed) == ("push_failed", False)
    assert outcome.reason.startswith("git push failed: remote: Permission denied")
    assert setup.run.gh_calls == [] and BRANCH not in setup.fork_branches()
    assert setup.audit()[-1]["result"] == outcome.reason
    # The person did approve, and the record keeps that next to what went wrong.
    assert setup.records[0]["fix"]["approved_by"] == outcome.approval.stamp
    assert setup.records[0]["pr"]["status"] == "push_failed"
    everything = json.dumps([setup.records, setup.audit(), outcome.reason])
    assert TOKEN not in everything and "[masked]" in everything


@pytest.mark.parametrize(
    ("gh", "why"),
    [
        (Completed(1, "", f"GraphQL: Resource not accessible by token {TOKEN}"), "Resource not"),
        (Completed(0, "", ""), "no PR URL"),
        (Completed(0, "https://github.com/aws/aws-cli/pull/1\n", ""), "aws/aws-cli/pull/1"),
        (Completed(127, "", "gh is not installed"), "gh is not installed"),
    ],
)
def test_a_pr_that_does_not_open_in_the_fork_is_a_failure_with_the_branch_pushed(tmp_path, gh, why):
    setup = Setup(tmp_path, "Robin", "yes", run=Run(gh=gh))
    outcome = setup.open()
    assert (outcome.status, outcome.pushed, outcome.url) == ("pr_failed", True, None)
    assert why in outcome.reason and TOKEN not in outcome.reason
    assert BRANCH in setup.fork_branches()
    assert setup.audit()[-1]["result"] == outcome.reason
    assert setup.audit()[-2]["result"].startswith("pushed ")
    assert all(record["pr"]["status"] == "pr_failed" for record in setup.records)


# The token


def github_run() -> Run:
    """A clone whose remote is the fork on github.com; the push itself is answered here."""
    canned = {
        "remote": Completed(0, f"https://github.com/{FORK}.git\n", ""),
        "push": Completed(0, "", f"To https://github.com/{FORK}.git\n * [new branch]"),
    }
    return Run(canned=canned)


def test_the_token_reaches_git_through_gh_and_appears_nowhere(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    setup = Setup(tmp_path, "Robin", "yes", run=github_run())
    outcome = setup.open(fork=Fork(FORK, base="main"))
    assert outcome.status == "opened"
    (push,) = setup.run.ran("push")
    assert push == [
        "git",
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
        "push",
        f"https://github.com/{FORK}.git",
        f"{setup.prepared.head_sha}:refs/heads/{BRANCH}",
    ]
    captured = capsys.readouterr()
    everything = json.dumps(
        [setup.run.calls, setup.run.bodies, setup.records, setup.audit(), repr(outcome)]
    )
    everything += setup.terminal.screen + captured.out + captured.err
    assert TOKEN not in everything and "ghp_" not in everything


def test_without_a_token_git_is_left_to_its_own_credentials(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes", run=github_run())
    assert setup.open(fork=Fork(FORK, base="main")).status == "opened"
    (push,) = setup.run.ran("push")
    assert push[:2] == ["git", "push"]


def test_a_fork_with_no_base_lets_github_pick_the_default_branch(tmp_path):
    setup = Setup(tmp_path, "Robin", "yes", run=github_run())
    assert setup.open(fork=Fork(FORK)).status == "opened"
    assert "--base" not in setup.run.gh_calls[0]
    assert "PR into its default branch" in setup.terminal.screen


def test_redact_removes_the_token_however_it_is_written(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "a-token-with-no-known-shape")
    assert pr.redact("auth a-token-with-no-known-shape failed") == "auth [masked] failed"
    assert pr.redact(f"bad credentials: {TOKEN}.") == "bad credentials: [masked]."
    assert pr.redact("github_pat_" + "A1_" * 10) == "[masked]"
    assert pr.redact(f"https://robin:{TOKEN}@github.com/a/b") == "https://[masked]@github.com/a/b"
    assert pr.redact("https://robin:hunter2@example.com/x") == "https://[masked]@example.com/x"
    assert pr.redact("x", env={"GITHUB_TOKEN": "x"}) == "x"  # too short to be a token
    assert pr.redact(None) == "None"


# The runner


def test_the_runner_runs_git_and_gh_and_nothing_else(tmp_path):
    assert pr.run_command(["git", "--version"]).stdout.startswith("git version")
    for argv in (["sh", "-c", "echo hi"], ["curl", "https://example.com"], [], ["git;rm"]):
        with pytest.raises(PrError, match="only git and gh"):
            pr.run_command(argv, tmp_path)


def test_the_runner_never_prompts_and_reports_what_it_cannot_run(monkeypatch):
    seen = {}

    def fake(argv, **options):
        seen.update(options, argv=argv)
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(subprocess, "run", fake)
    assert pr.run_command(["gh", "pr", "list"]) == Completed(127, "", "gh is not installed")
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0" and seen["env"]["GH_PROMPT_DISABLED"] == "1"
    assert seen["stdin"] == subprocess.DEVNULL and "shell" not in seen

    def slow(argv, **options):
        raise subprocess.TimeoutExpired(argv, options["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    assert pr.run_command(["git", "push"]).returncode == 124


# --- a converted document: the fix goes into its Markdown ------------------------------------

CONVERTED = ROOT / "tests" / "fixtures" / "pdf" / "field-guide.converted.md"


def converted_records() -> tuple[str, dict[str, dict]]:
    from docproof.ingest import pdf

    text = CONVERTED.read_bytes().decode("utf-8")
    records = pdf.parse_markdown(text, "field-guide.pdf", CONVERTED)
    for record in records:
        record["target"] = "awscli==1.46.3"
    return text, {record["id"]: record for record in records}


def test_a_fix_for_a_pdf_snippet_is_written_into_the_saved_conversion():
    text, records = converted_records()
    record = swap(records["field-guide.pdf#0"], "s3 mb", "s3 mb --region us-west-2")
    assert pr.file_in_clone(record) == "field-guide.md"
    result = pr.apply_fix(text, record)
    assert result == text.replace(
        "aws s3 mb s3://field-guide-archive",
        "aws s3 mb --region us-west-2 s3://field-guide-archive",
    )
    assert result.count("--region us-west-2") == 1


@pytest.mark.parametrize("snippet_id", ["field-guide.pdf#1", "field-guide.pdf#2"])
def test_a_block_the_conversion_changed_or_flagged_is_not_patched(snippet_id):
    # #1 had its typographic quotes straightened at ingest, #2 is low confidence: in both the
    # record's code is not the file's lines, so writing it back could change something else.
    text, records = converted_records()
    scanned = records[snippet_id]
    record = fixed(scanned, scanned["code"] + " --debug")
    with pytest.raises(FixError, match="apply the fix by hand"):
        pr.apply_fix(text, record)


def test_a_conversion_that_is_not_the_one_scanned_is_refused():
    text, records = converted_records()
    record = swap(records["field-guide.pdf#5"], "--recursive", "--recursive --quiet")
    with pytest.raises(FixError, match="not what was scanned"):
        pr.apply_fix("A new first line.\n\n" + text, record)


def test_a_pdf_fix_is_committed_to_the_markdown_file_in_the_clone(tmp_path):
    text, records = converted_records()
    clone, _ = make_repos(tmp_path, {"field-guide.md": text})
    record = swap(records["field-guide.pdf#6"], "s3 rb", "s3 rb --force")
    prepared = pr.prepare_branch(clone, [record], branch=BRANCH, docs_root="docs")
    assert prepared.files == ("docs/field-guide.md",)
    assert prepared.applied == ("field-guide.pdf#6",)
    assert "+      aws s3 rb --force s3://field-guide-archive" in prepared.diff


# --- the command -----------------------------------------------------------------------------


def run_pr_command(tmp_path, monkeypatch, clone, records, *extra):
    from docproof import cli

    monkeypatch.chdir(tmp_path)
    shutil.copy(ROOT / "policy.yaml", tmp_path / "policy.yaml")
    lines = "".join(json.dumps(record) + "\n" for record in records)
    (tmp_path / "fixes.jsonl").write_text(lines, encoding="utf-8")
    args = ["pr", "fixes.jsonl", "--clone", str(clone), "--fork", FORK, "--branch", BRANCH]
    code = cli.main([*args, "--docs-root", "docs", *extra])
    written = (tmp_path / "fixes.jsonl").read_text(encoding="utf-8").splitlines()
    log = tmp_path / "audit" / "actions.jsonl"
    audit = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    return code, [json.loads(line) for line in written], [json.loads(line) for line in audit]


def test_the_command_pushes_nothing_when_the_remote_is_not_the_fork(tmp_path, monkeypatch, capsys):
    clone, fork = make_repos(tmp_path / "repos")
    code, records, audit = run_pr_command(tmp_path, monkeypatch, clone, fixes_for(clone))
    assert code == 1
    assert [record["pr"]["status"] for record in records] == ["blocked"] * 3
    assert all(record["fix"]["approved_by"] is None for record in records)
    assert [line["decision"] for line in audit] == ["deny"]
    assert audit[0]["tool"] == "push_branch" and audit[0]["rule"] == "deny.destination"
    assert BRANCH not in git(fork, "branch", "--list")
    printed = capsys.readouterr().out
    assert "committed 3 fixes in 2 files" in printed and "nothing has been pushed" in printed
    assert "pull request: blocked" in printed


def test_the_command_pushes_nothing_without_a_person_at_a_terminal(tmp_path, monkeypatch, capsys):
    clone, fork = make_repos(tmp_path / "repos")
    git(clone, "remote", "set-url", "--push", "origin", f"https://github.com/{FORK}.git")
    code, records, audit = run_pr_command(
        tmp_path, monkeypatch, clone, fixes_for(clone), "--approver", "Robin"
    )
    assert code == 0  # declined is an answer, not a failure
    assert [record["pr"]["status"] for record in records] == ["declined"] * 3
    assert all(record["fix"]["approved_by"] is None for record in records)
    assert {line["decision"] for line in audit} == {"ask"}
    assert any("no terminal" in (line.get("result") or "") for line in audit)
    assert BRANCH not in git(fork, "branch", "--list")
    assert "pull request: declined" in capsys.readouterr().out
    for record in records:
        jsonschema.validate(record, SCHEMA)


def test_the_command_stops_when_there_is_no_verified_fix(tmp_path, monkeypatch, capsys):
    clone, _ = make_repos(tmp_path / "repos")
    unverified = [dict(record, fix=dict(record["fix"], level="V0")) for record in fixes_for(clone)]
    code, records, audit = run_pr_command(tmp_path, monkeypatch, clone, unverified)
    assert code == 1 and audit == []
    assert all("pr" not in record for record in records)
    assert "no verified fix to commit" in capsys.readouterr().err
    assert git(clone, "branch", "--show-current") == "main"


def test_the_command_stops_without_a_policy(tmp_path, monkeypatch, capsys):
    from docproof import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "fixes.jsonl").write_text("", encoding="utf-8")
    args = ["pr", "fixes.jsonl", "--clone", str(tmp_path), "--fork", FORK, "--branch", BRANCH]
    assert cli.main(args) == 1
    assert "policy.yaml" in capsys.readouterr().err
