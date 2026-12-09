# Implementation plan

Four build days, then a buffer day: December 3 to 7, 2026. Each day ends with an exit check; if the check fails by evening, that day's cut line applies instead of a late night.

What to build is in [PRD.md](PRD.md); how it fits together is in [ARCHITECTURE.md](ARCHITECTURE.md) and [ORCHESTRATION.md](ORCHESTRATION.md).

## Current state

**Days 1 to 4 are built, and the demo steps have run live once, on December 7, with both keys** (`scripts/live_run.sh`). The repair model on the day was `gemini-3.6-flash`: `gemini-3.8-flash` answered 503 and `gemini-4-carbon` has no free-tier quota (D-61). The live audit log is kept as [`audit/sample-live-run.jsonl`](../audit/sample-live-run.jsonl).

- **Day 1 exit check, first half: passed.** On the pilot's 800-command sample, `docproof scan` reproduces 791 of the 800 pilot outcomes. The other 9 differ for reasons checked against the source files and recorded in [RESEARCH.md](RESEARCH.md#corrections-from-the-port-dec-3).
- **Day 1 exit check, second half: passed.** 18 of the 19 live SIE checks pass with a US-region key. The one that fails, `extract` on `fastino/gliner2-large-v1`, is a 500 on SIE's side, and the pipeline never calls it. The live scan with SIE triage: 800 commands in 508 s, 722 accepted, 6 doc bugs, 4 to repair and 4 to a person.
- **Day 2 exit check: passed at V1, with one case for a person.** Both fixes pass at V1 and are in the audit log. `lakeformation/get-work-unit-results.rst` has a prose check of 0.79. `omics/create-share.rst` gets the right fix (`--share-name`), but its prose check gives 0.56, under 0.70, so a person reads it before any PR.
- **Day 3 exit check: half.** The blocked action and the "not sure" are in the audit log: the planted line is withheld with a `deny` line, and two fixes under the intent threshold have `ask` lines. Case 3 runs from PDF but not to a PR. SIE's real conversion fenced none of the commands, so ingest now recovers `$ aws` lines from paragraphs (D-62). `aws ecr get-login` then fails under CLI v2; SIE's classifier calls it a doc bug, but Decide gives 0.55, so it goes to a person, not to repair (D-63).
- **What ran for real on day 3.** A V2 scan against Moto: on 182 sampled commands that passed V1, 38 executed and 92 hit an API Moto lacks. The 800-command sample under AWS CLI 2.43.2: 723 accepted against 722 under 1.46.3, three commands differ. The case 3 commands under both CLIs: `aws ecr get-login` is accepted by v1 and rejected by v2. The `lambda invoke` payload the plan named is accepted by both at V1, so it is a known gap, not a demo fix (D-41 in [DECISIONS.md](DECISIONS.md)).
- **What the service models changed (day 2).** With them, the rules settle 68 of the sample's 73 failures instead of 65: 64 that are not doc bugs and 4 that are (redshift, omics, lakeformation, codecommit merge). 5 stay undecided for model triage or a person. The documented output of 4,552 commands in the corpus was compared with the model's output shape; 100 have keys the model lacks, not yet reviewed by hand.
- **Day 4 exit check: passed.** "`docproof eval` regenerates the README table and a video draft exists." The live eval on December 7 rewrote the table with measured numbers: triage 70 of 72 against the pilot's hand triage, and arm A0 25 of 31 verified at V1, 14 of 24 matching the maintainers; arms A1 and A2 ran out of free-tier quota. The video was recorded and submitted on December 7, and the December 9 eval rewrote the table again (below).
- **What day 4 added.** The repair agent moved to Gemini: DocProof's own loop over stateless `generateContent`, four function declarations, nothing else (D-51). Evidence goes through the SIE index (BGE-M3 dense and SPLADE sparse, fused by rank) and the Qwen3 reranker, with the service models as fallback. `eval/metrics.py` computes every metric with a Wilson interval and writes JSON, a Markdown table and an SVG chart. `eval/ablate.py` runs arms A0, A1 and A2 on the same failures. `eval/backtest.py` builds the branch-drift answer key, run in full against both CLIs: 96 pairs, 91 scorable. `eval/judge.py` judges the fixes the canonical test misses. `report/html.py` writes a static page with no scripts.
- **What December 7 added.** Notebook ingest, page fixtures, the version matrix, the retired model-id check, changelog and migration evidence, a retrieval measure on the backtest pairs, and labels taken from the pilot's hand triage (D-65 to D-68).
- **What December 9 added.** `python -m docproof.eval.decide_check` found SIE Decide ranking doc bugs below other failures (AUC 0.19 and 0.09 on the two halves of 168 failures with known answers), so SIE triage now repairs a Classify `doc_bug` only when the CLI's parser also rejected the command (D-70): on the test half, 38 of 52 doc bugs reach repair instead of 17, and none of the 32 other failures. The ablation on that half, both arms repairing with `gemini-3.5-flash-lite`: A2 (rules, SIE triage and evidence) fixed and verified 33 of 52 doc bugs, 20 of 28 fixes matching the maintainers, $0.0026 per verified fix; A0 (one Gemini model, no SIE) 30 of 52, 18 of 25, $0.0038. Neither sent a failure that is not a doc bug to repair. `GEMINI_RPM` paces Gemini calls under the free tier's per-minute limit, which had cost A0 36 triage calls, and `docproof eval --arms-from` reruns one arm and keeps the others. Case 3 was rerun: fixed to `ecr get-login-password` at V1, sent to a person by its prose check (0.60).

### Functional requirements, December 7

Each row is checked against the acceptance test in [PRD.md](PRD.md#functional).

| FR | Acceptance test | Status | How it was checked |
| --- | --- | --- | --- |
| FR-1 | Every code block in the inventory with file, line, language | Met | RST, Markdown, MDX, notebooks (`.ipynb`, `%%bash` and `!` cells) and PDF through SIE `docling`. Case 3's PDF: 5 commands recovered from paragraphs (D-62) |
| FR-2 | Each record validates against the schema | Met | All 1,623 records of the live run validate |
| FR-3 | `file://x.json` gets a fixture when the page shows the file | Met for files | `scan --fixtures` (D-65): of the 55 sampled commands that need a local file, 40 get one and 36 then pass V1; on the whole 800-command sample, 758 are accepted against 722 without fixtures. Page sessions and emulator resources are not built |
| FR-4 | No network at V0 and V1; only the emulator at V2 | Met | Live V1 scan of 800 commands under each CLI; V2 against Moto on 182 |
| FR-5 | Triage accuracy meets the target | Met, in-sample | 70 of 72, 97.2% (90.4 to 99.2), against 72 labels from the pilot's hand triage (D-68). The rules were written on the same pilot failures, so it is not a held-out figure; the 200 fresh labels are not made |
| FR-6 | Top 3 hold the fix evidence for 70% or more of backtest bugs | Met | 88 of 91 scorable pairs, 96.7% (90.8 to 98.9), SIE index and reranker live (`python -m docproof.eval.retrieval`). Sources: service models, the CLI changelog and, for v2, its migration notes. Help text is not indexed |
| FR-7 | The diff stays in the snippet and names its evidence | Met | Live: lakeformation and omics, one-line diffs citing the service model |
| FR-8 | Every fix carries a level; low confidence goes to a person | Met | Live: V0 then V1 reruns; omics (prose 0.56) went to a person, and case 3 (Decide 0.55) on December 7; rerun on December 9 after D-70, case 3 is fixed at V1 and its prose check (0.60) sends it to a person |
| FR-9 | Status, class, level, evidence, cost per snippet | Met | JSON, Markdown and HTML of the live run |
| FR-10 | Nothing pushed without a recorded approval | Met for the guard | Checked on a throwaway copy: `pr` commits, then the push is denied without approval. A PR to a real fork is the maintainer's step |
| FR-11 | One command reproduces the README numbers | Met for A0 and A2 | `docproof eval ... --arms A0,A2 --readme README.md` on the held-out half (December 9), with `GEMINI_RPM=14`, repair and judge on `gemini-3.5-flash-lite`; A0 was rerun alone and A2 kept with `--arms-from`. The two arms took about 310 Gemini requests (A0 84 triage, 95 repair turns and 11 judge calls; A2 108 and 13) of the free tier's 500 a day. A1 is not run |
| FR-12 | `lambda/invoke.rst` flagged as v2-only | Met | `scan --also-target awscli==2.43.2`: `lambda/invoke.rst#0` and `#1` get `version_only` 2.43.2 (D-66) |
| FR-13 | A retired id flagged and its replacement proposed | Met offline | Rule `retired_model_id` and a pinned model table; the Models API is used when `ANTHROPIC_API_KEY` is set, which it was not here (D-67) |

To reproduce the scan:

```bash
git clone --filter=blob:none --no-checkout https://github.com/aws/aws-cli corpora/aws-cli
git -C corpora/aws-cli sparse-checkout set awscli/examples
git -C corpora/aws-cli checkout f3362d8
docker build -f docker/sandbox.Dockerfile -t docproof-sandbox .
docproof scan corpora/aws-cli/awscli/examples --target awscli==1.46.3 \
    --sample-from pilot/v1_sample.jsonl --out scan.jsonl
```

For V2 and for AWS CLI v2 as the target, build two more images. The second one downloads the official CLI v2 installer and checks its SHA-256:

```bash
docker build -f docker/moto.Dockerfile -t docproof-moto .
docker build -f docker/sandbox-v2.Dockerfile -t docproof-sandbox-v2 .
docproof scan corpora/aws-cli/awscli/examples --target awscli==2.43.2 --level V2 \
    --sample-from pilot/v1_sample.jsonl --out scan-v2.jsonl
```

The first scan copies the service models out of the image into `.docproof/models/`. With keys in `.env`:

```bash
pip install -e ".[dev,agent,sie]"          # Python 3.12; `agent` is the Gemini client
pytest tests/test_sie_live.py -m sie -rs   # every SIE call, once
docproof scan ... --model-triage           # SIE triage for what the rules leave undecided
docproof fix scan.jsonl --docs corpora/aws-cli/awscli/examples --out fixes.jsonl
docproof report fixes.jsonl --out-dir report
docproof pr fixes.jsonl --clone <clone of your fork> --fork <you>/aws-cli \
    --docs-root awscli/examples --branch docproof/fixes   # asks before it pushes
```

Or, with both keys in `.env`, all of the above but `pr` in one go, plus the injection page, case 3 and the evaluation: `bash scripts/live_run.sh` (`STEPS="check smoke"` for only the first steps). It stops at the first failure.

Update this section whenever a day's exit check passes.

## Day by day

| Day | Build | Exit check by end of day | Cut line if behind |
| --- | --- | --- | --- |
| Thu Dec 3 | Accounts: SIE (US-region key), Anthropic credits, public repo with LICENSE and the README lines. Repo skeleton, Docker sandbox, Markdown and RST ingest, the V0 and V1 runner (port the pilot scripts), golden tests from the 21 pilot cases. Smoke-test every SIE call and note which models are on Serverless | `docproof scan` reproduces the pilot's counts on the same 800-command sample, and every SIE call returns | Markdown and RST only; notebooks wait |
| Fri Dec 4 | Triage (rules first, then Classify and Decide); the retrieval index over service models and help text; the output-shape check; the repair agent with its four tools; `policy.yaml`, the guard hook and the audit log | Demo cases 1 and 2 are fixed end to end at V1, with audit lines | Drop dense vectors and keep SPLADE plus the reranker |
| Sat Dec 5 | Verify step and intent check; approval prompt and PR to a fork; PDF ingest through Docling; Moto for V2; pick the case 3 tutorial; first 100 hand labels; fill in the Kiro RSVP form | Case 3 runs from PDF to PR; one blocked action and one "not sure" show in the audit log | If Docling misbehaves, feed case 3 from the tutorial's HTML and say so in the README |
| Sun Dec 6 | The other 100 labels; branch-drift backtest; arms A0, A1 and A2; metrics with intervals; HTML report; README with the four lines, permission line, numbers and closest product; record the video | `docproof eval` regenerates the README table and a video draft exists | Run the ablation on 30 bugs instead of 60, intervals included |
| Mon Dec 7 | Buffer: fix what recording exposed, re-record if needed, confirm the cutoff hour, submit | Submitted with hours to spare | Ship what works; the README says plainly what isn't done |

Solo, the table order is also the priority order. With a teammate, split it as described in [ORCHESTRATION.md](ORCHESTRATION.md#build-orchestration).

## Task checklist

### Day 1, Thu Dec 3: skeleton, sandbox, V0 and V1

- [x] Public repo with LICENSE and the README's four lines and permission line
- [x] Repo skeleton: package layout, schema, `policy.yaml`, CI
- [x] Golden cases from the 21 pilot rejections, with expected classes
- [ ] SIE account with a US-region key; a Gemini API key (the plan said Anthropic credits until D-50)
- [x] Build the sandbox image and confirm `--network none` runs (`docker/sandbox.Dockerfile`)
- [x] `ingest/rst.py` and `ingest/markdown.py`: every code block in the inventory with file, line and language (FR-1). Matches the pilot's 7,049 commands in all 5,850 files
- [x] `extract/shell.py`: bashlex parsing, replacing the pilot's regex
- [x] `sandbox/runner.py` and `sandbox/levels.py`: V0 and V1, ported from `pilot/run_examples.py` (FR-4)
- [x] `triage/rules.py`: four rules; they settle 65 of the sample's 73 failures and leave 8 undecided (day 2 adds a fifth: 68 settled, 5 undecided)
- [x] `docproof scan` end to end on the pinned 800-command sample
- [ ] Smoke-test every SIE call; record which models are on Serverless in [DECISIONS.md](DECISIONS.md). Needs an SIE key and a Python 3.12 environment (`sie-sdk` requires 3.12)
- [x] Confirm the Agent SDK surface: `create_sdk_mcp_server`, `tool` and `HookMatcher(on_failure=...)` exist in 0.2.189. The session options were checked on day 2 against the bundled CLI with a scripted API
- [x] Notebook ingest: nbformat 4 code cells (`%%bash` and `!` cells as bash) and fences in markdown cells, with the .ipynb line and cell index

### Day 2, Fri Dec 4: triage, retrieval, repair, safety

- [x] `sie.py`: bounded retries on top of the SDK's 429 handling, caching, every model id in one place. Not yet run against the live service
- [x] `triage/classify.py`: Classify, then Decide for scores under 0.6 or a `doc_bug` (FR-5); `route` applies the thresholds
- [x] `triage/rules.py`: `option_not_in_model`, an unknown option checked against the operation's parameter list
- [x] `retrieve/sources/aws.py`: service models read from the sandbox image; one chunk per operation
- [x] `retrieve/sources/changelog.py`: the CLI changelog at the target's tag (one chunk per entry of a service) and, for v2, the migration notes in it (the `breaking-change` entries and release 2.0.0); cached in `.docproof/sources/`, wired into `for_models`. Live, case 3's top evidence is the 2.0.0 note that `ecr get-login` became `get-login-password`
- [ ] `retrieve/sources/aws.py`: help text
- [x] `retrieve/index.py` and `retrieve/rerank.py` (FR-6), on day 4: per service, vectors kept by model ids and chunk hash; not run live
- [x] `extract/facts.py`: each command paired with its documented output
- [x] `verify/shape.py`: documented output keys against the service model
- [x] `agent/policy.py`, `agent/audit.py`: `policy.check`, append-only log (SR-1, SR-3, SR-6)
- [x] `agent/tools.py`, `agent/repair.py`: four tools, the guard hook, at most 3 attempts (FR-7)
- [x] `docproof fix`: evidence, repair session and V1 rerun for records triaged to repair
- [ ] Demo cases 1 (omics) and 2 (lakeformation) fixed end to end at V1. Needs `GEMINI_API_KEY`
- [ ] Let a fix keep an `--endpoint-url` or `--profile` the snippet already had (52 corpus commands end in `needs_human` today)

### Day 3, Sat Dec 5: verify, approval, PDF, V2

- [x] `verify/rerun.py`, `verify/intent.py` (FR-8): an independent rerun writes `fix.level`; Decide under 0.7 sends the fix to a person. The intent check has not run against the live model
- [x] Approval prompt; `report/pr.py` to a fork (FR-10, SR-2); `docproof pr`. Run against local bare repositories, not yet against GitHub
- [x] `ingest/pdf.py` through SIE Docling, with the conversion saved by hash. Converted live on December 7; commands left in paragraphs are recovered (D-62)
- [x] `sandbox/moto.py`, `sandbox/v2.py`: emulator-only network for V2; `scan --level V2`
- [x] AWS CLI v2 as a second target (`docker/sandbox-v2.Dockerfile`, `awscli==2.43.2`)
- [x] Pick the case 3 tutorial: two 2019 AWS blog posts, pinned in `docproof/eval/manifests/case3-aws-blog-2019.yaml`
- [x] Planted injection line and the screen, rules first and Guard second (SR-5)
- [x] `report/json_report.py` and `docproof report` (moved up from day 4)
- [x] `docproof label`
- [ ] Case 3 from PDF to PR in one real run. Ran live on December 7 from PDF to triage; `ecr get-login` went to a person, not to repair (D-63). Rerun on December 9 after D-70: repaired to `ecr get-login-password` and verified at V1, then sent to a person by the prose check (0.60), so still no PR
- [ ] First 100 hand labels
- [ ] Kiro RSVP form (closes December 5)

### Day 4, Sun Dec 6: evaluation, report, README, video

- [x] Move the repair agent from Claude to Gemini (D-50 to D-54)
- [ ] The other 100 labels; tune thresholds
- [x] `eval/backtest.py`: branch-drift pairs, run in full on Dec 4: 1,696 command pairs differ, 96 pass V1 on one side only (all v1 broken), 91 are scorable. Ids and counts in `docproof/eval/manifests/aws-cli-drift.yaml`
- [x] `eval/judge.py`: Gemini 4 Carbon judges a fix the canonical test misses; unsure is not agreed (D-60). Not run live
- [x] `eval/ablate.py`: arms A0, A1, A2. Tested with a scripted model; not run live
- [x] `eval/metrics.py`: every metric with Wilson intervals (FR-11)
- [x] `report/html.py` (FR-9): a static page, no scripts, every value escaped
- [x] `docproof eval`: metrics, arms, and the README table between its markers
- [x] Run the arms and the backtest scoring live. A0 on December 7; A0 and A2 on the held-out half on December 9. A1 is not run: with repair on Flash-Lite it equals A0
- [x] README: numbers, ablation table, SIE models and where each runs, closest product
- [x] Record the four-minute video ([DEMO.md](DEMO.md))

### Day 5, Mon Dec 7: buffer and submit

- [ ] Fix what recording exposed; re-record if needed
- [x] `scripts/live_run.sh`: the whole live sequence in one command, and `tests/test_gemini_live.py` for the three Gemini models
- [x] Confirm the cutoff hour and time zone: near 01:50 on December 8 UTC+8, from the organizers' announcement ([TRACK_BRIEF.md](TRACK_BRIEF.md#timeline)). Submit at https://spaces.geekroom.co.in/hackathons/infer-a-thon-superlinked
- [ ] Submission checklist in [DEMO.md](DEMO.md#submission-checklist) complete
- [ ] Submit with hours to spare

## After the deadline

| Release | Date | Scope |
| --- | --- | --- |
| v0.2 | Dec 12, mentoring | Fixtures (FR-3), version matrix (FR-12), PDF polish, a GitHub Action wrapper |
| v0.3 | Dec 20, final judging | One or two reviewed upstream PRs, Claude model-ID checks (FR-13), a full 7,049-command scan (run on December 9: 6,653 accepted, 325 failures, 28 doc bugs by rule, 89 more sent to repair by SIE triage, not all of them doc bugs; see Known gaps in DECISIONS.md) |

## Budget

The $20 SIE starter credit, a few dollars of Gemini API usage, and free Moto. A repair session with Gemini 3.8 Flash at about 6,000 input and 800 output tokens costs under a cent before thinking tokens. The first SIE run of the index embeds each service it meets once (up to a few hundred operations); later runs read the saved vectors.
