"""SmartRecruiters public postings API (verified 2026-11-23 with BoschGroup, Continental).

Listing has no description; `details()` fetches it for jobs that survive the title filters.
Large tenants are paged newest-first and limited to Germany, stopping at the freshness window.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target

API = "https://api.smartrecruiters.com/v1/companies/{cid}/postings"
MAX_PAGES = 5


def probe_urls(slug: str) -> list[str]:
    return [API.format(cid=slug) + "?limit=1"]


def parse(data: dict, company: str, cid: str) -> list[RawJob]:
    out = []
    for j in data.get("content", []):
        loc = j.get("location") or {}
        loc_s = ", ".join(x for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if x)
        url = f"https://jobs.smartrecruiters.com/{cid}/{j['id']}"
        out.append(RawJob(
            source="smartrecruiters", source_job_id=str(j["id"]),
            company_name=(j.get("company") or {}).get("name") or company, title=j["name"].strip(),
            url=url, apply_url=url, location=loc_s or None,
            remote_type="remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else remote_type(j["name"])),
            posted_at=parse_dt(j.get("releasedDate")), description=None,
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    cid = t.ats_id
    hours = config.rules().get("freshness", {}).get("max_posted_age_hours", 48)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours * 2)
    jobs: list[RawJob] = []
    for page in range(MAX_PAGES):
        r = await client.get(API.format(cid=cid), params={"limit": 100, "offset": page * 100, "country": "de"})
        r.raise_for_status()
        data = r.json()
        batch = parse(data, t.name, cid)
        jobs += batch
        if len(batch) < 100 or all(j.posted_at and j.posted_at < cutoff for j in batch):
            break
    return jobs


async def details(client, job: RawJob) -> str | None:
    cid = job.url.rstrip("/").split("/")[-2]
    r = await client.get(f"{API.format(cid=cid)}/{job.source_job_id}")
    if r.status_code != 200:
        return None
    sections = ((r.json().get("jobAd") or {}).get("sections") or {})
    parts = []
    for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        sec = sections.get(key) or {}
        if sec.get("text"):
            parts.append(f"{sec.get('title', '')}\n{sec['text']}")
    return html_to_text("\n".join(parts)) or None
