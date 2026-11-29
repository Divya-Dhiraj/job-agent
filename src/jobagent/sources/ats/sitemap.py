"""Sitemap reader for custom career sites (Commerzbank, Daimler Truck, Porsche — verified 2026-11-23).

feed_url = the site's job sitemap (as listed in robots.txt). Each run opens only the NEWEST job pages that
aren't already known (by lastmod, else by the numeric id in the URL), at most MAX_PAGES per run, and reads
the schema.org JobPosting data — or, for sites without it, the page title and text.
Optional "#location=<default>" on feed_url when pages don't state a location (e.g. "#location=Deutschland").
"""
from __future__ import annotations

import html as htmllib
import re
from urllib.parse import parse_qs, urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from sqlmodel import select

from ...schemas import RawJob
from ..util import html_to_text, remote_type
from . import Target, jsonld_generic

MAX_PAGES = 40
JOB_URL = re.compile(r"jobad|/job/|/jobs?/[^/]*\d|JobDetail|-\d{5,}", re.I)


def parse_sitemap(xml: str) -> list[tuple[str, str | None]]:
    out = []
    for block in re.findall(r"<url>(.*?)</url>", xml, re.S) or []:
        loc = re.search(r"<loc>\s*([^<]+?)\s*</loc>", block)
        mod = re.search(r"<lastmod>\s*([^<]+?)\s*</lastmod>", block)
        if loc:
            out.append((htmllib.unescape(loc.group(1)), mod.group(1) if mod else None))
    if not out:  # plain <loc> list
        out = [(htmllib.unescape(u), None) for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml)]
    return out


def _num(url: str) -> int:
    nums = re.findall(r"\d{3,}", url)
    return int(nums[-1]) if nums else 0


def newest(entries: list[tuple[str, str | None]], known: set[str], limit: int = MAX_PAGES) -> list[str]:
    jobs = [(u, m) for u, m in entries if JOB_URL.search(u) and u not in known]
    jobs.sort(key=lambda um: (um[1] or "", _num(um[0])), reverse=True)
    return [u for u, _ in jobs[:limit]]


def page_job(html: str, url: str, company: str, default_location: str | None) -> RawJob | None:
    for jp in jsonld_generic._ld_objects(html):
        if job := jsonld_generic.from_jsonld(jp, company, url, source="sitemap"):
            job.source_job_id = url
            job.url = job.apply_url = url
            job.location = job.location or default_location
            return job
    tree = HTMLParser(html)
    h1 = tree.css_first("h1")
    title = (h1.text(strip=True) if h1 else "") or (tree.css_first("title").text(strip=True) if tree.css_first("title") else "")
    if not title:
        return None
    main = tree.css_first("main") or tree.css_first("article") or tree.body
    text = html_to_text(main.html if main else html)
    return RawJob(source="sitemap", source_job_id=url, company_name=company, title=title.strip(), url=url, apply_url=url,
                  location=default_location, remote_type=remote_type(title), description=text[:20000] or None)


def _known(urls_source: str = "sitemap") -> set[str]:
    from ... import db
    from ...models import Job
    with db.session() as s:
        return {u for u in s.exec(select(Job.source_job_id).where(Job.source == urls_source)).all() if u}


async def fetch(client, t: Target) -> list[RawJob]:
    url, _, frag = (t.feed_url or "").partition("#")
    default_loc = parse_qs(frag).get("location", [None])[0]
    r = await client.get(url)
    r.raise_for_status()
    entries = parse_sitemap(r.text)
    if entries and all(u.endswith(".xml") for u, _ in entries[:3]):  # sitemap index: follow job sitemaps
        nested = []
        for sub, _ in entries[:6]:
            rr = await client.get(sub)
            if rr.status_code == 200:
                nested += parse_sitemap(rr.text)
        entries = nested
    jobs = []
    for page_url in newest(entries, _known()):
        try:
            p = await client.get(page_url, html_page=True)
        except Exception:
            continue
        if p.status_code == 200 and (job := page_job(p.text, page_url, t.name, default_loc)):
            jobs.append(job)
    return jobs
