# Data model

Four data shapes carry the whole system: the snippet record, the audit line, the corpus manifest and the label file. The snippet record is the contract between every pipeline stage and between the two workstreams described in [ORCHESTRATION.md](ORCHESTRATION.md#build-orchestration).

## Snippet record

Each snippet travels as one JSON record that every stage adds to. The schema is [`docproof/schemas/snippet.schema.json`](../docproof/schemas/snippet.schema.json); every record must validate against it (FR-2).

This is the real omics case from the pilot. The scores stay null until a run fills them in:

```json
{
  "id": "omics/create-share.rst#0",
  "source": {"repo": "aws/aws-cli", "sha": "f3362d8", "line": 5},
  "target": "awscli==1.46.3",
  "kind": "command",
  "code": "aws omics create-share --resource-arn \"arn:aws:omics:...\" --principal-subscriber \"123456789012\" --name \"my_Share-123\"",
  "facts": {"placeholders": ["555555555555", "123456789012"], "files": [], "output_id": "omics/create-share.rst#output0", "output_keys": ["shareId", "name", "status"]},
  "shape": {"unknown_keys": ["name"]},
  "run": {"level": "V1", "outcome": "rejected_unknown_option", "error": "Unknown options: --name, my_Share-123"},
  "triage": {"class": "doc_bug", "classify_score": null, "decide_p": null, "rule": "option_not_in_model"},
  "evidence": ["omics CreateShare input: resourceArn, principalSubscriber, shareName"],
  "repair": {"status": "fixed", "reason": "", "attempts": 1, "cost": {}},
  "fix": {
    "code": "... --share-name \"my_Share-123\"",
    "level": "V1",
    "evidence": "omics create-share (CreateShare) input: --resource-arn resourceArn (string, required), ...",
    "attempts": 1,
    "request": "CreateShare(resourceArn, principalSubscriber, shareName)",
    "output_keys": ["shareId", "shareName", "status"],
    "intent_p": null,
    "approved_by": null
  }
}
```

The same record lives in [`tests/golden/omics_create_share.record.json`](../tests/golden/omics_create_share.record.json) and is validated against the schema in the test suite.

### Who writes what

| Section | Written by | Fields |
| --- | --- | --- |
| `id`, `source`, `kind`, `code`, `language` | `ingest` | See "Ids and code" below |
| `conversion` | `ingest` | Only on a snippet from a converted document (a PDF). `confidence` (`ok` or `low`), `flags` (why it is low, for example `typographic_dash` or `dangling_continuation`), `repairs` (what ingest undid, for example `typographic_quotes`) and `original` (the block before those repairs). A `low` snippet is run but never repaired: it goes to a person |
| `target` | the CLI | A pinned tool version such as `awscli==1.46.3`, from `--target` |
| `facts` | `extract` | `output_id` (the output block that documents the command's result: the first `output` block after it in the same file) and `output_keys` (the top-level keys of that block's JSON) today; `placeholders`, `files`, prerequisites and env vars once the model extraction exists. On a Python snippet that uses the Anthropic SDK, `model_ids` (FR-13): one entry per Claude model id literal passed as `model=` to an Anthropic client, with `id`, `line` in the snippet, `status` (`active`, `deprecated`, `retired` or `unknown`), `replacement` (the proposed current id, or null) and `source` (`models_api` when the live list decided, `pinned` for the table in `retrieve/sources/anthropic_models.py`). A `retired` id sets `triage` to `doc_bug` with rule `retired_model_id`; the replacement is a proposal and never a `fix` |
| `shape` | `verify` | `unknown_keys`: dotted paths of documented output keys that the operation's output shape in the service model does not have, for example `Reservations[].Instances[].Foo`. Present only when a comparison ran; an empty list means the output matched |
| `run` | `sandbox` | `level` of the check that produced the outcome, `outcome`, `error` (the last 2,000 characters of stderr), `returncode`, `duration` in seconds; with `docproof scan --fixtures` (FR-3), `fixtures`: the paths under `/work` written before the run from blocks on the same page that show the file (`Contents of ``x.json``::`), present only when one was |
| `v2` | `sandbox` | The run against the emulator, for a command that passed V1 and only with `--level V2`: `level` (always `V2`), `outcome`, `error`, `output` (what the command printed, up to 20,000 characters), `returncode`, `duration`, and `fixtures` as in `run`. It never changes `run` |
| `versions`, `version_only` | `sandbox` | Only with `docproof scan --also-target` (FR-12): every command that ran at V1 runs again at V1 under each extra target. `versions` maps each target of the matrix, the record's own included, to its V1 outcome. `version_only` lists the targets it passes under, and is present only when it passes under some and every other target's outcome is a `rejected_*` one. A record whose own target is not in `version_only` is never repaired: `docproof fix` hands it to a person, who says which version the page targets. Neither changes `run` |
| `triage` | `triage` | `class`, `rule` (the id of the deterministic rule that decided it, when one did), `classify_score` (SIE Classify), `parser_rejected` (SIE triage: the tool's parser rejected the command as written, the second witness for a doc bug, D-70), `decide_p` (the triage model's own probability in ablation arms A0 and A1, which also set `model`; SIE Decide's in records written before D-70, which no longer asks it). `docproof.triage.classify.route` turns the section into the next step: repair, human or report |
| `evidence` | `retrieve` | The top chunks handed to the repair agent |
| `screen` | `extract` | What the injection screen kept from the repair agent: `guard` (`used`, `not_used` or `unavailable`), `guard_error`, `pieces` screened, `unscreened` (pieces only the rules read), `html_comments` dropped, and `withheld`, one entry per piece with `where` (`prose`, `comment` or `code`), `line`, `rule`, `reason` and the start of the `text` |
| `repair` | `agent` | How the repair session ended: `status` (`fixed`, `needs_human` or `failed`), `reason`, `attempts` (proposals made), `model_unavailable` (true when it failed because a model call was refused or failed before any proposal: the doc bug was not attempted, and the verified fix rate counts it apart) and `cost`: `model`, `usd` (null when the model has no known price), `turns`, `input_tokens`, `output_tokens` (thinking tokens included), `thinking_tokens`, `cached_input_tokens` and `seconds` |
| `fix` | `agent`, then `verify` | Present only when a proposal passed its rerun. `code`, `level` (set by the independent rerun, see `verify`), `evidence` (the chunk the proposal cited), `attempts`, `intent_p` (SIE Decide; null when it was not or could not be asked), `approved_by` ("<name> <UTC time>", written only by an approval); later `request` (the botocore request line) and `output_keys` |
| `verify` | `verify` | The independent rerun of the fix: `level` (the highest level that passed, or null) and `runs`, one entry per level tried with `outcome` and `error`. `fix.level` is copied from here. A fix that passed no level is moved out of `fix` into `verify.rejected` |
| `pr` | `report` | What happened when the fix was offered as a pull request: `status` (`opened`, `declined`, `blocked`, `push_failed` or `pr_failed`), `repo`, `branch`, `commit`, `reason`, `url`, `approver`, `time` |

A stage only writes its own section. A missing section means the stage has not run or did not apply (a snippet that passes V1 has no `evidence` or `fix`, and no `triage` unless the emulator could not run it at V2). A failed run with no `triage` section is undecided: no rule was certain, and it waits for model triage (`docproof scan --model-triage`).

The output shape check does not run for a command whose output the model cannot describe: one with `--query`, a non-JSON `--output` or `--generate-cli-skeleton`, one whose documented output is not a JSON object, and one that is not a modeled operation (`aws s3 cp`).

### Ids and code

- A `command` block's id is `<file>#<n>`, where n is its 0-based index among the command blocks of that file. This matches the `idx` in `pilot/v1_sample.jsonl`. Other kinds use `<file>#<kind><n>`, counting within the kind, for example `omics/create-share.rst#output0`.
- `file` is a POSIX-style path relative to the scanned root.
- `source.line` is the 1-based line of the block's first line of code.
- For a PDF, `source.markdown` is the saved Markdown conversion (`.docproof/markdown/<sha256 of the PDF>.md`) and `source.line` counts in that file.
- For a notebook (`.ipynb`), `source.line` counts lines in the notebook's JSON file, at the line that stores the block's first line of code, and `source.cell` is the 0-based index of the cell. A code cell is one block. A `%%bash` or `%%sh` cell, and a python cell whose lines all start with `!`, is a `bash` block without the magic line or the `!`.
- `code` is the block as written in the doc: dedented, with line breaks and continuations kept. Nothing is normalized at ingest, so a later fix can be a minimal diff. `docproof.extract.shell.normalize` joins continuations when a command is parsed.
- `language` for an RST command block is `bash`, or `cmd` when a line ends in `^` (a Windows continuation).

### Enumerations

**`kind`** (FR-2): `command`, `config`, `output`, `pseudo-code`. Only `command` snippets are executed.

**Level** (see [ARCHITECTURE.md](ARCHITECTURE.md#verification-levels)): `V0`, `V1`, `V2`, `V3`.

**`triage.class`** (FR-5), six classes:

| Value | Meaning | Next step |
| --- | --- | --- |
| `doc_bug` | The doc is wrong for its target version | Repair |
| `placeholder` | A placeholder value fails the schema (for example an ID that is too short) | Report, low severity |
| `needs_fixture` | The command needs a local file or resource that the sandbox does not have | Create the fixture and rerun (FR-3) |
| `emulator_gap` | The emulator lacks the API | Stop at V1 and say so |
| `environment_or_harness` | The failure comes from the sandbox or the parser, not the doc | Fix the harness, never the doc |
| `needs_credentials` | Only a real account can run it | V3, waits for approval |

**`run.outcome`** is a free string because each level and tool has its own outcomes. The V1 AWS CLI outcomes inherited from the pilot are:

`accepted_by_cli`, `rejected_unknown_option`, `rejected_unknown_command`, `rejected_param_validation`, `rejected_missing_required`, `rejected_binary_format`, `rejected_malformed_value`, `rejected_argument_syntax`, `needs_local_file`, `exit_zero_no_network`, `timeout`, `other`, `skipped_shell_features`, `skipped_unparseable_quotes`, `skipped_not_aws`.

Three were added in the port:

| Outcome | Meaning |
| --- | --- |
| `rejected_url_param_fetch` | CLI v1 tried to fetch a parameter value that starts with `http://` or `https://`. The pilot counted this as accepted |
| `skipped_windows_shell` | The block is a Windows `cmd` or PowerShell example. It is not run through the POSIX parser |
| `sandbox_error` | The container never ran the command (Docker failure, tool missing from the image). It says nothing about the doc: report it as "can't verify" |

`accepted_by_cli` and `exit_zero_no_network` are the passing outcomes. Classification reads the last 600 characters of stderr, as the pilot did.

The V0 syntax check returns `parses`, `syntax_error`, `not_checked` (no parser for that language) or a `skipped_*` outcome. For bash it never returns `syntax_error`: the shell parser also fails on valid input, so its failure proves nothing.

**`v2.outcome`** has its own values, because at V2 the emulator answers: `executed` (the pass), `emulator_not_implemented`, `emulator_error`, `missing_resource`, `already_exists`, `service_error`, `emulator_unreachable`, `timeout`, `sandbox_error`, `other`, and the V1 refusals when the CLI still rejects the command. Rules map the first five failures to `emulator_gap`, `needs_fixture` and `environment_or_harness` (rule ids start with `v2_`); none of them is ever `doc_bug`, and `service_error` is left undecided.

An outcome is what the tool said; a class is what it means. The mapping is not one to one (see the table in [RESEARCH.md](RESEARCH.md#raw-harness-labels-versus-hand-triage)), which is why triage exists.

## Audit line

`audit/actions.jsonl` is append-only, one JSON object per line (SR-6). Nothing is rewritten: the decision on a tool call and its later result are two lines with the same `tool_use_id`.

| Field | Content |
| --- | --- |
| `time` | UTC timestamp, to the millisecond |
| `tool` | Tool name, for example `run_snippet`. A name the model asked for that is not a tool is logged as it was sent, with decision `deny`. Four names are not agent tools: `push_branch` and `open_pr` (the approval), `injection_screen` (a piece withheld from the agent, decision `deny`, rule `screen.<rule>`) and `verify_intent` (a fix under the intent threshold, decision `ask`, rule `verify.intent`) |
| `tool_use_id` | The model's id for the call, or `call-<n>` when it sent none; ties a decision line to its result line |
| `args_hash` | SHA-256 of the tool arguments. The arguments themselves are not stored |
| `decision` | `allow`, `deny` or `ask` |
| `rule` | Id of the policy rule that decided, for example `allow.tool` or `deny.regex.1` |
| `reason` | Why, for deny and ask |
| `approver` | Who answered an `ask`, and when |
| `result` | Outcome of the call, for example `V1 accepted_by_cli` or `blocked` |
| `cost` | Tokens and dollars attributed to the call |
| `denied_input` | On a deny only: the first 300 characters of each argument, with credentials masked |

## Corpus manifest

A YAML file per corpus in `docproof/eval/manifests/` pins the repo URL, commit SHA, docs path, tool versions and the sample seed, so a run can be reproduced (NFR-3). See [`aws-cli-v1.yaml`](../docproof/eval/manifests/aws-cli-v1.yaml). A manifest for pages that are not in a repository, such as [`case3-aws-blog-2019.yaml`](../docproof/eval/manifests/case3-aws-blog-2019.yaml), lists the URLs, the snapshot date, where to save each page and what every command did on that date.

## Label file

`docproof label` writes a CSV with one row per sampled failure. The columns are `id`, `class` (one of the six), `doc_bug` (`yes` or `no`), `note`, `target` and `outcome`. Rows are appended as they are answered, and a snippet already in the file is not asked again. The person labeling is not shown what triage decided. 200 rows form the triage answer key used in [EVALUATION.md](EVALUATION.md).

## Golden cases

[`tests/golden/pilot_rejected.jsonl`](../tests/golden/pilot_rejected.jsonl) holds the 21 commands the pilot's CLI check rejected, each with an `expected_class`. A parser change that brings back a false alarm must fail CI.
