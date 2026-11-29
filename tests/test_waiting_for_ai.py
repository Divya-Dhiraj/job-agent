"""✨ CV + letter when the AI is out of quota: the job is saved, waits, and is made by itself later (your CV choice kept)."""
from datetime import datetime, timedelta, timezone

from jobagent import db, scoring, single, tailor
from jobagent.models import Application, Job

AD = "We are hiring a Data Analyst in Berlin to build Power BI dashboards and SQL models for our finance team. " * 4


def _quota(*a, **k):
    raise RuntimeError("task 'jd_extract' failed on every model: gemini: quota exhausted | sonnet: You've hit your 5-hour limit")


def test_out_of_quota_saves_and_waits_then_retries(monkeypatch):
    monkeypatch.setattr(scoring, "extract", _quota)
    monkeypatch.setattr(scoring, "score", _quota)
    monkeypatch.setattr("jobagent.resume_matcher.ResumeMatcher.base_cv", lambda self, fam: None)
    calls = []

    def tailor_one(rm, app, job, ex, options=None):
        calls.append(options)
        if len(calls) == 1:
            raise RuntimeError("Resume Matcher preview: 500 — gemini quota exhausted")
        app.status = job.status = "awaiting_approval"
        app.quality_report = {"base_cv": (options or {}).get("base_cv")}
    monkeypatch.setattr(tailor, "tailor_one", tailor_one)
    res = single.try_job("https://acme.example/jobs/1", text=AD, title="Data Analyst", company="Acme",
                         options={"base_cv": "sap"})
    assert res.status == "queued" and any("keeps" in s or "retry" in s for s in res.steps)
    assert any("making the CV anyway" in s for s in res.steps) and any("No match score" in s for s in res.steps)
    with db.session() as s:
        app = s.get(Application, res.application_id)
        assert app.status == "queued" and app.quality_report["options"] == {"base_cv": "sap"}
        app.quality_report = {**app.quality_report, "next_try": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}
        s.add(app); s.commit()

    # a search is running: the background retry leaves it alone
    from jobagent import orchestrator
    with orchestrator.run_lock():
        assert tailor.retry_waiting() == 0
    # later: the AI is back → made by itself, from the CV you picked
    assert tailor.retry_waiting() == 1
    assert calls[-1]["base_cv"] == "sap"
    with db.session() as s:
        assert s.get(Application, res.application_id).status == "awaiting_approval"
