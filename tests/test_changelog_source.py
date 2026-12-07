"""The changelog and migration-note sources of the retrieval index (FR-6).

The changelog text is made up here; the service models are the small ones in
tests/fixtures/botocore (`widgets`, `configservice`). No call leaves the process: SIE is a
fake, and git is replaced where `load` would run it."""

import json
from pathlib import Path

import pytest

from docproof.retrieve.index import changelog_sources, for_models
from docproof.retrieve.sources import aws, changelog

FIXTURES = Path(__file__).parent / "fixtures" / "botocore"

TEXT = """=========
CHANGELOG
=========

2.1.0
=====

* api-change:``widgets``: Adds the ListParts operation. See `#12 <https://example.com/12>`__.
* bugfix:``config``: Fixes a paginator.
* enhancement:widgets polish: Wraps a long
  line onto the next one.
* feature:SSM SessionManager: Warns about an old plugin.
* bugfix:codedeploy: Tightens the file written by ``aws deploy install``.
* bugfix:ecr: Mentions ``ecr get-login-password`` only.
* bugfix:TLS: Refreshes the CA bundle.


2.0.0
=====

* breaking-change:widgets: Removed ``widgets frob`` in favor of ``widgets list-parts``.
* breaking-change:output: Changed the default timestamp format to ``iso8601``.
* feature:output: Sends output to a pager.
* breaking-change:ecr: Removed ``ecr get-login`` in favor of ``ecr get-login-password``.
* api-change:``widgets``: The first widgets API.
"""


@pytest.fixture
def models():
    return aws.ServiceModels(FIXTURES)


@pytest.fixture
def entries():
    return changelog.parse(TEXT)


def by_id(entries):
    return {entry.id: entry for entry in entries}


class FakeSIE:
    """One dense dimension per word in `words`, no sparse overlap; records chunk calls."""

    def __init__(self, words=("list-parts", "pager", "frob")):
        self.words = words
        self.chunk_texts = []

    def encode(self, texts, *, is_query=False):
        if not is_query:
            self.chunk_texts.append(list(texts))
        return [[1.0, *(float(text.count(word)) for word in self.words)] for text in texts]

    def encode_sparse(self, texts, *, is_query=False):
        return [{} for _ in texts]


# --- parsing --------------------------------------------------------------------------------


def test_one_entry_per_item_numbered_inside_its_release(entries):
    assert [entry.id for entry in entries] == [
        *(f"changelog.2.1.0.{n}" for n in range(1, 8)),
        *(f"changelog.2.0.0.{n}" for n in range(1, 6)),
    ]
    first = entries[0]
    assert (first.release, first.kind, first.tag) == ("2.1.0", "api-change", "widgets")
    # Link markup is reduced to its label.
    assert first.text == "Adds the ListParts operation. See #12."
    assert first.describe() == (
        "AWS CLI 2.1.0 changelog (api-change, widgets): Adds the ListParts operation. See #12."
    )


def test_a_wrapped_item_is_one_entry(entries):
    wrapped = by_id(entries)["changelog.2.1.0.3"]
    assert wrapped.tag == "widgets polish"
    assert wrapped.text == "Wraps a long line onto the next one."


def test_ids_stay_the_same_when_a_newer_release_is_added(entries):
    newer = "3.0.0\n=====\n\n* bugfix:widgets: Newer.\n\n" + TEXT
    assert set(by_id(entries)) < set(by_id(changelog.parse(newer)))
    assert by_id(changelog.parse(newer))["changelog.2.0.0.4"] == by_id(entries)["changelog.2.0.0.4"]


def test_text_with_no_release_gives_no_entries():
    assert changelog.parse("") == []
    assert changelog.parse("* bugfix:widgets: an item before any release") == []


def test_version_of_a_target():
    assert changelog.version_of("awscli==2.43.2") == "2.43.2"
    assert changelog.version_of("awscli==1.46.3") == "1.46.3"
    assert changelog.version_of("python==3.12") is None
    assert changelog.version_of("awscli==../../x") is None


# --- services -------------------------------------------------------------------------------


def test_a_literal_tag_is_a_service_model_and_a_plain_tag_its_first_word(entries):
    found = by_id(entries)
    assert found["changelog.2.1.0.1"].services == {"widgets"}
    # ``config`` is the model of the `configservice` command.
    assert found["changelog.2.1.0.2"].services == {"config", "configservice"}
    assert found["changelog.2.1.0.3"].services == {"widgets"}
    assert found["changelog.2.1.0.4"].services == {"ssm"}
    assert found["changelog.2.0.0.2"].services == {"output"}


def test_a_service_has_its_own_entries_and_those_naming_its_custom_commands(entries):
    widgets = [entry.id for entry in changelog.for_service(entries, "widgets")]
    assert widgets == [
        "changelog.2.1.0.1", "changelog.2.1.0.3", "changelog.2.0.0.1", "changelog.2.0.0.5",
    ]  # fmt: skip
    deploy = changelog.for_service(entries, "deploy", {"install", "push"})
    assert [entry.id for entry in deploy] == ["changelog.2.1.0.5"]
    assert changelog.for_service(entries, "deploy") == []


def test_a_command_is_matched_whole_not_as_the_start_of_a_longer_one(entries):
    get_login = changelog.for_service(entries, "ec2", {"get-login"})
    assert get_login == []
    named = [entry.id for entry in entries if changelog.mentions(entry, "ecr", {"get-login"})]
    assert named == ["changelog.2.0.0.4"]


def test_only_the_newest_api_changes_are_kept(entries):
    kept = changelog.for_service(entries, "widgets", api_changes=1)
    assert [entry.id for entry in kept] == [
        "changelog.2.1.0.1", "changelog.2.1.0.3", "changelog.2.0.0.1",
    ]  # fmt: skip


# --- migration notes ------------------------------------------------------------------------


def test_migration_notes_are_breaking_changes_and_the_2_0_0_release(entries):
    notes = [entry.id for entry in entries if changelog.is_migration(entry)]
    assert notes == [f"changelog.2.0.0.{n}" for n in range(1, 6)]


def test_a_note_naming_no_known_service_is_for_every_service(entries):
    known = {"widgets", "ecr"}.__contains__
    widgets = changelog.migration_for(entries, "widgets", (), known)
    assert [entry.migration_id for entry in widgets] == [
        "migration.2.0.0.1", "migration.2.0.0.2", "migration.2.0.0.3", "migration.2.0.0.5",
    ]  # fmt: skip
    ecr = changelog.migration_for(entries, "ecr", {"get-login-password"}, known)
    assert [entry.migration_id for entry in ecr] == [
        "migration.2.0.0.2", "migration.2.0.0.3", "migration.2.0.0.4",
    ]  # fmt: skip


# --- the index ------------------------------------------------------------------------------


def test_a_v1_target_adds_the_changelog_after_the_service_models(models):
    asked = []

    def text(version):
        asked.append(version)
        return TEXT

    index = for_models(None, models, "awscli==1.46.3", cache_dir=Path("unused"), text=text)
    assert asked == []  # building the index reads nothing
    chunks = index.chunks("widgets")
    sources = [chunk.source for chunk in chunks]
    assert sources == ["service_model"] * 6 + ["changelog"] * 4
    assert [chunk.id for chunk in chunks][6:] == [
        "changelog.2.1.0.1", "changelog.2.1.0.3", "changelog.2.0.0.1", "changelog.2.0.0.5",
    ]  # fmt: skip
    assert {chunk.service for chunk in chunks} == {"widgets"}
    assert [c.id for c in index.chunks("configservice") if c.source != "service_model"] == [
        "changelog.2.1.0.2"
    ]
    assert asked == ["1.46.3"]  # once per index, not once per service
    assert index.chunks("gadgets") == ()


def test_a_v2_target_adds_migration_notes_and_no_text_twice(models):
    index = for_models(None, models, "awscli==2.43.2", cache_dir=Path("unused"), text={
        "2.43.2": TEXT}.get)  # fmt: skip
    chunks = index.chunks("widgets")
    added = [(chunk.source, chunk.id) for chunk in chunks if chunk.source != "service_model"]
    assert added == [
        ("migration", "migration.2.0.0.1"),
        ("migration", "migration.2.0.0.2"),
        ("migration", "migration.2.0.0.3"),
        # Not 2.0.0.4: it names `ecr`, a known service (by its custom commands).
        ("migration", "migration.2.0.0.5"),
        ("changelog", "changelog.2.1.0.1"),
        ("changelog", "changelog.2.1.0.3"),
    ]
    texts = [chunk.text for chunk in chunks]
    assert len(texts) == len(set(texts))
    # A note for every service goes only to services the models know.
    assert index.chunks("gadgets") == ()


def test_no_changelog_text_or_no_version_adds_nothing(models):
    for target, text in (("awscli==2.43.2", lambda version: None), ("awscli", lambda v: TEXT)):
        index = for_models(None, models, target, cache_dir=Path("unused"), text=text)
        assert {chunk.source for chunk in index.chunks("widgets")} == {"service_model"}
    assert changelog_sources(models, "pip==24.0") == []


def test_the_new_chunks_are_embedded_and_cached_per_service(models, tmp_path):
    sie = FakeSIE()
    text = {"2.43.2": TEXT}.get
    index = for_models(sie, models, "awscli==2.43.2", cache_dir=tmp_path, text=text)
    best = index.query("widgets", "what replaced widgets frob")
    assert best[0].id == "migration.2.0.0.1" and best[0].source == "migration"
    # Six operations, four migration notes and two changelog entries.
    assert len(sie.chunk_texts) == 1 and len(sie.chunk_texts[0]) == 12
    stored = json.loads((tmp_path / "widgets.json").read_text(encoding="utf-8"))
    assert len(stored["dense"]) == 12
    # Another run with the same text reads the vectors back; a changed changelog does not.
    again = FakeSIE()
    for_models(again, models, "awscli==2.43.2", cache_dir=tmp_path, text=text).query(
        "widgets", "frob"
    )
    assert again.chunk_texts == []
    changed = {"2.43.2": TEXT.replace("Sends output", "Pipes output")}.get
    for_models(again, models, "awscli==2.43.2", cache_dir=tmp_path, text=changed).query(
        "widgets", "frob"
    )
    assert len(again.chunk_texts) == 1


def test_custom_commands_follow_the_cli_version(models):
    assert models.custom_commands("ecr") == {"get-login", "get-login-password"}
    assert models.custom_commands("widgets") == frozenset()


# --- loading and the cache ------------------------------------------------------------------


def test_load_reads_the_clone_once_then_the_cache(tmp_path, monkeypatch):
    calls = []

    def from_git(repo, ref):
        calls.append((repo, ref))
        return TEXT, "abc123"

    monkeypatch.setattr(changelog, "_from_git", from_git)
    cache = tmp_path / "sources"
    assert changelog.load("2.43.2", repo=tmp_path / "repo", cache=cache) == TEXT
    assert calls == [(tmp_path / "repo", "2.43.2")]
    where = cache / "aws-cli" / "2.43.2"
    assert (where / "CHANGELOG.rst").read_text(encoding="utf-8") == TEXT
    record = json.loads((where / "source.json").read_text(encoding="utf-8"))
    assert record["repository"] == changelog.REPO_URL
    assert record["ref"] == "2.43.2" and record["commit"] == "abc123"
    assert record["path"] == "CHANGELOG.rst"
    assert len(record["sha256"]) == 64 and record["read"]
    assert changelog.load("2.43.2", repo=tmp_path / "repo", cache=cache) == TEXT
    assert len(calls) == 1


def test_load_without_a_clone_or_with_a_bad_ref_gives_none(tmp_path, monkeypatch):
    cache = tmp_path / "sources"
    assert changelog.load("2.43.2", repo=tmp_path / "missing", cache=cache) is None
    assert not cache.exists()
    monkeypatch.setattr(changelog, "_from_git", lambda repo, ref: pytest.fail("git was run"))
    assert changelog.load("--output=x", repo=tmp_path, cache=cache) is None
    assert changelog.load("../2.43.2", repo=tmp_path, cache=cache) is None


def test_a_cache_that_cannot_be_written_still_gives_the_text(tmp_path, monkeypatch):
    monkeypatch.setattr(changelog, "_from_git", lambda repo, ref: (TEXT, ""))
    blocked = tmp_path / "file"
    blocked.write_text("a file where the directory should be", encoding="utf-8")
    assert changelog.load("2.43.2", repo=tmp_path, cache=blocked) == TEXT
