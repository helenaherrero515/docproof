"""Retired Claude model ids in Python snippets that use the Anthropic SDK (FR-13).

`find` reads the snippet's syntax tree, so an id in a comment, a docstring or a print is
never seen. It keeps the `model=` keyword of a call made on an Anthropic client:

- a name bound to `anthropic.Anthropic(...)`, `Anthropic(...)` imported from `anthropic`,
  their async and Foundry twins, or `with ... as client` of one of those;
- a call chained on such a constructor (`anthropic.Anthropic().messages.create(...)`);
- in a fragment that never says where its client came from, a chain through `.messages`
  (`client.messages.create(...)`), the Anthropic SDK's own shape.

A call on another library (`openai.OpenAI(...)`, `litellm.completion(...)`) is left out,
and so are the Bedrock and Vertex clients, whose ids and schedules are their platform's. The
value is a string literal, or a name assigned one string literal in the snippet; the line
reported is where the literal is, which is where a fix would go.

`check` asks a `lookup` (`docproof.retrieve.sources.anthropic_models.make_lookup` gives
one; this package does not import it) for each id's status. A retired id makes the record a
`doc_bug` under rule `retired_model_id`. The replacement is a proposal: nothing here writes
`fix`, and nothing here runs the snippet.
"""

import ast
from collections.abc import Callable

RULE = "retired_model_id"
PYTHON = ("python", "py")
# id -> {"status", "replacement", "source"}
Lookup = Callable[[str], dict]

_FIRST_PARTY = frozenset(
    {
        "Anthropic",
        "AsyncAnthropic",
        "Client",
        "AsyncClient",
        "AnthropicFoundry",
        "AsyncAnthropicFoundry",
    }
)
_PREFIX = "claude-"


class _Scope:
    """What the snippet binds its names to."""

    def __init__(self) -> None:
        self.sdk_modules: set[str] = set()  # names bound to the anthropic module
        self.sdk_classes: set[str] = set()  # first-party client classes imported by name
        self.foreign: set[str] = set()  # other modules, other classes, Bedrock and Vertex
        self.clients: set[str] = set()  # names bound to a first-party client
        self.strings: dict[str, ast.Constant | None] = {}  # None: assigned more than once

    def constructor(self, node: ast.AST) -> str | None:
        """The kind of call `node` is: "sdk" for a first-party client constructor,
        "foreign" for another call whose origin is known, None when the snippet does not
        say."""
        if not isinstance(node, ast.Call):
            return None
        func = node.func
        if isinstance(func, ast.Name):
            if func.id in self.sdk_classes:
                return "sdk"
            return "foreign" if func.id in self.foreign else None
        root = _root(func)
        if isinstance(root, ast.Name) and root.id in self.sdk_modules:
            first = isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
            return "sdk" if first and func.attr in _FIRST_PARTY else "foreign"
        if isinstance(root, ast.Name) and root.id in self.foreign | self.clients:
            return "foreign"
        return None


def find(code: str) -> list[dict]:
    """[{"id", "line"}] for each Claude model id given as `model=` to an Anthropic client
    call, in the order they appear. An empty list for code that does not parse."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return []
    scope = _bind(tree)
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_sdk_call(node, scope):
            continue
        for keyword in node.keywords:
            if keyword.arg != "model":
                continue
            literal = _literal(keyword.value, scope)
            if literal is not None and _is_claude_id(literal.value):
                hits.append({"id": literal.value, "line": literal.lineno})
    hits.sort(key=lambda hit: hit["line"])
    return hits


def check(record: dict, lookup: Lookup) -> list[dict]:
    """The `facts.model_ids` entries of a Python record: [] for other languages, for code
    with no Claude id in an SDK call, and nothing is decided by a lookup that fails."""
    if (record.get("language") or "").lower() not in PYTHON:
        return []
    found = []
    for hit in find(record.get("code") or ""):
        try:
            info = lookup(hit["id"]) or {}
        except Exception:
            info = {}  # a broken lookup decides nothing
        status = info.get("status")
        known = status in ("active", "deprecated", "retired")
        replacement = info.get("replacement")
        found.append(
            {
                "id": hit["id"],
                "line": hit["line"],
                "status": status if known else "unknown",
                "replacement": replacement if known and isinstance(replacement, str) else None,
                "source": "models_api" if info.get("source") == "models_api" else "pinned",
            }
        )
    return found


def classify(model_ids: list[dict]) -> dict | None:
    """The triage section for a record whose `facts.model_ids` hold a retired id, else
    None."""
    if not any(entry.get("status") == "retired" for entry in model_ids):
        return None
    return {"class": "doc_bug", "classify_score": None, "decide_p": None, "rule": RULE}


def _bind(tree: ast.AST) -> _Scope:
    scope = _Scope()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                if alias.name == "anthropic":
                    scope.sdk_modules.add(name)
                else:
                    scope.foreign.add(name)
        elif isinstance(node, ast.ImportFrom):
            sdk = (node.module or "").split(".")[0] == "anthropic"
            for alias in node.names:
                name = alias.asname or alias.name
                if sdk and alias.name in _FIRST_PARTY:
                    scope.sdk_classes.add(name)
                else:
                    scope.foreign.add(name)
    # Bindings after the imports, so an import below its use still counts.
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    _assign(scope, target.id, node.value)
        elif isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                if isinstance(item.optional_vars, ast.Name):
                    _assign(scope, item.optional_vars.id, item.context_expr)
    return scope


def _assign(scope: _Scope, name: str, value: ast.AST | None) -> None:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        scope.strings[name] = None if name in scope.strings else value
        return
    if isinstance(value, ast.Await):
        value = value.value
    kind = scope.constructor(value) if value is not None else None
    if kind == "sdk":
        scope.clients.add(name)
    elif kind == "foreign":
        scope.foreign.add(name)


def _root(node: ast.AST) -> ast.AST:
    while isinstance(node, ast.Attribute | ast.Call | ast.Subscript):
        if isinstance(node, ast.Call):
            node = node.func
        else:
            node = node.value
    return node


def _attributes(func: ast.AST) -> tuple[list[str], ast.AST]:
    """The attribute names of a call chain, outermost last, and what the chain starts on
    (a Name, or the first Call in it)."""
    names = []
    while isinstance(func, ast.Attribute):
        names.append(func.attr)
        func = func.value
    return names[::-1], func


def _is_sdk_call(call: ast.Call, scope: _Scope) -> bool:
    names, base = _attributes(call.func)
    if not names:
        return False  # a bare function such as completion(...): not the SDK's shape
    if isinstance(base, ast.Call):
        return scope.constructor(base) == "sdk"
    if not isinstance(base, ast.Name):
        return False
    if base.id in scope.clients:
        return True
    if base.id in scope.foreign or base.id in scope.sdk_modules:
        return False
    return "messages" in names


def _literal(value: ast.AST, scope: _Scope) -> ast.Constant | None:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value
    if isinstance(value, ast.Name):
        return scope.strings.get(value.id)
    return None


def _is_claude_id(text: str) -> bool:
    return (
        text.startswith(_PREFIX)
        and "@" not in text
        and all(char.isalnum() or char in "-." for char in text)
    )
