"""Gmail reply tracking + follow-ups with fake emails (no Gmail, no LLM)."""
import base64
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from jobagent import db
from jobagent.models import Application, Company, Event, Job
from jobagent.schemas import FollowupDraft, ReplyClass
from jobagent.tracking import followups, gmail_poll

NOW = datetime.now(timezone.utc)


def msg(mid, sender, subject, body, thread="t-x"):
    data = base64.urlsafe_b64encode(body.encode()).decode()
    return {"id": mid, "threadId": thread, "labelIds": [], "payload": {
        "mimeType": "text/plain", "body": {"data": data},
        "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject},
                    {"name": "Date", "value": "Mon, 23 Nov 2026 10:00:00 +0100"}]}}


def setup_app(applied_days_ago=3, thread=None):
    with db.session() as s:
        s.add(Company(name="ACME GmbH", name_norm="acme", website="acme.de"))
        j = Job(company_name="ACME GmbH", title="Data Analyst (m/w/d)", url="https://acme.de/j/1", source="personio", status="applied")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="submitted", channel="email", gmail_thread_id=thread,
                        applied_at=NOW - timedelta(days=applied_days_ago),
                        follow_up_due=NOW - timedelta(days=applied_days_ago) + timedelta(days=14))
        s.add(a); s.commit(); s.refresh(a)
        return a.id


def patch(monkeypatch, messages, category, sent):
    monkeypatch.setattr(gmail_poll.gmail_client, "configured", lambda: True)
    monkeypatch.setattr(gmail_poll.gmail_client, "search", lambda q, n: [{"id": m["id"]} for m in messages])
    monkeypatch.setattr(gmail_poll.gmail_client, "get_message", lambda mid: next(m for m in messages if m["id"] == mid))
    monkeypatch.setattr(gmail_poll.gmail_client, "add_label", lambda mid, name: sent.append(("label", mid, name)))
    monkeypatch.setattr(gmail_poll, "run_task", lambda task, prompt, schema, system=None:
                        (ReplyClass(category=category, summary="s", interview_datetime="2026-12-01T10:00:00+01:00"
                                    if category == "interview" else None), "fake"))
    monkeypatch.setattr(gmail_poll.notify, "send", lambda text, buttons=None: sent.append(("tg", text, buttons)))


def test_rejection_from_ats_updates_status(monkeypatch):
    app_id = setup_app()
    sent = []
    patch(monkeypatch, [msg("m1", "ACME Recruiting <no-reply@acme.jobs.personio.de>", "Ihre Bewerbung als Data Analyst",
                            "Leider müssen wir Ihnen mitteilen ... ACME GmbH")], "rejection", sent)
    assert gmail_poll.poll()["matched"] == 1
    with db.session() as s:
        a = s.get(Application, app_id)
        assert a.status == "rejected" and s.exec(select(Event)).one().type == "rejection"
    assert ("label", "m1", "Jobs/Rejected") in sent and any(x[0] == "tg" for x in sent)
    assert gmail_poll.poll()["checked"] == 0   # remembered locally, not re-processed


def test_interview_alert_has_prep_and_calendar_buttons(monkeypatch):
    app_id = setup_app(thread="t-1")
    sent = []
    patch(monkeypatch, [msg("m2", "jane@other-domain.com", "Re: Application", "Can we talk on Dec 1?", thread="t-1")], "interview", sent)
    gmail_poll.poll()
    with db.session() as s:
        assert s.get(Application, app_id).status == "interview"
    tg = [x for x in sent if x[0] == "tg"][0]
    labels = [b["callback_data"] for row in tg[2] for b in row]
    assert labels == [f"prep:{app_id}", f"cal:{app_id}"]


def test_unrelated_newsletter_is_ignored(monkeypatch):
    setup_app()
    sent = []
    patch(monkeypatch, [msg("m3", "news@shop.example", "Black Friday deals", "50% off everything")], "other", sent)
    assert gmail_poll.poll()["matched"] == 0 and sent == []


def test_followup_after_14_days_and_ghosted_after_30(monkeypatch):
    early = setup_app(applied_days_ago=15)
    sent = []
    monkeypatch.setattr(followups, "run_task", lambda *a, **k: (FollowupDraft(subject="Follow-up", body="Hello"), "fake"))
    monkeypatch.setattr(followups.notify, "send", lambda text, buttons=None: sent.append(buttons))
    monkeypatch.setattr(followups.gmail_client, "configured", lambda: False)
    assert followups.check() == {"drafted": 1, "ghosted": 0}
    assert sent[0][0][0]["callback_data"] == f"followup:{early}"
    with db.session() as s:
        a = s.get(Application, early)
        a.applied_at = NOW - timedelta(days=31)
        s.add(a); s.commit()
    assert followups.check()["ghosted"] == 1


def test_confirmation_email_is_what_marks_applied(monkeypatch):
    app_id = setup_app()
    sent = []
    patch(monkeypatch, [msg("m9", "ACME Recruiting <no-reply@acme.jobs.personio.de>", "Thank you for your application",
                            "We have received your application for Data Analyst at ACME GmbH.")], "received", sent)
    gmail_poll.poll()
    with db.session() as s:
        assert s.get(Application, app_id).status == "received"            # = ✅ applied (confirmed by email)
    assert any("Applied — confirmation received" in x[1] for x in sent if x[0] == "tg")
