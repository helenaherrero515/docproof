# DocProof

- **Workflow:** Course authors, technical writers and DevRel engineers keep the code in their docs and eBooks working. Today they learn a snippet broke when a reader complains, then rerun commands and dig through changelogs by hand.
- **Input:** A docs source (Markdown, MDX, RST, notebooks or a PDF eBook) plus the tool versions the docs must work with, for example AWS CLI v2.
- **Action:** The agent pulls out every runnable snippet, runs it in a sandbox (AWS calls go to an emulator), diagnoses each failure, finds the current API, patches the snippet, reruns it and opens a PR. Anything unsafe or unverifiable waits for a person.
- **Proof:** Every fix ships with a before-and-after run log and a stated verification level. A backtest runs old docs against today's tools and scores the agent's fixes against the fixes maintainers actually made.

Superlinked has permission to republish this project as an example.

DocProof is a Track 2 (Agentic Engineering) entry for the Superlinked x GeekRoom Infer-a-Thon. DocProof is a working name.

## Demo video

[![DocProof demo video](docs/media/demo-thumbnail.jpg)](https://github.com/helenaherrero515/docproof/releases/download/demo-video/DocProof-demo-final.mp4)

**[Watch the four-minute demo](https://github.com/helenaherrero515/docproof/releases/download/demo-video/DocProof-demo-final.mp4)** (MP4, 1080p, 84 MB). It opens with why docs break, then shows the December 7 run on AWS's own docs: the scan and its triage, the omics and Lake Formation fixes with their V1 reruns and prose checks, the 2019 PDF tutorial sent to a person, the planted `curl ... | sh` line kept from the agent, the `lambda/invoke.rst` page that only CLI v2 accepts, and the measured numbers. Every product screen and terminal output in it comes from a real run. The narration is a local Kokoro voice, and the video was built with [HyperFrames](https://github.com/heygen-com/hyperframes).

## Status

**Every stage and the evaluation harness are built, and the demo steps have run live once, on December 7.** `docproof scan` ingests RST, Markdown, notebooks and PDF, runs every AWS CLI command at V1 in a locked-down Docker container (and at V2 against the Moto emulator), triages the failures with rules that read the AWS service models, and checks documented output against them. With `--fixtures` it first writes the files a command reads from the blocks on the same page; with `--also-target` it runs each command under a second CLI version and flags the ones that work under only one. It also flags retired Claude model ids and names their replacements. `docproof fix` hands each confirmed doc bug to a Gemini agent that has four tools and no shell, with evidence from the SIE index and reranker, and records a fix only when an independent rerun passes. `docproof report` writes JSON, Markdown and a static HTML page, `docproof pr` opens a PR in a fork after a person types "yes", and `docproof eval` computes every metric with its interval, runs the ablation arms and rewrites the table below. The live run used `gemini-3.6-flash`, because the default repair model was overloaded that day. In that run, one fix passed at V1 and its prose check (lakeformation). The omics fix passed at V1, but its prose check was unsure, and case 3's doc bug got an unsure Decide score, so the thresholds sent both to a person. The audit log of that run is [`audit/sample-live-run.jsonl`](audit/sample-live-run.jsonl). Each functional requirement, with how it was checked, is listed in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md#functional-requirements-december-7).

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

Every SIE call goes through `docproof/sie.py` and every Gemini call through `docproof/agent/gemini.py`. The table gives the defaults. On December 7 `gemini-3.8-flash` answered 503 and `gemini-4-carbon` has no free-tier quota, so the live demo repaired with `gemini-3.6-flash`, and the evaluation ran repair and judge on `gemini-3.5-flash-lite` (D-61, D-69). `pytest -m sie -rs` and `pytest -m gemini -rs` check each model once keys are set.

## Safety

The agent's permissions are one file, [`policy.yaml`](policy.yaml). Destructive commands are denied, pushes and PRs wait for a person, every tool call is logged to `audit/actions.jsonl`, and every guard fails closed. See [docs/SAFETY.md](docs/SAFETY.md).

## Closest product

Mintlify Autopilot drafts doc updates when your own merged code changes. DocProof handles what it does not: docs whose breakage comes from upstream tools, PDF eBooks, and fixes that are verified by running them.

## Results

`docproof eval` writes this table from the scan, the hand labels, the backtest pairs and the reviews, and replaces it here with `--readme README.md`. The method is in [docs/EVALUATION.md](docs/EVALUATION.md). What the December 7 run measured:

- **Triage, 70 of 72.** The shipped triage (rules, then SIE) against 72 labels taken from the pilot's hand triage (D-68). The rules were written while reading these same pilot failures, so this is an in-sample figure, not a held-out one. The 200 fresh hand labels the plan calls for are not made.
- **Repair, arm A0: 25 of 31 attempted doc bugs fixed and verified at V1**, on 106 failures: the 96 branch-drift pairs and 10 failures drawn from the scan (`--limit 10`). Of the backtest fixes it produced, 14 of 24 match what the maintainers did, by the canonical test or the judge. About $0.004 per verified fix. Repair and judge ran on `gemini-3.5-flash-lite`, the free-tier model with quota left that day (D-69).
- **Arms A1 and A2 are not measured.** The free tier's daily quota for that model ran out during A0, so A1's triage calls and every A2 repair session were refused. The notes under the arm table give the counts. Both need a rerun on another day or with billing.
- The top table reads the scan records, which have not been through `docproof fix`, so its fix rows say "not measured"; the repair figures are A0's.

The answer key for maintainer agreement: of the 1,696 example commands that differ between the AWS CLI's v1 and v2 branches and run on both, 96 fail V1 on the v1 side only, and in 91 of them the maintainers' v2 version also runs under v1. On those 91, the reranked top 3 chunks hold the operation the fix calls, and every option it adds, 88 times (FR-6, `python -m docproof.eval.retrieval`, with the service models, the changelog and the migration notes indexed).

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

## Getting started

Requires Python 3.11 or later (3.12 recommended) and Docker.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
docker build -f docker/sandbox.Dockerfile -t docproof-sandbox .
docproof scan path/to/docs --target awscli==1.46.3 --out scan.jsonl
```

`scan` writes one JSON record per code block, with the run result and triage class on each command, and prints the counts. `docproof fix scan.jsonl` then repairs what triage sent to repair; it needs the `agent` extra and `GEMINI_API_KEY`, uses SIE for evidence when `SIE_API_KEY` is set, and never pushes or opens a PR.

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

## Layout

```
docproof/      the package: ingest, extract, sandbox, triage, retrieve, agent, verify, report, eval
policy.yaml    what the agent may do
docker/        sandbox image
pilot/         pilot scripts and raw results
tests/golden/  the 21 commands the pilot rejected
docs/          PRD, research, architecture, orchestration, plan
```

## Docs

Start at [docs/README.md](docs/README.md). Contributors and coding agents: read [AGENTS.md](AGENTS.md) first.

## License

[MIT](LICENSE)
