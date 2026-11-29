"""Start date in cover letters = your real availability (answer bank), not the date the job ad mentions.

Resume Matcher's letter writer copies dates from the ad ("Ein Arbeitsbeginn zum 01.04.2027 lässt sich optimal
vereinbaren"). Local, no AI: find the sentence about when you can start and rewrite it from `earliest_start`
(+ the ad's date when there is one: "available immediately, so a start on 01.04.2027 is no problem").
A sentence that already says you're available immediately is left alone; a letter without one gets nothing added.
"""
from __future__ import annotations

import re

_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ])")
# clearly about the start date …
_START = re.compile(
    r"arbeitsbeginn|eintritt|starttermin|dienstbeginn|beginn\w* (zum|ab|am)|frühestens|kündigungsfrist|start date|"
    r"start(ing)? (on|from|in|at)|available (from|to start|starting|as of)|notice period|"
    r"join (you |your team )?(on|from|in)|can start|could start", re.I)
# … or only with a date in the same sentence ("Für Rückfragen stehe ich gern zur Verfügung" is not about the start)
_WEAK = re.compile(r"zur verfügung|verfügbar|available|availability", re.I)
_DATE = re.compile(r"\b(\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}|\d{1,2}\.\s?(januar|februar|märz|april|mai|juni|juli|august|"
                   r"september|oktober|november|dezember)\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}(st|nd|rd|th)?\s+(january|"
                   r"february|march|april|may|june|july|august|september|october|november|december)\s+\d{4}|"
                   r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2},?\s+\d{4})\b", re.I)
_IMMEDIATE = re.compile(r"\b(sofort|immediately|ab sofort|asap|as soon as possible|right away|kurzfristig)\b", re.I)


def _immediate(earliest: str) -> bool:
    return bool(_IMMEDIATE.search(earliest or "")) or (earliest or "").strip().lower() in ("", "now", "immediate")


def sentence(language: str, earliest: str, ad_date: str | None) -> str:
    de = language == "de"
    if _immediate(earliest):
        if de:
            return f"Ich bin ab sofort verfügbar – ein Arbeitsbeginn zum {ad_date} ist daher problemlos möglich." if ad_date \
                else "Ich bin ab sofort verfügbar."
        return f"I am available immediately, so a start on {ad_date} is no problem." if ad_date \
            else "I am available to start immediately."
    return (f"Mein frühestmöglicher Eintrittstermin ist der {earliest}." if de else f"I can start on {earliest}.")


def fix(letter: str, language: str, earliest: str, ad_text: str = "") -> tuple[str, bool]:
    """(letter, changed). Only the start-date sentence changes; everything else stays exactly as written."""
    if not letter:
        return letter, False
    changed = False
    out_lines = []
    for line in letter.split("\n"):
        parts = _SENT.split(line)
        new_parts = []
        for p in parts:
            about_start = _START.search(p) or (_WEAK.search(p) and _DATE.search(p))
            if about_start and not re.search(r"^(betreff|subject|bewerbung als)\b", p.strip(), re.I):
                if _immediate(earliest) and _IMMEDIATE.search(p):
                    new_parts.append(p)                 # already right
                    continue
                m = _DATE.search(p) or _DATE.search(ad_text or "")
                fixed = sentence(language, earliest, m.group(1) if m else None)
                new_parts.append(fixed)
                changed = changed or fixed != p
            else:
                new_parts.append(p)
        out_lines.append(" ".join(new_parts))
    return "\n".join(out_lines), changed


def earliest_start() -> str:
    try:
        from .apply.answers import bank
        b = bank()
        return (b.earliest_start if b else "") or "immediately"
    except Exception:
        return "immediately"


def fix_application(application_id: int) -> dict:
    """Correct an existing application's letter in Resume Matcher (official PATCH), then refresh the PDF + text."""
    from pathlib import Path
    from . import db
    from .models import Application, Job
    from .resume_matcher import ResumeMatcher
    with db.session() as s:
        app = s.get(Application, application_id)
        job = s.get(Job, app.job_id) if app else None
        qr = dict(app.quality_report or {}) if app else {}
    rid = qr.get("rm_resume_id")
    if not rid or not job:
        return {"changed": False, "reason": "no Resume Matcher letter"}
    rm = ResumeMatcher()
    letter = rm.get_resume(rid).get("cover_letter") or ""
    new, changed = fix(letter, qr.get("language") or "en", earliest_start(), job.description or "")
    if not changed:
        return {"changed": False}
    rm.http.patch(f"/api/v1/resumes/{rid}/cover-letter", json={"content": new}).raise_for_status()
    if app.tailored_cv_path:
        Path(app.tailored_cv_path).with_name("letter.txt").write_text(new, encoding="utf-8")
    if app.letter_path and (pdf := rm.letter_pdf(rid, lang=qr.get("language"))):
        Path(app.letter_path).write_bytes(pdf)
    return {"changed": True}
