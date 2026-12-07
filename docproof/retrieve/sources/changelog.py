"""The AWS CLI changelog, and the CLI v2 migration notes in it, as retrieval entries (FR-6).

Where it comes from. `CHANGELOG.rst` at the tag of the target's version (`1.46.3` for
`awscli==1.46.3`, `2.43.2` for `awscli==2.43.2`) of the aws/aws-cli repository
(`REPO_URL`). The tags are on both lines, so v1 and v2 each read their own file. It is read
from the blobless clone in `corpora/aws-cli` with `git show <tag>:CHANGELOG.rst`, which
fetches the blob when the clone does not have it yet. The text is someone else's, so the
repo keeps only where it came from (this docstring and the constants below): the text is
cached as `.docproof/sources/aws-cli/<tag>/CHANGELOG.rst` (gitignored), next to a
`source.json` that names the repository, the tag, the commit, the path, the sha256 of the
text and the date it was read. With neither the clone nor a cached copy, `load` returns
None and the sources built on it are empty: retrieval goes on with the service models.

An entry. The file is a list of releases, each a version line underlined with `=`, and a
release is a list of items `* <kind>:<tag>: <text>`, some wrapped over several lines.
Each item is one `Entry`, numbered from 1 inside its release, so `changelog.<release>.<n>`
stays the same when newer releases are added on top. Link markup is reduced to its label.

Services. A tag written as a literal (``` ``ecr`` ```) is the name of a service model, and is
read as the CLI service of that model (``` ``config`` ``` is `configservice`). A plain tag
(`cloudformation package`, `SSM SessionManager`) is read by its first word, lowercased. An
entry also belongs to every service whose custom command it names (`aws deploy install`,
``` ``ecr get-login`` ```). For one service, `for_service` keeps every entry of that service
except the older `api-change` ones: those say what the API gained, which the service model
already holds, so only the newest `API_CHANGES` of them are kept, which bounds what SIE has
to embed for a service like ec2 (603 entries in 1.46.3).

Migration notes. The repo has no separate migration guide: what CLI v2 removed or changed
from v1 is in the v2 changelog, as the `breaking-change` entries (all but one in 2.0.0)
and the rest of the 2.0.0 release (paging, `--cli-binary-format`, `iso8601` timestamps,
`ecr get-login` removed for `get-login-password`). `is_migration` picks those out; the AWS
user guide's migration page on the web is not used. An item whose tag names no known
service (`output`, `input`, `config`) is a note for every service.

The text is data: it is split with regular expressions and handed on as chunk text, and
nothing in it is acted on.
"""

import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from docproof.retrieve.sources import aws

REPO_URL = "https://github.com/aws/aws-cli"
PATH = "CHANGELOG.rst"
DEFAULT_REPO = Path("corpora") / "aws-cli"
DEFAULT_CACHE = Path(".docproof") / "sources"
# The newest `api-change` entries kept per service (see the module docstring).
API_CHANGES = 50
# The release whose entries, with every `breaking-change`, are the v2 migration notes.
MIGRATION_RELEASE = "2.0.0"
_GIT_TIMEOUT = 300  # seconds; `git show` may have to fetch the blob

_VERSION = re.compile(r"awscli==(\d+\.\d+\.\d+)$")
_REF = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]*$")
_RELEASE = re.compile(r"^\d+\.\d+\.\d+\S*$")
_UNDERLINE = re.compile(r"^=+$")
_ITEM = re.compile(r"^\*\s+(?:([A-Za-z-]+):\s*(``[^`]*``|[^:`]*?)\s*:\s)?(.*)$")
_LINK = re.compile(r"`([^`<]+?)\s*<[^>]*>`__")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Entry:
    """One item of the changelog. `services` are the CLI service names its tag reads as."""

    release: str
    n: int
    kind: str
    tag: str
    text: str
    services: frozenset[str]

    @property
    def id(self) -> str:
        return f"changelog.{self.release}.{self.n}"

    @property
    def migration_id(self) -> str:
        return f"migration.{self.release}.{self.n}"

    def describe(self) -> str:
        """The chunk text: where the entry is from, then what it says."""
        about = ", ".join(part for part in (self.kind, self.tag) if part)
        return f"AWS CLI {self.release} changelog ({about}): {self.text}"


def version_of(target: str) -> str | None:
    """The CLI version of a target (`awscli==2.43.2` -> `2.43.2`), or None."""
    found = _VERSION.match(target.strip())
    return found.group(1) if found else None


def parse(text: str) -> list[Entry]:
    """The entries of a changelog, newest release first, in file order."""
    entries: list[Entry] = []
    lines = [line.rstrip() for line in text.splitlines()]
    release = ""
    item: list[str] = []
    n = 0

    def close() -> None:
        if item and release:
            entries.append(_entry(release, n, " ".join(item)))
        item.clear()

    for i, line in enumerate(lines):
        stripped = line.strip()
        below = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if _RELEASE.match(stripped) and _UNDERLINE.match(below):
            close()
            release, n = stripped, 0
        elif stripped.startswith("* "):
            close()
            n += 1
            item.append(stripped)
        elif stripped and not _UNDERLINE.match(stripped) and item:
            item.append(stripped)  # a wrapped line of the item above
    close()
    return entries


def mentions(entry: Entry, service: str, commands: Iterable[str]) -> bool:
    """Whether the entry names `<service> <command>` for one of the custom commands."""
    pattern = _command_pattern(service, commands)
    return bool(pattern and pattern.search(entry.text))


def for_service(
    entries: Sequence[Entry],
    service: str,
    commands: Iterable[str] = (),
    *,
    api_changes: int = API_CHANGES,
) -> list[Entry]:
    """The entries of one service, in file order: its own and those naming one of its
    custom commands, with only the newest `api_changes` of its `api-change` entries."""
    pattern = _command_pattern(service, commands)
    found = [
        entry
        for entry in entries
        if service in entry.services or (pattern and pattern.search(entry.text))
    ]
    kept: list[Entry] = []
    seen_api = 0
    for entry in found:
        if entry.kind == "api-change":
            seen_api += 1
            if seen_api > api_changes:
                continue
        kept.append(entry)
    return kept


def is_migration(entry: Entry) -> bool:
    """Whether the entry is a CLI v2 migration note (see the module docstring)."""
    return entry.kind == "breaking-change" or entry.release == MIGRATION_RELEASE


def migration_for(
    entries: Sequence[Entry],
    service: str,
    commands: Iterable[str],
    known: Callable[[str], bool],
) -> list[Entry]:
    """The migration notes for one service: those of the service, those naming one of its
    custom commands, and those that name no service `known` accepts (a note for all)."""
    pattern = _command_pattern(service, commands)
    notes = []
    for entry in entries:
        if not is_migration(entry):
            continue
        own = service in entry.services or (pattern and pattern.search(entry.text))
        if own or not any(known(name) for name in entry.services):
            notes.append(entry)
    return notes


def load(ref: str, *, repo: Path = DEFAULT_REPO, cache: Path = DEFAULT_CACHE) -> str | None:
    """`CHANGELOG.rst` at the tag `ref`: the cached copy, else the clone's (then cached).

    None when neither has it or `ref` is not a plain tag name."""
    if not _REF.match(ref):
        return None
    where = Path(cache) / "aws-cli" / ref
    try:
        return (where / PATH).read_text(encoding="utf-8")
    except OSError:
        pass
    found = _from_git(Path(repo), ref)
    if found is None:
        return None
    text, commit = found
    record = {
        "repository": REPO_URL,
        "ref": ref,
        "commit": commit,
        "path": PATH,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "read": date.today().isoformat(),
    }
    try:
        where.mkdir(parents=True, exist_ok=True)
        _write(where / "source.json", json.dumps(record, indent=2) + "\n")
        _write(where / PATH, text)
    except OSError:
        pass  # the text is in hand; the next run reads the clone again
    return text


def _entry(release: str, n: int, item: str) -> Entry:
    found = _ITEM.match(item)
    kind, tag, text = (found.group(1) or "", found.group(2) or "", found.group(3)) if found else (
        "", "", item[2:]
    )
    text = _SPACE.sub(" ", _LINK.sub(r"\1", text)).strip()
    quoted = tag.startswith("``")
    tag = tag.strip("`").strip()
    return Entry(release, n, kind.lower(), tag, text, _tag_services(tag, quoted))


def _tag_services(tag: str, quoted: bool) -> frozenset[str]:
    """The CLI service names a tag reads as (see the module docstring)."""
    if not tag:
        return frozenset()
    if quoted:
        name = tag.lower()
        renamed = {cli for cli, model in aws.SERVICE_RENAMES.items() if model == name}
        return frozenset({name} | renamed)
    return frozenset({tag.split()[0].lower()})


def _command_pattern(service: str, commands: Iterable[str]) -> re.Pattern | None:
    names = sorted(commands, key=len, reverse=True)
    if not service or not names:
        return None
    alternatives = "|".join(re.escape(name) for name in names)
    return re.compile(rf"(?<![\w-]){re.escape(service)}\s+(?:{alternatives})(?![\w-])")


def _from_git(repo: Path, ref: str) -> tuple[str, str] | None:
    """The file and the commit at `ref` in a local clone, or None."""
    if not (repo / ".git").exists():
        return None
    git = ["git", "-C", str(repo)]
    try:
        shown = subprocess.run(
            [*git, "show", f"{ref}:{PATH}"], capture_output=True, timeout=_GIT_TIMEOUT, check=False
        )
        commit = subprocess.run(
            [*git, "rev-parse", f"{ref}^{{commit}}"],
            capture_output=True,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if shown.returncode != 0 or not shown.stdout:
        return None
    sha = commit.stdout.decode("ascii", "replace").strip() if commit.returncode == 0 else ""
    return shown.stdout.decode("utf-8", "replace"), sha


def _write(path: Path, text: str) -> None:
    scratch = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        scratch.write_text(text, encoding="utf-8", newline="")
        os.replace(scratch, path)
    except OSError:
        scratch.unlink(missing_ok=True)
        raise
