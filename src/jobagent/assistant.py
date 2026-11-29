"""Role assistant: answers application-form questions for ONE job, grounded in that job's ad,
the tailored CV for it (plus the user's other CV versions) and the answer bank.

Used from Telegram ("💬 Ask" on a job) and by form pre-fill to draft answers to free-text questions.
"""
from __future__ import annotations

from typing import Optional

import yaml
from pydantic import BaseModel, Field

from . import db
from .llm.prompts import untrusted
from .llm.router import run_task
from .models import Application, Job

STYLES = {
    "short": "Make it shorter: 2–3 sentences, under 60 words.",
    "long": "Make it more detailed: 150–220 words with one concrete example from the CV.",
    "de": "Write it in German (professional 'Sie' register unless the question uses 'du').",
    "en": "Write it in English.",
    "formal": "Make the tone more formal.",
    "again": "Write a different version with a different angle or example.",
}

SYSTEM = (
    "You help a job applicant answer questions in an online application form for ONE specific job.\n"
    "Rules: write in the first person as the applicant; answer exactly what is asked; be specific and natural, "
    "not generic; default length 60–150 words unless the question implies a short answer (e.g. a number, yes/no, "
    "a date, a single link). Use ONLY facts found in the CANDIDATE CV or ANSWER BANK — never invent employers, "
    "skills, numbers, degrees or experience. If the question needs information you don't have (e.g. a specific "
    "certificate, a reference contact, a preference), set needs_user_input to a short description of what is "
    "missing and still give the best partial answer. Match the language of the question unless told otherwise. "
    "No greeting or sign-off; output only the text to paste into the form."
)


class RoleAnswer(BaseModel):
    answer: str
    needs_user_input: Optional[str] = Field(default=None, description="what the applicant must add, if anything")
    facts_used: list[str] = Field(default_factory=list, description="which CV facts the answer relies on")


def _cv_text(app: Application, job: Job) -> str:
    from .master_select import choose_master
    from .resume_matcher import BaseCV, ResumeMatcher
    rm = ResumeMatcher()
    qr = app.quality_report or {}
    parts = []
    rid = qr.get("rm_resume_id")
    if rid:
        try:
            tailored = rm.get_resume(rid).get("processed_resume")
            if tailored:
                parts.append("=== TAILORED CV SENT FOR THIS JOB ===\n" + BaseCV("tailored", rid, None, tailored).as_text())
        except Exception:
            pass
    family = qr.get("base_cv") or choose_master(job.title, job.description).family
    parts.append(rm.all_facts_text(family))
    return "\n\n".join(parts)


def answer(app_id: int, question: str, *, style: str | None = None, previous: str | None = None) -> RoleAnswer:
    from .apply.answers import bank, public_facts
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
    b = bank()
    facts = yaml.safe_dump(public_facts(b), allow_unicode=True) if b else "(none)"
    prior = (app.quality_report or {}).get("form_answers") or {}
    prompt = (f"JOB: {job.title} at {job.company_name} ({job.location or ''})\n\n"
              f"CANDIDATE CV:\n{_cv_text(app, job)}\n\nANSWER BANK:\n{facts}\n\n"
              + (f"ANSWERS ALREADY GIVEN IN THIS FORM:\n{yaml.safe_dump(prior, allow_unicode=True)}\n\n" if prior else "")
              + f"{untrusted('job_ad', (job.description or '')[:8000])}\n\n"
              f"FORM QUESTION:\n{untrusted('form_question', question)}\n"
              + (f"\nPREVIOUS DRAFT:\n{previous}\n" if previous else "")
              + (f"\nINSTRUCTION: {STYLES[style]}\n" if style in STYLES else ""))
    out, _ = run_task("role_answer", prompt, RoleAnswer, system=SYSTEM)
    return out


def save_form_answer(app_id: int, question: str, text: str) -> None:
    """Remember a role-specific answer; form pre-fill uses it for this application."""
    with db.session() as s:
        app = s.get(Application, app_id)
        qr = dict(app.quality_report or {})
        answers = dict(qr.get("form_answers") or {})
        answers[question.strip()] = text.strip()
        qr["form_answers"] = answers
        app.quality_report = qr
        s.add(app); s.commit()


FACT_RX = (r"\b(name|e-?mail|phone|telefon|mobile|city|stadt|zip|plz|postal|country|land|linkedin|github|website|portfolio|"
           r"salary|gehalt|compensation|start|date|datum|nationality|staatsangehörigkeit|street|address|adresse|notice|"
           r"kündigung|available|verfügbar|relocat|umzug|visa|sponsor|permit|aufenthalt|hours|stunden|licen[cs]e|führerschein|"
           r"gender|geschlecht|pronoun|title|anrede)\b")
FREE_RX = r"\b(why|warum|wieso|describe|beschreib|tell us|erzähl|explain|erklär|motivation|experience with|erfahrung mit|example|beispiel|how would you|wie würden)\b"


def is_free_text(question: str) -> bool:
    """Questions worth drafting (motivation, experience…) vs. simple facts (name, notice period, salary…)."""
    import re
    q = question.lower().strip()
    if re.search(FREE_RX, q):
        return True
    if re.search(FACT_RX, q) and len(q) < 80:
        return False
    return len(q) > 40
