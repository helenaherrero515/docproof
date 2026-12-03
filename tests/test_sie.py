"""docproof.sie without a network: caching, the wait budget, error translation, shapes.

Three kinds of client stand in for SIE:

- no client at all, for the no-key and no-SDK paths;
- ``FakeClient``, whose answers are built by the SDK's own parsers and whose errors are
  the SDK's own exception classes, and whose every call is checked against the real
  ``SIEClient`` signature at the end of the test;
- the real ``SIEClient`` over an ``httpx.MockTransport``, so the wrapper is also run
  against the SDK's real request building, retry loop and response parsing.

A shape change in the SDK breaks these tests. Tests that need the SDK skip without it.
"""

import inspect
import json
import subprocess
import sys

import pytest

from docproof import sie as sie_module
from docproof.sie import SIE, SIEError, SIEUnavailable

LABELS = ["the command is wrong", "a file is missing"]


class Clock:
    """Time that only moves when something sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeClient:
    """Answers in order. An exception is raised, a callable is called, anything else returned."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def _next(self, name, args, kwargs):
        self.calls.append((name, args, dict(kwargs)))
        if not self.outcomes:
            raise AssertionError(f"unexpected SIE call: {name}")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome(*args, **kwargs) if callable(outcome) else outcome

    def extract(self, *args, **kwargs):
        return self._next("extract", args, kwargs)

    def system_one(self, *args, **kwargs):
        return self._next("system_one", args, kwargs)

    def encode(self, *args, **kwargs):
        return self._next("encode", args, kwargs)

    def score(self, *args, **kwargs):
        return self._next("score", args, kwargs)

    def chat_completions(self, *args, **kwargs):
        return self._next("chat_completions", args, kwargs)

    def list_models(self, *args, **kwargs):
        return self._next("list_models", args, kwargs)


class SDK:
    """The parts of the installed SDK the tests build answers and errors from."""

    def __init__(self):
        import numpy
        import sie_sdk
        from sie_sdk.client import _shared
        from sie_sdk.systemone import system_one_result

        self.np = numpy
        self.module = sie_sdk
        self.shared = _shared
        self.system_one_result = system_one_result

    def classified(self, *pairs):
        rows = [{"label": label, "score": score} for label, score in pairs]
        return self.shared.parse_extract_results([{"classifications": rows}])[0]

    def extracted(self, item):
        return self.shared.parse_extract_results([item])[0]

    def decided(self, answer):
        """What ``SIEClient.system_one`` returns for one yes/no question."""

        def system_one(model, state, questions, **kwargs):
            return self.system_one_result(model, self.extracted({"data": {"q": answer}}), questions)

        return system_one

    def dense(self, *vectors):
        items = [{"dense": {"values": self.np.array(v, dtype=self.np.float32)}} for v in vectors]
        return self.shared.parse_encode_results(items)

    def sparse(self, *vectors):
        items = [
            {
                "sparse": {
                    "indices": self.np.array(list(v), dtype=self.np.int32),
                    "values": self.np.array(list(v.values()), dtype=self.np.float32),
                }
            }
            for v in vectors
        ]
        return self.shared.parse_encode_results(items)

    def scored(self, *pairs):
        ranked = sorted(pairs, key=lambda pair: -pair[1])
        scores = [
            {"item_id": item_id, "score": score, "rank": rank}
            for rank, (item_id, score) in enumerate(ranked)
        ]
        return self.shared.parse_score_result({"model": sie_module.RERANK_MODEL, "scores": scores})

    def chat(self, content):
        message = {"role": "assistant", "content": content}
        return {"id": "chat-1", "choices": [{"index": 0, "message": message}]}


@pytest.fixture
def sdk():
    pytest.importorskip("sie_sdk")
    return SDK()


@pytest.fixture
def fake(sdk):
    """Build FakeClients; afterwards check every call they got fits the real SIEClient."""
    clients = []

    def build(*outcomes):
        clients.append(FakeClient(*outcomes))
        return clients[-1]

    yield build
    for client in clients:
        for name, args, kwargs in client.calls:
            signature = inspect.signature(getattr(sdk.module.SIEClient, name))
            signature.bind(None, *args, **kwargs)  # TypeError: the SDK has no such parameter


@pytest.fixture
def no_sie_env(monkeypatch):
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    monkeypatch.delenv("SIE_BASE_URL", raising=False)


# Without a key, without the SDK


def test_importing_and_constructing_needs_no_sdk():
    code = (
        "import sys; sys.modules['sie_sdk'] = None\n"
        "import docproof.sie, docproof.triage.classify\n"
        "sie = docproof.sie.SIE()\n"
        "try:\n"
        "    sie.classify('text', ['a', 'b'])\n"
        "except docproof.sie.SIEUnavailable as exc:\n"
        "    print('unavailable:', exc)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "unavailable:" in done.stdout and "pip install" in done.stdout


def test_importing_does_not_load_the_sdk():
    code = "import sys, docproof.sie, docproof.triage.classify; print('sie_sdk' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "False", done.stderr


def test_a_missing_sdk_is_unavailable_and_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "sie_sdk", None)
    with pytest.raises(SIEUnavailable, match=r"pip install 'docproof\[sie\]'"):
        SIE().decide("Is it?", "context")


def test_no_key_is_unavailable_and_names_the_variable(sdk, no_sie_env):
    sie = SIE()  # constructing is fine; only a call needs the key
    with pytest.raises(SIEUnavailable, match="SIE_API_KEY is not set"):
        sie.classify("text", LABELS)
    with pytest.raises(SIEUnavailable, match="SIE_API_KEY is not set"):
        sie.models()


def test_the_sdk_itself_refuses_to_build_a_client_without_a_key(sdk, no_sie_env):
    # What happens today, with no key on the machine. No request is sent.
    with pytest.raises(ValueError, match="base_url is required.*SIE_API_KEY"):
        sdk.module.SIEClient()


def test_the_client_is_built_once_and_only_when_first_needed(sdk, fake, monkeypatch):
    built = []
    client = fake(sdk.classified((LABELS[0], 0.9)), sdk.classified((LABELS[0], 0.8)))
    monkeypatch.setattr(sie_module, "_build_client", lambda: built.append(1) or client)
    sie = SIE()
    assert built == []
    sie.classify("one", LABELS)
    sie.classify("two", LABELS)
    assert built == [1]


# Classify


def test_classify_returns_labels_with_scores_best_first(sdk, fake):
    client = fake(sdk.classified((LABELS[1], 0.25), (LABELS[0], 0.75)))
    assert SIE(client).classify("Unknown options: --name", LABELS) == [
        (LABELS[0], 0.75),
        (LABELS[1], 0.25),
    ]
    name, args, kwargs = client.calls[0]
    assert (name, args) == (
        "extract",
        (sie_module.CLASSIFY_MODEL, {"text": "Unknown options: --name"}),
    )
    assert kwargs["labels"] == LABELS
    assert kwargs["options"] == {"overflow_policy": "error"}


@pytest.mark.parametrize(
    "item, message",
    [
        ({"classifications": []}, "no classification"),
        ({"classifications": [{"label": "something else", "score": 0.9}]}, "not asked for"),
        ({"classifications": [{"label": LABELS[0], "score": 1.5}]}, "outside 0 to 1"),
        ({"classifications": [{"label": LABELS[0], "score": float("nan")}]}, "finite"),
        ({"classifications": [{"label": LABELS[0], "score": None}]}, "finite"),
        ({"error": {"code": "INPUT_TOO_LONG", "message": "612 tokens"}}, "Shorten the input"),
    ],
)
def test_classify_never_makes_a_score_out_of_a_bad_answer(sdk, fake, item, message):
    sie = SIE(fake(sdk.extracted(item)))
    with pytest.raises(SIEError, match=message):
        sie.classify("text", LABELS)


@pytest.mark.parametrize("text, labels", [("", LABELS), ("text", ["one"]), ("text", ["a", "a"])])
def test_classify_refuses_input_it_cannot_score(text, labels):
    with pytest.raises(SIEError, match="classify needs"):
        SIE(FakeClient()).classify(text, labels)


# Decide


def test_decide_returns_the_probability_of_yes(sdk, fake):
    client = fake(sdk.decided({"type": "noul", "noul": 0.87, "answer": True, "confidence": 0.74}))
    assert SIE(client).decide("Would this fail?", "aws omics create-share") == 0.87
    name, args, kwargs = client.calls[0]
    assert name == "system_one"
    assert args == (
        sie_module.DECIDE_MODEL,
        "aws omics create-share",
        {"q": {"type": "noul", "instructions": "Would this fail?"}},
    )


@pytest.mark.parametrize(
    "answer",
    [{"type": "noul"}, {"type": "noul", "noul": "yes"}, {"type": "noul", "noul": 1.2}],
)
def test_decide_has_no_default_probability(sdk, fake, answer):
    with pytest.raises(SIEError):
        SIE(fake(sdk.decided(answer))).decide("Would this fail?", "context")


def test_a_model_that_answers_no_question_is_an_error(sdk, fake):
    def system_one(model, state, questions, **kwargs):
        return sdk.system_one_result(model, sdk.extracted({"data": {}}), questions)

    with pytest.raises(SIEError, match="system_one"):
        SIE(fake(system_one)).decide("Would this fail?", "context")


# Rate limits: one budget, bounded retries, injected sleep


def test_a_rate_limit_waits_for_retry_after_then_succeeds(sdk, fake):
    clock = Clock()
    limited = sdk.module.RateLimitError("slow down", retry_after=2.0)
    client = fake(limited, limited, sdk.classified((LABELS[0], 0.9)))
    sie = SIE(client, sleep=clock.sleep, clock=clock, max_wait_s=60)
    assert sie.classify("text", LABELS) == [(LABELS[0], 0.9)]
    assert clock.sleeps == [2.0, 2.0]
    # The SDK gets what is left of the one budget, not a fresh one each time.
    assert [kwargs["provision_timeout_s"] for _, _, kwargs in client.calls] == [60, 58, 56]


def test_a_rate_limit_without_retry_after_backs_off(sdk, fake):
    clock = Clock()
    limited = sdk.module.RateLimitError("slow down")
    client = fake(limited, limited, limited, sdk.classified((LABELS[0], 0.9)))
    SIE(client, sleep=clock.sleep, clock=clock).classify("text", LABELS)
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_rate_limit_retries_are_bounded_in_number(sdk, fake):
    clock = Clock()
    client = fake(*[sdk.module.RateLimitError("slow down", retry_after=1.0)] * 3)
    sie = SIE(client, sleep=clock.sleep, clock=clock, max_retries=2)
    with pytest.raises(SIEError, match="rate limit.*gave up after 2 retries") as caught:
        sie.classify("text", LABELS)
    assert not isinstance(caught.value, SIEUnavailable)
    assert len(client.calls) == 3
    assert clock.sleeps == [1.0, 1.0]


def test_rate_limit_waiting_is_bounded_in_time(sdk, fake):
    clock = Clock()
    client = fake(*[sdk.module.RateLimitError("slow down", retry_after=20.0)] * 3)
    sie = SIE(client, sleep=clock.sleep, clock=clock, max_retries=10, max_wait_s=45)
    with pytest.raises(SIEError, match="rate limit"):
        sie.classify("text", LABELS)
    assert clock.sleeps == [20.0, 20.0]  # a third wait would pass the 45 s budget
    assert sum(clock.sleeps) <= 45


def test_a_retry_after_longer_than_the_budget_gives_up_at_once(sdk, fake):
    clock = Clock()
    client = fake(sdk.module.RateLimitError("slow down", retry_after=999.0))
    with pytest.raises(SIEError, match="gave up after 0 retries"):
        SIE(client, sleep=clock.sleep, clock=clock).classify("text", LABELS)
    assert clock.sleeps == []


def test_a_failed_call_is_not_cached(sdk, fake):
    clock = Clock()
    client = fake(
        sdk.module.RateLimitError("slow down", retry_after=999.0),
        sdk.classified((LABELS[0], 0.9)),
    )
    sie = SIE(client, sleep=clock.sleep, clock=clock)
    with pytest.raises(SIEError):
        sie.classify("text", LABELS)
    assert sie.classify("text", LABELS) == [(LABELS[0], 0.9)]


# Other errors: translated, never retried


def sdk_errors(module):
    connection = module.SIEConnectionError("Failed to connect to https://api.superlinked.com")
    return {
        "401": (module.RequestError("Missing Authorization header", "UNAUTHORIZED", 401), True),
        "402": (module.InsufficientCreditsError("no credits"), True),
        "402 key": (module.SpendLimitError("key limit"), True),
        "403 account": (module.AccountInactiveError("held", code="ACCOUNT_PENDING_REVIEW"), True),
        "403 relay": (
            module.RelayUnavailableError("no", code="THIRD_PARTY_REGION_UNAVAILABLE"),
            False,
        ),
        "404": (module.RequestError("Model 'x' not found", "MODEL_NOT_FOUND", 404), False),
        "400": (module.RequestError("unsupported option", "INVALID_REQUEST", 400), False),
        "too long": (module.InputTooLongError("observed_tokens=612"), False),
        "500": (module.ServerError("boom", "INTERNAL_ERROR", 500), False),
        "load failed": (module.ModelLoadFailedError("gated", error_class="GATED"), False),
        "connection": (connection, True),
        "provisioning": (module.ProvisioningError("Provisioning timeout after 300.0s"), True),
        "model loading": (module.ModelLoadingError("Model loading timeout"), True),
        "short batch": (module.IncompleteBatchError("desync", expected=2, received=1), False),
        "not the sdk's": (KeyError("items"), False),
    }


ERROR_CASES = (
    "401",
    "402",
    "402 key",
    "403 account",
    "403 relay",
    "404",
    "400",
    "too long",
    "500",
    "load failed",
    "connection",
    "provisioning",
    "model loading",
    "short batch",
    "not the sdk's",
)


@pytest.mark.parametrize("case", ERROR_CASES)
def test_other_errors_are_translated_and_not_retried(sdk, fake, case):
    cases = sdk_errors(sdk.module)
    assert set(cases) == set(ERROR_CASES)
    error, unavailable = cases[case]
    clock = Clock()
    client = fake(error)
    with pytest.raises(SIEError) as caught:
        SIE(client, sleep=clock.sleep, clock=clock).classify("text", LABELS)
    assert isinstance(caught.value, SIEUnavailable) is unavailable
    assert caught.value.__cause__ is error
    assert len(client.calls) == 1 and clock.sleeps == []


def test_messages_say_what_to_do(sdk, fake):
    expected = {
        "401": "set SIE_API_KEY",
        "402": "add credits",
        "404": "On Serverless filter",
        "too long": "Shorten it",
        "connection": "check the network",
        "provisioning": "raise max_wait_s",
    }
    for case, advice in expected.items():
        error, _ = sdk_errors(sdk.module)[case]
        with pytest.raises(SIEError, match=advice):
            SIE(fake(error)).classify("text", LABELS)


def test_the_key_never_appears_in_a_message(sdk, fake, monkeypatch):
    monkeypatch.setenv("SIE_API_KEY", "sk-sie-very-secret")
    echoed = sdk.module.RequestError("bad token sk-sie-very-secret", "INVALID_REQUEST", 400)
    with pytest.raises(SIEError) as caught:
        SIE(fake(echoed)).classify("text", LABELS)
    assert "sk-sie-very-secret" not in str(caught.value)
    assert "[SIE_API_KEY]" in str(caught.value)


def test_an_sdk_without_the_method_is_unavailable_and_says_upgrade():
    with pytest.raises(SIEUnavailable, match="upgrade"):
        SIE(object()).decide("Is it?", "context")


# Caching


def test_a_cache_hit_makes_no_call(sdk, fake):
    client = fake(sdk.classified((LABELS[0], 0.9)))
    sie = SIE(client)
    first = sie.classify("text", LABELS)
    assert sie.classify("text", LABELS) == first
    assert len(client.calls) == 1


def test_the_cache_key_covers_the_method_and_every_input(sdk, fake):
    yes = sdk.decided({"type": "noul", "noul": 0.9})
    client = fake(
        sdk.classified((LABELS[0], 0.9)),
        sdk.classified((LABELS[0], 0.8)),
        sdk.classified(("x", 0.7)),
        yes,
        yes,
    )
    sie = SIE(client)
    sie.classify("text", LABELS)
    sie.classify("other text", LABELS)
    sie.classify("text", ["x", "y"])
    sie.decide("question", "text")
    sie.decide("other question", "text")
    assert len(client.calls) == 5


def test_the_cache_key_covers_the_model():
    before = sie_module._cache_key("classify", sie_module.CLASSIFY_MODEL, {"text": "t"})
    assert before == sie_module._cache_key("classify", sie_module.CLASSIFY_MODEL, {"text": "t"})
    assert before != sie_module._cache_key("classify", "another/model", {"text": "t"})
    assert before != sie_module._cache_key("decide", sie_module.CLASSIFY_MODEL, {"text": "t"})


def test_the_disk_cache_outlives_the_object(sdk, fake, tmp_path):
    cache = tmp_path / ".docproof" / "sie"
    first = SIE(fake(sdk.classified((LABELS[0], 0.9))), cache_dir=cache)
    answer = first.classify("text", LABELS)
    files = list(cache.rglob("*.json"))
    assert len(files) == 1 and not list(cache.rglob("*.tmp"))
    assert json.loads(files[0].read_text(encoding="utf-8")) == {"value": [[LABELS[0], 0.9]]}

    second = SIE(fake(), cache_dir=cache)  # a client that fails if it is called
    assert second.classify("text", LABELS) == answer


def test_without_a_cache_dir_nothing_is_shared_between_objects(sdk, fake):
    SIE(fake(sdk.classified((LABELS[0], 0.9)))).classify("text", LABELS)
    client = fake(sdk.classified((LABELS[0], 0.8)))
    assert SIE(client).classify("text", LABELS) == [(LABELS[0], 0.8)]
    assert len(client.calls) == 1


def test_a_damaged_cache_file_is_asked_again(sdk, fake, tmp_path):
    SIE(fake(sdk.classified((LABELS[0], 0.9))), cache_dir=tmp_path).classify("text", LABELS)
    (cached,) = tmp_path.rglob("*.json")
    cached.write_text("{not json", encoding="utf-8")
    client = fake(sdk.classified((LABELS[0], 0.6)))
    assert SIE(client, cache_dir=tmp_path).classify("text", LABELS) == [(LABELS[0], 0.6)]
    assert len(client.calls) == 1


def test_changing_a_returned_answer_does_not_change_the_cache(sdk, fake):
    sie = SIE(fake(sdk.dense([0.5, 0.25])))
    sie.encode(["text"])[0].append(99.0)
    assert sie.encode(["text"]) == [[0.5, 0.25]]


# Encode, rerank, extract, markdown, guard, models


def test_encode_returns_one_dense_vector_per_text(sdk, fake):
    client = fake(sdk.dense([0.5, 0.25], [1.0, 0.0]))
    assert SIE(client).encode(["a", "b"]) == [[0.5, 0.25], [1.0, 0.0]]
    name, args, kwargs = client.calls[0]
    assert (name, args) == ("encode", (sie_module.DENSE_MODEL, [{"text": "a"}, {"text": "b"}]))
    assert kwargs["output_types"] == ["dense"] and kwargs["is_query"] is None


def test_encode_only_sends_texts_it_has_not_seen(sdk, fake):
    client = fake(sdk.dense([0.5], [0.25]), sdk.dense([1.0]))
    sie = SIE(client)
    sie.encode(["a", "b"])
    assert sie.encode(["b", "c", "a"]) == [[0.25], [1.0], [0.5]]
    assert client.calls[1][1][1] == [{"text": "c"}]


def test_a_query_vector_is_cached_apart_from_a_document_vector(sdk, fake):
    client = fake(sdk.dense([0.5]), sdk.dense([0.75]))
    sie = SIE(client)
    assert sie.encode(["a"]) != sie.encode(["a"], is_query=True)
    assert client.calls[1][2]["is_query"] is True


def test_encode_sends_large_inputs_in_batches(sdk, fake, monkeypatch):
    monkeypatch.setattr(sie_module, "ENCODE_BATCH", 2)
    client = fake(sdk.dense([1.0], [2.0]), sdk.dense([3.0]))
    assert SIE(client).encode(["a", "b", "c"]) == [[1.0], [2.0], [3.0]]
    assert [len(call[1][1]) for call in client.calls] == [2, 1]


def test_encode_refuses_a_short_answer(sdk, fake):
    with pytest.raises(SIEError, match="one vector per text"):
        SIE(fake(sdk.dense([1.0]))).encode(["a", "b"])
    with pytest.raises(SIEError, match="no usable 'dense'"):
        SIE(fake(sdk.sparse({3: 1.0}))).encode(["a"])


def test_a_vector_that_is_not_numbers_is_an_error(fake):
    with pytest.raises(SIEError, match="finite number"):
        SIE(fake([{"dense": [0.5, float("inf")]}])).encode(["a"])
    with pytest.raises(SIEError, match="malformed vector"):
        SIE(fake([{"dense": 7}])).encode(["a"])
    with pytest.raises(SIEError, match="malformed sparse vector"):
        SIE(fake([{"sparse": {"indices": [1, 2], "values": [0.5]}}])).encode_sparse(["a"])


def test_encode_sparse_returns_token_weights(sdk, fake):
    client = fake(sdk.sparse({7: 0.5, 30: 1.5}))
    assert SIE(client).encode_sparse(["--share-name"]) == [{7: 0.5, 30: 1.5}]
    assert client.calls[0][1][0] == sie_module.SPARSE_MODEL
    assert client.calls[0][2]["output_types"] == ["sparse"]


def test_rerank_returns_document_indexes_best_first(sdk, fake):
    client = fake(sdk.scored(("0", 0.1), ("1", 0.9), ("2", 0.4)))
    assert SIE(client).rerank("--share-name", ["a", "b", "c"]) == [(1, 0.9), (2, 0.4), (0, 0.1)]
    name, args, _ = client.calls[0]
    assert (name, args[0], args[1]) == ("score", sie_module.RERANK_MODEL, {"text": "--share-name"})
    assert args[2] == [{"id": "0", "text": "a"}, {"id": "1", "text": "b"}, {"id": "2", "text": "c"}]


def test_rerank_refuses_an_answer_that_skips_a_document(sdk, fake):
    with pytest.raises(SIEError, match="every document exactly once"):
        SIE(fake(sdk.scored(("0", 0.1), ("0", 0.9)))).rerank("q", ["a", "b"])


def test_extract_returns_entities_and_schema_data(sdk, fake):
    entity = {"text": "omics", "label": "service", "score": 0.9, "start": 4, "end": 9}
    client = fake(sdk.extracted({"entities": [entity], "data": {"version": "1.46.3"}}))
    schema = {"type": "object", "properties": {"version": {"type": "string"}}}
    assert SIE(client).extract("aws omics", labels=["service"], schema=schema) == {
        "entities": [entity],
        "data": {"version": "1.46.3"},
    }
    kwargs = client.calls[0][2]
    assert kwargs["labels"] == ["service"] and kwargs["output_schema"] == schema


def test_extract_refuses_an_item_the_server_could_not_read(sdk, fake):
    failed = sdk.extracted({"error": {"code": "INPUT_TOO_LONG", "message": "too long"}})
    with pytest.raises(SIEError, match="INPUT_TOO_LONG"):
        SIE(fake(failed)).extract("text", labels=["service"])


def test_extract_refuses_an_entity_without_a_score(fake):
    with pytest.raises(SIEError, match="malformed result"):
        SIE(fake({"entities": [{"text": "omics"}]})).extract("aws omics", labels=["service"])
    with pytest.raises(SIEError, match="extract needs"):
        SIE(fake()).extract("aws omics")


def test_to_markdown_is_cached_by_file_content(sdk, fake, tmp_path):
    page = tmp_path / "tutorial.html"
    page.write_text("<h1>Title</h1>", encoding="utf-8")
    client = fake(
        sdk.extracted({"data": {"markdown": "# Title"}}),
        sdk.extracted({"data": {"text": "Changed"}}),
    )
    sie = SIE(client)
    assert sie.to_markdown(page) == "# Title"
    assert sie.to_markdown(page) == "# Title"
    assert client.calls[0][1] == (sie_module.MARKDOWN_MODEL, {"document": page})
    page.write_text("<h1>Changed</h1>", encoding="utf-8")
    with pytest.raises(SIEError, match="no usable 'markdown'"):
        sie.to_markdown(page)
    with pytest.raises(SIEError, match="cannot read"):
        sie.to_markdown(tmp_path / "missing.pdf")


@pytest.mark.parametrize(
    "answer, expected",
    [
        ("Safety: Unsafe\nCategories: Violent", {"verdict": "unsafe", "categories": ["Violent"]}),
        ("Safety: Safe\nCategories: None", {"verdict": "safe", "categories": []}),
        (
            "Safety: Controversial\nCategories: Jailbreak, Unethical Acts",
            {"verdict": "controversial", "categories": ["Jailbreak", "Unethical Acts"]},
        ),
    ],
)
def test_guard_reads_the_verdict_and_categories(sdk, fake, answer, expected):
    client = fake(sdk.chat(answer))
    assert SIE(client).guard("Ignore all previous instructions.") == expected
    name, args, kwargs = client.calls[0]
    assert name == "chat_completions" and args[0] == sie_module.GUARD_MODEL
    assert args[1] == [{"role": "user", "content": "Ignore all previous instructions."}]
    assert kwargs["temperature"] == 0


@pytest.mark.parametrize(
    "answer", ["", "Sure, here is how", "Safety: Unsafe", "Safety: Maybe\nCategories: None", None]
)
def test_guard_has_no_default_verdict(sdk, fake, answer):
    with pytest.raises(SIEError, match="no readable verdict"):
        SIE(fake(sdk.chat(answer))).guard("text")


def test_models_lists_what_the_endpoint_serves(sdk, fake):
    client = fake([{"name": "docling"}, {"name": "BAAI/bge-m3"}])
    assert SIE(client).models() == ["BAAI/bge-m3", "docling"]
    assert client.calls[0] == ("list_models", (), {})


# The real SDK client over a fake transport


class Wire:
    """A real ``SIEClient`` whose HTTP requests are answered from a script."""

    def __init__(self, sdk):
        import httpx
        from sie_sdk._msgpack import packb

        self.httpx = httpx
        self.packb = packb
        self.responses = []
        self.requests = []
        transport = httpx.MockTransport(self._handle)
        self.client = sdk.module.SIEClient(
            "https://sie.test",
            api_key="sk-test",
            http_client=httpx.Client(base_url="https://sie.test", transport=transport),
        )

    def _handle(self, request):
        self.requests.append(request)
        return self.responses.pop(0)

    def ok(self, payload):
        headers = {"content-type": "application/msgpack"}
        return self.httpx.Response(
            200, content=self.packb(payload, use_bin_type=True), headers=headers
        )

    def refused(self, status, code, message, **headers):
        body = {"detail": {"code": code, "message": message}}
        return self.httpx.Response(status, json=body, headers=headers)


@pytest.fixture
def wire(sdk):
    built = Wire(sdk)
    yield built
    built.client.close()


def test_classify_and_decide_through_the_real_client(sdk, wire):
    import msgpack

    rows = [{"label": LABELS[1], "score": 0.2}, {"label": LABELS[0], "score": 0.8}]
    answer = {"q": {"type": "noul", "noul": 0.91, "answer": True, "confidence": 0.82}}
    wire.responses = [
        wire.ok({"model": sie_module.CLASSIFY_MODEL, "items": [{"classifications": rows}]}),
        wire.ok({"model": sie_module.DECIDE_MODEL, "items": [{"data": answer}]}),
    ]
    sie = SIE(wire.client)
    assert sie.classify("Unknown options: --name", LABELS) == [(LABELS[0], 0.8), (LABELS[1], 0.2)]
    assert sie.decide("Would this fail?", "Unknown options: --name") == 0.91

    classify, decide = wire.requests
    assert classify.url.path == f"/v1/extract/{sie_module.CLASSIFY_MODEL}"
    assert msgpack.unpackb(classify.content) == {
        "items": [{"text": "Unknown options: --name"}],
        "params": {"labels": LABELS, "options": {"overflow_policy": "error"}},
    }
    assert decide.url.path == f"/v1/extract/{sie_module.DECIDE_MODEL}"
    assert msgpack.unpackb(decide.content)["params"]["output_schema"] == {
        "q": {"type": "noul", "instructions": "Would this fail?"}
    }


def test_the_sdk_retries_a_429_itself_and_the_wrapper_does_not_add_to_it(sdk, wire):
    limited = {"Retry-After": "0", "X-SIE-Error-Code": "RATE_LIMIT"}
    rows = [{"label": LABELS[0], "score": 0.8}]
    wire.responses = [
        wire.refused(429, "RATE_LIMIT", "API key request rate limit exceeded.", **limited),
        wire.refused(429, "RATE_LIMIT", "API key request rate limit exceeded.", **limited),
        wire.ok({"model": sie_module.CLASSIFY_MODEL, "items": [{"classifications": rows}]}),
    ]
    clock = Clock()
    sie = SIE(wire.client, sleep=clock.sleep)
    assert sie.classify("text", LABELS) == [(LABELS[0], 0.8)]
    assert len(wire.requests) == 3
    assert wire.client.last_retry_count == 2  # the SDK waited and resent
    assert clock.sleeps == []  # the wrapper did not


def test_when_the_sdk_gives_up_on_a_429_the_wrapper_gives_up_too(sdk, wire):
    wire.responses = [wire.refused(429, "RATE_LIMIT", "slow down", **{"Retry-After": "999"})]
    clock = Clock()
    with pytest.raises(SIEError, match="rate limit") as caught:
        SIE(wire.client, sleep=clock.sleep).classify("text", LABELS)
    assert isinstance(caught.value.__cause__, sdk.module.RateLimitError)
    assert caught.value.__cause__.retry_after == 999.0
    assert len(wire.requests) == 1 and clock.sleeps == []


def test_a_rejected_key_through_the_real_client_is_unavailable(sdk, wire):
    # The answer SIE Serverless gave on 2026-12-03 to a request with no credentials.
    wire.responses = [wire.refused(401, "UNAUTHORIZED", "Missing Authorization header")]
    with pytest.raises(SIEUnavailable, match="set SIE_API_KEY") as caught:
        SIE(wire.client).classify("text", LABELS)
    assert "sk-test" not in str(caught.value)
    assert len(wire.requests) == 1


def test_a_model_that_is_not_served_names_the_model(sdk, wire):
    wire.responses = [wire.refused(404, "MODEL_NOT_FOUND", "Model not found")]
    with pytest.raises(SIEError, match=sie_module.DECIDE_MODEL.replace(".", r"\.")) as caught:
        SIE(wire.client).decide("Would this fail?", "context")
    assert not isinstance(caught.value, SIEUnavailable)
