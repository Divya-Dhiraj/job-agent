"""🧠 Read a job ad from any page when the usual ways fail (no schema.org data, no known site layout).

One cheap AI call (Gemini flash-lite first) gets the title, company and location — and only the ad's FIRST and LAST
words: the description itself is cut from the page text by local code, so it is always the company's own words,
never something the AI wrote. Cached per page text. The page is untrusted data.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from .llm.prompts import untrusted
from .llm.router import run_task

MAX_CHARS = 15000

SYSTEM = (
    "You look at the visible text of one web page and say whether it contains ONE specific job advertisement. If it "
    "does, give the job title exactly as written, the hiring company (the employer, not a job board or recruiting "
    "software), the location, the ad's language (de / en / other), and copy VERBATIM the first 8–12 words where the "
    "job description starts (usually the company intro or 'Your tasks') and the last 8–12 words where it ends (before "
    "application instructions, footers, cookie notes, other job lists). A list of many jobs, a search page, an "
    "application form without the ad, or a general careers page is NOT a job ad."
)


class PageJob(BaseModel):
    is_job_ad: bool
    title: Optional[str] = None
    company: Optional[str] = None
    location: Optional[str] = None
    language: Optional[str] = None
    first_words: Optional[str] = Field(default=None, description="verbatim: where the job description starts")
    last_words: Optional[str] = Field(default=None, description="verbatim: where the job description ends")
    confidence: Literal["high", "medium", "low"] = "medium"


def _find(text: str, words: str, after: int = 0) -> int:
    """Where `words` (verbatim from the AI) start in text — exact, then case/space-insensitive, then fuzzy."""
    if not words:
        return -1
    i = text.find(words, after)
    if i >= 0:
        return i
    low = text.lower()
    w = re.sub(r"\s+", " ", words.lower()).strip()
    i = low.find(w, after)
    if i >= 0:
        return i
    first = " ".join(w.split()[:4])                 # the first few words are usually enough
    i = low.find(first, after) if len(first) > 12 else -1
    if i >= 0:
        return i
    best, pos = 0, -1                                # fuzzy: sentence starts only (cheap)
    for m in re.finditer(r"(?:^|[.!?:\n]\s*)(\S)", text[after:]):
        k = after + m.start(1)
        sc = fuzz.ratio(w, low[k:k + len(w)])
        if sc > best:
            best, pos = sc, k
    return pos if best >= 85 else -1


def cut(text: str, first: str | None, last: str | None) -> str:
    a = _find(text, first or "")
    if a < 0:
        return ""
    b = _find(text, last or "", a)
    end = (b + len(last)) if b >= 0 and last else min(len(text), a + 12000)
    return text[a:end].strip()


def read(url: str, doc_title: str, text: str, site_name: str = "", h1: str = "") -> dict:
    text = re.sub(r"[ \t]+", " ", (text or "")).strip()[:MAX_CHARS]
    if len(text) < 200:
        return {"is_job_ad": False, "message": "This page has almost no text."}
    prompt = (f"PAGE ADDRESS: {(url or '')[:300]}\nPAGE TITLE: {(doc_title or '')[:200]}\n"
              f"SITE NAME: {(site_name or '')[:80]}\nMAIN HEADING: {(h1 or '')[:200]}\n\n" + untrusted("page_text", text))
    try:
        out, model = run_task("page_read", prompt, PageJob, system=SYSTEM, cache=True)
    except Exception as exc:
        return {"is_job_ad": False, "message": f"Couldn't read it with AI right now ({str(exc)[:80]})."}
    if not out.is_job_ad:
        return {"is_job_ad": False, "model": model, "message": "No single job ad on this page."}
    ad = cut(text, out.first_words, out.last_words)
    return {"is_job_ad": True, "model": model, "confidence": out.confidence,
            "title": (out.title or "").strip()[:150], "company": (out.company or "").strip()[:100],
            "location": (out.location or "").strip()[:80], "language": out.language,
            "text": ad if len(ad) >= 300 else "", "first_words": out.first_words or "", "last_words": out.last_words or ""}
