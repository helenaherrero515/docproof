# Orchestration

How the pieces are driven: which component acts on a snippet at each step, where the gates and thresholds are, how the repair agent loops, where a person steps in, and how the build itself is split into workstreams.

SIE runs on every snippet; Gemini runs only on confirmed doc bugs. That split is the core of the design, and it is where the ablation's savings come from.

## Run-time orchestration

### Control flow for one snippet

```mermaid
stateDiagram-v2
    [*] --> ingested
    ingested --> skipped: kind is not command
    ingested --> ran: sandbox V0, V1, V2
    ran --> passed: accepted at the target level
    ran --> triaged: any failure
    triaged --> reported: not a doc bug (a rule says so, or Classify 0.6 or more)
    triaged --> human_queue: unsure (no second witness)
    triaged --> repairing: doc bug (a rule says so, or Classify and the parser agree)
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
| Failure triage | Classify | GLiClass instruct large v1.0 | Error text plus snippet to one of six classes with a score | A `doc_bug` goes to repair only when the tool's parser rejected the command as written (the run is the second witness), and to a person otherwise; another class at 0.6 or more is reported, under 0.6 goes to a person |
| Doc bug or not | None since D-70 | GLiNER2.5-Decide was asked "Would this fail for a reader who swapped in real values?" | On 168 failures with known answers it scored real doc bugs below the other failures (AUC 0.19 on the calibration half, 0.09 on the test half), and no rewording beat chance, so triage no longer asks it | The triage model's own probability in ablation arms A0 and A1 keeps the old table: 0.8 or more: repair. 0.4 to 0.8: human queue. Under 0.4: not a doc bug |
| Evidence | Search | BGE-M3 dense plus SPLADE++ sparse, Qwen3 reranker | Error signature plus snippet to the top 3 chunks of help text, service model or changelog | Low rerank score: widen the query once, then "not sure" |
| Fix still matches the prose | Decide | Same as above | Prose plus old and new snippet to yes or no with a probability | Under 0.7: human review before any PR |
| Injection screen | Guard | Qwen3Guard-Gen-4B | Prose and code comments to a safety verdict | Unsafe text is kept out of the agent's context and listed in the report |
| Output shape | Search (encode) | BGE-M3 | Documented versus actual output to a similarity | Used only when the JSON shape comparison can't apply |

Thresholds were starting points, to be tuned on 200 hand-labeled failures. Those labels are not made; D-70 replaced the Decide threshold with the parser as a second witness, measured on a seeded split of 168 failures with known answers ([DECISIONS.md](DECISIONS.md)).

The model ids and how each is called are in the next section. Three first choices from the plan are not on SIE Serverless and were replaced: GLiClass large v3, SPLADE-v3 and laya. Evidence goes through the index when `SIE_API_KEY` is set (`docproof/retrieve/index.py`, `rerank.py`). A service's operations are embedded the first time a failure in that service is seen, and the vectors are kept under `.docproof/index/<target>/`, keyed by both model ids and a hash of the chunks. A query is ranked dense and sparse, fused by reciprocal rank (k = 60), and the 20 best go to the reranker; chunks at or above 0.5 are evidence. Nothing at 0.5 widens the query once (the error signature and `aws <service> <operation>` without the snippet's options and values); nothing again is "not sure", an empty list. Without SIE, or when it fails, the service models answer alone, as before: the command's own operation, then the operations of the same service that accept the options it rejected. Each record's evidence source is printed, and `Stats` counts every SIE call.

### SIE calls

Everything goes through `docproof/sie.py`, the only module that imports the SDK. `tests/test_sie_live.py` checks each one when `SIE_API_KEY` is set. On December 7, with a US-region key, 18 of its 19 checks passed; `extract` on `fastino/gliner2-large-v1` returned a 500, and the pipeline does not call it.

| Method | Model id | SDK call | Notes |
| --- | --- | --- | --- |
| `classify(text, labels)` | `knowledgator/gliclass-instruct-large-v1.0` | `extract(model, {"text": ...}, labels=[...])`, read `classifications` | The six classes are sent as one-line descriptions, not as class names (`triage/classify.py`). Over-long input is refused, not cut |
| `decide(question, text)` | `fastino/GLiNER2.5-Decide` | `system_one(model, state, {"q": {"type": "noul", "instructions": question}})`, read `answers.q.noul` | 512-token window, question included. Used by the intent check only; triage stopped asking it in D-70 |
| `encode`, `encode_sparse` | `BAAI/bge-m3`, `prithivida/Splade_PP_en_v2` | `encode` | Batches of 64 |
| `rerank` | `Qwen/Qwen3-Reranker-4B` | `score` | |
| `extract` | `fastino/gliner2-large-v1` | `extract` | 512-token window |
| `to_markdown` | `docling` | `extract` | |
| `guard` | `Qwen/Qwen3Guard-Gen-4B` | `chat_completions` | A generation model; the verdict is parsed from "Safety: ..." |

The SDK retries a 429 itself and honors `Retry-After`; the client adds a cap on total wait, a cache keyed by model and input hash, and error text with the key removed. The SDK reads `SIE_API_KEY` from the environment; `docproof` loads `.env` for `fix` and `scan --model-triage`.

### Cheapest tool first

Each decision tries the cheapest mechanism that can settle it and escalates only when that mechanism is unsure:

1. **Rules.** Deterministic checks on the error text and the service model. An unknown option is matched against the operation's real parameter list before any model runs. "Blob values must be a path to a file" is a missing fixture. A rule fires only when the error leaves one reading, so what a rule decides is final: its doc bugs go to repair without a model's opinion.
2. **SIE Classify.** One of six classes with a score. A `doc_bug` needs a second witness: the tool's parser rejected the command as written. Until D-70 the second opinion was SIE Decide, which measured worse than chance on this question.
3. **Gemini.** Only for snippets that reach `repairing`.
4. **A person.** For anything in the uncertain band, anything unverifiable, and every push.

SIE's reranker picks between close candidates such as `--name` and `--share-name`.

### The repair agent

The repair agent is one Gemini function-calling session per doc bug (`docproof/agent/repair.py`). It sees a bug card (snippet, page prose, failure, top 3 evidence chunks) and four function declarations (`docproof/agent/tools.py`):

| Tool | What it does |
| --- | --- |
| `run_snippet` | Runs a variant at V0 or V1 in the sandbox and returns the outcome and error. Records nothing |
| `search_evidence` | Returns up to 3 chunks, each with an id (`E4`, `E5`, ...) that a proposal can cite |
| `propose_fix` | Checks the proposal, reruns it at V1 and records it as the fix only if that run passed |
| `request_human` | Hands the case to a person and ends the session |

The sandbox decides whether a fix works, never the model. `propose_fix` rejects a proposal that cites no evidence chunk it was shown, that does not change the snippet, that changes the command or service, or that keeps less than 60% of the snippet's tokens (the minimal-diff rule, `MIN_SIMILARITY`). Three rejected proposals, or `request_human`, end in `needs_human`. `repair()` returns `fixed`, `needs_human` or `failed` from the state the tool handlers wrote, not from what the model said, and it never raises.

The loop is DocProof's own. A Gemini model can only ask for a function call; the loop is what runs one:

1. One stateless `generateContent` request holds the system instruction, the bug card and every earlier turn. Nothing is kept on the server between requests.
2. The model answers with one or more function calls. `RepairSession.call` refuses any name but the four and any arguments that do not fit the tool, then the handler asks `policy.check`, writes the decision to the audit log and only then acts.
3. The results go back as function responses, and the model's own turn goes back exactly as it came, because it carries the thought signatures the API checks on the next request.
4. The loop stops as soon as a tool has decided (`fixed` or `needs_human`), after 16 turns, or after 300 seconds.

The request that makes "four tools and nothing else" true (`repair.build_config`):

```python
{
    "system_instruction": SYSTEM_PROMPT,     # the whole task; nothing is added to it
    "tools": [{"function_declarations": [...]}],        # the four, and no other kind of tool
    "automatic_function_calling": {"disable": True},    # the SDK never runs anything itself
    "tool_config": {"function_calling_config": {
        "mode": "ANY", "allowed_function_names": ["run_snippet", "search_evidence",
                                                  "propose_fix", "request_human"]}},
}
```

Three things about it:

- **No server-side tool is declared.** Code execution, Google Search, URL context, file search, MCP servers and computer use are each a tool entry of their own; the request has one entry, with function declarations only.
- **Every turn must be a call to one of the four** (`mode: ANY`). A session therefore ends in a tool's decision and never in the model saying it is done. A turn without a call ends the session as `failed`.
- **No sampling parameter is sent.** The current models ignore `temperature`, `top_p` and `top_k`.

Models and prices are in `docproof/agent/gemini.py`, the only module that imports the SDK: `gemini-3.8-flash` repairs, `gemini-3.5-flash-lite` is the cheap-triage arm of the ablation and `gemini-4-carbon` judges equivalence in the backtest. The API reports tokens, not dollars, so the cost of a session is its token counts times a price table read on December 4; a model that is not in the table costs "unknown", never zero.

The session authenticates with `GEMINI_API_KEY` only. The loop is tested with a scripted model, and once through the real SDK over a scripted HTTP transport, which shows the request above on the wire, the key in a header and the thought signatures returned unchanged. Demo cases 1 and 2 were repaired live on December 7 with `gemini-3.6-flash` passed as `--model`: `gemini-3.8-flash` answered 503 that day and `gemini-4-carbon` has no free-tier quota (D-61).

### Where a person steps in

| Point | Trigger | What the person sees |
| --- | --- | --- |
| Human queue | A `doc_bug` from Classify without the parser as a second witness, another class under 0.6, a probability between 0.4 and 0.8 (arms A0 and A1), a low rerank score after one widened query, 3 failed repair attempts, or `intent_p` under 0.7 | The bug card and what the agent tried |
| Version question | A snippet valid for one tool version only (for example `lambda/invoke.rst`, v2-only) | A question: which version does this doc target? |
| Approval prompt | Before pushing a branch, opening a PR, any V3 run or any spend | The diff, its evidence and the verification level; the answer is recorded with who and when |

Approval is a terminal prompt in v0.1.

### Concurrency, retries and limits

- **Scan fan-out.** V0 and V1 runs are independent and run in a worker pool, one container per run, 20-second timeout each. Target: 1,000 commands in under 5 minutes on 4 CPUs (NFR-1).
- **Sessions.** Snippets on one page that depend on each other run in order inside one session (FR-3, P1).
- **SIE calls.** All go through `docproof/sie.py`: retry on 429 honoring `Retry-After`, cache by input hash. The planned fallbacks, the local CPU image or Gemini 3.5 Flash-Lite behind a flag, are not built.
- **Repair.** One agent session per doc bug, at most 3 attempts, sessions independent of each other.
- **Fail closed.** A policy check that crashes denies the call (rule `guard_error`). A SIE or sandbox error never promotes a snippet: it stays at the last level it actually reached.

### CLI entry points

| Command | Drives | Stops before |
| --- | --- | --- |
| `docproof scan` | Steps 1 to 4: ingest (a PDF goes through SIE document-to-markdown), extract, run, triage. `--level V2` also runs what passed V1 against the emulator | Any repair |
| `docproof fix` | Steps 5 to 7: the injection screen, evidence, repair, an independent rerun of each fix (V0, V1, and V2 with `--level V2`) and the intent check. Writes `screen`, `evidence`, `repair`, `fix` and `verify` | Any push or PR |
| `docproof report` | Step 8: `report.json` and `report.md` for a scan or a fix run, with the audit log summarized | n/a |
| `docproof pr` | Step 8: commits the verified fixes to a new branch of a clone, shows the diff and asks for approval, then pushes to the fork and opens the PR there | The push, until a person types "yes" |
| `docproof eval` | Backtest and ablation arms over pinned manifests | n/a |
| `docproof label` | Hand labeling of sampled failures to a CSV | n/a |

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
