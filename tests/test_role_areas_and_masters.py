"""Tests for role-area search selection, job-area windows, and dynamic Resume Matcher template resolution."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path

import httpx
from sqlmodel import select

from jobagent import db, jobs_query, orchestrator, scoring, settings_store, tailor
from jobagent.bot import ui
from jobagent.master_select import board_queries_for, classify_rm_master, normalise_roles
from jobagent.models import Application, Job, Score
from jobagent.quality_gate import GateResult
from jobagent.resume_matcher import BaseCV, ResumeMatcher, TailorDraft
from jobagent.schemas import JobExtractOut, MatchScoreOut, RawJob

NOW = datetime.now(timezone.utc)
FIX = Path(__file__).parent / "fixtures" / "resume_matcher" / "resume.json"
EN_JD = (
    "We are hiring for our Berlin engineering & analytics hub. Working language is English; "
    "German is optional. Build scalable solutions with stakeholders. " * 3
)


def test_normalise_roles_and_board_queries():
    assert normalise_roles("analyst") == ["analyst"]
    assert normalise_roles(["ai", "analyst"]) == ["analyst", "ai"]
    assert normalise_roles("all") == ["analyst", "ai", "developer"]
    q_analyst = board_queries_for(["analyst"])
    assert "data analyst" in q_analyst
    assert "machine learning engineer" not in q_analyst
    assert "software engineer python" not in q_analyst
    q_two = board_queries_for(["analyst", "ai"])
    assert "data analyst" in q_two and "ai engineer" in q_two
    assert "software engineer python" not in q_two


def test_dynamic_master_resolution_from_resume_matcher():
    assert classify_rm_master("Master CV for Analyst Roles", "Alex_Muster_Master_CV.docx") == "analyst"
    assert classify_rm_master("Master_CV_for_AI_Roles", "Master_CV_AI.docx") == "ai"
    assert classify_rm_master("Master CV for Developer Roles", "Alex_Muster_SDE_Master.docx") == "developer"

    base_payload = json.loads(FIX.read_text())

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/resumes/list":
            return httpx.Response(200, json={"data": [
                {"resume_id": "live-analyst", "title": "Master CV for Analyst Roles", "filename": "analyst.docx",
                 "is_master": True, "processing_status": "ready", "updated_at": "2026-11-24T10:00:00Z"},
                {"resume_id": "live-ai-new", "title": "Master_CV_for_AI_Roles", "filename": "Master_CV_AI.docx",
                 "is_master": True, "processing_status": "ready", "updated_at": "2026-11-24T23:00:00Z"},
                {"resume_id": "live-dev", "title": "Master CV for Developer Roles", "filename": "SDE_Master.docx",
                 "is_master": True, "processing_status": "ready", "updated_at": "2026-11-24T11:00:00Z"},
            ]})
        if req.url.path == "/api/v1/resumes":
            rid = req.url.params.get("resume_id")
            return httpx.Response(200, json={**base_payload, "data": {**base_payload["data"], "resume_id": rid, "title": rid}})
        return httpx.Response(404)

    rm = ResumeMatcher(base_url="http://rm", transport=httpx.MockTransport(handler))
    assert rm.base_cv("ai").resume_id == "live-ai-new"
    assert rm.base_cv("analyst").resume_id == "live-analyst"
    assert rm.base_cv("developer").resume_id == "live-dev"


def test_analyst_only_search_skips_ai_and_dev_until_selected(monkeypatch, tmp_path):
    from jobagent import config

    monkeypatch.setattr(orchestrator, "LOCK_PATH", tmp_path / "run.lock")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    real = config.rules()                          # this test covers "prepare in advance" (the user's setting is 0)
    auto = {**real, "caps": {**real["caps"], "pretailor_top_n": 10}}
    monkeypatch.setattr(config, "rules", lambda: auto)

    portal_jobs = [
        RawJob(source="greenhouse", source_job_id="a1", company_name="Acme", title="Senior Data Analyst (m/w/d)",
               url="https://boards.greenhouse.io/acme/jobs/1", location="Berlin, Germany", posted_at=NOW, description=EN_JD),
        RawJob(source="lever", source_job_id="m1", company_name="Beta", title="Machine Learning Engineer",
               url="https://jobs.lever.co/beta/2", location="Berlin, Germany", posted_at=NOW, description=EN_JD),
        RawJob(source="personio", source_job_id="d1", company_name="Gamma", title="Backend Software Engineer",
               url="https://gamma.jobs.personio.de/job/3", location="Munich, Germany", posted_at=NOW, description=EN_JD),
        RawJob(source="personio", source_job_id="x1", company_name="Delta", title="Office Manager",
               url="https://delta.jobs.personio.de/job/4", location="Munich, Germany", posted_at=NOW, description=EN_JD),
    ]
    used_families: list[str] = []

    class FakeRM:
        def health(self): return True
        def base_cv(self, family):
            used_families.append(family)
            return BaseCV(family, f"rm-{family}", family, {"personalInfo": {"name": "Alex Muster"},
                          "workExperience": [{"title": "Analyst", "company": "X", "years": "2025", "description": ["SQL"]}]})
        def upload_job(self, jd, master): return f"job-{master}"
        def preview(self, master, job, language, **_):
            return TailorDraft(master, job, {"resume_preview": {"personalInfo": {"name": "Alex Muster"}}, "cover_letter": "Hello"})
        def confirm(self, draft, company, role): return f"tailored-{draft.master_id}"
        def cv_pdf(self, rid): return b"%PDF-1.7 /Type /Page"
        def letter_pdf(self, rid): return b"%PDF-1.7 /Type /Page"
        def dashboard_link(self, rid): return f"http://localhost:3000/resumes/{rid}"

    monkeypatch.setattr(orchestrator, "collect_portals", lambda client, run: asyncio.sleep(0, result=portal_jobs))
    monkeypatch.setattr(orchestrator, "collect_boards", lambda client, run: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(orchestrator, "discover", lambda client, raws: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(orchestrator, "_after_run", lambda run, notify: None)
    monkeypatch.setattr(scoring, "extract", lambda job: (JobExtractOut(german_level_required="none", must_have=["SQL"]), "fake-lite"))
    monkeypatch.setattr(scoring, "base_cv", type("C", (), {
        "__call__": staticmethod(lambda f: BaseCV(f, f"rm-{f}", f, {"personalInfo": {"name": "Alex"}})),
        "cache_clear": staticmethod(lambda: None),
    })())
    monkeypatch.setattr(scoring, "score", lambda job, ex, cv: (MatchScoreOut(score=88, reason="great fit", matched_skills=["SQL"]), "fake-flash"))
    monkeypatch.setattr(tailor, "ResumeMatcher", FakeRM)
    monkeypatch.setattr(tailor.quality_gate, "check", lambda **kw: GateResult(passed=True, hard_fail=[]))

    # 1. Run Analyst-only search
    run1 = asyncio.run(orchestrator.run_pipeline("cli", notify=False, roles=["analyst"]))
    assert run1.per_source_counts["roles"] == ["analyst"]
    with db.session() as s:
        by_title = {j.title: j for j in s.exec(select(Job)).all()}
        apps1 = s.exec(select(Application)).all()
    assert by_title["Senior Data Analyst (m/w/d)"].status == "awaiting_approval"
    assert by_title["Office Manager"].status == "filtered_out"
    # AI & Developer jobs remain 'found' (not destroyed, not tailored yet)
    assert by_title["Machine Learning Engineer"].status == "found"
    assert by_title["Backend Software Engineer"].status == "found"
    assert len(apps1) == 1 and used_families == ["analyst"]

    # 2. Next run with AI + Developer processes the remaining two with their respective Master CVs
    used_families.clear()
    monkeypatch.setattr(orchestrator, "collect_portals", lambda client, run: asyncio.sleep(0, result=[]))
    asyncio.run(orchestrator.run_pipeline("cli", notify=False, roles=["ai", "developer"]))
    with db.session() as s:
        by_title2 = {j.title: j for j in s.exec(select(Job)).all()}
    assert by_title2["Machine Learning Engineer"].status == "awaiting_approval"
    assert by_title2["Backend Software Engineer"].status == "awaiting_approval"
    assert set(used_families) == {"ai", "developer"}


def test_job_area_windows_separation_and_telegram_screens(monkeypatch, tmp_path):
    from jobagent import config
    for fname in ("rules.yaml", "resume_matcher.yaml", "search_terms.yaml"):
        (tmp_path / fname).write_text((config.CONFIG_DIR / fname).read_text())
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.load.cache_clear()

    with db.session() as s:
        for title, company, score in [
            ("Business Intelligence Analyst", "CoA", 91),
            ("AI Engineer (LLM)", "CoB", 89),
            ("Python Backend Developer", "CoC", 84),
        ]:
            j = Job(company_name=company, title=title, url=f"https://x/{company}", source="greenhouse",
                    status="scored", posted_at=NOW)
            s.add(j); s.commit(); s.refresh(j)
            s.add(Score(job_id=j.id, score=score, tier="A" if score >= 85 else "B", reason="good")); s.commit()

    all_jobs = jobs_query.query(hours=0, show="good")
    counts = jobs_query.count_by_family(all_jobs)
    assert counts == {"analyst": 1, "ai": 1, "developer": 1}
    assert [j["title"] for j in jobs_query.query(hours=0, show="good", family="analyst")] == ["Business Intelligence Analyst"]
    assert [j["title"] for j in jobs_query.query(hours=0, show="good", family="ai")] == ["AI Engineer (LLM)"]
    assert [j["title"] for j in jobs_query.query(hours=0, show="good", family="developer")] == ["Python Backend Developer"]

    # Telegram search role prompt & area-windowed browse screen
    settings_store.save_search_roles(["analyst", "ai"])
    assert settings_store.get_search_roles() == ["analyst", "ai"]
    sr_text, sr_kb = ui.search_roles_screen()
    assert "Analyst" in sr_text and "AI" in sr_text
    assert any(b.get("callback_data") == "sr:p:analyst:all" for row in sr_kb for b in row)

    br_text, br_kb = ui.browse_screen({"hours": 0, "family": "analyst"})
    assert "Analyst Window" in br_text and "Business Intelligence Analyst" in br_text
    assert "AI Engineer" not in br_text
    assert any(b.get("callback_data") == "bj:f:ai" for row in br_kb for b in row)
    config.load.cache_clear()


def test_tailor_defaults_full_and_bolder_and_settings_override(tmp_path, monkeypatch):
    from jobagent import config, settings_store, tailor
    from jobagent.bot import ui

    for fname in ("rules.yaml", "resume_matcher.yaml", "search_terms.yaml"):
        (tmp_path / fname).write_text((config.CONFIG_DIR / fname).read_text())
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.load.cache_clear()

    defaults = tailor.default_options()
    assert defaults["style"] == "full"
    assert defaults["stretch"] == "aggressive"
    assert defaults["language"] == "auto"
    assert "Full tailor" in tailor.options_text(defaults)
    assert "Bolder" in tailor.options_text(defaults)

    # Can override via Settings and persist cleanly
    st = settings_store.update_settings({
        "tailor_style": "keywords",
        "tailor_stretch": "conservative",
        "tailor_language": "de",
    })
    assert st["tailor_style"] == "keywords"
    assert st["tailor_stretch"] == "conservative"
    assert st["tailor_language"] == "de"

    updated = tailor.default_options()
    assert updated["style"] == "keywords"
    assert updated["stretch"] == "conservative"
    assert updated["language"] == "de"

    # Telegram settings screens render the new tailor defaults within 64-byte callback limits
    _, kb = ui.settings_screen(False)
    cbs = [b.get("callback_data", "") for r in kb for b in r if "callback_data" in b]
    assert "sx:tailor_style" in cbs and "sx:tailor_stretch" in cbs
    _, style_rows = ui.setting_screen("tailor_style")
    assert all(len(b.get("callback_data", "").encode()) <= 64 for r in style_rows for b in r)
    config.load.cache_clear()


def test_search_never_auto_tailors_when_pretailor_zero(tmp_path, monkeypatch):
    from jobagent import config, db, orchestrator, tailor
    from jobagent.models import Application, Job, Run

    for fname in ("rules.yaml", "resume_matcher.yaml", "search_terms.yaml"):
        (tmp_path / fname).write_text((config.CONFIG_DIR / fname).read_text())
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.load.cache_clear()

    assert config.rules()["caps"]["pretailor_top_n"] == 0

    called = []
    monkeypatch.setattr(tailor, "tailor_queued", lambda *a, **k: called.append(1) or 1)

    with db.session() as s:
        j = Job(company_name="Airbus", title="AI Product Owner", url="https://x/1", source="workday", status="queued")
        s.add(j); s.commit(); s.refresh(j)
        s.add(Application(job_id=j.id, status="queued")); s.commit()
        run = Run(trigger="manual"); s.add(run); s.commit(); s.refresh(run)

    made = orchestrator._prepare_batch(run, True, {"top_n": 0, "queued": 0})
    assert made == 0
    assert called == []
    config.load.cache_clear()


def test_ai_instruct_cv_and_letter_separately(tmp_path, monkeypatch):
    import httpx
    from jobagent import db, resume_matcher, tailor
    from jobagent.models import Application, Job

    cv_pdf_path = tmp_path / "Alex_CV_Kelvion.pdf"
    cl_pdf_path = tmp_path / "Alex_Anschreiben_Kelvion.pdf"
    cv_pdf_path.write_bytes(b"%PDF-old-cv")
    cl_pdf_path.write_bytes(b"%PDF-old-cl")

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.path == "/api/v1/resumes/rm-kelvion/ai-edit-cover-letter":
            return httpx.Response(200, json={"content": "Sehr geehrte Damen und Herren,\nauf Empfehlung von Ashank Agarwal...", "message": "ok"})
        if req.url.path == "/api/v1/resumes/rm-kelvion/ai-edit-resume":
            return httpx.Response(200, json={"resume_data": {"summary": "SAP Controlling specialist"}, "message": "ok"})
        if req.url.path == "/api/v1/resumes/rm-kelvion/pdf":
            return httpx.Response(200, content=b"%PDF-new-cv")
        if req.url.path == "/api/v1/resumes/rm-kelvion/cover-letter/pdf":
            return httpx.Response(200, content=b"%PDF-new-cl")
        if req.url.path in ("/api/v1/resumes", "/api/v1/resumes/list") or req.url.path.startswith("/api/v1/resumes/"):
            if req.url.path == "/api/v1/resumes/list":
                return httpx.Response(200, json={"data": []})
            return httpx.Response(200, json={
                "data": {
                    "title": "SAP Role",
                    "cover_letter": "Sehr geehrte Damen und Herren,\nauf Empfehlung von Ashank Agarwal...",
                    "processed_resume": {
                        "personalInfo": {"name": "Alex Muster"},
                        "summary": "SAP Controlling specialist",
                        "workExperience": [],
                        "additional": {"technicalSkills": ["SAP", "SQL"]},
                    },
                }
            })
        return httpx.Response(404)

    monkeypatch.setattr(
        tailor,
        "ResumeMatcher",
        lambda: resume_matcher.ResumeMatcher(base_url="http://rm", transport=httpx.MockTransport(handler)),
    )

    assert resume_matcher.ResumeMatcher(base_url="http://rm", transport=httpx.MockTransport(handler)).dashboard_link("rm-kelvion").endswith("/builder?id=rm-kelvion")

    with db.session() as s:
        j = Job(company_name="Kelvion", title="Inhouse Consultant SAP", url="https://x/k", source="workday", status="awaiting_approval", language="de")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(
            job_id=j.id,
            status="awaiting_approval",
            tailored_cv_path=str(cv_pdf_path),
            letter_path=str(cl_pdf_path),
            quality_report={"rm_resume_id": "rm-kelvion", "language": "de", "base_cv": "sap", "warnings": []},
        )
        s.add(a); s.commit(); s.refresh(a)
        app_id = a.id

    res_letter = tailor.ai_instruct(app_id, "letter", "Add reference name Ashank Agarwal in cover letter")
    assert res_letter["ok"] is True and res_letter["target"] == "letter"
    assert ("POST", "/api/v1/resumes/rm-kelvion/ai-edit-cover-letter") in calls
    assert ("POST", "/api/v1/resumes/rm-kelvion/ai-edit-resume") not in calls
    assert cl_pdf_path.read_bytes() == b"%PDF-new-cl"
    assert "Ashank Agarwal" in (tmp_path / "letter.txt").read_text(encoding="utf-8")

    calls.clear()
    res_cv = tailor.ai_instruct(app_id, "cv", "Emphasize SAP Controlling in summary")
    assert res_cv["ok"] is True and res_cv["target"] == "cv"
    assert ("POST", "/api/v1/resumes/rm-kelvion/ai-edit-resume") in calls
    assert ("POST", "/api/v1/resumes/rm-kelvion/ai-edit-cover-letter") not in calls
    assert cv_pdf_path.read_bytes() == b"%PDF-new-cv"





def test_sap_jobs_use_the_sap_master_and_your_choice_wins():
    from jobagent.master_select import classify_rm_master, cv_for, is_sap_job
    assert cv_for("Inhouse Consultant SAP Controlling(CO) / S/4HANA (m/w/d)").family == "sap"
    assert cv_for("SAP BW Developer").family == "sap"
    assert cv_for("Controller (m/w/d)", "SAP FI/CO " * 7).family == "sap"          # an ad mainly about SAP
    assert cv_for("Data Analyst (m/w/d)", "Power BI, SQL, some SAP BW nice to have").family == "analyst"
    assert is_sap_job("Business Analyst") is None
    assert classify_rm_master("Master CV for SAP Roles", "SAP_Master_CV.docx") == "sap"
    assert classify_rm_master("Master CV for Analyst Roles", "Alex_Muster_Master_CV.docx") == "analyst"


def test_tailor_uses_sap_master_unless_you_pick_another(monkeypatch, tmp_path):
    from jobagent import config
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "output")
    used = []
    base_payload = json.loads(FIX.read_text())

    class RM:
        def base_cv(self, family):
            used.append(family)
            return BaseCV(family, f"{family}-id", None, base_payload["data"]["processed_resume"])
        def all_facts_text(self, family): return "CV"
        def upload_job(self, jd, master): return "job"
        def preview(self, master, job, language, **_): return TailorDraft(master, job, {"resume_preview": base_payload["data"]["processed_resume"], "cover_letter": "Sehr geehrte Damen und Herren, Kelvion …"})
        def confirm(self, draft, company, role): return "rm-tailored"
        def cv_pdf(self, rid, lang=None): return b"%PDF-1.7 /Type /Page"
        def letter_pdf(self, rid, lang=None): return b"%PDF-1.7 /Type /Page"
        def dashboard_link(self, rid): return "http://rm"

    monkeypatch.setattr(tailor.quality_gate, "check", lambda **k: GateResult(passed=True))
    with db.session() as s:
        j = Job(title="Inhouse Consultant SAP Controlling(CO) / S/4HANA (m/w/d)", company_name="Kelvion", url="https://k/1",
                source="manual", source_job_id="k1", dedupe_key="k1", description=EN_JD)
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="queued"); s.add(a); s.commit(); s.refresh(a)
        tailor.tailor_one(RM(), a, j, None)
        assert used[0] == "sap" and a.quality_report["base_cv"] == "sap"
        used.clear()
        tailor.tailor_one(RM(), a, j, None, {"base_cv": "analyst"})               # your choice wins
        assert used[0] == "analyst" and a.quality_report["base_cv"] == "analyst"
