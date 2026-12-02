"""Verification levels V0 to V2 and the outcome each run maps to.

V0 parses the snippet. V1 runs the AWS CLI against a dead endpoint with networking off
and checks Python imports and signature binding. V2 runs against the emulator. V3 is
never run from here without a recorded approval. Port of `classify()` in
pilot/run_examples.py (FR-4)."""
