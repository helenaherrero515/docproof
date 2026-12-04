# Glossary

Terms as this project uses them.

| Term | Meaning |
| --- | --- |
| A0, A1, A2 | Ablation arms. A0: Gemini 3.8 Flash does everything. A1: Gemini 3.5 Flash-Lite triages, 3.8 Flash repairs. A2: SIE triages and retrieves, 3.8 Flash repairs |
| Abstention | The agent says "not sure" and hands the case to a person instead of proposing a fix |
| Audit log | `audit/actions.jsonl`, one append-only line per tool call |
| Backtest | Scoring the agent's fixes against fixes maintainers actually made |
| Branch drift | The same example file differs between the aws-cli v1 and v2 branches; the passing side is ground truth for the other |
| Bug card | What the repair agent sees: snippet, page prose, failure class, error, top 3 evidence chunks |
| Canonical command | A command reduced to service, operation, sorted positional arguments and sorted options, so reordering does not count as a change |
| Class | One of the six triage classes: `doc_bug`, `placeholder`, `needs_fixture`, `emulator_gap`, `environment_or_harness`, `needs_credentials` |
| Corpus manifest | A YAML file pinning a docs repo, commit, path, tool versions and sample seed |
| Cut line | The pre-agreed scope reduction for a day whose exit check fails |
| Dead endpoint | `http://127.0.0.1:9`, a closed local port used as `--endpoint-url` so no request can reach AWS |
| Doc bug | A snippet that is wrong for its declared target version, so a reader who swapped in real values would still fail |
| Evidence | Chunks of help text, service model or changelog that justify a fix |
| Exit check | The test that says a build day is done |
| Fixture | A dummy file or emulator resource a snippet needs before it can run |
| Golden cases | The 21 commands the pilot rejected, kept as regression tests |
| Harness artifact | A failure caused by DocProof's own parser or sandbox, not by the doc |
| Intent check | SIE Decide on whether a fix still does what the surrounding prose says |
| Outcome | What the tool said when a snippet ran, for example `rejected_unknown_option`. Not the same as a class |
| Pilot | The Dec 2, 2026 run of 800 sampled aws-cli example commands through the CLI at V1 |
| Placeholder | An example value such as `ABCDEXAMPLE` that stands in for a real one; it becomes a finding when it fails the tool's schema |
| Session | Snippets on one page that depend on each other and run in order |
| SIE | Superlinked Inference Engine: hosts the small models for search, structured output, classify, decide, guard and document-to-markdown |
| Snippet record | The JSON object for one snippet that every stage adds to |
| Target | The tool version a doc must work with, for example `awscli==1.46.3` |
| Triage | Deciding what a failure means before anyone tries to fix it |
| V0 to V3 | Verification levels: parses, accepted, executes (emulator), real service |
| Version matrix | Running one doc against several tool versions to flag version-specific snippets |
