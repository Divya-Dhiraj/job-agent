"""Follow-ups: draft after 14 days without reply (LLM I), ghosted after 30 days."""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from .. import config, db
from ..bot import notify
from ..llm.router import run_task
from ..models import Application, Event, Job
from ..schemas import FollowupDraft
from . import gmail_client

e = html.escape
SYSTEM = ("Write a short, polite follow-up email (max 120 words) from a job applicant asking about the status of "
          "their application. Professional, warm, not pushy. Same language as requested. No invented facts.")


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt and dt.tzinfo is None else dt


def check() -> dict:
    f = config.rules()["followups"]
    now = datetime.now(timezone.utc)
    drafted = ghosted = 0
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status.in_(["submitted", "applied", "received"]))).all()
        for app, job in rows:
            applied = _aware(app.applied_at)
            if not applied:
                continue
            if not app.last_reply_at or app.status == "received":
                if now - applied >= timedelta(days=f["ghosted_after_days"]):
                    app.status = job.status = "ghosted"
                    s.add(Event(application_id=app.id, type="ghosted"))
                    ghosted += 1
                elif app.follow_up_due and _aware(app.follow_up_due) <= now and not (app.quality_report or {}).get("followup_draft"):
                    lang = (app.quality_report or {}).get("language", "en")
                    draft, _ = run_task("followup_draft",
                                        f"Language: {'German' if lang == 'de' else 'English'}\nRole: {job.title}\n"
                                        f"Company: {job.company_name}\nApplied on: {applied:%d.%m.%Y}", FollowupDraft,
                                        system=SYSTEM)
                    app.quality_report = {**(app.quality_report or {}), "followup_draft": draft.model_dump()}
                    can_send = app.channel == "email" and app.gmail_thread_id and gmail_client.configured()
                    notify.send(f"⏰ No reply for {f['follow_up_after_days']} days — <b>{e(job.title)}</b> @ {e(job.company_name)}\n\n"
                                f"<b>{e(draft.subject)}</b>\n{e(draft.body)}",
                                [[{"text": "📧 Send follow-up" if can_send else "✔️ I sent it", "callback_data": f"followup:{app.id}"}]])
                    drafted += 1
            s.add(app); s.add(job)
        s.commit()
    return {"drafted": drafted, "ghosted": ghosted}


def send_followup(app_id: int) -> str:
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        draft = (app.quality_report or {}).get("followup_draft")
        if not draft:
            return "No draft."
        if app.channel == "email" and app.gmail_thread_id and gmail_client.configured():
            thread = gmail_client.gmail().users().threads().get(userId="me", id=app.gmail_thread_id).execute()
            first = thread["messages"][0]
            to = gmail_client.header(first, "To") or gmail_client.header(first, "From")
            gmail_client.send(to, draft["subject"], draft["body"], thread_id=app.gmail_thread_id,
                              in_reply_to=gmail_client.header(first, "Message-ID"))
            msg = "📧 Follow-up sent."
        else:
            msg = "✔️ Noted that you sent it."
        s.add(Event(application_id=app.id, type="follow_up_sent"))
        app.follow_up_due = None
        s.add(app); s.commit()
    return msg
