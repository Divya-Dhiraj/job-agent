"""Answer bank access + LLM G for screening questions (grounded only in the answer bank)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import yaml
from pydantic import BaseModel

from .. import db
from ..llm.prompts import untrusted
from ..llm.router import run_task
from ..models import AnswerBankLog
from .. import profile_schema
from ..profile_schema import AnswerBank, load_answer_bank

PRIVATE = {"phone", "street_address", "postal_code"}


class ScreeningAnswer(BaseModel):
    answer: Optional[str] = None   # null = not answerable from the bank
    confidence: float = 0.0


def bank() -> AnswerBank | None:
    try:
        return load_answer_bank()
    except FileNotFoundError:
        return None


def public_facts(b: AnswerBank) -> dict:
    return {k: v for k, v in b.model_dump().items() if k not in PRIVATE}


def answer_question(question: str, options: list[str] | None = None, job_id: int | None = None) -> str | None:
    """Answer from the bank (exact custom match first, then LLM G). None -> ask the user on Telegram."""
    b = bank()
    if not b:
        return None
    for q, a in b.custom.items():
        if q.strip().lower() == question.strip().lower():
            return a
    prompt = (f"ANSWER BANK (facts about the candidate):\n{yaml.safe_dump(public_facts(b), allow_unicode=True)}\n\n"
              f"{untrusted('form_question', question)}\n"
              + (f"Allowed options: {options}\n" if options else "")
              + "Answer the question for the candidate using ONLY the answer bank. If the bank does not contain the "
                "information, return answer=null. If options are given, answer with one option exactly.")
    out, _ = run_task("screening_answer", prompt, ScreeningAnswer)
    if out.answer is None or out.confidence < 0.6:
        with db.session() as s:
            s.add(AnswerBankLog(question=question, source_job_id=job_id))
            s.commit()
        return None
    return out.answer


def save_custom_answer(question: str, answer: str) -> None:
    path = profile_schema.ANSWER_BANK_PATH
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault("custom", {})[question] = answer
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with db.session() as s:
        s.add(AnswerBankLog(question=question, answer=answer, asked_at=datetime.now(timezone.utc)))
        s.commit()


def pending_questions() -> list[AnswerBankLog]:
    from sqlmodel import select
    with db.session() as s:
        return s.exec(select(AnswerBankLog).where(AnswerBankLog.answer.is_(None))).all()
