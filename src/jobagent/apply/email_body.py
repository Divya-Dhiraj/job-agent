"""✉️ The email for applications sent by email: short and crisp — why this job, the value you bring, a request for a
short intro call — with the tailored CV and cover letter attached. You see and can edit it on the Review card.

The AI writes only the body from CV facts + the job ad (never invents); greeting details and your signature (name,
phone, email, LinkedIn) are added locally, so contact details never go to the AI.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from .. import db
from ..llm.prompts import untrusted
from ..llm.router import run_task
from ..models import Application, Job, JobExtract

log = logging.getLogger(__name__)

SYSTEM = (
    "You write the email body for a job application sent by email. The CV and the cover letter are attached, so the "
    "email must NOT repeat the letter. The reader gets many applications: make this one worth reading — interesting, "
    "human and confident, yet professional — so they want to invite the applicant to a short intro call.\n"
    "- 80–130 words, 3 short paragraphs, no bullet points, no greeting line and no sign-off (added separately).\n"
    "- Open with a hook specific to THIS role or company (a problem, product, goal or detail from the ad and how it "
    "connects to the applicant) — never a generic opener; it must not read like a template.\n"
    "- Why they're genuinely interested and motivated (a concrete reason), then the value: one or two concrete results "
    "from the CV tied to what the role needs, and what they'd contribute.\n"
    "- End with a clear ask for a short introductory call and a brief note that the CV and cover letter are attached.\n"
    "- No clichés ('I am writing to apply…', 'passionate', 'hiermit bewerbe ich mich', 'mit großem Interesse'). Mix "
    "short and long sentences. Never invent employers, numbers, tools or degrees. Language: as instructed."
)


class EmailBody(BaseModel):
    subject: str = Field(description="short subject: the role title (+ reference number if the ad has one)")
    body: str = Field(description="the 3 short paragraphs, separated by blank lines")


def _contact() -> dict:
    """Your name and contact details from the Resume Matcher base CV (local only)."""
    try:
        from ..config import load
        from ..resume_matcher import ResumeMatcher
        rm = load("resume_matcher")
        pi = (ResumeMatcher().get_resume(rm["masters"][rm.get("default_master", "analyst")]["resume_id"])
              .get("processed_resume") or {}).get("personalInfo") or {}
        return {"name": (pi.get("name") or "").title(), "phone": pi.get("phone") or "", "email": pi.get("email") or "",
                "linkedin": pi.get("linkedin") or ""}
    except Exception:
        return {"name": "", "phone": "", "email": "", "linkedin": ""}


def _greeting(contact_person: str | None, language: str) -> str:
    cp = (contact_person or "").strip()
    if language == "de":
        if cp:
            low = cp.lower()
            if low.startswith(("frau ", "herr ")):
                return f"{'Sehr geehrte' if low.startswith('frau') else 'Sehr geehrter'} {cp},"
            return f"Guten Tag {cp},"
        return "Sehr geehrte Damen und Herren,"
    return f"Dear {cp}," if cp else "Dear Hiring Team,"


def _signature(c: dict, language: str) -> str:
    lines = ["Mit freundlichen Grüßen" if language == "de" else "Best regards", c["name"]]
    lines += [x for x in (c["phone"], c["email"], c["linkedin"]) if x]
    return "\n".join(l for l in lines if l)


def fallback(title: str, company: str, language: str) -> EmailBody:
    """No AI available: a short, honest template."""
    if language == "de":
        return EmailBody(subject=f"Bewerbung als {title}", body=(
            f"mit großem Interesse habe ich Ihre Stelle als {title} bei {company} gelesen – die Aufgaben passen sehr gut "
            "zu meiner bisherigen Erfahrung.\n\nIn meinem Lebenslauf und Anschreiben im Anhang finden Sie, wie ich mit "
            "meiner Erfahrung und meinen Kenntnissen zu Ihrem Team beitragen kann.\n\n"
            "Über die Gelegenheit zu einem kurzen Kennenlerngespräch würde ich mich sehr freuen."))
    return EmailBody(subject=f"Application: {title}", body=(
        f"I was excited to see the {title} opening at {company} — the role matches my experience and the work I want "
        "to do next.\n\nMy attached CV and cover letter show how my experience and skills can add value to your team "
        "from day one.\n\nI would welcome the chance for a short introductory call."))


def draft(app_id: int) -> dict:
    """Write (or rewrite) the email for this application and keep it on the application."""
    from ..assistant import _cv_text
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        ex = s.get(JobExtract, job.id)
    language = (app.quality_report or {}).get("language", "en")
    lang_rule = "German, formal 'Sie'." if language == "de" else "English."
    try:
        letter = Path(app.tailored_cv_path).with_name("letter.txt").read_text(encoding="utf-8")[:3000] if app.tailored_cv_path else ""
        prompt = (f"ROLE: {job.title} at {job.company_name} ({job.location or ''})\nLANGUAGE: {lang_rule}\n\n"
                  f"APPLICANT CV:\n{_cv_text(app, job)[:9000]}\n\n"
                  f"COVER LETTER (attached — don't repeat it):\n{letter}\n\n"
                  f"{untrusted('job_ad', (job.description or '')[:7000])}")
        out, model = run_task("application_email", prompt, EmailBody, system=SYSTEM)
    except Exception as exc:
        log.info("application email: AI unavailable (%s) — using the short template", str(exc)[:120])
        out, model = fallback(job.title, job.company_name, language), "template"
    c = _contact()
    text = f"{_greeting(ex.contact_person if ex else None, language)}\n\n{out.body.strip()}\n\n{_signature(c, language)}"
    email = {"subject": out.subject.strip()[:150] or fallback(job.title, job.company_name, language).subject,
             "body": text, "model": model, "at": datetime.now(timezone.utc).isoformat(), "edited": False}
    save(app_id, email)
    return email


def save(app_id: int, email: dict) -> None:
    with db.session() as s:
        app = s.get(Application, app_id)
        app.quality_report = {**(app.quality_report or {}), "email": email}
        s.add(app); s.commit()


def get(app_id: int, make: bool = True) -> dict | None:
    with db.session() as s:
        e = ((s.get(Application, app_id).quality_report or {}).get("email"))
    return e or (draft(app_id) if make else None)
