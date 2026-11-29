"""Ashby posting API (verified 2026-11-23 with n8n)."""
from __future__ import annotations

from ...schemas import RawJob
from ..util import parse_dt
from . import Target

API = "https://api.ashbyhq.com/posting-api/job-board/{name}"


def probe_urls(slug: str) -> list[str]:
    return [API.format(name=slug)]


def parse(data: dict, company: str) -> list[RawJob]:
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        wt = (j.get("workplaceType") or "").lower()
        rt = "remote" if wt == "remote" or (j.get("isRemote") and wt != "hybrid") else (
            "hybrid" if wt == "hybrid" else ("onsite" if wt in ("onsite", "on-site") else None))
        out.append(RawJob(
            source="ashby", source_job_id=j["id"], company_name=company, title=j["title"].strip(),
            url=j["jobUrl"], apply_url=j.get("applyUrl") or j["jobUrl"],
            location=", ".join(x for x in locs if x) or None, remote_type=rt,
            posted_at=parse_dt(j.get("publishedAt")), description=j.get("descriptionPlain"),
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    r = await client.get(API.format(name=t.ats_id))
    r.raise_for_status()
    return parse(r.json(), t.name)
