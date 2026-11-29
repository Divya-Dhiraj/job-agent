"""🕘 Recent & search: what you opened / acted on comes first; search finds any job or application by words."""
from jobagent import db, recent
from jobagent.models import Application, Job, Score


def _job(title, company, status="scored", **kw):
    with db.session() as s:
        j = Job(title=title, company_name=company, url=f"https://x/{title}", source="t", source_job_id=title, dedupe_key=title,
                status=status, location="Berlin", **kw)
        s.add(j); s.commit(); s.refresh(j)
        return j


def test_recent_and_search():
    a = _job("Data Analyst", "ACME")
    b = _job("BI Developer", "Beta GmbH", status="awaiting_approval")
    c = _job("Office Manager", "Gamma")
    with db.session() as s:
        app = Application(job_id=b.id, status="awaiting_approval"); s.add(app)
        s.add(Score(job_id=a.id, score=88, tier="A")); s.commit(); s.refresh(app)
    recent.note(a.id, None, "opened")
    recent.note(None, app.id, "approve")
    recent.note(a.id, None, "opened")                     # same action again within 10 min → one row
    r = recent.recent()
    assert [x["title"] for x in r] == ["Data Analyst", "BI Developer"]   # most recent first, one row per job
    assert r[1]["where"] == "review" and r[1]["last"]["action"] == "approved" and r[0]["can_prepare"]
    s1 = recent.search("analyst acme")
    assert [x["title"] for x in s1] == ["Data Analyst"] and s1[0]["tier"] == "A"
    assert [x["title"] for x in recent.search("berlin")][:2] == ["Data Analyst", "BI Developer"]   # touched ones first
    assert recent.search("manager")[0]["title"] == "Office Manager"
    assert recent.search("") == recent.recent()
