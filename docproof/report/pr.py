"""Commits fixes to a branch in a fork and opens a PR with an evidence table.

Nothing is pushed without a recorded approval (FR-10, SR-2). The steps, in order:

1. `apply_fix(text, record)` returns the doc source with the record's block replaced by
   `fix.code`. Only the lines that differ are rewritten; unchanged lines of the block and
   everything outside it keep their bytes, indentation and line endings. It refuses
   (`FixError`) when the block at `source.line` is no longer the record's code, and when
   the result, ingested again, differs from the original in anything but that block.
   `apply_fixes` does the same for several records of one file.
2. `prepare_branch(clone, records, branch=...)` creates the branch in a local clone of the
   fork, applies the fixes that are verified and commits them, one commit per file. This
   needs no approval: nothing has left the machine. Only a record whose status is a
   verified fix for a triaged doc bug is committed (rule 1, SR-7); the others are returned
   with the reason.
3. `build_pr_body(records)` is the PR text: one table row per fix, with what was wrong, the
   change, the level it was verified at, the evidence cited and the run before and after.
   A fix that is not verified is listed as "can't verify", never in the table.
4. `open_pull_request(prepared, records, fork=..., policy=..., audit=...)` checks the
   destination, asks the policy about `push_branch` and `open_pr`, asks a person once,
   showing the exact commits, diff and destination, writes the approver to each record's
   `fix.approved_by`, then runs `git push` and `gh pr create`. It returns a `PrOutcome`
   and writes a `pr` section on each record: opened, declined, blocked or failed.

Demo PRs go to a fork, never upstream (D-6): `check_destination` refuses `aws/aws-cli`,
the repository the docs were scanned from, and a remote that is not the configured fork.

`git` and `gh` run only through the `run` argument (`run_command` by default): argument
lists, no shell, no prompt. `gh` reads `GITHUB_TOKEN` from the environment itself. The
token is never put in a command line, and `redact` removes it from everything that reaches
an error message, a record or the audit log.

Text from the docs and from tool output is data here too: in the PR body it only ever
appears inside code spans, where it cannot break the table, link anywhere or mention
anyone."""

import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

from docproof.agent.approval import Approval, Read, Write, request_approval
from docproof.ingest import PARSERS, pdf
from docproof.report.json_report import (
    code_span,
    level_label,
    short_error,
    status_of,
    verified_level,
)

# Never a destination, whatever the configuration says (D-6).
UPSTREAM = frozenset({"aws/aws-cli"})
PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "head"})
COMMITTABLE = ("awaiting_approval", "fixed", "declined")  # statuses that are a verified fix
TIMEOUT_SECONDS = 120
SUBJECT_CHARS = 72
DIFF_CELL_LINES = 12
MASK = "[masked]"

_EOL = re.compile(r"(\r\n|\r|\n)")
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
_GITHUB = re.compile(
    r"(?:[a-z+]+://)?(?:[^@/\s]+@)?(?:www\.)?github\.com(?::\d+)?[:/]+"
    r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?",
    re.IGNORECASE,
)
_PR_URL = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/pull/\d+")
_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})")
_URL_LOGIN = re.compile(r"(://)[^/@\s]+@")
_TOKEN_VARIABLES = ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


class PrError(Exception):
    """This step cannot go on. The message is safe to show: it holds no secret."""


class FixError(PrError):
    """A fix cannot be applied to this text as a change to its block alone."""


class DestinationError(PrError):
    """The push would not go to the configured fork."""


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], Path | None], Completed]


@dataclass(frozen=True)
class Fork:
    """Where the branch and the PR go."""

    repo: str  # "owner/name" on GitHub
    remote: str = "origin"  # the clone's remote that must point at it
    base: str | None = None  # the fork's branch the PR targets; None is its default branch
    url: str | None = None  # only when the remote is not github.com/<repo>: a local mirror


@dataclass(frozen=True)
class Prepared:
    """A branch with the fixes committed, not pushed."""

    clone: Path
    branch: str
    base_sha: str  # where the branch started
    head_sha: str  # the commit a push would send
    commits: tuple[str, ...]
    files: tuple[str, ...]  # paths in the clone, POSIX style
    applied: tuple[str, ...]  # snippet ids
    skipped: Mapping[str, str]  # snippet id -> why it was not committed
    diff: str  # base_sha to head_sha


@dataclass(frozen=True)
class PrOutcome:
    status: str  # "opened", "declined", "blocked", "push_failed" or "pr_failed"
    reason: str = ""
    url: str | None = None
    pushed: bool = False
    approval: Approval | None = None


# Applying a fix to the doc source


def replace_block(text: str, record: dict, new_code: str) -> str:
    """`text` with the record's block holding `new_code`, and nothing else changed."""
    snippet_id, parse, file = record.get("id"), *_parser(record)
    code, line = record.get("code"), (record.get("source") or {}).get("line")
    before = parse(text, file)
    found = next((block for block in before if block["id"] == snippet_id), None)
    if found is None or found["source"]["line"] != line or found["code"] != code:
        raise FixError(f"{snippet_id}: the file is not what was scanned; scan it again")
    parts = _EOL.split(text)
    contents, eols = parts[0::2], [*parts[1::2], ""]
    old, new = code.split("\n"), new_code.split("\n")
    first, last = line - 1, line - 1 + len(old)
    indent = _indent(contents[first], old[0])
    eol = eols[first] or next((ending for ending in eols if ending), "\n")
    block: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            block += [(contents[n], eols[n] or eol) for n in range(first + i1, first + i2)]
            continue
        for offset, added in enumerate(new[j1:j2]):
            # A written line ends like the line it replaces, or like its neighbour.
            near = first + min(i1 + offset, max(i2 - 1, i1), len(old) - 1)
            block.append((indent + added if added else "", eols[near] or eol))
    if not eols[last - 1]:
        block[-1] = (block[-1][0], "")  # the block ended the file with no newline: still does
    kept = list(zip(contents, eols, strict=True))
    result = "".join(content + ending for content, ending in kept[:first] + block + kept[last:])
    _check_only_block_changed(before, parse(result, file), record, new_code, len(new) - len(old))
    return result


def apply_fix(text: str, record: dict) -> str:
    """`text` with the record's block replaced by its `fix.code`."""
    new_code = _fix_code(record)
    if new_code == record.get("code"):
        raise FixError(f"{record.get('id')}: the fix does not change the snippet")
    return replace_block(text, record, new_code)


def apply_fixes(text: str, records: Sequence[dict]) -> str:
    """Every record's fix applied to the one file they all belong to."""
    ids = [record.get("id") for record in records]
    if len(set(ids)) != len(ids):
        raise FixError(f"two fixes for one snippet among {ids}")
    # From the bottom up, so a fix never moves the lines of one still to be applied.
    for record in sorted(records, key=lambda r: (r.get("source") or {}).get("line") or 0)[::-1]:
        text = apply_fix(text, record)
    return text


def _outcome_after(record: dict, level: str | None) -> str:
    """What the rerun of the fix said at `level`: from the `verify` section when the
    record has one, else from what the repair session kept."""
    verify = record.get("verify") if isinstance(record.get("verify"), dict) else {}
    runs = verify.get("runs") if isinstance(verify.get("runs"), list) else []
    for entry in reversed(runs):
        if isinstance(entry, dict) and entry.get("level") == level and entry.get("outcome"):
            return str(entry["outcome"])
    fix = record["fix"]
    return fix.get("outcome") or (fix.get("run") or {}).get("outcome") or "passed"


def _parser(record: dict) -> tuple[Callable[[str, str], list[dict]], str]:
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    file = source.get("file") or str(record.get("id", "")).split("#")[0]
    if not isinstance(record.get("code"), str):
        raise FixError(f"{record.get('id')}: not a block of an RST or Markdown file")
    saved = source.get("markdown")
    if isinstance(saved, str) and saved:
        # A converted document (a PDF). Nothing can be written into the PDF, so the fix
        # goes into its Markdown conversion, read the way ingest read it.
        conversion = record.get("conversion") if isinstance(record.get("conversion"), dict) else {}
        if conversion.get("confidence") == "low" or conversion.get("repairs"):
            raise FixError(
                f"{record.get('id')}: the block was changed or flagged when the document "
                "was converted, so its lines are not the file's; apply the fix by hand"
            )
        return (lambda text, name: pdf.parse_markdown(text, name, Path(saved))), file
    parse = PARSERS.get(PurePosixPath(file).suffix.lower())
    if parse is None:
        raise FixError(f"{record.get('id')}: not a block of an RST or Markdown file")
    return parse, file


def file_in_clone(record: dict) -> str:
    """The file a record's fix is written to, relative to the docs root: `source.file`,
    or for a converted document the Markdown that stands for it (`guide.pdf` is fixed in
    `guide.md`, which must be the conversion that was scanned)."""
    file = _parser(record)[1]
    if (record.get("source") or {}).get("markdown"):
        return PurePosixPath(file).with_suffix(".md").as_posix()
    return file


def _fix_code(record: dict) -> str:
    """`fix.code` as a block holds it: no trailing spaces, no blank first or last line."""
    code = (record.get("fix") or {}).get("code") if isinstance(record.get("fix"), dict) else None
    if not isinstance(code, str) or not code.strip():
        raise FixError(f"{record.get('id')}: the record has no fix")
    lines = [line.rstrip() for line in _EOL.sub("\n", code).split("\n")]
    while not lines[0]:
        del lines[0]
    while not lines[-1]:
        del lines[-1]
    return "\n".join(lines)


def _indent(raw: str, code_line: str) -> str:
    """The indentation ingest took off the block's first line, as the file writes it."""
    lead = raw[: len(raw) - len(raw.lstrip(" \t"))]
    kept = len(code_line) - len(code_line.lstrip(" \t"))
    if kept == 0:
        return lead
    if "\t" not in lead:
        return lead[: len(lead) - kept]
    return " " * max(len(lead.expandtabs(8)) - kept, 0)


def _check_only_block_changed(
    before: list[dict], after: list[dict], record: dict, new_code: str, shift: int
) -> None:
    """Ingest the result again: the same blocks, this one with the new code, the ones
    below it moved by `shift` lines and nothing else."""
    line = record["source"]["line"]
    same = len(before) == len(after)
    for old, new in zip(before, after, strict=False):
        moved = shift if old["source"]["line"] > line else 0
        code = new_code if old["id"] == record["id"] else old["code"]
        same = same and (new["id"], new["kind"], new["code"], new["source"]["line"]) == (
            old["id"],
            old["kind"],
            code,
            old["source"]["line"] + moved,
        )
    if not same:
        raise FixError(f"{record['id']}: the fix would change more than its own block")


# The branch in the local clone


def run_command(argv: Sequence[str], cwd: Path | None = None) -> Completed:
    """Run `git` or `gh` as an argument list: no shell, no prompt, a time limit."""
    if not argv or argv[0] not in ("git", "gh"):
        raise PrError("only git and gh are run from here")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    try:
        done = subprocess.run(
            list(argv),
            cwd=cwd,
            env=env,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return Completed(127, "", f"{argv[0]} is not installed")
    except subprocess.TimeoutExpired:
        return Completed(124, "", f"{argv[0]} did not finish in {TIMEOUT_SECONDS} seconds")
    return Completed(
        done.returncode,
        done.stdout.decode("utf-8", "replace"),
        done.stderr.decode("utf-8", "replace"),
    )


def redact(text: object, env: Mapping[str, str] | None = None) -> str:
    """`text` without the GitHub token: the value of the token variables, anything shaped
    like a GitHub token and a login written into a URL."""
    shown = str(text)
    env = os.environ if env is None else env
    for name in _TOKEN_VARIABLES:
        value = env.get(name) or ""
        if len(value) >= 8:
            shown = shown.replace(value, MASK)
    return _URL_LOGIN.sub(rf"\1{MASK}@", _TOKEN.sub(MASK, shown))


def prepare_branch(
    clone: Path | str,
    records: Sequence[dict],
    *,
    branch: str,
    docs_root: str = "",
    run: Runner = run_command,
) -> Prepared:
    """Create `branch` from the clone's HEAD, apply every verified fix and commit, one
    commit per file. `docs_root` is the directory in the clone that `source.file` is
    relative to. Raises `PrError` when there is nothing to commit or git refuses."""
    clone = Path(clone)
    _check_branch(branch)
    if _git(run, clone, "status", "--porcelain", "--untracked-files=no").strip():
        raise PrError("the working copy has uncommitted changes; commit or stash them first")
    base_sha = _git(run, clone, "rev-parse", "HEAD").strip()
    skipped: dict[str, str] = {}
    by_file: dict[str, list[dict]] = {}
    for record in records:
        if not isinstance(record.get("fix"), dict):
            continue
        status = status_of(record)
        try:
            if status.status not in COMMITTABLE:
                raise FixError(status.text)
            by_file.setdefault(file_in_clone(record), []).append(record)
        except FixError as error:
            skipped[str(record.get("id"))] = str(error)
    changed: dict[str, tuple[Path, str, list[dict]]] = {}
    for file, fixes in by_file.items():
        try:
            path, relative = _path_in_clone(clone, docs_root, file)
            changed[relative] = (path, apply_fixes(_read(path), fixes), fixes)
        except PrError as error:
            skipped.update({str(record.get("id")): str(error) for record in fixes})
    if not changed:
        why = "; ".join(f"{name}: {reason}" for name, reason in skipped.items())
        raise PrError(f"no verified fix to commit ({why or 'no record has a fix'})")
    _git(run, clone, "switch", "-c", branch)
    for relative, (path, text, fixes) in changed.items():
        path.write_bytes(text.encode("utf-8"))
        _git(run, clone, "add", "--", relative)
        subject, body = commit_message(relative, fixes)
        _git(run, clone, "commit", "-m", subject, "-m", body)
    head_sha = _git(run, clone, "rev-parse", "HEAD").strip()
    commits = _git(run, clone, "rev-list", "--reverse", f"{base_sha}..{head_sha}").split()
    return Prepared(
        clone=clone,
        branch=branch,
        base_sha=base_sha,
        head_sha=head_sha,
        commits=tuple(commits),
        files=tuple(changed),
        applied=tuple(str(r["id"]) for _, _, fixes in changed.values() for r in fixes),
        skipped=skipped,
        diff=_diff(run, clone, base_sha, head_sha),
    )


def commit_message(file: str, fixes: Sequence[dict]) -> tuple[str, str]:
    """Subject and body for the commit that fixes `file`: Conventional Commits, no trailers."""
    what = "the example" if len(fixes) == 1 else f"{len(fixes)} examples"
    name = _one_line(file)
    subject = f"docs: fix {what} in {name}"
    if len(subject) > SUBJECT_CHARS:
        subject = f"docs: fix {what} in {PurePosixPath(name).name}"[:SUBJECT_CHARS]
    paragraphs = []
    for record in fixes:
        error = _one_line(short_error(record, 200)) or "an error"
        paragraphs.append(
            f'Snippet {_one_line(record["id"])} failed with "{error}". The corrected '
            f"command is verified at {level_label(verified_level(record))}."
        )
    return subject, "\n\n".join(paragraphs)


def _one_line(text: object) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())


def _path_in_clone(clone: Path, docs_root: str, file: str) -> tuple[Path, str]:
    """The doc file and its path relative to the clone. A path that leaves the clone, by
    `..`, an absolute path or a link, is refused."""
    root = clone.resolve()
    path = (root / docs_root / file).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise FixError(f"{file} is not a file inside the working copy")
    return path, path.relative_to(root).as_posix()


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise FixError(f"{path.name} cannot be read as UTF-8 ({type(error).__name__})") from error


def _check_branch(branch: str, base: str | None = None) -> None:
    bad = not isinstance(branch, str) or not _BRANCH.fullmatch(branch) or ".." in branch
    if bad or branch.endswith(("/", ".", ".lock")):
        raise PrError(f"{branch!r} is not a usable branch name")
    if branch.lower() in PROTECTED_BRANCHES or branch == base:
        raise PrError(f"fixes go on a branch of their own, never on {branch}")


def _git(run: Runner, clone: Path, *arguments: str) -> str:
    done = run(["git", *arguments], clone)
    if done.returncode != 0:
        raise PrError(f"git {arguments[0]} failed: {_tail(done.stderr or done.stdout)}")
    return done.stdout


def _diff(run: Runner, clone: Path, base: str, head: str) -> str:
    return _git(run, clone, "diff", "--no-color", "--no-ext-diff", base, head)


def _tail(text: str, limit: int = 300) -> str:
    return redact(" ".join(text.split())[-limit:])


# The PR text


def pr_title(records: Sequence[dict]) -> str:
    files = sorted({_parser(record)[1] for record in records})
    if len(records) == 1:
        title = f"docs: fix the example in {_one_line(files[0])}"
        return title if len(title) <= SUBJECT_CHARS else "docs: fix one broken example"
    return f"docs: fix {len(records)} broken examples in {len(files)} files"


def build_pr_body(records: Sequence[dict], included: Sequence[str] | None = None) -> str:
    """The PR description. A row per verified fix (only those in `included`, when given);
    every other record with a fix section is listed below the table with its status."""
    fixes = [record for record in records if isinstance(record.get("fix"), dict)]
    rows = [
        record
        for record in fixes
        if status_of(record).status in COMMITTABLE
        and (included is None or record.get("id") in included)
    ]
    others = [record for record in fixes if not any(record is row for row in rows)]
    targets = sorted({str(record.get("target")) for record in rows if record.get("target")})
    versions = ", ".join(code_span(target, table=False) for target in targets)
    count = "1 documentation example" if len(rows) == 1 else f"{len(rows)} documentation examples"
    lines = [
        "## What this changes",
        "",
        f"{count} that the tool rejects as written. Each was run in a sandbox with networking "
        "off and dummy credentials, corrected with the smallest change that works, and run "
        "again." + (f" Checked against {versions}." if versions else ""),
        "",
        "| Snippet | What was wrong | Change | Verified at | Evidence | Run before | Run after |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        *(_row(record) for record in rows),
        "",
        '"Verified at" is the highest level the corrected example actually reached, '
        "never a higher one. V1 means the tool accepted the command; it does not mean the "
        "command ran against a real service.",
    ]
    if others:
        lines += ["", "## Not in this PR", ""]
        for record in others:
            status = status_of(record)
            # Whatever the reason, a fix that is not verified is never called fixed.
            label = status.label if status.status in COMMITTABLE else _unverified(status.label)
            reason = f" {code_span(status.reason, 200, table=False)}" if status.reason else ""
            lines.append(f"- {code_span(record.get('id'), table=False)}: {label}{reason}")
    return "\n".join(lines) + "\n"


def _unverified(label: str) -> str:
    return label if label.startswith(("can't verify", "needs a person")) else "can't verify"


def _row(record: dict) -> str:
    fix, run = record["fix"], record.get("run") or {}
    level = verified_level(record)
    line = (record.get("source") or {}).get("line")
    after = _outcome_after(record, level)
    cells = [
        code_span(record.get("id")) + (f" (line {line})" if isinstance(line, int) else ""),
        code_span(short_error(record), 160),
        _diff_cell(record.get("code") or "", _fix_code(record)),
        level_label(level),
        code_span(fix.get("evidence") or "", 240),
        code_span(f"{run.get('level', '')} {run.get('outcome', '')}"),
        code_span(f"{level} {after}"),
    ]
    return "| " + " | ".join(cells) + " |"


def _diff_cell(old_code: str, new_code: str) -> str:
    """The changed lines only, each a code span, removed lines before added ones."""
    old, new = old_code.split("\n"), new_code.split("\n")
    changed = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            changed += [f"- {line}" for line in old[i1:i2]] + [f"+ {line}" for line in new[j1:j2]]
    cells = [code_span(line, 160) for line in changed[:DIFF_CELL_LINES]]
    if len(changed) > DIFF_CELL_LINES:
        cells.append(f"({len(changed) - DIFF_CELL_LINES} more lines in the commit)")
    return "<br>".join(cells)


# Pushing and opening the PR


def repo_of(url: str) -> str | None:
    """ "owner/name", in lower case, of a github.com URL in any of git's spellings."""
    match = _GITHUB.fullmatch(url.strip())
    return f"{match[1]}/{match[2]}".lower() if match else None


def check_destination(push_url: str, fork: Fork, records: Sequence[dict] = ()) -> None:
    """Raise `DestinationError` unless a push to `push_url` goes to the configured fork."""
    repo = fork.repo.removesuffix(".git") if isinstance(fork.repo, str) else ""
    if not _SLUG.fullmatch(repo):
        raise DestinationError(f"the fork must be given as owner/name, not {fork.repo!r}")
    actual = repo_of(push_url)
    for name in (repo.lower(), actual):
        if name in UPSTREAM:
            raise DestinationError(f"{name} is upstream: demo PRs go to a fork, never there (D-6)")
    if repo != fork.repo:
        raise DestinationError(f"the fork must be given as owner/name, without .git: {fork.repo}")
    scanned = {str((record.get("source") or {}).get("repo") or "").lower() for record in records}
    if repo.lower() in scanned:
        raise DestinationError(f"{repo} is where the docs were scanned from, not a fork of it")
    if (
        actual is None
        and fork.url
        and repo_of(fork.url) is None
        and _same_place(push_url, fork.url)
    ):
        return  # a mirror that is not on GitHub, named in the configuration
    if actual != repo.lower():
        raise DestinationError(
            f"the remote {fork.remote!r} pushes to {redact(push_url)}, which is not the "
            f"configured fork {repo}"
        )


def open_pull_request(
    prepared: Prepared,
    records: Sequence[dict],
    *,
    fork: Fork,
    policy,
    audit,
    approver: str | None = None,
    read: Read | None = None,
    write: Write | None = None,
    run: Runner = run_command,
    title: str | None = None,
) -> PrOutcome:
    """Push `prepared` to the fork and open the PR there, after a person approves.

    `policy` is a `docproof.agent.policy.Policy`, `audit` an `AuditLog`. `approver`, `read`
    and `write` go to `request_approval`. Each record that was committed gets a `pr`
    section, and `fix.approved_by` when a person approved. Expected failures are returned
    as a `PrOutcome`, not raised."""
    ours = [record for record in records if record.get("id") in prepared.applied]
    title = _one_line(title) if title else pr_title(ours)
    body = build_pr_body(records, prepared.applied)
    request: dict = {"repo": fork.repo, "branch": prepared.branch, "base": fork.base}
    request.update(commit=prepared.head_sha, title=title, body=body, snippets=prepared.applied)

    def finish(status: str, reason: str = "", **more) -> PrOutcome:
        section = {"status": status, "repo": fork.repo, "branch": prepared.branch}
        section.update(commit=prepared.head_sha, reason=reason, url=more.get("url"))
        approval = more.get("approval")
        if approval is not None:
            section.update(approver=approval.approver or None, time=approval.time)
        for record in ours:
            record["pr"] = dict(section)
        return PrOutcome(status, reason, **more)

    def blocked(tool: str, reason: str, rule: str) -> PrOutcome:
        try:
            audit.write(tool=tool, tool_input=request, decision="deny", reason=reason,
                        rule=rule, result="blocked")  # fmt: skip
        except Exception:
            reason += " (and the audit log could not be written)"
        return finish("blocked", reason)

    try:
        if not ours:
            raise PrError("none of the records is one of the fixes on the prepared branch")
        push_url = _git(run, prepared.clone, "remote", "get-url", "--push", fork.remote).strip()
        request["url"] = redact(push_url)
        check_destination(push_url, fork, ours)
        _check_branch(prepared.branch, fork.base)
        _check_commits(prepared, fork, run)
        diff = _diff(run, prepared.clone, prepared.base_sha, prepared.head_sha)
    except PrError as error:
        known = isinstance(error, DestinationError)
        return blocked("push_branch", str(error), "deny.destination" if known else "deny.push")
    reasons = {}
    for tool in ("push_branch", "open_pr"):
        decision, reasons[tool], rule = _verdict(policy, tool, request)
        if decision != "ask":
            return blocked(tool, reasons[tool], rule)

    where = fork.base or "its default branch"
    approval = request_approval(
        ("push_branch", "open_pr"),
        destination=f"{fork.repo} ({request['url']}), branch {prepared.branch}, PR into {where}",
        diff=diff,
        evidence=[f"{r['id']}: {r['fix'].get('evidence') or '(none cited)'}" for r in ours],
        level=_levels(ours),
        summary=_summary(prepared, ours, title),
        audit=audit,
        approver=approver,
        tool_input=request,
        reason=reasons,
        read=read,
        write=write,
    )
    for record in ours:
        record["fix"]["approved_by"] = approval.stamp if approval.approved else None
    if not approval.approved:
        return finish("declined", approval.reason, approval=approval)

    def log(tool: str, result: str) -> bool:
        try:
            audit.write(tool=tool, tool_input=request, decision="ask", rule="ask.tool",
                        tool_use_id=approval.id, result=result,
                        approver=f"{approval.stamp} approved")  # fmt: skip
        except Exception:
            return False
        return True

    target = f"{prepared.head_sha}:refs/heads/{prepared.branch}"
    pushed = run(["git", *_credentials(push_url), "push", push_url, target], prepared.clone)
    if pushed.returncode != 0:
        reason = f"git push failed: {_tail(pushed.stderr or pushed.stdout)}"
        log("push_branch", reason)
        return finish("push_failed", reason, approval=approval)
    if not log("push_branch", f"pushed {prepared.head_sha[:12]} to {fork.repo} {prepared.branch}"):
        reason = "the push could not be written to the audit log, so no PR was opened"
        return finish("pr_failed", reason, pushed=True, approval=approval)
    created = _create_pr(run, prepared, fork, title, body)
    found = _PR_URL.search(created.stdout)
    if created.returncode != 0 or not found or found[1].lower() != fork.repo.lower():
        reason = f"gh pr create failed: {_tail(created.stderr or created.stdout) or 'no PR URL'}"
        log("open_pr", reason)
        return finish("pr_failed", reason, pushed=True, approval=approval)
    log("open_pr", f"opened {found[0]}")
    return finish("opened", url=found[0], pushed=True, approval=approval)


def _same_place(one: str, other: str) -> bool:
    if one == other:
        return True
    try:
        return Path(one).resolve() == Path(other).resolve() and Path(one).is_dir()
    except (OSError, ValueError):
        return False


def _check_commits(prepared: Prepared, fork: Fork, run: Runner) -> None:
    """The push must carry the prepared commits and no other."""
    clone = prepared.clone
    head = _git(run, clone, "rev-parse", "--verify", f"refs/heads/{prepared.branch}").strip()
    if head != prepared.head_sha:
        raise PrError(f"the branch {prepared.branch} has moved since it was prepared")
    pending = _git(run, clone, "rev-list", head, "--not", f"--remotes={fork.remote}").split()
    if not prepared.commits or set(pending) != set(prepared.commits):
        extra = len(set(pending) - set(prepared.commits))
        raise PrError(
            f"the push would carry {extra} commits that are not these fixes; "
            f"fetch {fork.remote} and prepare the branch from what the fork has"
        )


def _verdict(policy, tool: str, request: dict) -> tuple[str, str, str]:
    """The policy's word on `tool`. Only "ask" lets it go on to a person: a deny blocks,
    and so does an allow, because a push without a person is not something to configure."""
    try:
        verdict = policy.check(tool, request)
        decision, reason, rule = str(verdict.decision), str(verdict.reason), str(verdict.rule)
    except Exception as error:
        return "deny", f"the policy check failed ({type(error).__name__})", "guard_error"
    if decision == "allow":
        return "deny", f"the policy lets {tool} run with no approval; it must be under ask", rule
    return decision, reason, rule


def _levels(records: Sequence[dict]) -> str:
    levels = sorted({str(verified_level(record)) for record in records})
    return f"{', '.join(levels)} ({len(records)} fixes)"


def _summary(prepared: Prepared, records: Sequence[dict], title: str) -> str:
    lines = [
        f"PR title: {title}",
        f"{len(prepared.commits)} commits, {len(prepared.files)} files, "
        f"head {prepared.head_sha[:12]}",
    ]
    lines += [f"{r['id']} was: {short_error(r, 160)}" for r in records]
    return "\n".join(lines)


def _credentials(push_url: str) -> list[str]:
    """With a token in the environment, let `gh` hand it to git for this one push. The
    token itself never appears in a command line."""
    has_token = any(os.environ.get(name) for name in _TOKEN_VARIABLES[:2])
    if not has_token or not push_url.lower().startswith("https://"):
        return []
    return ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]


def _create_pr(run: Runner, prepared: Prepared, fork: Fork, title: str, body: str) -> Completed:
    with tempfile.TemporaryDirectory() as folder:
        body_file = Path(folder) / "body.md"
        body_file.write_bytes(body.encode("utf-8"))
        argv = ["gh", "pr", "create", "--repo", fork.repo, "--head", prepared.branch]
        argv += ["--title", title, "--body-file", str(body_file)]
        argv += ["--base", fork.base] if fork.base else []
        return run(argv, prepared.clone)
