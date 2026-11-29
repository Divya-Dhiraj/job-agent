"""Softgarden boards ({slug}.softgarden.io): job pages carry JobPosting JSON-LD."""
from __future__ import annotations

from . import Target, jsonld_generic


def probe_urls(slug: str) -> list[str]:
    return [f"https://{slug}.softgarden.io/en/vacancies"]


async def fetch(client, t: Target):
    if not t.feed_url:
        t.feed_url = f"https://{t.ats_id}.softgarden.io/en/vacancies"
    return await jsonld_generic.fetch(client, t, source="softgarden")
