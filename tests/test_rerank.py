"""Reranking without SIE: the floor, the one wider query, the empty answer, the fallback to
the service models and the call counts.

`FakeSIE` stands in for `docproof.sie.SIE`. Its dense vectors count operation names, so all
six chunks of the fixture service are always candidates, and its reranker scores come from
a function of the query and the document that each test supplies. The chunks come from
the small service models in tests/fixtures/botocore.
"""

from pathlib import Path

import pytest

from docproof.retrieve import rerank as rerank_module
from docproof.retrieve.index import Candidate, HybridIndex, Stats, service_model_chunks
from docproof.retrieve.rerank import (
    FLOOR,
    INSTRUCTION,
    evidence,
    searcher,
    signature,
    top,
    widen,
)
from docproof.retrieve.sources import aws
from docproof.sie import SIEError, SIEUnavailable

FIXTURES = Path(__file__).parent / "fixtures" / "botocore"
OPERATIONS = (
    "create-widget", "delete-widget", "get-widget-blueprint", "list-parts", "list-widget-arns",
    "list-widgets",
)  # fmt: skip
BANNER = (
    "usage: \nNote: AWS CLI version 2, the latest major version of the AWS CLI, is now stable "
    "and recommended for general use.\n\n"
    "usage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\n"
    "To see help text, you can run:\n\n  aws help\n  aws <command> help\n"
    "  aws <command> <subcommand> help\n\n"
)
ERROR = BANNER + "Unknown options: --name, bolt\n"
WRONG = "aws widgets create-widget --name bolt --color RED".split()


def operation_of(document: str) -> str:
    return document.split()[1]


def by_operation(**scores):
    """A reranker that scores a document by the operation it describes, whatever the query."""
    table = {name.replace("_", "-"): score for name, score in scores.items()}
    return lambda query, document: table.get(operation_of(document), 0.1)


class FakeSIE:
    """Word-count vectors, scores from `score(query, document)`, and a record of every call.
    `fail` maps a method name to the exception it raises."""

    def __init__(self, score=lambda query, document: 0.0, fail=None):
        self.score = score
        self.fail = dict(fail or {})
        self.calls = []

    def _called(self, method, *what):
        self.calls.append((method, *what))
        if method in self.fail:
            raise self.fail[method]

    def encode(self, texts, *, is_query=False):
        self._called("encode", list(texts), is_query)
        return [[float(text.count(name)) for name in OPERATIONS] + [1.0] for text in texts]

    def encode_sparse(self, texts, *, is_query=False):
        self._called("encode_sparse", list(texts), is_query)
        return [{0: 1.0 + text.count("--widget-id")} for text in texts]

    def rerank(self, query, documents, *, instruction=None):
        self._called("rerank", query, list(documents), instruction)
        scored = [(i, self.score(query, document)) for i, document in enumerate(documents)]
        return sorted(scored, key=lambda pair: -pair[1])

    def named(self, method):
        return [call for call in self.calls if call[0] == method]

    def queries(self):
        """The queries the reranker was asked, in order."""
        return [call[1] for call in self.named("rerank")]


@pytest.fixture
def models():
    return aws.ServiceModels(FIXTURES)


def make(sie, models, cache_dir=None):
    return HybridIndex(sie, [service_model_chunks(models)], cache_dir=cache_dir)


def described(models, *names):
    return [aws.describe(models.operation("widgets", name)) for name in names]


def candidate(name, text=None):
    text = text or f"widgets {name} (X) input: none"
    return Candidate(f"widgets.{name}", "widgets", text, "service_model", 0.0, 0.0, 0.0)


# --- top ------------------------------------------------------------------------------------


def test_top_returns_the_best_k_at_or_above_the_floor():
    sie = FakeSIE(by_operation(a=0.7, b=0.95, c=0.2, d=0.8, e=0.6))
    candidates = [candidate(name) for name in "abcde"]
    best = top(sie, "which one", candidates, floor=0.5)
    assert [(c.id, c.rerank) for c in best] == [
        ("widgets.b", 0.95), ("widgets.d", 0.8), ("widgets.a", 0.7),
    ]  # fmt: skip
    # The candidates themselves are not changed.
    assert all(c.rerank is None for c in candidates)
    assert [c.id for c in top(sie, "which one", candidates, k=1, floor=0.5)] == ["widgets.b"]
    assert len(top(sie, "which one", candidates, k=10, floor=0.5)) == 4


def test_the_floor_is_inclusive_and_nothing_below_it_is_returned():
    sie = FakeSIE(by_operation(a=0.5, b=0.4999))
    candidates = [candidate("a"), candidate("b")]
    assert [c.id for c in top(sie, "q", candidates, floor=0.5)] == ["widgets.a"]
    assert top(sie, "q", candidates, floor=0.51) == []
    # The default floor is the module's constant.
    assert FLOOR == 0.5
    assert [c.id for c in top(sie, "q", candidates)] == ["widgets.a"]


def test_top_sends_the_texts_and_the_instruction_and_counts_the_call():
    sie = FakeSIE(by_operation(a=0.9))
    stats = Stats()
    top(sie, "the query", [candidate("a", "text a"), candidate("b", "text b")], stats=stats)
    assert sie.calls == [("rerank", "the query", ["text a", "text b"], INSTRUCTION)]
    assert stats.rerank == 1 and stats.calls == 1


def test_top_orders_scores_itself_and_breaks_ties_by_candidate_order():
    class Unsorted(FakeSIE):
        def rerank(self, query, documents, *, instruction=None):
            return [(0, 0.6), (2, 0.9), (1, 0.9)]

    best = top(Unsorted(), "q", [candidate(name) for name in "abc"])
    assert [c.id for c in best] == ["widgets.b", "widgets.c", "widgets.a"]


def test_top_asks_nothing_when_there_is_nothing_to_score():
    sie = FakeSIE()
    stats = Stats()
    assert top(sie, "q", [], stats=stats) == []
    assert top(sie, "  ", [candidate("a")], stats=stats) == []
    assert top(sie, "q", [candidate("a")], k=0, stats=stats) == []
    assert sie.calls == [] and stats.rerank == 0


def test_top_lets_an_sie_error_through():
    sie = FakeSIE(fail={"rerank": SIEError("SIE rate limit on score()")})
    stats = Stats()
    with pytest.raises(SIEError, match="rate limit"):
        top(sie, "q", [candidate("a")], stats=stats)
    assert stats.rerank == 1  # the call was made


# --- evidence -------------------------------------------------------------------------------


def test_evidence_is_the_reranked_chunk_texts(models):
    sie = FakeSIE(by_operation(create_widget=0.93, delete_widget=0.71, list_parts=0.3))
    index = make(sie, models)
    assert evidence(index, sie, models, WRONG, ERROR) == described(
        models, "create-widget", "delete-widget"
    )
    assert (index.stats.source, index.stats.reason) == ("sie", "")
    assert index.stats.answers == {"sie": 1} and index.stats.widened == 0


def test_the_query_is_the_error_signature_plus_the_snippet(models):
    sie = FakeSIE(by_operation(create_widget=0.9))
    evidence(make(sie, models), sie, models, WRONG, ERROR)
    query = "Unknown options: --name, bolt\naws widgets create-widget --name bolt --color RED"
    assert sie.queries() == [query]
    # The index was asked the same thing, and the reranker saw every chunk of the service.
    assert [call[1] for call in sie.named("encode") if call[2]] == [[query]]
    assert sorted(operation_of(text) for text in sie.named("rerank")[0][2]) == sorted(OPERATIONS)
    assert sie.named("rerank")[0][3] == INSTRUCTION


def test_at_most_k_chunks(models):
    sie = FakeSIE(lambda query, document: 0.9)
    index = make(sie, models)
    assert len(evidence(index, sie, models, WRONG, ERROR)) == 3
    assert len(evidence(index, sie, models, WRONG, ERROR, k=1)) == 1
    assert len(evidence(index, sie, models, WRONG, ERROR, k=5)) == 5


def test_a_low_score_widens_the_query_once(models):
    def score(query, document):
        # The whole snippet convinces the reranker of nothing; the bare operation does.
        wide = query.endswith("aws widgets create-widget")
        return 0.8 if wide and operation_of(document) == "create-widget" else 0.2

    sie = FakeSIE(score)
    index = make(sie, models)
    assert evidence(index, sie, models, WRONG, ERROR) == described(models, "create-widget")
    # The wider query keeps the error signature, the service and the operation, and drops
    # the options and values of the snippet.
    assert sie.queries() == [
        "Unknown options: --name, bolt\naws widgets create-widget --name bolt --color RED",
        "Unknown options: --name, bolt\naws widgets create-widget",
    ]
    # Candidates were fetched again for the wider query.
    assert [call[1] for call in sie.named("encode") if call[2]] == [[q] for q in sie.queries()]
    assert (index.stats.source, index.stats.widened, index.stats.rerank) == ("sie", 1, 2)


def test_nothing_above_the_floor_after_one_wider_query_is_not_sure(models):
    sie = FakeSIE(by_operation(create_widget=0.49, delete_widget=0.3))
    index = make(sie, models)
    assert evidence(index, sie, models, WRONG, ERROR) == []
    # Once, not until something turns up.
    assert len(sie.queries()) == 2 and index.stats.widened == 1
    # SIE answered: this is "not sure", not a fallback to the models.
    assert (index.stats.source, index.stats.reason) == ("sie", "")
    assert aws.evidence_for(models, WRONG) != []


def test_a_lower_floor_lets_the_same_chunks_through(models):
    sie = FakeSIE(by_operation(create_widget=0.49, delete_widget=0.3))
    index = make(sie, models)
    assert evidence(index, sie, models, WRONG, ERROR, floor=0.4) == described(
        models, "create-widget"
    )
    assert index.stats.widened == 0


def test_a_wider_query_that_says_nothing_new_is_not_asked(models):
    sie = FakeSIE()
    index = make(sie, models)
    assert evidence(index, sie, models, "aws widgets list-widget-arns".split(), "") == []
    assert sie.queries() == ["aws widgets list-widget-arns"]
    assert index.stats.widened == 0


def test_an_operation_the_models_do_not_have_is_still_looked_up(models):
    # `evidence_for` has nothing to say here; the index can offer the operation's neighbours.
    argv = "aws widgets remove-widget --widget-id w-1".split()
    error = BANNER + "aws: error: argument operation: Invalid choice"
    assert aws.evidence_for(models, argv) == []
    sie = FakeSIE(by_operation(delete_widget=0.9))
    index = make(sie, models)
    assert evidence(index, sie, models, argv, error) == described(models, "delete-widget")
    assert index.stats.source == "sie"


@pytest.mark.parametrize("command", [
    "aws gadgets create-gadget --name x",   # no such service
    "aws s3 cp a.txt s3://bucket/",         # written in the CLI: no service model
    "aws widgets wait widget-exists",       # the same, in a modeled service
    "aws widgets",                          # no operation
    "",
])  # fmt: skip
def test_no_modeled_service_means_no_evidence_and_no_call(models, command):
    sie = FakeSIE(lambda query, document: 0.99)
    index = make(sie, models)
    assert evidence(index, sie, models, command.split(), ERROR) == []
    assert sie.calls == [] and index.stats.calls == 0
    assert (index.stats.source, index.stats.answers) == ("none", {"none": 1})


def test_without_models_there_is_no_evidence(models):
    sie = FakeSIE(lambda query, document: 0.99)
    index = make(sie, models)
    assert evidence(index, sie, None, WRONG, ERROR) == []
    assert evidence(None, None, None, WRONG, ERROR) == []
    assert sie.calls == [] and index.stats.source == "none"


# --- the fallback ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["encode", "encode_sparse", "rerank"])
@pytest.mark.parametrize("error", [
    SIEError("SIE refused score() for billing reasons (402 QUOTA): add credits"),
    SIEUnavailable("SIE_API_KEY is not set"),
])  # fmt: skip
def test_an_sie_error_falls_back_to_the_service_models_and_says_so(models, method, error):
    sie = FakeSIE(lambda query, document: 0.99, fail={method: error})
    index = make(sie, models)
    argv = "aws widgets list-widgets --widget-id w-1".split()
    found = evidence(index, sie, models, argv, "Unknown options: --widget-id, w-1")
    assert found == aws.evidence_for(models, argv)
    assert [operation_of(chunk) for chunk in found] == [
        "list-widgets", "delete-widget", "get-widget-blueprint",
    ]  # fmt: skip
    assert (index.stats.source, index.stats.reason) == ("models", str(error))
    assert index.stats.answers == {"models": 1}


def test_the_fallback_keeps_to_k(models):
    sie = FakeSIE(fail={"rerank": SIEError("down")})
    argv = "aws widgets list-widgets --widget-id w-1".split()
    assert len(evidence(make(sie, models), sie, models, argv, "", k=2)) == 2


def test_sie_coming_back_is_used_again(models):
    sie = FakeSIE(by_operation(create_widget=0.9), fail={"rerank": SIEError("down")})
    index = make(sie, models)
    evidence(index, sie, models, WRONG, ERROR)
    assert index.stats.source == "models"
    sie.fail.clear()
    assert evidence(index, sie, models, WRONG, ERROR) == described(models, "create-widget")
    assert (index.stats.source, index.stats.reason) == ("sie", "")
    assert index.stats.answers == {"models": 1, "sie": 1}


def test_no_client_or_no_index_is_the_model_only_evidence(models):
    # An index built without a client, as when there is no SIE key.
    index = make(None, models)
    assert evidence(index, None, models, WRONG, ERROR) == aws.evidence_for(models, WRONG)
    assert index.stats.source == "models" and "no SIE client" in index.stats.reason
    assert index.stats.calls == 0
    # No index at all.
    assert evidence(None, None, models, WRONG, ERROR) == aws.evidence_for(models, WRONG)
    # A client for the index and none for the reranker: nothing is spent on encoding.
    sie = FakeSIE()
    index = make(sie, models)
    assert evidence(index, None, models, WRONG, ERROR) == aws.evidence_for(models, WRONG)
    assert sie.calls == [] and index.stats.source == "models"


def test_an_error_that_is_not_sies_is_not_swallowed(models):
    sie = FakeSIE(fail={"rerank": ZeroDivisionError("a bug")})
    with pytest.raises(ZeroDivisionError):
        evidence(make(sie, models), sie, models, WRONG, ERROR)


# --- the call counts ------------------------------------------------------------------------


def test_one_repair_makes_five_calls_cold_and_three_warm(models, tmp_path):
    sie = FakeSIE(by_operation(create_widget=0.9))
    index = make(sie, models, tmp_path)
    evidence(index, sie, models, WRONG, ERROR)
    # Cold: the chunks and the query encoded both ways, and one rerank.
    assert (index.stats.encode, index.stats.sparse, index.stats.rerank) == (2, 2, 1)
    assert index.stats.calls == 5 == len(sie.calls) and index.stats.chunks == 6
    # Warm, in a second run: the query encoded both ways, and one rerank.
    again = FakeSIE(by_operation(create_widget=0.9))
    second = make(again, models, tmp_path)
    evidence(second, again, models, WRONG, ERROR)
    assert (second.stats.encode, second.stats.sparse, second.stats.rerank) == (1, 1, 1)
    assert second.stats.calls == 3 == len(again.calls) and second.stats.chunks == 0


def test_a_wider_query_costs_three_more_calls(models, tmp_path):
    sie = FakeSIE()
    index = make(sie, models, tmp_path)
    assert evidence(index, sie, models, WRONG, ERROR) == []
    assert (index.stats.encode, index.stats.sparse, index.stats.rerank) == (3, 3, 2)
    assert index.stats.calls == 8 == len(sie.calls)


# --- the agent's search ---------------------------------------------------------------------


def test_the_searcher_returns_chunk_texts_for_a_query(models):
    sie = FakeSIE(by_operation(get_widget_blueprint=0.9, create_widget=0.6))
    index = make(sie, models)
    search = searcher(index, sie, "widgets", models=models)
    assert search("which operation writes the blueprint to a file") == described(
        models, "get-widget-blueprint", "create-widget"
    )
    assert sie.queries() == ["which operation writes the blueprint to a file"]
    assert (index.stats.source, index.stats.calls) == ("sie", 5)
    # The next search finds the service already embedded.
    search("blueprint")
    assert index.stats.calls == 8


def test_the_searcher_widens_once_by_dropping_options_and_values(models):
    def score(query, document):
        # Only a query without options convinces the reranker.
        return 0.9 if "--" not in query and operation_of(document) == "create-widget" else 0.1

    sie = FakeSIE(score)
    index = make(sie, models)
    search = searcher(index, sie, "widgets", models=models)
    query = 'aws widgets create-widget --name "bolt" arn:aws:widgets:us-east-1:123:w/1 option?'
    assert search(query) == described(models, "create-widget")
    assert sie.queries() == [query, "widgets create-widget bolt option"]
    assert index.stats.widened == 1
    # Nothing either way: an empty answer after exactly two tries.
    nothing = FakeSIE()
    assert searcher(make(nothing, models), nothing, "widgets")("the --marker option") == []
    assert nothing.queries() == ["the --marker option", "widgets the option"]


def test_widen_keeps_the_service_and_the_plain_words():
    assert widen("omics create-share --share-name my_share", "omics") == "omics create-share"
    assert widen("What takes --work-unit-id (a token)?", "lakeformation") == (
        "lakeformation What takes a token"
    )
    # Nothing but options and values: the service alone asks nothing.
    assert widen("--name 123 file://x.json", "widgets") == ""
    assert widen("AWS widgets", "widgets") == ""


def test_a_searcher_whose_wider_query_is_empty_or_the_same_asks_once(models):
    sie = FakeSIE()
    index = make(sie, models)
    search = searcher(index, sie, "widgets")
    assert search("--name 123") == [] and search("widgets list-parts") == []
    assert sie.queries() == ["--name 123", "widgets list-parts"]
    assert index.stats.widened == 0


def test_the_searcher_falls_back_to_the_word_search_over_the_models(models):
    sie = FakeSIE(fail={"encode": SIEError("SIE rate limit on encode()")})
    index = make(sie, models)
    query = "widgets get-widget-blueprint outfile"
    assert searcher(index, sie, "widgets", models=models)(query) == aws.search(
        models, "widgets", query
    )
    assert (index.stats.source, index.stats.reason) == ("models", "SIE rate limit on encode()")
    assert len(searcher(index, sie, "widgets", models=models, k=1)(query)) == 1
    # Without models there is nothing to fall back on, and it still does not raise.
    assert searcher(index, sie, "widgets")(query) == []
    assert index.stats.source == "models"
    # No index at all, as when there is no SIE key.
    assert searcher(None, None, "widgets", models=models)(query) == aws.search(
        models, "widgets", query
    )


@pytest.mark.parametrize("service, query", [
    (None, "create-widget"), ("gadgets", "create-gadget"), ("widgets", "   "),
])  # fmt: skip
def test_the_searcher_finds_nothing_without_a_known_service_or_a_query(models, service, query):
    sie = FakeSIE(lambda query, document: 0.99)
    index = make(sie, models)
    assert searcher(index, sie, service, models=models)(query) == []
    assert sie.calls == [] and index.stats.source == "none"


def test_a_long_query_is_cut_before_it_is_sent(models):
    sie = FakeSIE()
    searcher(make(sie, models), sie, "widgets")("create-widget " + "x" * 5000)
    assert len(sie.queries()[0]) == rerank_module.ERROR_CHARS + rerank_module.CODE_CHARS
    long_error = "Parameter validation failed:\n" + "Invalid length for parameter x\n" * 100
    argv = ["aws", "widgets", "create-widget", "--tags", "k=" + "v" * 5000]
    sie = FakeSIE()
    evidence(make(sie, models), sie, models, argv, long_error)
    sign, command = sie.queries()[0].rsplit("\n", 1)
    assert len(sign) <= rerank_module.ERROR_CHARS and sign.endswith("for parameter x")
    assert len(command) == rerank_module.CODE_CHARS and command.startswith("aws widgets create-")


# --- the error signature --------------------------------------------------------------------


def test_the_signature_is_the_error_without_the_usage_banner():
    assert signature(ERROR) == "Unknown options: --name, bolt"
    v2 = (
        "\nusage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\n\n"
        "\naws: [ERROR]: Unknown options: --name, bolt\n\nMaybe you meant:\n"
        "  * --widget-name (instead of --name)\n"
    )
    assert signature(v2) == (
        "aws: [ERROR]: Unknown options: --name, bolt\nMaybe you meant:\n"
        "* --widget-name (instead of --name)"
    )
    assert signature("") == "" and signature(None) == "" and signature(BANNER) == ""


def test_the_signature_keeps_the_end_of_a_long_error():
    error = "\n".join(f"line {n}" for n in range(500)) + "\nthe last line"
    assert len(signature(error)) <= rerank_module.ERROR_CHARS
    assert signature(error).endswith("line 499\nthe last line")


def test_the_module_does_not_import_the_sdk():
    source = Path(rerank_module.__file__).read_text(encoding="utf-8")
    assert "sie_sdk" not in source
