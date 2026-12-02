# Product Requirements: DocProof v0.1

DocProof finds broken code in docs, tutorials and eBooks, fixes it, and proves each fix by running it in a sandbox. It is a Track 2 (Agentic Engineering) entry for the Superlinked x GeekRoom Infer-a-Thon, due December 7, 2026. DocProof is a working name.

The evidence behind these requirements is in [RESEARCH.md](RESEARCH.md).

## The four lines

The README opens with these, as the track requires:

- **Workflow:** Course authors, technical writers and DevRel (Developer Relations) engineers keep the code in their docs and eBooks working. Today they learn a snippet broke when a reader complains, then rerun commands and dig through changelogs by hand.
- **Input:** A docs source (Markdown, MDX, RST, notebooks or a PDF eBook) plus the tool versions the docs must work with, for example AWS CLI v2.
- **Action:** The agent pulls out every runnable snippet, runs it in a sandbox (AWS calls go to an emulator), diagnoses each failure, finds the current API, patches the snippet, reruns it and opens a PR. Anything unsafe or unverifiable waits for a person.
- **Proof:** Every fix ships with a before-and-after run log and a stated verification level. A backtest runs old docs against today's tools and scores the agent's fixes against the fixes maintainers actually made.

## Problem

Code in docs breaks silently when upstream tools change, and authors usually hear about it from readers. Existing tools either run tests someone wrote by hand or draft text without running anything, so nobody gets a fix with proof attached.

v0.1, the hackathon build, takes a docs source and a target tool version, finds every snippet that no longer works, and returns verified fixes as a pull request. It never touches a real cloud account unless a person approves it.

## Users

| Persona | Context | Pain today | What DocProof gives them |
| --- | --- | --- | --- |
| Course author (cert prep eBooks, labs, practice exams) | Hundreds of CLI and SDK snippets; the tools change every few months | Learners hit broken commands and can't tell if the mistake is theirs; checking means rerunning everything by hand before each release | A pre-release scan ranked by severity, with fixes ready to approve |
| DevRel engineer or technical writer | A docs site with samples in several SDKs | Samples drift from the SDK and support tickets reveal it | A check on every docs PR, plus a weekly scan |
| Open source maintainer | README and docs in the repo | No time, and contributors rarely touch docs | Small, verified PRs that are quick to review |
| Coding agents (secondary) | They read docs and agent config files as instructions | Stale references send them down wrong paths | Snippets that have actually been run against current tools |

Jobs to be done:

- When a tool I document ships a new version, I want to know which of my snippets broke, so I can fix them before readers notice.
- When a snippet fails, I want to know whether the doc or the environment is wrong, so I never "fix" a correct doc.
- When a fix is proposed, I want proof that it runs, so I can approve it in seconds.

## Goals for v0.1 (due December 7)

1. Extract and run bash, AWS CLI and Python snippets from Markdown, RST and PDF, up to V2.
2. Sort every failure into one of six classes with SIE and a confidence score.
3. Repair real doc bugs and verify each repair at the highest level available.
4. Open a PR with evidence, only after a person approves.
5. Report the backtest and the with-and-without-SIE ablation.

## Non-goals for v0.1

- Running against real cloud accounts by default (V3 happens only after approval).
- UI and screenshot testing, which Doc Detective already covers.
- Languages beyond bash, AWS CLI and Python.
- Auto-merging, a hosted service, or rewriting prose beyond a snippet and its output block.

## Requirements

Thirteen functional requirements, seven safety requirements and six non-functional ones. P0 items are the hackathon build; P1 lands if time allows; P2 is after December 7.

### Functional

| ID | Requirement | Acceptance check | Priority |
| --- | --- | --- | --- |
| FR-1 | Ingest Markdown, MDX, RST literal blocks and notebooks; PDF through SIE document-to-markdown | Every code block appears in the inventory with file, line and language | P0 (PDF P1) |
| FR-2 | Build a record per snippet: language, kind (command, config, output, pseudo-code), prerequisites, placeholders, expected output, target tool and version | Each record validates against the snippet JSON schema | P0 |
| FR-3 | Group snippets on a page into sessions and create fixtures (dummy files, emulator resources) from the prerequisites | A snippet that needs `file://x.json` gets a fixture when the page shows the file | P1 |
| FR-4 | Execute at V0, V1 and V2 inside the sandbox; capture exit code, output, warnings and duration | No network at V0 and V1; only the emulator is reachable at V2 | P0 |
| FR-5 | Triage each failure: doc bug, placeholder, needs a fixture, emulator gap, environment or harness, needs credentials | Triage accuracy meets the target in [EVALUATION.md](EVALUATION.md#metrics) | P0 |
| FR-6 | Index tool sources (help text, service models, changelogs, migration guides) with dense and sparse vectors; rerank per failure | The top 3 chunks hold the fix evidence for 70% or more of backtest bugs | P0 |
| FR-7 | Propose a minimal diff to the snippet (and its output block if needed), citing the evidence; at most 3 attempts | The diff stays inside the snippet and names its evidence | P0 |
| FR-8 | Verify at the highest level available; compare output shape; check the fix still matches the prose | Every fix carries a level; low-confidence fixes go to a person | P0 |
| FR-9 | Report as JSON, a Markdown summary and a static HTML page | Per snippet: status, class, level, evidence, cost | P0 |
| FR-10 | Commit fixes to a branch in a fork and open a PR with an evidence table, after approval | Nothing is pushed without a recorded approval | P0 fork, P2 upstream |
| FR-11 | Run the backtest and ablation arms A0 to A2 and compute every metric with intervals | One command reproduces the numbers in the README | P0 |
| FR-12 | Run a doc against a version matrix (for example AWS CLI v1 and v2) and flag version-specific snippets | `lambda/invoke.rst` is flagged as v2-only | P1 |
| FR-13 | Check Claude SDK snippets for retired model IDs against the Models API | A retired ID is flagged and its replacement proposed | P2 |

### Safety

Mapped to the track's "not break anything" rule. Mechanisms are in [SAFETY.md](SAFETY.md).

| ID | Requirement | Track rule it answers |
| --- | --- | --- |
| SR-1 | The agent's tools are exactly: list snippets, read context, run snippet (by level), search index, propose fix, verify fix, request approval, open PR. No raw shell and no writes outside a working copy | List what the agent may do |
| SR-2 | Pushing a branch, opening a PR, any V3 run and any spend wait for a person's approval | Approval before changing a system or shared branch |
| SR-3 | Commands that delete resources, change IAM settings or reach real endpoints are blocked outside the emulator, as is any attempt to drop the endpoint override or add real credentials. Every guard fails closed | Block destructive actions |
| SR-4 | One container per run: networking off (V0, V1) or emulator-only (V2), dummy credentials, read-only docs mount, CPU and memory limits, 20-second timeout | Block destructive actions |
| SR-5 | Guard screens ingested prose and comments for instructions aimed at the agent; flagged text is kept out of the agent's context and listed in the report | Block destructive actions |
| SR-6 | An append-only JSONL log of every tool call: time, tool, argument hash, decision, approver, result and cost | Keep a log |
| SR-7 | A fix's label never exceeds its verified level; anything unverifiable is reported as "can't verify", never "fixed" | Show it got it right |

### Non-functional

- **NFR-1 Speed:** a V1 scan of 1,000 commands in under 5 minutes on 4 CPUs (the pilot measured about 0.34 seconds per command).
- **NFR-2 Cost:** under $0.10 per verified fix in arm A2.
- **NFR-3 Reproducibility:** tool versions pinned per run and recorded in the report.
- **NFR-4 Privacy:** docs can stay on self-hosted SIE; the only outside call is the LLM provider, and that is configurable.
- **NFR-5 Portability:** runs on a laptop with Docker and Python 3.12.
- **NFR-6 License:** public repo under MIT or Apache 2.0, with the README line "Superlinked has permission to republish this project as an example."

## Success measures

v0.1 succeeds if the demo shows three real fixes with proof, a measured difference with and without SIE, one blocked unsafe action and one honest "not sure", all on AWS's own docs. The numeric targets are in [EVALUATION.md](EVALUATION.md#metrics); the demo cases and script are in [DEMO.md](DEMO.md).

## Release plan

| Date | Event | Release |
| --- | --- | --- |
| Dec 7 | Submission deadline | v0.1: all P0 requirements, the demo video and the README numbers |
| Dec 12 | Mentoring for shortlisted teams | v0.2: fixtures (FR-3), version matrix (FR-12), PDF polish, a GitHub Action wrapper |
| Dec 20 | Final judging, five teams per track | v0.3: one or two reviewed upstream PRs, Claude model-ID checks (FR-13), a full 7,049-command scan |

Open questions are tracked in [DECISIONS.md](DECISIONS.md#open-questions).
