"""Restart the dashboard when its code changes, so updates apply by themselves.

Only active when something restarts it: the supervisor in `jobagent ui` (any OS) or launchd (macOS). Started any
other way it never exits."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path


def _busy() -> bool:
    """A CV is being made: restarting now would cut it off half-way."""
    try:
        from . import busy
        return busy.active() > 0
    except Exception:
        return False


def watch(label: str, every: float = 5.0, max_wait: float = 45 * 60) -> bool:
    if os.environ.get("XPC_SERVICE_NAME") != label and os.environ.get("JOBAGENT_SUPERVISED") != "1":
        return False
    src = Path(__file__).resolve().parent

    def stamp() -> float:
        return max((p.stat().st_mtime for p in src.rglob("*.py")), default=0.0)
    start = stamp()

    def loop() -> None:
        while True:
            time.sleep(every)
            try:
                if stamp() != start:
                    time.sleep(2)     # let the editor finish writing
                    waited = 0.0
                    while _busy() and waited < max_wait:     # finish the CVs being made first
                        time.sleep(every); waited += every
                    from .osutil import restart
                    if not restart():     # the supervisor / launchd starts the new code
                        os._exit(0)
            except Exception:
                pass
    threading.Thread(target=loop, daemon=True, name=f"autoreload:{label}").start()
    return True
