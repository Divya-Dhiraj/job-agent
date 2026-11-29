"""Outbound Telegram messages via the Bot API (used by the pipeline, outside the bot process).

All job/email text is untrusted: always html.escape() it before sending with parse_mode=HTML.
"""
from __future__ import annotations

import html
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlmodel import select

from .. import db, secrets
from ..models import Application, Job, Run, Score

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"
e = html.escape


def configured() -> bool:
    return bool(secrets.get("telegram_bot_token") and secrets.get("telegram_chat_id"))


def _off_flag() -> Path:
    from .. import config
    return config.DATA_DIR / "telegram_off"


def is_off() -> bool:
    """Telegram switched off in the app: no messages are sent and the bot stays quiet (until switched on)."""
    return _off_flag().exists()


def set_off(off: bool) -> None:
    f = _off_flag()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.touch() if off else f.unlink(missing_ok=True)


def active() -> bool:
    return configured() and not is_off()


def _call(method: str, data: dict | None = None, files: dict | None = None) -> dict:
    token = secrets.require("telegram_bot_token")
    payload = dict(data or {})
    payload.setdefault("chat_id", secrets.require("telegram_chat_id"))
    if "reply_markup" in payload and not isinstance(payload["reply_markup"], str):
        payload["reply_markup"] = json.dumps(payload["reply_markup"])
    r = httpx.post(API.format(token=token, method=method), data=payload, files=files, timeout=60)
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"telegram {method} failed: {body.get('description')}")
    return body["result"]


def send(text: str, buttons: list[list[dict]] | None = None, *, disable_preview: bool = True,
         force_reply: str | None = None) -> dict | None:
    """force_reply=<placeholder> opens the reply box in Telegram so the user just types the answer."""
    if not active():
        log.info("telegram off or not configured; message not sent")
        return None
    data = {"text": text[:4090], "parse_mode": "HTML", "disable_web_page_preview": disable_preview}
    if force_reply is not None:
        data["reply_markup"] = {"force_reply": True, "input_field_placeholder": force_reply[:64]}
    elif buttons:
        data["reply_markup"] = {"inline_keyboard": buttons}
    return _call("sendMessage", data)


def send_photo(path: str | Path, caption: str = "", buttons: list[list[dict]] | None = None) -> dict | None:
    if not active():
        return None
    p = Path(path)
    data = {"caption": caption[:1000], "parse_mode": "HTML"}
    if buttons:
        data["reply_markup"] = {"inline_keyboard": buttons}
    with p.open("rb") as fh:
        return _call("sendPhoto", data, files={"photo": (p.name, fh)})


def send_file(path: str | Path, caption: str = "") -> dict | None:
    if not active():
        return None
    p = Path(path)
    with p.open("rb") as fh:
        return _call("sendDocument", {"caption": caption[:1000], "parse_mode": "HTML"}, files={"document": (p.name, fh)})


def alert(text: str) -> None:
    try:
        send(f"⚠️ {e(text)}")
    except Exception as exc:
        log.warning("alert not sent: %s", exc)


# ---------------------------------------------------------------- job cards

def job_card(app: Application, job: Job, sc: Score | None) -> tuple[str, list[list[dict]]]:
    qr = app.quality_report or {}
    lines = [f"<b>{e(job.title)}</b>", f"🏢 {e(job.company_name)} · 📍 {e(job.location or '—')}"]
    if sc:
        lines.append(f"⭐ <b>{sc.score}</b> (tier {sc.tier}) — {e(sc.reason)[:400]}")
        if sc.missing_skills:
            lines.append(f"➖ missing: {e(', '.join(sc.missing_skills[:6]))}")
        if sc.red_flags:
            lines.append(f"🚩 {e('; '.join(sc.red_flags[:3]))}")
    lines.append(f"📄 base CV: {e(str(qr.get('base_cv', '?')))} · lang {e(str(qr.get('language', '?')))} · source {e(job.source)}")
    if qr.get("warnings"):
        lines.append(f"ℹ️ {e('; '.join(qr['warnings'][:3]))[:300]}")
    if app.status == "qa_failed":
        lines.append(f"❌ QA failed: {e('; '.join(qr.get('hard_fail', [])[:3]))[:400]}")
    lines.append(f'🔗 <a href="{e(job.apply_url or job.url, quote=True)}">job ad</a>')
    buttons: list[list[dict]] = []
    if app.status == "awaiting_approval":
        buttons.append([{"text": "✅ Approve", "callback_data": f"approve:{app.id}"},
                        {"text": "⏭ Skip", "callback_data": f"skip:{app.id}"}])
    elif app.status == "qa_failed":
        buttons.append([{"text": "🔁 Retry tailoring", "callback_data": f"retry:{app.id}"},
                        {"text": "⏭ Skip", "callback_data": f"skip:{app.id}"}])
    if qr.get("dashboard"):
        # The dashboard is on localhost, which a phone can't open: the bot opens it on the Mac instead.
        buttons.append([{"text": "✏️ Edit (opens on Mac)", "callback_data": f"edit:{app.id}"}])
    return "\n".join(lines), buttons


def send_job_card(app: Application, job: Job, sc: Score | None, with_files: bool = True) -> None:
    text, buttons = job_card(app, job, sc)
    send(text, buttons)
    if with_files:
        for p in (app.tailored_cv_path, app.letter_path):
            if p and Path(p).exists():
                send_file(p)


def send_digest(run: Run) -> None:
    """One short message per search with a Review button (cards are opened on demand in the bot)."""
    if not active():
        return
    c = run.per_source_counts or {}
    with db.session() as s:
        rows = s.exec(select(Application, Job, Score).join(Job, Job.id == Application.job_id)
                      .join(Score, Score.job_id == Job.id, isouter=True)
                      .where(Application.status.in_(["awaiting_approval", "qa_failed", "approved"]))).all()
    started = run.started.replace(tzinfo=timezone.utc) if run.started.tzinfo is None else run.started
    new_rows = [r for r in rows if r[0].created_at and r[0].created_at.replace(tzinfo=timezone.utc) >= started]
    waiting = len(rows)
    lines = [f"🔎 <b>Search finished</b> · {datetime.now():%d.%m %H:%M}",
             f"Looked at {c.get('collected', 0):,} jobs → {c.get('kept', 0)} matched your rules → "
             f"<b>{len(new_rows)} new application(s)</b> tailored for you.".replace(",", ".")]
    for app, job, sc in sorted(new_rows, key=lambda r: -(r[2].score if r[2] else 0))[:6]:
        lines.append(f"{'🟢' if sc and sc.tier == 'A' else '🟡'} <b>{sc.score if sc else '–'}</b> · {e(job.title[:55])} — {e(job.company_name[:30])}")
    if run.errors:
        lines.append(f"\n⚠️ {len(run.errors)} small issue(s) — /status for details")
    if not new_rows:
        lines.append("Nothing new this time. I'll look again at the next scheduled search.")
    a_tier = [r for r in new_rows if r[2] and r[2].tier == "A" and r[0].status == "awaiting_approval"]
    from ..scoring import ready_to_prepare
    with db.session() as s:
        more = ready_to_prepare(s)
    if more:
        lines.append(f"➕ {more} more good match(es) found — not prepared yet. Tap <b>Prepare more</b> when you want them.")
    buttons = []
    if waiting:
        buttons.append([{"text": f"📋 Review now ({waiting})", "callback_data": "rv:0"}])
    if len(a_tier) > 1:
        buttons.append([{"text": f"✅ Approve all A-tier ({len(a_tier)})", "callback_data": "aa"}])
    if more:
        buttons.append([{"text": f"➕ Prepare 5 more ({more} ready)", "callback_data": "pm:5"}])
    send("\n".join(lines), buttons or None)
