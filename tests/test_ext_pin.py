"""📌 Files made in one tab are carried to every tab until you reset."""
def test_made_files_are_carried_to_every_tab_until_reset(monkeypatch, tmp_path):
    """📌 The CV made on LinkedIn goes along to the company's form (another site) until ↺; a page that clearly
    belongs to another saved job still gets that job."""
    from jobagent import db, extfill
    from jobagent.models import Application, Job
    monkeypatch.setattr(extfill, "PIN_PATH", tmp_path / "pin.json")
    monkeypatch.setattr(extfill, "OPENS", tmp_path / "opens.json")
    db.init_db()
    with db.session() as s:
        j1 = Job(source="manual", source_job_id="a", company_name="SQLI", title="Data Analyst", url="https://www.linkedin.com/jobs/view/4494616532",
                 dedupe_key="sqli|da|", title_norm="data analyst")
        j2 = Job(source="manual", source_job_id="b", company_name="ifm", title="BI Developer", url="https://jobs.ifm.com/de/job/906",
                 dedupe_key="ifm|bi|", title_norm="bi developer")
        s.add(j1); s.add(j2); s.commit()
        a1 = Application(job_id=j1.id, status="awaiting_approval"); a2 = Application(job_id=j2.id, status="awaiting_approval")
        s.add(a1); s.add(a2); s.commit()
        a1_id, a2_id = a1.id, a2.id
    assert extfill._match("https://careers.sqli.com/apply/77", "", "Apply", "")[0] is None
    extfill.pin(a1_id)
    app_id, job = extfill._match("https://careers.sqli.com/apply/77", "", "Apply", "")
    assert app_id == a1_id and job["pinned"] is True                                # carried to the company's own form
    from jobagent import phonefill
    app_id, job = extfill._match("https://jobs.ifm.com/de/job/906", "", "", "")
    assert app_id == a2_id and job["pinned"] is False                                # that page is clearly ifm's job
    extfill.unpin()
    assert extfill._match("https://careers.sqli.com/apply/77", "", "Apply", "")[0] is None
