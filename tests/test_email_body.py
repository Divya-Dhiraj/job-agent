"""✉️ Email applications: a short email (motivation, value, intro call) with CV + cover letter attached; what you
saved on the card is exactly what's sent; a busy AI falls back to a short template; contact details stay local."""
from pathlib import Path

from jobagent import db
from jobagent.apply import dispatch, email_body
from jobagent.models import Application, Job


def _app(tmp_path, lang="en"):
    cv = tmp_path / "Alex_CV_ACME.pdf"; cv.write_bytes(b"%PDF"); (tmp_path / "letter.txt").write_text("Long cover letter …")
    letter = tmp_path / "Alex_Cover_Letter_ACME.pdf"; letter.write_bytes(b"%PDF")
    with db.session() as s:
        j = Job(title="Data Analyst", company_name="ACME", url="mailto:jobs@acme.com", source="t", source_job_id="e1",
                dedupe_key="e1", description="Send your application to jobs@acme.com")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="awaiting_approval", tailored_cv_path=str(cv), letter_path=str(letter),
                        quality_report={"language": lang})
        s.add(a); s.commit(); s.refresh(a)
        return a.id


def test_busy_ai_gives_short_template_and_local_signature(monkeypatch, tmp_path):
    app_id = _app(tmp_path, "de")
    monkeypatch.setattr(email_body, "run_task", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("503")))
    monkeypatch.setattr("jobagent.assistant._cv_text", lambda app, job: "CV")
    monkeypatch.setattr(email_body, "_contact", lambda: {"name": "Alex Muster", "phone": "+49 1", "email": "d@x.de", "linkedin": ""})
    m = email_body.draft(app_id)
    assert m["model"] == "template" and m["subject"] == "Bewerbung als Data Analyst"
    assert m["body"].startswith("Sehr geehrte Damen und Herren,") and "Kennenlerngespräch" in m["body"]
    assert m["body"].rstrip().endswith("d@x.de") and len(m["body"].split()) < 120


def test_approve_sends_the_email_from_the_card(monkeypatch, tmp_path):
    app_id = _app(tmp_path)
    email_body.save(app_id, {"subject": "Data Analyst – Alex Muster", "body": "Dear Hiring Team,\n\nShort and crisp.", "edited": True})
    sent = {}
    from jobagent.apply import routing
    from jobagent.tracking import gmail_client
    monkeypatch.setattr(dispatch, "channel_for", lambda *a: routing.Channel("email", "jobs@acme.com") if hasattr(routing, "Channel")
                        else type("C", (), {"kind": "email", "detail": "jobs@acme.com"})())
    monkeypatch.setattr(gmail_client, "configured", lambda: True)
    monkeypatch.setattr(gmail_client, "send", lambda to, subject, body, files: sent.update(to=to, subject=subject, body=body,
                                                                                          files=[Path(f).name for f in files]) or {"id": "1", "threadId": "t"})
    monkeypatch.setattr(gmail_client, "add_label", lambda *a: None)
    assert "Sent to jobs@acme.com" in dispatch.approve(app_id)
    assert sent == {"to": "jobs@acme.com", "subject": "Data Analyst – Alex Muster", "body": "Dear Hiring Team,\n\nShort and crisp.",
                    "files": ["Alex_CV_ACME.pdf", "Alex_Cover_Letter_ACME.pdf"]}
