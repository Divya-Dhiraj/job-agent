"""End-to-end pipeline run with fake sources, fake LLMs and a fake Resume Matcher."""
import asyncio
from datetime import datetime, timezone

import pytest
from sqlmodel import select

from jobagent import db, orchestrator, scoring, tailor
from jobagent.models import Application, Job, Score
from jobagent.quality_gate import GateResult
from jobagent.resume_matcher import BaseCV, TailorDraft
from jobagent.schemas import JobExtractOut, MatchScoreOut, RawJob

NOW = datetime.now(timezone.utc)
EN_JD = ("We are hiring a Data Analyst for our Berlin team. You will build dashboards in Power BI, write SQL and "
         "work with stakeholders. Our working language is English; German is a plus. " * 3)
DE_JD = "Sie verfügen über verhandlungssichere Deutschkenntnisse und analysieren Daten mit SQL im Controlling. " * 3


def raws():
    return [
        RawJob(source="greenhouse", source_job_id="1", company_name="ACME", title="Data Analyst (m/w/d)",
               url="https://boards.greenhouse.io/acme/jobs/1", location="Berlin, Germany", posted_at=NOW, description=EN_JD),
        RawJob(source="arbeitsagentur", source_job_id="ba-1", company_name="ACME GmbH", title="Data Analyst (w/m/d)",
               url="https://www.arbeitsagentur.de/jobsuche/jobdetail/ba-1", location="Berlin, Deutschland", posted_at=NOW),
        RawJob(source="personio", source_job_id="2", company_name="Beta AG", title="Datenanalyst (m/w/d)",
               url="https://beta.jobs.personio.de/job/2", location="Hamburg", posted_at=NOW, description=DE_JD),
        RawJob(source="lever", source_job_id="3", company_name="Gamma", title="Werkstudent Data Science",
               url="https://jobs.lever.co/gamma/3", location="Munich", posted_at=NOW, description=EN_JD),
        RawJob(source="lever", source_job_id="4", company_name="Delta", title="ML Engineer",
               url="https://jobs.lever.co/delta/4", location="Munich, Germany", posted_at=NOW, description=EN_JD.replace("Data Analyst", "ML Engineer")),
    ]


CV = BaseCV("analyst", "rm-master", "Master", {"personalInfo": {"name": "TEST PERSON"},
            "workExperience": [{"title": "BI Engineer", "company": "X", "years": "2025", "description": ["SQL, Power BI"]}]})


class FakeRM:
    def health(self): return True
    def base_cv(self, family): return CV
    def upload_job(self, jd, master): return "rm-job"
    def preview(self, master, job, language, **_): return TailorDraft(master, job, {"resume_preview": CV.data, "cover_letter": "Dear ACME team ..."})
    def confirm(self, draft, company, role): return "rm-tailored"
    def cv_pdf(self, rid): return b"%PDF-1.7 /Type /Page"
    def letter_pdf(self, rid): return b"%PDF-1.7 /Type /Page"
    def dashboard_link(self, rid): return f"http://localhost:3000/resumes/{rid}"


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    from jobagent import config
    monkeypatch.setattr(orchestrator, "LOCK_PATH", tmp_path / "run.lock")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    real = config.rules()                          # these tests cover "prepare in advance" (the user's setting is 0)
    auto = {**real, "caps": {**real["caps"], "pretailor_top_n": 10}}
    monkeypatch.setattr(config, "rules", lambda: auto)

    async def portals(client, run):
        return raws()
    monkeypatch.setattr(orchestrator, "collect_portals", portals)
    monkeypatch.setattr(orchestrator, "collect_boards", lambda client, run: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(orchestrator, "discover", lambda client, raws: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(orchestrator, "_after_run", lambda run, notify: None)
    monkeypatch.setattr(scoring, "extract", lambda job: (JobExtractOut(german_level_required="none", must_have=["SQL"]), "fake-lite"))
    monkeypatch.setattr(scoring, "base_cv", type("C", (), {"__call__": staticmethod(lambda f: CV), "cache_clear": staticmethod(lambda: None)})())
    monkeypatch.setattr(scoring, "score", lambda job, ex, cv: (MatchScoreOut(score=90 if "Analyst" in job.title else 72,
                                                                             reason="fits", matched_skills=["SQL"]), "fake-flash"))
    monkeypatch.setattr(tailor, "ResumeMatcher", FakeRM)
    gate = {"passed": True}
    monkeypatch.setattr(tailor.quality_gate, "check", lambda **kw: GateResult(passed=gate["passed"],
                        hard_fail=[] if gate["passed"] else ["fabricated: Kubernetes"]))
    return gate


@pytest.fixture
def b2_threshold(monkeypatch):
    """The test data checks the B2 rule itself, whatever the user's own setting is."""
    from jobagent import config
    real = config.rules()
    rules = {**real, "language": {**real["language"], "reject_if_german_required_at_least": "B2", "german_level": "A2"}}
    monkeypatch.setattr(config, "rules", lambda: rules)


def test_full_run(fakes, b2_threshold):
    run = asyncio.run(orchestrator.run_pipeline("cli", notify=False))
    c = run.per_source_counts
    assert c["collected"] == 5 and c["new"] == 4 and c["merged"] == 1     # BA duplicate merged into Greenhouse
    with db.session() as s:
        jobs = {j.title: j for j in s.exec(select(Job).where(Job.merged_into.is_(None))).all()}
        apps = s.exec(select(Application)).all()
    assert jobs["Werkstudent Data Science"].status == "filtered_out"
    assert jobs["Datenanalyst (m/w/d)"].status == "filtered_out"   # German C1 required
    assert "German" in jobs["Datenanalyst (m/w/d)"].filter_reason
    assert jobs["Data Analyst (m/w/d)"].status == "awaiting_approval"
    assert jobs["ML Engineer"].status == "awaiting_approval"
    assert len(apps) == 2 and all(a.status == "awaiting_approval" and a.tailored_cv_path for a in apps)
    assert not run.errors


def test_qa_failure_is_flagged(fakes):
    fakes["passed"] = False
    asyncio.run(orchestrator.run_pipeline("cli", notify=False))
    with db.session() as s:
        apps = s.exec(select(Application)).all()
    assert apps and all(a.status == "qa_failed" for a in apps)
    assert all(a.quality_report["attempts"] == tailor.MAX_ATTEMPTS for a in apps)


def test_second_run_finds_nothing_new(fakes):
    asyncio.run(orchestrator.run_pipeline("cli", notify=False))
    run2 = asyncio.run(orchestrator.run_pipeline("cli", notify=False))
    assert run2.per_source_counts["new"] == 0 and run2.per_source_counts["already_seen"] == 5


def test_many_slow_jobs_in_batches_one_broken(fakes, monkeypatch):
    """Today's crash: hundreds of jobs waiting on the AI used up the database connections and the whole run died.
    Now: jobs go in small batches, nothing holds the database while waiting, and one broken job is just skipped."""
    import time
    from jobagent import config
    many = [RawJob(source="greenhouse", source_job_id=str(i), company_name=f"Firm {i}", title="Data Analyst",
                   url=f"https://boards.greenhouse.io/firm{i}/jobs/{i}", location="Berlin, Germany", posted_at=NOW,
                   description=EN_JD) for i in range(80)]
    monkeypatch.setattr(orchestrator, "collect_portals", lambda client, run: asyncio.sleep(0, result=many))
    real = config.rules()
    rules = {**real, "caps": {**real["caps"], "batch_size": 10, "pretailor_top_n": 3, "llm_parallel": 4}}
    monkeypatch.setattr(config, "rules", lambda: rules)

    def slow_extract(job):
        time.sleep(0.02)
        if job.source_job_id == "13":
            raise RuntimeError("boom")
        return JobExtractOut(german_level_required="none", must_have=["SQL"]), "fake-lite"
    monkeypatch.setattr(scoring, "extract", slow_extract)
    seen = []
    monkeypatch.setattr(orchestrator, "save_progress", lambda run, **p: seen.append(p.get("batch")) if p else None)
    run = asyncio.run(orchestrator.run_pipeline("cli", notify=False))
    c = run.per_source_counts
    assert c["new"] == 80 and c["kept"] == 79 and c["scored"] == 79 and c["filter_errors"] == 1
    assert not [e for e in run.errors if e["stage"] == "run"]          # the run itself finished
    assert max(b for b in seen if b) == 8                               # 8 batches of 10
    with db.session() as s:
        assert len(s.exec(select(Application)).all()) == 3             # prepared-in-advance limit holds over all batches
        assert s.exec(select(Job).where(Job.source_job_id == "13")).one().status == "found"   # broken one retried next run


def test_interrupted_run_is_closed(fakes):
    from jobagent.models import Run
    with db.session() as s:
        s.add(Run(trigger="schedule")); s.commit()
    asyncio.run(orchestrator.run_pipeline("cli", notify=False))
    with db.session() as s:
        runs = s.exec(select(Run).order_by(Run.id)).all()
    assert all(r.finished for r in runs) and "interrupted" in runs[0].errors[-1]["error"]


def test_progress_numbers():
    p = orchestrator.progress_info({"progress": {"stage": "portals", "done": 50, "total": 200, "jobs": 3100, "new": 42}})
    assert p["pct"] == 25 and p["stats"]["seen"] == 3100 and p["stats"]["new"] == 42 and "50 of 200" in p["text"]
    p = orchestrator.progress_info({"collected": 12000, "new": 400, "kept": 30, "tailored": 4,
                                    "progress": {"stage": "checking", "batch": 3, "batches": 16, "done": 50, "total": 400}})
    assert p["pct"] == 12 and p["stats"] == {"seen": 12000, "new": 400, "checked": 50, "matched": 30, "ready": 4}


def test_analyst_jobs_first():
    from datetime import timedelta
    mk = lambda t, h: Job(source="x", source_job_id=t, company_name="C", title=t, url="u", dedupe_key=t,
                          first_seen_at=NOW - timedelta(hours=h))
    jobs = [mk("Python Developer", 0), mk("Office Manager", 0), mk("Data Analyst", 5), mk("BI Analyst", 1),
            mk("ML Engineer", 2)]
    assert [j.title for j in orchestrator.prioritised(jobs)] == ["BI Analyst", "Data Analyst", "Python Developer",
                                                                  "ML Engineer", "Office Manager"]


def test_only_when_you_click(fakes, monkeypatch):
    """pretailor_top_n = 0: a search finds and scores jobs but makes no CV; ✨ Prepare more still makes them on click."""
    from jobagent import config, tailor
    real = config.rules()
    manual = {**real, "caps": {**real["caps"], "pretailor_top_n": 0}}
    monkeypatch.setattr(config, "rules", lambda: manual)
    asyncio.run(orchestrator.run_pipeline(trigger="test"))
    with db.session() as s:
        assert s.exec(select(Application)).all() == []
        assert s.exec(select(Score)).all()                     # jobs were still scored
    assert tailor.prepare_more(1) == 1                         # your click
    with db.session() as s:
        assert len(s.exec(select(Application)).all()) == 1
