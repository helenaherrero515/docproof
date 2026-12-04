"""The hybrid index without SIE: chunks, lazy embedding per service, the vector cache,
ranking and fusion.

`FakeSIE` stands in for `docproof.sie.SIE`. Its vectors are word counts, so every score in
these tests can be worked out by hand: a dense vector counts the operation names in a
text, which makes each chunk a unit vector of its own, and a sparse vector counts option
names. The chunks come from the small service models in tests/fixtures/botocore.
"""

import json
from pathlib import Path

import pytest

import docproof.sie as sie_module
from docproof.retrieve import index as index_module
from docproof.retrieve.index import (
    CANDIDATES,
    Chunk,
    HybridIndex,
    Stats,
    default_cache,
    for_models,
    fuse,
    service_model_chunks,
)
from docproof.retrieve.sources import aws
from docproof.sie import SIEError, SIEUnavailable

FIXTURES = Path(__file__).parent / "fixtures" / "botocore"
# The operations of the fixture service, in chunk order.
OPERATIONS = (
    "create-widget", "delete-widget", "get-widget-blueprint", "list-parts", "list-widget-arns",
    "list-widgets",
)  # fmt: skip
OPTIONS = ("--widget-id", "--marker", "--widget-name")


def counts(words, text):
    return [float(text.count(word)) for word in words]


class FakeSIE:
    """Word-count vectors, and a record of every call. `fail` names the methods that raise."""

    def __init__(self, dense_words=OPERATIONS, sparse_words=OPTIONS, fail=()):
        self.dense_words = dense_words
        self.sparse_words = sparse_words
        self.fail = set(fail)
        self.calls = []

    def _called(self, method, texts, is_query):
        self.calls.append((method, list(texts), is_query))
        if method in self.fail:
            raise SIEError(f"{method} failed (402 QUOTA): add credits")

    def encode(self, texts, *, is_query=False):
        self._called("encode", texts, is_query)
        return [counts(self.dense_words, text) for text in texts]

    def encode_sparse(self, texts, *, is_query=False):
        self._called("encode_sparse", texts, is_query)
        weights = [counts(self.sparse_words, text) for text in texts]
        return [{token: w for token, w in enumerate(vector) if w} for vector in weights]

    def chunk_calls(self):
        """The calls that embedded chunks, as opposed to queries."""
        return [call for call in self.calls if not call[2]]


@pytest.fixture
def models():
    return aws.ServiceModels(FIXTURES)


@pytest.fixture
def sie():
    return FakeSIE()


def make(sie, models, cache_dir=None):
    return HybridIndex(sie, [service_model_chunks(models)], cache_dir=cache_dir)


def ids(candidates):
    return [candidate.id.split(".", 1)[1] for candidate in candidates]


# --- chunks ---------------------------------------------------------------------------------


def test_one_chunk_per_operation_with_a_stable_id(models, sie):
    chunks = make(sie, models).chunks("widgets")
    assert [chunk.id for chunk in chunks] == [f"widgets.{name}" for name in OPERATIONS]
    assert {chunk.service for chunk in chunks} == {"widgets"}
    assert {chunk.source for chunk in chunks} == {"service_model"}
    for chunk, name in zip(chunks, OPERATIONS, strict=True):
        assert chunk.text == aws.describe(models.operation("widgets", name))
    # Listing chunks is free.
    assert sie.calls == []


def test_a_service_no_source_knows_has_no_chunks(models, sie):
    index = make(sie, models)
    assert index.chunks("gadgets") == ()
    assert index.chunks(None) == () and index.chunks("") == ()


def test_another_source_adds_its_chunks(models, sie):
    def changelog(service):
        if service == "widgets":
            text = "list-parts gained --marker"
            yield Chunk("widgets.changelog.1.40.0", "widgets", text, "changelog")
            yield Chunk("widgets.changelog.empty", "widgets", "  ", "changelog")
            # An id a source before this one already gave: the first one is kept.
            yield Chunk("widgets.list-parts", "widgets", "another text", "changelog")

    index = HybridIndex(sie, [service_model_chunks(models), changelog])
    chunks = index.chunks("widgets")
    assert [chunk.id for chunk in chunks][-1] == "widgets.changelog.1.40.0"
    assert len(chunks) == len(OPERATIONS) + 1
    best = index.query("widgets", "what changed in list-parts --marker")
    assert {candidate.source for candidate in best[:2]} == {"service_model", "changelog"}
    assert best[0].id == "widgets.list-parts" and best[0].text.startswith("widgets list-parts (")


# --- ranking --------------------------------------------------------------------------------


def test_the_operation_the_vectors_point_at_ranks_first(models, sie):
    index = make(sie, models)
    found = index.query("widgets", "aws widgets get-widget-blueprint --widget-id w-1 out.bin")
    best = found[0]
    assert (best.id, best.service) == ("widgets.get-widget-blueprint", "widgets")
    assert best.text.startswith("widgets get-widget-blueprint (GetWidgetBlueprint) input: ")
    # The query and the chunk are the same unit vector; both hold `--widget-id` once.
    assert best.dense == pytest.approx(1.0) and best.sparse == pytest.approx(1.0)
    # First by dense. Three chunks tie on sparse, and delete-widget comes before it in
    # chunk order, so it is second there.
    assert best.score == pytest.approx(1 / 61 + 1 / 62)
    assert best.rerank is None
    # Every chunk of the service is a candidate, each once, best first.
    assert sorted(ids(found)) == sorted(OPERATIONS)
    assert [c.score for c in found] == sorted((c.score for c in found), reverse=True)
    assert all(c.dense == 0.0 for c in found[1:])


def test_chunks_are_embedded_as_documents_and_the_query_as_a_query(models, sie):
    make(sie, models).query("widgets", "delete-widget")
    texts = [chunk.text for chunk in make(sie, models).chunks("widgets")]
    assert sie.calls == [
        ("encode", texts, False),
        ("encode_sparse", texts, False),
        ("encode", ["delete-widget"], True),
        ("encode_sparse", ["delete-widget"], True),
    ]


def test_two_rankings_that_disagree_are_fused_by_rank(models, sie):
    index = make(sie, models)
    found = index.query("widgets", "list-widgets list-widgets delete-widget --widget-id --marker")
    by_id = {candidate.id.split(".", 1)[1]: candidate for candidate in found}
    # Dense: list-widgets, then delete-widget, then the rest at zero in chunk order.
    assert by_id["list-widgets"].dense == pytest.approx(2 / 5**0.5)
    assert by_id["delete-widget"].dense == pytest.approx(1 / 5**0.5)
    # Sparse: list-parts has both options, delete-widget and get-widget-blueprint one.
    assert [by_id[name].sparse for name in OPERATIONS] == [0.0, 1.0, 1.0, 2.0, 0.0, 0.0]
    # Neither winner comes first: delete-widget is second in both rankings.
    assert ids(found) == [
        "delete-widget", "list-parts", "get-widget-blueprint", "list-widgets", "create-widget",
        "list-widget-arns",
    ]  # fmt: skip
    assert by_id["delete-widget"].score == pytest.approx(1 / 62 + 1 / 62)
    assert by_id["list-parts"].score == pytest.approx(1 / 65 + 1 / 61)
    # A chunk with no sparse overlap is ranked by the dense side alone.
    assert by_id["list-widgets"].score == pytest.approx(1 / 61)


def test_fuse_sums_reciprocal_ranks():
    fused = fuse([[5, 1, 0], [3, 1]])
    assert fused == pytest.approx({5: 1 / 61, 1: 2 / 62, 0: 1 / 63, 3: 1 / 61})
    assert fuse([[7, 8]], k=1) == pytest.approx({7: 1 / 2, 8: 1 / 3})
    assert fuse([]) == {} and fuse([[], []]) == {}


def test_k_limits_the_candidates(models, sie):
    index = make(sie, models)
    assert CANDIDATES == 20
    assert ids(index.query("widgets", "delete-widget --widget-id", k=2)) == [
        "delete-widget", "get-widget-blueprint",
    ]  # fmt: skip
    assert index.query("widgets", "delete-widget", k=0) == []


# --- one service at a time ------------------------------------------------------------------


def test_only_the_service_that_is_queried_is_embedded(models, sie):
    index = make(sie, models)
    assert sie.calls == []
    index.query("widgets", "list-parts")
    embedded = [text for call in sie.chunk_calls() for text in call[1]]
    assert embedded and all(text.startswith("widgets ") for text in embedded)
    index.query("configservice", "describe-rules")
    assert [call[1] for call in sie.chunk_calls()][2:] == [
        ["configservice describe-rules (DescribeRules) input: --rule-names RuleNames (list); "
         "output: Rules"],
    ] * 2  # fmt: skip


@pytest.mark.parametrize("service, text", [
    ("gadgets", "create-gadget"), (None, "create-widget"), ("", "create-widget"),
    ("widgets", ""), ("widgets", "  \n"),
])  # fmt: skip
def test_an_unknown_service_or_an_empty_query_gives_nothing_and_asks_nothing(
    models, sie, tmp_path, service, text
):
    index = make(sie, models, tmp_path / "index")
    assert index.query(service, text) == []
    assert sie.calls == [] and index.stats.calls == 0
    assert not (tmp_path / "index").exists()


def test_an_index_without_a_client_lists_chunks_and_refuses_a_query(models):
    index = make(None, models)
    assert len(index.chunks("widgets")) == len(OPERATIONS)
    with pytest.raises(SIEUnavailable, match="no SIE client"):
        index.query("widgets", "create-widget")
    assert index.query("gadgets", "create-gadget") == []


# --- the vector cache -----------------------------------------------------------------------


def test_a_second_query_makes_no_call_for_the_chunks(models, sie):
    index = make(sie, models)
    index.query("widgets", "list-parts")
    assert len(sie.chunk_calls()) == 2
    index.query("widgets", "delete-widget")
    assert len(sie.chunk_calls()) == 2 and len(sie.calls) == 6


def test_a_second_run_reads_the_vectors_from_the_cache_directory(models, sie, tmp_path):
    cache = tmp_path / "index" / "awscli==1.46.3"
    first = make(sie, models, cache).query("widgets", "delete-widget --widget-id")
    assert [path.name for path in cache.iterdir()] == ["widgets.json"]
    stored = json.loads((cache / "widgets.json").read_text(encoding="utf-8"))
    assert stored["dense_model"] == sie_module.DENSE_MODEL
    assert stored["sparse_model"] == sie_module.SPARSE_MODEL
    assert len(stored["dense"]) == len(stored["sparse"]) == len(OPERATIONS)
    # A new index and a new client, as in a second run of the tool.
    again = FakeSIE()
    second = make(again, models, cache)
    assert second.query("widgets", "delete-widget --widget-id") == first
    assert again.chunk_calls() == []
    assert [call[0] for call in again.calls] == ["encode", "encode_sparse"]
    assert (second.stats.encode, second.stats.sparse, second.stats.chunks) == (1, 1, 0)


def damaged(stored: dict, how: str) -> str:
    if how == "not json":
        return "{not json"
    if how == "cut short":
        return json.dumps(stored)[:200]
    if how == "a list":
        return json.dumps([stored])
    if how == "a vector missing":
        stored["dense"] = stored["dense"][:-1]
    elif how == "a sparse vector missing":
        stored["sparse"] = stored["sparse"][:-1]
    elif how == "ragged":
        stored["dense"][2] = stored["dense"][2][:-1]
    elif how == "not a number":
        stored["dense"][0][0] = "x"
    elif how == "nan":
        return json.dumps(stored).replace("[1.0,", "[NaN,", 1)
    elif how == "infinite weight":
        stored["sparse"][1] = [[0, float("inf")]]
    elif how == "a key that is no token id":
        stored["sparse"][1] = [["zero", 1.0]]
    elif how == "no vectors":
        del stored["dense"]
    elif how == "empty vectors":
        stored["dense"] = [[] for _ in stored["dense"]]
    elif how == "another format":
        stored["version"] = 0
    return json.dumps(stored)


@pytest.mark.parametrize("how", [
    "not json", "cut short", "a list", "a vector missing", "a sparse vector missing", "ragged",
    "not a number", "nan", "infinite weight", "a key that is no token id", "no vectors",
    "empty vectors", "another format",
])  # fmt: skip
def test_a_damaged_cache_file_is_rebuilt_not_trusted(models, sie, tmp_path, how):
    expected = make(sie, models, tmp_path).query("widgets", "delete-widget --widget-id")
    path = tmp_path / "widgets.json"
    good = path.read_text(encoding="utf-8")
    path.write_text(damaged(json.loads(good), how), encoding="utf-8")
    again = FakeSIE()
    assert make(again, models, tmp_path).query("widgets", "delete-widget --widget-id") == expected
    assert len(again.chunk_calls()) == 2
    # ... and the file is whole again.
    assert json.loads(path.read_text(encoding="utf-8")) == json.loads(good)


def test_a_changed_chunk_text_invalidates_the_cache(models, sie, tmp_path):
    make(sie, models, tmp_path).query("widgets", "delete-widget")

    def changed(service):
        for chunk in service_model_chunks(models)(service):
            text = chunk.text + " (new in 1.47)" if chunk.id == "widgets.list-parts" else chunk.text
            yield Chunk(chunk.id, chunk.service, text)

    again = FakeSIE()
    HybridIndex(again, [changed], cache_dir=tmp_path).query("widgets", "delete-widget")
    assert len(again.chunk_calls()) == 2
    assert any(text.endswith("(new in 1.47)") for text in again.chunk_calls()[0][1])
    # The file now belongs to the changed chunks, so the first set is stale in its turn.
    back = FakeSIE()
    make(back, models, tmp_path).query("widgets", "delete-widget")
    assert len(back.chunk_calls()) == 2


@pytest.mark.parametrize("constant", ["DENSE_MODEL", "SPARSE_MODEL"])
def test_a_changed_model_id_invalidates_the_cache(models, sie, tmp_path, monkeypatch, constant):
    make(sie, models, tmp_path).query("widgets", "delete-widget")
    same = FakeSIE()
    make(same, models, tmp_path).query("widgets", "delete-widget")
    assert same.chunk_calls() == []
    monkeypatch.setattr(sie_module, constant, "another/model")
    other = FakeSIE()
    make(other, models, tmp_path).query("widgets", "delete-widget")
    assert len(other.chunk_calls()) == 2
    stored = json.loads((tmp_path / "widgets.json").read_text(encoding="utf-8"))
    assert stored[constant.lower()] == "another/model"


def test_without_a_cache_directory_nothing_is_written(models, sie, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    make(sie, models).query("widgets", "delete-widget")
    assert list(tmp_path.iterdir()) == []


def test_a_cache_directory_that_cannot_be_written_does_not_stop_the_query(models, sie, tmp_path):
    blocked = tmp_path / "index"
    blocked.write_text("a file where the directory should be", encoding="utf-8")
    index = make(sie, models, blocked / "awscli==1.46.3")
    assert ids(index.query("widgets", "delete-widget"))[0] == "delete-widget"
    assert blocked.read_text(encoding="utf-8") == "a file where the directory should be"


def test_default_cache_is_under_dot_docproof_per_target(models, sie, tmp_path, monkeypatch):
    assert default_cache("awscli==1.46.3") == Path(".docproof/index/awscli==1.46.3")
    assert default_cache("../../etc").parent == Path(".docproof/index")
    monkeypatch.chdir(tmp_path)
    index = for_models(sie, models, "awscli==2.43.2")
    assert index.chunks("widgets")[0].id == "widgets.create-widget"
    index.query("widgets", "create-widget")
    assert (tmp_path / ".docproof" / "index" / "awscli==2.43.2" / "widgets.json").is_file()


def test_for_models_takes_another_cache_directory(models, sie, tmp_path):
    for_models(sie, models, "awscli==1.46.3", cache_dir=tmp_path).query("widgets", "list-parts")
    assert (tmp_path / "widgets.json").is_file()


# --- failures and counts --------------------------------------------------------------------


@pytest.mark.parametrize("method", ["encode", "encode_sparse"])
def test_an_sie_error_propagates_and_nothing_is_stored(models, tmp_path, method):
    down = FakeSIE(fail=[method])
    index = make(down, models, tmp_path)
    with pytest.raises(SIEError, match="402 QUOTA"):
        index.query("widgets", "delete-widget")
    assert list(tmp_path.iterdir()) == []
    # Nothing half-built stays in memory either: with SIE back, the service is embedded.
    down.fail.clear()
    assert ids(index.query("widgets", "delete-widget"))[0] == "delete-widget"
    assert (tmp_path / "widgets.json").is_file()


def test_vectors_that_do_not_fit_the_chunks_are_an_sie_error(models, tmp_path):
    class Short(FakeSIE):
        def encode(self, texts, *, is_query=False):
            return super().encode(texts, is_query=is_query)[:-1]

    with pytest.raises(SIEError, match="do not fit the chunks of widgets"):
        make(Short(), models, tmp_path).query("widgets", "delete-widget")
    assert list(tmp_path.iterdir()) == []


def test_stored_vectors_of_another_size_are_dropped_and_embedded_again(models, sie, tmp_path):
    make(sie, models, tmp_path).query("widgets", "delete-widget")
    # The same model id now answers with one dimension more.
    wider = FakeSIE(dense_words=(*OPERATIONS, "widgets"))
    index = make(wider, models, tmp_path)
    with pytest.raises(SIEError, match="6 dimensions and the query has 7"):
        index.query("widgets", "delete-widget")
    assert not (tmp_path / "widgets.json").exists()
    assert ids(index.query("widgets", "delete-widget"))[0] == "delete-widget"
    assert len(wider.chunk_calls()) == 2


def test_the_calls_are_counted(models, sie, tmp_path):
    index = make(sie, models, tmp_path)
    assert index.stats == Stats() and index.stats.calls == 0
    index.query("widgets", "delete-widget")
    # Cold: the chunks and the query, each encoded both ways.
    assert (index.stats.encode, index.stats.sparse, index.stats.chunks) == (2, 2, 6)
    index.query("widgets", "list-parts")
    assert (index.stats.encode, index.stats.sparse, index.stats.chunks) == (3, 3, 6)
    assert index.stats.calls == 6 == len(sie.calls)
    # A failed call was still made.
    down = FakeSIE(fail=["encode"])
    failing = make(down, models)
    with pytest.raises(SIEError):
        failing.query("widgets", "delete-widget")
    assert (failing.stats.encode, failing.stats.sparse) == (1, 0)


def test_a_given_stats_object_is_used(models, sie):
    stats = Stats()
    index = HybridIndex(sie, [service_model_chunks(models)], stats=stats)
    index.query("widgets", "delete-widget")
    assert index.stats is stats and stats.calls == 4
    stats.record("sie")
    stats.record("models", "SIE rate limit")
    assert (stats.source, stats.reason) == ("models", "SIE rate limit")
    assert stats.answers == {"sie": 1, "models": 1}


def test_the_module_does_not_import_the_sdk():
    source = Path(index_module.__file__).read_text(encoding="utf-8")
    assert "sie_sdk" not in source
