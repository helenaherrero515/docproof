# Golden cases

Regression cases taken from the pilot. They keep the harness honest: a parser or triage change that brings back a false alarm must fail CI.

## `pilot_rejected.jsonl`

The 21 commands the pilot's V1 check rejected, one JSON object per line. The fields `file`, `idx`, `cmd`, `outcome`, `rc` and `err` come from [`pilot/v1_sample.jsonl`](../../pilot/v1_sample.jsonl); `id` is `<file>#<idx>`; `expected_class` is the triage class the pipeline must assign.

| `expected_class` | Count | What they are |
| --- | --- | --- |
| `doc_bug` | 10 | The real bugs listed in the research doc |
| `placeholder` | 5 | Example IDs shorter than the schema's minimum length |
| `needs_fixture` | 4 | "Blob values must be a path to a file" |
| `environment_or_harness` | 2 | A merged RST block and a pipe written without spaces |

The labels were assigned from the pilot write-up. Confirm them during hand labeling.

`lambda/invoke.rst#1` is labeled `doc_bug` for the v1 target it was run against. It is valid for CLI v2, which makes it the "not sure" case in the demo: the right response is to ask which version the doc targets.

## `omics_create_share.record.json`

The example snippet record from [docs/DATA_MODEL.md](../../docs/DATA_MODEL.md). It must validate against `docproof/schemas/snippet.schema.json`.
