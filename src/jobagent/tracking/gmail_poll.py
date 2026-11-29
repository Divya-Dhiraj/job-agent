"""Stage 7: poll Gmail for replies, classify (LLM H), update statuses, label, alert."""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone
from email.utils import parseaddr, parsedate_to_datetime

from sqlmodel import select

from .. import db
from ..ats_detect import normalise_company
from ..bot import notify
from ..llm.prompts import untrusted
from ..llm.router import run_task
from ..models import Application, Company, Event, GmailSeen, Job
from ..schemas import ReplyClass
from ..sources.util import html_to_text
from . import gmail_client

log = logging.getLogger(__name__)
e = html.escape
ATS_SENDERS = re.compile(r"greenhouse|lever\.co|personio|smartrecruiters|myworkday|workday|successfactors|recruitee|"
                         r"ashbyhq|softgarden|join\.com|teamtailor|workable|jobvite|icims|taleo|avature|phenom|"
                         r"rexx|dvinci|umantis|onlyfy|prescreen|concludis", re.I)
# "approved" too: you may submit an approved form yourself (e.g. after a CAPTCHA) — its email must still count
OPEN_STATES = ("approved", "submitted", "applied", "received", "interview", "info_request")
STATUS_FOR = {"received": "received", "rejection": "rejected", "interview": "interview",
              "info_request": "info_request", "offer": "offer"}
LABEL_FOR = {"interview": "Jobs/Interview", "rejection": "Jobs/Rejected", "offer": "Jobs/Interview",
             "received": "Jobs/Applied", "info_request": "Jobs/Applied"}

CLASSIFY_SYSTEM = ("Classify an email a job applicant received. received = automatic or human confirmation that "
                   "the application arrived; rejection; interview = invitation or scheduling of any interview/call/"
                   "test; info_request = they ask for documents or information; offer = job offer; other = unrelated.")


# Clear cases are recognised locally (no AI, works when the AI is busy); only unclear emails go to the AI.
LOCAL_CLASSES = [
    ("interview", re.compile(r"\b(interview|vorstellungsgespräch|kennenlerngespräch|kennenlern-?termin|invite you to (a|an) (call|chat|meeting)|"
                             r"einladung zu(m|r)? (gespräch|interview|telefon)|schedule (a|an|your) (call|interview)|calendly\.com|"
                             r"terminvorschlag)", re.I)),
    ("rejection", re.compile(r"(unfortunately|we regret|not (be )?mov(e|ing) forward|decided to (proceed|move forward|pursue) with other|"
                             r"other candidates|not been successful|leider (müssen|können|haben) wir|absage|nicht berücksichtigen|"
                             r"anderen? (kandidat|bewerber)|position (has been|is) filled)", re.I)),
    ("received", re.compile(r"(thank you for (applying|your application|your interest)|application (has been|was) (received|submitted)|"
                            r"we('ve| have) received your application|successfully (applied|submitted)|"
                            r"vielen dank für (ihre|deine) bewerbung|danke für (ihre|deine) bewerbung|eingangsbestätigung|"
                            r"(ihre|deine) bewerbung (ist|wurde) (bei uns )?(eingegangen|erhalten)|bewerbung erhalten)", re.I)),
]


def classify_local(subject: str, body: str) -> ReplyClass | None:
    """Confirmation / rejection / interview from the usual wording, or None when it isn't clear."""
    text = f"{subject}\n{body}"[:5000]
    hits = [cat for cat, rx in LOCAL_CLASSES if rx.search(text)]
    if not hits:
        return None
    cat = hits[0]                                  # interview > rejection > received (a rejection often thanks you too)
    summary = {"received": "Confirmation that the application arrived.", "rejection": "The company declined the application.",
               "interview": "The company proposes an interview or call."}[cat]
    return ReplyClass(category=cat, summary=summary)


def match_application(msg: dict, open_apps: list[tuple[Application, Job, Company | None]]) -> tuple[Application, Job] | None:
    thread = msg.get("threadId")
    sender = parseaddr(gmail_client.header(msg, "From"))[1].lower()
    domain = sender.split("@")[-1]
    subject = gmail_client.header(msg, "Subject")
    plain, htm = gmail_client.body_text(msg)
    text = f"{subject}\n{gmail_client.header(msg, 'From')}\n{plain or html_to_text(htm)}"[:6000]
    text_norm = normalise_company(text)
    for app, job, comp in open_apps:
        if app.gmail_thread_id and app.gmail_thread_id == thread:
            return app, job
    candidates = []
    for app, job, comp in open_apps:
        name = normalise_company(job.company_name)
        site = (comp.website or "").replace("www.", "").split("/")[0] if comp else ""
        by_domain = bool(site) and domain.endswith(site.split(".", 1)[-1] if site.count(".") > 1 else site)
        by_name = bool(name) and len(name) > 2 and re.search(rf"\b{re.escape(name)}\b", text_norm)
        title_hit = any(w in text.lower() for w in job.title.lower().split() if len(w) > 4)
        # name-only matches need a corroborating signal (ATS sender or the job title) to avoid newsletters
        if by_domain or (by_name and (ATS_SENDERS.search(domain) or title_hit)):
            candidates.append((2 * by_domain + bool(by_name) + title_hit, app, job))
    if not candidates:
        return None
    candidates.sort(key=lambda c: -c[0])
    return candidates[0][1], candidates[0][2]


def poll(query: str = "newer_than:4d -from:me -in:chats -category:promotions -category:social") -> dict:
    if not gmail_client.configured():
        return {"skipped": "gmail not connected"}
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status.in_(OPEN_STATES))).all()
        comps = {c.name_norm: c for c in s.exec(select(Company)).all()}
        seen = set(s.exec(select(GmailSeen.message_id)).all())
    open_apps = [(a, j, comps.get(normalise_company(j.company_name))) for a, j in rows]
    counts = {"checked": 0, "matched": 0, "open_applications": len(open_apps)}
    for ref in gmail_client.search(query, 100):
        if ref["id"] in seen:
            continue
        try:
            msg = gmail_client.get_message(ref["id"])
            counts["checked"] += 1
            hit = match_application(msg, open_apps) if open_apps else None
            if hit:
                handle(msg, *hit)
                counts["matched"] += 1
        except Exception as exc:                   # one bad email never stops the check; it's retried next time
            log.warning("email %s not processed yet: %s", ref["id"], str(exc)[:160])
            counts["retry_later"] = counts.get("retry_later", 0) + 1
            continue
        with db.session() as s:
            s.add(GmailSeen(message_id=ref["id"], matched_application=hit[0].id if hit else None))
            s.commit()
    return counts


def handle(msg: dict, app: Application, job: Job) -> None:
    subject = gmail_client.header(msg, "Subject")
    plain, htm = gmail_client.body_text(msg)
    body = (plain or html_to_text(htm))[:4000]
    cls = classify_local(subject, body)
    if cls is None or cls.category == "interview":  # unclear ones (and interview details like the time) → AI
        try:
            cls, _ = run_task("reply_classify", f"Application: {job.title} at {job.company_name}\nSubject: {subject}\n\n"
                              f"{untrusted('email', body)}", ReplyClass, system=CLASSIFY_SYSTEM)
        except Exception:
            if cls is None:
                raise                              # nothing to go on: retried at the next check
    
    if cls.category == "other":
        return
    try:
        at = parsedate_to_datetime(gmail_client.header(msg, "Date"))
    except (TypeError, ValueError):
        at = datetime.now(timezone.utc)
    with db.session() as s:
        a = s.get(Application, app.id)
        j = s.get(Job, job.id)
        s.add(Event(application_id=a.id, type=cls.category, at=at, source_message_id=msg["id"], summary=cls.summary))
        rank = ["approved", "submitted", "received", "info_request", "interview", "offer"]
        new_status = STATUS_FOR[cls.category]
        if new_status == "rejected" or rank.index(new_status) >= rank.index(a.status if a.status in rank else "submitted"):
            a.status = j.status = new_status
        a.last_reply_at = at
        if cls.category == "received" and not a.applied_at:
            a.applied_at = at  # confirmed by email: this is the real application date
        a.gmail_thread_id = a.gmail_thread_id or msg.get("threadId")
        if cls.category == "received":
            if not a.follow_up_due:  # the follow-up clock starts with the confirmation
                from datetime import timedelta
                from .. import config
                a.follow_up_due = (a.applied_at or at) + timedelta(days=config.rules()["followups"]["follow_up_after_days"])
        else:
            a.follow_up_due = None   # they replied: no follow-up needed
        s.add(a); s.add(j); s.commit()
    try:
        gmail_client.add_label(msg["id"], LABEL_FOR[cls.category])
    except Exception:
        pass
    icon = {"interview": "🎉", "offer": "🏆", "rejection": "📭", "received": "✅", "info_request": "📝"}[cls.category]
    buttons = None
    if cls.category == "interview":
        buttons = [[{"text": "🧠 Prep pack", "callback_data": f"prep:{app.id}"}]]
        if cls.interview_datetime:
            buttons[0].append({"text": "📅 Add to calendar", "callback_data": f"cal:{app.id}"})
            with db.session() as s:
                a = s.get(Application, app.id)
                a.quality_report = {**(a.quality_report or {}), "interview_at": cls.interview_datetime}
                s.add(a); s.commit()
    heading = "Applied — confirmation received" if cls.category == "received" else cls.category.replace('_', ' ').title()
    notify.send(f"{icon} <b>{e(heading)}</b> — {e(job.title)} @ {e(job.company_name)}\n"
                f"{e(cls.summary)}\n<i>{e(subject)}</i>", buttons)
