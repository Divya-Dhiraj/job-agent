"""Stage 2 extraction (LLM C) and Stage 4 scoring + tiers + daily queue (LLM D)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache

from sqlmodel import Session, func, select

from . import config
from .ats_detect import normalise_company
from .llm.prompts import untrusted
from .llm.router import run_task
from .master_select import choose_master
from .models import Application, Job, JobExtract, Score
from .resume_matcher import BaseCV, ResumeMatcher
from .schemas import JobExtractOut, MatchScoreOut

JD_LIMIT = 12000

EXTRACT_SYSTEM = (
    "You extract structured facts from job advertisements for a job seeker in Germany. "
    "Only report what the ad states; use null when it is not stated. "
    "german_level_required: the minimum German level the ad REQUIRES (CEFR), 'none' if German is optional or not "
    "mentioned, e.g. 'fließend/verhandlungssicher' = C1, 'sehr gute Deutschkenntnisse' = B2/C1, 'Deutsch von Vorteil' = none. "
    "must_have = hard requirements; nice_to_have = optional skills. Salary in EUR per year if given. "
    "contact_person = the named recruiter/hiring contact if the ad names one."
)

SCORE_SYSTEM = (
    "You are a strict technical recruiter in Germany. Score how well the candidate's CV fits the job, 0-100. "
    "90+ = meets every must-have with direct evidence; 70-89 = most must-haves, gaps learnable; below 70 = major gaps. "
    "Judge ONLY from evidence in the CV — never assume skills it does not show. "
    "matched_skills / missing_skills refer to the job's requirements. red_flags: e.g. seniority far above the CV, "
    "German level above the candidate's, visa/citizenship requirements, unpaid roles. reason: 1-2 sentences."
)


def jd_text(job: Job) -> str:
    return (job.description or "")[:JD_LIMIT]


def extract(job: Job) -> tuple[JobExtractOut, str]:
    prompt = (f"Job title: {job.title}\nCompany: {job.company_name}\nLocation: {job.location}\n\n"
              f"{untrusted('job_ad', jd_text(job))}")
    return run_task("jd_extract", prompt, JobExtractOut, system=EXTRACT_SYSTEM)


@lru_cache(maxsize=8)
def base_cv(family: str) -> BaseCV:
    """Read live from Resume Matcher; cached for the duration of a run (call .cache_clear() per run)."""
    return ResumeMatcher().base_cv(family)


def score(job: Job, ex: JobExtractOut | None, cv: BaseCV) -> tuple[MatchScoreOut, str]:
    langs = config.rules()["language"]
    facts = ex.model_dump_json(exclude_none=True) if ex else "{}"
    prompt = (
        f"CANDIDATE: German level {langs['german_level']}, English {langs['english_level']}. Based in Germany.\n"
        f"CANDIDATE CV ({cv.family} version):\n{cv.as_text()}\n\n"
        f"JOB: {job.title} at {job.company_name} ({job.location})\nExtracted requirements: {facts}\n\n"
        f"{untrusted('job_ad', jd_text(job))}"
    )
    return run_task("match_score", prompt, MatchScoreOut, system=SCORE_SYSTEM)


def tier_for(score_value: int) -> str:
    s = config.rules()["scoring"]
    return "A" if score_value >= s["tier_a_min"] else ("B" if score_value >= s["tier_b_min"] else "C")


def save_extract(session: Session, job: Job, ex: JobExtractOut, model: str) -> None:
    row = session.get(JobExtract, job.id) or JobExtract(job_id=job.id)
    for k, v in ex.model_dump().items():
        setattr(row, k, v)
    row.model = model
    session.add(row)


def save_score(session: Session, job: Job, sc: MatchScoreOut, model: str, family: str) -> Score:
    row = session.get(Score, job.id) or Score(job_id=job.id, score=0, tier="C")
    row.score, row.tier = sc.score, tier_for(sc.score)
    row.matched_skills, row.missing_skills, row.red_flags = sc.matched_skills, sc.missing_skills, sc.red_flags
    row.reason = f"[{family} CV] {sc.reason}"
    row.model = model
    session.add(row)
    job.status = "archived" if row.tier == "C" else "scored"
    session.add(job)
    return row


def _applications_since(session: Session, since: datetime) -> list[tuple[Application, Job]]:
    return session.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                        .where(Application.created_at >= since)).all()


def build_queue(session: Session, limit: int | None = None,
                families: set[str] | None = None) -> list[tuple[Job, Score]]:
    """Rank A then B by score and freshness; respect the daily cap and per-company cooldown.

    By default only the top `pretailor_top_n` are prepared in advance; `limit` asks for a specific number more."""
    caps = config.rules()["caps"]
    now = datetime.now(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    already_today = session.exec(select(func.count()).select_from(Application)
                                 .where(Application.created_at >= today)).one()
    room = max(0, caps["daily_applications"] - already_today)
    room = min(room, limit if limit is not None else caps.get("pretailor_top_n", 10))
    recent = _applications_since(session, now - timedelta(days=30))
    per_company: dict[str, int] = {}
    for _, j in recent:
        k = normalise_company(j.company_name)
        per_company[k] = per_company.get(k, 0) + 1

    rows = session.exec(select(Job, Score).join(Score, Score.job_id == Job.id)
                        .where(Job.status == "scored", Score.tier.in_(["A", "B"]),
                               Job.first_seen_at >= now - timedelta(days=7))).all()
    # companies that already have an application in progress are skipped (user preference)
    in_progress: set[str] = set()
    if caps.get("skip_companies_in_progress", True):
        active = ("queued", "awaiting_approval", "approved", "submitted", "applied", "received", "info_request", "interview", "offer")
        for a, j in session.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                                 .where(Application.status.in_(active))).all():
            in_progress.add(normalise_company(j.company_name))
    rows.sort(key=lambda js: (js[1].tier, -js[1].score,
                              -(js[0].posted_at or js[0].first_seen_at).replace(tzinfo=timezone.utc).timestamp()))
    from . import history
    past = history.load()
    queue: list[tuple[Job, Score]] = []
    for job, sc in rows:
        if len(queue) >= room:
            break
        if families and family_for(job) not in families:
            continue
        if (hit := history.match(job.company_name, job.title, past)):
            kind, p = hit
            job.status = "applied_before"
            job.filter_reason = (f"you already applied to this role ({p.source})" if kind == "role"
                                 else f"you applied to {p.company} recently ({p.source})")
            session.add(job)
            continue
        k = normalise_company(job.company_name)
        limit = caps.get("per_company_per_30_days")
        if k in in_progress or (limit and per_company.get(k, 0) >= limit):
            continue
        if caps.get("skip_companies_in_progress", True):
            in_progress.add(k)
        per_company[k] = per_company.get(k, 0) + 1
        job.status = "queued"
        session.add(job)
        session.add(Application(job_id=job.id, status="queued"))
        queue.append((job, sc))
    session.commit()
    return queue


def family_for(job: Job) -> str:
    """The job AREA (analyst / ai / developer) — for filtering and the dashboard's area windows."""
    return choose_master(job.title, job.description).family


def cv_key_for(job: Job) -> str:
    """The master CV to score and tailor with — the SAP master for SAP jobs, else the area's master."""
    from .master_select import cv_for
    return cv_for(job.title, job.description).family



def ready_to_prepare(session: Session) -> int:
    """Good matches (tier A/B, last 7 days) not prepared yet — offered via 'Prepare more'."""
    since = datetime.now(timezone.utc) - timedelta(days=7)
    return len(session.exec(select(Job.id).join(Score, Score.job_id == Job.id)
                            .where(Job.status == "scored", Score.tier.in_(["A", "B"]), Job.first_seen_at >= since)).all())
