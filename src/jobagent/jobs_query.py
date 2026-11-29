"""One job list for the app and Telegram: time window, best fit / newest, show filter, group by company."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import select

from . import db
from .master_select import FAMILIES, FAMILY_LABELS, choose_master
from .models import Application, Job, Score

PREPARED = ("queued", "awaiting_approval", "approved", "qa_failed", "submitted", "applied", "received", "info_request",
            "interview", "offer", "rejected", "ghosted", "skipped")
SHOW = {
    "good": "Good matches",          # scored tier A/B
    "all": "All kept",               # passed your rules, any score (low scores marked ⚪)
    "prepared": "Prepared",          # tailored / in progress / applied
    "skipped": "Filtered out",       # dropped by your rules, or already applied to
}
SORTS = {"fit": "⭐ Best fit", "newest": "🆕 Newest posted", "found": "🕐 Recently found", "source": "🏢 Portals first"}
ORIGINS = {"all": "All sources", "portal": "🏢 Company portals", "boards": "📰 Job boards", "arbeitsagentur": "Arbeitsagentur",
           "linkedin": "LinkedIn", "indeed": "Indeed", "glassdoor": "Glassdoor", "google": "Google Jobs"}
BOARD_LABELS = {"arbeitsagentur": "Arbeitsagentur", "jobspy_linkedin": "LinkedIn", "jobspy_indeed": "Indeed",
                "jobspy_glassdoor": "Glassdoor", "jobspy_google": "Google Jobs", "gmail_alert": "Job alert email",
                "manual": "Added by you"}


def source_label(source: str) -> tuple[str, str]:
    """(origin, label): origin is 'portal' for the company's own career site, else 'board'."""
    if source in BOARD_LABELS:
        return ("board" if source != "manual" else "manual"), BOARD_LABELS[source]
    return "portal", "Company portal"


def _origin_ok(source: str, origin: str) -> bool:
    kind, _ = source_label(source)
    if origin in ("all", "", None):
        return True
    if origin == "portal":
        return kind == "portal"
    if origin == "boards":
        return kind == "board"
    return source == origin or source == f"jobspy_{origin}"
WINDOWS = {24: "24 h", 48: "2 days", 168: "7 days", 0: "All time"}


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def _job_family(job: Job, sc: Score | None, app: Application | None) -> str:
    if app and isinstance(app.quality_report, dict) and app.quality_report.get("base_cv") in FAMILIES:
        return app.quality_report["base_cv"]
    if sc and sc.reason and sc.reason.startswith("["):
        tag = sc.reason[1:].split(" ", 1)[0]
        if tag in FAMILIES:
            return tag
    return choose_master(job.title or "", job.description).family


def _lang_of(text: str) -> str | None:
    from .translate import lang_of
    return lang_of(text)


def query(hours: int = 48, sort: str = "fit", show: str = "good", q: str | None = None, limit: int = 300,
          origin: str = "all", family: str | None = None) -> list[dict]:
    now = datetime.now(timezone.utc)
    with db.session() as s:
        stmt = (select(Job, Score, Application).join(Score, Score.job_id == Job.id, isouter=True)
                .join(Application, Application.job_id == Job.id, isouter=True).where(Job.merged_into.is_(None)))
        if show == "good":
            stmt = stmt.where(Score.tier.in_(["A", "B"]))
        elif show == "all":
            stmt = stmt.where(Job.status.not_in(["filtered_out", "found", "merged"]))
        elif show == "prepared":
            stmt = stmt.where(Job.status.in_(PREPARED))
        elif show == "skipped":
            stmt = stmt.where(Job.status.in_(["filtered_out", "applied_before"]))
        if q:
            like = f"%{q}%"
            stmt = stmt.where((Job.title.ilike(like)) | (Job.company_name.ilike(like)))
        rows = s.exec(stmt.limit(5000)).all()
        ids = [j.id for j, _, _ in rows]
        dupes: dict[int, set[str]] = {}
        for i in range(0, len(ids), 900):  # where else the same job was posted (merged duplicates)
            for parent, src in s.exec(select(Job.merged_into, Job.source).where(Job.merged_into.in_(ids[i:i + 900]))).all():
                dupes.setdefault(parent, set()).add(source_label(src)[1])
    out = []
    for job, sc, app in rows:
        posted = _aware(job.posted_at) or _aware(job.first_seen_at)
        if hours and posted and posted < now - timedelta(hours=hours):
            continue
        if not _origin_ok(job.source, origin):
            continue
        fam = _job_family(job, sc, app)
        if family in FAMILIES and fam != family:
            continue
        kind, label = source_label(job.source)
        out.append({"id": job.id, "title": job.title, "company": job.company_name, "location": job.location,
                    "lang": job.language or _lang_of(job.description or ""),
                    "family": fam, "family_label": FAMILY_LABELS.get(fam, fam),
                    "source": job.source, "origin": kind, "source_label": label,
                    "also_on": sorted(dupes.get(job.id, set()) - {label}),
                    "status": job.status, "reason": job.filter_reason,
                    "url": job.apply_url or job.url, "posted": posted.isoformat() if posted else None,
                    "seen": _aware(job.first_seen_at).isoformat() if job.first_seen_at else None,
                    "score": sc.score if sc else None, "tier": sc.tier if sc else None,
                    "why": sc.reason.split("] ", 1)[-1] if sc else None,
                    "application_id": app.id if app else None,
                    "can_prepare": bool(sc and sc.tier in ("A", "B") and job.status == "scored")})
    key = {"fit": lambda j: (-(j["score"] or -1), j["posted"] or ""),
           "newest": lambda j: j["posted"] or "", "found": lambda j: j["seen"] or "",
           "source": lambda j: (j["origin"] != "portal", j["source_label"], -(j["score"] or -1))}[sort if sort in SORTS else "fit"]
    out.sort(key=key, reverse=sort in ("newest", "found"))
    return out[:limit]


def count_by_family(jobs: list[dict]) -> dict[str, int]:
    counts = {f: 0 for f in FAMILIES}
    for j in jobs:
        fam = j.get("family") or "analyst"
        counts[fam] = counts.get(fam, 0) + 1
    return counts


def group_by_company(jobs: list[dict]) -> list[tuple[str, list[dict]]]:
    groups: dict[str, list[dict]] = {}
    for j in jobs:
        groups.setdefault(j["company"], []).append(j)
    return sorted(groups.items(), key=lambda kv: (-max((x["score"] or 0) for x in kv[1]), kv[0].lower()))
