"""Role assistant, form-question answering flow, company groups, confirmed-only applications."""
import asyncio

import pytest
from sqlmodel import select

from jobagent import assistant, companies, db
from jobagent.apply import dispatch
from jobagent.bot import ui
from jobagent.models import Application, Company, Job


@pytest.fixture
def app_id(tmp_path):
    with db.session() as s:
        j = Job(company_name="ACME", title="Data Analyst", url="https://jobs.lever.co/acme/1", source="lever",
                description="We need SQL and Power BI.", status="approved")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="approved", channel="form", tailored_cv_path=str(tmp_path / "cv.pdf"),
                        quality_report={"base_cv": "analyst"})
        s.add(a); s.commit(); s.refresh(a)
        return a.id


def test_role_answer_prompt_is_grounded(app_id, monkeypatch):
    seen = {}
    monkeypatch.setattr(assistant, "_cv_text", lambda app, job: "BI Engineer at Amazon; SQL; Power BI dashboards")
    def fake_run(task, prompt, schema, system=None):
        seen.update(task=task, prompt=prompt, system=system)
        return assistant.RoleAnswer(answer="I built Power BI dashboards with SQL at Amazon."), "fake"
    monkeypatch.setattr(assistant, "run_task", fake_run)
    out = assistant.answer(app_id, "Why are you a good fit?", style="short")
    assert out.answer.startswith("I built") and seen["task"] == "role_answer"
    assert "<untrusted source=\"form_question\">" in seen["prompt"] and "<untrusted source=\"job_ad\">" in seen["prompt"]
    assert "never invent" in seen["system"] and "shorter" in seen["prompt"].lower()


def test_free_text_detection():
    assert assistant.is_free_text("Why do you want to work at ACME?")
    assert assistant.is_free_text("Describe a project where you used SQL")
    assert not assistant.is_free_text("Name") and not assistant.is_free_text("Phone number")


def test_answering_flow_saves_role_answer_and_refills(app_id, monkeypatch, tmp_path):
    monkeypatch.setattr(dispatch, "PENDING_Q", tmp_path / "pending.json")
    refills = []
    monkeypatch.setattr(dispatch, "refill", lambda aid: refills.append(aid) or {"unknown_required": []})
    dispatch._remember_question("k1", app_id, "Why do you want to work at ACME?", draft="Because of data.", message_id=11)
    dispatch._remember_question("k2", app_id, "Notice period?", message_id=12)
    first = dispatch.use_draft("k1")
    assert first["remaining"] == 1 and not first["refilled"] and refills == []
    saved = []
    monkeypatch.setattr(dispatch.answers, "save_custom_answer", lambda q, a: saved.append((q, a)))
    second = dispatch.answer_pending(12, "4 weeks")
    assert second["remaining"] == 0 and second["refilled"] and refills == [app_id]
    assert saved == [("Notice period?", "4 weeks")]                  # simple fact -> general answer bank
    with db.session() as s:
        qa = s.get(Application, app_id).quality_report["form_answers"]
    assert qa == {"Why do you want to work at ACME?": "Because of data."}   # free text -> this job only
    assert dispatch.answer_pending(12, "again") is None               # already answered


def test_company_groups_and_screen():
    with db.session() as s:
        s.add(Company(name="Siemens", name_norm="siemens", category="dax", status="active", ats_type="avature"))
        s.add(Company(name="Tiny GmbH", name_norm="tiny", category="discovered", status="board_only"))
        s.commit()
    keys = [k for k, _, _ in companies.grouped()]
    assert keys.index("dax") < keys.index("discovered")
    text, kb = ui.companies_screen()
    assert "DAX 40: <b>1</b> direct / 1" in text and any(b.get("callback_data") == "co:add" for row in kb for b in row)
    text, _ = ui.company_group("dax", 0)
    assert "✅ Siemens" in text


def test_add_by_name_records_company_without_portal(monkeypatch):
    async def no_portal(*a, **k):
        return None
    monkeypatch.setattr(companies, "detect", no_portal)
    c, direct = asyncio.run(companies.add_by_name("Brand New AG"))
    assert not direct and c.status == "board_only" and c.category == "mine"


def test_applications_view_only_confirmed(app_id):
    from fastapi.testclient import TestClient
    from jobagent.ui.server import app as web
    with db.session() as s:
        a = s.get(Application, app_id); a.status = "applied"; s.add(a); s.commit()
    client = TestClient(web, base_url="http://127.0.0.1:8765")
    r = client.get("/api/applications").json()
    assert r["confirmed"] == [] and [x["id"] for x in r["waiting"]] == [app_id]
    with db.session() as s:
        a = s.get(Application, app_id); a.status = "received"; s.add(a); s.commit()
    r = client.get("/api/applications").json()
    assert [x["id"] for x in r["confirmed"]] == [app_id] and r["waiting"] == []


@pytest.mark.parametrize("q,free", [("Notice period?", False), ("What are your salary expectations?", False),
                                    ("Are you willing to relocate?", False), ("Why Statista?", True),
                                    ("Please describe your experience with dbt and Airflow", True),
                                    ("Is there anything else you would like us to know about you?", True)])
def test_fact_vs_free_text(q, free):
    assert assistant.is_free_text(q) is free


def test_every_app_endpoint_exists():
    """Guards against endpoints being dropped by accident (the /api/try regression)."""
    from jobagent.ui.server import app as web
    paths = {r.path for r in web.routes}
    for p in ["/api/status", "/api/queue", "/api/applications", "/api/jobs", "/api/jobs/{job_id}/prepare", "/api/try",
              "/api/companies", "/api/companies/add", "/api/settings", "/api/answers", "/api/telegram/pair", "/api/gmail",
              "/live/{app_id}", "/api/live/{app_id}", "/api/live/{app_id}/start", "/api/live/{app_id}/frame",
              "/api/live/{app_id}/cmd", "/api/live/{app_id}/draft", "/api/live/{app_id}/done"]:
        assert p in paths, p


def test_i_already_applied_button(app_id):
    """'✅ I already applied' moves a waiting application to confirmed (no email needed); undo moves it back."""
    from fastapi.testclient import TestClient
    from jobagent.ui.server import app as web
    with db.session() as s:
        a = s.get(Application, app_id); a.status = "submitted"; s.add(a); s.commit()
    client = TestClient(web, base_url="http://127.0.0.1:8765")
    hdr = {"X-JobAgent": "1"}
    assert "confirmed" in client.post(f"/api/app/{app_id}/status", json={"status": "received"}, headers=hdr).json()["message"]
    r = client.get("/api/applications").json()
    assert [x["id"] for x in r["confirmed"]] == [app_id]
    client.post(f"/api/app/{app_id}/status", json={"status": "submitted"}, headers=hdr)
    assert [x["id"] for x in client.get("/api/applications").json()["waiting"]] == [app_id]
    assert client.post(f"/api/app/{app_id}/status", json={"status": "approved"}, headers=hdr).status_code == 400
