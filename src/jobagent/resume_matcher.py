"""Client for the user's Resume Matcher fork, which does all CV + cover-letter tailoring.

This phase: health, read the three base CVs live. Phase 5 adds job upload + tailoring.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import logging
import threading
import time

import httpx

from . import config

log = logging.getLogger(__name__)


@dataclass
class BaseCV:
    family: str           # analyst / developer / ai
    resume_id: str
    title: str | None
    data: dict[str, Any]  # Resume Matcher's processed_resume JSON

    def as_text(self) -> str:
        """Plain-text CV for scoring prompts. Contact details are left out on purpose."""
        d = self.data
        lines: list[str] = []
        if d.get("summary"):
            lines += ["SUMMARY", d["summary"], ""]
        lines.append("EXPERIENCE")
        for e in d.get("workExperience") or []:
            lines.append(f"- {e.get('title')} — {e.get('company')} ({e.get('years')})")
            lines += [f"    • {b}" for b in e.get("description") or []]
        lines += ["", "EDUCATION"]
        for e in d.get("education") or []:
            lines.append(f"- {e.get('degree')}, {e.get('institution')} ({e.get('years')}) {e.get('description') or ''}".rstrip())
        for p in d.get("personalProjects") or []:
            lines.append(f"- PROJECT {p.get('name', '').strip()} ({p.get('years')})")
            lines += [f"    • {b}" for b in p.get("description") or []]
        for sec in (d.get("customSections") or {}).values():
            for it in sec.get("items") or []:
                lines.append(f"- {it.get('title')} ({it.get('years') or ''})")
                lines += [f"    • {b}" for b in it.get("description") or []]
            for b in sec.get("blocks") or []:
                lines.append(f"- {b.get('label')}: {'; '.join(b.get('items') or [])}")
            if sec.get("text"):                      # e.g. a "Languages" text section
                lines.append(f"- {sec['text']}")
            for x in sec.get("strings") or []:
                lines.append(f"- {x}")
        add = d.get("additional") or {}
        if add.get("technicalSkills"):
            lines += ["", "SKILLS"] + [f"- {s}" for s in add["technicalSkills"]]
        if add.get("languages"):
            lines += ["", "LANGUAGES: " + ", ".join(add["languages"])]
        return "\n".join(lines)


def settings() -> dict[str, Any]:
    return config.load("resume_matcher")


def _slots() -> int:
    try:
        return max(1, int(config.rules()["caps"].get("tailor_parallel", 2)))
    except Exception:
        return 1


# CVs Resume Matcher makes side by side (it answers 409 when its slots are full — then we wait and retry)
_GENERATE = threading.BoundedSemaphore(_slots())
BUSY_WAIT_S = 15 * 60          # how long to wait for a busy Resume Matcher (another tab, the dashboard, another run)


class ResumeMatcher:
    def __init__(self, base_url: str | None = None, transport: httpx.BaseTransport | None = None):
        s = settings()
        self.http = httpx.Client(base_url=base_url or s["base_url"], timeout=s.get("timeout_s", 600),
                                 transport=transport)
        self._live_masters: dict[str, str] | None = None

    def _discover_live_masters(self) -> dict[str, str]:
        """Dynamically resolve Master CV IDs from Resume Matcher's live Master CV Templates pool."""
        if self._live_masters is not None:
            return self._live_masters
        found: dict[str, str] = {}
        try:
            from .master_select import classify_rm_master
            r = self.http.get("/api/v1/resumes/list", params={"include_master": "true"}, timeout=5)
            if r.status_code == 200:
                items = [x for x in (r.json().get("data") or []) if x.get("is_master") and x.get("processing_status") == "ready"]
                items.sort(key=lambda x: x.get("updated_at") or x.get("created_at") or "", reverse=True)
                for item in items:
                    fam = classify_rm_master(item.get("title"), item.get("filename"))
                    if fam and fam not in found and item.get("resume_id"):
                        found[fam] = item["resume_id"]
        except Exception:
            pass
        self._live_masters = found
        return found

    def resolve_master_id(self, family: str) -> str:
        masters = settings().get("masters") or {}
        live = self._discover_live_masters()        # master CV templates in Resume Matcher itself count too
        if family in live and family not in masters:
            return live[family]
        if family not in masters:
            from . import config
            who = f" for {config.PROFILE_NAME}" if config.PROFILE_NAME else ""
            raise RuntimeError(f"No {family} master CV{who} yet — upload it in this profile's Resume Matcher, then add "
                               f"it under masters: in {config.config_path('resume_matcher')}")
        live = self._discover_live_masters()
        return live.get(family) or masters[family]["resume_id"]

    def health(self) -> bool:
        r = self.http.get("/api/v1/health", timeout=5)
        r.raise_for_status()
        return r.json().get("status") == "healthy"

    def get_resume(self, resume_id: str) -> dict[str, Any]:
        r = self.http.get("/api/v1/resumes", params={"resume_id": resume_id})
        r.raise_for_status()
        return r.json()["data"]

    def all_facts_text(self, primary: str) -> str:
        """The chosen base CV plus the other versions: every fact in any of the user's CVs is true."""
        parts = [self.base_cv(primary).as_text()]
        for fam in settings()["masters"]:
            if fam != primary:
                parts.append(f"\n\n=== OTHER TRUE FACTS — the candidate's {fam} CV version ===\n" + self.base_cv(fam).as_text())
        return "".join(parts)

    def base_cv(self, family: str) -> BaseCV:
        rid = self.resolve_master_id(family)
        try:
            data = self.get_resume(rid)
        except Exception:
            fallback_rid = settings()["masters"][family]["resume_id"]
            if fallback_rid == rid:
                raise
            rid = fallback_rid
            data = self.get_resume(rid)
        if not data.get("processed_resume"):
            raise RuntimeError(f"{family} master {rid} has no processed resume in Resume Matcher")
        return BaseCV(family=family, resume_id=rid, title=data.get("title"), data=data["processed_resume"])

    # ---- tailoring (Phase 5): same flow the dashboard uses

    def upload_job(self, jd_text: str, master_id: str) -> str:
        r = self.http.post("/api/v1/jobs/upload", json={"job_descriptions": [jd_text], "resume_id": master_id})
        r.raise_for_status()
        return r.json()["job_id"][0]

    def preview(self, master_id: str, job_id: str, language: str = "en", prompt_id: str | None = None,
                extrapolation: str | None = None) -> TailorDraft:
        cfg = settings()
        body = {
            "resume_id": master_id, "job_id": job_id, "output_language": language,
            "prompt_id": prompt_id or cfg.get("tailor_prompt", "full"),
            "include_cover_letter": True, "include_review": True,
            "extrapolation_mode": extrapolation or cfg.get("tailor_extrapolation", "aggressive"),
        }
        deadline = time.monotonic() + BUSY_WAIT_S
        with _GENERATE:                        # at most `tailor_parallel` at a time from this program
            while True:
                r = self.http.post("/api/v1/resumes/improve/preview", json=body)
                if r.status_code != 409 or time.monotonic() > deadline:
                    break
                log.info("Resume Matcher is busy with another CV — waiting")   # e.g. you're using its dashboard
                time.sleep(15)
        r.raise_for_status()
        return TailorDraft(master_id, job_id, r.json()["data"])

    def confirm(self, draft: TailorDraft, company: str, role: str) -> str:
        r = self.http.post("/api/v1/resumes/improve/confirm", json={
            "resume_id": draft.master_id, "job_id": draft.job_id, "improved_data": draft.resume,
            "improvements": draft.data.get("improvements") or [], "cover_letter": draft.cover_letter or None,
            "review": draft.review or None, "company": company, "role": role, "status": "saved",
        })
        r.raise_for_status()
        return r.json()["data"]["resume_id"]

    def cv_pdf(self, resume_id: str, fmt: dict | None = None, lang: str | None = None) -> bytes:
        """The CV as PDF in your 📄 CV format (Settings), or `fmt` for a preview."""
        from .cv_format import params
        p = params(fmt)
        if lang in ("en", "de"):
            p["lang"] = lang
        r = self.http.get(f"/api/v1/resumes/{resume_id}/pdf", params=p)
        r.raise_for_status()
        return r.content

    def letter_pdf(self, resume_id: str, lang: str | None = None) -> bytes | None:
        from .cv_format import load
        p: dict[str, Any] = {"pageSize": load()["pageSize"]}
        if lang in ("en", "de"):
            p["lang"] = lang
        r = self.http.get(f"/api/v1/resumes/{resume_id}/cover-letter/pdf", params=p)
        return r.content if r.status_code == 200 else None

    def dashboard_link(self, resume_id: str, tab: str | None = None) -> str:
        base = settings()["dashboard_url"].rstrip("/")
        suffix = f"&tab={tab}" if tab else ""
        return f"{base}/builder?id={resume_id}{suffix}"

    def ai_edit_cv(self, resume_id: str, instruction: str) -> dict[str, Any]:
        """Apply a natural-language instruction to ONLY the resume in Resume Matcher and persist it."""
        r = self.http.post(f"/api/v1/resumes/{resume_id}/ai-edit-resume", json={"instruction": instruction})
        r.raise_for_status()
        return r.json().get("resume_data") or {}

    def ai_edit_letter(self, resume_id: str, instruction: str) -> str:
        """Apply a natural-language instruction to ONLY the cover letter in Resume Matcher and persist it."""
        r = self.http.post(f"/api/v1/resumes/{resume_id}/ai-edit-cover-letter", json={"instruction": instruction})
        r.raise_for_status()
        return r.json().get("content") or ""


class TailorDraft:
    """Result of /resumes/improve/preview — not yet saved in Resume Matcher."""

    def __init__(self, master_id: str, job_id: str, data: dict[str, Any]):
        self.master_id, self.job_id, self.data = master_id, job_id, data

    @property
    def resume(self) -> dict[str, Any]:
        return self.data.get("resume_preview") or {}

    @property
    def cover_letter(self) -> str:
        return self.data.get("cover_letter") or ""

    @property
    def review(self) -> dict[str, Any]:
        return self.data.get("review") or {}

    def cv_text(self) -> str:
        return BaseCV("tailored", "", None, self.resume).as_text()
