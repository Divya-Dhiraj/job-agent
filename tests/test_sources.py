"""Adapter tests against recorded responses (tests/fixtures/ats). No live HTTP.

Recorded live on 2026-11-23: greenhouse (n26), lever (agicap), smartrecruiters (Continental),
personio (ottonova), ashby (n8n), arbeitsagentur (v6 search + v4 details).
Synthetic (format from public docs, pending a live tenant): workday, recruitee, jsonld page.
"""
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from jobagent.sources import arbeitsagentur
from jobagent.sources.ats import Target, registry
from jobagent.sources.http import PoliteClient
from jobagent.sources.util import html_to_text, looks_german, parse_relative

FIX = Path(__file__).parent / "fixtures" / "ats"


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


ROUTES = {
    "boards-api.greenhouse.io": "greenhouse.json",
    "api.lever.co": "lever.json",
    "api.ashbyhq.com": "ashby.json",
    "ottonova.jobs.personio.de": "personio.xml",
    "example.recruitee.com": "recruitee.json",
    "acme.wd3.myworkdayjobs.com": "workday_jobs.json",
    "careers.beispiel.de": "jsonld_page.html",
}


def handler(req: httpx.Request) -> httpx.Response:
    host, path = req.url.host, req.url.path
    if path == "/robots.txt":
        return httpx.Response(404)
    if host == "api.smartrecruiters.com":
        name = "smartrecruiters_detail.json" if path.count("/") > 4 else "smartrecruiters.json"
        return httpx.Response(200, text=fixture(name))
    if host == "rest.arbeitsagentur.de":
        assert req.headers["X-API-Key"] == "jobboerse-jobsuche"
        return httpx.Response(200, text=fixture("ba_details.json" if "jobdetails" in path else "ba_search.json"))
    if host in ROUTES:
        return httpx.Response(200, text=fixture(ROUTES[host]))
    return httpx.Response(404)


def run(coro_fn):
    async def go():
        async with PoliteClient(per_host_delay=0, transport=httpx.MockTransport(handler)) as c:
            return await coro_fn(c)
    return asyncio.run(go())


@pytest.mark.parametrize("ats,target,min_jobs", [
    ("greenhouse", Target("N26", ats_id="n26"), 3),
    ("lever", Target("Agicap", ats_id="agicap"), 3),
    ("smartrecruiters", Target("Continental", ats_id="Continental"), 5),
    ("personio", Target("ottonova", ats_id="ottonova"), 3),
    ("ashby", Target("n8n", ats_id="n8n"), 3),
    ("recruitee", Target("Example", ats_id="example"), 1),
    ("workday", Target("Acme", feed_url="https://acme.wd3.myworkdayjobs.com/en-US/External"), 2),
    ("jsonld", Target("Beispiel AG", feed_url="https://careers.beispiel.de/jobs"), 1),
])
def test_adapter_parses_recorded_feed(ats, target, min_jobs):
    jobs = run(lambda c: registry()[ats].fetch(c, target))
    assert len(jobs) >= min_jobs
    for j in jobs:
        assert j.title and j.url.startswith("http") and j.company_name
        assert j.source in (ats, "jsonld")


def test_descriptions_are_plain_text():
    jobs = run(lambda c: registry()["greenhouse"].fetch(c, Target("N26", ats_id="n26")))
    assert all(j.description and "<p>" not in j.description and "&lt;" not in j.description for j in jobs)


def test_jsonld_fields():
    (job,) = run(lambda c: registry()["jsonld"].fetch(c, Target("x", feed_url="https://careers.beispiel.de/jobs")))
    assert job.company_name == "Beispiel AG" and job.source_job_id == "R-123"
    assert job.url == "https://careers.beispiel.de/jobs/r-123-data-analyst"
    assert "Hamburg" in job.location and "SQL" in job.description


def test_workday_urls_and_dates():
    jobs = run(lambda c: registry()["workday"].fetch(c, Target("Acme", feed_url="https://acme.wd3.myworkdayjobs.com/en-US/External")))
    assert jobs[0].url == "https://acme.wd3.myworkdayjobs.com/External/job/Berlin/Data-Scientist--m-w-d-_R0001"
    assert jobs[0].posted_at is not None


def test_smartrecruiters_details():
    sr = registry()["smartrecruiters"]
    async def go(c):
        jobs = await sr.fetch(c, Target("Continental", ats_id="Continental"))
        return await sr.details(c, jobs[0])
    assert len(run(go)) > 100


def test_arbeitsagentur_search_and_details():
    async def go(c):
        jobs = await arbeitsagentur.fetch(c, queries=["data analyst"])
        return jobs, await arbeitsagentur.details(c, jobs[0])
    jobs, desc = run(go)
    assert len(jobs) == 3
    assert jobs[0].url.startswith("https://www.arbeitsagentur.de/jobsuche/jobdetail/")
    assert "Deutschland" in jobs[0].location and desc and len(desc) > 200


def test_util_helpers():
    assert html_to_text("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;") == "Hi & bye"
    assert looks_german("München, Bayern") and looks_german("Remote, Germany") and not looks_german("Paris, France")
    assert parse_relative("Posted 3 Days Ago") is not None and parse_relative("Posted 30+ Days Ago") is not None


def test_looks_german_country_code_boundaries():
    assert looks_german("Berlin, DE") and looks_german("Remote (DE)") and looks_german("München")
    assert not looks_german("Copenhagen, Denmark, Stockholm, Sweden") and not looks_german("Wilmington, Delaware")
    assert not looks_german("Madrid, Spain")
