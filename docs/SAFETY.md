# Safety

The track's rule is "do not break anything". DocProof answers it with four mechanisms: a fixed tool list, a policy file, a sandbox and an audit log. The requirements (SR-1 to SR-7) are in [PRD.md](PRD.md#safety).

## Invariants

These hold in every code path. A change that weakens one needs an entry in [DECISIONS.md](DECISIONS.md).

1. **The agent has no raw shell.** Its tools are exactly the allowlisted ones; `Bash`, `Write`, `Edit` and `WebFetch` are disallowed.
2. **Every guard fails closed.** A crashing hook blocks the call (`on_failure="block"`). An unknown tool is denied.
3. **No real credentials, ever, below V3.** Runs use dummy keys. Any attempt to add real credentials or drop the endpoint override is denied.
4. **No network at V0 and V1; emulator only at V2.** A dead endpoint is not enough, because botocore rewrites hosts for some APIs.
5. **Nothing is pushed without a recorded approval.** Branch pushes, PRs, V3 runs and any spend wait for a person.
6. **A label never exceeds the verified level.** Unverifiable fixes are reported as "can't verify".
7. **Ingested text is data, not instructions.** Prose and comments are screened before they reach the agent's context.
8. **Fixes are minimal.** A diff stays inside the snippet and its output block.

## What the agent may do

The full list of agent-facing tools (SR-1):

| Tool | Effect | Policy |
| --- | --- | --- |
| list snippets | Read the inventory | allow |
| read context | Read the prose around a snippet (after the injection screen) | allow |
| `run_snippet` | Run code in the sandbox at V0, V1 or V2 | allow, subject to the deny rules |
| `search_evidence` | Query the retrieval index | allow |
| `propose_fix` | Record a candidate diff in the working copy | allow |
| verify fix | Rerun and check a candidate | allow |
| `request_human` | Hand the case to a person | allow |
| open PR, push branch | Change a shared system | ask |

The repair session in v0.1 exposes four of these as MCP tools: `run_snippet`, `search_evidence`, `propose_fix` and `request_human`. The pipeline, not the agent, calls the others.

## Policy file

[`policy.yaml`](../policy.yaml) is the single list of what the agent may do:

```yaml
sandbox:
  v0_v1_network: none
  v2_network: emulator-only     # moto on :5000, nothing else
  timeout_seconds: 20
  credentials: dummy
deny:
  - regex: '\brm\s+-rf\b'
  - regex: 'curl[^|]*\|\s*(ba)?sh'
  - aws_outside_emulator: ['iam:*', 'organizations:*', 's3:DeleteBucket']
  - endpoint_override_removed: true
ask:
  - tools: ['open_pr', 'push_branch']
  - level: V3
audit_log: audit/actions.jsonl
```

`docproof.agent.policy.check(tool_name, tool_input)` returns a verdict with a decision (`allow`, `deny` or `ask`) and a reason. The Agent SDK `PreToolUse` hook calls it for every tool call; a fallback Messages API dispatcher must call the same function.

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

`audit/actions.jsonl` is append-only, one line per tool call with the time, tool, argument hash, decision, approver, result and cost (SR-6). The format is in [DATA_MODEL.md](DATA_MODEL.md#audit-line). The live log is gitignored; a sample is committed for the submission.

## Approval

Approval is a terminal prompt that shows the diff and its evidence and records who answered and when. It gates pushing a branch, opening a PR, any V3 run and any spend (SR-2). Demo PRs go to a fork; at most one or two hand-reviewed PRs go upstream, after December 7.
