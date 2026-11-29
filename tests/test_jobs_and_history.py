from datetime import datetime, timedelta, timezone

from jobagent import db, history, jobs_query
from jobagent.models import Job, Score

NOW = datetime.now(timezone.utc)


def _job(title, company, hours_ago, score=None, tier=None, status="scored", source="greenhouse"):
    with db.session() as s:
        j = Job(company_name=company, title=title, url=f"https://x/{title}", source=source, status=status,
                posted_at=NOW - timedelta(hours=hours_ago))
        s.add(j); s.commit(); s.refresh(j)
        if score is not None:
            s.add(Score(job_id=j.id, score=score, tier=tier)); s.commit()
        return j.id


def test_query_sort_window_show_and_group():
    _job("Old strong", "ACME", 100, 95, "A")
    _job("New good", "ACME", 5, 75, "B")
    _job("Fresh weak", "Beta", 2, 50, "C", status="archived")
    _job("Needs German", "Gamma", 3, status="filtered_out")
    _job("Unscored kept", "Beta", 1, status="kept")
    assert [j["title"] for j in jobs_query.query(hours=0, sort="fit", show="good")] == ["Old strong", "New good"]
    assert [j["title"] for j in jobs_query.query(hours=24, sort="newest", show="all")] == ["Unscored kept", "Fresh weak", "New good"]
    assert [j["title"] for j in jobs_query.query(hours=0, show="skipped")] == ["Needs German"]
    groups = jobs_query.group_by_company(jobs_query.query(hours=0, show="good"))
    assert groups[0][0] == "ACME" and len(groups[0][1]) == 2
    assert all(j["can_prepare"] for j in jobs_query.query(hours=0, show="good"))


def test_history_matches_role_and_recent_company():
    past = [history.PastApplication("FALKE KGaA", "Business Intelligence Engineer", NOW - timedelta(days=60), "tracker"),
            history.PastApplication("Statista", "Junior Analyst", NOW - timedelta(days=3), "tracker")]
    assert history.match("FALKE", "Business Intelligence Engineer (m/w/d)", past)[0] == "role"
    assert history.match("FALKE KGaA", "Data Engineer", past) is None            # old company, different role
    assert history.match("Statista GmbH", "Senior Data Engineer", past)[0] == "company"   # applied there 3 days ago
    assert history.match("ACME", "Data Analyst", past) is None



def test_source_filter_sort_and_also_on():
    portal = _job("Portal job", "ACME", 5, 80, "B")
    board = _job("Board job", "Beta", 5, 90, "A", source="jobspy_linkedin")
    with db.session() as s:   # the portal job was also posted on Indeed (merged duplicate)
        s.add(Job(company_name="ACME", title="Portal job", url="https://indeed/x", source="jobspy_indeed",
                  status="merged", merged_into=portal)); s.commit()
    assert [j["title"] for j in jobs_query.query(hours=0, origin="portal")] == ["Portal job"]
    assert [j["title"] for j in jobs_query.query(hours=0, origin="boards")] == ["Board job"]
    assert [j["title"] for j in jobs_query.query(hours=0, origin="linkedin")] == ["Board job"]
    by_source = jobs_query.query(hours=0, sort="source")
    assert [j["source_label"] for j in by_source] == ["Company portal", "LinkedIn"]   # portals first, despite lower score
    assert by_source[0]["also_on"] == ["Indeed"]
