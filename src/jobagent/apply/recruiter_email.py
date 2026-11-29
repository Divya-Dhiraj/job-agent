"""✉️ Email the recruiter / hiring manager directly — next to applying through the portal.

When a job ad names a contact email, Job Agent drafts a short, attention-getting email: a hook specific to this job,
why you're genuinely interested, one or two concrete results from your CV that match what they need (not a repeat of
the cover letter), how you'd contribute, that you've also applied through their portal, and a request for a short
intro call. Your tailored CV and cover letter are attached. Nothing is sent until you press Send in the dashboard.

Contact details (yours) are added locally — they never go to the AI. The job ad is untrusted data.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from .. import db
from ..llm.prompts import untrusted
from ..llm.router import run_task
from ..models import Application, Event, Job, JobExtract
from .email_body import _contact, _greeting, _signature

log = logging.getLogger(__name__)
EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.I)
NEVER = re.compile(r"accommodat|datenschutz|privacy|dsb|gdpr|dsgvo|noreply|no-reply|donotreply|unsubscribe|presse?@|press\b|"
                   r"media@|sales@|vertrieb@|invoice|rechnung|support@|abuse@|webmaster|info@|kontakt@|contact@|office@|"
                   r"compliance|whistle|ethics|security@|it@", re.I)
TEAM = re.compile(r"^(jobs?|karriere|career|careers|bewerbung|bewerbungen|recruit\w*|talent\w*|hr|personal|people|"
                  r"application|applications|hiring|stellen)\b", re.I)
ROLE_RX = re.compile(r"(recruit\w*|talent acquisition|hr business partner|personalreferent\w*|people partner|"
                     r"hiring manager|head of [\w &/-]+|team ?lead\w*|teamleiter\w*|abteilungsleiter\w*|leiter\w* [\w-]+|ansprechpartner\w*)", re.I)
NAME_NEAR = re.compile(r"(?:(?:frau|herr|mr\.?|ms\.?|mrs\.?)\s+)?([A-ZÄÖÜ][a-zäöüß]+(?:[-\s][A-ZÄÖÜ][a-zäöüß]+){1,2})")

SYSTEM = (
    "You write a short cold email from a job applicant to the recruiter or hiring manager named in a job ad. The "
    "applicant ALSO applies through the company's portal; the CV and cover letter are attached. The reader gets many "
    "emails: this one must be worth reading — interesting, human and confident, yet professional — so they want to "
    "offer a short intro call.\n"
    "Rules:\n"
    "- 90–140 words, 3–4 short paragraphs, no bullet points, no greeting line and no sign-off (added separately).\n"
    "- Open with a hook that is specific to THIS role or company (a problem, product, goal or detail from the ad and how "
    "it connects to the applicant) — never a generic opener. Vary structure; it must not read like a template.\n"
    "- Say why the applicant is genuinely interested and motivated (a concrete reason, not flattery).\n"
    "- Show value: one or two concrete results from the CV (numbers if the CV has them) tied to what the role needs, "
    "and what they would contribute in the first months.\n"
    "- Do NOT repeat sentences or the main examples of the cover letter (it's attached) — pick a different angle.\n"
    "- Mention once, briefly, that they have also applied through the careers portal and attached their CV and cover letter.\n"
    "- Close with a clear, easy ask: a 15-minute intro call (e.g. next week).\n"
    "- Never use clichés: 'I am writing to…', 'I hope this email finds you well', 'passionate', 'I believe I would be a "
    "great fit', 'hiermit bewerbe ich mich', 'mit großem Interesse habe ich'. Short and long sentences mixed.\n"
    "- Never invent employers, numbers, tools, degrees or certificates — only facts in the CV.\n"
    "- Subject: max 8 words, specific and intriguing but professional (role + a hook), never just 'Application'.\n"
    "- Language as instructed (German: formal 'Sie', modern and direct, not stiff)."
)


class Draft(BaseModel):
    subject: str
    body: str = Field(description="3–4 short paragraphs separated by blank lines")


def contacts(job: Job, ex: JobExtract | None = None) -> list[dict]:
    """Emails in the ad worth writing to: a named person first, then the recruiting team's inbox."""
    text = job.description or ""
    out, seen = [], set()
    for m in EMAIL_RX.finditer(text):
        email = m.group(0).rstrip(".").strip()
        low = email.lower()
        if low in seen or NEVER.search(low):
            continue
        seen.add(low)
        local = low.split("@")[0]
        start = text.rfind("\n", 0, m.start()) + 1
        line = text[start:m.start()]
        # the email's own sentence (and the line above when the address stands alone)
        sent = re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])", line)[-1]
        if len(sent.strip()) < 8:
            sent = text[text.rfind("\n", 0, max(0, start - 1)) + 1:m.start()]
        line_before = [sent]
        name = None
        if ex and ex.contact_person and any(p.lower() in local for p in re.split(r"[\s.-]+", ex.contact_person) if len(p) > 2):
            name = ex.contact_person
        if not name:
            for cand in reversed(NAME_NEAR.findall(" ".join(line_before))):
                if any(p.lower() in local for p in cand.split() if len(p) > 2):
                    name = cand
                    break
        if not name and ex and ex.contact_person and not TEAM.match(local):
            name = ex.contact_person
        roles = ROLE_RX.findall(" ".join(line_before))
        role = roles[-1] if roles else None
        kind = "team" if TEAM.match(local) else "person" if (name or re.match(r"^[a-z]+[._-][a-z]+$", local)) else "team"
        out.append({"email": email, "name": name, "role": role.strip() if role else None, "kind": kind})
    return sorted(out, key=lambda c: (c["kind"] != "person", not c["name"]))


def _recent_openings(limit: int = 6) -> list[str]:
    """Openings of your last drafts — so the next one doesn't start the same way."""
    from sqlmodel import select
    with db.session() as s:
        rows = s.exec(select(Application).order_by(Application.created_at.desc()).limit(80)).all()
    out = []
    for a in rows:
        e = (a.quality_report or {}).get("recruiter_email") or {}
        body = e.get("body") or ""
        paras = [p for p in body.split("\n\n") if p.strip()]
        if len(paras) > 1:
            out.append(paras[1].strip()[:140])
        if len(out) >= limit:
            break
    return out


def draft(app_id: int, to: str | None = None) -> dict:
    from ..assistant import _cv_text
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        ex = s.get(JobExtract, job.id)
    found = contacts(job, ex)
    target = next((c for c in found if c["email"].lower() == (to or "").lower()), None) or (found[0] if found else None)
    if to and not target:
        target = {"email": to.strip(), "name": None, "role": None, "kind": "person"}
    if not target:
        return {"available": False, "reason": "The job ad has no recruiter or hiring-manager email."}
    language = (app.quality_report or {}).get("language", "en")
    letter = ""
    if app.tailored_cv_path:
        try:
            letter = Path(app.tailored_cv_path).with_name("letter.txt").read_text(encoding="utf-8")[:3000]
        except OSError:
            pass
    who = target["name"] or ("the recruiting team" if target["kind"] == "team" else "the contact")
    openings = _recent_openings()
    prompt = (f"ROLE: {job.title} at {job.company_name} ({job.location or ''})\n"
              f"WRITING TO: {who}{' — ' + target['role'] if target.get('role') else ''}\n"
              f"LANGUAGE: {'German, formal Sie.' if language == 'de' else 'English.'}\n\n"
              f"APPLICANT CV:\n{_cv_text(app, job)[:9000]}\n\n"
              f"COVER LETTER (attached — don't repeat it):\n{letter}\n\n"
              + (f"OPENINGS OF THE APPLICANT'S RECENT EMAILS (start differently):\n- " + "\n- ".join(openings) + "\n\n" if openings else "")
              + untrusted("job_ad", (job.description or "")[:7000]))
    out, model = run_task("recruiter_email", prompt, Draft, system=SYSTEM)
    c = _contact()
    greet = _greeting(target["name"], language) if target["name"] else ("Hallo liebes Recruiting-Team," if language == "de" else "Hello hiring team,")
    email = {"to": target["email"], "name": target["name"], "kind": target["kind"], "subject": out.subject.strip()[:120],
             "body": f"{greet}\n\n{out.body.strip()}\n\n{_signature(c, language)}", "model": model,
             "at": datetime.now(timezone.utc).isoformat(), "edited": False, "contacts": found}
    _store(app_id, email)
    return {**email, "available": True, "attachments": _attachments(app)}


def _attachments(app: Application) -> list[str]:
    return [Path(p).name for p in (app.tailored_cv_path, app.letter_path) if p and Path(p).exists()]


def _store(app_id: int, email: dict) -> None:
    with db.session() as s:
        app = s.get(Application, app_id)
        old = (app.quality_report or {}).get("recruiter_email") or {}
        keep = {k: old[k] for k in ("sent_at", "message_id", "sent_to") if k in old}
        app.quality_report = {**(app.quality_report or {}), "recruiter_email": {**email, **keep}}
        s.add(app); s.commit()


def get(app_id: int, make: bool = True) -> dict:
    """The saved draft (and what can be found) — drafted on first open if the ad has a contact email."""
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        ex = s.get(JobExtract, job.id)
        e = (app.quality_report or {}).get("recruiter_email")
        att = _attachments(app)
    if e:
        return {**e, "available": True, "attachments": att}
    if not contacts(job, ex):
        return {"available": False, "reason": "The job ad has no recruiter or hiring-manager email."}
    return draft(app_id) if make else {"available": True, "drafted": False}


def save(app_id: int, to: str, subject: str, body: str) -> dict:
    e = get(app_id, make=False)
    _store(app_id, {**{k: v for k, v in e.items() if k not in ("available", "attachments", "drafted")},
                    "to": to.strip(), "subject": subject.strip()[:150], "body": body.strip()[:6000], "edited": True})
    return {"message": "✉️ Saved."}


def send(app_id: int) -> dict:
    """You pressed Send (and confirmed): the email goes out from your Gmail with your CV + cover letter attached."""
    from ..tracking import gmail_client
    with db.session() as s:
        app = s.get(Application, app_id)
        e = dict((app.quality_report or {}).get("recruiter_email") or {})
        files = [p for p in (app.tailored_cv_path, app.letter_path) if p and Path(p).exists()]
    if not e.get("to") or not e.get("body"):
        raise ValueError("There's no email to send yet.")
    if e.get("sent_at"):
        raise ValueError(f"Already sent to {e.get('sent_to') or e['to']} on {e['sent_at'][:10]}.")
    if not EMAIL_RX.fullmatch(e["to"].strip()):
        raise ValueError("The address doesn't look like an email.")
    if app.tailored_cv_path:
        from ..tailor import sync_from_resume_matcher
        sync_from_resume_matcher(app_id)          # your latest Resume Matcher edits go out
    sent = gmail_client.send(e["to"].strip(), e.get("subject") or "", e["body"], files)
    try:
        gmail_client.add_label(sent["id"], "Jobs/Outreach")
    except Exception:
        pass
    now = datetime.now(timezone.utc).isoformat()
    with db.session() as s:
        app = s.get(Application, app_id)
        qr = dict(app.quality_report or {})
        qr["recruiter_email"] = {**e, "sent_at": now, "message_id": sent.get("id"), "sent_to": e["to"].strip()}
        app.quality_report = qr
        s.add(app)
        s.add(Event(application_id=app_id, type="outreach", summary=f"Emailed {e.get('name') or e['to']} directly (CV + letter attached)."))
        s.commit()
    return {"message": f"📤 Sent to {e.get('name') or e['to']} with your CV and cover letter.", "sent_at": now}
