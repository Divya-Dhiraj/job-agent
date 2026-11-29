"""Claude via the Claude Code CLI in headless mode (`claude -p`), using the user's subscription.

Runs with all tools disabled and no customisations so untrusted prompt content can't act.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .. import config
from .base import LLMResult, ProviderError, RateLimited

_LIMIT_HINTS = ("usage limit", "rate limit", "limit reached", "quota", "overloaded")


LINK = Path.home() / ".local" / "bin" / "claude"
APP_VERSIONS = Path.home() / "Library" / "Application Support" / "Claude" / "claude-code"


def _version_key(p: Path) -> tuple:
    v = p.relative_to(APP_VERSIONS).parts[0]
    return tuple(int(x) if x.isdigit() else 0 for x in v.split("."))


def newest_app_claude() -> Path | None:
    """The newest Claude Code CLI shipped inside the Claude desktop app (it replaces old versions when it updates)."""
    found = [p for p in APP_VERSIONS.glob("*/*/claude.app/Contents/MacOS/claude") if os.access(p, os.X_OK)]
    return max(found, key=_version_key) if found else None


def repair_link() -> str | None:
    """~/.local/bin/claude points into one version of the desktop app; when the app updates and deletes that
    version the link breaks (Claude steps and Resume Matcher's bridge then fail). Re-point a broken link at the
    newest version. Only touches the link when it is broken. Returns what was done."""
    if LINK.is_symlink() and not LINK.exists():
        new = newest_app_claude()
        if new:
            LINK.unlink()
            LINK.symlink_to(new)
            return f"re-linked {LINK} -> {new}"
    return None


def find_binary() -> str:
    """The claude CLI, wherever it is now: configured path, PATH, ~/.local/bin, or the newest app version."""
    binary = config.models()["providers"]["claude_cli"].get("binary", "claude")
    for cand in (binary if os.path.isabs(binary) else None, shutil.which(binary), str(LINK)):
        if cand and os.path.exists(cand) and os.access(cand, os.X_OK):
            return cand
    try:
        repair_link()
    except OSError:
        pass
    app = newest_app_claude()
    return str(app) if app else binary


SAFE_TOOLS = {"WebSearch"}    # the only tool a task may switch on (models.yaml `tools:`): no files, no shell, no fetch


def build_cmd(model: str, system: str | None, tools: list[str] | None = None) -> list[str]:
    allowed = ",".join(t for t in (tools or []) if t in SAFE_TOOLS)
    cmd = [
        find_binary(),
        "-p",
        "--model", model,
        "--output-format", "json",
        "--tools", allowed,
        "--no-session-persistence",
        "--safe-mode",
    ]
    if allowed:
        cmd += ["--allowedTools", allowed]
    if system:
        cmd += ["--system-prompt", system]
    return cmd


def parse_output(stdout: str) -> LLMResult:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"claude CLI returned non-JSON output: {stdout[:200]!r}") from exc
    if isinstance(data, list):  # some versions emit an event list; take the result event
        data = next((e for e in reversed(data) if e.get("type") == "result"), {})
    text = data.get("result") or ""
    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        msg = text or data.get("subtype") or "unknown error"
        if any(h in msg.lower() for h in _LIMIT_HINTS):
            raise RateLimited(f"claude CLI: {msg[:200]}")
        raise ProviderError(f"claude CLI error: {msg[:300]}")
    usage = data.get("usage") or {}
    return LLMResult(
        text=text,
        tokens_in=int(usage.get("input_tokens", 0)) + int(usage.get("cache_read_input_tokens", 0)),
        tokens_out=int(usage.get("output_tokens", 0)),
        ms=int(data.get("duration_ms", 0)),
    )


def generate(model: str, prompt: str, *, system: str | None = None, json_mode: bool = True,
             retries: int = 2, tools: list[str] | None = None) -> LLMResult:
    """Retries briefly on 'overloaded' (HTTP 529) — that's transient, unlike a usage limit."""
    for attempt in range(retries + 1):
        try:
            return _generate_once(model, prompt, system=system, tools=tools)
        except RateLimited as exc:
            if "overload" not in str(exc).lower() and "529" not in str(exc) or attempt == retries:
                raise
            time.sleep(15 * (attempt + 1))
    raise RateLimited("claude CLI: overloaded")  # pragma: no cover


def _generate_once(model: str, prompt: str, *, system: str | None = None, tools: list[str] | None = None) -> LLMResult:
    timeout = int(config.models()["providers"]["claude_cli"].get("timeout_s", 300))
    t0 = time.monotonic()
    # Neutral cwd so no project CLAUDE.md or settings leak into the call.
    with tempfile.TemporaryDirectory(prefix="jobagent-claude-") as cwd:
        try:
            proc = subprocess.run(
                build_cmd(model, system, tools), input=prompt, capture_output=True, text=True,
                timeout=timeout, cwd=cwd,
            )
        except FileNotFoundError as exc:
            raise ProviderError("claude CLI not found on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"claude CLI timed out after {timeout}s") from exc
    if proc.returncode != 0 and not proc.stdout.strip():
        err = proc.stderr.strip()[:300]
        if any(h in err.lower() for h in _LIMIT_HINTS):
            raise RateLimited(f"claude CLI: {err}")
        raise ProviderError(f"claude CLI exit {proc.returncode}: {err}")
    result = parse_output(proc.stdout)
    result.ms = result.ms or int((time.monotonic() - t0) * 1000)
    return result
