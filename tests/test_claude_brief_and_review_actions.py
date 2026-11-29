"""🤖 Claude brief + Review actions in any state (remove while the CV is still being made)."""
import json
from pathlib import Path

from jobagent import claude_brief, db, tailor
from jobagent.apply import dispatch
from jobagent.models import AnswerBankLog, Application, Job


def test_brief_has_details_answers_rules_and_respects_private(monkeypatch):
    from types import SimpleNamespace as NS
    bank = NS(phone="+49 1", street_address="Musterweg 1", postal_code="12345", city="Musterstadt", nationality="Indian",
              work_permit="Unrestricted", needs_visa_sponsorship=False, earliest_start="Immediately", notice_period="none",
              salary=NS(expected_eur_gross_year=60000, negotiable=True), willing_to_relocate=True, remote_preference="any",
              weekly_hours=40, drivers_license=False, how_did_you_hear_default="Company careers page",
              links={"linkedin": "https://linkedin.com/in/x"},
              custom={"Anrede": "Frau", "Date of birth": "10.09.1998", "Desired salary": "65000", "Dargestellte Zeichen": "AB12"})
    monkeypatch.setattr(claude_brief, "_bank", lambda: bank)
    monkeypatch.setattr(claude_brief, "_person", lambda: {"first_name": "Alex", "last_name": "Muster", "email": "d@x.de"})
    monkeypatch.setattr(claude_brief.extfill, "_saved", lambda app_id: dict(bank.custom))
    monkeypatch.setattr(claude_brief, "_cv_text", lambda app_id: ("Master CV", "EXPERIENCE\nBI Engineer — Amazon"))
    with db.session() as s:
        s.add(AnswerBankLog(question="Search…", answer="gta 6")); s.add(AnswerBankLog(question="Hobby", answer="Chess")); s.commit()
    t = claude_brief.build()
    for want in ("Name: Alex Muster", "Phone: +49 1", "Anrede / salutation: Frau", "Salary expectation (EUR gross / year): 60000",
                 "- Hobby: Chess", "BI Engineer — Amazon", "Do NOT press the final Submit", "Prefer not to say"):
        assert want in t, want
    assert "65000" not in t and "AB12" not in t and "gta 6" not in t, [l for l in t.splitlines() if "65000" in l or "AB12" in l or "gta" in l]
    p = claude_brief.build(private=False)
    assert "+49 1" not in p and "Musterweg" not in p and "10.09.1998" not in p
    assert claude_brief.prompt(leftovers=["Reisebereitschaft"]).startswith("Please fill the job application form")


def test_remove_in_any_state_and_a_late_cv_doesnt_bring_it_back(tmp_path, monkeypatch):
    with db.session() as s:
        j = Job(title="Analyst", company_name="Acme", url="https://a/1", source="x", source_job_id="1", dedupe_key="1")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="queued"); s.add(a); s.commit(); s.refresh(a)
    assert "Removed" in dispatch.remove(a.id)
    with db.session() as s:
        assert s.get(Application, a.id).status == "removed" and s.get(Job, j.id).status == "scored"
    # the CV that was still being made finishes now: the card must not come back
    from jobagent.quality_gate import GateResult
    from jobagent.resume_matcher import BaseCV, TailorDraft
    data = json.loads((Path(__file__).parent / "fixtures" / "resume_matcher" / "resume.json").read_text())["data"]["processed_resume"]

    class RM:
        def base_cv(self, f): return BaseCV(f, "id", None, data)
        def all_facts_text(self, f): return "CV"
        def upload_job(self, jd, m): return "job"
        def preview(self, m, j, l, **_): return TailorDraft(m, j, {"resume_preview": data, "cover_letter": "Dear Acme"})
        def confirm(self, d, c, r): return "rm"
        def cv_pdf(self, rid, lang=None): return b"%PDF-1.7 /Type /Page"
        def letter_pdf(self, rid, lang=None): return b"%PDF-1.7 /Type /Page"
        def dashboard_link(self, rid): return "http://rm"
    from jobagent import config
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(tailor.quality_gate, "check", lambda **k: GateResult(passed=True))
    with db.session() as s:
        app_, job_ = s.get(Application, a.id), s.get(Job, j.id)
        app_.status = "queued"                     # what the worker loaded before you removed it
        tailor.tailor_one(RM(), app_, job_, None)
        assert app_.status == "removed"
