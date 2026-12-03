# Evaluation

The proof rests on two measurements: a backtest against fixes that real maintainers made, and an ablation that runs the same broken snippets with and without SIE. One command, `docproof eval`, rebuilds every number in the README from pinned inputs, so a judge can rerun it.

## Ground truth

Three sources, in order of strength:

1. **Branch drift (AWS CLI).** 306 of the 5,805 example files shared by the v1 and v2 branches use different options. Where one side fails V1 and the other passes, the passing side is a maintainer's fix, and the agent is scored on matching it.
2. **Time travel (any repo with in-repo docs).** Check out the docs from 12 to 24 months ago, run them against today's tools, and compare the agent's fixes with the changes maintainers committed since.
3. **Live rot.** The roughly 90 examples that fail today have no answer key, so they are scored on verified fix rate. A merged upstream PR is the strongest proof of all, and a stretch goal.

## Metrics

Each is reported with a 95% confidence interval.

| Metric | Definition | Target for the demo |
| --- | --- | --- |
| Triage accuracy | Share of failures labeled correctly against 200 hand labels | 85% or better |
| Verified fix rate | Share of real doc bugs fixed to V1 or higher | 70% or better |
| Maintainer agreement | Share of backtest fixes equivalent to the maintainer's fix (same canonical command, else judged equivalent) | 60% or better |
| False fix rate | Fixes that pass V1 but change what the snippet does, from human review of a sample | Under 5% |
| Abstention quality | Share of "not sure" cases a person agrees were genuinely unclear | 80% or better |
| Cost and speed | Tokens, dollars and seconds per verified fix | Reported per ablation arm |

With 10 to 90 bugs per set, intervals are wide: the pilot's 10 bugs in 800 commands only pin the rate to between 0.68% and 2.29%. The write-up states intervals and avoids claims the sample can't carry. All rates use Wilson intervals.

## Ablation arms

Three arms on identical snippets and seeds:

- **A0, frontier only:** Sonnet 5.5 reads every failure plus full help text, triages and repairs.
- **A1, cheap triage:** Haiku 5.5 triages, then Sonnet 5.5 repairs with full help text.
- **A2, SIE:** SIE triages and retrieves, then Sonnet 5.5 repairs with reranked chunks.

Price alone is not the argument for SIE (Haiku 5.5 triage costs a cent or two for 80 calls), so each arm reports accuracy, latency and calibration as well as cost.

## The harness

1. **Corpus manifests.** A YAML file per corpus pins the repo URL, commit SHA, docs path, tool versions (for example `awscli==1.46.3`) and the sample seed. The repo stores manifests, never copies of the docs. They live in `docproof/eval/manifests/`.
2. **Hand labels.** `docproof label` walks through 200 sampled failures and records class and doc-bug yes or no to a CSV. Budget two hours; this CSV is the triage answer key.
3. **Branch-drift pairs.** For the 306 shared files whose options differ between branches, run both versions under their own CLI. Keep the pairs where exactly one passes V1; the passing side is the maintainer's fix.
4. **Arms runner.** Runs A0, A1 and A2 on the same snippets and seeds. It records API token usage, SIE call counts and latency, wall time and dollars per verified fix.
5. **Report.** Writes `eval/results.json`, a Markdown table for the README and a chart, with Wilson intervals on every rate.

## When two fixes count as equivalent

Three tests, tried in order:

1. **Same canonical command:** service, operation, positional arguments and sorted options all match. The pilot's `canon()` function in [`pilot/classify_cmd_changes.py`](../pilot/classify_cmd_changes.py) already does this.
2. **Same request:** with `--debug`, botocore logs the operation and its parameters before it tries to connect, even against a dead endpoint. Equal operation, path, query and body mean equal behavior (headers such as User-Agent are ignored), and the log line doubles as evidence in the PR.
3. **Judged equivalent:** Opus 5.5 compares the two with a fixed rubric, and a person spot-checks 20% of those calls.

## Regression tests

The 21 commands the pilot rejected are golden cases in [`tests/golden/pilot_rejected.jsonl`](../tests/golden/pilot_rejected.jsonl), including the 4 harness mistakes, so a parser change that brings back a false alarm fails CI. The tests also pin every row where the port's parsing or classification differs from the pilot's, with the reason.

## Cost of a full evaluation

About 60 bugs, 3 arms and up to 3 attempts is at most 540 repair sessions. At 2 to 5 cents each that is roughly $11 to $27, inside the week's budget. If Sunday runs short, the cut line is the ablation on 30 bugs instead of 60, intervals included.
