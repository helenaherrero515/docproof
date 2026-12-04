"""The four tools the repair agent may call: `run_snippet`, `search_evidence`,
`propose_fix` and `request_human` (SR-1). The model sees them as function declarations and
asks for a call; nothing runs unless `RepairSession.call` runs it.

One `RepairSession` holds everything for one doc bug: the record, the collaborators it was
given (policy, audit log, evidence search, sandbox runner), the attempt count and the
outcome. Its dispatcher and its four tool handlers are methods, so several repairs can run
at once and nothing lives at module level.

Who decides what:

- `call` is the only way a function call from the model reaches a handler. A name that is
  not one of the four, or arguments that do not fit the tool, are refused and logged there.
- `policy.check` decides whether a call may happen. Every handler asks it first and writes
  the decision to the audit log before anything runs, so a handler reached by any other
  path is still guarded. Anything but a clean "allow" blocks, and so does any error in the
  guard or in the log.
- The sandbox decides whether a fix works. `propose_fix` reruns the proposal at V1 and
  records a fix only when that run passed; the model's opinion is never recorded as proof.

No model SDK is imported here."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from docproof.extract import shell

Search = Callable[[str], list[str]]  # query -> evidence chunks, best first
Runner = Callable[[str, str], dict]  # (code, level) -> a `run` section

TOOLS = ("run_snippet", "search_evidence", "propose_fix", "request_human")

LEVELS = ("V0", "V1", "V2", "V3")
RUNNABLE_LEVELS = ("V0", "V1")  # V2 needs the emulator and V3 an approval; neither exists yet
VERIFY_LEVEL = "V1"
PASSING = frozenset({"accepted_by_cli", "exit_zero_no_network"})

# Rule 6, minimal diffs. A proposal must keep the first two tokens of the snippet (for an
# AWS CLI call: `aws` and the service) and at least this share of its tokens, measured by
# difflib's ratio over whitespace-separated tokens after continuations are joined.
MIN_SIMILARITY = 0.6

TOP_EVIDENCE = 3  # chunks on the bug card, and chunks returned by one search
MAX_CHUNK = 1500  # characters of one chunk shown to the model
MIN_QUOTE = 12  # shortest quotation accepted as a citation of a chunk
ERROR_TAIL = 600  # characters of stderr handed back to the model
MAX_REASON = 1000
MAX_ARGUMENT = 20_000  # characters of one argument; a snippet is a few hundred


def _strings(**properties: str) -> dict:
    """The parameters of a tool: every one is a required string."""
    return {
        "type": "OBJECT",
        "properties": {
            name: {"type": "STRING", "description": text} for name, text in properties.items()
        },
        "required": list(properties),
    }


_ID = "The snippet_id from the bug card."
SPECS = {
    "run_snippet": (
        "Run a variant of the snippet in the network-less sandbox and get the outcome and "
        "the error text. For experiments only: it records nothing.",
        _strings(
            snippet_id=_ID,
            code="The code to run.",
            level="V0 (syntax) or V1 (does the CLI accept the call). V2 is not available yet.",
        ),
    ),
    "search_evidence": (
        "Search the tool's help text, service models and changelogs. Returns up to "
        f"{TOP_EVIDENCE} chunks, each with an id (E4, E5, ...) that propose_fix can cite.",
        _strings(query="What to look for, for example the service, operation and option."),
    ),
    "propose_fix": (
        "Propose the corrected snippet. The tool reruns it at V1 and answers accepted or "
        "rejected; only an accepted proposal is recorded as a fix.",
        _strings(
            snippet_id=_ID,
            code="The whole corrected snippet, changed as little as possible.",
            evidence="The id of the evidence chunk that supports the change, for example E2, "
            "or a quotation from it.",
            explanation="One sentence: what was wrong and what changed.",
        ),
    ),
    "request_human": (
        "Hand the case to a person and end the session. Use it when the evidence does not "
        "support a fix or you are not sure.",
        _strings(snippet_id=_ID, reason="Why a person is needed, in a sentence or two."),
    ),
}

_EVIDENCE_ID = re.compile(r"\[?E(\d+)\]?(?![A-Za-z0-9])")


def declarations() -> list[dict]:
    """The four tools as function declarations, the only thing the model is offered."""
    return [
        {"name": name, "description": description, "parameters": parameters}
        for name, (description, parameters) in SPECS.items()
    ]


def bad_arguments(name: str, args: Any) -> str | None:
    """Why `args` does not fit the tool, or None when it does. The declaration tells the
    model what to send; this is what holds it to that."""
    if not isinstance(args, dict):
        return "the arguments are not an object"
    wanted = SPECS[name][1]["required"]
    missing = [key for key in wanted if key not in args]
    if missing:
        return f"missing: {', '.join(missing)}"
    extra = sorted(str(key)[:40] for key in args if key not in wanted)
    if extra:
        return f"not a parameter of {name}: {', '.join(extra[:5])}"
    for key in wanted:
        if not isinstance(args[key], str):
            return f"{key} must be text"
        if len(args[key]) > MAX_ARGUMENT:
            return f"{key} is longer than {MAX_ARGUMENT} characters"
    return None


def minimal_diff_problem(original: str, proposed: str) -> str | None:
    """Why `proposed` is not a small change to `original`, or None when it is one."""
    old, new = shell.normalize(original).split(), shell.normalize(proposed).split()
    if not new:
        return "the proposal is empty"
    if new == old:
        return "the proposal does not change the snippet"
    if new[:2] != old[:2]:
        return f"a fix must keep the same command and service ({' '.join(old[:2])})"
    ratio = SequenceMatcher(None, old, new, autojunk=False).ratio()
    if ratio < MIN_SIMILARITY:
        return (
            f"the proposal rewrites too much of the snippet (token similarity {ratio:.2f}, "
            f"at least {MIN_SIMILARITY} is required)"
        )
    return None


def _squash(text: str) -> str:
    return " ".join(text.split()).casefold()


@dataclass(frozen=True)
class ToolResult:
    """What one call gives back. An error result is always `{"error": <text>}`."""

    payload: dict
    error: bool = False

    def response(self) -> dict:
        """The function response the model reads: `output` for a result, `error` for a
        refusal or a failure."""
        if self.error:
            return {"error": self.payload.get("error", "the call failed")}
        return {"output": self.payload}


def _result(payload: dict, *, error: bool = False) -> ToolResult:
    return ToolResult(payload, error)


def _handler(method):
    """A tool handler never raises. An error inside it is an error result, and nothing the
    handler had not yet recorded counts."""

    async def wrapped(self, args: dict, call_id: str | None = None) -> ToolResult:
        try:
            return await method(self, args, call_id)
        except Exception as exc:
            return _result({"error": f"tool failed: {type(exc).__name__}: {exc}"}, error=True)

    wrapped.__name__ = method.__name__
    wrapped.__doc__ = method.__doc__
    return wrapped


@dataclass
class RepairSession:
    """State, dispatcher and tool handlers for the repair of one snippet.

    `policy` has `check(tool_name, tool_input)` returning an object with `decision`,
    `reason` and `rule`; `audit` has the keyword-only `write` of `docproof.agent.audit`.
    `evidence` is every chunk the model has been shown, in order: E1, E2, ..."""

    record: dict
    policy: Any
    audit: Any
    search: Search
    runner: Runner
    evidence: list[str] = field(default_factory=list)
    max_attempts: int = 3
    attempts: int = 0  # proposals made
    status: str | None = None  # "fixed" or "needs_human" once the tools have decided
    fix: dict | None = None
    reason: str = ""
    calls: int = 0  # function calls received from the model

    # The dispatcher and the guard

    async def call(self, name: Any, args: Any, call_id: str | None = None) -> ToolResult:
        """Run one function call the model asked for and return what it gets back.

        This is the only way from the model to a handler, and it never raises. A name that
        is not one of the four tools, arguments that do not fit the tool, a policy refusal
        and a log that cannot be written all come back as an error result. `call_id` joins
        the audit lines of one call; the model's own id is used when it sent one."""
        self.calls += 1
        call_id = call_id if isinstance(call_id, str) and call_id else f"call-{self.calls}"
        try:
            if not isinstance(name, str) or name not in TOOLS:
                reason = "no such tool in this session"
                return self._refuse(name, args, call_id, "tool_not_available", reason)
            problem = bad_arguments(name, args)
            if problem:
                return self._refuse(
                    name, args, call_id, "bad_arguments", f"bad arguments: {problem}"
                )
            return await getattr(self, name)(args, call_id)
        except Exception as exc:
            return _result({"error": f"tool failed: {type(exc).__name__}: {exc}"}, error=True)

    def _refuse(self, name: Any, args: Any, call_id: str, rule: str, reason: str) -> ToolResult:
        """Log a call that is refused before the policy is asked, and tell the model."""
        self.audit.write(
            tool=name if isinstance(name, str) else repr(name),
            tool_input=args if isinstance(args, dict) else {"arguments": args},
            decision="deny",
            reason=reason,
            rule=rule,
            tool_use_id=call_id,
            result="blocked",
        )
        return _result({"error": f"refused: {reason}"}, error=True)

    def _check(self, tool: str, tool_input: Any) -> tuple[str, str, str]:
        """Ask the policy. Returns (decision, reason, rule); only "allow" lets a call run."""
        try:
            verdict = self.policy.check(tool, tool_input)
            decision, reason, rule = verdict.decision, str(verdict.reason), str(verdict.rule)
        except Exception as exc:
            return "deny", f"policy check failed ({type(exc).__name__}: {exc})"[:300], "guard_error"
        if decision == "ask":
            # No tool of the session may wait for a person: a call that needs one does not run.
            return "ask", f"approval is required and no approver is available: {reason}", rule
        if decision not in ("allow", "deny"):
            return "deny", f"unknown policy decision {decision!r}", rule
        return decision, reason, rule

    def _enter(self, short: str, args: dict, call_id: str | None) -> ToolResult | None:
        """The policy check every handler starts with. Returns a refusal, or None to go on.

        The decision is written to the audit log before the tool does anything. A line
        that cannot be written raises, and the handler's wrapper makes that an error
        result: a call that cannot be logged does not run."""
        decision, reason, rule = self._check(short, args)
        blocked = decision != "allow"
        self.audit.write(
            tool=short,
            tool_input=args,
            decision=decision,
            reason=reason,
            rule=rule,
            tool_use_id=call_id,
            result="blocked" if blocked else None,
        )
        if blocked:
            return _result({"error": f"blocked by policy: {reason}"}, error=True)
        if self.status:
            return self._leave(
                short,
                args,
                call_id,
                "refused: session over",
                {"error": f"The repair session is over ({self.status}). Stop."},
                error=True,
            )
        if short != "search_evidence" and args.get("snippet_id") != self.record["id"]:
            return self._leave(
                short,
                args,
                call_id,
                "refused: wrong snippet_id",
                {"error": f"This session repairs only snippet_id {self.record['id']!r}."},
                error=True,
            )
        return None

    def _leave(
        self,
        short: str,
        args: dict,
        call_id: str | None,
        summary: str,
        payload: dict,
        *,
        error: bool = False,
    ) -> ToolResult:
        """Write the result line of a call, then build what the model gets back.

        Handlers change `status` and `fix` only after this returns: an outcome that could
        not be logged is not recorded."""
        self.audit.write(
            tool=short,
            tool_input=args,
            decision="allow",
            tool_use_id=call_id,
            result=summary,
        )
        return _result(payload, error=error)

    # The sandbox and the evidence

    async def _run(self, code: str, level: str) -> dict:
        """One sandbox run. A runner that raises or returns no outcome is a `sandbox_error`,
        which is never a pass."""
        try:
            run = await asyncio.to_thread(self.runner, code, level)
            if not isinstance(run, dict) or not isinstance(run.get("outcome"), str):
                raise TypeError("the runner returned no run section")
            return run
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            return {"level": level, "outcome": "sandbox_error", "error": error[:ERROR_TAIL]}

    def _remember(self, chunk: str) -> str:
        if chunk not in self.evidence:
            self.evidence.append(chunk)
        return f"E{self.evidence.index(chunk) + 1}"

    def _cited(self, citation: str) -> str | None:
        """The chunk a citation points at: by id (E2) or by a quotation from a chunk the
        model was shown. None when it matches nothing the session knows."""
        text = citation.strip()
        by_id = _EVIDENCE_ID.match(text)
        if by_id:
            index = int(by_id.group(1)) - 1
            return self.evidence[index] if 0 <= index < len(self.evidence) else None
        quote = _squash(text)
        for chunk in self.evidence:
            known = _squash(chunk)
            if min(len(quote), len(known)) >= MIN_QUOTE and (quote in known or known in quote):
                return chunk
        return None

    # The four tools

    @_handler
    async def run_snippet(self, args: dict, call_id: str | None = None) -> ToolResult:
        """Run code in the sandbox at the level asked for. Records nothing."""
        refusal = self._enter("run_snippet", args, call_id)
        if refusal:
            return refusal
        level = str(args.get("level", "")).strip().upper()
        if level not in LEVELS:
            payload = {"error": f"level must be one of {', '.join(LEVELS[:3])}"}
            return self._leave(
                "run_snippet", args, call_id, "refused: bad level", payload, error=True
            )
        if level not in RUNNABLE_LEVELS:
            payload = {
                "level": level,
                "outcome": "not_available",
                "ran": False,
                "error": f"{level} is not available in this build, so nothing was run and "
                f"nothing is verified at {level}. The highest level available is V1.",
            }
            return self._leave("run_snippet", args, call_id, f"{level} not_available", payload)
        run = await self._run(str(args.get("code", "")), level)
        payload = {
            "level": run.get("level", level),
            "outcome": run["outcome"],
            "ran": run["outcome"] != "sandbox_error",
            "error": str(run.get("error") or "")[-ERROR_TAIL:],
        }
        summary = f"{payload['level']} {payload['outcome']}"
        return self._leave("run_snippet", args, call_id, summary, payload)

    @_handler
    async def search_evidence(self, args: dict, call_id: str | None = None) -> ToolResult:
        """Query the retrieval index and give each chunk an id the model can cite."""
        refusal = self._enter("search_evidence", args, call_id)
        if refusal:
            return refusal
        try:
            chunks = await asyncio.to_thread(self.search, str(args.get("query", "")))
        except Exception as exc:
            payload = {"error": f"evidence search failed: {type(exc).__name__}: {exc}"}
            summary = f"error: {type(exc).__name__}"
            return self._leave("search_evidence", args, call_id, summary, payload, error=True)
        chunks = [chunk for chunk in chunks if isinstance(chunk, str) and chunk.strip()]
        results = [
            {"id": self._remember(chunk), "text": chunk[:MAX_CHUNK]}
            for chunk in chunks[:TOP_EVIDENCE]
        ]
        payload: dict = {"results": results}
        if not results:
            payload["note"] = (
                "Nothing found. Try one wider query; if there is still nothing, call request_human."
            )
        return self._leave("search_evidence", args, call_id, f"{len(results)} chunks", payload)

    @_handler
    async def propose_fix(self, args: dict, call_id: str | None = None) -> ToolResult:
        """Check a proposal (evidence, minimal diff), rerun it at V1 and record it as the
        fix only if that run passed."""
        refusal = self._enter("propose_fix", args, call_id)
        if refusal:
            return refusal
        if self.attempts >= self.max_attempts:
            return self._give_up(args, call_id, "no attempts left")
        self.attempts += 1
        code = str(args.get("code", ""))
        chunk = self._cited(str(args.get("evidence", "")))
        run: dict = {}
        if chunk is None:
            problem = (
                "no evidence cited: name the id of an evidence chunk you were shown (for "
                "example E1) or quote from it"
            )
        else:
            problem = minimal_diff_problem(self.record["code"], code)
        if problem is None:
            # The rerun is a sandbox run like any other, so it passes the policy as one.
            as_run = {"snippet_id": self.record["id"], "code": code, "level": VERIFY_LEVEL}
            decision, reason, rule = self._check("run_snippet", as_run)
            if decision != "allow":
                self.audit.write(
                    tool="run_snippet",
                    tool_input=as_run,
                    decision=decision,
                    reason=reason,
                    rule=rule,
                    tool_use_id=call_id,
                    result="blocked",
                )
                problem = f"the policy does not allow running it: {reason}"
        if problem is None:
            run = await self._run(code, VERIFY_LEVEL)
            outcome = run["outcome"]
            if outcome == "sandbox_error":
                # Not a verdict on the proposal. Nothing can be verified, so a person looks.
                reason = f"can't verify: the sandbox could not run the proposal ({run['error']})"
                return self._give_up(args, call_id, reason)
            if run.get("level") == VERIFY_LEVEL and outcome in PASSING:
                fix = {
                    "code": code,
                    "level": VERIFY_LEVEL,
                    "evidence": chunk,
                    "attempts": self.attempts,
                    "approved_by": None,
                }
                if isinstance(run.get("request"), str):
                    fix["request"] = run["request"]
                payload = {
                    "accepted": True,
                    "level": VERIFY_LEVEL,
                    "outcome": outcome,
                    "message": "Verified at V1 and recorded. The session is over.",
                }
                summary = f"accepted {VERIFY_LEVEL} {outcome}"
                result = self._leave("propose_fix", args, call_id, summary, payload)
                self.status, self.fix = "fixed", fix
                return result
            problem = f"the sandbox did not accept it at {VERIFY_LEVEL}: {outcome}"
        left = self.max_attempts - self.attempts
        if left <= 0:
            reason = f"{self.attempts} proposals rejected; the last one because {problem}"
            return self._give_up(args, call_id, reason, rejected=problem, run=run)
        payload = {
            "accepted": False,
            "reason": problem,
            "error": str(run.get("error") or "")[-ERROR_TAIL:],
            "attempts_left": left,
        }
        return self._leave("propose_fix", args, call_id, f"rejected: {problem}"[:200], payload)

    def _give_up(
        self,
        args: dict,
        call_id: str | None,
        reason: str,
        *,
        rejected: str | None = None,
        run: dict | None = None,
    ) -> ToolResult:
        """End the session without a fix: the case goes to a person."""
        payload = {
            "accepted": False,
            "reason": rejected or reason,
            "error": str((run or {}).get("error") or "")[-ERROR_TAIL:],
            "attempts_left": 0,
            "message": "No fix was recorded and a person will look at this. The session is over.",
        }
        summary = f"needs_human: {reason}"[:200]
        result = self._leave("propose_fix", args, call_id, summary, payload)
        self.status, self.reason = "needs_human", reason
        return result

    @_handler
    async def request_human(self, args: dict, call_id: str | None = None) -> ToolResult:
        """End the session as `needs_human` with the model's reason."""
        refusal = self._enter("request_human", args, call_id)
        if refusal:
            return refusal
        reason = str(args.get("reason", "")).strip()[:MAX_REASON] or "no reason given"
        payload = {
            "recorded": True,
            "message": "A person will look at this. The session is over.",
        }
        result = self._leave("request_human", args, call_id, "needs_human", payload)
        self.status, self.reason = "needs_human", reason
        return result
