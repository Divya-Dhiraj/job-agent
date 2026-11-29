"""🧠 Answer agent: answers a page of form questions the quick local fill couldn't, from your CV + saved answers.

Local first (profile rules, saved answers — no AI) happens in extfill.fill; only the leftovers come here, in one
call per page. Facts only from the CV and saved answers (never invented); free-text answers are drafted from the CV
and the job ad and marked so you check them. Phone, address and birth date never go to the AI.
"""
from __future__ import annotations

import logging
import re
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field

from . import db, extfill, phonefill
from .llm.prompts import untrusted
from .llm.router import run_task
from .models import Application, Job

log = logging.getLogger(__name__)

PRIVATE_RX = re.compile(r"phone|telefon|mobil|handy|address|adresse|straße|strasse|street|plz|postal|zip|birth|geburt|"
                        r"iban|passport|reisepass|ausweis|tax|steuer|social security|sozialversicherung", re.I)
MAX_QUESTIONS = 40

SYSTEM = (
    "You fill in an online job application form for ONE applicant, in their own words (first person).\n"
    "You get the applicant's CV, their saved answers, the job ad and the form questions still empty.\n"
    "For EACH question return one entry with its key:\n"
    "- kind 'fact': a short factual answer that follows directly from the CV or saved answers (e.g. years of "
    "experience computed from CV dates, highest degree, languages, a skill clearly in the CV, work permit stated in "
    "the saved answers).\n"
    "- kind 'draft': an open question (motivation, 'describe…', 'why…', cover-letter-style). Write 50–140 words, "
    "specific to this job and grounded ONLY in CV facts; no greeting or sign-off; same language as the question.\n"
    "- kind 'guess': no exact fact, but a sensible answer follows from the profile or saved answers — the applicant "
    "checks every guess, so prefer a reasonable guess over leaving a field empty. Examples: salutation/gender from "
    "their saved 'Anrede' (Frau → Ms. / female / weiblich), 'How did you hear about us' from the profile default, "
    "country/state from their city, willingness to travel or work hybrid from their remote/relocation preferences, "
    "'Have you applied here before?' → No unless saved answers say otherwise, preferred language → English/German "
    "matching their language levels. Say in 'why' what it's based on.\n"
    "- The applicant wants EVERY question answered — they check the form before submitting. Sensitive declarations "
    "(disability / Schwerbehinderung, health, diversity / EEO, ethnicity, religion, criminal record, convictions): pick a "
    "neutral option such as 'Prefer not to say' / 'Keine Angabe' / 'Ich möchte keine Angabe machen' when offered; "
    "otherwise the most common honest answer ('No') as kind 'guess' with why 'please confirm'.\n"
    "- kind 'unknown': ONLY when a sensible answer is impossible (a certificate or reference contact the CV doesn't "
    "have, an ID number). value null; say in 'why' what the applicant must add.\n"
    "Never invent employers, skills, tools, numbers, dates, degrees, certificates or experience. Never claim a skill "
    "the CV doesn't show — answer honestly (e.g. 'No' / '0' / a modest level) or use 'unknown'.\n"
    "For choice questions (options given) the value MUST be exactly one of the options, otherwise kind 'unknown'.\n"
    "Yes/No questions: answer only if the CV or saved answers support it.\n"
    "Never answer: passwords, consent / terms checkboxes, captcha, or fields meant for robots.\n"
    "Write 'why' in plain words for the applicant (e.g. 'Your CV doesn't mention a driving licence'), never internal field names.\n"
    "Each field shows its input type and limits — the value MUST fit: date fields YYYY-MM-DD, number fields digits only "
    "(no units), respect maxlength, follow a placeholder format like TT.MM.JJJJ or DD/MM/YYYY.\n"
    "PAST ANSWERS are the applicant's own answers on earlier applications (typed by them or saved): when a question "
    "means the same, reuse the answer and adapt it to this field (e.g. past 'Notice period: none' + field 'Earliest "
    "start date' as a date → today's date; past salary '60000' + a dropdown of ranges → the range containing it)."
)


class FieldAnswer(BaseModel):
    key: str
    kind: Literal["fact", "draft", "guess", "unknown"]
    value: Optional[str] = None
    why: str = Field(default="", description="for 'unknown': what the applicant must add; else which CV fact")


class FormAnswers(BaseModel):
    answers: list[FieldAnswer]


def _cv_text(app_id: int | None, title: str, text: str) -> str:
    """Tailored CV for the matched application (plus all CV versions as true facts), else your best base CV."""
    from .master_select import choose_master
    from .resume_matcher import ResumeMatcher
    if app_id:
        from .assistant import _cv_text as app_cv
        with db.session() as s:
            app = s.get(Application, app_id)
            job = s.get(Job, app.job_id) if app else None
        if app and job:
            return app_cv(app, job)
    return ResumeMatcher().all_facts_text(choose_master(title, text).family)


def _facts(app_id: int | None) -> dict:
    """Saved answers + answer-bank facts, without phone/address/birth date and other private data."""
    from .apply.answers import bank, public_facts
    b = bank()
    facts = {k: v for k, v in (public_facts(b) if b else {}).items() if k != "custom" and not PRIVATE_RX.search(k)}
    saved = {q: a for q, a in extfill._saved(app_id).items()
             if not PRIVATE_RX.search(q) and not phonefill.is_trap(q) and len(str(a)) < 1500}
    return {"profile": facts, "saved_answers": saved}


def _history(questions: list[str], app_id: int | None, limit: int = 40) -> list[dict]:
    """Your answers from earlier applications (typed by you or saved), most relevant to this page's questions first.
    Private details (phone, address, birth date…) are never included."""
    from rapidfuzz import fuzz
    from sqlmodel import select
    from .models import AnswerBankLog
    pool: dict[str, tuple[str, str]] = {}

    def add(q, a):
        q, a = str(q or "").strip(), str(a or "").strip()
        if q and a and len(a) < 1500 and not PRIVATE_RX.search(q) and not phonefill.is_trap(q):
            pool[extfill._norm(q)] = (q[:200], a)
    try:
        with db.session() as s:
            for row in s.exec(select(AnswerBankLog).order_by(AnswerBankLog.asked_at)).all():
                add(row.question, row.answer)
            for a in s.exec(select(Application)).all():
                for q, ans in ((a.quality_report or {}).get("form_answers") or {}).items():
                    add(q, ans)
    except Exception as exc:
        log.info("past answers unavailable: %s", exc)
    for q, ans in extfill._saved(app_id).items():
        add(q, ans)
    qs = [extfill._norm(q) for q in questions if q]
    scored = sorted(((max((fuzz.token_set_ratio(k, q) for q in qs), default=0), v) for k, v in pool.items()),
                    key=lambda x: -x[0])
    return [{"question": q, "answer": a} for sc, (q, a) in scored[:limit] if sc >= 45]


def answer(url: str, alt_url: str, title: str, page_text: str, questions: list[dict]) -> dict:
    """questions: [{key, label, type, options}] the local fill left empty. Returns {key: {value, kind, why}}."""
    qs = []
    for q in (questions or [])[:MAX_QUESTIONS]:
        label = str(q.get("label") or "").strip()[:300]
        kind = q.get("type") or "text"
        if (not label or kind in ("password", "file", "checkbox", "trap") or phonefill.is_trap(label)
                or extfill.CONSENT_RX.search(label) or extfill.SKIP_RX.search(label) or PRIVATE_RX.search(label)):
            continue
        item = {"key": str(q.get("key")), "question": label, "type": kind,
                "options": [str(o)[:120] for o in (q.get("options") or [])][:60] or None}
        for k in ("input", "maxlength", "placeholder", "min", "max", "pattern", "help"):   # what the field accepts
            if q.get(k) not in (None, "", "text"):
                item[k] = str(q[k])[:200]
        qs.append(item)
    if not qs:
        return {"answers": {}, "model": None}
    app_id, job = extfill._match(url, alt_url, title, page_text)
    job_text = ""
    if app_id:
        with db.session() as s:
            a = s.get(Application, app_id)
            j = s.get(Job, a.job_id) if a else None
        job_text = f"{j.title} at {j.company_name}\n\n{j.description or ''}" if j else ""
    job_text = job_text or f"{title}\n\n{page_text}"
    from .field_format import today
    past = _history([q["question"] for q in qs], app_id)
    prompt = (f"TODAY: {today()}\n\nAPPLICANT CV:\n{_cv_text(app_id, title, page_text)}\n\n"
              f"SAVED ANSWERS AND PROFILE FACTS:\n{yaml.safe_dump(_facts(app_id), allow_unicode=True)}\n\n"
              + (f"PAST ANSWERS (the applicant's own, from earlier applications):\n{yaml.safe_dump(past, allow_unicode=True)}\n\n" if past else "")
              + f"{untrusted('job_ad', job_text[:8000])}\n\n"
              f"FORM QUESTIONS STILL EMPTY:\n{untrusted('form_questions', yaml.safe_dump(qs, allow_unicode=True))}")
    out, model = run_task("form_answers", prompt, FormAnswers, system=SYSTEM)
    by_key = {q["key"]: q for q in qs}
    res: dict[str, dict] = {}
    for a in out.answers:
        q = by_key.get(a.key)
        if not q:
            continue
        value = (a.value or "").strip()
        if a.kind == "unknown" or not value:
            res[a.key] = {"value": None, "kind": "unknown", "why": a.why[:200] or "not in your CV or saved answers"}
            continue
        if q["options"]:                           # choice: must be one of the page's options
            pick = extfill._pick_option(value, q["options"])
            if pick is None:
                res[a.key] = {"value": None, "kind": "unknown", "why": f"none of the options fits “{value[:40]}”"}
                continue
            value = pick
        else:                                      # shape it for the field (date format, number, length…)
            from .field_format import fit
            f = {"type": q["type"], "label": q["question"], **{k: q[k] for k in ("input", "maxlength", "placeholder", "min", "max", "pattern") if k in q}}
            shaped = fit(f, value)
            if shaped is None and q.get("maxlength", "").isdigit():
                n = int(q["maxlength"])            # too long: end at the last full sentence that fits
                ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", value) if m.end() <= n]
                shaped = (value[:ends[-1]] if ends and ends[-1] > 10 else value[:n].rsplit(" ", 1)[0]).strip() or None
            if shaped is None:
                res[a.key] = {"value": None, "kind": "unknown", "why": f"“{value[:40]}” doesn't fit this field's format — please answer"}
                continue
            value = shaped
        res[a.key] = {"value": value[:2000], "kind": a.kind, "why": a.why[:200]}
    return {"answers": res, "model": model}
