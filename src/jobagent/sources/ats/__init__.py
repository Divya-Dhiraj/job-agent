"""ATS adapters. Each module exposes:

    async def fetch(client: PoliteClient, target: Target) -> list[RawJob]
    async def details(client, job: RawJob) -> str | None      # optional: full description
    def probe_urls(slug: str) -> list[str]                    # optional: for ATS detection
"""
from __future__ import annotations

from dataclasses import dataclass
from types import ModuleType


@dataclass
class Target:
    """What an adapter needs to crawl one company portal."""
    name: str
    ats_id: str | None = None      # slug / board token / tenant info
    feed_url: str | None = None    # full URL when the ATS needs one (Workday, JSON-LD pages)
    company_id: int | None = None


def registry() -> dict[str, ModuleType]:
    from . import (ashby, avature, beesite, greenhouse, join, jsonld_generic, lever, oracle, personio, phenom,
                   recruitee, sitemap, smartrecruiters, softgarden, successfactors, workday)
    return {
        "greenhouse": greenhouse, "lever": lever, "smartrecruiters": smartrecruiters,
        "personio": personio, "recruitee": recruitee, "ashby": ashby, "workday": workday,
        "successfactors": successfactors, "softgarden": softgarden, "join": join,
        "phenom": phenom, "jsonld": jsonld_generic, "beesite": beesite, "sitemap": sitemap,
        "oracle": oracle, "avature": avature,
    }
