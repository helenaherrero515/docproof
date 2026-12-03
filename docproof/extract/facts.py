"""Snippet facts from the surrounding prose, through SIE GLiNER2 in schema mode.

Prerequisites, env vars, files, placeholders, expected output and target version.
Fields scoring under 0.5 are dropped; regex rules back the model up (FR-2).

The model-based extraction is not written yet. What is here needs no model: pairing each
command with the output block that documents its result, and reading that block as JSON."""

import json
import re

# A line that starts with an ellipsis is never JSON: "...", "... output omitted ...",
# "...<settings removed for brevity>...".
_ELIDED_LINE = re.compile(r"(?m)^[ \t]*(?:\.{3}|…).*$\n?")
_ELIDED_BODY = re.compile(r"([\[{])\s*(?:\.{3,}|…)\s*([\]}])")
_ELIDED_VALUE = re.compile(r"(:[ \t]*)(?:\.{3}|…)[^,\n]*")
_TRAILING_COMMA = re.compile(r",(\s*[\]}])")


def output_json(code: str) -> object | None:
    """A documented output block as parsed JSON, or None when it is not JSON.

    Docs shorten long output with an ellipsis. When the block does not parse as written,
    elided lines, `{...}`, `[...]` and `"Key": ...` are cut out and the commas left dangling
    are removed, then it is parsed again. Only the elision is repaired: a block with any
    other mistake (a missing quote or comma) or one that stops in the middle stays None,
    and so does a block that is not JSON at all (text or table output)."""
    try:
        return json.loads(code)
    except ValueError:
        pass
    if "..." not in code and "…" not in code:
        return None
    text = _ELIDED_LINE.sub("", code)
    text = _ELIDED_BODY.sub(r"\1\2", text)
    text = _ELIDED_VALUE.sub(r"\1null", text)
    text = _TRAILING_COMMA.sub(r"\1", text)
    try:
        return json.loads(text)
    except ValueError:
        return None


def attach_outputs(records: list[dict]) -> None:
    """For each command record, find the output block that documents its result: the next
    record of kind "output" in the same file before the next command. Set
    record["facts"]["output_id"] to that block's id and record["facts"]["output_keys"] to the
    top-level keys of its JSON (empty list when it is not a JSON object). In place.
    Commands with no output block get no output_id.

    `records` are in file order, as `docproof.ingest.ingest_path` returns them. The JSON is
    read with `output_json`, so an output shortened with "..." still gives its keys."""
    command = None
    for record in records:
        kind = record.get("kind")
        if kind == "command":
            command = record
        elif kind == "output" and command is not None:
            if _file(record) == _file(command):
                parsed = output_json(record.get("code") or "")
                facts = command.setdefault("facts", {})
                facts["output_id"] = record.get("id")
                facts["output_keys"] = list(parsed) if isinstance(parsed, dict) else []
            # Only the first output after a command is its result.
            command = None


def _file(record: dict) -> object:
    return (record.get("source") or {}).get("file")
