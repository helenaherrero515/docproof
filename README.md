# DocProof

- **Workflow:** Course authors, technical writers and DevRel engineers keep the code in their docs and eBooks working. Today they learn a snippet broke when a reader complains, then rerun commands and dig through changelogs by hand.
- **Input:** A docs source (Markdown, MDX, RST, notebooks or a PDF eBook) plus the tool versions the docs must work with, for example AWS CLI v2.
- **Action:** The agent pulls out every runnable snippet, runs it in a sandbox (AWS calls go to an emulator), diagnoses each failure, finds the current API, patches the snippet, reruns it and opens a PR. Anything unsafe or unverifiable waits for a person.
- **Proof:** Every fix ships with a before-and-after run log and a stated verification level. A backtest runs old docs against today's tools and scores the agent's fixes against the fixes maintainers actually made.

Superlinked has permission to republish this project as an example.

DocProof is a Track 2 (Agentic Engineering) entry for the Superlinked x GeekRoom Infer-a-Thon. DocProof is a working name.

## Status

**The scan works and the repair loop is built; no live model has been called yet.** `docproof scan` ingests RST and Markdown, runs every AWS CLI command at V1 in a locked-down Docker container, triages the failures with rules that read the AWS service models, and checks documented output against them. `docproof fix` hands each confirmed doc bug to a Claude agent that has four tools and no shell, and records a fix only when its rerun passes. The SIE client, model triage and the repair agent are tested against fakes: there are no API keys yet, so no fix has been produced by a real run. Day 3 added PDF ingest through SIE, an injection screen, a second run level against the Moto emulator (V2), AWS CLI v2 as a second target, an independent rerun and an intent check for every fix, `docproof report`, `docproof pr` (a PR to a fork after a person types "yes") and `docproof label`. Retrieval through SIE and the evaluation harness are not built; `eval` exits with "not implemented yet". Progress is tracked in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md).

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

Small models on the Superlinked Inference Engine (SIE) handle every snippet: facts, triage, retrieval, the intent check and the injection screen. A Claude agent handles only confirmed doc bugs, with four allowlisted tools and no shell. Every fix carries the level it was verified at:

| Level | What it proves |
| --- | --- |
| V0 Parses | Valid syntax |
| V1 Accepted | The tool accepts the call, checked with networking off |
| V2 Executes | It runs against an emulator and the output matches the documented shape |
| V3 Real | It works against the real service, only after a person approves |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/ORCHESTRATION.md](docs/ORCHESTRATION.md).

## Safety

The agent's permissions are one file, [`policy.yaml`](policy.yaml). Destructive commands are denied, pushes and PRs wait for a person, every tool call is logged to `audit/actions.jsonl`, and every guard fails closed. See [docs/SAFETY.md](docs/SAFETY.md).

## Closest product

Mintlify Autopilot drafts doc updates when your own merged code changes. DocProof handles what it does not: docs whose breakage comes from upstream tools, PDF eBooks, and fixes that are verified by running them.

## Results

Not measured yet. `docproof eval` will rebuild every number here from pinned manifests: triage accuracy, verified fix rate, maintainer agreement, and cost per verified fix with and without SIE. The method is in [docs/EVALUATION.md](docs/EVALUATION.md).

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

`scan` writes one JSON record per code block, with the run result and triage class on each command, and prints the counts. `docproof fix scan.jsonl` then repairs what triage sent to repair; it needs the `agent` extra and `ANTHROPIC_API_KEY`, and it never pushes or opens a PR.

```bash
docker build -f docker/moto.Dockerfile -t docproof-moto .                  # for --level V2
docker build -f docker/sandbox-v2.Dockerfile -t docproof-sandbox-v2 .      # for awscli==2.x targets
docproof scan path/to/docs --target awscli==2.43.2 --level V2 --out scan.jsonl
docproof fix scan.jsonl --docs path/to/docs --out fixes.jsonl
docproof report fixes.jsonl --out-dir report
docproof pr fixes.jsonl --clone path/to/fork-clone --fork you/your-fork --branch docproof/fixes
docproof label scan.jsonl --out labels.csv
```

`pr` commits the verified fixes to a new local branch, shows the diff and pushes only after you type "yes". It needs the `gh` CLI and refuses any destination that is not the fork you named. To rerun the 800-command sample above, see [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md#current-state).

Optional extras: `agent` (Claude Agent SDK), `sie` (SIE SDK, needs Python 3.12), `emulator` (Moto server). Copy `.env.example` to `.env` for API keys; `fix` and `scan --model-triage` read it.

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
