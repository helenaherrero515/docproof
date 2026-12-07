"""Claude model ids: which are current, which are retired, and what replaces each (FR-13).

The pinned table below was read on 2026-12-07 from the `claude-api` skill bundled with
Claude Code 2.1.334, file `shared/models.md` (its tables say "cached 2026-11-03"). Its
statuses and dates are for the Claude API, Claude Platform on AWS, Claude Models on Google
Cloud (Anthropic managed) and Microsoft Foundry. Amazon Bedrock and Vertex AI (Google
managed) set their own schedules, so `anthropic.claude-...` and `claude-...@<date>` ids are
not judged here. Replacements follow the skill's table for resolving a retired model: the
current model of the same family, and the default model (`claude-opus-5-5`) for Claude 2.

When `ANTHROPIC_API_KEY` is set, `from_env` lists the live models from the Models API
(`GET /v1/models`) and that list decides what is active; the pinned table then only says
what replaces an id the API no longer lists. The key is sent in a header and never logged,
printed or written to a record. Below V3 nothing else reaches a real endpoint: this is the
one read, and it carries no snippet text.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date

SOURCE = "claude-api skill (Claude Code 2.1.334), shared/models.md, cached 2026-11-03"
READ_ON = date(2026, 12, 7)
MODELS_URL = "https://api.anthropic.com/v1/models"
API_VERSION = "2023-06-01"
API_KEY_ENV = "ANTHROPIC_API_KEY"

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"
MYTHOS = "claude-mythos-5-2"

# Served today: aliases and, where a model has one, its dated id.
ACTIVE = frozenset(
    {
        "claude-fable-5-2",
        "claude-mythos-5-2",
        "claude-fable-5-1",
        "claude-mythos-5-1",
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-opus-4-5",
        "claude-opus-4-5-20251101",
        "claude-sonnet-5-5",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-haiku-5-5",
        "claude-haiku-4-5",
        "claude-haiku-4-5-20251001",
    }
)

# id -> (retirement date, or None when none is announced; replacement). Past its date a
# deprecated id counts as retired.
DEPRECATED: dict[str, tuple[date | None, str]] = {
    "claude-sonnet-4-5": (date(2026, 11, 30), SONNET),
    "claude-sonnet-4-5-20250929": (date(2026, 11, 30), SONNET),
    "claude-mythos-preview": (None, MYTHOS),
}

# id -> (retirement date, replacement). The dated ids are the skill's table; the aliases
# after them are the short names that pointed at those snapshots.
RETIRED: dict[str, tuple[date, str]] = {
    "claude-opus-4-1-20250805": (date(2026, 8, 5), OPUS),
    "claude-sonnet-4-20250514": (date(2026, 6, 15), SONNET),
    "claude-opus-4-20250514": (date(2026, 6, 15), OPUS),
    "claude-3-haiku-20240307": (date(2026, 4, 20), HAIKU),
    "claude-3-7-sonnet-20250219": (date(2026, 2, 19), SONNET),
    "claude-3-5-haiku-20241022": (date(2026, 2, 19), HAIKU),
    "claude-3-opus-20240229": (date(2026, 1, 5), OPUS),
    "claude-3-5-sonnet-20241022": (date(2025, 10, 28), SONNET),
    "claude-3-5-sonnet-20240620": (date(2025, 10, 28), SONNET),
    "claude-3-sonnet-20240229": (date(2025, 7, 21), SONNET),
    "claude-2.1": (date(2025, 7, 21), OPUS),
    "claude-2.0": (date(2025, 7, 21), OPUS),
    # Aliases of the snapshots above.
    "claude-opus-4-1": (date(2026, 8, 5), OPUS),
    "claude-opus-4-0": (date(2026, 6, 15), OPUS),
    "claude-sonnet-4-0": (date(2026, 6, 15), SONNET),
    "claude-3-7-sonnet-latest": (date(2026, 2, 19), SONNET),
    "claude-3-5-haiku-latest": (date(2026, 2, 19), HAIKU),
    "claude-3-opus-latest": (date(2026, 1, 5), OPUS),
    "claude-3-5-sonnet-latest": (date(2025, 10, 28), SONNET),
}

Lookup = Callable[[str], dict]
_DATED = re.compile(r"-\d{8}$")


def pinned_status(model_id: str, today: date | None = None) -> dict:
    """{"status", "replacement", "source": "pinned"} for an id, from the table alone."""
    today = today or date.today()
    if model_id in RETIRED:
        return _found("retired", RETIRED[model_id][1], "pinned")
    if model_id in DEPRECATED:
        retires, replacement = DEPRECATED[model_id]
        status = "retired" if retires is not None and retires <= today else "deprecated"
        return _found(status, replacement, "pinned")
    if model_id in ACTIVE:
        return _found("active", None, "pinned")
    return _found("unknown", None, "pinned")


def live_status(model_id: str, live: frozenset[str], today: date | None = None) -> dict:
    """The status when the Models API listed `live`: an id it lists, or whose dated
    snapshot it lists, is active; an id it does not list is retired when the table knows a
    replacement, and unknown otherwise."""
    if model_id in live or any(
        _DATED.search(name) and name.startswith(model_id + "-") for name in live
    ):
        return _found("active", None, "models_api")
    known = RETIRED.get(model_id) or DEPRECATED.get(model_id)
    if known:
        return _found("retired", known[1], "models_api")
    return _found("unknown", None, "models_api")


def make_lookup(live: frozenset[str] | None = None, today: date | None = None) -> Lookup:
    """A lookup for `docproof.triage.model_ids`: the live list when there is one, else the
    pinned table."""
    if live is None:
        return lambda model_id: pinned_status(model_id, today)
    return lambda model_id: live_status(model_id, live, today)


def list_live(api_key: str, timeout: float = 10.0) -> frozenset[str]:
    """Every model id the Models API lists for this key, across pages. Raises OSError or
    ValueError when the API cannot be read; the message never contains the key."""
    ids: set[str] = set()
    after = None
    for _ in range(50):  # a guard; the list is a few dozen ids
        url = f"{MODELS_URL}?limit=1000" + (f"&after_id={after}" if after else "")
        request = urllib.request.Request(
            url, headers={"x-api-key": api_key, "anthropic-version": API_VERSION}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                page = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise OSError(f"the Models API answered HTTP {error.code}") from None
        except urllib.error.URLError as error:
            raise OSError(f"the Models API could not be reached ({error.reason})") from None
        data = page.get("data") if isinstance(page, dict) else None
        if not isinstance(data, list):
            raise ValueError("the Models API answer has no data list")
        ids.update(str(item["id"]) for item in data if isinstance(item, dict) and "id" in item)
        if not page.get("has_more") or not page.get("last_id"):
            return frozenset(ids)
        after = page["last_id"]
    return frozenset(ids)


def from_env(today: date | None = None) -> tuple[Lookup, str]:
    """The lookup to use and where it reads from ("models_api" or "pinned"). With no key,
    or when the API cannot be read, the pinned table decides."""
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        return make_lookup(None, today), "pinned"
    try:
        live = list_live(key)
    except (OSError, ValueError) as error:
        print(f"docproof: Models API not used, pinned table instead: {error}", file=sys.stderr)
        return make_lookup(None, today), "pinned"
    return make_lookup(live, today), "models_api"


def _found(status: str, replacement: str | None, source: str) -> dict:
    return {"status": status, "replacement": replacement, "source": source}
