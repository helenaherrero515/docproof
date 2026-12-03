"""The one thin SIE client. Every SIE call in the project goes through this module.

It wraps the ``sie-sdk`` client (0.11.5): it adds caching by input hash, one bounded wait
budget, and errors that say what to do. It does not reimplement HTTP.

What the SDK already does, read in its source (``sie_sdk/client/sync.py`` and
``_shared.py``), so this module does not do it again:

- It waits out a cold model (503 ``PROVISIONING`` and ``MODEL_LOADING``) and retries a
  429, sleeping for the server's ``Retry-After`` each time, until ``provision_timeout_s``
  is spent (900 s by default). Then it raises ``RateLimitError`` with ``retry_after``.
- It never retries 401, 402, 403 or a read timeout.

So this module hands the SDK one budget (``max_wait_s``) as ``provision_timeout_s`` and
retries a ``RateLimitError`` itself only while that same budget has room, at most
``max_retries`` times. With the real SDK the budget is already spent when the error
arrives, so the two layers never multiply.

There is no SIE call shape named classify, decide or guard in the SDK. Classify is
``extract`` with ``labels``, Decide is ``system_one`` (an ``extract`` call with typed
questions), and Guard is ``chat_completions`` with a guard model.

Nothing here turns a failed or malformed answer into a score: every failure is an
``SIEError``. ``sie_sdk`` is imported on first use, so this module imports and ``SIE()``
constructs without the SDK and without a key.
"""

import hashlib
import json
import math
import numbers
import os
import re
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# Model ids, in one place. Each is the ``sie_id`` passed to the SDK. "On Serverless" is
# what https://superlinked.com/models showed on 2026-12-03; no call has confirmed it yet
# (tests/test_sie_live.py does, once a key exists).

# Classify. The plan names GLiClass large v3 (knowledgator/gliclass-large-v3.0), which the
# catalog lists as "run in your cloud" only. This is the GLiClass model on Serverless.
# Call shape: https://superlinked.com/models/knowledgator-gliclass-instruct-large-v1-0
CLASSIFY_MODEL = "knowledgator/gliclass-instruct-large-v1.0"
# Decide. The plan names "laya or gliner2.5-decide". Laya (convaiinnovations/laya) is in
# the SIE README but not in the catalog; this one is on Serverless and is the model the
# SDK's own system_one docstring uses. It reads 512 tokens, questions included.
DECIDE_MODEL = "fastino/GLiNER2.5-Decide"
# Dense vectors (1024 dims). https://superlinked.com/docs/cloud/quickstart/
DENSE_MODEL = "BAAI/bge-m3"
# Sparse vectors. The plan names SPLADE-v3 (naver/splade-v3), which is not on Serverless.
# This is the SPLADE model that is. BAAI/bge-m3 also returns a sparse output.
SPARSE_MODEL = "prithivida/Splade_PP_en_v2"
# Reranker. https://superlinked.com/models/qwen-qwen3-reranker-4b
RERANK_MODEL = "Qwen/Qwen3-Reranker-4B"
# Structured extraction, 512 tokens. https://superlinked.com/models/fastino-gliner2-large-v1
EXTRACT_MODEL = "fastino/gliner2-large-v1"
# Document to markdown. https://superlinked.com/models/docling
MARKDOWN_MODEL = "docling"
# Guard: a generation model that answers "Safety: ...\nCategories: ...". The other guard
# on Serverless that the plan names is ibm-granite/granite-guardian-3.0-2b (Yes/No).
# https://superlinked.com/models/qwen-qwen3guard-gen-4b
GUARD_MODEL = "Qwen/Qwen3Guard-Gen-4B"

# Refuse an input longer than the model's window instead of letting it through: the docs
# say an over-long GLiClass input can come back corrupted. Documented for the gliclass
# family in https://superlinked.com/docs/reference/api/ ("Per-request options").
CLASSIFY_OPTIONS = {"overflow_policy": "error"}

ENCODE_BATCH = 64
_CACHE_VERSION = 1
_MISS = object()
_GUARD_VERDICT = re.compile(r"^\s*Safety:\s*(Safe|Unsafe|Controversial)\s*$", re.I | re.M)
_GUARD_CATEGORIES = re.compile(r"^\s*Categories:\s*(.+?)\s*$", re.I | re.M)


class SIEError(RuntimeError):
    """Anything that went wrong talking to SIE. The message says what to do."""


class SIEUnavailable(SIEError):
    """SIE cannot be used at all right now: no key, no SDK, unreachable, or the account
    cannot run requests. Asking again with another input will not help."""


class SIE:
    """Cached, bounded access to the SIE models DocProof uses.

    ``client`` is an object with the ``sie_sdk.SIEClient`` methods. Left as None, the real
    client is built on first use from ``SIE_API_KEY`` (and ``SIE_BASE_URL`` if set).
    ``cache_dir`` keeps answers on disk; without it they are kept in memory.
    ``max_wait_s`` bounds everything one call may wait: a cold model, rate limits and
    retries together. ``sleep`` and ``clock`` are injectable for tests.
    """

    def __init__(
        self,
        client: Any = None,
        *,
        cache_dir: Path | None = None,
        max_retries: int = 4,
        max_wait_s: float = 300.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.max_retries = max_retries
        self.max_wait_s = max_wait_s
        self._sleep = sleep
        self._clock = clock
        self._memory: dict[str, str] = {}
        self._lock = threading.Lock()

    # Capabilities

    def models(self) -> list[str]:
        """Ids of the models this SIE endpoint serves. A metadata read: free, not cached."""
        listed = self._call("list_models", wait=False)
        try:
            return sorted(str(model["name"]) for model in listed)
        except (TypeError, KeyError) as exc:
            raise SIEError(
                "SIE returned a model list without names; check the sie-sdk version"
            ) from exc

    def classify(self, text: str, labels: Sequence[str]) -> list[tuple[str, float]]:
        """Zero-shot classification: the labels the model returned with scores, best first."""
        labels = list(labels)
        if not text.strip() or len(labels) < 2 or len(set(labels)) != len(labels):
            raise SIEError("classify needs a non-empty text and two or more distinct labels")

        def compute() -> list[list[Any]]:
            result = self._call(
                "extract", CLASSIFY_MODEL, {"text": text}, labels=labels, options=CLASSIFY_OPTIONS
            )
            rows = _field(_item(result, CLASSIFY_MODEL), "classifications", list, CLASSIFY_MODEL)
            scored = []
            for row in rows:
                label = row.get("label") if isinstance(row, dict) else None
                if label not in labels:
                    raise SIEError(f"{CLASSIFY_MODEL} returned a label that was not asked for")
                scored.append([label, _probability(row.get("score"), CLASSIFY_MODEL)])
            if not scored:
                raise SIEError(f"{CLASSIFY_MODEL} returned no classification for the text")
            return sorted(scored, key=lambda pair: -pair[1])

        inputs = {"text": text, "labels": labels, "options": CLASSIFY_OPTIONS}
        ranked = self._cached("classify", CLASSIFY_MODEL, inputs, compute)
        return [(label, score) for label, score in ranked]

    def decide(self, question: str, context: str) -> float:
        """The probability, 0 to 1, that the answer to ``question`` about ``context`` is yes.

        An input that does not fit the model's window raises: the SDK never truncates it.
        """
        if not question.strip() or not context.strip():
            raise SIEError("decide needs a non-empty question and a non-empty context")

        def compute() -> float:
            questions = {"q": {"type": "noul", "instructions": question}}
            result = self._call("system_one", DECIDE_MODEL, context, questions)
            try:
                answer = result["answers"]["q"]["noul"]
            except (TypeError, KeyError) as exc:
                raise SIEError(f"{DECIDE_MODEL} returned no yes/no probability") from exc
            return _probability(answer, DECIDE_MODEL)

        inputs = {"question": question, "context": context}
        return self._cached("decide", DECIDE_MODEL, inputs, compute)

    def encode(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """One dense vector per text."""

        def dense(result: Any) -> list[float]:
            return [_number(x, DENSE_MODEL) for x in _field(result, "dense", None, DENSE_MODEL)]

        return self._encode(DENSE_MODEL, "dense", texts, is_query, dense)

    def encode_sparse(
        self, texts: Sequence[str], *, is_query: bool = False
    ) -> list[dict[int, float]]:
        """One sparse vector per text, as {token id: weight}."""

        def sparse(result: Any) -> list[list[Any]]:
            vector = _field(result, "sparse", dict, SPARSE_MODEL)
            indices, values = vector.get("indices"), vector.get("values")
            if indices is None or values is None or len(indices) != len(values):
                raise SIEError(f"{SPARSE_MODEL} returned a malformed sparse vector")
            return [
                [int(i), _number(v, SPARSE_MODEL)] for i, v in zip(indices, values, strict=True)
            ]

        pairs = self._encode(SPARSE_MODEL, "sparse", texts, is_query, sparse)
        return [{index: weight for index, weight in vector} for vector in pairs]

    def rerank(
        self, query: str, documents: Sequence[str], *, instruction: str | None = None
    ) -> list[tuple[int, float]]:
        """(index into ``documents``, score) for every document, most relevant first."""
        documents = list(documents)
        if not query.strip() or not documents:
            raise SIEError("rerank needs a non-empty query and at least one document")

        def compute() -> list[list[Any]]:
            items = [{"id": str(i), "text": text} for i, text in enumerate(documents)]
            result = self._call(
                "score", RERANK_MODEL, {"text": query}, items, instruction=instruction
            )
            ranked = []
            for entry in _field(result, "scores", list, RERANK_MODEL):
                try:
                    ranked.append([int(entry["item_id"]), _number(entry["score"], RERANK_MODEL)])
                except (TypeError, KeyError, ValueError) as exc:
                    raise SIEError(f"{RERANK_MODEL} returned a malformed score entry") from exc
            if sorted(index for index, _ in ranked) != list(range(len(documents))):
                raise SIEError(f"{RERANK_MODEL} did not score every document exactly once")
            return sorted(ranked, key=lambda pair: -pair[1])

        inputs = {"query": query, "documents": documents, "instruction": instruction}
        ranked = self._cached("rerank", RERANK_MODEL, inputs, compute)
        return [(index, score) for index, score in ranked]

    def extract(
        self,
        text: str,
        *,
        labels: Sequence[str] | None = None,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Entities for ``labels`` and structured data for ``schema``.

        Returns {"entities": [{"text", "label", "score", "start", "end"}], "data": {...}}.
        """
        if not text.strip() or not (labels or schema):
            raise SIEError("extract needs a non-empty text and labels or a schema")
        labels = list(labels) if labels else None

        def compute() -> dict[str, Any]:
            result = _item(
                self._call(
                    "extract", EXTRACT_MODEL, {"text": text}, labels=labels, output_schema=schema
                ),
                EXTRACT_MODEL,
            )
            data = result.get("data") or {}
            try:
                entities = [
                    {
                        "text": str(entity["text"]),
                        "label": str(entity["label"]),
                        "score": _probability(entity["score"], EXTRACT_MODEL),
                        "start": entity.get("start"),
                        "end": entity.get("end"),
                    }
                    for entity in result.get("entities") or []
                ]
                json.dumps(data)
            except (TypeError, KeyError, ValueError) as exc:
                raise SIEError(f"{EXTRACT_MODEL} returned a malformed result") from exc
            return {"entities": entities, "data": data}

        inputs = {"text": text, "labels": labels, "schema": schema}
        return self._cached("extract", EXTRACT_MODEL, inputs, compute)

    def to_markdown(self, document: Path) -> str:
        """A PDF, DOCX or HTML file as markdown."""
        path = Path(document)
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise SIEError(f"cannot read {path}: {exc.strerror or exc}") from exc

        def compute() -> str:
            result = _item(
                self._call("extract", MARKDOWN_MODEL, {"document": path}), MARKDOWN_MODEL
            )
            data = _field(result, "data", dict, MARKDOWN_MODEL)
            return _field(data, "markdown", str, MARKDOWN_MODEL)

        inputs = {"sha256": hashlib.sha256(content).hexdigest(), "suffix": path.suffix.lower()}
        return self._cached("to_markdown", MARKDOWN_MODEL, inputs, compute)

    def guard(self, text: str) -> dict[str, Any]:
        """A safety verdict on ``text``.

        Returns {"verdict": "safe" | "controversial" | "unsafe", "categories": [...]}.
        An answer that is not in the model's two-line format raises: there is no default.
        """
        if not text.strip():
            raise SIEError("guard needs a non-empty text")

        def compute() -> dict[str, Any]:
            result = self._call(
                "chat_completions",
                GUARD_MODEL,
                [{"role": "user", "content": text}],
                max_completion_tokens=64,
                temperature=0,
            )
            try:
                answer = result["choices"][0]["message"]["content"]
            except (TypeError, KeyError, IndexError) as exc:
                raise SIEError(f"{GUARD_MODEL} returned no message") from exc
            verdict = _GUARD_VERDICT.search(answer) if isinstance(answer, str) else None
            listed = _GUARD_CATEGORIES.search(answer) if verdict else None
            if not verdict or not listed:
                raise SIEError(
                    f"{GUARD_MODEL} returned no readable verdict; treat the text as unscreened"
                )
            names = [name.strip() for name in listed.group(1).split(",")]
            categories = [name for name in names if name and name.lower() != "none"]
            return {"verdict": verdict.group(1).lower(), "categories": categories}

        return self._cached("guard", GUARD_MODEL, {"text": text}, compute)

    # Shared machinery

    def _encode(
        self,
        model: str,
        output: str,
        texts: Sequence[str],
        is_query: bool,
        parse: Callable[[Any], Any],
    ) -> list[Any]:
        """Encode ``texts`` in batches, calling SIE only for the ones not cached."""
        texts = list(texts)
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise SIEError("encode needs non-empty texts")
        keys = [
            _cache_key(f"encode:{output}", model, {"text": text, "is_query": is_query})
            for text in texts
        ]
        vectors = [self._cache_get(key) for key in keys]
        missing = [i for i, vector in enumerate(vectors) if vector is _MISS]
        for start in range(0, len(missing), ENCODE_BATCH):
            batch = missing[start : start + ENCODE_BATCH]
            results = self._call(
                "encode",
                model,
                [{"text": texts[i]} for i in batch],
                output_types=[output],
                is_query=True if is_query else None,
            )
            if not isinstance(results, list) or len(results) != len(batch):
                raise SIEError(f"{model} did not return one vector per text")
            for i, result in zip(batch, results, strict=True):
                try:
                    vectors[i] = parse(result)
                except (TypeError, KeyError, ValueError) as exc:
                    raise SIEError(f"{model} returned a malformed vector") from exc
                self._cache_put(keys[i], vectors[i])
        return vectors

    def _call(self, method: str, *args: Any, wait: bool = True, **kwargs: Any) -> Any:
        """Call one SDK client method inside the wait budget and translate its errors."""
        client = self._get_client()
        call = getattr(client, method, None)
        if call is None:
            raise SIEUnavailable(
                f"the installed sie-sdk has no {method}(): upgrade it (0.11.5 has it)"
            )
        what = f"{method}({args[0]})" if args and isinstance(args[0], str) else f"{method}()"
        deadline = self._clock() + self.max_wait_s
        retries = 0
        while True:
            if wait:
                # The SDK does its own waiting inside this budget; see the module docstring.
                kwargs["provision_timeout_s"] = max(deadline - self._clock(), 1.0)
            try:
                return call(*args, **kwargs)
            except Exception as exc:
                if not _is_rate_limit(exc):
                    raise _translate(exc, what) from exc
                hint = getattr(exc, "retry_after", None)
                delay = hint if _is_delay(hint) else min(2.0**retries, 30.0)
                retries += 1
                if retries > self.max_retries or delay >= deadline - self._clock():
                    raise SIEError(
                        f"SIE rate limit on {what}: gave up after {retries - 1} retries within "
                        f"{self.max_wait_s:.0f} s. Send fewer requests at once or try again later"
                    ) from exc
                self._sleep(delay)

    def _get_client(self) -> Any:
        with self._lock:
            if self._client is None:
                self._client = _build_client()
            return self._client

    def _cached(self, method: str, model: str, inputs: Any, compute: Callable[[], Any]) -> Any:
        key = _cache_key(method, model, inputs)
        value = self._cache_get(key)
        if value is _MISS:
            value = compute()
            self._cache_put(key, value)
        return value

    def _cache_get(self, key: str) -> Any:
        # Answers are held as JSON text, in memory as on disk, so a caller can never
        # change a cached answer by changing the object it was given.
        text = self._memory.get(key)
        if text is None and self._cache_dir is not None:
            try:
                text = self._cache_path(key).read_text(encoding="utf-8")
            except OSError:
                text = None
        if text is None:
            return _MISS
        try:
            value = json.loads(text)["value"]
        except (ValueError, KeyError, TypeError):
            return _MISS  # a damaged file: ask SIE again
        self._memory[key] = text
        return value

    def _cache_put(self, key: str, value: Any) -> None:
        text = json.dumps({"value": value})
        self._memory[key] = text
        if self._cache_dir is None:
            return
        path = self._cache_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        scratch.write_text(text, encoding="utf-8")
        os.replace(scratch, path)

    def _cache_path(self, key: str) -> Path:
        return self._cache_dir / key[:2] / f"{key}.json"


def _build_client() -> Any:
    """The real SDK client for SIE Serverless, or for ``SIE_BASE_URL`` when that is set."""
    try:
        from sie_sdk import SIEClient
    except ImportError as exc:
        raise SIEUnavailable(
            "the sie-sdk package is not installed: run pip install 'docproof[sie]' "
            "(it needs Python 3.12 or later)"
        ) from exc
    if not (
        os.environ.get("SIE_API_KEY", "").strip() or os.environ.get("SIE_BASE_URL", "").strip()
    ):
        raise SIEUnavailable(
            "SIE_API_KEY is not set: export a US-region key from console.superlinked.com "
            "(EU keys cannot run inference yet), or set SIE_BASE_URL for a self-hosted server"
        )
    try:
        return SIEClient()
    except ValueError as exc:
        raise SIEUnavailable(f"the SIE client could not be configured: {_scrub(str(exc))}") from exc


def _cache_key(method: str, model: str, inputs: Any) -> str:
    payload = json.dumps([_CACHE_VERSION, method, model, inputs], sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _item(result: Any, model: str) -> dict[str, Any]:
    """One extract result, refused when the server marked the item as failed."""
    if not isinstance(result, dict):
        raise SIEError(f"{model} returned an unexpected result; check the sie-sdk version")
    error = result.get("error")
    if error:
        code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else error
        hint = " Shorten the input." if code == "INPUT_TOO_LONG" else ""
        raise SIEError(
            f"{model} could not process the input ({code}): {_scrub(str(message))}.{hint}"
        )
    return result


def _field(result: Any, name: str, kind: type | None, model: str) -> Any:
    value = result.get(name) if isinstance(result, dict) else None
    if value is None or (kind is not None and not isinstance(value, kind)):
        raise SIEError(f"{model} returned no usable '{name}'; check that the model supports it")
    return value


def _number(value: Any, model: str) -> float:
    if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
        raise SIEError(f"{model} returned a score that is not a finite number")
    return float(value)


def _probability(value: Any, model: str) -> float:
    number = _number(value, model)
    if not 0.0 <= number <= 1.0:
        raise SIEError(f"{model} returned a score outside 0 to 1")
    return number


def _is_delay(value: Any) -> bool:
    return (
        isinstance(value, numbers.Real)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def _class_names(exc: BaseException) -> set[str]:
    # By name, so that no SDK import is needed to recognise the SDK's exceptions.
    return {cls.__name__ for cls in type(exc).__mro__}


def _is_rate_limit(exc: BaseException) -> bool:
    return "RateLimitError" in _class_names(exc) or getattr(exc, "status_code", None) == 429


def _scrub(text: str) -> str:
    """``text`` without the API key, should a message ever echo it, and cut to a line or two."""
    key = os.environ.get("SIE_API_KEY", "").strip()
    if key:
        text = text.replace(key, "[SIE_API_KEY]")
    return text.strip()[:300]


def _translate(exc: Exception, what: str) -> SIEError:
    """The SDK's exception as an SIEError that says what to do next."""
    if isinstance(exc, SIEError):
        return exc
    names = _class_names(exc)
    status = getattr(exc, "status_code", None)
    code = getattr(exc, "code", None)
    detail = _scrub(str(exc))
    if "SIEConnectionError" in names:
        return SIEUnavailable(
            f"cannot reach SIE for {what}: check the network and SIE_BASE_URL. {detail}"
        )
    if names & {"ProvisioningError", "ModelLoadingError", "LoraLoadingError"}:
        return SIEUnavailable(
            f"the model for {what} was still starting when the wait budget ran out: "
            f"try again in a minute or raise max_wait_s. {detail}"
        )
    if status == 401:
        return SIEUnavailable(
            f"SIE rejected the credentials for {what} (401 {code}): set SIE_API_KEY to a valid "
            "US-region key from console.superlinked.com"
        )
    if status == 402:
        return SIEUnavailable(
            f"SIE refused {what} for billing reasons (402 {code}): add credits or raise the "
            "key's spend limit at console.superlinked.com"
        )
    if status == 403:
        # ACCOUNT_SUSPENDED and ACCOUNT_PENDING_REVIEW stop every call; other 403s are
        # about one model or region.
        kind = SIEUnavailable if str(code).startswith("ACCOUNT_") else SIEError
        return kind(
            f"SIE refused {what} for this account or region (403 {code}): check the account "
            f"state in console.superlinked.com and that the key is a US-region key. {detail}"
        )
    if status == 404 or code == "MODEL_NOT_FOUND":
        return SIEError(
            f"{what}: this SIE endpoint does not serve that model (404 {code}). Pick one with "
            "the catalog's On Serverless filter (superlinked.com/models) and change the "
            f"constant in docproof/sie.py. {detail}"
        )
    if code == "INPUT_TOO_LONG":
        return SIEError(f"{what}: the input is longer than the model reads. Shorten it. {detail}")
    if "ModelLoadFailedError" in names:
        return SIEError(f"{what}: SIE could not load the model; pick another model. {detail}")
    if isinstance(status, int) and status >= 500:
        return SIEError(
            f"{what} failed on the SIE side ({status} {code}); try again later. {detail}"
        )
    if isinstance(status, int):
        return SIEError(f"SIE rejected {what} ({status} {code}); fix the request. {detail}")
    return SIEError(f"{what} failed ({type(exc).__name__}): {detail}")
