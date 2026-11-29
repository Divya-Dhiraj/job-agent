"""JOIN (join.com/companies/{slug}): job pages carry JobPosting JSON-LD."""
from __future__ import annotations

from . import Target, jsonld_generic


def probe_urls(slug: str) -> list[str]:
    return [f"https://join.com/companies/{slug}"]


async def fetch(client, t: Target):
    if not t.feed_url:
        t.feed_url = f"https://join.com/companies/{t.ats_id}"
    return await jsonld_generic.fetch(client, t, source="join")
