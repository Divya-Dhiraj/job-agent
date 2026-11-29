"""SAP SuccessFactors.

Career Site Builder sites (e.g. basf.jobs — verified 2026-11-23) expose an RSS feed per keyword:
    {root}/services/rss/job/?locale=en_US&keywords=<term>
Older RCM URLs (career*.successfactors.eu/career?company=X) fall back to JSON-LD parsing.
Never auto-submitted (pack only).
"""
from __future__ import annotations

import re
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, remote_type
from . import Target, jsonld_generic

LOC_IN_TITLE = re.compile(r"\s*\(([^()]*)\)\s*$")


def root(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def parse_rss(xml_text: str, company: str) -> list[RawJob]:
    from email.utils import parsedate_to_datetime
    out = []
    for item in ET.fromstring(xml_text.encode()).iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        m = LOC_IN_TITLE.search(raw_title)
        title = LOC_IN_TITLE.sub("", raw_title).strip() if m else raw_title
        loc = m.group(1) if m else None
        link = (item.findtext("link") or "").strip()
        try:
            posted = parsedate_to_datetime(item.findtext("pubDate")) if item.findtext("pubDate") else None
        except (TypeError, ValueError):
            posted = None
        if loc and re.search(r",\s*DE$", loc):
            loc = loc[:-2] + "Deutschland"
        out.append(RawJob(source="successfactors", source_job_id=link.rstrip("/").split("/")[-1] or link,
                          company_name=company, title=title, url=link, apply_url=link, location=loc,
                          remote_type=remote_type(title), posted_at=posted,
                          description=html_to_text(item.findtext("description"))))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    if "/career?" in (t.feed_url or ""):
        return await jsonld_generic.fetch(client, t, source="successfactors")
    base = root(t.feed_url)
    seen: dict[str, RawJob] = {}
    for q in config.search_terms().get("board_queries", []):
        r = await client.get(f"{base}/services/rss/job/?locale=en_US&keywords={quote(q)}")
        if r.status_code != 200 or "<rss" not in r.text[:500]:
            break
        for job in parse_rss(r.text, t.name):
            seen.setdefault(job.url, job)
    return list(seen.values())
