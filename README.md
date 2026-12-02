# DocProof

- **Workflow:** Course authors, technical writers and DevRel engineers keep the code in their docs and eBooks working. Today they learn a snippet broke when a reader complains, then rerun commands and dig through changelogs by hand.
- **Input:** A docs source (Markdown, MDX, RST, notebooks or a PDF eBook) plus the tool versions the docs must work with, for example AWS CLI v2.
- **Action:** The agent pulls out every runnable snippet, runs it in a sandbox (AWS calls go to an emulator), diagnoses each failure, finds the current API, patches the snippet, reruns it and opens a PR. Anything unsafe or unverifiable waits for a person.
- **Proof:** Every fix ships with a before-and-after run log and a stated verification level. A backtest runs old docs against today's tools and scores the agent's fixes against the fixes maintainers actually made.

Superlinked has permission to republish this project as an example.

DocProof is a Track 2 (Agentic Engineering) entry for the Superlinked x GeekRoom Infer-a-Thon. DocProof is a working name.

## Status

**Scaffold.** The repository holds the design docs, the package layout, the snippet schema, the safety policy, the pilot scripts with their raw results and the golden regression cases. The pipeline itself is not implemented yet; `docproof scan`, `fix`, `eval` and `label` exit with "not implemented yet". Progress is tracked in [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md).

## Why

Docs rot quietly. A pilot on AWS's own CLI docs ran a random sample of 800 of the 7,049 example commands through the CLI with networking cut off:

| Result | Commands |
| --- | --- |
| Accepted by the CLI | 720 |
| Real doc bugs the CLI rejects | 10 |
| Needs a local file (not a doc bug) | 59 |
| Placeholder fails the schema | 5 |
| Harness artifacts | 2 |
| Skipped (shell variables or substitutions) | 4 |

That puts the whole set at roughly 90 broken commands (95% confidence interval: 48 to 161). It also shows that seven of every eight failures are not doc bugs, so triage comes before repair. The scripts and raw results are in [`pilot/`](pilot/README.md); the full write-up is in [docs/RESEARCH.md](docs/RESEARCH.md).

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
docproof --help
```

Optional extras: `agent` (Claude Agent SDK), `sie` (SIE SDK), `emulator` (Moto server). Copy `.env.example` to `.env` for API keys.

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
