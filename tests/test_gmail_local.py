"""Confirmation / rejection / interview emails are recognised without the AI, so a busy AI never hides them."""
from jobagent.tracking import gmail_poll


def test_local_classification():
    c = gmail_poll.classify_local
    assert c("Thank You for Applying with MKS!", "Your application for Business Analyst has been received.").category == "received"
    assert c("Eingangsbestätigung", "Ihre Bewerbung ist bei uns eingegangen.").category == "received"
    assert c("Your application", "Thank you for your interest. Unfortunately we decided to move forward with other candidates.").category == "rejection"
    assert c("Einladung zum Vorstellungsgespräch", "Wir möchten Sie kennenlernen.").category == "interview"
    assert c("Job alert: 20 new jobs", "See jobs matching Data Analyst") is None


def test_busy_ai_does_not_hide_a_confirmation(monkeypatch):
    from jobagent import db
    from jobagent.models import Application, Job
    with db.session() as s:
        j = Job(title="Business Analyst (w/m/d)", company_name="MKS", url="u", source="t", source_job_id="mks", dedupe_key="mks")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="approved"); s.add(a); s.commit(); s.refresh(a)
    msg = {"id": "m1", "threadId": "t1", "payload": {}}
    monkeypatch.setattr(gmail_poll.gmail_client, "header", lambda m, h: {"Subject": "Thank You for Applying with MKS!",
                        "From": "mksinst@myworkday.com", "Date": "Tue, 24 Nov 2026 20:58:00 +0100"}.get(h, ""))
    monkeypatch.setattr(gmail_poll.gmail_client, "body_text", lambda m: ("Your application for Business Analyst (w/m/d) has been received.", ""))
    monkeypatch.setattr(gmail_poll.gmail_client, "add_label", lambda *a: None)
    monkeypatch.setattr(gmail_poll, "run_task", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("gemini unavailable (HTTP 503)")))
    monkeypatch.setattr(gmail_poll.notify, "send", lambda *a, **k: None)
    gmail_poll.handle(msg, a, j)
    with db.session() as s:
        assert s.get(Application, a.id).status == "received"
