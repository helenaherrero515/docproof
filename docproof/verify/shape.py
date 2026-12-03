"""Output shape comparison: keys, types and line patterns, never byte for byte.

Also compares documented output keys with the service model's output shape, a free V1
check. Falls back to BGE-M3 similarity when a JSON shape comparison cannot apply (FR-8).

Implemented here: the service model check, `unknown_keys`. It takes the documented output
already parsed (`docproof.extract.facts.output_json`) and an output shape in the form
`docproof.retrieve.sources.aws.Operation.output` has."""

from collections.abc import Sequence

_ELISIONS = {"...", "…", ""}


def unknown_keys(documented: object, output_shape: dict | None) -> list[str]:
    """Dotted paths of keys that appear in a documented JSON output but not in the operation's
    output shape, e.g. ["name"] or ["Reservations[].Instances[].Foo"]. Compares structure only:
    never values. Empty list when everything matches or when there is nothing to compare.

    What is compared, and what is left alone:

    - Structure: every documented key must be a member. An unknown key is reported once and
      not descended into. Members the doc leaves out are fine: output is often shortened.
    - List: each element is checked against the element shape; the path gets `[]`.
    - Map: the keys are data (tag names, attribute names) and are never reported; each value
      is checked against the value shape; the path gets `{}`.
    - Document (free-form JSON) and scalars: nothing below them is checked. A doc that shows
      an object where the model has a string is not reported: the CLI decodes some strings
      (IAM policy documents), and docs pretty-print others.
    - A shape that contains itself is followed as deep as the documented output goes.
    - Elision: a key that is only "..." is skipped, and a "..." standing where an object or
      a list should be is a value, which is never compared. Output that does not parse as
      JSON never gets here: `output_json` returns None for it.
    - Nothing to compare gives []: no output shape (the operation is unknown or returns
      nothing), or a documented output that is not a JSON object.

    Output that `--query` or a non-JSON `--output` reshaped cannot be compared with the
    model at all. This function cannot see the command, so the caller must skip those:
    `output_is_reshaped(argv)` tells."""
    if not isinstance(output_shape, dict) or not isinstance(documented, dict):
        return []
    found: dict[str, None] = {}
    _walk(documented, output_shape, "", {}, found)
    return list(found)


def output_is_reshaped(argv: Sequence[str]) -> bool:
    """Whether the command asks the CLI for something other than the operation's JSON:
    it has `--query`, `--output` with a value other than `json`, or
    `--generate-cli-skeleton` (which prints a sample of the input, or of the output with
    every member in it, and sends no request)."""
    for index, token in enumerate(argv):
        name, _, value = token.partition("=")
        if name in ("--query", "--generate-cli-skeleton"):
            return True
        if name == "--output":
            if "=" not in token:
                value = argv[index + 1] if index + 1 < len(argv) else ""
            if value != "json":
                return True
    return False


def _walk(value: object, shape: dict, path: str, enclosing: dict, found: dict) -> None:
    kind = shape.get("type")
    if kind == "recursive":
        shape = enclosing.get(shape.get("shape")) or {}
        kind = shape.get("type")
    if "shape" in shape:
        enclosing = {**enclosing, shape["shape"]: shape}
    if kind == "structure" and isinstance(value, dict):
        members = shape.get("members", {})
        for key, item in value.items():
            where = f"{path}.{key}" if path else str(key)
            if key in members:
                _walk(item, members[key], where, enclosing, found)
            elif str(key).strip() not in _ELISIONS:
                found[where] = None
    elif kind == "list" and isinstance(value, list):
        for item in value:
            _walk(item, shape.get("member", {}), path + "[]", enclosing, found)
    elif kind == "map" and isinstance(value, dict):
        for item in value.values():
            _walk(item, shape.get("value", {}), path + "{}", enclosing, found)
