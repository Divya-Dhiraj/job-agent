"""Resume Matcher makes one CV at a time and answers 409 while busy: the agent waits and retries instead of failing."""
import httpx

from jobagent import resume_matcher


def test_waits_while_resume_matcher_is_busy(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if len(calls) < 3:
            return httpx.Response(409, json={"detail": "A tailoring job is already running"})
        return httpx.Response(200, json={"data": {"resume_preview": {}, "cover_letter": "x"}})
    monkeypatch.setattr(resume_matcher.time, "sleep", lambda s: None)
    rm = resume_matcher.ResumeMatcher(base_url="http://rm", transport=httpx.MockTransport(handler))
    draft = rm.preview("master", "job")
    assert len(calls) == 3 and draft.job_id == "job"


def test_busy_tailoring_is_postponed_not_failed(monkeypatch):
    """Resume Matcher / Gemini busy: the application goes back in the queue with a retry time, no failed card."""
    import httpx as h
    from types import SimpleNamespace
    from jobagent import db, tailor
    from jobagent.models import Application, Job
    with db.session() as s:
        job = Job(source="x", source_job_id="busy1", company_name="ACME", title="Data Analyst", url="u", dedupe_key="busy1", status="queued")
        s.add(job); s.commit(); s.refresh(job)
        app = Application(job_id=job.id, status="queued"); s.add(app); s.commit(); s.refresh(app)
    req = h.Request("POST", "http://rm/api/v1/resumes/improve/preview")

    def busy(*a, **k):
        raise h.HTTPStatusError("500", request=req, response=h.Response(500, request=req))
    monkeypatch.setattr(tailor, "ResumeMatcher", lambda: SimpleNamespace())
    monkeypatch.setattr(tailor, "tailor_one", busy)
    assert tailor._tailor_app(app.id, None) is False
    with db.session() as s:
        a = s.get(Application, app.id)
    assert a.status == "queued" and a.quality_report["retry"] == 1 and a.quality_report["next_try"]
