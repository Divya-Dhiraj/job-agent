"""Avature career sites (Siemens, Siemens Energy — verified 2026-11-23).

feed_url = the site's job portal base, e.g. https://jobs.siemens.com/en_US/externaljobs
Search pages list jobs (title, link, location); job pages are read for the description.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, remote_type
from . import Target


def parse(html: str, company: str, base: str) -> list[RawJob]:
    tree = HTMLParser(html)
    out: dict[str, RawJob] = {}
    for a in tree.css("a[href*='/JobDetail/'], a[href*='/FolderDetail/']"):
        href = a.attributes.get("href") or ""
        title = a.text(strip=True)
        if not title or title.lower() in ("learn more", "mehr erfahren", "apply", "bewerben") or href in out:
            continue
        card, node = None, a
        for _ in range(10):  # find this job's own card; never look beyond it
            node = node.parent
            if node is None or node.tag == "body":
                break
            if node.tag == "article" or "article--result" in (node.attributes.get("class") or ""):
                card = node
                break
        loc_node = (card.css_first("[class*=location]") or card.css_first("[class*=subtitle]")) if card else None
        loc = re.sub(r"\s+", " ", loc_node.text(strip=True)) if loc_node else None
        jid = href.rstrip("/").split("/")[-1]
        out[href] = RawJob(source="avature", source_job_id=jid, company_name=company, title=title, url=href, apply_url=href,
                           location=loc, remote_type=remote_type(title, loc))
    return list(out.values())


PAGE = 50
MAX_PAGES = 4


async def fetch(client, t: Target) -> list[RawJob]:
    """feed_url may end with '#path=SearchJobsGermany&location=Deutschland' for sites with a country page:
    then the country list is paged through (no keyword searches) and jobs get that location."""
    from urllib.parse import parse_qs
    url, _, frag = t.feed_url.partition("#")
    base = url.rstrip("/")
    opts = parse_qs(frag)
    path = opts.get("path", ["SearchJobs"])[0]
    default_loc = opts.get("location", [None])[0]
    seen: dict[str, RawJob] = {}
    if path != "SearchJobs":  # country-specific list
        for page in range(12):
            r = await client.get(f"{base}/{path}?folderRecordsPerPage={PAGE}&folderOffset={page * PAGE}", html_page=True)
            if r.status_code != 200:
                break
            new = [j for j in parse(r.text, t.name, base) if j.url not in seen]
            for job in new:
                job.location = job.location or default_loc
                seen[job.url] = job
            if not new:
                break
        return list(seen.values())
    for q in config.search_terms().get("board_queries", []):
        for page in range(MAX_PAGES):
            r = await client.get(f"{base}/{path}/{quote(q)}?folderRecordsPerPage={PAGE}&folderOffset={page * PAGE}", html_page=True)
            if r.status_code != 200:
                break
            batch = parse(r.text, t.name, base)
            new = [j for j in batch if j.url not in seen]
            for job in new:
                seen[job.url] = job
            if len(batch) < PAGE or not new:
                break
    return list(seen.values())


async def details(client, job: RawJob) -> str | None:
    r = await client.get(job.url, html_page=True)
    if r.status_code != 200:
        return None
    from .jsonld_generic import _ld_objects
    for jp in _ld_objects(r.text):  # job pages carry schema.org JobPosting with the full text
        if jp.get("description"):
            return html_to_text(jp["description"])[:20000]
    tree = HTMLParser(r.text)
    for junk in tree.css("script, style, nav, header, footer, form"):
        junk.decompose()
    blocks = [html_to_text(n.html) for n in tree.css("[class*=job-description], [class*=article__content]")]
    text = "\n\n".join(dict.fromkeys(b for b in blocks if b))
    if len(text) < 300:  # fall back to the whole main area
        main = tree.css_first("main") or tree.body
        text = html_to_text(main.html) if main else text
    return text[:20000] or None
