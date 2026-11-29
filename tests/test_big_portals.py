"""Readers for big-company career sites (recorded/synthetic fixtures, no live HTTP)."""
import asyncio
from pathlib import Path

import httpx

from jobagent.sources.ats import Target, avature, beesite, oracle, sitemap
from jobagent.sources.http import PoliteClient

FIX = Path(__file__).parent / "fixtures" / "ats"


def run(handler, coro_fn):
    async def go():
        async with PoliteClient(per_host_delay=0, transport=httpx.MockTransport(handler)) as c:
            return await coro_fn(c)
    return asyncio.run(go())


def test_beesite_drops_internal_postings():
    jobs = beesite.parse(__import__("json").loads((FIX / "beesite.json").read_text()), "Mercedes-Benz Group")
    assert [j.title for j in jobs] == ["Data Analyst (m/w/d)"]
    assert jobs[0].url.startswith("https://jobs.mercedes-benz.com/") and "Germany" in jobs[0].location


def test_beesite_refuses_intranet_host():
    import pytest
    with pytest.raises(ValueError):
        run(lambda r: httpx.Response(200, json={}),
            lambda c: beesite.fetch(c, Target("x", feed_url="https://mb-beesite-production-gjb-intranet.app.beesite.de")))


def test_oracle_recorded_feed():
    feed = "https://fa-x.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1"
    jobs = oracle.parse(__import__("json").loads((FIX / "oracle.json").read_text()), "E.ON", feed)
    assert len(jobs) == 3 and all(j.url.startswith(feed + "/job/") for j in jobs)
    assert any("Germany" in (j.location or "") for j in jobs)


def test_sitemap_reads_newest_job_pages(monkeypatch):
    monkeypatch.setattr(sitemap, "_known", lambda *a: set())
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path.endswith("sitemap.xml"):
            return httpx.Response(200, text=(FIX / "sitemap.xml").read_text())
        page = "sitemap_job_ld.html" if req.url.params.get("id") == "105" else "sitemap_job_plain.html"
        return httpx.Response(200, text=(FIX / page).read_text())
    jobs = run(handler, lambda c: sitemap.fetch(c, Target("Example Bank", feed_url="https://jobs.example-bank.de/sitemap.xml#location=Deutschland")))
    assert [j.title for j in jobs] == ["Data Analyst (m/w/d)", "BI Developer (m/w/d)"]   # newest first, imprint ignored
    assert "Frankfurt" in jobs[0].location and jobs[1].location == "Deutschland"
    assert "Power BI" in jobs[1].description and "Menu" not in jobs[1].description


def test_sitemap_skips_known_pages():
    entries = sitemap.parse_sitemap((FIX / "sitemap.xml").read_text())
    assert sitemap.newest(entries, known={"https://jobs.example-bank.de/index.php?ac=jobad&id=105"}) == \
           ["https://jobs.example-bank.de/index.php?ac=jobad&id=100"]


def test_avature_both_link_styles():
    jobs = avature.parse((FIX / "avature_search.html").read_text(), "Example", "")
    assert [(j.title, j.location) for j in jobs] == [("Data Analyst", "Munich,Bavaria,Germany"), ("Data & AI Architect (f/m/d)", None)]
