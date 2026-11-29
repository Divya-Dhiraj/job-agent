"""Edits saved in Resume Matcher show up in Job Agent: when the CV content (or the CV format) changed, the PDFs are
downloaded again and the "not in your CV" check is redone; nothing happens when nothing changed."""
from jobagent import db, tailor
from jobagent.models import Application, Job


def test_refresh_only_when_resume_matcher_changed(monkeypatch, tmp_path):
    cv = tmp_path / "CV.pdf"; cv.write_bytes(b"old")
    with db.session() as s:
        j = Job(title="Analyst", company_name="ACME", url="u", source="t", source_job_id="s1", dedupe_key="s1")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="awaiting_approval", tailored_cv_path=str(cv), quality_report={"rm_resume_id": "r1"})
        s.add(a); s.commit(); s.refresh(a)
    content = {"v": "first"}
    synced, rechecked = [], []

    class RM:
        def get_resume(self, rid): return {"processed_resume": {"summary": content["v"]}, "cover_letter": "x"}
    monkeypatch.setattr(tailor, "ResumeMatcher", RM)
    monkeypatch.setattr(tailor, "sync_from_resume_matcher", lambda app_id: synced.append(app_id) or True)
    monkeypatch.setattr(tailor, "recheck_cv", lambda app_id: rechecked.append(app_id))
    assert tailor.refresh_if_changed(a.id, min_gap_s=0) is False and synced == [a.id]   # first look: remember it
    assert tailor.refresh_if_changed(a.id, min_gap_s=0) is False and synced == [a.id]   # unchanged: nothing
    content["v"] = "edited in Resume Matcher"
    assert tailor.refresh_if_changed(a.id, min_gap_s=0) is True and synced == [a.id, a.id] and rechecked == [a.id]
    with db.session() as s:
        assert s.get(Application, a.id).quality_report.get("rm_edited_at")


def test_format_only_change_skips_the_text_check(monkeypatch, tmp_path):
    """Changing the CV format lays the PDFs out again but doesn't redo the "not in your CV" check (same words)."""
    from jobagent import cv_format
    cv = tmp_path / "CV.pdf"; cv.write_bytes(b"old")
    with db.session() as s:
        j = Job(title="Analyst", company_name="ACME", url="u", source="t", source_job_id="s2", dedupe_key="s2")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="awaiting_approval", tailored_cv_path=str(cv), quality_report={"rm_resume_id": "r2"})
        s.add(a); s.commit(); s.refresh(a)
    fmt = {"template": "swiss-single"}
    synced, rechecked = [], []

    class RM:
        def get_resume(self, rid): return {"processed_resume": {"summary": "same words"}, "cover_letter": "x"}
    monkeypatch.setattr(tailor, "ResumeMatcher", RM)
    monkeypatch.setattr(cv_format, "params", lambda f=None: dict(fmt))
    monkeypatch.setattr(tailor, "sync_from_resume_matcher", lambda app_id: synced.append(app_id) or True)
    monkeypatch.setattr(tailor, "recheck_cv", lambda app_id: rechecked.append(app_id))
    tailor.refresh_if_changed(a.id, min_gap_s=0)                      # first look
    fmt["template"] = "modern"                                         # you picked another template
    assert tailor.refresh_if_changed(a.id, min_gap_s=0) is True
    assert len(synced) == 2 and rechecked == []                        # new PDFs, no text check
