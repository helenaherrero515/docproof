# Research

Evidence behind DocProof: why docs rot, what exists today, what a pilot on real AWS CLI docs found, which stack is available, and how the result will be proven. Requirements derived from this live in [PRD.md](PRD.md).

## 1. Docs rot quietly, and the evidence is strong

Broken docs are the norm. In the largest study of tutorial executability, only 13% of code blocks ran as written, and no tutorial ran start to finish even with human help.

| Study | What was measured | Finding |
| --- | --- | --- |
| [GitHub Open Source Survey 2017](https://opensourcesurvey.org/2017/) | 5,500 randomly sampled open source participants | 93% call incomplete or outdated docs a pervasive problem; 60% of contributors rarely or never touch docs |
| [Docable, ESEC/FSE 2020](https://ssmirr.github.io/publications/tutorials/docable.pdf) | 663 Ubuntu tutorials, 14,876 code blocks | 13% of blocks ran as written (26% after adding `-y` to apt); 52.3% with human annotation on a 40-tutorial sample; zero tutorials ran end to end |
| [Pimentel et al., Empirical Software Engineering 2021](https://link.springer.com/10.1007/s10664-021-09961-9) | 863,878 runs of valid Jupyter notebooks | 24.11% ran without errors and 4.03% reproduced their results; AttributeError and KeyError were often tied to library API changes |
| [DOCER, Tan, Wagner and Treude](https://arxiv.org/html/2307.04291v1) | The 1,000 most-starred GitHub projects | 28.9% had at least one outdated code reference in their docs |
| [Context rot, Treude and Baltes, June 2026](https://arxiv.org/pdf/2606.09090) | 612 AI config files (CLAUDE.md, AGENTS.md and others) in 356 repos | About 23% of repos had a stale code reference; 64% of 50 checked flags were genuine |

What this means for the design:

- **The error message is half the product.** Docs go stale with no crash, so simply running every snippet and showing the failure already beats today's "wait for a reader to complain" loop.
- **Most failures are not API drift.** Docable's failures were mostly interactive prompts, missing setup steps, paid services and volatile output such as PIDs and IPs. DocProof must classify each failure and refuse to "fix" problems that belong to the environment, not the docs.
- **Output checks must be structural.** IDs, timestamps and IPs change on every run, so expected output is compared by shape (keys, types, line patterns), never byte for byte.
- **Paid services are a safety class, not a bug.** Snippets that need real accounts map straight onto the track's rule that money-spending actions wait for a person.
- **The cost of rot went up.** Coding agents now read docs and config files as instructions, so a stale snippet misleads an agent as well as a human. That is the "why now" for this project.

For course content such as cert-prep eBooks and practice exams, the exposure is higher than average. Cloud CLIs, SDKs and model names change every few months, and the reader is usually a learner who cannot tell a broken command from their own mistake.

## 2. Prior art splits in two, and the middle is empty

Tools that run doc snippets don't fix them, and AI agents that fix docs don't run anything. DocProof sits in the gap: run, diagnose, fix, rerun, and open a PR with the evidence.

| Tool | What it does | Runs snippets | Fixes them |
| --- | --- | --- | --- |
| [pytest-examples](https://pypi.org/project/pytest-examples/) (Pydantic) | Lints and runs Python examples in Markdown and docstrings | Yes, Python only | Only formatting and printed output, not broken APIs |
| [Doc Detective](https://github.com/doc-detective/doc-detective) | "Docs as tests": browser, API, shell and code actions, inline or in spec files | Yes, once someone writes the tests | No, reports pass or fail |
| [Runme](https://github.com/runmedev/runme) | Runs Markdown code blocks as runbooks, with state kept across cells | Yes, shell and many runtimes | No, and it doesn't check expected output |
| [Docable](https://ssmirr.github.io/publications/tutorials/docable.pdf) (research) | Executes tutorials step by step, with human annotations | Yes | No |
| [DOCER](https://arxiv.org/html/2307.04291v1) (research) | Flags code names in docs that vanished from the source | No, static matching across two snapshots | No |
| [Mintlify Autopilot](https://www.mintlify.com/docs/autopilot.md) | Paid agent that drafts doc updates when your merged code changes | Not according to its docs | Yes, as text PRs for review |
| [Promptless](https://news.ycombinator.com/item?id=43092522) (YC W25) | Agent that drafts doc updates from PRs, support tickets and Slack | Not described | Yes, as drafts |

Three findings shape the product:

1. **Execution tools need authored tests.** Doc Detective and pytest-examples only check what someone wired up. DocProof infers what to run, what it needs and what output to expect from the prose itself.
2. **AI doc agents watch your own repo.** Mintlify and Promptless react to changes in code you own. A course author's snippets break because someone else's tool changed (AWS shipped CLI v2, a model got retired), so there is no diff in their repo to watch. Execution is the only trigger that sees that kind of breakage.
3. **Nobody ships proof with the fix.** The AI writers produce text for review. DocProof attaches a before-and-after run log and a verification level to every change, which is exactly what the track asks for.

The closest product is Mintlify Autopilot. DocProof handles what it does not: docs whose breakage comes from upstream tools, PDF eBooks, and fixes that are verified by running them.

## 3. A pilot on AWS's own CLI docs found real breakage

AWS's official CLI examples contain roughly 90 commands that today's CLI rejects (95% confidence interval: 48 to 161). The pilot ran a random sample of 800 of the 7,049 example commands in the aws-cli repo through the CLI with networking cut off, and 10 failed on real doc bugs.

> This section reports the pilot as it was run. Rerunning it through `docproof scan` corrected the count to 8 doc bugs, roughly 70 across the set (36 to 138). See [Corrections from the port](#corrections-from-the-port-dec-3).

Pilot inputs: `aws/aws-cli` branch `develop` at `f3362d8` (Dec 2, 2026), 800 of 7,049 commands, `awscli` 1.46.3 with botocore 1.43.62. The scripts and the raw results are in [`pilot/`](../pilot/README.md).

How the check works: each command runs as an argument list (no shell) with `--endpoint-url` aimed at a closed local port. If the CLI accepts a command, the only error is "Could not connect to the endpoint URL". Anything else is a rejection before a request could leave the machine, so this check (V1, see [ARCHITECTURE.md](ARCHITECTURE.md#verification-levels)) needs no AWS account and no emulator.

The 10 real bugs, all present on the `develop` branch as of Dec 2, 2026:

| Example file | What's wrong | Fix |
| --- | --- | --- |
| `ec2/get-ipam-pool-cidrs.rst`, `ec2/describe-ipam-pool-allocations.rst`, `ec2/create-ipam.rst` | Windows `^` line continuations inside a bash block | `\` continuations |
| `redshift/accept-reserved-node-exchange.rst` | `/` used as a line continuation | `\` continuations |
| `codecommit/merge-pull-request-by-squash.rst` | `--name` is not an option | `--author-name` (checked, accepted) |
| `omics/create-share.rst` | `--name` is not an option | `--share-name` (checked, accepted) |
| `codecommit/batch-disassociate-approval-rule-template-from-repositories.rst` | Unquoted value with spaces, plus a stray comma | Quote the template name; space-separate the repository names |
| `lakeformation/get-work-unit-results.rst` | The page runs `get-work-units` instead | `get-work-unit-results` (checked, accepted) |
| `ivs-realtime/update-stage.rst` | Malformed JSON: a missing comma and an extra brace | Repaired JSON |
| `lambda/invoke.rst` | The v1 docs use `--cli-binary-format`, which only CLI v2 has | Version-specific blocks, or state the CLI version |

The other 70 outcomes that did not pass matter more than the bugs:

- **Needs a local file, 59.** For example `--body MySampleImage.png`. Not a doc bug: the sandbox needs fixture files.
- **Placeholder fails the schema, 5.** For example `--access-key-id ABCDEXAMPLE` is shorter than the 16-character minimum, while AWS's standard `AKIAIOSFODNN7EXAMPLE` passes. Low severity, cheap to fix.
- **Harness artifacts, 2.** A pipe written without spaces, and an RST block the quick parser merged. A real shell parser removes these.
- **Skipped, 4.** Commands that use shell variables or substitutions.

Lessons for the design:

1. **Triage is most of the work.** Seven of every eight commands that did not pass were not doc bugs. A loop that "fixes" every failure would damage good docs, so classification comes before repair.
2. **Docs must name their target version.** `lambda/invoke.rst` is right for v2 and wrong for v1. DocProof runs each doc against its declared target, or against a version matrix.
3. **A dead endpoint is not a network guarantee.** botocore adds host prefixes for some APIs (the omics call went to `analytics-127.0.0.1`), so checks also run with networking switched off.
4. **Two copies drift apart.** Of 5,805 example files shared by the v1 and v2 branches, 306 use different options, for example `--repo` on one branch and `--repository` on the other. A fix that landed on one branch is ground truth for the other, which feeds the backtest.
5. **V1 is cheap.** One command costs about 0.34 seconds, so the full 7,049-command scan fits in roughly 20 minutes on 2 CPUs.

### Raw harness labels versus hand triage

The pilot script's automatic labels and the hand triage above do not line up one to one, which is itself a finding for the triage rules:

| Raw outcome in `pilot/v1_sample.jsonl` | Count | Hand triage |
| --- | --- | --- |
| `accepted_by_cli` | 720 | Passes V1 |
| `needs_local_file` | 55 | Needs a fixture |
| `rejected_unknown_option` | 11 | 9 doc bugs, 2 harness artifacts |
| `rejected_malformed_value` | 5 | 4 need a fixture ("Blob values must be a path to a file"), 1 doc bug (malformed JSON) |
| `rejected_param_validation` | 5 | 5 placeholders that fail the schema |
| `skipped_shell_features`, `skipped_unparseable_quotes` | 4 | Skipped |

So the 21 `rejected_*` rows are 10 doc bugs, 5 placeholders, 4 fixture cases and 2 harness artifacts. They are the golden regression cases in [`tests/golden/`](../tests/golden/README.md). The first rule to add when porting the pilot: "Blob values must be a path to a file" means a missing fixture, not a malformed value.

### What the service models add (Dec 3)

The pilot's lesson was that an unknown option needs a second witness: an option the doc got wrong and a command the parser cut wrong give the same error. The botocore service models are that witness. Read as data from the sandbox image, with the CLI's naming rules and its customizations of single operations applied, they say which options each of the CLI's operations takes.

- **Coverage.** All 6,776 commands in the corpus that name a service operation resolve to a modeled operation; the other 242 parsed commands are written in the CLI itself (`aws s3 cp`, `aws configure`).
- **No false alarms on the sample.** The model flags an unknown option in 4 of the sample's 800 commands, and the CLI rejected all 4. It flags none of the 722 the CLI accepted.
- **Triage.** Three of those four become rule-decided doc bugs (omics, lakeformation, codecommit merge). The fourth, `lambda/invoke.rst`, uses `--cli-binary-format`, which only CLI v2 has, so it goes to a person. The rules now settle 68 of the 73 failures.
- **Across the corpus.** The model flags 30 commands in all 7,049. The 26 outside the sample have not been run yet.
- **Output shape, for free.** The documented JSON output of 4,552 commands was compared with the operation's output shape. 100 show keys the model does not have. `omics/create-share.rst` documents `name` where the API returns `shareName`: the same rename that broke its command. The list also holds artifacts such as `ResponseMetadata`, so it needs a hand review before any number is quoted from it.

### Corrections from the port (Dec 3)

Porting the pilot into `docproof scan` and rerunning the same 800 commands in the sandbox reproduced 791 of the 800 outcomes. The other 9 differ for reasons checked against the source files, and they change the pilot's headline count from 10 real doc bugs to 8.

| Example | Pilot said | What it is | Now |
| --- | --- | --- | --- |
| `ec2/create-ipam.rst#1`, `ec2/describe-ipam-pool-allocations.rst#3`, `ec2/get-ipam-pool-cidrs.rst#1` | Doc bug: `^` continuations in a bash block | Not a bug. Each is a block labeled `(Windows)::` that sits next to a correct `(Linux)::` block. The pilot ran Windows examples through a POSIX parser | `skipped_windows_shell` |
| `ec2/create-fleet.rst#3` | Harness artifact: the parser merged two blocks | A real doc bug. The source lost a line break (`file://file_name.jsonContents of file_name.json::`), and docutils reads one literal block there too | `rejected_unknown_option`, expected class `doc_bug` |
| `directconnect/describe-connection-loa.rst#0` | Harness artifact | Confirmed: `loa.loaContent\|base64` is a valid pipe that the pilot's split on `" \| "` missed | `accepted_by_cli` |
| `athena/create-named-query.rst#0` | Skipped, unparseable quotes | A third harness artifact: the pilot split on a `>` inside a quoted SQL string | `accepted_by_cli` |
| `autoscaling/create-auto-scaling-group.rst#2`, `autoscaling/describe-auto-scaling-groups.rst#5` | Skipped, shell features | `'$Latest'` and backticks inside single quotes are literal text | `accepted_by_cli` |
| `comprehend/classify-document.rst#0` | Accepted | `--text "... to win $5000"` is in double quotes, so a shell sends "to win 000". A likely doc bug that V1 cannot see | `skipped_shell_features` |
| `kms/update-custom-key-store.rst#4` | Accepted | CLI v1 tries to fetch the `https://` value of `--xks-proxy-uri-endpoint`. The pilot counted the failed fetch as acceptance | `rejected_url_param_fetch`, undecided |

Corrected reading of the sample: 8 confirmed doc bugs in 800 commands (redshift, the two codecommit files, omics, lakeformation, ivs-realtime, lambda/invoke and ec2/create-fleet), which puts the whole set at roughly 70 broken commands (95% Wilson interval: 36 to 138). Two more are candidates that need a closer look (comprehend and kms).

Three things follow for the design:

1. **A Windows block is not a bash block.** Across the corpus, 81 `^` continuation lines sit in 27 files, and every one is presented as a Windows example. Ingest tags them `cmd` and V1 skips them.
2. **`/` as a continuation is a real bug.** 8 files in the corpus use it, none labeled Windows. Only the redshift file is in the sample.
3. **The pilot's own numbers needed triage.** Three of its ten "doc bugs" were harness mistakes and one of its two "harness artifacts" was a doc bug. This is the same lesson as before, applied to ourselves: classify before counting.

## 4. The stack exists, with three constraints to plan around

Every piece DocProof needs is available today. Three constraints shape the build: LocalStack now needs an account, the SIE (Superlinked Inference Engine) docs that were reviewed don't show the Decide and Guard call shapes, and the cheapest general model is cheap enough that SIE has to win on more than price. The model rows below were changed on December 4, when the build moved from Claude to Gemini (D-50 in [DECISIONS.md](DECISIONS.md)).

| Part | Choice | Constraint and fallback |
| --- | --- | --- |
| Repair model | Gemini 3.8 Flash (`gemini-3.8-flash`, $0.75 in / $3.75 out per million tokens through December 31, 2026, then $1.50 / $7.50); Gemini 4 Carbon ($4 / $20) for judging equivalence ([pricing](https://aistudio.google.com/docs/pricing), [models](https://aistudio.google.com/docs/models)) | Output price includes thinking tokens. 3.8 Flash has a free tier; 4 Carbon does not |
| Agent runtime | DocProof's own loop over the Gemini API with [function calling](https://aistudio.google.com/docs/function-calling) (`google-genai` 3.7): the model asks for a call and the loop runs it | Google recommends its newer Interactions API, which stores every exchange unless told not to; `generateContent` is called legacy but fully supported, and keeps nothing. Automatic function calling in the SDK must be switched off |
| SIE access | [SIE Serverless](https://superlinked.com/docs/cloud/quickstart/): `pip install sie-sdk`, `SIEClient()` reads `SIE_API_KEY` | Use a US-region key (EU keys cannot run inference yet). Rate limits return 429 with `Retry-After`. Check each model against the catalog's "On Serverless" filter; run SIE's CPU image locally for any that are missing |
| SIE models | Search: BGE-M3, SPLADE-v3, Qwen3 reranker. Structured output: GLiNER2 (schema mode). Classify: GLiClass. Decide: laya or gliner2.5-decide. Guard: Qwen3Guard or Granite Guardian. PDFs: Docling ([task table](https://raw.githubusercontent.com/superlinked/sie/main/README.md), [extract docs](https://superlinked.com/docs/extract/)) | The extract page documents GLiNER entities (with a 0 to 1 `score`), GLiNER2's `output_schema` and GLiClass `classifications`, but not Decide or Guard. Confirm those call shapes on day 1. Done from the SDK source on Dec 3, along with which models are on Serverless: see [ORCHESTRATION.md](ORCHESTRATION.md#sie-calls) |
| AWS emulator | [Moto server](https://docs.getmoto.org/en/latest/docs/server_mode.html): `pip install moto[server]`, `moto_server`, port 5000 | [LocalStack has required an auth token since March 23, 2026](https://blog.localstack.cloud/localstack-single-image-next-steps/), and its free plan targets non-commercial use. Superlinked may reuse the repo, so Moto is the default and LocalStack is optional |
| Sandbox | Docker, one container per run, no real credentials, dummy keys only | V1 checks run with networking off; V2 runs on a private network that holds only the emulator |

Where SIE earns its place, from the pilot numbers:

- **Triage, not repair, is the volume.** Of 80 commands that did not pass, 70 were not doc bugs. If the LLM triages everything, it reads all 80; with SIE Classify and Decide in front, it reads only the 10 bugs plus the uncertain cases.
- **Retrieval keeps prompts small.** Help text, changelogs and service models are large. SPLADE handles exact names like `--share-name`, and the reranker hands the LLM a few short chunks instead of a whole help page.
- **Probabilities give the "not sure" path.** Decide returns a probability, so a fix below the threshold goes to a person instead of into a PR.
- **Price alone is not the argument.** Gemini 3.5 Flash-Lite costs $0.30 per million input tokens, so 80 triage calls cost a cent or two. The ablation must therefore report accuracy, latency and calibration, and test Flash-Lite as a triage baseline next to SIE. SIE's other advantage is that private content, such as paid eBooks, can stay on self-hosted models.

Budget for the week: the $20 SIE starter credit, a few dollars of Gemini API usage, and free Moto. A repair session with Gemini 3.8 Flash at about 6,000 input and 800 output tokens costs under a cent before thinking tokens.

## 5. How to prove it works, and what could go wrong

The proof rests on two measurements: a backtest against fixes that real maintainers made, and an ablation that runs the same broken snippets with and without SIE. Ground truth, metrics, arms and the harness are specified in [EVALUATION.md](EVALUATION.md).

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| A plausible fix passes V1 but changes what the snippet does | Medium | High | Minimal-diff rule, a Decide check that the fix still matches the prose, and human approval before any PR |
| A SIE model is not on Serverless, or a call shape differs from the docs | Medium | Medium | Smoke-test every call on day 1; local CPU image as fallback; Gemini 3.5 Flash-Lite behind a flag (D-50) |
| PDF extraction breaks code (indentation, quotes, ligatures) | Medium | Medium | Prefer source Markdown; parse-check extracted code and flag low-confidence blocks; demo PDFs with clean text layers |
| The emulator lacks an API | High | Low | Stop at V1 and say so; never label a fix above the level reached |
| Docs contain instructions aimed at the agent | Low | High | Guard on ingested prose; no raw shell for the agent; allowlisted tools only |
| Scope creep into more languages and tools | High | High | Cut line: bash, AWS CLI and Python only until the demo is recorded |
| Bot PRs annoy upstream maintainers | Medium | Medium | Demo PRs go to a fork; at most one or two hand-reviewed upstream PRs |

## Sources

- Infer-a-Thon problem statements (Superlinked x GeekRoom): track rules, demo requirements and dates, summarized in [TRACK_BRIEF.md](TRACK_BRIEF.md)
- Pilot: [aws/aws-cli](https://github.com/aws/aws-cli), `develop` at `f3362d8` and `v2` at `8bcc298` (both Dec 2, 2026), checked with `awscli` 1.46.3 and botocore 1.43.62
- [GitHub Open Source Survey 2017](https://opensourcesurvey.org/2017/)
- [Docable: Evaluating the Executability of Software Tutorials](https://ssmirr.github.io/publications/tutorials/docable.pdf)
- [Pimentel et al., Understanding and improving the quality and reproducibility of Jupyter notebooks](https://link.springer.com/10.1007/s10664-021-09961-9)
- [Tan, Wagner and Treude, DOCER tool paper](https://arxiv.org/html/2307.04291v1)
- [Treude and Baltes, Context Rot in AI-Assisted Software Development](https://arxiv.org/pdf/2606.09090)
- [pytest-examples](https://pypi.org/project/pytest-examples/), [Doc Detective](https://github.com/doc-detective/doc-detective), [Runme](https://github.com/runmedev/runme)
- [Mintlify Autopilot docs](https://www.mintlify.com/docs/autopilot.md), [Promptless launch post](https://news.ycombinator.com/item?id=43092522)
- [SIE README and task table](https://raw.githubusercontent.com/superlinked/sie/main/README.md), [SIE quickstart](https://superlinked.com/docs/quickstart), [SIE Serverless quickstart](https://superlinked.com/docs/cloud/quickstart/), [SIE extract docs](https://superlinked.com/docs/extract/)
- [Gemini API pricing](https://aistudio.google.com/docs/pricing), [Gemini models](https://aistudio.google.com/docs/models), [function calling](https://aistudio.google.com/docs/function-calling), [Interactions API](https://aistudio.google.com/docs/interactions)
- [LocalStack single-image change](https://blog.localstack.cloud/localstack-single-image-next-steps/), [Moto server mode](https://docs.getmoto.org/en/latest/docs/server_mode.html)
