"""RST ingest.

Emits one inventory entry per literal block (the lines after a `::`), with file, line
and language. Command blocks start with `aws `; blocks after `Output::` are output
blocks. Port of `parse()` in pilot/compare_trees.py, which merged adjacent blocks in
one of the two harness artifacts the pilot found (FR-1)."""
