"""Approve → email / pack paths with Gmail and Telegram replaced by recorders."""
from pathlib import Path

from jobagent import db
from jobagent.apply import dispatch, email_apply, pack
from jobagent.models import Application, Job


def make_app(tmp_path, apply_url, description, source="jsonld"):
    folder = tmp_path / "app"
    folder.mkdir()
    (folder / "CV.pdf").write_bytes(b"%PDF-1.7 /Type /Page")
    (folder / "Letter.pdf").write_bytes(b"%PDF-1.7 /Type /Page")
    (folder / "letter.txt").write_text("Sehr geehrte Damen und Herren, ...")
    with db.session() as s:
        j = Job(company_name="ACME GmbH", title="Data Analyst", url=apply_url, apply_url=apply_url,
                source=source, description=description, status="awaiting_approval")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="awaiting_approval", tailored_cv_path=str(folder / "CV.pdf"),
                        letter_path=str(folder / "Letter.pdf"), quality_report={"language": "de"})
        s.add(a); s.commit(); s.refresh(a)
        return a.id


def test_email_application_is_sent_with_attachments(tmp_path, monkeypatch):
    app_id = make_app(tmp_path, "https://acme.de/jobs/1", "Bitte senden Sie Ihre Bewerbung an jobs@acme.de")
    sent = {}
    monkeypatch.setattr("jobagent.tracking.gmail_client.configured", lambda: True)
    monkeypatch.setattr(email_apply.gmail_client, "send", lambda to, subject, body, files: sent.update(
        to=to, subject=subject, body=body, files=[Path(f).name for f in files]) or {"id": "m1", "threadId": "t1"})
    monkeypatch.setattr(email_apply.gmail_client, "add_label", lambda *a: None)
    from jobagent.apply import email_body       # the short email from the card, not the whole cover letter
    monkeypatch.setattr(email_body, "get", lambda app_id: {"subject": "Bewerbung als Data Analyst",
                                                         "body": "Sehr geehrte Damen und Herren,\n\nKurz und klar."})
    msg = dispatch.approve(app_id)
    assert "jobs@acme.de" in msg
    assert sent == {"to": "jobs@acme.de", "subject": "Bewerbung als Data Analyst",
                    "body": "Sehr geehrte Damen und Herren,\n\nKurz und klar.", "files": ["CV.pdf", "Letter.pdf"]}
    with db.session() as s:
        a = s.get(Application, app_id)
        # sent, but NOT applied: only the company's confirmation email may mark it applied
        assert a.status == "submitted" and a.gmail_thread_id == "t1" and a.follow_up_due and a.approved_at


def test_board_job_gets_a_pack_never_auto_submitted(tmp_path, monkeypatch):
    app_id = make_app(tmp_path, "https://www.linkedin.com/jobs/view/123", "Apply via LinkedIn", source="jobspy_linkedin")
    out = []
    monkeypatch.setattr(pack.notify, "send", lambda text, buttons=None: out.append((text, buttons)))
    monkeypatch.setattr(pack.notify, "send_file", lambda p, caption="": out.append(("file", Path(p).name)))
    assert dispatch.approve(app_id) == "📦 Pack sent."
    text, buttons = out[0]
    assert "linkedin.com/jobs/view/123" in text and "Salary expectation" in text and "Sehr geehrte" in text
    flat = [b for row in buttons for b in row]
    assert any(b.get("url") == "https://www.linkedin.com/jobs/view/123" for b in flat)       # open the page
    assert any(b.get("callback_data") == f"ma:{app_id}" for b in flat)                        # "I submitted it"
    assert any(b.get("callback_data") == f"fa:{app_id}" for b in flat)                        # answers to copy
    assert ("file", "CV.pdf") in out and ("file", "Letter.pdf") in out
    with db.session() as s:
        assert s.get(Application, app_id).status == "approved"       # waits for "Mark applied"
    assert "confirmation email" in dispatch.mark_submitted_manual(app_id)
    with db.session() as s:
        assert s.get(Application, app_id).status == "submitted"           # never "applied" by hand


def test_cannot_approve_twice(tmp_path, monkeypatch):
    app_id = make_app(tmp_path, "https://www.linkedin.com/jobs/view/9", "x", source="jobspy_linkedin")
    monkeypatch.setattr(pack.notify, "send", lambda *a, **k: None)
    monkeypatch.setattr(pack.notify, "send_file", lambda *a, **k: None)
    dispatch.approve(app_id)
    assert dispatch.approve(app_id).startswith("Already")


def test_answers_to_copy_work_for_packs_without_prefill(tmp_path, monkeypatch):
    app_id = make_app(tmp_path, "https://www.linkedin.com/jobs/view/7", "x", source="jobspy_linkedin")
    monkeypatch.setattr(dispatch, "_person", lambda: {"first_name": "Alex", "last_name": "Muster",
                                                       "email": "alex.muster@example.com", "linkedin": "linkedin.com/in/x"})
    text = dispatch.filled_answers_text(app_id)
    assert "alex.muster@example.com" in text and "Alex" in text and "opens empty" in text
    with db.session() as s:
        a = s.get(Application, app_id); j = s.get(Job, a.job_id)
    from jobagent import remote
    monkeypatch.setattr(remote, "url", lambda: None)
    labels = [b["text"] for row in dispatch.form_buttons(a, j) for b in row]
    assert labels[1] == "🖥 Try pre-filling on my Mac" and "📋 Answers to copy" in labels and "📱 Open empty form on phone" in labels
    assert labels[0] == "📲 Open on Mac, finish from phone"
    monkeypatch.setattr(remote, "url", lambda: "https://mac.tail.ts.net")
    first = dispatch.form_buttons(a, j)[0][0]
    assert first == {"text": "📱 Fill on phone (pre-filled)", "web_app": {"url": f"https://mac.tail.ts.net/live/{app_id}"}}
