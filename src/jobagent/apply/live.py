"""Talk to a form window that's open on the Mac (from Telegram).

The `open_form` process owns the browser. The bot drops requests into data/live/<app_id>/inbox.jsonl;
the form process picks them up within a second, types/clicks in the open window, and replies on Telegram
with a fresh picture. state.json holds the still-empty fields so the bot's buttons can refer to them by number.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import config

LIVE_DIR = config.DATA_DIR / "live"
VERSION = 3   # bump when the phone page needs new session commands; older open sessions get restarted


def _dir(app_id: int) -> Path:
    d = LIVE_DIR / str(int(app_id))
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_state(app_id: int, missing: list[dict] | None = None, **fields) -> None:
    """Merge fields into state.json (pid, phase, port/token of the session's local control server, missing…)."""
    st = read_state(app_id) if is_open(app_id) and read_state(app_id).get("pid") == os.getpid() else {}
    st.update(fields, pid=os.getpid())
    if missing is not None:
        st["missing"] = missing
    path = _dir(app_id) / "state.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(path)


def write_state_external(app_id: int, **fields) -> None:
    """From another process (the app): update fields without taking over the pid."""
    st = read_state(app_id)
    if not st:
        return
    st.update(fields)
    path = _dir(app_id) / "state.json"
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(path)


def read_state(app_id: int) -> dict:
    p = LIVE_DIR / str(int(app_id)) / "state.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def is_open(app_id: int) -> bool:
    pid = read_state(app_id).get("pid")
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def missing_label(app_id: int, idx: int) -> str | None:
    m = read_state(app_id).get("missing") or []
    return m[idx]["label"] if 0 <= idx < len(m) else None


def post(app_id: int, request: dict) -> None:
    """Bot side: queue a request ({"do": "fill"|"click"|"shot", ...}) for the open window."""
    with (_dir(app_id) / "inbox.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(request, ensure_ascii=False) + "\n")


def take(app_id: int) -> list[dict]:
    """Form side: everything queued so far (the inbox is emptied)."""
    inbox = _dir(app_id) / "inbox.jsonl"
    if not inbox.exists():
        return []
    work = inbox.with_suffix(".work")
    try:
        inbox.rename(work)
    except OSError:
        return []
    out = []
    for line in work.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    work.unlink(missing_ok=True)
    return out


def close(app_id: int) -> None:
    d = LIVE_DIR / str(int(app_id))
    for name in ("state.json", "inbox.jsonl", "inbox.work"):
        (d / name).unlink(missing_ok=True)
