"""✉️ Email the recruiter: the right contacts, a fresh draft, sent only once and only on Send — with CV + letter."""
from types import SimpleNamespace as NS

import pytest

from jobagent import db
from jobagent.apply import recruiter_email
from jobagent.models import Application, Event, Job

AD = """Fragen beantwortet Ihnen gern Ihre Ansprechpartnerin Frau Anna Müller (Recruiting), anna.mueller@acme.de.
Bewerbungen bitte an karriere@acme.de. Datenschutz: datenschutz@acme.de.
Accommodation requests: accommodationsatMKS@mksinst.com
Head of Data Analytics: Max Kurz – max.kurz@acme.de"""


def test_contacts_people_first_and_never_wrong_inboxes():
    found = recruiter_email.contacts(NS(description=AD), None)
    assert [c["email"] for c in found] == ["anna.mueller@acme.de", "max.kurz@acme.de", "karriere@acme.de"]
    assert found[0]["name"] == "Anna Müller" and found[1]["role"] == "Head of Data Analytics" and found[2]["kind"] == "team"
    assert recruiter_email.contacts(NS(description="Contact: privacy@x.com, noreply@x.com, info@x.com"), None) == []


@pytest.fixture
def app(tmp_path, monkeypatch):
    for n in ("CV.pdf", "Letter.pdf"):
        (tmp_path / n).write_bytes(b"%PDF-1.4")
    (tmp_path / "letter.txt").write_text("Sehr geehrte Frau Müller, ... my cover letter", encoding="utf-8")
    with db.session() as s:
        j = Job(title="Data Analyst", company_name="Acme", url="https://acme.de/j/1", source="x", source_job_id="1",
                dedupe_key="1", description=AD)
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="submitted", channel="pack", tailored_cv_path=str(tmp_path / "CV.pdf"),
                        letter_path=str(tmp_path / "Letter.pdf"), quality_report={"language": "de"})
        s.add(a); s.commit(); s.refresh(a)
    monkeypatch.setattr("jobagent.assistant._cv_text", lambda app, job: "CV: Amazon BI, 10 marketplaces")
    monkeypatch.setattr(recruiter_email, "_contact", lambda: {"name": "Alex Muster", "phone": "+49 1", "email": "d@x.de", "linkedin": ""})
    return a.id


def test_draft_then_send_once(app, monkeypatch):
    seen = {}

    def run(task, prompt, schema, system=None):
        seen["prompt"], seen["system"] = prompt, system
        return schema(subject="Dashboards, die Entscheidungen beschleunigen", body="Hook.\n\nWert.\n\nAuch über das Portal beworben."), "fake"
    monkeypatch.setattr(recruiter_email, "run_task", run)
    e = recruiter_email.get(app)
    assert e["to"] == "anna.mueller@acme.de" and e["body"].startswith("Guten Tag Anna Müller,")
    assert "Alex Muster" in e["body"] and "+49 1" not in seen["prompt"]            # signature added locally
    assert "my cover letter" in seen["prompt"] and "don't repeat" in seen["prompt"]
    assert "portal" in seen["system"] and "15-minute" in seen["system"]
    assert e["attachments"] == ["CV.pdf", "Letter.pdf"]

    sent = []
    monkeypatch.setattr("jobagent.tracking.gmail_client.send", lambda to, subj, body, files: sent.append((to, subj, files)) or {"id": "m1"})
    monkeypatch.setattr("jobagent.tracking.gmail_client.add_label", lambda *a: None)
    monkeypatch.setattr("jobagent.tailor.sync_from_resume_matcher", lambda app_id: True)
    recruiter_email.save(app, "max.kurz@acme.de", "Kurz & konkret", "Guten Tag Max Kurz,\n\nText.")
    r = recruiter_email.send(app)
    assert "Sent" in r["message"] and sent[0][0] == "max.kurz@acme.de" and sent[0][1] == "Kurz & konkret"
    assert [f.split("/")[-1] for f in sent[0][2]] == ["CV.pdf", "Letter.pdf"]
    with pytest.raises(ValueError, match="Already sent"):
        recruiter_email.send(app)                                                     # never twice
    with db.session() as s:
        from sqlmodel import select
        assert s.exec(select(Event).where(Event.application_id == app, Event.type == "outreach")).first()
