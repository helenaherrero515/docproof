"""Reranks candidates with the Qwen3 reranker and returns the top 3 chunks for a failure.

A low rerank score widens the query once, then the case is reported as "not sure" (FR-6)."""
