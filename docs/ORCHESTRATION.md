# Orchestration

How the pieces are driven: which component acts on a snippet at each step, where the gates and thresholds are, how the repair agent loops, where a person steps in, and how the build itself is split into workstreams.

SIE runs on every snippet; Claude runs only on confirmed doc bugs. That split is the core of the design, and it is where the ablation's savings come from.

## Run-time orchestration

### Control flow for one snippet

```mermaid
stateDiagram-v2
    [*] --> ingested
    ingested --> skipped: kind is not command
    ingested --> ran: sandbox V0, V1, V2
    ran --> passed: accepted at the target level
    ran --> triaged: any failure
    triaged --> reported: not a doc bug (decide_p under 0.4)
    triaged --> human_queue: unsure (0.4 to 0.8)
    triaged --> repairing: doc bug (0.8 or more)
    repairing --> verifying: propose_fix
    verifying --> repairing: fails, attempts under 3
    verifying --> human_queue: 3 failed attempts, or intent_p under 0.7
    verifying --> awaiting_approval: verified, intent_p 0.7 or more
    awaiting_approval --> pr_opened: person approves
    awaiting_approval --> reported: person declines
    passed --> reported
    skipped --> reported
    human_queue --> reported
    pr_opened --> reported
    reported --> [*]
```

Every state ends in the report. Nothing is dropped silently: a snippet that could not be verified is listed as "can't verify", never as "fixed" (SR-7).

### Who acts at each step

| Step | SIE capability | First-choice model | In and out | Threshold and fallback |
| --- | --- | --- | --- | --- |
| PDF to text | Document to markdown | Docling (LightOnOCR for scans) | PDF pages to Markdown with code fences | A block that fails the V0 parse is flagged low confidence |
| Snippet facts | Structured output | GLiNER2, schema mode | Prose around a snippet to prerequisites, env vars, files, placeholders, expected output, target version | Fields scoring under 0.5 are dropped; regex rules back it up |
| Failure triage | Classify | GLiClass large v3 | Error text plus snippet to one of six classes with a score | Top score under 0.6 gets a Decide second opinion |
| Doc bug or not | Decide | laya or gliner2.5-decide | "Would this fail for a reader who swapped in real values?" to yes or no with a probability | 0.8 or more: repair. 0.4 to 0.8: human queue. Under 0.4: not a doc bug |
| Evidence | Search | BGE-M3 dense plus SPLADE-v3 sparse, Qwen3 reranker | Error signature plus snippet to the top 3 chunks of help text, service model or changelog | Low rerank score: widen the query once, then "not sure" |
| Fix still matches the prose | Decide | Same as above | Prose plus old and new snippet to yes or no with a probability | Under 0.7: human review before any PR |
| Injection screen | Guard | Qwen3Guard or Granite Guardian | Prose and code comments to a safety verdict | Unsafe text is kept out of the agent's context and listed in the report |
| Output shape | Search (encode) | BGE-M3 | Documented versus actual output to a similarity | Used only when the JSON shape comparison can't apply |

Thresholds are starting points, tuned on the 200 hand-labeled failures on Sunday, December 6.

### Cheapest tool first

Each decision tries the cheapest mechanism that can settle it and escalates only when that mechanism is unsure:

1. **Rules.** Deterministic checks on the error text and the service model. An unknown option is matched against the operation's real parameter list before any model runs. "Blob values must be a path to a file" is a missing fixture.
2. **SIE Classify.** One of six classes with a score.
3. **SIE Decide.** A second opinion with a probability when the Classify score is under 0.6.
4. **Claude.** Only for snippets that reach `repairing`.
5. **A person.** For anything in the uncertain band, anything unverifiable, and every push.

SIE's reranker picks between close candidates such as `--name` and `--share-name`.

### The repair agent

The repair agent is a Claude Agent SDK session per doc bug. It sees a bug card (snippet, page prose, failure class, error, top 3 evidence chunks) and four tools from an in-process MCP server:

```python
from claude_agent_sdk import (ClaudeAgentOptions, ClaudeSDKClient, HookMatcher,
                              create_sdk_mcp_server, tool)

@tool("run_snippet", "Run a snippet in the sandbox at level V0, V1 or V2",
      {"snippet_id": str, "code": str, "level": str})
async def run_snippet(args):
    result = sandbox.run(args["snippet_id"], args["code"], level=args["level"])
    return {"content": [{"type": "text", "text": result.to_json()}]}

# search_evidence, propose_fix and request_human are defined the same way
server = create_sdk_mcp_server(name="docproof", version="0.1.0",
                               tools=[run_snippet, search_evidence, propose_fix, request_human])

async def policy_guard(input_data, tool_use_id, context):
    verdict = policy.check(input_data["tool_name"], input_data["tool_input"])
    audit.write(tool_use_id, input_data, verdict)
    if verdict.decision == "allow":
        return {}
    return {"hookSpecificOutput": {
        "hookEventName": input_data["hook_event_name"],
        "permissionDecision": verdict.decision,      # "deny" or "ask"
        "permissionDecisionReason": verdict.reason}}

options = ClaudeAgentOptions(
    model="claude-sonnet-5-5",
    mcp_servers={"docproof": server},
    allowed_tools=["mcp__docproof__run_snippet", "mcp__docproof__search_evidence",
                   "mcp__docproof__propose_fix", "mcp__docproof__request_human"],
    disallowed_tools=["Bash", "Write", "Edit", "WebFetch"],
    hooks={"PreToolUse": [HookMatcher(hooks=[policy_guard], on_failure="block")]},
)
```

The loop: propose a fix, run it, check the prose still matches, then stop. Three failed attempts end in `request_human`.

This sketch is the intended shape, not tested code. Confirm the SDK surface on day 1. If the Agent SDK does not cooperate, swap in a plain Messages API tool loop and call the same `policy.check` in the dispatcher; the safety story does not change.

### Where a person steps in

| Point | Trigger | What the person sees |
| --- | --- | --- |
| Human queue | `decide_p` between 0.4 and 0.8, a low rerank score after one widened query, 3 failed repair attempts, or `intent_p` under 0.7 | The bug card and what the agent tried |
| Version question | A snippet valid for one tool version only (for example `lambda/invoke.rst`, v2-only) | A question: which version does this doc target? |
| Approval prompt | Before pushing a branch, opening a PR, any V3 run or any spend | The diff, its evidence and the verification level; the answer is recorded with who and when |

Approval is a terminal prompt in v0.1.

### Concurrency, retries and limits

- **Scan fan-out.** V0 and V1 runs are independent and run in a worker pool, one container per run, 20-second timeout each. Target: 1,000 commands in under 5 minutes on 4 CPUs (NFR-1).
- **Sessions.** Snippets on one page that depend on each other run in order inside one session (FR-3, P1).
- **SIE calls.** All go through `docproof/sie.py`: retry on 429 honoring `Retry-After`, cache by input hash, fall back to the local CPU image or to Haiku 5.5 behind a flag.
- **Repair.** One agent session per doc bug, at most 3 attempts, sessions independent of each other.
- **Fail closed.** A guard that crashes blocks the call (`on_failure="block"`). A SIE or sandbox error never promotes a snippet: it stays at the last level it actually reached.

### CLI entry points

| Command | Drives | Stops before |
| --- | --- | --- |
| `docproof scan` | Steps 1 to 4: ingest, extract, run, triage | Any repair |
| `docproof fix` | Steps 5 to 8 for confirmed doc bugs | Any push without approval |
| `docproof eval` | Backtest and ablation arms over pinned manifests | n/a |
| `docproof label` | Hand labeling of sampled failures | n/a |

## Build orchestration

How the work is split so two people, or a person and coding agents, can build in parallel without colliding.

### Two workstreams, one contract

| Workstream | Owns | Packages |
| --- | --- | --- |
| A: run and measure | Sandbox, runner, evaluation | `ingest`, `extract/shell.py`, `sandbox`, `eval`, `report` |
| B: decide and repair | SIE, the agent, the safety layer | `sie.py`, `extract/facts.py`, `triage`, `retrieve`, `agent`, `verify` |

The two halves meet at the snippet JSON record ([DATA_MODEL.md](DATA_MODEL.md)). Workstream A can produce records with `run` filled in from day 1; workstream B can develop against the golden records in `tests/golden/` without waiting for a live sandbox.

Solo, the order of the table in [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) is also the priority order.

### Rules for parallel work

- **Change the schema first.** A change to the snippet record goes into `docproof/schemas/snippet.schema.json` and [DATA_MODEL.md](DATA_MODEL.md) before any code depends on it.
- **Stay inside your package.** A task touches one package plus its tests. Cross-package changes go through the record or through a function the owning package exposes.
- **Golden cases gate merges.** `tests/golden/` must pass before anything lands; a parser change that brings back a false alarm fails CI.
- **Each day has an exit check and a cut line.** If the exit check fails by evening, apply the cut line instead of extending the day.
- **Docs move with decisions.** A decision that changes a threshold, a model choice or a requirement updates the doc that owns that fact, and is logged in [DECISIONS.md](DECISIONS.md).

### Dependency order

```
schema + golden cases
  -> ingest (markdown, rst) -> sandbox V0/V1 -> triage rules      (workstream A, day 1)
  -> sie client smoke tests                                        (workstream B, day 1)
  -> triage classify/decide, retrieve, agent, policy, audit        (day 2)
  -> verify, approval, PR, PDF ingest, Moto V2                     (day 3)
  -> labels, backtest, ablation, metrics, HTML report              (day 4)
```
