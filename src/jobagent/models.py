"""SQLite tables (spec §7)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _json(default: Any = None):
    return Field(default_factory=(list if default is None else dict), sa_column=Column(JSON))


class Company(SQLModel, table=True):
    __tablename__ = "companies"
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    name_norm: str = Field(index=True, unique=True)
    website: Optional[str] = None
    ats_type: Optional[str] = None  # personio, greenhouse, lever, ... , jsonld, none
    ats_id: Optional[str] = None
    feed_url: Optional[str] = None
    city: Optional[str] = None
    is_agency: bool = False
    blacklisted: bool = False
    status: str = "active"  # active / weekly / paused / board_only
    crawl_freq: str = "daily"
    last_checked: Optional[datetime] = None
    last_jobs_found: int = 0
    last_relevant_at: Optional[datetime] = None
    consecutive_failures: int = 0
    discovered_from: Optional[str] = None  # seed / <source name> / telegram
    category: Optional[str] = None  # dax / mdax / scaleup / consulting / ... / discovered / mine
    discovered_at: datetime = Field(default_factory=utcnow)


class Job(SQLModel, table=True):
    __tablename__ = "jobs"
    id: Optional[int] = Field(default=None, primary_key=True)
    company_id: Optional[int] = Field(default=None, foreign_key="companies.id", index=True)
    company_name: str = ""
    title: str
    title_norm: str = ""
    location: Optional[str] = None
    remote_type: Optional[str] = None  # onsite / hybrid / remote
    url: str
    apply_url: Optional[str] = None
    source: str = Field(index=True)
    source_job_id: Optional[str] = None
    posted_at: Optional[datetime] = None
    first_seen_at: datetime = Field(default_factory=utcnow)
    description: Optional[str] = None
    language: Optional[str] = None
    dedupe_key: str = Field(default="", index=True)
    desc_hash: Optional[str] = Field(default=None, index=True)
    status: str = Field(default="found", index=True)
    filter_reason: Optional[str] = None
    merged_into: Optional[int] = Field(default=None, foreign_key="jobs.id")


class JobExtract(SQLModel, table=True):
    __tablename__ = "job_extract"
    job_id: int = Field(foreign_key="jobs.id", primary_key=True)
    seniority: Optional[str] = None
    german_level_required: Optional[str] = None
    english_required: Optional[bool] = None
    years_exp: Optional[float] = None
    must_have: list = _json()
    nice_to_have: list = _json()
    contact_person: Optional[str] = None
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    visa_notes: Optional[str] = None
    model: Optional[str] = None


class Score(SQLModel, table=True):
    __tablename__ = "scores"
    job_id: int = Field(foreign_key="jobs.id", primary_key=True)
    score: int
    tier: str
    matched_skills: list = _json()
    missing_skills: list = _json()
    red_flags: list = _json()
    reason: str = ""
    model: Optional[str] = None
    scored_at: datetime = Field(default_factory=utcnow)


class Application(SQLModel, table=True):
    __tablename__ = "applications"
    id: Optional[int] = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="jobs.id", index=True)
    channel: Optional[str] = None  # email / form / pack
    status: str = "queued"
    tailored_cv_path: Optional[str] = None
    letter_path: Optional[str] = None
    quality_report: dict = _json({})
    approved_at: Optional[datetime] = None
    applied_at: Optional[datetime] = None
    proof_path: Optional[str] = None
    gmail_thread_id: Optional[str] = None
    last_reply_at: Optional[datetime] = None
    follow_up_due: Optional[datetime] = None
    notes_user: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class Event(SQLModel, table=True):
    __tablename__ = "events"
    id: Optional[int] = Field(default=None, primary_key=True)
    application_id: int = Field(foreign_key="applications.id", index=True)
    type: str  # received / rejection / interview / info_request / offer / ghosted / follow_up_sent
    at: datetime = Field(default_factory=utcnow)
    source_message_id: Optional[str] = None
    summary: Optional[str] = None


class Run(SQLModel, table=True):
    __tablename__ = "runs"
    id: Optional[int] = Field(default=None, primary_key=True)
    trigger: str  # schedule / telegram / cli
    started: datetime = Field(default_factory=utcnow)
    finished: Optional[datetime] = None
    per_source_counts: dict = _json({})
    errors: list = _json()


class LLMCall(SQLModel, table=True):
    __tablename__ = "llm_calls"
    id: Optional[int] = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow)
    task: str = Field(index=True)
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    ms: int = 0
    ok: bool = False
    error: Optional[str] = None


class AnswerBankLog(SQLModel, table=True):
    __tablename__ = "answer_bank_log"
    id: Optional[int] = Field(default=None, primary_key=True)
    question: str
    answer: Optional[str] = None
    asked_at: datetime = Field(default_factory=utcnow)
    source_job_id: Optional[int] = Field(default=None, foreign_key="jobs.id")


class GmailSeen(SQLModel, table=True):
    """Emails the poller has already looked at (kept locally so the inbox isn't labelled)."""
    __tablename__ = "gmail_seen"
    message_id: str = Field(primary_key=True)
    at: datetime = Field(default_factory=utcnow)
    matched_application: Optional[int] = None


class LLMCache(SQLModel, table=True):
    """Results of deterministic LLM tasks keyed by a hash of their exact input (same job + same CV → reuse)."""
    __tablename__ = "llm_cache"
    key: str = Field(primary_key=True)
    task: str = Field(index=True)
    model: str
    value: str
    created: datetime = Field(default_factory=utcnow)


# Points for the app's streaks / levels (jobagent.game).
class XpEvent(SQLModel, table=True):
    __tablename__ = "xp_events"
    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)       # e.g. "submit:12" — each thing scores once
    kind: str = Field(index=True)
    points: int
    own: bool = True                                 # your own action (counts for the daily goal / streak)
    at: datetime = Field(default_factory=utcnow, index=True)
    application_id: Optional[int] = None


class RecentView(SQLModel, table=True):
    """Jobs you looked at or acted on (🕘 Recent in the app): opened, approved, skipped, filled, applied…"""
    __tablename__ = "recent_views"
    id: Optional[int] = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="jobs.id", index=True)
    application_id: Optional[int] = Field(default=None, index=True)
    action: str = "opened"
    at: datetime = Field(default_factory=utcnow, index=True)


class Translation(SQLModel, table=True):
    """🌐 Cached English translations of job-ad text (titles, glance bullets, full-ad paragraphs) — each text once."""
    __tablename__ = "translations"
    key: str = Field(primary_key=True)          # sha1 of "<src>\n<text>"
    src: str = "de"
    text_en: str
    at: datetime = Field(default_factory=utcnow)
