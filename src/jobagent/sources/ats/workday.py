"""Workday CXS API. feed_url = https://{tenant}.wd{N}.myworkdayjobs.com/{site} (career site URL).

POST .../wday/cxs/{tenant}/{site}/jobs with a search term per board query; details via GET on
.../wday/cxs/{tenant}/{site}{externalPath}. Workday is never auto-submitted (pack only).
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, parse_dt, parse_relative
from . import Target

SITE_RE = re.compile(r"https://(?P<tenant>[\w-]+)\.(?P<wd>wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?(?P<site>[\w-]+)")


def split_site(url: str) -> tuple[str, str, str]:
    m = SITE_RE.match(url)
    if not m:
        raise ValueError(f"not a Workday career-site URL: {url}")
    return m["tenant"], m["wd"], m["site"]


def api_base(url: str) -> str:
    tenant, wd, site = split_site(url)
    return f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"


def parse(data: dict, company: str, site_url: str) -> list[RawJob]:
    out = []
    for j in data.get("jobPostings", []):
        path = j.get("externalPath") or ""
        url = site_url.rstrip("/") + path
        out.append(RawJob(
            source="workday", source_job_id=(j.get("bulletFields") or [path])[0], company_name=company,
            title=j["title"].strip(), url=url, apply_url=url, location=j.get("locationsText"),
            posted_at=parse_relative(j.get("postedOn")), description=None,
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    tenant, wd, site = split_site(t.feed_url)
    site_url = f"https://{tenant}.{wd}.myworkdayjobs.com/{site}"
    base = api_base(t.feed_url)
    seen: dict[str, RawJob] = {}
    for term in config.search_terms().get("board_queries", []):
        r = await client.post(f"{base}/jobs", json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term})
        r.raise_for_status()
        for job in parse(r.json(), t.name, site_url):
            seen.setdefault(job.url, job)
    return list(seen.values())


async def details(client, job: RawJob) -> str | None:
    parts = urlsplit(job.url)
    tenant = parts.netloc.split(".")[0]
    segs = parts.path.strip("/").split("/")
    if re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
        segs = segs[1:]
    site, path = segs[0], "/" + "/".join(segs[1:])
    r = await client.get(f"https://{parts.netloc}/wday/cxs/{tenant}/{site}{path}")
    if r.status_code != 200:
        return None
    info = r.json().get("jobPostingInfo") or {}
    if info.get("startDate") and not job.posted_at:
        job.posted_at = parse_dt(info["startDate"])
    return html_to_text(info.get("jobDescription")) or None
