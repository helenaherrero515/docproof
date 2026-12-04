"""Loads policy.yaml and decides allow, deny or ask for every tool call.

`Policy.check(tool_name, tool_input)` is the only place a call is allowed or denied
(SR-1, SR-2, SR-3). It is a plain function of its two arguments, so `RepairSession.call`
and any other dispatcher can call it. It fails closed: a missing or malformed policy file
raises `PolicyError` at load, and inside `check` an unknown tool, an input that cannot be
checked or any unexpected error is a deny. `check` never raises.

The checks run in this order; the first that applies decides. Deny beats ask beats allow.

    deny.tool_name                        the tool name is not text
    deny.foreign_mcp                      a tool of an MCP server other than `docproof`
    deny.unknown_tool                     a tool named under neither `allow` nor `ask`
    deny.input                            the tool input is not a mapping
    deny.input.code                       no `code` text to check, or too much of it
    deny.level                            run_snippet without a level from V0 to V3
    deny.regex.N                          the Nth `regex` rule matches the code
    deny.endpoint_override.credentials    the code names AWS credentials or their files
    deny.endpoint_override.aws_configure  the code calls `aws configure`
    deny.endpoint_override.endpoint_url   run: the code sets an endpoint
    deny.endpoint_override.profile        run: the code selects a credential profile
    deny.endpoint_override.fix_endpoint_host  fix: an endpoint on a host the file does not list
    deny.aws_outside_emulator             V3 only: a listed AWS action
    ask.tool                              a tool under `ask`
    ask.level                             a level under `ask` (V3)
    allow.tool                            a tool under `allow`
    deny.error                            anything unexpected while checking

The deny rules read the `code` of `run_snippet` and `propose_fix`. `run_snippet` is held
to the strict form of the endpoint rule. `propose_fix` only writes text, and the doc under
repair may itself carry `--endpoint-url` or `--profile`, so there a profile is let through
and an endpoint is let through when its host is local or AWS's. Whether a fix adds one the
original did not have is a question about the diff, which this module never sees.

The patterns are a tripwire. What keeps a run harmless is that the agent has no shell and
the sandbox has no network and no real credentials."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from docproof.sandbox.levels import LEVELS
from docproof.sandbox.runner import SandboxConfig

MCP_PREFIX = "mcp__docproof__"
CODE_TOOLS = frozenset({"run_snippet", "propose_fix"})
# Levels with no route to a real service. Anything else needs an `ask` rule or is denied.
SANDBOX_LEVELS = ("V0", "V1", "V2")
# Longer code is denied unread: a pattern must not be able to stall the hook.
MAX_CODE_CHARS = 20_000

_FIX_HOSTS = frozenset({"fix_endpoint_hosts"})
_NETWORKS = {"v0_v1_network": ("none",), "v2_network": ("emulator-only",)}
_ACTION = re.compile(r"([a-z0-9-]+):(\*|[A-Za-z0-9]+)")

# Where the CLI's spelling differs from the action's. Only what policy.yaml needs today.
_CLI_SERVICE = {"s3api": "s3"}
_CLI_OPERATION = {("s3", "rb"): "deletebucket"}

_CONTINUATION = re.compile(r"\\[^\S\n]*\r?\n")
_BLANKS = re.compile(r"[^\S\n]+")
_IFS = re.compile(r"\$\{?IFS\}?")
_QUOTING = re.compile(r"\$(?=['\"])|['\"\\]")
_COMMAND_BREAK = re.compile(r"[\n;|&(){}\[\]`]+")
_OPTION = re.compile(r"(?<![\w-])(--[a-z][\w-]*)(?=(?:[=\s]\s*(\S+))?)")
_ENDPOINT_WORD = re.compile(r"endpoint_url\w*\s*[=:]?\s*(\S*)")
_PROFILE_WORD = re.compile(r"\baws_(?:default_)?profile\b|\bprofile_name\b")
_CREDENTIALS = re.compile(
    r"aws_(?:access_key_id|secret_access_key|session_token|security_token"
    r"|shared_credentials_file|config_file|web_identity_token_file)"
    r"|\.aws/?(?:credentials|config)"
)
_BOTO_CLIENT = re.compile(
    r"\b(?:client|resource)\(\s*(?:service_name\s*=\s*)?(?:['\"]([\w-]+)['\"])?"
)
_WORD = re.compile(r"[a-z][\w-]*")


class PolicyError(Exception):
    """The policy file is missing or invalid. There is no built-in default to fall back on."""


@dataclass(frozen=True)
class Verdict:
    decision: str  # "allow", "deny" or "ask"
    reason: str  # one plain sentence a person can read in the audit log
    rule: str  # stable id of the rule that decided, e.g. "deny.regex.0", "allow.tool"


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses a repeated key. PyYAML alone keeps the last one silently,
    so a second `deny:` block would drop the first."""


def _unique_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict:
    keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
    if len(set(keys)) != len(keys):
        raise PolicyError(f"a key is repeated among {keys}")
    return loader.construct_mapping(node, deep=True)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


class Policy:
    """The parsed policy file. Build it with `Policy.load`."""

    def __init__(self, data: dict, base: Path | str = ".") -> None:
        _expect(isinstance(data, dict), "the file must be a mapping")
        _keys(data, "the file", {"sandbox", "allow", "deny", "audit_log"}, frozenset({"ask"}))

        sandbox = data["sandbox"]
        _expect(isinstance(sandbox, dict), "sandbox must be a mapping")
        _keys(sandbox, "sandbox", {*_NETWORKS, "timeout_seconds", "credentials"})
        for key, known in _NETWORKS.items():
            _expect(sandbox[key] in known, f"sandbox.{key}: unknown network {sandbox[key]!r}")
        _expect(sandbox["credentials"] == "dummy", "sandbox.credentials must be 'dummy'")
        timeout = sandbox["timeout_seconds"]
        _expect(
            type(timeout) in (int, float) and 0 < timeout <= 600,
            "sandbox.timeout_seconds must be a number of seconds between 0 and 600",
        )
        self._sandbox = SandboxConfig(network=sandbox["v0_v1_network"], timeout_seconds=timeout)

        self._allow: frozenset[str] = frozenset()
        for entry in _entries(data, "allow"):
            _keys(entry, "an allow entry", {"tools"})
            self._allow |= _names(entry["tools"], "allow.tools")

        self._ask_tools: frozenset[str] = frozenset()
        self._ask_levels: frozenset[str] = frozenset()
        for entry in _entries(data, "ask"):
            _expect(len(entry) == 1 and set(entry) <= {"tools", "level"}, f"ask: bad {entry!r}")
            if "tools" in entry:
                self._ask_tools |= _names(entry["tools"], "ask.tools")
            else:
                _expect(entry["level"] in LEVELS, f"ask.level: unknown level {entry['level']!r}")
                self._ask_levels |= {entry["level"]}

        self._regexes: list[tuple[str, re.Pattern, str]] = []
        self._aws_actions: list[tuple[str, str, str]] = []
        self._fix_hosts: tuple[str, ...] = ()
        override = False
        for entry in _entries(data, "deny"):
            if "regex" in entry:
                _keys(entry, "a regex rule", {"regex"}, frozenset({"why"}))
                why = entry.get("why", "a denied command")
                _expect(isinstance(entry["regex"], str) and isinstance(why, str), "bad regex rule")
                try:
                    pattern = re.compile(entry["regex"])
                except re.error as exc:
                    raise PolicyError(f"deny: invalid regex {entry['regex']!r}: {exc}") from exc
                self._regexes.append((f"regex.{len(self._regexes)}", pattern, why))
            elif "aws_outside_emulator" in entry:
                _keys(entry, "the aws_outside_emulator rule", {"aws_outside_emulator"})
                for action in sorted(_names(entry["aws_outside_emulator"], "aws_outside_emulator")):
                    match = _ACTION.fullmatch(action)
                    _expect(match is not None, f"{action!r} is not service:Operation")
                    self._aws_actions.append((match[1], match[2].lower(), action))
            elif "endpoint_override_removed" in entry:
                _keys(entry, "the endpoint rule", {"endpoint_override_removed"}, _FIX_HOSTS)
                _expect(entry["endpoint_override_removed"] is True, "the endpoint rule is off")
                override = True
                hosts = entry.get("fix_endpoint_hosts", [])
                self._fix_hosts = tuple(sorted(h.lower() for h in _names(hosts, "hosts")))
            else:
                raise PolicyError(f"deny: unknown rule {sorted(map(str, entry))}")
        # Invariant 3 in docs/SAFETY.md. Switching it off takes a code change, not a file edit.
        _expect(override, "deny must contain 'endpoint_override_removed: true'")

        log = data["audit_log"]
        _expect(isinstance(log, str) and log.strip() != "", "audit_log must be a path")
        self.audit_log: Path = Path(base) / log  # relative to the policy file

    @classmethod
    def load(cls, path: Path | str = "policy.yaml") -> "Policy":
        path = Path(path)
        try:
            data = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
            return cls(data, path.parent)
        except PolicyError as exc:
            raise PolicyError(f"{path}: {exc}") from exc
        except Exception as exc:  # unreadable, not YAML, or a shape nobody foresaw
            raise PolicyError(f"{path}: cannot load the policy ({exc})") from exc

    def sandbox_config(self) -> SandboxConfig:
        """Timeout and network for V0 and V1 runs."""
        return self._sandbox

    def check(self, tool_name: str, tool_input: dict) -> Verdict:
        try:
            return self._check(tool_name, tool_input)
        except Exception as exc:
            return _deny("error", f"The policy check itself failed ({type(exc).__name__}).")

    def _check(self, tool_name: str, tool_input: dict) -> Verdict:
        if not isinstance(tool_name, str) or not tool_name:
            return _deny("tool_name", "The tool name is missing or is not text.")
        name = tool_name.removeprefix(MCP_PREFIX)
        shown = _short(tool_name)
        if name.startswith("mcp__"):
            return _deny("foreign_mcp", f"{shown} belongs to an MCP server that is not DocProof's.")
        if name not in self._allow and name not in self._ask_tools:
            return _deny("unknown_tool", f"{shown} is not a tool the policy lists.")
        if not isinstance(tool_input, dict):
            return _deny("input", f"The input of {name} is not a mapping.")

        code = tool_input.get("code")
        if name in CODE_TOOLS or "code" in tool_input:
            if not isinstance(code, str):
                return _deny("input.code", f"{name} came without code text to check.")
            if len(code) > MAX_CODE_CHARS:
                return _deny("input.code", f"The code is over {MAX_CODE_CHARS} characters.")

        level = None
        if name == "run_snippet":
            level = tool_input.get("level")
            if not isinstance(level, str) or level not in LEVELS:
                return _deny("level", f"{_short(repr(level))} is not a level from V0 to V3.")
            if level not in SANDBOX_LEVELS and level not in self._ask_levels:
                return _deny("level", f"{level} reaches a real service and no rule allows it.")

        if code is not None:
            verdict = self._check_code(code, level, strict=name != "propose_fix")
            if verdict is not None:
                return verdict

        if name in self._ask_tools:
            return Verdict(
                "ask", f"{name} changes a shared system; a person must approve it.", "ask.tool"
            )
        if level in self._ask_levels:
            return Verdict("ask", f"A {level} run needs a person's approval.", "ask.level")
        return Verdict("allow", f"{name} is an allowed tool.", "allow.tool")

    def _check_code(self, code: str, level: str | None, strict: bool) -> Verdict | None:
        flat = _BLANKS.sub(" ", _CONTINUATION.sub(" ", code))  # as written, spacing evened out
        bare = _bare(flat)  # with quoting removed, so r''m and "rm" both read rm
        for rule, pattern, why in self._regexes:
            for view in (flat, bare):
                match = pattern.search(view)
                if match:
                    return _deny(rule, f"The code contains {why}: {_around(view, match)}")

        low = bare.lower()
        commands = _aws_commands(low)
        match = _CREDENTIALS.search(low)
        if match:
            return _deny(
                "endpoint_override.credentials",
                f"The code names AWS credentials ({match[0]}); the agent may not "
                "set, read or write them.",
            )
        if any("configure" in words for words in commands):
            return _deny(
                "endpoint_override.aws_configure",
                "The code calls `aws configure`, which reads and writes credentials.",
            )
        endpoints = _endpoints(low)
        if strict:
            if endpoints:
                return _deny(
                    "endpoint_override.endpoint_url",
                    "The code sets an endpoint; the sandbox supplies its own, so a run may "
                    "not carry one (a fix may keep the one the doc already has).",
                )
            if _PROFILE_WORD.search(low) or _has_option(low, "--profile"):
                return _deny(
                    "endpoint_override.profile",
                    "The code selects a credential profile; the sandbox has only dummy "
                    "credentials, so a run may not carry one (a fix may keep the doc's own).",
                )
        for value in endpoints:
            if not self._fix_host_listed(value):
                return _deny(
                    "endpoint_override.fix_endpoint_host",
                    f"The fix points an endpoint at {_short(value) or 'nothing'}, which "
                    "is not a host the policy lists; a person must review it.",
                )

        if level is not None and level not in SANDBOX_LEVELS:
            action = self._listed_action(flat, low, commands)
            if action:
                return _deny(
                    "aws_outside_emulator",
                    f"The code calls {action}, which is denied where a run can reach "
                    "a real endpoint.",
                )
        return None

    def _fix_host_listed(self, value: str) -> bool:
        try:
            host = urlsplit(value).hostname or ""
        except ValueError:
            return False
        return any(host == listed or host.endswith("." + listed) for listed in self._fix_hosts)

    def _listed_action(self, flat: str, low: str, commands: list[list[str]]) -> str | None:
        """The listed AWS action the code calls, read from CLI commands and boto3 calls."""
        services: set[str] = set()
        unclear = False
        for words in commands:
            unclear = unclear or any("$" in word for word in words)
            services.update(_CLI_SERVICE.get(word, word) for word in words)
        for match in _BOTO_CLIENT.finditer(flat):
            unclear = unclear or match[1] is None
            services.add((match[1] or "").lower())
        if unclear:
            return "an AWS service that cannot be read from the code"
        # The CLI writes delete-bucket, boto3 delete_bucket, the pattern DeleteBucket.
        operations = {word.replace("-", "").replace("_", "") for word in _WORD.findall(low)}
        for (service, word), operation in _CLI_OPERATION.items():
            if any(service in words and word in words for words in commands):
                operations.add(operation)
        for service, operation, action in self._aws_actions:
            if service in services and (operation == "*" or operation in operations):
                return action
        return None


def _deny(rule: str, reason: str) -> Verdict:
    return Verdict("deny", reason, f"deny.{rule}")


def _short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _around(view: str, match: re.Match) -> str:
    """The matched text with what is left and right of it on its line, for the reason."""
    start = max(view.rfind("\n", 0, match.start()) + 1, match.start() - 60)
    end = view.find("\n", match.end())
    return _short(view[start : min(len(view) if end < 0 else end, match.end() + 40)], 120)


def _bare(flat: str) -> str:
    """The code with quotes, backslashes and commas removed and $IFS read as a space."""
    text = _QUOTING.sub("", _IFS.sub(" ", flat)).replace(",", " ")
    return _BLANKS.sub(" ", text)


def _aws_commands(low: str) -> list[list[str]]:
    """For each `aws` command in the code, its words that are not options."""
    found = []
    for command in _COMMAND_BREAK.split(low):
        tokens = command.split()
        for index, token in enumerate(tokens):
            if token.rsplit("/", 1)[-1] in ("aws", "aws.exe", "aws.cmd"):
                found.append([t for t in tokens[index + 1 :] if not t.startswith("-")])
                break
    return found


def _has_option(low: str, option: str) -> bool:
    """Whether the code uses `option` or a shortened form: the CLI accepts `--prof`."""
    return any(option.startswith(match[1]) for match in _OPTION.finditer(low))


def _endpoints(low: str) -> list[str]:
    """The value of every endpoint the code sets: --endpoint-url and its shortened forms,
    boto3's endpoint_url and the AWS_ENDPOINT_URL variables. "" when no value follows."""
    values = [m[2] or "" for m in _OPTION.finditer(low) if "--endpoint-url".startswith(m[1])]
    values += [match[1] for match in _ENDPOINT_WORD.finditer(low)]
    return [value.rstrip(")]};") for value in values]


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise PolicyError(message)


def _keys(mapping: dict, what: str, required: set, optional: frozenset = frozenset()) -> None:
    _expect(isinstance(mapping, dict), f"{what} must be a mapping")
    missing = required - set(mapping)
    unknown = set(map(str, mapping)) - required - optional
    _expect(not missing, f"{what} lacks {sorted(missing)}")
    _expect(not unknown, f"{what} has unknown keys {sorted(unknown)}")


def _entries(data: dict, section: str) -> list[dict]:
    entries = data.get(section, [])
    _expect(isinstance(entries, list), f"{section} must be a list")
    _expect(all(isinstance(entry, dict) for entry in entries), f"{section}: not all mappings")
    return entries


def _names(value: object, what: str) -> frozenset[str]:
    _expect(isinstance(value, list), f"{what} must be a list")
    _expect(all(isinstance(item, str) and item for item in value), f"{what}: not all names")
    return frozenset(value)
