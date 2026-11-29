"""Your application history outside this agent: Resume Matcher's tracker + the ~/Desktop/Resume Matcher folders.

Used so a search never prepares a role you already applied to, and (by default) skips companies you applied
to in the last 30 days.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rapidfuzz import fuzz

from . import config
from .ats_detect import normalise_company


@dataclass
class PastApplication:
    company: str
    role: str
    when: datetime | None
    source: str          # "Resume Matcher tracker" / "Desktop folder"


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load() -> list[PastApplication]:
    out: list[PastApplication] = []
    try:
        from .resume_matcher import ResumeMatcher
        r = ResumeMatcher().http.get("/api/v1/applications", timeout=15)
        for items in (r.json().get("columns") or {}).values():
            for a in items:
                if a.get("company"):
                    out.append(PastApplication(a["company"], a.get("role") or "", _parse(a.get("applied_at") or a.get("created_at")),
                                               "Resume Matcher tracker"))
    except Exception:
        pass
    exports = Path(os.path.expanduser(config.load("resume_matcher").get("exports_dir", "~/Desktop/Resume Matcher")))
    if exports.exists():
        for comp in exports.iterdir():
            if not comp.is_dir() or comp.name.startswith(".") or comp.name.lower().startswith("untitled"):
                continue
            roles = [d for d in comp.iterdir() if d.is_dir()] or [comp]
            for role_dir in roles:
                when = datetime.fromtimestamp(role_dir.stat().st_mtime, tz=timezone.utc)
                out.append(PastApplication(comp.name, "" if role_dir == comp else role_dir.name, when, "Desktop folder"))
    return out


def _title(t: str) -> str:
    t = re.sub(r"\((?:[^)]*[mwfdx]/[^)]*)\)|\bm/w/d\b|\bw/m/d\b|\bf/m/d\b|all genders", " ", t.lower())
    return re.sub(r"[^a-z0-9äöü ]+", " ", t).strip()


def match(company: str, title: str, history: list[PastApplication]) -> tuple[str, PastApplication] | None:
    """('role', past) if you already applied to this role; ('company', past) if to this company recently."""
    days = config.rules()["caps"].get("history_skip_company_days", 30)
    recent = datetime.now(timezone.utc) - timedelta(days=days)
    c = normalise_company(company)
    best_company = None
    for p in history:
        pc = normalise_company(p.company)
        if not pc or (pc != c and fuzz.token_set_ratio(pc, c) < 90):
            continue
        if p.role and fuzz.token_sort_ratio(_title(p.role), _title(title)) >= 85:
            return "role", p
        if days and p.when and p.when >= recent:
            best_company = best_company or p
    return ("company", best_company) if best_company else None
