"""🕘 Recent & search: the jobs you looked at or acted on, and a search over every job and application."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlmodel import or_, select

from . import db
from .models import Application, Job, RecentView, Score

REVIEW = ("awaiting_approval", "qa_failed", "approved", "queued")
APPLIED = ("submitted", "applied", "received", "info_request", "interview", "offer", "rejected", "ghosted")
LABELS = {"opened": "opened", "approve": "approved", "skip": "skipped", "chrome": "opened in Chrome", "openmac": "opened on Mac",
          "fill": "filled the form", "remake": "re-made CV", "applied": "marked submitted", "status": "updated status",
          "prepare": "prepared", "edit": "edited", "notes": "added a note", "reviewed": "reviewed", "answer": "answered a question"}


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt and dt.tzinfo is None else dt


def note(job_id: int | None = None, app_id: int | None = None, action: str = "opened") -> None:
    """Remember that you looked at / acted on a job. Never fails; the same job+action within 10 min counts once."""
    try:
        with db.session() as s:
            if app_id and not job_id:
                a = s.get(Application, app_id)
                job_id = a.job_id if a else None
            if not job_id or not s.get(Job, job_id):
                return
            since = datetime.now(timezone.utc) - timedelta(minutes=10)
            same = s.exec(select(RecentView).where(RecentView.job_id == job_id, RecentView.action == action,
                                                   RecentView.at >= since)).first()
            if same:
                same.at = datetime.now(timezone.utc)
                s.add(same)
            else:
                s.add(RecentView(job_id=job_id, application_id=app_id, action=action[:30]))
            s.commit()
    except Exception:
        pass


def _item(job: Job, sc: Score | None, app: Application | None, last: RecentView | None) -> dict:
    from .jobs_query import _job_family
    from .master_select import FAMILY_LABELS
    status = app.status if app else job.status
    fam = _job_family(job, sc, app)
    return {"job_id": job.id, "app_id": app.id if app else None, "title": job.title, "company": job.company_name,
            "family": fam, "family_label": FAMILY_LABELS.get(fam, fam),
            "location": job.location, "url": job.apply_url or job.url, "status": status,
            "score": sc.score if sc else None, "tier": sc.tier if sc else None,
            "where": "review" if status in REVIEW else "applied" if status in APPLIED else "jobs",
            "can_prepare": app is None and job.status in ("scored", "kept", "archived", "filtered_out", "applied_before"),
            "posted": _aware(job.posted_at or job.first_seen_at).isoformat() if (job.posted_at or job.first_seen_at) else None,
            "last": ({"action": LABELS.get(last.action, last.action), "at": _aware(last.at).isoformat()} if last else None)}


BACKFILL = {"approve": "approve", "skip": "skip", "submit": "applied", "received": "status",
            "prepared": "prepare", "confirmed_by_you": "status"}


def _backfill() -> None:
    """First use: fill Recent from what you already did in the last 14 days (points log + events)."""
    from .models import Event, XpEvent
    since = datetime.now(timezone.utc) - timedelta(days=14)
    with db.session() as s:
        if s.exec(select(RecentView.id)).first():
            return
        rows = [(x.application_id, x.kind, x.at) for x in s.exec(select(XpEvent).where(XpEvent.application_id.is_not(None),
                                                                                        XpEvent.own == True,   # noqa: E712 — your actions only
                                                                                        XpEvent.at >= since)).all()]
        rows += [(e.application_id, e.type, e.at) for e in s.exec(select(Event).where(Event.application_id.is_not(None),
                                                                                     Event.at >= since)).all()]
        for app_id, kind, at in rows:
            a = s.get(Application, app_id)
            if a and kind in BACKFILL:
                s.add(RecentView(job_id=a.job_id, application_id=app_id, action=BACKFILL[kind], at=at))
        s.commit()


def recent(limit: int = 60) -> list[dict]:
    """Most recent first, one row per job."""
    try:
        _backfill()
    except Exception:
        pass
    with db.session() as s:
        views = s.exec(select(RecentView).order_by(RecentView.at.desc()).limit(500)).all()
        seen, out = set(), []
        for v in views:
            if v.job_id in seen:
                continue
            seen.add(v.job_id)
            job = s.get(Job, v.job_id)
            if not job:
                continue
            app = s.exec(select(Application).where(Application.job_id == job.id).order_by(Application.id.desc())).first()
            out.append(_item(job, s.get(Score, job.id), app, v))
            if len(out) >= limit:
                break
    return out


def search(q: str, limit: int = 60) -> list[dict]:
    """Every word must appear in title, company or location. Jobs you touched recently and applications come first."""
    words = [w for w in re.split(r"\s+", (q or "").strip()) if w][:6]
    if not words:
        return recent(limit)
    with db.session() as s:
        stmt = select(Job, Score, Application).join(Score, Score.job_id == Job.id, isouter=True) \
            .join(Application, Application.job_id == Job.id, isouter=True).where(Job.merged_into.is_(None))
        for w in words:
            like = f"%{w}%"
            stmt = stmt.where(or_(Job.title.ilike(like), Job.company_name.ilike(like), Job.location.ilike(like)))
        rows = s.exec(stmt.limit(800)).all()
        last = {}
        ids = [j.id for j, _, _ in rows]
        if ids:
            for v in s.exec(select(RecentView).where(RecentView.job_id.in_(ids)).order_by(RecentView.at)).all():
                last[v.job_id] = v
        items = {}
        for job, sc, app in rows:
            if job.id not in items or (app and not items[job.id][2]):
                items[job.id] = (job, sc, app)
        out = [_item(j, sc, a, last.get(j.id)) for j, sc, a in items.values()]
    now = datetime.now(timezone.utc).isoformat()
    out.sort(key=lambda x: (x["last"] is None, -(datetime.fromisoformat(x["last"]["at"]).timestamp()) if x["last"] else 0,
                            x["app_id"] is None, -(x["score"] or 0), x["posted"] and -datetime.fromisoformat(x["posted"]).timestamp() or 0))
    return out[:limit]
