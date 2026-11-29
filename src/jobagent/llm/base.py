"""Shared types for LLM providers."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class LLMResult:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    ms: int = 0


class RateLimited(RuntimeError):
    """Provider quota / rate limit hit after backing off."""


class ProviderError(RuntimeError):
    pass
