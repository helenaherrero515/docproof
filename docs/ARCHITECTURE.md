# Architecture

DocProof is a pipeline with one agentic step. Code and SIE models handle every snippet; a Gemini agent handles only confirmed doc bugs, and each of its actions passes through the safety layer.

How the stages are sequenced, gated and retried at run time is in [ORCHESTRATION.md](ORCHESTRATION.md). The record that flows between them is in [DATA_MODEL.md](DATA_MODEL.md).

## Pipeline

Eight steps, one gate, one safety layer.

```mermaid
flowchart LR
    ingest[1 Ingest] --> extract[2 Extract facts]
    extract --> run[3 Run V0 to V2]
    run --> triage{4 Triage gate}
    triage -- doc bug --> retrieve[5 Retrieve evidence]
    triage -- unsure --> human[Human queue]
    triage -- not a doc bug --> report
    retrieve --> repair[6 Repair agent]
    repair --> verify[7 Verify]
    verify -- failed, attempts left --> repair
    verify -- low confidence --> human
    verify --> report[8 Report and PR]

    subgraph safety[Safety layer]
        policy[policy.yaml] --- guard[Tool dispatcher] --- audit[Audit log] --- approval[Approval prompt]
    end
    repair -.every tool call.-> safety
    report -.push and PR.-> safety
```

Triage is the gate: with perfect triage, the pilot's 800 commands would send 10 to the agent instead of 80.

| Step | Package | Runs on | What it does |
| --- | --- | --- | --- |
| 1 Ingest | `docproof.ingest` | Code, SIE Docling for PDF | Reads Markdown, MDX, RST, notebooks and PDF; emits one inventory entry per code block with file, line and language |
| 2 Extract facts | `docproof.extract` | SIE GLiNER2, bashlex, regex | Fills the snippet record: kind, prerequisites, placeholders, expected output, target version |
| 3 Run | `docproof.sandbox` | Docker | Executes each snippet at V0, V1 and V2; captures exit code, output, warnings and duration |
| 4 Triage | `docproof.triage` | Rules, SIE Classify, the run's own outcome | Sorts each failure into one of six classes with a score; only doc bugs go on, and a Classify `doc_bug` only when the CLI's parser also rejected the command (D-70) |
| 5 Retrieve | `docproof.retrieve` | AWS service models; SIE BGE-M3, SPLADE++, Qwen3 reranker | Returns the top 3 chunks of help text, service model or changelog for a failure |
| 6 Repair | `docproof.agent` | Gemini 3.8 Flash through the Gemini API, with function calling | Proposes a minimal diff, at most 3 attempts, using four allowlisted tools |
| 7 Verify | `docproof.verify` | Sandbox, SIE Decide | Reruns the fix, compares output shape, checks the fix still matches the prose |
| 8 Report | `docproof.report` | Code | JSON, Markdown and HTML reports; branch and PR in a fork after approval |

The evaluation harness (`docproof.eval`) drives the same pipeline over pinned corpora. See [EVALUATION.md](EVALUATION.md).

## Verification levels

Verification levels give every fix an honest label. A PR never claims more than the level it reached.

| Level | What it proves | How | Cost per snippet |
| --- | --- | --- | --- |
| V0 Parses | Valid syntax | Shell parser, `python -m py_compile`, JSON and YAML parsers | Milliseconds |
| V1 Accepted | The tool accepts the call: commands, options, schema-valid values, importable names | CLI against a dead endpoint with networking off; Python imports and signature binding | About 0.3 seconds |
| V2 Executes | It runs and the output matches the documented shape | Moto or LocalStack inside the sandbox | Seconds |
| V3 Real | It works against the real service | Only after a person approves, under a spend cap | Real money |

How V1 works for the AWS CLI: each command runs as an argument list (no shell) with `--endpoint-url` aimed at a closed local port. If the CLI accepts the command, the only error is "Could not connect to the endpoint URL". Anything else is a rejection before a request could leave the machine. botocore adds host prefixes for some APIs (the omics call went to `analytics-127.0.0.1`), so a dead endpoint alone is not a network guarantee and the container also runs with networking off.

A free extra check at V1: compare the documented output keys with the service model's output shape. In the omics case the documented output shows `name`, but the CreateShare response field is `shareName`.

## Stack

| Part | Choice | Notes |
| --- | --- | --- |
| Language | Python 3.12 target (3.11 minimum) | |
| Repair model | `gemini-3.8-flash`; `gemini-4-carbon` for equivalence judging; `gemini-3.5-flash-lite` as the A1 triage baseline | Set in `docproof/agent/gemini.py`; `--model` overrides the repair model |
| Agent runtime | DocProof's own loop over the Gemini API (`google-genai`, stateless `generateContent`): four function declarations, the SDK's automatic function calling off, every call dispatched by `RepairSession.call` | No server-side tool is declared, so there is nothing the model can run by itself |
| SIE | `sie-sdk`, `SIEClient()` reads `SIE_API_KEY`; one thin client in `docproof/sie.py` with retries, 429 backoff and caching | US-region key; local CPU image for models missing on Serverless |
| AWS emulator | Moto server on port 5000 | LocalStack optional (needs an auth token) |
| Sandbox | Docker, one container per run, dummy credentials | Image in `docker/sandbox.Dockerfile` |
| Shell parsing | bashlex, with a shlex fallback | Replaces the pilot's regex handling, which misread a pipe without spaces, a `>` inside a quoted string, and quoted `$` and backticks |

Constraints and fallbacks for each choice are in [RESEARCH.md](RESEARCH.md#4-the-stack-exists-with-three-constraints-to-plan-around).

## Repository layout

```
docproof/
  cli.py           scan | fix | eval | label
  sie.py           one thin SIE client: retries, 429 backoff, caching
  schemas/         snippet.schema.json
  ingest/          markdown.py, rst.py, notebook.py, pdf.py (SIE Docling)
  extract/         facts.py (SIE GLiNER2), shell.py (bashlex)
  sandbox/         runner.py, levels.py (V0 to V2), fixtures.py, moto.py
  triage/          rules.py, classify.py (SIE Classify; Decide until D-70)
  retrieve/        index.py (BGE-M3 and SPLADE), rerank.py, sources/aws.py
  agent/           gemini.py (the Gemini API), repair.py (the session loop), tools.py,
                   policy.py, audit.py, approval.py
  verify/          rerun.py, intent.py (SIE Decide), shape.py
  report/          json_report.py, html.py, pr.py
  eval/            manifests/, label.py, backtest.py, ablate.py, metrics.py
policy.yaml        the single list of what the agent may do
docker/            sandbox.Dockerfile
pilot/             the pilot scripts and their raw results (reference, not imported)
tests/golden/      the 21 commands the pilot rejected
audit/             actions.jsonl is written here at run time
docs/              this folder
```

## Module boundaries

Dependencies point one way, left to right along the pipeline. A package may import from packages to its left and from `docproof.sie`; it never imports from a package to its right.

```
ingest -> extract -> sandbox -> triage -> retrieve -> agent -> verify -> report
                                                                  eval drives all of them
```

- **The snippet record is the only contract between stages.** A stage reads the record, adds its own section and passes it on. No stage reaches into another stage's internals.
- **`docproof.sie` is the only module that talks to SIE.** Everything else calls it, so retries, rate limits and caching live in one place.
- **`docproof.agent.gemini` is the only module that imports the Gemini SDK.** The session loop and the ablation arms call it.
- **`docproof.sandbox` is the only module that executes snippet code.** The agent reaches it through the `run_snippet` tool, never directly.
- **`docproof.agent.policy` is the only place a tool call is allowed or denied.** Every tool handler calls `policy.check` before it acts, and so does the rerun of a fix.
- **The repo stores manifests, never copies of the docs.** Corpora are checked out into `corpora/`, which is gitignored.

## What gets indexed for retrieval

- **AWS CLI:** help text per operation, generated offline; botocore service models (operation names, parameters, min and max lengths); the v1 to v2 migration guide; the changelog. One chunk per operation and one per changelog entry. Recent CLI v1 builds ship botocore inside the `awscli` package (`awscli/botocore`), so the service models load from there.
- **Python libraries:** docstrings, changelogs and migration guides, chunked by symbol.
