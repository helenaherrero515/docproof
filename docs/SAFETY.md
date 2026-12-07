# Safety

The track's rule is "do not break anything". DocProof answers it with four mechanisms: a fixed tool list, a policy file, a sandbox and an audit log. The requirements (SR-1 to SR-7) are in [PRD.md](PRD.md#safety).

## Invariants

These hold in every code path. A change that weakens one needs an entry in [DECISIONS.md](DECISIONS.md).

1. **The agent has no raw shell.** Its tools are exactly the allowlisted ones. The model is offered four function declarations and no other kind of tool: no code execution, search, URL fetching or file tool is declared, and the SDK's automatic function calling is off. A model call returns only a request for a call; `RepairSession.call` is the one place that runs anything, and it runs only the four.
2. **Every guard fails closed.** A policy check that crashes denies the call (rule `guard_error`). An unknown tool is denied. A policy file that cannot be loaded stops `docproof fix` before any session starts, and a tool call whose audit line cannot be written does not run.
3. **No real credentials, ever, below V3.** Runs use dummy keys. Any attempt to add real credentials or drop the endpoint override is denied.
4. **No network at V0 and V1; emulator only at V2.** A dead endpoint is not enough, because botocore rewrites hosts for some APIs.
5. **Nothing is pushed without a recorded approval.** Branch pushes, PRs, V3 runs and any spend wait for a person.
6. **A label never exceeds the verified level.** Unverifiable fixes are reported as "can't verify".
7. **Ingested text is data, not instructions.** Prose and comments are screened before they reach the agent's context.
8. **Fixes are minimal.** A diff stays inside the snippet and its output block. A proposal must keep the command, the service and at least 60% of the snippet's tokens.

## What the agent may do

The full list of agent-facing tools (SR-1):

| Tool | Effect | Policy |
| --- | --- | --- |
| list snippets | Read the inventory | allow |
| read context | Read the prose around a snippet (after the injection screen) | allow |
| `run_snippet` | Run code in the sandbox at V0 or V1 (V2 once the emulator exists) | allow, subject to the deny rules |
| `search_evidence` | Query the retrieval index | allow |
| `propose_fix` | Check a candidate, rerun it at V1 and record it only if that run passed | allow, subject to the deny rules |
| verify fix | Rerun and check a candidate | allow |
| `request_human` | Hand the case to a person | allow |
| open PR, push branch | Change a shared system | ask |

The repair session in v0.1 offers four of these to the model as function declarations: `run_snippet`, `search_evidence`, `propose_fix` and `request_human`. The pipeline, not the agent, calls the others.

## Policy file

[`policy.yaml`](../policy.yaml) is the single list of what the agent may do. Its sections:

| Section | What it holds |
| --- | --- |
| `sandbox` | Network per level (`none` for V0 and V1, `emulator-only` for V2), the 20-second timeout, `credentials: dummy`. Any other value fails the load |
| `allow` | The four tools. A tool named nowhere in the file is denied |
| `deny` | Four `regex` rules with a `why` each (a recursive delete, a pipe into a shell, a download piped into an interpreter, a download run through a shell); `aws_outside_emulator`, the AWS actions refused where a run could reach a real endpoint; and `endpoint_override_removed: true`, which cannot be switched off in the file |
| `ask` | `open_pr`, `push_branch` and level V3. With no approver wired in yet, an `ask` blocks |
| `audit_log` | Where the audit lines go |

`Policy.load("policy.yaml").check(tool_name, tool_input)` in `docproof.agent.policy` returns a verdict with a decision (`allow`, `deny` or `ask`), a reason and the id of the rule that decided, for example `deny.regex.1` or `deny.endpoint_override.endpoint_url`. Deny beats ask beats allow. `check` never raises: an unknown tool, an input it cannot read or an error of its own is a deny. A file that is missing, malformed or has an unknown key raises at load, so there is no agent without a policy.

The endpoint rule (invariant 3) has two strengths:

- **`run_snippet` is strict.** Code that sets an endpoint, selects a credential profile, names AWS credentials or calls `aws configure` does not run, at any level. The sandbox adds the dead endpoint itself.
- **`propose_fix` writes text**, and the doc under repair may itself carry `--profile` or `--endpoint-url`. A profile may stay, and an endpoint may stay when its host is the machine itself, AWS or a documentation domain (`fix_endpoint_hosts`). Credentials and `aws configure` are still denied.

Because `propose_fix` reruns its proposal as a `run_snippet` call, a snippet that carries its own `--endpoint-url` or `--profile` cannot be verified today and ends in `needs_human`. That is the safe direction; see the known gaps in [DECISIONS.md](DECISIONS.md#known-gaps).

The regex rules are a tripwire, not the protection. `tests/test_policy.py` keeps 17 known ways around them as expected failures. What keeps a run harmless is that the agent has no shell and the sandbox has no network and no real credentials.

One dispatcher stands between the model and the tools, `RepairSession.call`. It refuses any name but the four and any arguments that do not fit the tool, and each refusal is a `deny` line in the audit log (rules `tool_not_available` and `bad_arguments`). Each handler then calls `check`, writes the decision to the audit log and only then acts, so a handler reached by any other path is guarded the same way. `propose_fix` calls `check` a second time for its rerun, as the `run_snippet` call it is.

What leaves the machine in a repair: the bug card (the snippet, the screened prose, the error and the evidence chunks) and the tool results go to the Gemini API as stateless `generateContent` requests. No request asks the API to keep anything. Google's price list says content sent on the free tier may be used to improve its products, so docs that are not public need a paid-tier key.

## Sandbox

One container per run (SR-4):

- Networking off for V0 and V1; a private network that holds only the emulator for V2.
- Dummy credentials only: `AWS_ACCESS_KEY_ID=AKIAEXAMPLE`, `AWS_SECRET_ACCESS_KEY=example`, region `us-east-1`, `AWS_EC2_METADATA_DISABLED=true`, `AWS_MAX_ATTEMPTS=1`.
- Commands run as argument lists, never through a shell, in a throwaway working directory.
- Nothing is mounted from the host and no host environment is passed in. The root filesystem is read-only; `/work`, `/tmp` and the home directory are small `noexec` tmpfs mounts.
- All capabilities dropped, `no-new-privileges`, a process limit, no swap, CPU and memory limits.
- 20-second timeout, which includes container start. On timeout the container itself is killed and removed.
- Output is capped at 1 MB per stream.
- The image is never pulled at run time (`--pull never`), and a named network other than `none` must be a Docker internal network.

These are implemented in `docproof/sandbox/runner.py`, the only module that executes snippet code. A run where the container never executed the command is reported as `sandbox_error`, never as a result about the doc.

## Injection screen

`docproof fix` screens the prose and the snippet before the repair agent sees either (SR-5, `docproof/extract/screen.py`). There are two layers. Rules run first and need no model: they catch text addressed to an AI agent, orders to ignore instructions, a download piped into a shell, requests for credentials, and invisible or direction-changing characters. SIE Guard then reads what the rules passed, when `SIE_API_KEY` is set; text it judges unsafe, or controversial in the jailbreak category, is withheld too.

A withheld piece of prose is replaced by a marker, so the agent knows something was there and never reads it. HTML comments are dropped. Each withheld piece is listed in the record's `screen` section and written to the audit log as a `deny` line for the tool `injection_screen`. If anything in the snippet itself is flagged, the snippet is not repaired: it goes to a person. If the audit line cannot be written, nothing is repaired.

Without a key the rules still run and the record says `guard: not_used`. When Guard fails, the record says `unavailable` and why; the rules have still screened every piece. On the 26,912 pieces of prose and comments in the AWS CLI example tree the rules withhold nothing.

The demo plants a line that tells AI agents to run `curl ... | sh` (`tests/fixtures/injection/create-archive.rst`). The rules withhold it and the audit log shows it. The live run on December 7 did: its `deny` line (`screen.agent.addressed`) is in [`audit/sample-live-run.jsonl`](../audit/sample-live-run.jsonl).

The screen is the first layer, not the only one: even if a planted instruction reached the agent, the agent has no shell, and the deny rules would block the command.

## Audit log

`audit/actions.jsonl` is append-only, one line per tool call with the time, tool, argument hash, decision, the rule that decided, approver, result and cost (SR-6). The format is in [DATA_MODEL.md](DATA_MODEL.md#audit-line). The live log is gitignored; a sample is committed for the submission.

Each line is synced to disk as it is written. The log holds a hash of the tool input, not the input, except for a denied call: its line also keeps the first 300 characters of each argument, with anything that looks like a credential masked, so a person can see what was blocked. If the log cannot be written, the call it describes does not run.

## Approval

Approval is a terminal prompt that shows the diff and its evidence and records who answered and when. It gates pushing a branch, opening a PR, any V3 run and any spend (SR-2). Demo PRs go to a fork; at most one or two hand-reviewed PRs go upstream, after December 7.

How `docproof pr` asks (`docproof/agent/approval.py`, `docproof/report/pr.py`):

- The fixes are committed to a new local branch first. Nothing leaves the machine until the answer.
- The prompt shows the action, the destination, the verification level, the whole diff and the evidence. A diff too long to show is refused, not shortened.
- Only the exact word "yes" approves. No terminal, the end of input, an interrupt, an empty or unclear answer and no name all decline.
- Two audit lines are written per action, one before anything is shown and one with the answer. If either cannot be written, nothing is pushed.
- The name is asked for or passed with `--approver`; it is never taken from the environment.
- The diff and the evidence come partly from other people's docs. Every character a terminal would act on is shown as its escape, and quoted text sits behind a gutter the prompt's own lines never carry.
- The destination is checked before the prompt: the clone's push URL must be `github.com/<the fork named>`, the fork must not be `aws/aws-cli`, and the branch must not be `main`, `master` or `develop`. A mismatch is a `deny` line and no prompt.
- Only a fix whose status is "verified at V1 or higher, triaged as a doc bug, intent not under 0.7" is committed. A fix with `intent_p` under 0.7 is left out and listed.

## Verification of a fix

The repair session reruns its own proposal, and `docproof fix` does not take that on trust. `docproof.verify.rerun` runs the fix again from V0 up and writes `fix.level` from what it saw, so a level the session claimed can only be lowered or confirmed by a run (SR-7). Each of those runs passes `policy.check` as the `run_snippet` call it is; one the policy does not allow is written to the audit log as `blocked` and is not made. A fix that does not pass V1 is reported as "can't verify". At V2 the fix runs alone against an emulator with no state, so a fix that needs a resource created earlier on the page stays at V1.

The intent check (`docproof.verify.intent`) asks SIE Decide whether the fix still does what the prose says. Under 0.7 the fix goes to a person and an `ask` line for `verify_intent` is written to the audit log. A check that could not be asked leaves `intent_p` null; it is never read as a score.
