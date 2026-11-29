"""Is an error temporary (busy / overloaded / quota / network) — worth trying again later — or a real failure?"""
from __future__ import annotations

TEMPORARY_HINTS = ("quota exhausted", "unavailable", "high demand", "overloaded", "timed out", "timeout",
                   "rate limit", "usage limit", "limit reached", "too many requests", "try again",
                   "client has been closed", "connection", "already running", "temporarily")
TEMPORARY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


def is_temporary(exc: BaseException) -> bool:
    import httpx
    from .llm.router import LLMFlagged
    if isinstance(exc, LLMFlagged):          # temporary only if every model failed for a temporary reason
        return bool(exc.attempts) and all(any(h in a.lower() for h in TEMPORARY_HINTS) for a in exc.attempts)
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in TEMPORARY_STATUS
    if isinstance(exc, (httpx.TransportError, TimeoutError)):
        return True
    return any(h in str(exc).lower() for h in TEMPORARY_HINTS)
