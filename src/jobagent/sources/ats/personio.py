"""Personio XML feed (verified 2026-11-23 with ottonova). Some tenants are on .com."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target

TLDS = ("de", "com")


def probe_urls(slug: str) -> list[str]:
    return [f"https://{slug}.jobs.personio.{tld}/xml" for tld in TLDS]


def parse(xml_text: str, company: str, base: str) -> list[RawJob]:
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    out = []
    for p in root.findall("position"):
        pid = (p.findtext("id") or "").strip()
        offices = [p.findtext("office") or ""] + [o.text or "" for o in p.findall("additionalOffices/office")]
        desc = "\n\n".join(
            f"{(d.findtext('name') or '').strip()}\n{html_to_text(d.findtext('value') or '')}"
            for d in p.findall("jobDescriptions/jobDescription"))
        title = (p.findtext("name") or "").strip()
        url = f"{base}/job/{pid}"
        out.append(RawJob(
            source="personio", source_job_id=pid, company_name=(p.findtext("subcompany") or company).split(" - ")[0].strip() or company,
            title=title, url=url, apply_url=url, location=", ".join(o.strip() for o in offices if o.strip()) or None,
            remote_type=remote_type(title, " ".join(offices)), posted_at=parse_dt(p.findtext("createdAt")),
            description=desc or None,
        ))
    return out


async def fetch(client, t: Target) -> list[RawJob]:
    base = (t.feed_url or f"https://{t.ats_id}.jobs.personio.de").rstrip("/").removesuffix("/xml")
    r = await client.get(f"{base}/xml?language=en")
    r.raise_for_status()
    return parse(r.text, t.name, base)
