"""Lever postings API (verified 2026-11-23 with agicap). EU tenants live on api.eu.lever.co."""
from __future__ import annotations

from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target

HOSTS = ("https://api.lever.co", "https://api.eu.lever.co")
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}


def probe_urls(slug: str) -> list[str]:
    return [f"{h}/v0/postings/{slug}?mode=json" for h in HOSTS]


def parse(data: list, company: str) -> list[RawJob]:
    out = []
    for j in data:
        cat = j.get("categories") or {}
        loc = cat.get("location") or ", ".join(cat.get("allLocations") or [])
        parts = [j.get("descriptionPlain") or ""]
        for block in j.get("lists") or []:
            parts.append(block.get("text", ""))
            parts.append(block.get("content", ""))
        parts.append(j.get("additionalPlain") or "")
        desc = html_to_text("\n".join(p for p in parts if p))
        out.append(RawJob(
            source="lever", source_job_id=j["id"], company_name=company, title=j["text"].strip(),
            url=j["hostedUrl"], apply_url=j.get("applyUrl") or j["hostedUrl"], location=loc or None,
            remote_type=WORKPLACE.get((j.get("workplaceType") or "").lower()) or remote_type(loc),
            posted_at=parse_dt(j.get("createdAt")), description=desc,
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    host = t.feed_url or HOSTS[0]
    r = await client.get(f"{host}/v0/postings/{t.ats_id}?mode=json")
    r.raise_for_status()
    return parse(r.json(), t.name)
