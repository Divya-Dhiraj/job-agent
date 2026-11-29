"""Phenom People career sites (e.g. careers.allianz.com/global/en — verified 2026-11-23).

The search-results page embeds the first page of hits as JSON in `eagerLoadRefineSearch`.
feed_url = site base incl. locale path. Job pages carry JobPosting JSON-LD for details().
"""
from __future__ import annotations

import json
from urllib.parse import quote

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target, jsonld_generic


def _balanced(s: str, start: int) -> str | None:
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            esc = (not esc and ch == "\\")
            if ch == '"' and not esc:
                in_str = False
            elif ch != "\\":
                esc = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i + 1]
    return None


def embedded_jobs(html: str) -> list[dict]:
    i = html.find('"eagerLoadRefineSearch":')
    if i < 0:
        return []
    blob = _balanced(html, html.index("{", i))
    try:
        return (json.loads(blob or "{}").get("data") or {}).get("jobs") or []
    except json.JSONDecodeError:
        return []


def parse(html: str, company: str, base: str) -> list[RawJob]:
    out = []
    for j in embedded_jobs(html):
        url = f"{base.rstrip('/')}/job/{j.get('jobId') or j.get('jobSeqNo')}"
        loc = j.get("cityStateCountry") or j.get("location")
        out.append(RawJob(
            source="phenom", source_job_id=j.get("jobSeqNo") or j.get("jobId"), company_name=company,
            title=(j.get("title") or "").strip(), url=url, apply_url=j.get("applyUrl") or url, location=loc,
            remote_type=remote_type(j.get("remote"), j.get("title")), posted_at=parse_dt(j.get("postedDate")),
            description=html_to_text(j.get("descriptionTeaser")) or None,
        ))
    return [j for j in out if j.title]


async def fetch(client, t: Target) -> list[RawJob]:
    base = t.feed_url.rstrip("/").removesuffix("/search-results")
    seen: dict[str, RawJob] = {}
    for q in config.search_terms().get("board_queries", []):
        r = await client.get(f"{base}/search-results?keywords={quote(q)}", html_page=True)
        if r.status_code != 200:
            break
        for job in parse(r.text, t.name, base):
            seen.setdefault(job.url, job)
    return list(seen.values())


async def details(client, job: RawJob) -> str | None:
    r = await client.get(job.url, html_page=True)
    if r.status_code != 200:
        return None
    lds = jsonld_generic._ld_objects(r.text)
    return html_to_text(lds[0].get("description")) if lds else None
