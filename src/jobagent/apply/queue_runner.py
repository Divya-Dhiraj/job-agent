"""Background queue: prepare every approved form application on the Mac, a few at a time.

`python -m jobagent.apply.queue_runner [--max 2]` (Telegram: /prepareall). Each application gets a headless,
phone-sized form session (open_form --background): filled, stepped through Next/Continue, email verified,
logged in — and it stops before the final Submit. Telegram gets one message per application only when it
needs you (question, CAPTCHA, consent) or is ready for your Submit, with a 📱 button to finish it.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import time

from sqlmodel import select

from .. import config, db
from ..models import Application, Job
from . import live

log = logging.getLogger("jobagent.queue")
BOARD_HOSTS = ("linkedin.", "indeed.", "stepstone.", "glassdoor.", "xing.")   # never automated (account bans)


def eligible() -> list[int]:
    """Approved applications that go through a company form (not email, not a job board) and aren't open."""
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status == "approved")).all()
    out = []
    for a, j in rows:
        url = (j.apply_url or j.url or "").lower()
        if a.channel == "email" or any(h in url for h in BOARD_HOSTS) or live.is_open(a.id):
            continue
        out.append(a.id)
    return out


def open_sessions(ids: list[int]) -> int:
    return sum(1 for i in ids if live.is_open(i))


def run(max_parallel: int = 2, limit: int | None = None) -> dict:
    ids = eligible()[: limit or None]
    logf = config.SHARED_DATA_DIR / "logs" / "open_form.log"
    logf.parent.mkdir(parents=True, exist_ok=True)
    started = []
    from ..bot import notify
    if not ids:
        notify.send("🤖 Nothing to prepare: no approved company-form applications waiting.")
        return {"started": 0}
    notify.send(f"🤖 Preparing <b>{len(ids)}</b> approved application(s) on your Mac, {max_parallel} at a time. "
                "I'll message you only when one needs you or is ready for your Submit.")
    for app_id in ids:
        while open_sessions(started) >= max_parallel:
            time.sleep(10)
        subprocess.Popen([sys.executable, "-m", "jobagent.apply.open_form", str(app_id), "--background"],
                         cwd=str(config.ROOT), stdout=open(logf, "a"), stderr=subprocess.STDOUT, start_new_session=True)
        started.append(app_id)
        for _ in range(30):   # wait until it has opened (or failed) before starting the next
            time.sleep(2)
            st = live.read_state(app_id)
            if st.get("phase") in ("ready", "failed"):
                break
    return {"started": len(started)}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    for noisy in ("httpx", "httpx2", "httpcore", "telegram"):   # request URLs can contain secrets (Telegram bot key)
        logging.getLogger(noisy).setLevel(logging.WARNING)
    n = 2
    if "--max" in sys.argv:
        n = max(1, min(4, int(sys.argv[sys.argv.index("--max") + 1])))
    print(run(n))


if __name__ == "__main__":
    main()
