"""CVs being made right now — so a code update never cuts one off half-way.

`work(app_id, options)` wraps each tailoring. autoreload waits while anything is in flight. Each one is also written to
data/tailoring_inflight.json; if the process dies anyway (crash, Mac restart), `recover()` at the next start puts those
applications back in the waiting list, so they're made again by themselves (nothing you asked for gets lost)."""
from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

log = logging.getLogger(__name__)
_lock = threading.Lock()
_active: dict[int, dict] = {}


def _file():
    return config.DATA_DIR / "tailoring_inflight.json"


def _save() -> None:
    try:
        f = _file()
        if _active:
            f.write_text(json.dumps({str(k): v for k, v in _active.items()}), encoding="utf-8")
        elif f.exists():
            f.unlink()
    except OSError:
        pass


@contextmanager
def work(app_id: int | None, options: dict | None = None):
    key = int(app_id or 0)
    with _lock:
        _active[key] = {"options": options or {}, "since": datetime.now(timezone.utc).isoformat()}
        _save()
    try:
        yield
    finally:
        with _lock:
            _active.pop(key, None)
            _save()


def active() -> int:
    with _lock:
        return len(_active)


def recover() -> list[int]:
    """Applications whose CV was cut off by a restart → waiting list (retried by itself within minutes)."""
    from .models import Application
    from . import db
    f = _file()
    if not f.exists():
        return []
    try:
        left = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        left = {}
    back = []
    now = datetime.now(timezone.utc).isoformat()
    with db.session() as s:
        for k, v in left.items():
            app = s.get(Application, int(k)) if str(k).isdigit() and int(k) else None
            if not app or app.status not in ("queued", "tailoring", "qa_failed") or app.tailored_cv_path:
                continue
            app.status = "queued"
            app.quality_report = {**(app.quality_report or {}), "retry": int((app.quality_report or {}).get("retry") or 0) + 1,
                                  "next_try": now, "options": (v or {}).get("options") or {},
                                  "last_error": "Job Agent restarted while making it — made again by itself"}
            s.add(app)
            back.append(app.id)
        s.commit()
    try:
        f.unlink()
    except OSError:
        pass
    if back:
        log.info("CVs cut off by a restart, back in the waiting list: %s", back)
    return back
