from sqlalchemy import inspect
from sqlmodel import select

from jobagent import db
from jobagent.models import Company, Job, Score

EXPECTED = {"companies", "jobs", "job_extract", "scores", "applications", "events",
            "runs", "llm_calls", "answer_bank_log"}


def test_schema_creates_all_tables():
    assert EXPECTED <= set(inspect(db.init_db()).get_table_names())


def test_roundtrip_with_json_columns():
    with db.session() as s:
        c = Company(name="Example GmbH", name_norm="example")
        s.add(c); s.commit(); s.refresh(c)
        j = Job(company_id=c.id, title="Data Analyst (m/w/d)", url="https://x", source="test")
        s.add(j); s.commit(); s.refresh(j)
        s.add(Score(job_id=j.id, score=88, tier="A", matched_skills=["SQL", "Python"], reason="fit"))
        s.commit()
    with db.session() as s:
        sc = s.exec(select(Score)).one()
        assert sc.matched_skills == ["SQL", "Python"] and sc.missing_skills == []
