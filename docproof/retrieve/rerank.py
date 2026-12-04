"""Reranks index candidates and returns the top chunks for a failure, or nothing (FR-6).

`top` scores candidates with the SIE reranker and keeps the best ones at or above `FLOOR`.
`evidence` is the bug card's evidence for a failed command and `searcher` is the repair
agent's `search_evidence`. Both ask the index for candidates, rerank them, and answer with
chunk texts.

Widen once, then "not sure". When no candidate reaches the floor, the search is repeated
once with a wider query, and when that finds nothing either the answer is an empty list:
weak evidence is not evidence. "Wider" means without anything that belongs to one
invocation, so that the query names a place in the reference instead of one command line:

- for a failure, the error signature plus `aws <service> <operation>`, with every option
  name and value of the snippet dropped. The options the CLI rejected stay, because the
  error signature names them;
- for the agent's search, the service plus the plain words of the query, with the option
  names (`--x`) and anything that reads as a value (ARNs, numbers, paths, JSON) dropped.

Candidates are fetched again for the wider query, so an operation next to the one the doc
named can come in, and they are scored against that wider query.

SIE down or over budget is not a crash. On an `SIEError` (or with no SIE client at all)
the answer is the model-only evidence that existed before the index: `aws.evidence_for`
for a failure and `aws.search` for the agent. Which one answered is recorded in the
index's `Stats` (`index.stats.source` is "sie", "models" or "none", and `reason` holds
the error), next to the counts of SIE calls, so a report can say where its evidence came
from and the ablation can count calls. An empty answer from SIE is not a reason to fall
back: it means "not sure".

Queries hold error output and text from other people's docs. They go to SIE as text;
nothing in them is acted on.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from docproof.retrieve.index import Candidate, HybridIndex, Stats
from docproof.retrieve.sources import aws
from docproof.sie import SIEError, SIEUnavailable

# Chunks on the bug card and in one answer to the agent's search.
TOP = 3
# The lowest reranker score that counts as evidence. A starting point, to be tuned on the
# hand labels: the reranker has not been run live (there is no SIE key yet), so this is not
# measured. 0.5 is chosen because the model card of the Qwen3 reranker computes its score
# as the probability of "yes, this document answers the query", which makes 0.5 the point
# where a chunk is more likely relevant than not. If SIE returns the score on another
# scale, this number is wrong and must be set again.
FLOOR = 0.5
# What the reranker is asked to judge. Ours, constant, and separate from the query.
INSTRUCTION = (
    "Given a command that failed and its error message, or a question about a command, "
    "find the reference text that shows the correct current syntax for it."
)
# How much of the error and of the command a query keeps. The error message is at the end
# of stderr, so the error keeps its tail and the command its head. Together they have to
# fit the sparse model's 512-token window; the sizes are not tested live.
ERROR_CHARS = 500
CODE_CHARS = 500

# The statuses of `aws.inspect_command` that name a service the models hold. A custom
# command (`s3 cp`) is written in the CLI itself, and the index holds only service models.
_LOOKED_UP = frozenset({"ok", "unknown_operation"})
# Lines of the CLI's usage banner, which say nothing about the failure.
_BANNER = re.compile(
    r"usage:|Note: AWS CLI version 2|To see help text|aws help$|aws <command> ", re.IGNORECASE
)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_AROUND_A_WORD = "\"'`.,;:()[]{}?!"


def top(
    sie: Any,
    query: str,
    candidates: Sequence[Candidate],
    *,
    k: int = TOP,
    floor: float = FLOOR,
    stats: Stats | None = None,
) -> list[Candidate]:
    """The best `k` candidates whose reranker score is at or above `floor`, best first,
    each with its score in `rerank`.

    One `sie.rerank` call, counted in `stats`; none when there is nothing to score. Empty
    when no candidate reaches the floor. Raises `SIEError` when SIE cannot answer."""
    candidates = list(candidates)
    if not candidates or not query.strip() or k < 1:
        return []
    if stats is not None:
        stats.rerank += 1
    texts = [candidate.text for candidate in candidates]
    scored = sie.rerank(query, texts, instruction=INSTRUCTION)
    ranked = sorted(scored, key=lambda pair: (-pair[1], pair[0]))
    passed = [(index, score) for index, score in ranked if score >= floor]
    return [replace(candidates[index], rerank=score) for index, score in passed[:k]]


def evidence(
    index: HybridIndex | None,
    sie: Any,
    models: aws.ServiceModels | None,
    argv: Sequence[str],
    error: str | None,
    *,
    k: int = TOP,
    floor: float = FLOOR,
) -> list[str]:
    """Evidence chunks for a failed command, best first, at most `k`.

    The query is the error signature plus the snippet. Empty when nothing reaches the
    floor after one wider query ("not sure"), and when the command names no modeled
    service, which costs no SIE call. When SIE cannot be used the chunks are those of
    `aws.evidence_for`. `index.stats.source` says which of the three happened."""
    stats = _stats(index)
    found = aws.inspect_command(models, argv) if models is not None else None
    if found is None or found["status"] not in _LOOKED_UP:
        return _answer(stats, "none", [])
    if index is None:
        return _answer(stats, "models", aws.evidence_for(models, argv, limit=k), "no index")
    service = found["service"]
    if not index.chunks(service):
        return _answer(stats, "none", [])
    sign = signature(error)
    narrow = _lines(sign, " ".join(argv)[:CODE_CHARS])
    wide = _lines(sign, f"aws {service} {found['operation']}")
    try:
        best = _search(index, sie, service, narrow, wide, k, floor)
    except SIEError as exc:
        return _answer(stats, "models", aws.evidence_for(models, argv, limit=k), str(exc))
    return _answer(stats, "sie", [candidate.text for candidate in best])


def searcher(
    index: HybridIndex | None,
    sie: Any,
    service: str | None,
    *,
    models: aws.ServiceModels | None = None,
    k: int = TOP,
    floor: float = FLOOR,
) -> Callable[[str], list[str]]:
    """The `Search` callable of the agent's `search_evidence` tool, for one service.

    A query returns at most `k` chunk texts, best first, and nothing when no chunk reaches
    the floor after one wider query or when the service is unknown. `models` is what the
    search falls back on when SIE cannot be used (`aws.search`); without it the fallback
    is an empty answer."""
    stats = _stats(index)

    def from_models(query: str, reason: str) -> list[str]:
        found = aws.search(models, service, query, limit=k) if models is not None else []
        return _answer(stats, "models", found, reason)

    def search(query: str) -> list[str]:
        query = str(query).strip()[: ERROR_CHARS + CODE_CHARS]
        if not service or not query:
            return _answer(stats, "none", [])
        if index is None:
            return from_models(query, "no index")
        if not index.chunks(service):
            return _answer(stats, "none", [])
        try:
            best = _search(index, sie, service, query, widen(query, service), k, floor)
        except SIEError as exc:
            return from_models(query, str(exc))
        return _answer(stats, "sie", [candidate.text for candidate in best])

    return search


def signature(error: str | None) -> str:
    """What an error says once the CLI's usage banner is taken away: the last
    `ERROR_CHARS` characters of the lines that are left."""
    lines = (line.strip() for line in (error or "").splitlines())
    kept = [line for line in lines if line and not _BANNER.match(line)]
    return "\n".join(kept)[-ERROR_CHARS:].strip()


def widen(query: str, service: str) -> str:
    """The agent's query made wider: the service and the plain words of the query.

    Option names and anything that reads as a value are dropped. Empty when no word is
    left, because the service name alone asks nothing."""
    words = []
    for token in query.split():
        word = token.strip(_AROUND_A_WORD)
        if _WORD.fullmatch(word) and word.lower() not in ("aws", service.lower()):
            words.append(word)
    return " ".join([service, *words]) if words else ""


def _search(
    index: HybridIndex, sie: Any, service: str, narrow: str, wide: str, k: int, floor: float
) -> list[Candidate]:
    """Candidates for `narrow`, reranked; then once more for `wide` when none reached the
    floor. A wide query that is empty or says the same as the narrow one is not asked."""
    if sie is None:
        raise SIEUnavailable("no SIE client: set SIE_API_KEY to rerank evidence")
    stats = index.stats
    best = top(sie, narrow, index.query(service, narrow), k=k, floor=floor, stats=stats)
    if best or not wide.strip() or wide.split() == narrow.split():
        return best
    stats.widened += 1
    return top(sie, wide, index.query(service, wide), k=k, floor=floor, stats=stats)


def _stats(index: HybridIndex | None) -> Stats:
    """Where to record: the index's own stats, or a throwaway when there is no index."""
    return index.stats if index is not None else Stats()


def _answer(stats: Stats, source: str, texts: list[str], reason: str = "") -> list[str]:
    stats.record(source, reason)
    return texts


def _lines(*parts: str) -> str:
    return "\n".join(part for part in parts if part)
