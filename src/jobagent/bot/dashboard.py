"""The app dashboard, brought to Telegram: a numbers summary + screenshots of the local app's screens.

Screenshots are taken on the Mac with a headless browser from http://127.0.0.1:8765 (started on demand),
so nothing is exposed to the internet.
"""
from __future__ import annotations

import html
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlmodel import func, select

from .. import config, db
from ..models import Application, Company, Event, Job, Run, Score

e = html.escape
APP_URL = "http://127.0.0.1:8765"
PAGES = {"home": "Home", "review": "Review", "jobs": "Jobs", "applications": "Applications", "companies": "Companies"}
SHOT_DIR = config.DATA_DIR / "dashboard"


def summary_text() -> str:
    now = datetime.now(timezone.utc)
    week = now - timedelta(days=7)
    with db.session() as s:
        by_status = dict(s.exec(select(Application.status, func.count()).group_by(Application.status)).all())
        new_jobs = s.exec(select(func.count()).select_from(Job).where(Job.first_seen_at >= week, Job.merged_into.is_(None))).one()
        matched = s.exec(select(func.count()).select_from(Score).where(Score.scored_at >= week, Score.tier.in_(["A", "B"]))).one()
        portals = s.exec(select(func.count()).select_from(Company).where(Company.status == "active")).one()
        total_comp = s.exec(select(func.count()).select_from(Company)).one()
        last = s.exec(select(Run).order_by(Run.id.desc())).first()
        recent = s.exec(select(Event, Application, Job).join(Application, Application.id == Event.application_id)
                        .join(Job, Job.id == Application.job_id).order_by(Event.at.desc()).limit(4)).all()
    g = lambda *k: sum(by_status.get(x, 0) for x in k)  # noqa: E731
    to_review = g("awaiting_approval", "approved", "qa_failed")
    waiting = g("submitted", "applied")
    confirmed = g("received", "info_request", "interview", "offer", "rejected")
    sent = waiting + confirmed + g("ghosted")
    replies = g("interview", "offer", "rejected", "info_request")
    lines = [f"📈 <b>Your job search</b> · {datetime.now():%d.%m %H:%M}", "",
             f"📋 To review: <b>{to_review}</b>",
             f"📨 Submitted, waiting for confirmation: <b>{waiting}</b>",
             f"📬 Confirmed applications: <b>{confirmed}</b>",
             f"🎉 Interviews: <b>{g('interview')}</b> · 🏆 Offers: <b>{g('offer')}</b> · 📭 Rejections: <b>{g('rejected')}</b>",
             f"↩️ Response rate: <b>{(replies / sent * 100) if sent else 0:.0f}%</b> of {sent} sent", "",
             f"🔎 This week: <b>{new_jobs:,}</b> new jobs seen → <b>{matched}</b> good matches (tier A/B)".replace(",", "."),
             f"🏢 {portals} company portals searched directly · {total_comp} companies known"]
    if last:
        c = last.per_source_counts or {}
        lines.append(f"🕐 Last search: {(last.finished or last.started):%d.%m %H:%M} UTC · tailored {c.get('tailored', 0)}"
                     + (f" · ⚠️ {len(last.errors)} issue(s)" if last.errors else ""))
    if recent:
        lines += ["", "<b>Latest updates</b>"]
        icon = {"received": "📬", "rejection": "📭", "interview": "🎉", "offer": "🏆", "info_request": "📝",
                "follow_up_sent": "📤", "ghosted": "👻"}
        for ev, _, job in recent:
            lines.append(f"{icon.get(ev.type, '•')} {ev.at:%d.%m} {e(job.company_name)} — {e(ev.type.replace('_', ' '))}")
    return "\n".join(lines)


def ensure_app_running(timeout_s: int = 20) -> bool:
    def up() -> bool:
        try:
            return httpx.get(f"{APP_URL}/api/status", timeout=3).status_code == 200
        except httpx.HTTPError:
            return False
    if up():
        return True
    log = config.SHARED_DATA_DIR / "logs"
    log.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([sys.executable, "-m", "jobagent.cli", "ui", "--no-open"], cwd=str(config.ROOT),
                     stdout=open(log / "ui.log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if up():
            return True
        time.sleep(1)
    return False


def screenshot(page: str = "home", *, dark: bool = True) -> Path:
    """Phone-sized screenshot of one app screen (full page, capped in height so Telegram shows it well)."""
    if page not in PAGES:
        raise ValueError(f"unknown page {page}")
    if not ensure_app_running():
        raise RuntimeError("the Job Agent app didn't start")
    from playwright.sync_api import sync_playwright
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    out = SHOT_DIR / f"{page}.png"
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2,
                                  color_scheme="dark" if dark else "light")
        pg = ctx.new_page()
        pg.goto(f"{APP_URL}/#{page}", wait_until="networkidle", timeout=30000)
        pg.wait_for_timeout(1200)  # let the screen render its data
        height = min(pg.evaluate("document.documentElement.scrollHeight"), 2600)
        pg.set_viewport_size({"width": 430, "height": max(900, height)})
        pg.screenshot(path=str(out), full_page=False)
        browser.close()
    return out


def page_buttons(current: str) -> list[list[dict]]:
    row1 = [{"text": ("• " if k == current else "") + v, "callback_data": f"db:{k}"} for k, v in list(PAGES.items())[:3]]
    row2 = [{"text": ("• " if k == current else "") + v, "callback_data": f"db:{k}"} for k, v in list(PAGES.items())[3:]]
    return [row1, row2, [{"text": "🔄 Refresh numbers", "callback_data": "db:summary"}]]
