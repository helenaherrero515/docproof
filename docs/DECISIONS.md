# Decisions and open questions

A running log. Add a row when a decision changes a requirement, a threshold, a model choice or a module boundary, and update the doc that owns the fact in the same change.

## Decisions

| # | Date | Decision | Why | Revisit when |
| --- | --- | --- | --- | --- |
| D-1 | Dec 3 | Triage comes before repair, always | 70 of the pilot's 80 non-passing commands were not doc bugs; fixing every failure would damage good docs | Never |
| D-2 | Dec 3 | SIE on every snippet, Claude only on confirmed doc bugs | Triage is the volume; this is where the ablation's savings come from | The ablation shows A1 beats A2 |
| D-3 | Dec 3 | Moto is the default emulator, LocalStack optional | LocalStack has required an auth token since March 23, 2026 and its free plan targets non-commercial use; Superlinked may reuse the repo | A needed API is missing from Moto |
| D-4 | Dec 3 | V1 runs with networking off as well as a dead endpoint | botocore adds host prefixes for some APIs, so a dead endpoint is not a network guarantee | Never |
| D-5 | Dec 3 | Scope is bash, AWS CLI and Python until the demo is recorded | Scope creep is the highest-likelihood, highest-impact risk | After December 7 |
| D-6 | Dec 3 | Demo PRs go to a fork | Bot PRs annoy maintainers; at most one or two hand-reviewed upstream PRs, later | Before December 20 |
| D-7 | Dec 3 | Output is compared by shape, never byte for byte | IDs, timestamps and IPs change on every run | Never |
| D-8 | Dec 3 | The agent gets four MCP tools and no shell; guards fail closed | The track's "not break anything" rule | Never |
| D-9 | Dec 3 | Fallback agent runtime is a plain Messages API tool loop that calls the same `policy.check` | Keeps the safety story intact if the Agent SDK does not cooperate | Day 1 smoke test |
| D-10 | Dec 3 | The repo stores corpus manifests, never copies of the docs | Reproducibility without redistributing other people's docs | Never |
| D-11 | Dec 3 | License: MIT | The track accepts MIT or Apache 2.0; MIT is the shorter of the two | Before submission, if a patent grant matters |
| D-12 | Dec 3 | Python 3.11 is the minimum, 3.12 the target for CI and the sandbox image | NFR-5 names 3.12; 3.11 keeps local development possible on machines that have not upgraded | A dependency requires 3.12 |
| D-13 | Dec 3 | Integrations are optional extras (`agent`, `sie`, `emulator`); the base install only needs what `scan` needs | A V1 scan must run with no API keys | Never |
| D-14 | Dec 3 | "Blob values must be a path to a file" maps to `needs_fixture` | The pilot script labeled 4 such rows `rejected_malformed_value`; hand triage counted them as needing a file | Never |

## Open questions

- [ ] What time and time zone is the December 7 cutoff? The problem statement gives only the date.
- [ ] Solo or team build, and who owns which workstream?
- [ ] Which of the chosen SIE models (Decide, Guard, GLiNER2, Docling) are on Serverless today?
- [ ] What are the call shapes for SIE Decide and Guard? The extract docs do not show them.
- [ ] Is `sie-sdk` the right package name, and which Python versions does it support? A `pip index versions sie-sdk` lookup from Python 3.11 on Dec 3 found no matching distribution.
- [ ] Does `HookMatcher(on_failure="block")` behave as described in `claude-agent-sdk` 0.2.177 or later? Confirm with a hook that raises.
- [ ] Is a real upstream PR to aws/aws-cli worth the etiquette risk before Dec 20, or do PRs stay in a fork?
- [ ] Which public 2019-era AWS tutorial becomes demo case 3?
- [ ] Does the demo target the v1 example tree, the v2 tree, or both through the version matrix?
- [ ] Which AWS CLI v2 version is pinned for the branch-drift backtest? The pilot pinned only v1 (`awscli` 1.46.3).
- [ ] Keep the name DocProof, after a quick conflict check?
- [ ] Are the `expected_class` labels on the 21 golden cases confirmed? They were assigned from the pilot write-up and should be checked during hand labeling.
