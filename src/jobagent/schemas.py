"""Pydantic schemas for LLM outputs and shared data shapes."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Ping(BaseModel):
    """Used by `jobagent doctor`."""
    ok: bool
    echo: str


class RawJob(BaseModel):
    """What every source adapter returns (spec §8 Stage 1)."""
    source: str
    source_job_id: Optional[str] = None
    company_name: str
    title: str
    url: str
    apply_url: Optional[str] = None
    location: Optional[str] = None
    remote_type: Optional[Literal["onsite", "hybrid", "remote"]] = None
    posted_at: Optional[datetime] = None
    description: Optional[str] = None


class JobExtractOut(BaseModel):
    """LLM C output."""
    seniority: Optional[Literal["junior", "mid", "senior", "lead", "unknown"]] = "unknown"
    german_level_required: Optional[Literal["none", "A1", "A2", "B1", "B2", "C1", "C2", "native"]] = None
    english_required: Optional[bool] = None
    years_exp: Optional[float] = None
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    contact_person: Optional[str] = None
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    visa_notes: Optional[str] = None


class MatchScoreOut(BaseModel):
    """LLM D output."""
    score: int = Field(ge=0, le=100)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    reason: str


class ReplyClass(BaseModel):
    """LLM H output."""
    category: Literal["received", "rejection", "interview", "info_request", "offer", "other"]
    summary: str = Field(description="one sentence, no personal data")
    interview_datetime: Optional[str] = Field(default=None, description="ISO 8601 if a concrete interview time is proposed")


class FollowupDraft(BaseModel):
    """LLM I output."""
    subject: str
    body: str


class PrepPack(BaseModel):
    """LLM J output."""
    company_summary: str
    role_summary: str
    likely_questions: list[str]
    talking_points: list[str] = Field(description="concrete stories from the CV mapped to the role")
    questions_to_ask: list[str]
    gaps_to_prepare: list[str] = Field(default_factory=list)


class WeeklyAnalysis(BaseModel):
    """LLM K output."""
    summary: str
    what_works: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list,
        description="concrete threshold / keyword / source changes; applied only after the user approves")
