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
| D-15 | Dec 3 | Windows blocks (a line ending in `^`) are tagged `cmd` at ingest and skipped at V1 | All 81 `^` continuation lines in the corpus are Windows examples; running them through bash reported 3 bugs that are not there | Windows examples become worth verifying |
| D-16 | Dec 3 | Ingest keeps a malformed literal block as written; it never splits or repairs | A split would be a guessed repair made before triage. `ec2/create-fleet.rst#3` is rejected as a reader would see it, and the fix is a small diff | Never |
| D-17 | Dec 3 | Triage rules fire only when the error text makes the class certain; everything else is left undecided for model triage | A wrong class is worse than no class. Rules settle 65 of the 73 failures in the sample and never call anything a doc bug except a lone `/` continuation | Service models are available to the rules (day 2) |
| D-18 | Dec 3 | An unquoted `<name>` is a literal placeholder word, not two redirections | Otherwise `--starting-token <next-token>` is a syntax error and `c7691e<shortened> --flag` swallows the next option | A real `cmd <in>out` shows up |
| D-19 | Dec 3 | A run where the container never executed the command is `sandbox_error`, never a doc result | Docker failures must not be read as rejections. Docker's exit 125, and 126/127 with a `docker:` message, are reserved | Never |
| D-20 | Dec 3 | Default 8 workers, one container per run | 16 workers gain 10 to 20% and double per-run latency; past 16 a healthy command can time out. Measured: 800 commands in 400 s, 0.50 s per command | NFR-1 must be met |
| D-21 | Dec 3 | Markdown fences in languages outside bash and Python are ingested as `pseudo-code`, so they are never executed | Scope is bash, AWS CLI and Python; this fails closed | Scope widens |
| D-22 | Dec 3 | The sandbox mounts nothing from the host; the root filesystem is read-only with tmpfs for `/work`, `/tmp` and the home directory | Smaller attack surface than a read-only docs mount. Fixtures will be copied in, not mounted | Fixtures (FR-3) |
| D-23 | Dec 3 | SIE models are the ones on Serverless: `knowledgator/gliclass-instruct-large-v1.0` for Classify, `fastino/GLiNER2.5-Decide` for Decide, `prithivida/Splade_PP_en_v2` for sparse vectors, `Qwen/Qwen3Guard-Gen-4B` for Guard | GLiClass large v3 and SPLADE-v3 are "run in your cloud" only, and laya is not in the catalog. Taken from the catalog pages; no live call has confirmed it | The live smoke test (`tests/test_sie_live.py`) fails for a model |
| D-24 | Dec 3 | Classify is `extract` with `labels`, Decide is `system_one` with a `noul` question, Guard is `chat_completions`. The SDK has no `classify`, `decide` or `guard` method | Read from `sie-sdk` 0.11.5 and the model pages | The SDK adds them |
| D-25 | Dec 3 | Classify gets one-line descriptions of the six classes, not the class names | "doc bug" versus "placeholder" is a conclusion, not something visible in an error; each label says where the fault lies. Untested against the live model | Hand labels exist (Dec 6) |
| D-26 | Dec 3 | A `doc_bug` that Classify names always gets a Decide opinion, whatever its score | Nothing goes to repair on the word of one model | Never |
| D-27 | Dec 3 | A class a deterministic rule decided is final: a rule's `doc_bug` goes to repair with no model score | Rules fire only when the run and the service model agree (D-17, D-28) | A rule is found to overreach |
| D-28 | Dec 3 | New rule `option_not_in_model`: the CLI reported unknown options and every `--` token the service model does not know for that operation is among them. It does not fire when one of them exists only in CLI v2 | Two witnesses, the run and the model. On the 800 sample it settles omics, lakeformation and codecommit merge, and leaves `lambda/invoke.rst` (a v2 option) to a person. Across all 6,776 modeled commands in the corpus the model flags 30, and none of the sample's 722 accepted commands | A false alarm shows up; add a golden case |
| D-29 | Dec 3 | Service models are read as data from the sandbox image (`docker create` and `docker cp`, no command run) into `.docproof/models/<target>`; nothing imports botocore | The models must be those of the pinned target, and the base install must stay small | A target without botocore |
| D-30 | Dec 3 | The CLI's customizations of single operations are a table in `retrieve/sources/aws.py`, generated by comparing the naming rules with the argument tables of awscli 1.46.3 | They are code in the CLI, not data in the models: 169 operations get renamed, added or dropped options and 41 are removed or replaced. Without the table those would report false unknown options | The pinned CLI version changes: regenerate |
| D-31 | Dec 3 | The repair session starts with `tools=[]`, `strict_mcp_config`, no setting sources, an empty working and config directory, and never `--bare` | `disallowed_tools` alone leaves built-ins in the session, and `--bare` stops hooks from firing. Checked against the CLI bundled with `claude-agent-sdk` 0.2.189 | An SDK upgrade: rerun `tests/test_repair.py` |
| D-32 | Dec 3 | A proposal must cite an evidence chunk it was shown, keep the command and service, and keep 60% of the snippet's tokens | Rule 6, minimal diffs, enforced in the tool instead of asked for in the prompt | The backtest shows real fixes rejected |
| D-33 | Dec 3 | `run_snippet` refuses any endpoint, profile or credential in the code; `propose_fix` lets a profile and a local, AWS or documentation endpoint stay in the text | The sandbox supplies the endpoint, so a run never needs one; the doc under repair may legitimately show one | The gap below is closed |
| D-34 | Dec 3 | A tool call whose audit line cannot be written does not run | SR-6: no unlogged action | Never |
| D-35 | Dec 3 | `docproof fix` and `scan --model-triage` read `.env`; a variable already set wins. Plain `scan` reads nothing | A V1 scan needs no keys (D-13), and the SDKs read keys only from the environment | Never |
| D-36 | Dec 3 | The output shape check reports documented keys the model lacks and nothing else: no missing members, no value types, nothing under a scalar or a free-form document | Docs shorten output, and the CLI decodes some strings into objects. On the corpus: 4,552 outputs compared, 100 with unknown keys, not yet reviewed by hand | Hand review of the 100 |

## Known gaps

- **NFR-1 is not met.** The target is 1,000 commands in under 5 minutes on 4 CPUs. Measured on this machine (16 logical CPUs, Docker Desktop): about 8 minutes per 1,000 at 8 workers. The AWS CLI costs about 1.5 CPU-seconds per command and container start adds about 0.26 s. Options: deduplicate identical commands, or run several commands per container, which changes SR-4.
- **`/work` is `noexec`.** A snippet that runs `./script.sh` fails; `sh script.sh` works.
- **No way to put files into the sandbox yet.** Needed for fixtures (FR-3).
- **Command lines over about 32,000 characters cannot be launched from Windows.** They come back as `sandbox_error`.
- **RST directives with an argument (`.. code-block:: python`) and Markdown indented code blocks are not ingested.** The aws-cli corpus has neither.
- **15 command blocks in the corpus contain a blank line** because the doc put output or a second command in the same literal block, and 15 non-command blocks contain an `aws` line that is not their first line. They are ingested as written.
- **`scan` does not read `policy.yaml`.** The sandbox defaults match it. `fix` takes its sandbox settings from the policy.
- **No live model call has been made.** There is no `SIE_API_KEY` or `ANTHROPIC_API_KEY` yet. The SIE client and the repair loop are tested against fakes. The Agent SDK session options were also checked by hand against the real bundled CLI, driven by a scripted local API. Demo cases 1 and 2 have not been repaired for real.
- **A snippet that carries its own `--endpoint-url` or `--profile` cannot be fixed.** `propose_fix` reruns the proposal as a `run_snippet` call, which refuses both, so the session ends in `needs_human`. 52 corpus commands are affected; none of the known doc bugs. The fix is to strip from the rerun copy the endpoint and profile options the original already had, and to reject a proposal that adds or removes one.
- **The CLI accepts abbreviated options (`--endpoint`, `--endp`, `--prof`).** `plan_v1` strips only the exact `--endpoint-url`. A doc that writes `--endpoint http://...` gets two endpoints; with networking off this is a false rejection, not a leak.
- **Evidence is not retrieved through SIE yet.** `fix` builds it from the service models: the command's operation, then the operations of the same service that take the rejected options. The index and reranker (FR-6) are not built.
- **The first SIE call can take about 60 seconds on a machine with broken IPv6.** An httpx transport bound to `0.0.0.0` avoids it; it is not built in.
- **The 17 expected failures in `tests/test_policy.py`** are known ways around the deny regexes (quoting tricks, variables, other interpreters). The regexes are a tripwire; the sandbox is the protection.

## Open questions

- [ ] What time and time zone is the December 7 cutoff? The problem statement gives only the date.
- [ ] Solo or team build, and who owns which workstream?
- [ ] Which of the chosen SIE models are on Serverless today? The catalog says all eight in D-23 are; a live call has to confirm it.
- [x] What are the call shapes for SIE Decide and Guard? See D-24.
- [x] Is `sie-sdk` the right package name, and which Python versions does it support? Yes: `sie-sdk` 0.11.5 is on PyPI and requires Python 3.12 or later, so the `sie` extra needs a 3.12 environment (the base install still works on 3.11).
- [ ] Does `HookMatcher(on_failure="block")` behave as described? The guard no longer rests on it: the hook catches its own errors and answers deny (rule `guard_error`), and each tool handler checks the policy again; both are tested. `on_failure="block"` stays set as a backstop. A hook that raises has still not been observed in a live session.
- [ ] Should a doc that uses a CLI v2 option in the v1 example tree count as a doc bug? Today it goes to a person (`lambda/invoke.rst#1`).
- [ ] Are the 100 documented outputs with keys the service model lacks real drift? A first look shows both kinds: renamed keys (`omics` `name`) and artifacts (`ResponseMetadata`).
- [ ] Are `comprehend/classify-document.rst#0` (`$5000` in double quotes) and `kms/update-custom-key-store.rst#4` (CLI v1 fetches an `https://` value) doc bugs? Both look like it; neither is counted yet.
- [ ] Is a real upstream PR to aws/aws-cli worth the etiquette risk before Dec 20, or do PRs stay in a fork?
- [ ] Which public 2019-era AWS tutorial becomes demo case 3?
- [ ] Does the demo target the v1 example tree, the v2 tree, or both through the version matrix?
- [ ] Which AWS CLI v2 version is pinned for the branch-drift backtest? The pilot pinned only v1 (`awscli` 1.46.3).
- [ ] Keep the name DocProof, after a quick conflict check?
- [ ] Are the `expected_class` labels on the 21 golden cases confirmed? They were assigned from the pilot write-up; four were corrected against the source files on Dec 3 (three ec2 ipam rows to `environment_or_harness`, `ec2/create-fleet.rst#3` to `doc_bug`). The rest should be checked during hand labeling.
