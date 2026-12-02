"""Branch-drift backtest.

For example files whose options differ between the aws-cli v1 and v2 branches, runs
both versions under their own CLI and keeps the pairs where exactly one passes V1. The
passing side is the maintainer's fix. Equivalence is tested by canonical command, then
by request, then by a judged comparison."""
