"""💬 Dashboard agent: edits are proposals until Apply; only exact passages change; new terms are flagged."""
import pytest

from jobagent import dash_agent, jd_match
from jobagent.dash_agent import AgentOut, Change

PROCESSED = {"personalInfo": {"name": "Alex", "email": "x@y.z"}, "summary": "BI developer with SQL and Power BI.",
             "workExperience": [{"title": "BI Engineer", "company": "Amazon", "years": "2025", "description":
                                 ["Built QuickSight dashboards for 200 stakeholders.", "Automated ETL with Python."]}],
             "sectionMeta": [{"key": "summary", "displayName": "Summary", "order": 1, "isVisible": True},
                             {"key": "workExperience", "displayName": "Experience", "order": 2, "isVisible": True}]}
LETTER = "Alex\nStraße 1\n\nDear Hiring Team,\n\nI build dashboards. I love data.\n\nBest regards\nAlex"


@pytest.fixture
def focus(monkeypatch):
    f = {"job_id": 1, "app_id": 7, "title": "Analyst", "company": "Acme", "location": "Berlin", "status": "awaiting_approval",
         "score": "80 (A)", "missing_skills": [], "ad": "We need SQL.", "rm_id": "rm1", "processed": PROCESSED,
         "letter_full": LETTER, "letter": jd_match._strip_contact(LETTER), "family": "analyst", "language": "en",
         "cv": jd_match.cv_text(jd_match.cv_sections(PROCESSED)), "cv_kind": "tailored CV for this job"}
    monkeypatch.setattr(dash_agent, "_focus", lambda job_id, app_id: f)
    monkeypatch.setattr(dash_agent, "_facts", lambda app_id: {"profile": {}, "saved_answers": {}})
    return f


def fake(monkeypatch, out, seen=None):
    def run(task, prompt, schema, system=None):
        if seen is not None:
            seen["prompt"] = prompt
        return out, "fake"
    monkeypatch.setattr(dash_agent, "run_task", run)


def test_edits_are_proposed_then_applied(focus, monkeypatch):
    seen = {}
    fake(monkeypatch, AgentOut(reply="Shortened.", cv_changes=[
        Change(find="Automated ETL with Python.", replace="Automated ETL pipelines in Python and Snowflake."),
        Change(find="text that isn't there", replace="x")],
        letter_changes=[Change(find="I love data.", replace="")]), seen)
    from jobagent import quality_gate
    monkeypatch.setattr("jobagent.resume_matcher.ResumeMatcher.all_facts_text", lambda self, fam: "SQL Power BI Python ETL QuickSight Amazon")
    r = dash_agent.ask("tighten it", "review", "screen", 1, 7)
    assert "x@y.z" not in seen["prompt"] and "Straße 1" not in seen["prompt"]          # no contact details
    p = r["proposal"]
    assert [c["where"] for c in p["changes"]] == ["CV", "Cover letter"]
    assert "snowflake" in p["warnings"][0].lower()                                       # not in your CVs → flagged
    assert "couldn't find 1" in r["reply"]
    assert PROCESSED["workExperience"][0]["description"][1] == "Automated ETL with Python."   # nothing changed yet

    calls = []

    class FakeHTTP:
        def patch(self, url, json):
            calls.append((url, json))
            class R:
                def raise_for_status(self): pass
            return R()

    class FakeRM:
        http = FakeHTTP()
    monkeypatch.setattr("jobagent.resume_matcher.ResumeMatcher", lambda *a, **k: FakeRM())
    monkeypatch.setattr("jobagent.tailor.sync_from_resume_matcher", lambda app_id: True)
    monkeypatch.setattr("jobagent.tailor.recheck_cv", lambda app_id: {"message": "checked"})
    res = dash_agent.apply(p["id"])
    assert res["ok"] and "checked" in res["message"]
    cv_call, letter_call = calls
    assert cv_call[0] == "/api/v1/resumes/rm1"
    assert cv_call[1]["workExperience"][0]["description"] == ["Built QuickSight dashboards for 200 stakeholders.",
                                                               "Automated ETL pipelines in Python and Snowflake."]
    assert cv_call[1]["personalInfo"] == PROCESSED["personalInfo"]
    assert "I love data." not in letter_call[1]["content"] and "I build dashboards." in letter_call[1]["content"]
    assert dash_agent.apply(p["id"])["ok"] is False                                      # one Apply per proposal


def test_answers_documents_and_private_saves(focus, monkeypatch, tmp_path):
    from jobagent import ext_chat
    from jobagent.ext_chat import NewDocument
    monkeypatch.setattr(ext_chat, "CHAT_DIR", tmp_path)
    fake(monkeypatch, AgentOut(reply="Here you go.", document=NewDocument(title="Follow-up", filename="Follow up Acme", body="Dear team,\n\nThanks."),
                               save_answer=dash_agent.SaveAnswer(question="Home address", answer="Somewhere 1")))
    r = dash_agent.ask("write a follow-up and remember my address", "review", "", 1, 7)
    assert r["document"]["url"] == "/api/agent/doc/Follow_up_Acme.pdf" and (tmp_path / "Follow_up_Acme.pdf").exists()
    assert "saved" not in r and "private" in r["reply"]
    assert "proposal" not in r


def test_jd_match_only_highlights_real_cv_text(monkeypatch):
    out = jd_match.MatchOut(terms=[
        jd_match.Term(jd="SQL", status="missing", cv=[]),                                 # in the CV → corrected to same
        jd_match.Term(jd="Tableau", status="related", cv=["Power BI", "Looker"], why="another BI tool"),
        jd_match.Term(jd="Kubernetes", status="same", cv=["k8s clusters"]),               # quoted text not in CV
        jd_match.Term(jd="HL7", status="missing", cv=["SQL"])])
    monkeypatch.setattr(jd_match, "run_task", lambda *a, **k: (out, "fake"))
    r = jd_match.match(PROCESSED, "We need SQL, Tableau, Kubernetes and HL7.")
    t = {x["jd"]: x for x in r["terms"]}
    assert t["SQL"]["status"] == "same" and "SQL" in t["SQL"]["cv"]
    assert t["Tableau"]["cv"] == ["Power BI"] and t["Tableau"]["status"] == "related"
    assert t["Kubernetes"]["unverified"] and t["Kubernetes"]["cv"] == []
    assert t["HL7"]["cv"] == []
    assert r["stats"] == {"same": 2, "related": 1, "missing": 1, "pct": 62}
    assert [s["heading"] for s in r["sections"]] == ["Summary", "Experience"]
