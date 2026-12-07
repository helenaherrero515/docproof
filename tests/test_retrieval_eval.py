"""FR-6's measurement without SIE: a hit, the kinds of miss, the rate and the stop when SIE
is down.

`FakeSIE` stands in for `docproof.sie.SIE`, as in tests/test_rerank.py: its dense vectors
count operation names, so every chunk of the fixture service is a candidate, and its
reranker scores come from a function of the query and the document. The chunks come from
the small service models in tests/fixtures/botocore.
"""

import json
from pathlib import Path

import pytest

from docproof.eval import metrics
from docproof.eval import retrieval as fr6
from docproof.retrieve.index import HybridIndex, service_model_chunks
from docproof.retrieve.sources import aws
from docproof.sie import SIEError

FIXTURES = Path(__file__).parent / "fixtures" / "botocore"
OPERATIONS = (
    "create-widget", "delete-widget", "get-widget-blueprint", "list-parts", "list-widget-arns",
    "list-widgets",
)  # fmt: skip
TARGET = "awscli==1.46.3"
BANNER = (
    "usage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\n"
    "To see help text, you can run:\n\n  aws help\n"
)


def operation_of(document: str) -> str:
    return document.split()[1]


def named_in_query(query, document):
    """The reranker likes the operation the query names, and nothing else."""
    return 0.9 if operation_of(document) in query.split() else 0.1


class FakeSIE:
    """Word-count vectors, scores from `score(query, document)`, and a record of every call.
    `fail` maps a method name to the exception it raises."""

    def __init__(self, score=named_in_query, fail=None):
        self.score = score
        self.fail = dict(fail or {})
        self.calls = []

    def _called(self, method):
        self.calls.append(method)
        if method in self.fail:
            raise self.fail[method]

    def encode(self, texts, *, is_query=False):
        self._called("encode")
        return [[float(text.count(name)) for name in OPERATIONS] + [1.0] for text in texts]

    def encode_sparse(self, texts, *, is_query=False):
        self._called("encode_sparse")
        return [{0: 1.0} for _ in texts]

    def rerank(self, query, documents, *, instruction=None):
        self._called("rerank")
        scored = [(i, self.score(query, document)) for i, document in enumerate(documents)]
        return sorted(scored, key=lambda pair: -pair[1])


@pytest.fixture
def models():
    return aws.ServiceModels(FIXTURES)


def make(sie, models):
    return HybridIndex(sie, [service_model_chunks(models)])


def drift(name, broken, answer, *, portable=True, unknown="--name"):
    """A pair as `eval.backtest` writes it."""
    return {
        "id": f"widgets/{name}.rst#0",
        "file": f"widgets/{name}.rst",
        "index": 0,
        "broken": {
            "side": "v1", "target": TARGET, "repo": "https://example.invalid/docs",
            "sha": "abc1234", "index": 0, "line": 5, "code": broken,
            "outcome": "rejected_unknown_option", "error": f"{BANNER}\nUnknown options: {unknown}",
            "returncode": 255,
        },
        "answer": {
            "side": "v2", "target": "awscli==2.43.2", "index": 0, "line": 5, "code": answer,
            "outcome": "accepted_by_cli", "outcome_under_broken": "accepted_by_cli",
        },
        "answer_portable": portable,
    }  # fmt: skip


HIT = drift("create", "aws widgets create-widget --name bolt", "aws widgets create-widget "
            "--widget-name bolt")  # fmt: skip
HIT_TOO = drift("delete", "aws widgets delete-widget --id w-1",
                "aws widgets delete-widget --widget-id w-1", unknown="--id")  # fmt: skip
# The maintainer moved to another operation; the reranker keeps the one the doc named.
MOVED = drift("parts", "aws widgets list-parts --widget w-1",
              "aws widgets list-widgets --status PENDING", unknown="--widget")  # fmt: skip
CUSTOM = drift("copy", "aws s3 cp a.txt s3://bucket/ --recurse",
               "aws s3 cp a.txt s3://bucket/ --recursive", unknown="--recurse")  # fmt: skip
NOT_PORTABLE = drift("old", "aws widgets list-widgets --state X",
                     "aws widgets list-widgets --status PENDING", portable=False)  # fmt: skip


def test_expected_names_the_chunk_of_the_fixed_commands_operation(models):
    ids = {chunk.id for chunk in service_model_chunks(models)("widgets")}
    assert fr6.expected(models, HIT) == "widgets.create-widget"
    assert fr6.expected(models, HIT) in ids
    assert fr6.expected(models, MOVED) == "widgets.list-widgets"
    assert fr6.expected(models, CUSTOM) is None


def test_a_hit_is_the_fixed_operation_among_the_top_chunks(models):
    sie = FakeSIE()
    row = fr6.score_pair(HIT, make(sie, models), sie, models)
    assert row["hit"] is True and row["miss"] is None
    assert row["top"] == ["widgets.create-widget"]
    assert row["expected"] == "widgets.create-widget" and row["indexed"] is True
    assert row["source"] == "sie"
    # Two to embed the service, two for the query, one rerank.
    assert row["calls"] == len(sie.calls) == 5


def test_a_miss_when_the_top_3_lack_the_fixed_operation(models):
    sie = FakeSIE()
    row = fr6.score_pair(MOVED, make(sie, models), sie, models)
    assert row["hit"] is False and row["miss"] == "not_in_top_3"
    assert row["top"] == ["widgets.list-parts"]
    assert row["indexed"] is True


def test_a_miss_when_nothing_reaches_the_floor(models):
    sie = FakeSIE(score=lambda query, document: 0.1)
    row = fr6.score_pair(HIT, make(sie, models), sie, models)
    assert row["hit"] is False and row["miss"] == "below_floor" and row["top"] == []
    assert sie.calls.count("rerank") == 2  # the narrow query and the one wider query


def test_a_pair_whose_service_has_no_chunks_is_a_miss_and_costs_no_call(models):
    sie = FakeSIE()
    index = make(sie, models)
    row = fr6.score_pair(CUSTOM, index, sie, models)
    assert row["hit"] is False and row["miss"] == "no_chunks"
    assert row["top"] == [] and row["indexed"] is False and row["source"] == "none"
    assert sie.calls == [] and row["calls"] == 0


def test_the_rate_counts_every_scorable_pair(models):
    sie = FakeSIE()
    pairs = fr6.scorable([HIT, MOVED, NOT_PORTABLE, CUSTOM, HIT_TOO])
    assert [pair["id"] for pair in pairs] == [p["id"] for p in (HIT, MOVED, CUSTOM, HIT_TOO)]
    result = fr6.measure(pairs, sie, lambda target: models, lambda target: make(sie, models))
    assert result["hit_rate"] == metrics.rate(2, 4)
    assert result["met"] is False  # 50% is under FR-6's 70%
    assert result["indexed"] == metrics.rate(2, 3)
    assert result["misses"] == {"no_chunks": [CUSTOM["id"]], "not_in_top_3": [MOVED["id"]]}
    assert [row["id"] for row in result["rows"]] == [pair["id"] for pair in pairs]
    # Every SIE call is counted once: one embedding of the service, three queries.
    assert result["sie"]["calls"] == len(sie.calls) == 2 + 3 * 3
    assert result["sie"]["rerank"] == 3


def test_the_target_is_met_at_70_percent():
    rows = [
        {
            "id": str(n),
            "hit": n < 7,
            "operation_hit": n < 7,
            "added_options": ["--widget-name"],
            "indexed": True,
            "miss": None if n < 7 else "below_floor",
        }
        for n in range(10)
    ]
    result = fr6.summarize(rows)
    assert result["hit_rate"]["rate"] == 0.7 and result["met"] is True
    assert result["operation_rate"]["rate"] == 0.7
    assert result["with_added_options"]["n"] == 10
    assert result["misses"] == {"below_floor": ["7", "8", "9"]}


def test_the_operation_alone_is_not_a_hit_when_an_option_the_fix_adds_is_missing(models):
    pair = drift("colour", "aws widgets create-widget --name bolt",
                 "aws widgets create-widget --widget-name bolt --colour-of-it red")  # fmt: skip
    sie = FakeSIE()
    row = fr6.score_pair(pair, make(sie, models), sie, models)
    assert row["operation_hit"] is True and row["hit"] is False
    assert row["miss"] == "options_missing"
    assert row["added_options"] == ["--colour-of-it", "--widget-name"]
    assert row["options_missing"] == ["--colour-of-it"]


def test_an_option_counts_only_as_a_whole_word():
    assert fr6._named("--name", ["create-widget input: --widget-name WidgetName"]) is False
    assert fr6._named("--widget-name", ["input: --widget-name WidgetName (string)"]) is True


def test_sie_down_stops_the_measurement_instead_of_falling_back(models):
    sie = FakeSIE(fail={"rerank": SIEError("SIE rate limit")})
    with pytest.raises(fr6.Unavailable, match="rate limit"):
        fr6.measure([HIT], sie, lambda target: models, lambda target: make(sie, models))


def test_main_without_a_key_measures_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    pairs = tmp_path / "pairs.jsonl"
    pairs.write_text(json.dumps(HIT) + "\n", encoding="utf-8")
    out = tmp_path / "retrieval.json"
    assert fr6.main(["--pairs", str(pairs), "--out", str(out)]) == 2
    assert "SIE_API_KEY is not set" in capsys.readouterr().err
    assert not out.exists()


def test_main_writes_the_result(tmp_path, monkeypatch, capsys, models):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SIE_API_KEY", "test-key")
    sie = FakeSIE()
    monkeypatch.setattr("docproof.sie.SIE", lambda: sie)
    monkeypatch.setattr(fr6.retrieval, "for_models", lambda client, m, target: make(client, m))
    pairs = tmp_path / "pairs.jsonl"
    pairs.write_text("".join(json.dumps(p) + "\n" for p in (HIT, MOVED)), encoding="utf-8")
    out = tmp_path / "eval" / "retrieval.json"
    code = fr6.main(["--pairs", str(pairs), "--out", str(out), "--models", str(FIXTURES)])
    assert code == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["hit_rate"] == metrics.rate(1, 2) and written["scorable"] == 2
    printed = capsys.readouterr().out
    assert "1 of 2 scorable pairs" in printed and "test-key" not in printed
