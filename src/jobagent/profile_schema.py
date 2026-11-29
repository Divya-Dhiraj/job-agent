"""Schema for profile/answer_bank.yaml — facts for application forms.

The CV itself is NOT stored here: the three base CVs live in Resume Matcher
(see config/resume_matcher.yaml) and are read live from it.
Phone/address are used to fill forms only, never sent to LLMs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field

from . import config


class Salary(BaseModel):
    expected_eur_gross_year: int = Field(gt=0)
    minimum_eur_gross_year: Optional[int] = None
    negotiable: bool = True


class AnswerBank(BaseModel):
    phone: str
    street_address: Optional[str] = None
    postal_code: Optional[str] = None
    city: str
    nationality: Optional[str] = None
    work_permit: str
    needs_visa_sponsorship: bool
    earliest_start: str                 # "immediately" or "YYYY-MM-DD"
    notice_period: str                  # e.g. "none" / "4 weeks"
    salary: Salary
    willing_to_relocate: bool
    remote_preference: Literal["any", "remote", "hybrid", "onsite"] = "any"
    drivers_license: Optional[bool] = None
    weekly_hours: int = 40
    links: dict[str, str] = Field(default_factory=dict)
    how_did_you_hear_default: str = "Company careers page"
    custom: dict[str, str] = Field(default_factory=dict)   # learned answers: question -> answer


ANSWER_BANK_PATH = config.PROFILE_DIR / "answer_bank.yaml"


def load_answer_bank(path: Path | None = None) -> AnswerBank:
    path = path or ANSWER_BANK_PATH
    return AnswerBank.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
