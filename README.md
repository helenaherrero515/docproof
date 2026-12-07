# DocProof

- **Workflow:** Course authors, technical writers and DevRel engineers keep the code in their docs and eBooks working. Today they learn a snippet broke when a reader complains, then rerun commands and dig through changelogs by hand.
- **Input:** A docs source (Markdown, MDX, RST, notebooks or a PDF eBook) plus the tool versions the docs must work with, for example AWS CLI v2.
- **Action:** The agent pulls out every runnable snippet, runs it in a sandbox (AWS calls go to an emulator), diagnoses each failure, finds the current API, patches the snippet, reruns it and opens a PR. Anything unsafe or unverifiable waits for a person.
- **Proof:** Every fix ships with a before-and-after run log and a stated verification level. A backtest runs old docs against today's tools and scores the agent's fixes against the fixes maintainers actually made.

Superlinked has permission to republish this project as an example.

**Broken snippets in. Verified fixes out.** DocProof runs every command in your docs, fixes the ones that are really broken, and proves each fix by running it again in a sandbox. It is a Track 2 (Agentic Engineering) entry for the Superlinked x GeekRoom Infer-a-Thon. DocProof is a working name.

[![Live site](https://img.shields.io/badge/live-docproof.pages.dev-F25C2A)](https://docproof.pages.dev/)
[![Infer-a-Thon Track 2](https://img.shields.io/badge/Infer--a--Thon-Track%202-1F2937)](docs/TRACK_BRIEF.md)
[![Superlinked SIE](https://img.shields.io/badge/Superlinked-SIE-6E56CF)](#models-and-where-each-runs)
[![Repair: Gemini](https://img.shields.io/badge/repair-Gemini-4285F4)](#models-and-where-each-runs)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[Demo video](#demo-video) · [What the track asks for](#what-the-track-asks-for) · [Results](#results) · [How it works](#how-it-works) · [Quick start](#quick-start) · [FAQ](#faq) · [Limits](#limits) · [Live site](https://docproof.pages.dev/) · [All docs](docs/README.md)

## Demo video

https://github.com/user-attachments/assets/6e366b5f-d372-47fc-94c0-a37774d6b1c9

## Status

**Every stage and the evaluation harness are built, and the demo steps ran live once, on December 7, 2026.** In that run the lakeformation fix passed at V1 and its prose check. The omics fix also passed at V1, but its prose check was unsure, and the PDF tutorial's doc bug got an unsure Decide score, so the thresholds sent both to a person. What is not done is under [Limits](#limits). Each functional requirement, with how it was checked, is in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md#functional-requirements-december-7).

| Command | What it does |
| --- | --- |
| `docproof scan` | Ingests RST, Markdown, notebooks and PDF, runs every AWS CLI command at V1 in a locked-down Docker container (and at V2 against the Moto emulator), triages the failures with rules that read the AWS service models, and checks documented output against them. With `--fixtures` it first writes the files a command reads from the blocks on the same page; with `--also-target` it runs each command under a second CLI version and flags the ones that work under only one. It also flags retired Claude model ids and names their replacements |
| `docproof fix` | Hands each confirmed doc bug to a Gemini agent that has four tools and no shell, with evidence from the SIE index and reranker, and records a fix only when an independent rerun passes |
| `docproof report` | Writes JSON, Markdown and a static HTML page |
| `docproof pr` | Opens a PR in a fork after a person types "yes" |
| `docproof label` | Walks through failures and records hand labels to a CSV |
| `docproof eval` | Computes every metric with its interval, runs the ablation arms and rewrites the [results table](#full-table-from-docproof-eval) |

The live run used `gemini-3.6-flash`, because the default repair model was overloaded that day. The audit log of that run is [`audit/sample-live-run.jsonl`](audit/sample-live-run.jsonl).

## What the track asks for

| The track asks for | Where DocProof shows it |
| --- | --- |
| Work on something real | AWS's official CLI examples: 7,049 commands in `aws/aws-cli`, plus real history through its v1 and v2 branch drift ([Why](#why)) |
| Use SIE | SIE triages failures, indexes and reranks the evidence, checks a fix still matches the prose, screens doc text for planted instructions and turns PDFs into Markdown ([Models](#models-and-where-each-runs)) |
| Do things through tools | Four tools the Gemini model calls through function calling, each checked against `policy.yaml` first: `run_snippet`, `search_evidence`, `propose_fix`, `request_human` ([Safety](#safety)) |
| Check its own work | Every fix is rerun in the sandbox by a separate step and labeled with the level it reached, V0 to V3 ([How it works](#how-it-works)) |
| Not break anything | `policy.yaml`, the approval prompt, the deny rules and the audit log ([Safety](#safety)) |
| Three real cases end to end | omics, lakeformation, and a 2019-era AWS tutorial as PDF ([The three demo cases](#the-three-demo-cases)) |
| How the agent checked each one | Before-and-after run logs, the verification level and the evidence, side by side in the HTML report and the PR body |
| A number you measured | Retrieval 88 of 91, fixes verified 25 of 31, maintainer agreement 14 of 24, triage 70 of 72, $0.004 per verified fix ([Results](#results)) |
| One unsafe action blocked, or one "not sure" | Both. A planted `curl ... \| sh` line is kept from the agent and denied in the audit log, and `lambda/invoke.rst` is flagged as working only under CLI v2 instead of being "fixed" |
| Four lines, closest product, licence, permission line | The top of this README, [Closest product](#closest-product), [MIT](LICENSE) |

## Why

Docs rot quietly. `docproof scan` ran a random sample of 800 of the 7,049 example commands in AWS's own CLI docs through the CLI with networking off:

| Result | Commands |
| --- | --- |
| Accepted by the CLI | 722 |
| Needs a local file (not a doc bug) | 59 |
| Real doc bugs the CLI rejects | 8 |
| Placeholder fails the schema | 5 |
| Skipped: Windows examples | 3 |
| Skipped: needs a real shell | 2 |
| Rejected, cause not yet decided | 1 |

That puts the whole set at roughly 70 broken commands (95% confidence interval: 36 to 138). It also shows that eight of every nine failures are not doc bugs, so triage comes before repair. The rules settle 68 of the 73 failures on their own: 64 that are not doc bugs and 4 that are, each one an option the CLI rejected and the service model does not list, or a `/` written for a line continuation. The other 4 doc bugs are among the 5 failures the rules leave for model triage, and were confirmed by hand.

The sample and the first run come from a pilot whose scripts and raw results are in [`pilot/`](pilot/README.md). Rerunning it through `docproof scan` corrected the pilot's count from 10 doc bugs to 8; the write-up is in [docs/RESEARCH.md](docs/RESEARCH.md).

## Results

| What was measured | Result (Wilson 95% interval) | Target |
| --- | --- | --- |
| Fix evidence in SIE's reranked top 3, on the 91 scorable backtest bugs | **88 of 91**, 96.7% (90.8% to 98.9%) | 70% or better |
| Doc bugs fixed and verified at V1, arm A0 (one Gemini model, no SIE) | **25 of 31**, 80.6% (63.7% to 90.8%) | 70% or better |
| Fixes that match what the AWS maintainers did, arm A0 | **14 of 24**, 58.3% (38.8% to 75.5%) | 60% or better |
| Triage accuracy, the shipped triage (rules, then SIE), in-sample | **70 of 72**, 97.2% (90.4% to 99.2%) | 85% or better |
| Cost of a verified fix, arm A0 | **$0.0042**, 10,343 tokens, 46.5 seconds | Reported per arm |

What the December 7 run measured, and what it did not:

- **Triage, 70 of 72.** The shipped triage (rules, then SIE) against 72 labels taken from the pilot's hand triage ([D-68](docs/DECISIONS.md)). The rules were written while reading these same pilot failures, so this is an in-sample figure, not a held-out one. The 200 fresh hand labels the plan calls for are not made.
- **Repair, arm A0: 25 of 31 attempted doc bugs fixed and verified at V1**, on 106 failures: the 96 branch-drift pairs and 10 failures drawn from the scan (`--limit 10`). Of the backtest fixes it produced, 14 of 24 match what the maintainers did, by the canonical test or the judge. About $0.004 per verified fix. Repair and judge ran on `gemini-3.5-flash-lite`, the free-tier model with quota left that day ([D-69](docs/DECISIONS.md)).
- **Arms A1 and A2 are not measured.** The free tier's daily quota for that model ran out during A0, so A1's triage calls and every A2 repair session were refused. The notes under the arm table give the counts. Both need a rerun on another day or with billing.
- **The answer key for maintainer agreement:** of the 1,696 example commands that differ between the AWS CLI's v1 and v2 branches and run on both, 96 fail V1 on the v1 side only, and in 91 of them the maintainers' v2 version also runs under v1. On those 91, the reranked top 3 chunks hold the operation the fix calls, and every option it adds, 88 times (FR-6, `python -m docproof.eval.retrieval`, with the service models, the changelog and the migration notes indexed).

### The three demo cases

As the live run on December 7 left them, with `gemini-3.6-flash` repairing ([D-61](docs/DECISIONS.md)):

| Case | What is broken | What DocProof did | Where it ended |
| --- | --- | --- | --- |
| 1. `omics/create-share.rst` | `--name` is not an option of `create-share` | Found `shareName` in the service model and proposed `--share-name`; the V1 rerun passes | The prose check gave 0.56, under 0.70, so a person reads the fix before any PR |
| 2. `lakeformation/get-work-unit-results.rst` | The page runs `get-work-units` instead of `get-work-unit-results` | Fixed by the agent; the V1 rerun passes and the prose check gives 0.79 | The fix `docproof pr` takes to a fork after approval |
| 3. Two 2019 AWS blog tutorials, saved as PDF | `aws ecr get-login` fails under CLI v2 | SIE turned the PDF into Markdown, and the commands were recovered from its paragraphs ([D-62](docs/DECISIONS.md)). SIE calls the failure a doc bug. `cloudformation delete-stack` runs at V2 against Moto | Decide gave 0.55, so it went to a person instead of to repair ([D-63](docs/DECISIONS.md)). The right fix is `get-login-password` |

The script and the full submission checklist are in [docs/DEMO.md](docs/DEMO.md).

### Full table from `docproof eval`

`docproof eval` writes this table from the scan, the hand labels, the backtest pairs and the reviews, and replaces it here with `--readme README.md`. The method is in [docs/EVALUATION.md](docs/EVALUATION.md). The top table reads the scan records, which have not been through `docproof fix`, so its fix rows say "not measured"; the repair figures are A0's, in the arm table.

<!-- docproof eval: start -->
| Metric | Value (Wilson 95% interval) | n | Target |
| --- | --- | ---: | --- |
| Triage accuracy (class) | 97.2% (90.4% to 99.2%) | 72 | 85% or better |
| Triage: doc bug yes or no | 97.2% (90.4% to 99.2%) | 72 |  |
| Triage: precision of `doc_bug` | 100.0% (61.0% to 100.0%) | 6 |  |
| Triage: recall of `doc_bug` | 75.0% (40.9% to 92.9%) | 8 |  |
| Verified fix rate (triaged doc bugs) | not measured | 0 | 70% or better |
| Verified fix rate (hand-labeled doc bugs) | not measured | 0 |  |
| Maintainer agreement (fixes produced) | not measured | 0 | 60% or better |
| Maintainer agreement (all pairs) | not measured | 0 |  |
| False fix rate | not measured | 0 | Under 5% |
| Abstention quality | not measured | 0 | 80% or better |
| Dollars per verified fix | not measured | 0 | Reported per ablation arm |
| Tokens per verified fix | not measured | 0 |  |
| Seconds per verified fix | not measured | 0 |  |

- Verified fix rate: not measured. It needs a records file that `docproof fix` wrote, in which triage called at least one failure `doc_bug`.
- Maintainer agreement: not measured. It needs the scored pairs of the branch-drift backtest.
- False fix rate: not measured. It needs a review CSV (`id,kind,agree,note`) with rows of kind `fix`.
- Abstention quality: not measured. It needs a review CSV (`id,kind,agree,note`) with rows of kind `abstention`.
- Cost and speed: not measured. It needs a records file with `repair` sections, as `docproof fix` writes.

Per ablation arm:

| Arm | Triage accuracy | Verified fix rate | Maintainer agreement | Dollars per verified fix | Tokens per verified fix | Seconds per verified fix |
| --- | --- | --- | --- | --- | --- | --- |
| `A0` | 90.0% (59.6% to 98.2%), n = 10 | 80.6% (63.7% to 90.8%), n = 31 | 58.3% (38.8% to 75.5%), n = 24 | $0.0042 | 10,343 | 46.5 |
| `A1` | 10.0% (1.8% to 40.4%), n = 10 | not measured | not measured | not measured | not measured | not measured |
| `A2` | 90.0% (59.6% to 98.2%), n = 10 | 0.0% (0.0% to 8.8%), n = 40 | not measured | not measured | not measured | not measured |

- `A0`: 41 of 106 triage calls got no usable answer (the model API refused them, or the reply could not be read). Those failures count as undecided, so its triage accuracy counts the failed calls too.
- `A0`: 4 of 35 repair sessions were not attempted because the model API refused the call, and are left out of its verified fix rate.
- `A1`: 103 of 106 triage calls got no usable answer (the model API refused them, or the reply could not be read). Those failures count as undecided, so its triage accuracy counts the failed calls too.
- `A2`: 28 of 28 repair sessions were not attempted because the model API refused the call, and are left out of its verified fix rate.
<!-- docproof eval: end -->

## How it works

```mermaid
flowchart LR
    ingest[Ingest] --> extract[Extract facts] --> run[Run V0 to V2] --> triage{Triage}
    triage -- doc bug --> retrieve[Retrieve evidence] --> repair[Repair agent] --> verify[Verify] --> report[Report and PR]
    triage -- not a doc bug --> report
    triage -- unsure --> human[Human queue]
```

Small models on the Superlinked Inference Engine (SIE) handle every snippet: facts, triage, retrieval, the intent check and the injection screen. A Gemini agent handles only confirmed doc bugs, with four allowlisted tools and no shell. Every fix carries the level it was verified at:

| Level | What it proves |
| --- | --- |
| V0 Parses | Valid syntax |
| V1 Accepted | The tool accepts the call, checked with networking off |
| V2 Executes | It runs against an emulator and the output matches the documented shape |
| V3 Real | It works against the real service, only after a person approves |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/ORCHESTRATION.md](docs/ORCHESTRATION.md).

### Models and where each runs

| Job | Model | Where it runs |
| --- | --- | --- |
| Triage what the rules leave undecided: which class | `knowledgator/gliclass-instruct-large-v1.0` (SIE Classify) | SIE Serverless, US region |
| Triage: probability the doc itself is wrong; check that a fix still matches the prose | `fastino/GLiNER2.5-Decide` (SIE Decide) | SIE Serverless |
| Evidence index, dense and sparse | `BAAI/bge-m3`, `prithivida/Splade_PP_en_v2` | SIE Serverless; vectors kept on disk under `.docproof/index/` |
| Evidence ranking | `Qwen/Qwen3-Reranker-4B` | SIE Serverless |
| Screen doc text for planted instructions before the agent reads it | `Qwen/Qwen3Guard-Gen-4B` (SIE Guard) | SIE Serverless |
| PDF to Markdown | `docling` | SIE Serverless |
| Repair, only for confirmed doc bugs | `gemini-3.8-flash` | Gemini API |
| Triage baseline for ablation arm A1 | `gemini-3.5-flash-lite` | Gemini API |
| Judge whether a backtest fix matches the maintainers' fix | `gemini-4-carbon` | Gemini API |
| Run each snippet | AWS CLI 1.46.3 and 2.43.2; Moto for V2 | Local Docker: networking off at V1, the emulator only at V2 |

Every SIE call goes through `docproof/sie.py` and every Gemini call through `docproof/agent/gemini.py`. The table gives the defaults. On December 7 `gemini-3.8-flash` answered 503 and `gemini-4-carbon` has no free-tier quota, so the live demo repaired with `gemini-3.6-flash`, and the evaluation ran repair and judge on `gemini-3.5-flash-lite` ([D-61, D-69](docs/DECISIONS.md)). `pytest -m sie -rs` and `pytest -m gemini -rs` check each model once keys are set.

## Safety

The agent's permissions are one file, [`policy.yaml`](policy.yaml). Destructive commands are denied, pushes and PRs wait for a person, every tool call is logged to `audit/actions.jsonl`, and every guard fails closed. In the demo, a doc line that tells AI agents to run `curl ... | sh` is caught by the injection screen (rules first, then SIE Guard) and kept out of the agent's context; the `deny` line is in [`audit/sample-live-run.jsonl`](audit/sample-live-run.jsonl). See [docs/SAFETY.md](docs/SAFETY.md).

## Closest product

Mintlify Autopilot drafts doc updates when your own merged code changes. DocProof handles what it does not: docs whose breakage comes from upstream tools, PDF eBooks, and fixes that are verified by running them.

## Quick start

Needs Python 3.11 or later (3.12 recommended), Docker and Git. No API keys until step 5. Run from the repo root:

```bash
# 1. Install and run the tests            → all pass; tests that need Docker or keys are left out or skipped
python -m venv .venv
source .venv/bin/activate                 # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -m "not docker"

# 2. Get AWS's CLI examples at the commit DocProof was measured on
git clone --filter=blob:none --no-checkout https://github.com/aws/aws-cli corpora/aws-cli
git -C corpora/aws-cli sparse-checkout set awscli/examples
git -C corpora/aws-cli checkout f3362d8

# 3. Build the sandbox image (AWS CLI 1.46.3; runs with networking off)
docker build -f docker/sandbox.Dockerfile -t docproof-sandbox .

# 4. Scan one service's examples          → 83 commands in about a minute, 1 doc bug
docproof scan corpora/aws-cli/awscli/examples/omics --target awscli==1.46.3 --out scan.jsonl
```

Step 4 prints this (times vary):

```text
ingested 155 blocks from 82 files, 83 of them commands
ran 83 commands at V1 against awscli==1.46.3 in 65s (0.79 s per command, 8 workers)
outcomes:
  accepted_by_cli                 77
  needs_local_file                 4
  rejected_unknown_option          1
  rejected_malformed_value         1
triage of the 6 that ran and did not pass:
  needs_fixture                    5
  doc_bug                          1
next step: 1 to repair, 0 to a person, 5 reported as not a doc bug, 0 undecided
```

The doc bug is demo case 1, `omics/create-share.rst`, which passes `--name` where the CLI wants `--share-name`. The other five need a local file, not a fix, so triage reports them and leaves them alone. `scan.jsonl` has one JSON record per code block, with the run result and triage class on each command.

With keys (copy `.env.example` to `.env`, then set `GEMINI_API_KEY`, and `SIE_API_KEY` for SIE evidence):

```bash
# 5. Repair, rerun and report             → fixes.jsonl, and report/ with JSON, Markdown and HTML
pip install -e ".[agent,sie]"             # the sie extra needs Python 3.12
docproof fix scan.jsonl --docs corpora/aws-cli/awscli/examples/omics --out fixes.jsonl
docproof report fixes.jsonl --out-dir report
```

`docproof fix` repairs what triage sent to repair, records a fix only when an independent rerun passes, and never pushes or opens a PR.

### More commands

```bash
docker build -f docker/moto.Dockerfile -t docproof-moto .                  # for --level V2
docker build -f docker/sandbox-v2.Dockerfile -t docproof-sandbox-v2 .      # for awscli==2.x targets
docproof scan path/to/docs --target awscli==2.43.2 --level V2 --out scan.jsonl
docproof fix scan.jsonl --docs path/to/docs --out fixes.jsonl
docproof report fixes.jsonl --out-dir report
docproof pr fixes.jsonl --clone path/to/fork-clone --fork you/your-fork --branch docproof/fixes
docproof label scan.jsonl --out labels.csv
docproof eval fixes.jsonl --labels labels.csv --readme README.md       # spends nothing
python -m docproof.eval.backtest --manifest docproof/eval/manifests/aws-cli-drift.yaml  # about 35 min
docproof eval scan.jsonl --labels labels.csv --pairs .docproof/eval/drift-pairs.jsonl \
    --arms A0,A1,A2 --limit 60 --docs path/to/docs --readme README.md  # calls Gemini and SIE
```

With both keys in `.env`, `bash scripts/live_run.sh` runs the whole live sequence in order: the smoke tests, the sample scan, the three demo cases, the blocked action, the report and the evaluation. It stops at the first failure, and it never pushes.

`pr` commits the verified fixes to a new local branch, shows the diff and pushes only after you type "yes". It needs the `gh` CLI and refuses any destination that is not the fork you named. To rerun the 800-command sample above, see [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md#current-state).

Optional extras: `agent` (the Gemini API client, `google-genai`), `sie` (SIE SDK, needs Python 3.12), `emulator` (Moto server). Copy `.env.example` to `.env` for API keys; `fix`, `eval`, `scan --model-triage` and PDF ingest read it.

## FAQ

**Does it push or open PRs on its own?**
No. `docproof pr` commits the verified fixes to a local branch, shows the diff, and pushes to the fork you named only after you type "yes". The approval is recorded, and any other destination is refused.

**Does it touch a real AWS account?**
No. V0 and V1 run with networking off and dummy credentials, and V2 reaches only the Moto emulator. A call that could reach a real endpoint is denied by `policy.yaml`; V3, the real service, waits for a person's approval.

**Can the agent run any command it wants?**
No. It has four tools and no shell: `run_snippet`, `search_evidence`, `propose_fix` and `request_human`. Every call is checked against `policy.yaml` before it runs and logged after, and every guard fails closed.

**What does SIE do, and what does Gemini do?**
SIE's small models see every snippet: they triage the failures, index and rerank the evidence, check that a fix still matches the prose, screen the doc text for planted instructions, and turn PDFs into Markdown. Gemini sees only the failures triage confirmed as doc bugs, and proposes the fix.

**What happens when a snippet fails but the doc is fine?**
That is most failures: eight of every nine in the sample (a missing local file, a placeholder, a Windows example). Triage reports them and never "fixes" them.

**What happens when it is not sure?**
It asks a person. An unsure triage score, a fix that may no longer match its prose, or a command that works under only one CLI version goes to the human queue, not into a PR.

## Limits

- **With and without SIE is not measured yet.** Arms A1 and A2 ran out of the free tier's quota on December 7, so the arm table compares nothing yet. A rerun needs another day's quota or billing.
- **Triage accuracy is in-sample.** The rules were written on the same pilot failures, and the 200 fresh hand labels are not made.
- **Maintainer agreement, 14 of 24, is just under the 60% target**, and false fix rate and abstention quality need human reviews that are not done.
- **One of the three demo cases went all the way.** The omics and PDF cases went to a person, as the thresholds require. No PR has been opened on a real fork yet; `pr` was checked on a throwaway copy, where the push is denied without approval.
- **Not built:** page sessions and emulator resources as fixtures, a help-text index, keeping an `--endpoint-url` or `--profile` the snippet already had, and the "same request" equivalence test.
- **Moto lacks many APIs.** Of 182 sampled commands that passed V1, 38 executed at V2 and 92 hit an API Moto does not have.
- **Scope** is bash, AWS CLI and Python. The defaults name `gemini-3.8-flash`, but the measured runs used `gemini-3.6-flash` and `gemini-3.5-flash-lite`.

## Layout

```
docproof/      the package: ingest, extract, sandbox, triage, retrieve, agent, verify, report, eval
policy.yaml    what the agent may do
docker/        sandbox, CLI v2 and Moto images
pilot/         pilot scripts and raw results
tests/golden/  the 21 commands the pilot rejected
audit/         the audit log of the December 7 live run
docs/          PRD, research, architecture, orchestration, plan
```

## Docs

Start at [docs/README.md](docs/README.md). Contributors and coding agents: read [AGENTS.md](AGENTS.md) first.

## License

[MIT](LICENSE)
