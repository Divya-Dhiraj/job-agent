"""Job-alert emails (StepStone / XING / LinkedIn) under the Gmail label Jobs/Alerts.

Only links are taken from the email; the job page itself is fetched later (JSON-LD, robots-checked).
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..schemas import RawJob
from ..tracking import gmail_client

LINKS = {
    "stepstone": re.compile(r"https?://(?:www\.)?stepstone\.de/stellenangebote--[^\"'\s<>?]+", re.I),
    "xing": re.compile(r"https?://(?:www\.)?xing\.com/jobs/[^\"'\s<>?]+", re.I),
    "linkedin": re.compile(r"https?://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/\d+", re.I),
}


def _title_company(anchor_text: str, url: str) -> tuple[str, str]:
    parts = [p.strip() for p in re.split(r"\n|·|\||–| - ", anchor_text) if p.strip()]
    if len(parts) >= 2:
        return parts[0], parts[1]
    slug = unquote(urlsplit(url).path.split("/")[-1]).replace("-", " ")
    return (parts[0] if parts else slug[:80]), ""


def parse_message(html: str) -> list[RawJob]:
    out, seen = [], set()
    tree = HTMLParser(html or "")
    for a in tree.css("a[href]"):
        href = a.attributes.get("href") or ""
        for site, rx in LINKS.items():
            m = rx.search(unquote(href))
            if not m or m.group(0) in seen:
                continue
            seen.add(m.group(0))
            title, company = _title_company(a.text(separator="\n").strip(), m.group(0))
            if len(title) < 4:
                continue
            out.append(RawJob(source="gmail_alert", source_job_id=m.group(0), company_name=company or "unknown",
                              title=title, url=m.group(0), apply_url=m.group(0), location="Deutschland"))
    return out


def fetch(query: str = "label:jobs-alerts newer_than:2d") -> list[RawJob]:
    if not gmail_client.configured():
        return []
    jobs: list[RawJob] = []
    for ref in gmail_client.search(query, 30):
        _, html = gmail_client.body_text(gmail_client.get_message(ref["id"]))
        jobs += parse_message(html)
    return jobs
