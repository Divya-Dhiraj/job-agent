"""Fallback: schema.org JobPosting JSON-LD on a careers page or on job pages it links to.

Used for custom portals, SuccessFactors, Softgarden and anything without an API.
Pages are fetched with robots.txt checks. Playwright is a later fallback (not used here).
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target

JOB_LINK = re.compile(r"/(job|jobs|stelle|stellen|stellenangebot|position|vacanc|career|karriere|offer)[^?#]*[/-]\w", re.I)
MAX_DETAIL_PAGES = 40


def _ld_objects(html: str) -> list[dict]:
    out: list[dict] = []
    for node in HTMLParser(html).css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(strip=True) or "null")
        except json.JSONDecodeError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop()
            if isinstance(obj, dict):
                if "@graph" in obj:
                    stack += obj["@graph"] if isinstance(obj["@graph"], list) else [obj["@graph"]]
                types = obj.get("@type")
                types = types if isinstance(types, list) else [types]
                if "JobPosting" in types:
                    out.append(obj)
                elif "ItemList" in types:
                    stack += [i.get("item", i) for i in obj.get("itemListElement", []) if isinstance(i, dict)]
            elif isinstance(obj, list):
                stack += obj
    return out


def _location(jp: dict) -> str | None:
    locs = jp.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    parts = []
    for loc in locs:
        addr = (loc or {}).get("address") or {}
        if isinstance(addr, str):
            parts.append(addr)
        else:
            parts.append(", ".join(x for x in (addr.get("addressLocality"), addr.get("addressCountry") if isinstance(addr.get("addressCountry"), str) else (addr.get("addressCountry") or {}).get("name")) if x))
    if jp.get("jobLocationType") == "TELECOMMUTE":
        parts.append("Remote")
    return ", ".join(p for p in parts if p) or None


def from_jsonld(jp: dict, company: str, page_url: str, source: str = "jsonld") -> RawJob | None:
    title = (jp.get("title") or "").strip()
    if not title:
        return None
    org = jp.get("hiringOrganization") or {}
    url = jp.get("url") or page_url
    ident = jp.get("identifier")
    ident = ident.get("value") if isinstance(ident, dict) else ident
    loc = _location(jp)
    return RawJob(
        source=source, source_job_id=str(ident) if ident else None,
        company_name=(org.get("name") if isinstance(org, dict) else None) or company,
        title=title, url=urljoin(page_url, url), apply_url=urljoin(page_url, url), location=loc,
        remote_type="remote" if jp.get("jobLocationType") == "TELECOMMUTE" else remote_type(title, loc),
        posted_at=parse_dt(jp.get("datePosted")), description=html_to_text(jp.get("description")),
    )


def job_links(html: str, base_url: str) -> list[str]:
    host = urlsplit(base_url).netloc
    links = []
    for a in HTMLParser(html).css("a[href]"):
        href = urljoin(base_url, a.attributes.get("href") or "")
        if urlsplit(href).netloc == host and JOB_LINK.search(urlsplit(href).path) and href.rstrip("/") != base_url.rstrip("/"):
            links.append(href.split("#")[0])
    return list(dict.fromkeys(links))


async def fetch(client, t: Target, source: str = "jsonld") -> list[RawJob]:
    r = await client.get(t.feed_url, html_page=True)
    r.raise_for_status()
    jobs = [j for jp in _ld_objects(r.text) if (j := from_jsonld(jp, t.name, str(r.url), source))]
    if jobs:
        return jobs
    for link in job_links(r.text, str(r.url))[:MAX_DETAIL_PAGES]:
        try:
            d = await client.get(link, html_page=True)
        except Exception:
            continue
        if d.status_code == 200:
            jobs += [j for jp in _ld_objects(d.text) if (j := from_jsonld(jp, t.name, str(d.url), source))]
    return jobs
