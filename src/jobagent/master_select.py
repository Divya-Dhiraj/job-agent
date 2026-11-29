"""Choose which Resume Matcher base CV (analyst / developer / ai) to tailor for a job.

Local rules only (no LLM): longest role keyword from config/search_terms.yaml found in
the job title wins; then generic title words; then JD keyword counts; then the default.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from . import config

FAMILIES: tuple[str, ...] = ("analyst", "ai", "developer")
FAMILY_LABELS: dict[str, str] = {
    "analyst": "📊 Analyst",
    "ai": "🤖 AI & ML",
    "developer": "💻 Developer",
}

GENERIC = {
    "ai": [r"\bai\b", r"\bki\b", r"\bml\b", r"\bllm", r"machine learning", r"künstliche intelligenz",
           r"deep learning", r"computer vision", r"\bnlp\b", r"genai", r"data scien"],
    "analyst": [r"analyst", r"analytics", r"\bbi\b", r"business intelligence", r"reporting",
                r"controlling", r"power bi",
                r"\bsap\b.{0,25}\b(bw|bi|analytics|datasphere|hana|data)\b", r"\b(bw|datasphere)\b.{0,25}\bsap\b"],
    "developer": [r"developer", r"entwickler", r"engineer", r"programm", r"backend", r"full[- ]?stack",
                  r"software"],
}
JD_HINTS = {
    "ai": ["pytorch", "tensorflow", "llm", "langchain", "rag", "machine learning", "deep learning", "mlops", "hugging face"],
    "analyst": ["power bi", "tableau", "dashboard", "kpi", "reporting", "stakeholder", "excel", "sql"],
    "developer": ["c#", ".net", "java", "typescript", "react", "rest api", "microservice", "docker", "kubernetes", "unit test"],
}


@dataclass
class Choice:
    family: str
    resume_id: str
    reason: str


def normalise_title(title: str) -> str:
    t = title.lower()
    t = re.sub(r"\((?:[mwfdix]\s*/\s*)+[mwfdix]\)|\b[mwd]/[mwd]/[mwd]\b|\(all genders?\)|\(gn\)", " ", t)
    t = t.replace("-", " ").replace("_", " ")
    return re.sub(r"\s+", " ", t).strip()


def _role_keywords() -> list[tuple[str, str]]:
    """(keyword, family) pairs, longest first."""
    pairs = []
    for role in config.search_terms()["roles"].values():
        for kw in role.get("en", []) + role.get("de", []):
            pairs.append((normalise_title(kw), role["master"]))
    return sorted(pairs, key=lambda p: -len(p[0]))


def title_family(title: str) -> str | None:
    """The CV family the job title itself clearly points to (analyst / developer / ai), or None if unclear."""
    t = normalise_title(title)
    for kw, family in _role_keywords():
        if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", t):
            if family == "developer" and any(re.search(p, t) for p in GENERIC["ai"]):
                return "ai"
            return family
    for family in ("ai", "analyst", "developer"):
        if any(re.search(pat, t) for pat in GENERIC[family]):
            return family
    return None


def choose_master(title: str, description: str | None = None) -> Choice:
    rm = config.load("resume_matcher")
    masters, default = rm["masters"], rm.get("default_master", "analyst")
    t = normalise_title(title)

    def pick(family: str, reason: str) -> Choice:
        return Choice(family, (masters.get(family) or {}).get("resume_id", ""), reason)   # "" = this profile has none yet

    for kw, family in _role_keywords():
        if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", t):
            # "AI Software Engineer", "Python Developer (LLM)" -> AI CV, not the developer CV
            if family == "developer" and any(re.search(p, t) for p in GENERIC["ai"]):
                return pick("ai", f"title matches '{kw}' plus an AI term")
            return pick(family, f"title matches '{kw}'")
    for family in ("ai", "analyst", "developer"):  # order = priority on ties
        for pat in GENERIC[family]:
            if re.search(pat, t):
                return pick(family, f"title word /{pat}/")
    if description:
        d = description.lower()
        counts = {f: sum(d.count(k) for k in kws) for f, kws in JD_HINTS.items()}
        best = max(counts, key=counts.get)
        if counts[best] > 0:
            names = {"ai": "AI/ML", "analyst": "analyst", "developer": "developer", "sap": "SAP"}
            seen = ", ".join(f"{names.get(f, f)} {n}×" for f, n in sorted(counts.items(), key=lambda x: -x[1]) if n)
            return pick(best, f"the ad is mostly {names.get(best, best)} work (key words: {seen})")
    return pick(default, "no match; default master")


# SAP jobs get the SAP master CV (a CV choice, not a job area: they stay in the Analyst window)
SAP_TITLE = re.compile(r"\bsap\b|s\s?/\s?4\s?hana|\bs4hana\b|\babap\b|bw\s?/\s?4\s?hana|\bfi\s?/\s?co\b|successfactors|\bsap[- ]", re.I)
SAP_TERMS = re.compile(r"\bSAP\b|S/4\s?HANA|\bABAP\b|BW/4HANA|\bFI/CO\b|\bCO-PA\b|\bSAP (?:FI|CO|BW|MM|SD|PP|HCM|BTP)\b", re.I)


def is_sap_job(title: str, description: str | None = None) -> str | None:
    """Why this is an SAP job (or None): SAP in the title, or an ad that is mainly about SAP."""
    if SAP_TITLE.search(title or ""):
        return "SAP in the job title"
    n = len(SAP_TERMS.findall(description or ""))
    return f"the ad mentions SAP {n}×" if n >= 6 else None


def cv_for(title: str, description: str | None = None) -> Choice:
    """The master CV to tailor from: the SAP master for SAP jobs (when you have one), else the job area's master."""
    masters = config.load("resume_matcher")["masters"]
    if "sap" in masters:
        why = is_sap_job(title, description)
        if why:
            return Choice("sap", masters["sap"]["resume_id"], why)
    return choose_master(title, description)


def classify_rm_master(title: str | None, filename: str | None) -> str | None:
    """Classify a Resume Matcher Master CV record into 'analyst' | 'ai' | 'developer' | 'sap'."""
    combined = normalise_title(f"{title or ''} {filename or ''}")
    if not combined:
        return None
    if re.search(r"\bsap\b", combined):
        return "sap"
    if re.search(r"\b(ai|ml|ki|llm|genai|machine learning|data scien)\b", combined):
        return "ai"
    if re.search(r"\b(sde|developer|software|backend|full stack|devops|data engineer)\b", combined):
        return "developer"
    if re.search(r"\b(analyst|analytics|bi|business intelligence|reporting)\b", combined):
        return "analyst"
    return None


def normalise_roles(roles: Iterable[str] | str | None) -> list[str]:
    """Return canonical ordered subset of FAMILIES (analyst, ai, developer)."""
    if roles is None:
        return list(FAMILIES)
    if isinstance(roles, str):
        parts = [p.strip().lower() for p in roles.split(",") if p.strip()]
    else:
        parts = [str(p).strip().lower() for p in roles if str(p).strip()]
    if not parts or "all" in parts:
        return list(FAMILIES)
    valid = [f for f in FAMILIES if f in parts]
    return valid or ["analyst"]


def board_queries_for(roles: Iterable[str] | None = None) -> list[str]:
    """Return job-board search queries filtered to the selected role families."""
    st = config.search_terms()
    by_fam = st.get("board_queries_by_family") or {}
    chosen = normalise_roles(roles)
    if set(chosen) == set(FAMILIES) and not by_fam:
        return list(st.get("board_queries") or [])
    if by_fam:
        out: list[str] = []
        for fam in chosen:
            for q in by_fam.get(fam) or []:
                if q not in out:
                    out.append(q)
        if out:
            return out
    return list(st.get("board_queries") or [])
