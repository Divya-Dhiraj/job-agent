"""🤖 The Claude brief: everything about you that an application form can ask, in one text — for Claude in Chrome.

Claude in Chrome starts every chat knowing nothing about you. You paste this brief (📋 Copy for Claude in the
extension or on a Review card), or tell Claude to read http://127.0.0.1:8765/claude first, and it fills the form
with your real details and common sense. Nothing goes anywhere unless you paste it or point Claude at the page.
Phone, address and birth date are included because you asked for complete forms; `private=False` leaves them out.
"""
from __future__ import annotations

import re
from datetime import date

from . import db, extfill, phonefill

PRIVATE_RX = re.compile(r"phone|telefon|mobil|handy|address|adresse|straße|strasse|street|plz|postal|zip|birth|geburt", re.I)
SKIP_RX = re.compile(r"captcha|zeichen|password|passwort|security code|sicherheitscode|iban|credit card", re.I)

RULES = """HOW TO FILL (rules for you, Claude):
- Fill EVERY field of the application form, using the details below; where they don't say, use common sense for
  this applicant (it's an ordinary job application — pick the sensible, honest answer).
- Choice fields: pick exactly one of the offered options. Free-text questions: answer briefly in the form's language,
  in the first person, only with facts from this brief (never invent employers, skills, numbers, degrees).
- Salutation / gender: from "Anrede" below. Diversity / EEO / disability / health / criminal-record questions: choose
  "Prefer not to say / Keine Angabe" if offered; otherwise the most common neutral answer, and tell me which you chose.
- "How did you hear about us": use the default below unless the form's options suggest a better match (e.g. LinkedIn).
- Dates: today is {today}. "Earliest start" = immediately → today's date in the field's format.
- Uploads: CV and cover letter are the files listed below (tailored for this job when listed).
- Never type passwords, never fill hidden "leave empty / robots only" fields, never solve CAPTCHAs.
- Do NOT press the final Submit / Send / Bewerbung absenden button — stop and ask me. "Next / Weiter" is fine.
- At the end, list anything you guessed or couldn't fill."""


def _bank():
    from .apply.answers import bank
    try:
        return bank()
    except Exception:
        return None


def _person() -> dict:
    try:
        from .apply.dispatch import _person as p
        return p()
    except Exception:
        return {}


def _saved_answers(app_id: int | None, private: bool) -> dict[str, str]:
    """Your answers from earlier forms (saved + learned), newest wins; no CAPTCHA/password-like entries."""
    from sqlmodel import select
    from .models import AnswerBankLog
    out: dict[str, str] = {}
    try:
        with db.session() as s:
            for row in s.exec(select(AnswerBankLog).order_by(AnswerBankLog.asked_at)).all():
                if row.answer:
                    out[row.question.strip()] = row.answer.strip()
    except Exception:
        pass
    for q, a in extfill._saved(app_id).items():
        out[str(q).strip()] = str(a).strip()
    return {q: a for q, a in out.items() if q and a and len(a) < 600 and not SKIP_RX.search(q) and not phonefill.is_trap(q)
            and not extfill.SKIP_RX.search(q) and not re.search(r"ask anything|frag mich|chat", q, re.I)   # search / chat boxes
            and not extfill.SALARY_RX.search(q)                    # MY DETAILS has the one true salary
            and (private or not PRIVATE_RX.search(q))}


def _cv_text(app_id: int | None) -> tuple[str, str]:
    """(label, CV as text without contact details): the tailored CV for this application, else the analyst master."""
    from .jd_match import cv_sections, cv_text
    from .models import Application
    from .resume_matcher import ResumeMatcher
    rm = ResumeMatcher()
    try:
        if app_id:
            with db.session() as s:
                a = s.get(Application, app_id)
                rid = (a.quality_report or {}).get("rm_resume_id") if a else None
            if rid:
                return "Tailored CV for this job", cv_text(cv_sections(rm.get_resume(rid)["processed_resume"]))
        return "Master CV", cv_text(cv_sections(rm.base_cv("analyst").data))
    except Exception:
        return "CV", "(Resume Matcher not reachable — use the CV file below)"


def build(app_id: int | None = None, private: bool = True, url: str = "", base: str = "http://127.0.0.1:8765") -> str:
    from .models import Application, Job
    b, p = _bank(), _person()
    if not app_id and url:
        app_id, _ = extfill._match(url, "", "", "")
    job_line, files = "", []
    if app_id:
        with db.session() as s:
            a = s.get(Application, app_id)
            j = s.get(Job, a.job_id) if a else None
        if a and j:
            job_line = f"JOB THIS FORM IS FOR: {j.title} — {j.company_name} ({j.location or ''})\n"
            for path, what in ((a.tailored_cv_path, "CV (tailored for this job)"), (a.letter_path, "Cover letter (for this job)")):
                if path:
                    files.append(f"- {what}: {path}")
    if not files:
        try:
            from .config import DATA_DIR
            cv = DATA_DIR / "uploads" / "base_cv_analyst.pdf"
            if cv.exists():
                files.append(f"- CV (general): {cv}")
        except Exception:
            pass
    try:
        from . import documents
        pic = documents.photo()
        if pic:
            files.append(f"- Application photo (Bewerbungsfoto): {pic}")
        files += [f"- {documents.TYPES.get(d.type, 'Document').split(' ', 1)[-1]}: {d.path}" for d in documents.all_docs()]
    except Exception:
        pass

    lines = ["ABOUT ME — use this to fill job application forms", job_line.rstrip()]
    me = [("Name", f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()),
          ("First name", p.get("first_name")), ("Last name", p.get("last_name")), ("Email", p.get("email"))]
    if b is not None:
        custom = b.custom or {}
        anrede = next((v for k, v in custom.items() if re.match(r"\s*(anrede|salutation)\b", k, re.I)), None)
        if private:
            me += [("Phone", b.phone), ("Street", b.street_address), ("Postal code", b.postal_code)]
            dob = next((v for k, v in custom.items() if re.match(r"\s*(date of birth|geburtsdatum)", k, re.I)), None)
            pob = next((v for k, v in custom.items() if re.match(r"\s*(place of birth|geburtsort)", k, re.I)), None)
            me += [("Date of birth", dob), ("Place of birth", pob)]
        me += [("City", b.city), ("Country", "Germany"), ("Anrede / salutation", anrede), ("Nationality", b.nationality),
               ("Work permit", b.work_permit), ("Needs visa sponsorship", "No" if not b.needs_visa_sponsorship else "Yes"),
               ("Earliest start", b.earliest_start), ("Notice period", b.notice_period),
               ("Salary expectation (EUR gross / year)", f"{b.salary.expected_eur_gross_year}"
                + (" (negotiable)" if getattr(b.salary, "negotiable", False) else "")),
               ("Willing to relocate", "Yes" if b.willing_to_relocate else "No"), ("Remote / hybrid / on-site", b.remote_preference),
               ("Weekly hours", str(b.weekly_hours)), ("Driving licence", {True: "Yes", False: "No", None: None}[b.drivers_license]),
               ("How did you hear about us (default)", b.how_did_you_hear_default)]
        me += [(k.capitalize(), v) for k, v in (b.links or {}).items()]
    lines += ["", "MY DETAILS:"] + [f"- {k}: {v}" for k, v in me if v not in (None, "", "None")]
    saved = _saved_answers(app_id, private)
    if saved:
        lines += ["", "MY ANSWERS FROM EARLIER FORMS (reuse when a question means the same):"]
        lines += [f"- {q}: {a}" for q, a in list(saved.items())[:120]]
    if files:
        lines += ["", "FILES TO UPLOAD:"] + files
    label, cv = _cv_text(app_id)
    lines += ["", f"{label.upper()} (facts about my experience — the only source for free-text answers):", cv]
    lines += ["", RULES.format(today=date.today().strftime("%d.%m.%Y (%Y-%m-%d)"))]
    return "\n".join(x for x in lines if x is not None).strip() + "\n"


def prompt(app_id: int | None = None, url: str = "", leftovers: list[str] | None = None, private: bool = True) -> str:
    """What 📋 Copy for Claude puts on the clipboard: the instruction + the brief (+ questions Job Agent left)."""
    head = ("Please fill the job application form in my current tab for me, using ONLY the information below and "
            "common sense. Fill every field, go through all steps with Next/Weiter, but stop before the final Submit "
            "and ask me. At the end, tell me what you guessed.\n\n")
    left = ""
    if leftovers:
        left = "Job Agent already filled most fields; these were still open:\n" + "\n".join(f"- {q}" for q in leftovers[:40]) + "\n\n"
    return head + left + build(app_id, private=private, url=url)
