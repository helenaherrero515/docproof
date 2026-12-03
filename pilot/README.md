# Pilot

The scripts and raw results behind the numbers in [docs/RESEARCH.md](../docs/RESEARCH.md#3-a-pilot-on-awss-own-cli-docs-found-real-breakage). They are kept as they were run, as reference for the port into `docproof/`. Nothing in the package imports from here.

Run on Dec 2, 2026 against `aws/aws-cli` branch `develop` at `f3362d8`, with `awscli` 1.46.3 and botocore 1.43.62.

| File | What it does |
| --- | --- |
| `run_examples.py` | Runs every example command through client-side validation only. Each command runs as an argument list with `--endpoint-url` aimed at a closed local port, so no request can reach AWS. This is the V1 check |
| `compare_trees.py` | Compares two example trees (v1 against v2, or old against new): files, command blocks, and whether the common files differ in commands, output or prose. Also holds the RST `parse()` used by the other two scripts |
| `classify_cmd_changes.py` | For files whose commands differ, canonicalizes each command and reports reordering, or which flags were added or removed. Its `canon()` is the first equivalence test in the backtest |
| `v1_sample.jsonl` | Results for the random sample of 800 of 7,049 commands (seed 7): `file`, `idx`, `cmd`, `outcome`, `rc`, `err` |

## Reproducing

```bash
git clone https://github.com/aws/aws-cli corpora/aws-cli
git -C corpora/aws-cli checkout f3362d8
pip install awscli==1.46.3
python -I pilot/run_examples.py corpora/aws-cli/awscli/examples "$(which aws)" out.jsonl 8 800
```

Run it inside a container with networking off. A dead endpoint alone is not a network guarantee, because botocore adds host prefixes for some APIs.

## Reading the results

| `outcome` | Count |
| --- | --- |
| `accepted_by_cli` | 720 |
| `needs_local_file` | 55 |
| `rejected_unknown_option` | 11 |
| `rejected_malformed_value` | 5 |
| `rejected_param_validation` | 5 |
| `skipped_shell_features` | 3 |
| `skipped_unparseable_quotes` | 1 |

These are the script's automatic labels. Hand triage of the 80 that did not pass gives 10 doc bugs, 59 that need a local file, 5 placeholders, 2 harness artifacts and 4 skipped. The difference is explained in the research doc, and the 21 `rejected_*` rows are the golden cases in [`tests/golden/`](../tests/golden/README.md).

One change from the raw output: the throwaway home directory path in two error messages was normalized to `/home/runner/fakehome`.

## Known limits, fixed in the port

- Pipelines are split on `" | "`, so a pipe written without spaces (`loa.loaContent|base64`) was passed to the CLI.
- Redirects are split on `" > "` even inside a quoted string, which broke the quotes of an SQL query in `athena/create-named-query.rst`.
- `$` and backticks inside single quotes were treated as shell features and the command skipped; `$5000` inside double quotes was not.
- Blocks labeled `(Windows)::` with `^` continuations were run as bash and reported as doc bugs.
- A failed fetch of an `https://` parameter value was counted as accepted, because the message mentions the endpoint URL.
- "Blob values must be a path to a file" is labeled `rejected_malformed_value`; it means a missing fixture.
- The RST parser ended a block only at column 0, so prose indented inside a list item could be merged into a command. (The merged block in `ec2/create-fleet.rst` is not this: the source file itself lost a line break.)

The effect of these on the 800 results is listed in the research doc under "Corrections from the port".
