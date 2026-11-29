"""Route a task to its models (config/models.yaml), validate JSON, retry, fall back, log.

Policy (spec §3): per model, one retry with the validation error; then the next model;
if every model fails, raise LLMFlagged so the caller can flag the item for the user.
"""
from __future__ import annotations

from typing import Callable, TypeVar

from pydantic import BaseModel, ValidationError

from .. import config, db
from ..models import LLMCache, LLMCall
from . import claude_cli, gemini
from .base import LLMResult, ProviderError, RateLimited
from .prompts import UNTRUSTED_NOTE, extract_json, json_instruction

T = TypeVar("T", bound=BaseModel)
Provider = Callable[..., LLMResult]

PROVIDERS: dict[str, Provider] = {"gemini": gemini.generate, "claude_cli": claude_cli.generate}


class LLMFlagged(RuntimeError):
    def __init__(self, task: str, attempts: list[str]):
        super().__init__(f"task '{task}' failed on every model: " + " | ".join(attempts))
        self.task = task
        self.attempts = attempts


def chain(task: str) -> list[dict]:
    try:
        return config.models()["tasks"][task]
    except KeyError as exc:
        raise KeyError(f"task '{task}' has no entry in config/models.yaml") from exc


def _log(task: str, provider: str, model: str, res: LLMResult | None, ok: bool, error: str | None) -> None:
    try:
        with db.session() as s:
            s.add(LLMCall(
                task=task, provider=provider, model=model, ok=ok, error=(error or "")[:500] or None,
                tokens_in=res.tokens_in if res else 0, tokens_out=res.tokens_out if res else 0,
                ms=res.ms if res else 0,
            ))
            s.commit()
    except Exception:  # logging must never break a task
        pass


# Deterministic analysis tasks: same input → same answer, so results are cached by input hash.
CACHED_TASKS = {"jd_extract", "match_score", "company_classify", "reply_classify", "jd_digest", "jd_match"}


def _cache_get(key: str, schema: type[T]) -> tuple[T, str] | None:
    from datetime import datetime, timedelta, timezone
    days = config.rules()["caps"].get("llm_cache_days", 30)
    try:
        with db.session() as s:
            row = s.get(LLMCache, key)
        if row and (row.created.replace(tzinfo=timezone.utc) if row.created.tzinfo is None else row.created) \
                > datetime.now(timezone.utc) - timedelta(days=days):
            return schema.model_validate_json(row.value), f"cache:{row.model}"
    except Exception:
        return None
    return None


def _cache_put(key: str, task: str, model: str, obj: BaseModel) -> None:
    try:
        with db.session() as s:
            s.merge(LLMCache(key=key, task=task, model=model, value=obj.model_dump_json()))
            s.commit()
    except Exception:
        pass


def run_task(task: str, prompt: str, schema: type[T], *, system: str | None = None, cache: bool | None = None) -> tuple[T, str]:
    """Run `task` and return (validated object, model used). Analysis tasks are served from cache when possible."""
    import hashlib
    sys_prompt = "\n\n".join(p for p in (system, UNTRUSTED_NOTE, json_instruction(schema)) if p)
    use_cache = task in CACHED_TASKS if cache is None else cache
    key = hashlib.sha256(f"{task}\n{sys_prompt}\n{prompt}".encode()).hexdigest() if use_cache else None
    if key and (hit := _cache_get(key, schema)):
        return hit
    attempts: list[str] = []
    for entry in chain(task):
        provider, model = entry["provider"], entry["model"]
        call = PROVIDERS[provider]
        current = prompt
        for attempt in range(2):
            res: LLMResult | None = None
            try:
                extra = {"tools": entry["tools"]} if entry.get("tools") else {}
                res = call(model, current, system=sys_prompt, json_mode=True, **extra)
                obj = schema.model_validate_json(extract_json(res.text))
                _log(task, provider, model, res, True, None)
                if key:
                    _cache_put(key, task, model, obj)
                return obj, model
            except ValidationError as exc:
                err = f"invalid JSON: {exc.errors(include_url=False)[:3]}"
                _log(task, provider, model, res, False, err)
                attempts.append(f"{model}#{attempt + 1}: {err}")
                current = (
                    f"{prompt}\n\nYour previous reply was rejected: {err}\n"
                    "Return corrected JSON only."
                )
                continue
            except (RateLimited, ProviderError) as exc:
                _log(task, provider, model, res, False, str(exc))
                attempts.append(f"{model}: {exc}")
                break  # provider problem: no point retrying the same model
    raise LLMFlagged(task, attempts)
