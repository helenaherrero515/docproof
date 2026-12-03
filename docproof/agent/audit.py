"""Append-only audit log, one JSON line per tool call in audit/actions.jsonl:
time, tool, argument hash, decision, approver, result and cost (SR-6).

Each `write` appends one complete line and syncs it to disk, so a crash loses at most the
line being written. Nothing is ever rewritten: the decision on a tool call and its later
result are two lines with the same `tool_use_id`.

The log stores a hash of the tool input, not the input. The one exception is a denied
call: its line also carries `denied_input`, the first characters of each argument with
anything that looks like a credential masked, so a person can see what was blocked.

`write` takes any input: what JSON cannot hold is written as its `repr`. If the file
cannot be written it raises `AuditError`, because a call that cannot be logged must not
run; the caller's guard treats that as a deny."""

import hashlib
import json
import math
import os
import re
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

FIELDS = (
    "time",
    "tool",
    "tool_use_id",
    "args_hash",
    "decision",
    "rule",
    "reason",
    "approver",
    "result",
    "cost",
    "denied_input",
)
DENIED_CHARS = 300  # of each argument of a denied call
DENIED_KEYS = 12
MAX_DEPTH = 12

# One lock for the process: two AuditLog objects may point at the same file.
_LOCK = threading.Lock()
_SECRET_VALUE = re.compile(
    r"(?i)((?:secret_access_key|session_token|security_token|password)[\\\"'\s=:,]+)"
    r"[^\s\"'\\,;})]+"
)
_ACCESS_KEY = re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{12,}\b")


class AuditError(RuntimeError):
    """The audit line could not be written. The call it describes must not go ahead."""


class AuditLog:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    def write(
        self,
        *,
        tool: str,
        tool_input: dict,
        decision: str,
        reason: str = "",
        rule: str = "",
        tool_use_id: str | None = None,
        approver: str | None = None,
        result: str | None = None,
        cost: dict | None = None,
    ) -> dict:
        """Append one line and return the dict that was written."""
        time = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        try:
            plain = _plain(tool_input)
            entry = _plain(
                {
                    "time": time,
                    "tool": tool,
                    "tool_use_id": tool_use_id,
                    "args_hash": args_hash(plain),
                    "decision": decision,
                    "rule": rule,
                    "reason": _mask(reason) if isinstance(reason, str) else reason,
                    "approver": approver,
                    "result": result,
                    "cost": cost,
                    "denied_input": _excerpt(plain) if decision == "deny" else None,
                }
            )
            line = json.dumps(entry, ensure_ascii=False)
        except Exception as exc:
            # Odd input must not be a way to make a call go unlogged: write what can be shown.
            entry = dict.fromkeys(FIELDS)
            entry.update(time=time, tool=_show(tool), tool_use_id=_show(tool_use_id))
            entry.update(decision=_show(decision), rule=_show(rule))
            entry["reason"] = f"audit: the entry could not be encoded ({type(exc).__name__})"
            line = json.dumps(entry)
        data = line.encode("utf-8", errors="backslashreplace") + b"\n"
        try:
            with _LOCK:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "ab") as log:
                    log.write(data)
                    log.flush()
                    os.fsync(log.fileno())
        except OSError as exc:
            # Keep the record somewhere a person can find it, then stop the call.
            print(f"docproof audit: could not write {self.path}: {line}", file=sys.stderr)
            raise AuditError(f"cannot write the audit log {self.path}: {exc}") from exc
        return entry


def args_hash(tool_input: object) -> str:
    """SHA-256 of the input as JSON with sorted keys, no spaces and ASCII escapes."""
    canonical = json.dumps(_plain(tool_input), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _plain(value: object, depth: int = 0) -> object:
    """The value as JSON can hold it: text keys, lists, and `repr` for anything else."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if depth >= MAX_DEPTH:
        return "<nested too deeply>"
    if isinstance(value, dict):
        return {
            key if isinstance(key, str) else _show(key): _plain(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_plain(item, depth + 1) for item in value]
    if isinstance(value, set | frozenset):
        items = [_plain(item, depth + 1) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    return _show(value)


def _show(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return value
    try:
        return repr(value)[:DENIED_CHARS]
    except Exception:
        return f"<unprintable {type(value).__name__}>"


def _mask(text: str) -> str:
    return _ACCESS_KEY.sub(r"\1[masked]", _SECRET_VALUE.sub(r"\1[masked]", text))


def _excerpt(plain: object) -> dict:
    """What a denied call asked for: the start of each argument, credentials masked."""
    arguments = plain if isinstance(plain, dict) else {"input": plain}
    shown = {}
    for key, value in list(arguments.items())[:DENIED_KEYS]:
        text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
        text = _mask(text)
        shown[key[:DENIED_CHARS]] = (
            text
            if len(text) <= DENIED_CHARS
            else (text[:DENIED_CHARS] + f"... [{len(text)} characters]")
        )
    return shown
