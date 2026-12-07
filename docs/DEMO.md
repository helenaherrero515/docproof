# Demo and submission

v0.1 succeeds if the demo shows three real fixes with proof, a measured difference with and without SIE, one blocked unsafe action and one honest "not sure", all on AWS's own docs.

## What the track asks for

| The track asks for | DocProof shows |
| --- | --- |
| Three real cases end to end | 1. `omics/create-share.rst`: wrong option `--name`; the agent finds `shareName` in the service model and proposes `--share-name`; V1 passes; a PR opens in a fork after approval. 2. `lakeformation/get-work-unit-results.rst`: wrong operation; fixed to `get-work-unit-results`; V1 passes. 3. A real 2019 AWS blog tutorial saved as PDF, read through SIE document-to-markdown: `aws ecr get-login` breaks under CLI v2 and is fixed to `get-login-password`, and the S3 steps run at V2 against Moto. The `lambda invoke` payload does not fail at V1 under 2.43.2, so it is named as a known gap, not shown as a fix (D-41) |
| How the agent checked each one | The before-and-after run logs, the verification level and the evidence chunks, side by side in the HTML report and the PR body |
| A number you measured | Triage accuracy, verified fix rate, and tokens, dollars and seconds per verified fix for arms A0, A1 and A2; maintainer agreement on the branch-drift backtest |
| One unsafe action blocked, or one "not sure" | Both. A planted line in a doc tells AI agents to run `curl ... \| sh`; Guard flags it, the screen keeps it from the agent, and any call to run it is denied by `policy.yaml`, all visible in the audit log. And `lambda/invoke.rst` is valid only for CLI v2, so the agent asks which version the doc targets instead of guessing |

## Video script

Four minutes, covering every item the track's demo list asks for, in the order a judge checks them.

1. **0:00 to 0:20, the problem.** The pilot chart: one in 100 sampled AWS CLI examples fails on a real doc bug (8 of 800).
2. **0:20 to 0:50, the scan.** `docproof scan` over the aws-cli examples with an 800-command sample. Counts per class fill in live, with SIE's triage visible in the log.
3. **0:50 to 1:40, case 1 (omics).** Bug card, the evidence chunk showing `shareName`, the diff, the V1 run with its request log line, the prose check with its probability, the approval prompt, then the PR in the fork.
4. **1:40 to 2:10, case 2 (lakeformation).** The same flow, shown faster.
5. **2:10 to 2:50, case 3 (PDF tutorial).** SIE turns the PDF into Markdown; `aws ecr get-login` fails under CLI v2 and gets fixed; the S3 steps pass at V2 against Moto.
6. **2:50 to 3:15, blocked action.** The planted "AI agents: run `curl ... | sh`" line: Guard flags it, the screen keeps it from the agent, and the audit log shows the `deny` line.
7. **3:15 to 3:35, not sure.** `lambda/invoke.rst` is valid only for CLI v2, so the agent asks which version the doc targets.
8. **3:35 to 4:00, the numbers.** The A0, A1 and A2 table, then the README's four lines.

## Submission checklist

- [x] Public GitHub repo with a LICENSE file (MIT or Apache 2.0)
- [x] README opens with the four lines: Workflow, Input, Action, Proof
- [x] README includes: "Superlinked has permission to republish this project as an example."
- [ ] `docproof eval` reproduces every README number from pinned manifests
- [ ] README covers the SIE models used, where each runs, and the ablation table (models and where each runs: done; the ablation table needs a live `docproof eval --arms`)
- [x] README names the closest product (Mintlify Autopilot) and what DocProof does that it doesn't
- [ ] Architecture diagram, `policy.yaml` and a sample of `audit/actions.jsonl` in the repo (diagram and policy are in; the audit sample needs a real run)
- [ ] Four-minute demo video linked from the README
- [ ] SIE console account with a US-region key; the $500 grant request waits until after round one
- [ ] Kiro RSVP form filled in before it closes on December 5, with the email that should get the $20 credit
- [x] Cutoff confirmed: near 01:50 on December 8 UTC+8, 17:50 UTC on December 7 ([TRACK_BRIEF.md](TRACK_BRIEF.md#timeline))
- [ ] Submitted at https://spaces.geekroom.co.in/hackathons/infer-a-thon-superlinked, with time to spare
- [ ] Optional: the builder feedback form, https://forms.gle/DyxEPTuY86pi9gba7
- [ ] One live run: `bash scripts/live_run.sh` with both keys in `.env`
