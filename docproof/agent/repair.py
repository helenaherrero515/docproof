"""The repair session: one Claude Agent SDK session per confirmed doc bug.

The agent sees a bug card (snippet, page prose, failure class, error, top 3 evidence
chunks), proposes a minimal diff, runs it and stops. Three failed attempts end in
`request_human`. Fallback: a plain Messages API tool loop calling the same policy
check (FR-7)."""
