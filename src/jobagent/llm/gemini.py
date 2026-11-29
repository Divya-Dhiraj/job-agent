"""Gemini (AI Studio free tier) via google-genai. Paces requests and backs off on 429."""
from __future__ import annotations

import threading
import re
import time
from collections import defaultdict, deque

from google import genai
from google.genai import errors, types

from .. import config, secrets
from .base import LLMResult, ProviderError, RateLimited

_client: genai.Client | None = None
_lock = threading.Lock()
_recent: dict[str, deque[float]] = defaultdict(deque)


def client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=secrets.require("gemini_api_key"))
    return _client


def _pace(model: str) -> None:
    """Sleep so we stay under the configured requests-per-minute for `model`."""
    rpm = config.models()["providers"]["gemini"].get("limits", {}).get(model, {}).get("rpm")
    if not rpm:
        return
    with _lock:
        q = _recent[model]
        now = time.monotonic()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= rpm:
            time.sleep(max(0.0, 60 - (now - q[0])) + 0.1)
        q.append(time.monotonic())


_out_until: dict[str, float] = {}     # model → monotonic time: quota used up / overloaded — skip it until then
OVERLOAD_PAUSE_S = 600                # a model answering 503 "high demand" is skipped for 10 minutes


def _daily(exc: Exception) -> bool:
    return bool(re.search(r"per.?day|PerDay|daily", str(exc), re.I))


def generate(model: str, prompt: str, *, system: str | None = None, json_mode: bool = True) -> LLMResult:
    global _client
    if _out_until.get(model, 0) > time.monotonic():
        raise RateLimited(f"gemini {model}: quota exhausted or overloaded — skipped for now")
    cfg = config.models()["providers"]["gemini"]
    retries = int(cfg.get("max_429_retries", 4))
    gen_cfg = types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json" if json_mode else None,
        http_options=types.HttpOptions(timeout=int(cfg.get("timeout_s", 60)) * 1000),
    )
    delay = 5.0
    for attempt in range(retries + 1):
        _pace(model)
        t0 = time.monotonic()
        try:
            resp = client().models.generate_content(model=model, contents=prompt, config=gen_cfg)
        except errors.APIError as exc:
            transient = exc.code == 429 or exc.code in (500, 502, 503, 504)
            if exc.code == 429 and _daily(exc):   # waiting seconds won't bring back a daily quota
                _out_until[model] = time.monotonic() + 3600
                raise RateLimited(f"gemini {model}: quota exhausted") from exc
            if transient and attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
            if exc.code == 429:
                raise RateLimited(f"gemini {model}: quota exhausted") from exc
            if transient:          # overloaded right now: the next calls go straight to the next model for a while
                _out_until[model] = time.monotonic() + OVERLOAD_PAUSE_S
                raise RateLimited(f"gemini {model}: unavailable (HTTP {exc.code}) after retries") from exc
            raise ProviderError(f"gemini {model}: HTTP {exc.code}: {exc.message}") from exc
        except Exception as exc:                  # network hiccup / closed connection: fresh client, try again
            with _lock:
                _client = None
            if "timeout" in f"{type(exc).__name__} {exc}".lower():
                # a timed-out model is overloaded: waiting 60 s again won't help — next model, and skip it for a while
                _out_until[model] = time.monotonic() + OVERLOAD_PAUSE_S
                raise RateLimited(f"gemini {model}: unavailable (timed out)") from exc
            if attempt < retries:
                time.sleep(min(delay, 10))
                continue
            raise RateLimited(f"gemini {model}: unavailable ({type(exc).__name__}: {str(exc)[:80]}) after retries") from exc
        usage = resp.usage_metadata
        return LLMResult(
            text=resp.text or "",
            tokens_in=(usage.prompt_token_count or 0) if usage else 0,
            tokens_out=(usage.candidates_token_count or 0) if usage else 0,
            ms=int((time.monotonic() - t0) * 1000),
        )
    raise RateLimited(f"gemini {model}: quota exhausted")  # pragma: no cover
