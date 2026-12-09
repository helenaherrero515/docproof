"""The Gemini API: the only module that imports the `google-genai` SDK.

Everything here is one stateless `generateContent` call at a time. The request holds the
whole conversation and nothing is kept on the server between calls, so a session can be
replayed, timed out or dropped without leaving state behind.

Requests are built as plain dicts and a reply is read into the small `Reply` below, so the
session loop in `docproof.agent.repair` and the tests never touch an SDK type. The SDK is
imported only inside `client`.

Prices are a table in this file because the API reports tokens, not dollars. A model that
is not in the table costs "unknown" (`usd` is None), never zero.

`GEMINI_RPM` paces the calls: with it set, the calls of the whole process start at least
60/RPM seconds apart, whichever session or arm makes them. The free tier allows 15 a
minute on `gemini-3.5-flash-lite`; without pacing, a run at concurrency 2 or more loses
calls to 429 errors that the SDK's own retries do not outlast."""

import asyncio
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

API_KEY_ENV = "GEMINI_API_KEY"
RPM_ENV = "GEMINI_RPM"

REPAIR_MODEL = "gemini-3.8-flash"  # the repair agent
TRIAGE_MODEL = "gemini-3.5-flash-lite"  # the cheap-triage arm of the ablation (A1)
JUDGE_MODEL = "gemini-4-carbon"  # judged equivalence in the backtest

# US dollars per million tokens, (input, output), from the Gemini API price list as read
# on 2026-12-04. Output includes thinking tokens. `gemini-3.8-flash` is listed at this
# price through 2026-12-31 and at twice it from 2027-01-01.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-3.8-flash": (0.75, 3.75),
    # Read Dec 7 from Google's model listing; gemini-3.5-flash is routed to this model.
    "gemini-3.6-flash": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
}

REQUEST_TIMEOUT_MS = 120_000
REQUEST_ATTEMPTS = 3  # the SDK retries a 429 or a 5xx itself, with backoff


@dataclass(frozen=True)
class Call:
    """One function call the model made."""

    id: str | None
    name: Any
    args: Any


@dataclass(frozen=True)
class Reply:
    """One model turn.

    `content` is the turn as the API returned it. It goes back in the next request
    unchanged: its parts carry the thought signatures the API checks on the following call.
    `stop` is the finish reason, or why there was no candidate at all."""

    calls: tuple[Call, ...]
    content: Any
    text: str
    stop: str


@dataclass
class Usage:
    """Token counts summed over the calls of one session."""

    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0  # answer and thinking tokens: both are billed as output
    thinking_tokens: int = 0
    cached_input_tokens: int = 0
    unmetered: int = 0  # calls that reported no usage

    def add(self, metadata: Any) -> None:
        self.turns += 1
        if metadata is None:
            self.unmetered += 1
            return
        thinking = _count(metadata, "thoughts_token_count")
        self.input_tokens += _count(metadata, "prompt_token_count")
        self.input_tokens += _count(metadata, "tool_use_prompt_token_count")
        self.output_tokens += _count(metadata, "candidates_token_count") + thinking
        self.thinking_tokens += thinking
        self.cached_input_tokens += _count(metadata, "cached_content_token_count")

    def cost(self, model: str, seconds: float | None = None) -> dict:
        """The `cost` section of a repair: tokens, turns, seconds and dollars.

        Cached input is priced as ordinary input, so `usd` is an upper bound. It is None
        when the model has no price here or a call reported no usage."""
        price = PRICES.get(model_id(model))
        usd = None
        if price is not None and not self.unmetered:
            dollars = self.input_tokens * price[0] + self.output_tokens * price[1]
            usd = round(dollars / 1_000_000, 6)
        cost = {
            "model": model_id(model),
            "usd": usd,
            "turns": self.turns,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "cached_input_tokens": self.cached_input_tokens,
        }
        if seconds is not None:
            cost["seconds"] = round(seconds, 2)
        return cost


def model_id(model: str) -> str:
    """`models/gemini-3.8-flash` and `gemini-3.8-flash` are the same model."""
    return str(model).removeprefix("models/")


def api_key() -> str:
    """The key from the environment, or "" when there is none."""
    return os.environ.get(API_KEY_ENV, "").strip()


def client(key: str | None = None) -> Any:
    """A Gemini API client. Raises ImportError without the `agent` extra and RuntimeError
    without a key: the key is passed in, never left for the SDK to find, so which variable
    is read does not depend on what else is set in the environment."""
    from google import genai
    from google.genai import types

    key = key or api_key()
    if not key:
        raise RuntimeError(f"{API_KEY_ENV} is not set")
    options = types.HttpOptions(
        timeout=REQUEST_TIMEOUT_MS,
        retry_options=types.HttpRetryOptions(attempts=REQUEST_ATTEMPTS),
    )
    return genai.Client(api_key=key, http_options=options)


def requests_per_minute() -> float | None:
    """`GEMINI_RPM` as a number, or None when it is unset or empty. Raises ValueError for
    anything that is not a positive number."""
    raw = os.environ.get(RPM_ENV, "").strip()
    if not raw:
        return None
    try:
        rpm = float(raw)
    except ValueError:
        rpm = 0.0
    if not rpm > 0 or rpm == float("inf"):
        raise ValueError(f"{RPM_ENV} must be a positive number of requests a minute, not {raw!r}")
    return rpm


class Pacer:
    """Hands out start times at least `60 / rpm` seconds apart. Thread-safe, so the event
    loops of several arms share one pace."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._next = float("-inf")

    def wait(self, rpm: float) -> float:
        """Seconds the caller must wait before its call starts; books that slot."""
        with self._lock:
            now = self._clock()
            start = max(now, self._next)
            self._next = start + 60.0 / rpm
            return start - now


PACER = Pacer()


async def generate(
    api: Any, *, model: str, contents: list, config: dict, usage: Usage | None = None
) -> Reply:
    """One `generateContent` call, after the wait `GEMINI_RPM` asks for. Adds the call's
    tokens to `usage` and returns the turn. Raises what the SDK raises, and ValueError for
    a `GEMINI_RPM` that is not a positive number."""
    rpm = requests_per_minute()
    if rpm is not None:
        delay = PACER.wait(rpm)
        if delay > 0:
            await asyncio.sleep(delay)
    response = await api.aio.models.generate_content(model=model, contents=contents, config=config)
    if usage is not None:
        usage.add(getattr(response, "usage_metadata", None))
    return read_reply(response)


async def close(api: Any) -> None:
    """Close a client's connections. A client that cannot be closed is left to the
    garbage collector: this never raises."""
    try:
        await api.aio.aclose()
    except Exception:
        pass


def read_reply(response: Any) -> Reply:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        feedback = getattr(response, "prompt_feedback", None)
        blocked = _name(getattr(feedback, "block_reason", None)) or "no reason given"
        return Reply((), None, "", f"no candidate was returned ({blocked})")
    candidate = candidates[0]
    content = getattr(candidate, "content", None)
    parts = getattr(content, "parts", None) or []
    calls = []
    words = []
    for part in parts:
        call = getattr(part, "function_call", None)
        if call is not None:
            calls.append(Call(getattr(call, "id", None), getattr(call, "name", None), call.args))
        elif isinstance(getattr(part, "text", None), str) and not getattr(part, "thought", False):
            words.append(part.text)
    stop = _name(getattr(candidate, "finish_reason", None))
    return Reply(tuple(calls), content, "".join(words), stop)


def scrub(text: str) -> str:
    """Error text with the API key taken out, should a library ever put it there."""
    key = api_key()
    return text.replace(key, "<key>") if key else text


def _count(metadata: Any, name: str) -> int:
    value = getattr(metadata, name, None)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _name(value: Any) -> str:
    return str(getattr(value, "name", value) or "")
