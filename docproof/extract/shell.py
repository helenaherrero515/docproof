"""Shell parsing with bashlex.

Splits a command block into argument lists, detects pipelines, redirects, variables
and substitutions, and joins line continuations. Replaces the regex handling in
pilot/run_examples.py, which misread a pipe written without spaces."""
