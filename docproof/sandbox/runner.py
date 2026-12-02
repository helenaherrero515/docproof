"""Runs one snippet in one container and captures exit code, output, warnings and duration.

Commands run as argument lists, never through a shell, in a throwaway working directory
with a 20-second timeout. Port of `run_one()` in pilot/run_examples.py (FR-4, SR-4)."""
