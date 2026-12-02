"""The one thin SIE client. Every SIE call in the project goes through this module.

Retries, 429 backoff honoring Retry-After, caching by input hash, and the fallback to
a local CPU image or to Haiku behind a flag."""
