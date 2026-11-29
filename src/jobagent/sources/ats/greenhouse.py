"""Greenhouse job board API (verified 2026-11-23 with celonis, n26)."""
from __future__ import annotations

from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"


def probe_urls(slug: str) -> list[str]:
    return [API.format(token=slug)]


def parse(data: dict, company: str) -> list[RawJob]:
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or ""
        offices = ", ".join(o.get("location") or o.get("name") or "" for o in j.get("offices") or [])
        out.append(RawJob(
            source="greenhouse", source_job_id=str(j["id"]), company_name=j.get("company_name") or company,
            title=j["title"].strip(), url=j["absolute_url"], apply_url=j["absolute_url"],
            location=", ".join(x for x in (loc, offices) if x) or None,
            remote_type=remote_type(loc, j["title"]),
            posted_at=parse_dt(j.get("first_published") or j.get("updated_at")),
            description=html_to_text(j.get("content")),
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    r = await client.get(API.format(token=t.ats_id))
    r.raise_for_status()
    return parse(r.json(), t.name)
