# Evaluation

The proof rests on two measurements: a backtest against fixes that real maintainers made, and an ablation that runs the same broken snippets with and without SIE. One command, `docproof eval`, rebuilds every number in the README from pinned inputs, so a judge can rerun it.

## Ground truth

Three sources, in order of strength:

1. **Branch drift (AWS CLI).** The v1 and v2 branches share 5,805 example files, and in 1,570 of them the commands differ. Of the 1,696 command pairs that V1 can run on both sides, 96 pass on exactly one side, every time the v2 side. The passing side is a maintainer's fix, and in 91 pairs it also passes under the v1 CLI, so the agent's fix for the v1 side is scored on matching it. The pilot's count of 306 files that use different options holds only 24 of those 91 pairs (D-59). The manifest `docproof/eval/manifests/aws-cli-drift.yaml` holds the ids and counts.
2. **Time travel (any repo with in-repo docs).** Check out the docs from 12 to 24 months ago, run them against today's tools, and compare the agent's fixes with the changes maintainers committed since.
3. **Live rot.** The roughly 90 examples that fail today have no answer key, so they are scored on verified fix rate. A merged upstream PR is the strongest proof of all, and a stretch goal.

## Metrics

Each is reported with a 95% confidence interval.

| Metric | Definition | Target for the demo |
| --- | --- | --- |
| Triage accuracy | Share of failures labeled correctly against 200 hand labels | 85% or better |
| Verified fix rate | Share of real doc bugs fixed to V1 or higher. A doc bug whose session the model API refused before any proposal (`repair.model_unavailable`) was not attempted: it is left out and counted apart, with a note under the table. A records file that never went through `docproof fix` (a scan) measures no fix rate. Under the arm table, a note gives each arm's refused triage calls and repair sessions | 70% or better |
| Maintainer agreement | Share of backtest fixes equivalent to the maintainer's fix (same canonical command, else judged equivalent) | 60% or better |
| False fix rate | Fixes that pass V1 but change what the snippet does, from human review of a sample | Under 5% |
| Abstention quality | Share of "not sure" cases a person agrees were genuinely unclear | 80% or better |
| Cost and speed | Tokens, dollars and seconds per verified fix | Reported per ablation arm |

With 10 to 90 bugs per set, intervals are wide: the pilot's 10 bugs in 800 commands only pin the rate to between 0.68% and 2.29%. The write-up states intervals and avoids claims the sample can't carry. All rates use Wilson intervals.

FR-6 retrieval was measured on December 7, 2026 with `python -m docproof.eval.retrieval --pairs .docproof/eval/drift-pairs.jsonl`, which writes `eval/retrieval.json`. The target of 70% is met: 88 of the 91 scorable pairs have their fix evidence in the reranked top 3, which is 96.7% (95% CI 90.8% to 98.9%). The run made 270 SIE calls.
- **What counts as a hit:** the chunk of the operation the maintainer's fix calls is in the top 3, and those chunks name every option the fix adds.
- **Why the bar is low:** the check is easier than it sounds. In 85 of the 91 pairs the fix keeps the operation the broken command already names. A service-model chunk lists every option of its operation, so all 14 pairs whose fix adds an option have it in the top 3.
- **The three misses:**
  - a custom command with no chunks (`ec2/wait`);
  - a fix that moved to another service (`waf-regional`);
  - one operation outside the top 3 (`pinpoint/tag-resource`).

## Ablation arms

Three arms on identical snippets and seeds:

- **A0, one model for everything:** Gemini 3.8 Flash reads every failure plus full help text, triages and repairs.
- **A1, cheap triage:** Gemini 3.5 Flash-Lite triages, then Gemini 3.8 Flash repairs with full help text.
- **A2, SIE:** SIE triages and retrieves, then Gemini 3.8 Flash repairs with reranked chunks.

Price alone is not the argument for SIE (Flash-Lite triage costs a cent or two for 80 calls), so each arm reports accuracy, latency and calibration as well as cost.

How the arms are run (`docproof/eval/ablate.py`):

- **Same inputs.** Every arm gets the same failures (a scan's failed commands, `--limit` drawn with a seed, plus the broken sides of the backtest pairs) with any earlier triage, repair and verification taken off.
- **A0 and A1 triage without the rules.** The model reads the command, the error and the full reference and answers with a class and a probability that the doc is wrong, as JSON fixed by a schema; the request has no tools. A2 is the pipeline's own triage: the rules, then Classify, with the CLI's parser as the second witness a `doc_bug` needs before repair (D-70). Before D-70 it also asked Decide, whose probability ranked doc bugs below other failures.
- **"Full help text" is the full reference from the service models:** the command's own operation and every operation of its service that takes the options it was refused, each described in full, on the bug card as one chunk. A2 gets at most three chunks from the index and the reranker.
- **Same routing and the same repair.** All arms route with `triage.classify.route` and repair through the same session, policy, screen, audit log, sandbox and independent rerun as `docproof fix`.
- **What each arm reports:** its metrics, triage calls with tokens and dollars, repair sessions by status, SIE calls for triage and for retrieval, wall time, and dollars per verified fix with triage included. SIE calls are counted, not priced. An arm that cannot run (no key, no sandbox) is listed with the reason, never left out.
- **On the free tier, set `GEMINI_RPM`.** `gemini-3.5-flash-lite` allows 15 requests a minute; above that the API answers 429 and the arm loses triage calls and sessions to the quota, not to the model. `GEMINI_RPM=14` spaces every Gemini call of the run. `--arms-from` keeps the arms of an earlier `results.json`, so one arm can be rerun without spending the others' quota again.
- **Held out from the routing choice.** D-70 changed the routing after measuring it, so the ablation that reports it runs on the test half of `decide_check`'s seeded split only (48 drift pairs and 36 labeled pilot failures); the choice was made on the calibration half.

## The harness

1. **Corpus manifests.** A YAML file per corpus pins the repo URL, commit SHA, docs path, tool versions (for example `awscli==1.46.3`) and the sample seed. The repo stores manifests, never copies of the docs. They live in `docproof/eval/manifests/`.
2. **Hand labels.** `docproof label` walks through 200 sampled failures and records class and doc-bug yes or no to a CSV. Budget two hours; this CSV is the triage answer key.
3. **Branch-drift pairs.** `python -m docproof.eval.backtest --manifest docproof/eval/manifests/aws-cli-drift.yaml` pairs the changed commands of every shared file, runs each side under its own CLI and keeps the pairs where exactly one passes V1; the passing side is the maintainer's fix, and it is run again under the broken side's CLI. The pairs, with their text, go to `.docproof/eval/drift-pairs.jsonl`; `docproof eval --pairs` reads them. The full run takes about 35 minutes with 8 workers.
4. **Arms runner.** `docproof eval --arms A0,A1,A2` runs the arms on the same snippets and seeds. It records API token usage, SIE call counts and latency, wall time and dollars per verified fix. The arms' records go to `.docproof/eval/arms/` and their tool calls to `eval/audit.jsonl`.
5. **Report.** `docproof eval` writes `eval/results.json`, `eval/results.md` (the README table) and `eval/results.svg`, with Wilson intervals on every rate, and with `--readme README.md` replaces the table between the `docproof eval` markers. A metric with no input says so and what it needs.

Human reviews (false fix rate, abstention quality) are a CSV with the columns `id,kind,agree,note`. `kind` is `fix` or `abstention`. For a fix, `agree` is `yes` when the fix keeps what the snippet does; for an abstention, `yes` when the case really was unclear.

## When two fixes count as equivalent

Three tests, tried in order:

1. **Same canonical command:** service, operation, positional arguments and sorted options all match. The pilot's `canon()` function in [`pilot/classify_cmd_changes.py`](../pilot/classify_cmd_changes.py) already does this.
2. **Same request (not built):** with `--debug`, botocore logs the operation and its parameters before it tries to connect, even against a dead endpoint. Equal operation, path, query and body mean equal behavior (headers such as User-Agent are ignored), and the log line doubles as evidence in the PR. No run records the request yet, so this test never fires.
3. **Judged equivalent:** Gemini 4 Carbon compares the two with the fixed rubric in [`docproof/eval/judge.py`](../docproof/eval/judge.py): same operation, same options except those that only shape output, and values that differ only as example data of the same kind. Anything but a clear answer is unsure and counts as not agreed. Each judged case, with the judge's reason, goes to `.docproof/eval/arms/<arm>-judged.jsonl`, and a person spot-checks 20% of them. `--no-judge` scores with the first two tests alone.

Many maintainer fixes also change account IDs, names or Regions that a minimal fix has no reason to copy, so the canonical test alone matches few of them; the 60% target depends on the judge.

## Regression tests

The 21 commands the pilot rejected are golden cases in [`tests/golden/pilot_rejected.jsonl`](../tests/golden/pilot_rejected.jsonl), including the 4 harness mistakes, so a parser change that brings back a false alarm fails CI. The tests also pin every row where the port's parsing or classification differs from the pilot's, with the reason.

## Cost of a full evaluation

The 91 backtest pairs alone, 3 arms and up to 3 attempts are at most 819 repair sessions, before the scan's own failures; the judge adds at most 91 calls per arm. A session with Gemini 3.8 Flash at about 6,000 input and 800 output tokens costs under a cent before thinking tokens, and a judge call with Gemini 4 Carbon at about 1,000 input and 300 output tokens about a cent, also before thinking tokens, so the whole evaluation is a few dollars to the low tens, inside the week's budget. If Sunday runs short, the cut line is `--limit 30` on the scan's failures, intervals included.
