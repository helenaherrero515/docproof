"""Hybrid index over tool sources: dense and sparse vectors from SIE, fused by rank (FR-6).

What is indexed. Three sources, from `for_models`: the AWS service models, one chunk per
operation, whose text is `aws.describe` of it and whose id is `<service>.<operation>`
(source "service_model"); for CLI v2 targets the migration notes, what v2 removed or
changed from v1, with ids `migration.<release>.<n>` (source "migration"); and the CLI's
changelog for the target's version, one chunk per entry of the service, with ids
`changelog.<release>.<n>` (source "changelog"). Both come from `CHANGELOG.rst` of the
aws/aws-cli tag of the target's version, cached under `.docproof/sources/`
(`docproof.retrieve.sources.changelog` says how, and which entries belong to a service).
The repo has no help-text source yet. A source is a function from a service name to that
service's chunks (`Source`); a new one is passed to `HybridIndex` next to the others and
needs no other change here.

One service at a time. A failed command names its service, and embedding every AWS service
up front would spend the whole SIE credit. So a service's chunks are embedded the first
time that service is queried, dense with `sie.encode` and sparse with `sie.encode_sparse`,
and the vectors are saved as `<cache_dir>/<service>.json`. The file carries the two model
ids and a hash of the chunk ids and texts; it is used only when all of them match and
every vector in it is well formed. Anything else (a damaged file, a new CLI version, a
changed model) is embedded again and written over. The SIE client has its own cache, keyed
by one text: it answers a repeated query. The file here is what lets a second run, with a
client that keeps nothing on disk, make no call for a service's chunks.

A query. The text is encoded both ways, the service's chunks are ranked by cosine
similarity (dense) and by sparse dot product, and the two rankings are joined by reciprocal
rank fusion. A chunk with no sparse overlap is in the dense ranking only. A service no
source knows gives nothing: there is no fallback to the whole corpus. Pure Python: a
service has at most a few hundred operations.

Only `docproof.sie` talks to SIE: this module calls the client it is given and counts
those calls in `Stats`. An `SIEError` propagates; `docproof.retrieve.rerank` decides what
an unavailable SIE means. Chunk texts and queries hold text from other people's docs and
from error output: they are passed to SIE as text and never read as instructions.
"""

import hashlib
import json
import math
import os
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from operator import mul
from pathlib import Path
from typing import Any

import docproof.sie as sie_module
from docproof.retrieve.sources import aws, changelog
from docproof.sie import SIEError, SIEUnavailable

# How many fused candidates go on to the reranker.
CANDIDATES = 20
# The constant of reciprocal rank fusion, as in the paper that introduced it (Cormack,
# Clarke and Buettcher, 2009). A larger value flattens the gap between ranks.
RRF_K = 60
_CACHE_VERSION = 1


@dataclass(frozen=True)
class Chunk:
    """One piece of reference text. `id` is stable across runs; `source` says what kind of
    reference it comes from."""

    id: str
    service: str
    text: str
    source: str = "service_model"


@dataclass(frozen=True)
class Candidate:
    """A chunk with its scores for one query.

    `dense` is the cosine similarity, `sparse` the sparse dot product and `score` the
    fusion of the two rankings. `rerank` is None until `docproof.retrieve.rerank.top` has
    scored the candidate."""

    id: str
    service: str
    text: str
    source: str
    dense: float
    sparse: float
    score: float
    rerank: float | None = None


# A service name -> the chunks of that service. Called once per service and index.
Source = Callable[[str], Iterable[Chunk]]


@dataclass
class Stats:
    """What retrieval asked of SIE and where its answers came from.

    `encode`, `sparse` and `rerank` count the calls made to `sie.encode`,
    `sie.encode_sparse` and `sie.rerank`. A call is counted when it is made, whether or
    not it succeeds and whether or not the client's own cache answers it; one call for a
    service's chunks is one request per 64 texts inside the client. `chunks` is the number
    of chunk texts sent to be embedded (each goes to both models).

    `source` says where the last answer of `docproof.retrieve.rerank` came from: "sie"
    (the index and the reranker; an empty answer means "not sure"), "models" (SIE could
    not be used, so the service models answered alone; `reason` says why) or "none"
    (nothing was looked up: the command names no modeled service). `answers` counts the
    answers per source and `widened` the answers that needed the wider query."""

    encode: int = 0
    sparse: int = 0
    rerank: int = 0
    chunks: int = 0
    widened: int = 0
    answers: dict[str, int] = field(default_factory=dict)
    source: str = ""
    reason: str = ""

    @property
    def calls(self) -> int:
        """Every SIE call counted so far."""
        return self.encode + self.sparse + self.rerank

    def record(self, source: str, reason: str = "") -> None:
        """Note where an answer came from, and why when it was not SIE."""
        self.source, self.reason = source, reason
        self.answers[source] = self.answers.get(source, 0) + 1


@dataclass(frozen=True)
class _Vectors:
    """The vectors of one service's chunks, in chunk order. `norms` are the lengths of
    the dense vectors, computed once."""

    dense: list[list[float]]
    norms: list[float]
    sparse: list[dict[int, float]]


class HybridIndex:
    """Dense and sparse vectors over the chunks of `sources`, built one service at a time.

    `sie` is a `docproof.sie.SIE` (None gives an index that can list chunks and raises
    `SIEUnavailable` on a query). `cache_dir` keeps the vectors on disk, one file per
    service; without it they live as long as this object. `stats` counts the SIE calls."""

    def __init__(
        self,
        sie: Any,
        sources: Sequence[Source],
        *,
        cache_dir: Path | None = None,
        stats: Stats | None = None,
    ) -> None:
        self._sie = sie
        self._sources = tuple(sources)
        self._cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.stats = stats if stats is not None else Stats()
        self._chunks: dict[str, tuple[Chunk, ...]] = {}
        self._vectors: dict[str, _Vectors] = {}

    def chunks(self, service: str | None) -> tuple[Chunk, ...]:
        """The chunks of one service from every source, without any SIE call.

        Empty when no source knows the service. A chunk with no text is left out, and of
        two chunks with one id the first source's is kept."""
        if not service:
            return ()
        if service not in self._chunks:
            found: dict[str, Chunk] = {}
            for source in self._sources:
                for chunk in source(service):
                    if chunk.text.strip():
                        found.setdefault(chunk.id, chunk)
            self._chunks[service] = tuple(found.values())
        return self._chunks[service]

    def query(self, service: str | None, text: str, *, k: int = CANDIDATES) -> list[Candidate]:
        """The `k` chunks of `service` that fit `text` best, by fused rank, best first.

        Embeds the service's chunks first when no valid vectors are stored for them.
        Empty, with no SIE call, for an unknown service or an empty text. Raises
        `SIEError` when SIE cannot answer."""
        chunks = self.chunks(service)
        if not chunks or not text or not text.strip() or k < 1:
            return []
        if self._sie is None:
            raise SIEUnavailable("the retrieval index was given no SIE client")
        vectors = self._vectors_of(service, chunks)
        self.stats.encode += 1
        dense_query = self._sie.encode([text], is_query=True)
        self.stats.sparse += 1
        sparse_query = self._sie.encode_sparse([text], is_query=True)
        asked = _parse(dense_query, sparse_query, 1)
        if asked is None:
            raise SIEError("SIE returned no usable vectors for the query")
        if len(asked.dense[0]) != len(vectors.dense[0]):
            self._forget(service)
            raise SIEError(
                f"the stored vectors of {service} have {len(vectors.dense[0])} dimensions and "
                f"the query has {len(asked.dense[0])}: they were dropped, and the next query "
                "embeds the service again"
            )
        dense = [
            _cosine(asked.dense[0], asked.norms[0], vector, norm)
            for vector, norm in zip(vectors.dense, vectors.norms, strict=True)
        ]
        sparse = [_dot(asked.sparse[0], weights) for weights in vectors.sparse]
        positions = range(len(chunks))
        by_dense = sorted(positions, key=lambda i: (-dense[i], i))
        by_sparse = sorted((i for i in positions if sparse[i] > 0), key=lambda i: (-sparse[i], i))
        fused = fuse([by_dense, by_sparse])
        best = sorted(fused, key=lambda i: (-fused[i], i))[:k]
        return [
            Candidate(
                id=chunks[i].id,
                service=chunks[i].service,
                text=chunks[i].text,
                source=chunks[i].source,
                dense=dense[i],
                sparse=sparse[i],
                score=fused[i],
            )
            for i in best
        ]

    def _vectors_of(self, service: str, chunks: tuple[Chunk, ...]) -> _Vectors:
        """The vectors of a service's chunks: from memory, from a valid file, or from SIE."""
        if service not in self._vectors:
            key = _key(chunks)
            vectors = self._read(service, key, len(chunks))
            if vectors is None:
                texts = [chunk.text for chunk in chunks]
                self.stats.chunks += len(texts)
                self.stats.encode += 1
                dense = self._sie.encode(texts)
                self.stats.sparse += 1
                sparse = self._sie.encode_sparse(texts)
                vectors = _parse(dense, sparse, len(chunks))
                if vectors is None:
                    raise SIEError(f"SIE returned vectors that do not fit the chunks of {service}")
                self._write(service, key, vectors)
            self._vectors[service] = vectors
        return self._vectors[service]

    def _path(self, service: str) -> Path:
        return self._cache_dir / f"{_safe(service)}.json"

    def _read(self, service: str, key: dict[str, Any], count: int) -> _Vectors | None:
        """The stored vectors, or None when there are none that can be trusted."""
        if self._cache_dir is None:
            return None
        try:
            stored = json.loads(self._path(service).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(stored, dict) or any(stored.get(k) != v for k, v in key.items()):
            return None  # another model, another CLI version or another file format
        return _parse(stored.get("dense"), stored.get("sparse"), count)

    def _write(self, service: str, key: dict[str, Any], vectors: _Vectors) -> None:
        if self._cache_dir is None:
            return
        stored = {
            **key,
            "dense": vectors.dense,
            "sparse": [sorted(weights.items()) for weights in vectors.sparse],
        }
        path = self._path(service)
        scratch = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            scratch.write_text(json.dumps(stored), encoding="utf-8")
            os.replace(scratch, path)
        except OSError:
            # The vectors are in memory, so this run goes on. The next run embeds the
            # service again, which `Stats` will show.
            _remove(scratch)

    def _forget(self, service: str) -> None:
        self._vectors.pop(service, None)
        if self._cache_dir is not None:
            _remove(self._path(service))


def service_model_chunks(models: aws.ServiceModels) -> Source:
    """The source that describes each operation of a service from its service model."""

    def chunks(service: str) -> Iterable[Chunk]:
        for name in models.operations(service):
            operation = models.operation(service, name)
            if operation is not None:
                yield Chunk(
                    id=f"{operation.service}.{operation.name}",
                    service=operation.service,
                    text=aws.describe(operation),
                )

    return chunks


def changelog_sources(
    models: aws.ServiceModels,
    target: str,
    *,
    text: Callable[[str], str | None] | None = None,
) -> list[Source]:
    """The changelog sources of a target: the migration notes (CLI v2 targets only), then
    the changelog entries of each service (see `docproof.retrieve.sources.changelog`).

    `text` maps a CLI version to its changelog text; by default `changelog.load`. It is
    asked once, the first time a source is called, so building an index reads nothing.
    Empty for a target that names no CLI version. Under v2, an entry that is a migration
    note is in the migration source only, so no text is embedded twice."""
    version = changelog.version_of(target)
    if version is None:
        return []
    read = text if text is not None else changelog.load
    parsed: list[list[changelog.Entry]] = []
    v2 = version.startswith("2.")

    def entries() -> list[changelog.Entry]:
        if not parsed:
            parsed.append(changelog.parse(read(version) or ""))
        return parsed[0]

    def changes(service: str) -> Iterable[Chunk]:
        for entry in changelog.for_service(entries(), service, models.custom_commands(service)):
            if not (v2 and changelog.is_migration(entry)):
                yield Chunk(entry.id, service, entry.describe(), "changelog")

    if not v2:
        return [changes]
    known = set(models.services())

    def is_known(name: str) -> bool:
        return name in known or bool(models.custom_commands(name))

    def migration(service: str) -> Iterable[Chunk]:
        if not is_known(service):
            return
        commands = models.custom_commands(service)
        for entry in changelog.migration_for(entries(), service, commands, is_known):
            yield Chunk(entry.migration_id, service, entry.describe(), "migration")

    return [migration, changes]


def default_cache(target: str) -> Path:
    """`.docproof/index/<target>` under the current directory (already gitignored)."""
    return Path(".docproof") / "index" / _safe(target)


def for_models(
    sie: Any,
    models: aws.ServiceModels,
    target: str,
    *,
    cache_dir: Path | None = None,
    text: Callable[[str], str | None] | None = None,
) -> HybridIndex:
    """The index over one target (`awscli==1.46.3`): its service models, its changelog and,
    for CLI v2, the migration notes (`changelog_sources`, which `text` is passed to). The
    vectors are kept under `default_cache(target)` unless `cache_dir` names another place."""
    where = cache_dir if cache_dir is not None else default_cache(target)
    sources = [service_model_chunks(models), *changelog_sources(models, target, text=text)]
    return HybridIndex(sie, sources, cache_dir=where)


def fuse(rankings: Sequence[Sequence[int]], k: int = RRF_K) -> dict[int, float]:
    """Reciprocal rank fusion: an item scores the sum of 1 / (k + rank) over the rankings
    that hold it, with ranks counted from 1. An item missing from a ranking gets nothing
    from it."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            fused[item] = fused.get(item, 0.0) + 1.0 / (k + rank)
    return fused


def _safe(name: str) -> str:
    """A name as one path component."""
    return re.sub(r"[^\w.=+-]", "_", name)


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _key(chunks: Sequence[Chunk]) -> dict[str, Any]:
    """What stored vectors must match to be used: the file format, the two models that
    made them and the chunks they were made from."""
    listed = json.dumps([[chunk.id, chunk.text] for chunk in chunks])
    return {
        "version": _CACHE_VERSION,
        "dense_model": sie_module.DENSE_MODEL,
        "sparse_model": sie_module.SPARSE_MODEL,
        "chunks": hashlib.sha256(listed.encode("utf-8")).hexdigest(),
    }


def _parse(dense: Any, sparse: Any, count: int) -> _Vectors | None:
    """`count` dense and sparse vectors as `_Vectors`, or None when they are not that.

    Used on what a cache file holds and on what SIE returns, so neither is trusted: every
    dense vector must have the same non-zero length, every weight must be a finite number
    and every sparse key a token id."""
    try:
        dense = [[float(x) for x in vector] for vector in dense]
        sparse = [_weights(vector) for vector in sparse]
    except (TypeError, ValueError):
        return None
    sizes = {len(vector) for vector in dense}
    if len(dense) != count or len(sparse) != count or len(sizes) != 1 or 0 in sizes:
        return None
    # One inf or nan makes a sum inf or nan, so the sum tells whether all are finite.
    if not all(math.isfinite(sum(vector)) for vector in dense):
        return None
    if not all(math.isfinite(sum(weights.values())) for weights in sparse):
        return None
    return _Vectors(dense, [math.sqrt(sum(map(mul, v, v))) for v in dense], sparse)


def _weights(vector: Any) -> dict[int, float]:
    """A sparse vector, given as {token id: weight} or as [token id, weight] pairs."""
    pairs = vector.items() if isinstance(vector, dict) else vector
    weights: dict[int, float] = {}
    for token, weight in pairs:
        if isinstance(token, bool) or not isinstance(token, int):
            raise TypeError("a sparse vector is keyed by token ids")
        weights[token] = float(weight)
    return weights


def _cosine(a: list[float], a_norm: float, b: list[float], b_norm: float) -> float:
    if not a_norm or not b_norm:
        return 0.0
    return sum(map(mul, a, b)) / (a_norm * b_norm)


def _dot(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(weight * b[token] for token, weight in a.items() if token in b)
