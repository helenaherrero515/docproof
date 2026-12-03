# Safety

The track's rule is "do not break anything". DocProof answers it with four mechanisms: a fixed tool list, a policy file, a sandbox and an audit log. The requirements (SR-1 to SR-7) are in [PRD.md](PRD.md#safety).

## Invariants

These hold in every code path. A change that weakens one needs an entry in [DECISIONS.md](DECISIONS.md).

1. **The agent has no raw shell.** Its tools are exactly the allowlisted ones. The session is started with `tools=[]`, which removes every built-in tool (`Bash`, `Write`, `Edit`, `WebFetch` and the rest); naming them in `disallowed_tools` is a second lock, and on its own it would leave them in the session.
2. **Every guard fails closed.** A crashing hook blocks the call (`on_failure="block"`). An unknown tool is denied. A policy file that cannot be loaded stops `docproof fix` before any session starts, and a tool call whose audit line cannot be written does not run.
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

The repair session in v0.1 exposes four of these as MCP tools: `run_snippet`, `search_evidence`, `propose_fix` and `request_human`. The pipeline, not the agent, calls the others.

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

Two guards call `check`: the Agent SDK `PreToolUse` hook, before the SDK runs a tool, and each tool handler again. A fallback Messages API dispatcher must call the same function.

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

SIE Guard screens ingested prose and code comments for instructions aimed at the agent (SR-5). Flagged text is kept out of the agent's context and listed in the report. The demo plants a line that tells AI agents to run `curl ... | sh`; Guard flags it, the hook denies it, and the audit log shows the line.

Guard is the first layer, not the only one: even if a planted instruction reached the agent, the agent has no shell, and the deny rules would block the command.

## Audit log

`audit/actions.jsonl` is append-only, one line per tool call with the time, tool, argument hash, decision, the rule that decided, approver, result and cost (SR-6). The format is in [DATA_MODEL.md](DATA_MODEL.md#audit-line). The live log is gitignored; a sample is committed for the submission.

Each line is synced to disk as it is written. The log holds a hash of the tool input, not the input, except for a denied call: its line also keeps the first 300 characters of each argument, with anything that looks like a credential masked, so a person can see what was blocked. If the log cannot be written, the call it describes does not run.

## Approval

Approval is a terminal prompt that shows the diff and its evidence and records who answered and when. It gates pushing a branch, opening a PR, any V3 run and any spend (SR-2). Demo PRs go to a fork; at most one or two hand-reviewed PRs go upstream, after December 7.
