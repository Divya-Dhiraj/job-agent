"""Stage 2 hard filters — local rules only, no LLM (config/rules.yaml).

Two passes:
  prefilter(job)   title / location / freshness / blacklist / agency — before fetching full JDs
  language_filter  JD language + required German level — after the JD is available
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from . import config
from .ats_detect import normalise_company
from .master_select import GENERIC, _role_keywords, normalise_title
from .sources.util import looks_german

CEFR = ["A1", "A2", "B1", "B2", "C1", "C2", "native"]


@dataclass
class Verdict:
    keep: bool
    reason: str = ""


# ---------------------------------------------------------------- title

@lru_cache
def _exclude_patterns() -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in config.rules()["title"]["exclude"]]


def title_matches_role(title: str) -> bool:
    t = normalise_title(title)
    if any(re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", t) for kw, _ in _role_keywords()):
        return True
    # broader: generic AI / analytics words, or "engineer/developer" with a data/AI/software hint
    if any(re.search(p, t) for p in GENERIC["ai"] + GENERIC["analyst"]):
        return True
    return bool(re.search(r"developer|entwickler|engineer|ingenieur", t) and
                re.search(r"software|python|data|daten|backend|full ?stack|\.net|c#|java|cloud|platform|ml|ai|ki", t))


def title_excluded(title: str) -> str | None:
    t = title.lower()
    for p in _exclude_patterns():
        if p.search(t):
            return p.pattern
    return None


# ---------------------------------------------------------------- location / freshness / company

def location_ok(location: str | None, remote_type: str | None) -> bool:
    loc_rules = config.rules()["location"]
    cities = [c.lower() for c in loc_rules.get("cities") or []]
    if location and looks_german(location):
        if not cities:
            return True
        return any(c in location.lower() for c in cities) or (remote_type in ("remote", "hybrid") and loc_rules.get("allow_remote"))
    # remote roles open to Germany / EU / Europe
    if remote_type == "remote" and loc_rules.get("allow_remote"):
        return not location or bool(re.search(r"europe|emea|\beu\b|germany|deutschland|dach|anywhere|worldwide", location, re.I))
    return False


def fresh_enough(posted_at: datetime | None, first_seen: datetime | None = None) -> bool:
    hours = config.rules()["freshness"].get("max_posted_age_hours")
    if not hours:
        return True   # any age
    ref = posted_at or first_seen
    if ref is None:
        return True
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - ref <= timedelta(hours=hours)


def is_agency(company: str) -> bool:
    c = company.lower()
    return any(k in c for k in config.rules()["agencies"]["keywords"])


def blacklisted(company: str) -> bool:
    norm = normalise_company(company)
    return norm in {normalise_company(b) for b in config.rules().get("blacklist") or []}


def prefilter(title: str, company: str, location: str | None, remote_type: str | None,
              posted_at: datetime | None, first_seen: datetime | None = None,
              company_blacklisted: bool = False, company_is_agency: bool = False) -> Verdict:
    if (p := title_excluded(title)):
        return Verdict(False, f"title excluded ({p})")
    if not title_matches_role(title):
        return Verdict(False, "title not a target role")
    if not location_ok(location, remote_type):
        return Verdict(False, f"location ({location or 'unknown'})")
    if not fresh_enough(posted_at, first_seen):
        return Verdict(False, "older than freshness window")
    if company_blacklisted or blacklisted(company):
        return Verdict(False, "blacklisted company")
    if config.rules()["agencies"]["skip"] and (company_is_agency or is_agency(company)):
        return Verdict(False, "recruitment agency")
    return Verdict(True)


# ---------------------------------------------------------------- language

@lru_cache
def _detector():
    from lingua import Language, LanguageDetectorBuilder
    return LanguageDetectorBuilder.from_languages(Language.ENGLISH, Language.GERMAN).build()


def detect_language(text: str) -> str | None:
    if not text or len(text) < 40:
        return None
    lang = _detector().detect_language_of(text[:3000])
    return {"ENGLISH": "en", "GERMAN": "de"}.get(lang.name) if lang else None


# Phrases that mean "German at B2 or better is required" (DE + EN JDs).
GERMAN_REQUIRED = [
    (r"(verhandlungssicher\w*|fließend\w*|flie(ss|ß)end\w*|exzellent\w*|hervorragend\w*|sehr gut\w*|ausgezeichnet\w*)\s+(\w+\s+){0,3}deutsch", "C1"),
    (r"deutsch\w*\s*(\w+\s+){0,3}(verhandlungssicher|fließend|flie(ss|ß)end|in wort und schrift|muttersprach)", "C1"),
    (r"(sehr gute|gute|exzellente|fundierte)\s+deutschkenntnisse", "B2"),
    (r"deutsch\s*\(?\s*(auf\s+)?(niveau\s+)?(c1|c2|b2)\b", "B2"),
    (r"(fluent|fluency|proficient|proficiency|excellent|business[- ]fluent|very good|strong|native)\s+(\w+\s+){0,3}german", "C1"),
    (r"german\s*(\w+\s+){0,3}(fluent|fluency|c1|c2|b2|native|mother tongue|business level|professional level|is a must|required|mandatory)", "C1"),
]
GERMAN_OPTIONAL = re.compile(
    r"(german|deutsch\w*)\s*(\w+\s+){0,4}(is a plus|nice to have|von vorteil|wünschenswert|optional|is an advantage|helpful|a bonus|not required|nicht erforderlich)|"
    r"(no|not required)\s+german|without german|kein\w* deutsch", re.I)
ENGLISH_WORKPLACE = re.compile(
    r"(working language|arbeitssprache|unternehmenssprache|company language)\s*(is|ist)?\s*(englisch|english)|"
    r"(english|englisch)\s*(\w+\s+){0,3}(sufficient|ausreichend|working language|arbeitssprache)|international (team|environment)",
    re.I)


def required_german_level(text: str) -> str | None:
    """Best local guess of the German level the JD demands (None = no requirement found)."""
    if not text:
        return None
    t = text.lower()
    optional = bool(GERMAN_OPTIONAL.search(t))
    for pattern, level in GERMAN_REQUIRED:
        if re.search(pattern, t):
            return None if optional and level == "B2" else level
    return None


def level_at_least(a: str | None, b: str) -> bool:
    if not a or a not in CEFR:
        return False
    return CEFR.index(a) >= CEFR.index(b)


def language_filter(text: str | None, language: str | None, extracted_level: str | None = None) -> Verdict:
    lang_rules = config.rules()["language"]
    threshold = lang_rules.get("reject_if_german_required_at_least")
    user_level = lang_rules["german_level"]
    if not threshold or str(threshold).lower() == "none":
        return Verdict(True)  # you chose to see every job, whatever German it asks for
    if level_at_least(user_level, threshold):
        return Verdict(True)  # user is good enough for anything
    level = extracted_level if extracted_level not in (None, "none") else required_german_level(text or "")
    if level_at_least(level, threshold):
        return Verdict(False, f"needs German {level}")
    if language == "de" and not (ENGLISH_WORKPLACE.search(text or "") or GERMAN_OPTIONAL.search(text or "")):
        return Verdict(False, "JD in German without an English-friendly signal")
    return Verdict(True)
