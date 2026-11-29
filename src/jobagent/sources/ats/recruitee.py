"""Recruitee public offers API."""
from __future__ import annotations

from ...schemas import RawJob
from ..util import html_to_text, parse_dt
from . import Target


def probe_urls(slug: str) -> list[str]:
    return [f"https://{slug}.recruitee.com/api/offers/"]


def parse(data: dict, company: str) -> list[RawJob]:
    out = []
    for j in data.get("offers", []):
        loc = j.get("location") or ", ".join(x for x in (j.get("city"), j.get("country")) if x)
        rt = "remote" if j.get("remote") else ("hybrid" if j.get("hybrid") else ("onsite" if j.get("on_site") else None))
        out.append(RawJob(
            source="recruitee", source_job_id=str(j["id"]), company_name=j.get("company_name") or company,
            title=j["title"].strip(), url=j["careers_url"], apply_url=j.get("careers_apply_url") or j["careers_url"],
            location=loc or None, remote_type=rt, posted_at=parse_dt(j.get("published_at") or j.get("created_at")),
            description=html_to_text((j.get("description") or "") + "\n" + (j.get("requirements") or "")),
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    r = await client.get(f"https://{t.ats_id}.recruitee.com/api/offers/")
    r.raise_for_status()
    return parse(r.json(), t.name)
