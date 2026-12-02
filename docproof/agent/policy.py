"""Loads policy.yaml and decides allow, deny or ask for every tool call.

`check(tool_name, tool_input)` is the only place a call is allowed or denied. It fails
closed: an unknown tool or an error is a deny (SR-1, SR-2, SR-3)."""
