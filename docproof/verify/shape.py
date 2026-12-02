"""Output shape comparison: keys, types and line patterns, never byte for byte.

Also compares documented output keys with the service model's output shape, a free V1
check. Falls back to BGE-M3 similarity when a JSON shape comparison cannot apply (FR-8)."""
