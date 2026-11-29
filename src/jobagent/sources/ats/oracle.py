"""Oracle Recruiting Cloud public job search (E.ON — verified 2026-11-23).

feed_url = https://<host>.oraclecloud.com/hcmUI/CandidateExperience/en/sites/<SITE>
"""
from __future__ import annotations

import re

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target

SITE_RX = re.compile(r"https://(?P<host>[^/]+)/hcmUI/CandidateExperience/(?P<lang>[a-z]{2})/sites/(?P<site>[\w-]+)", re.I)


def _parts(url: str):
    m = SITE_RX.match(url)
    if not m:
        raise ValueError(f"not an Oracle Candidate Experience URL: {url}")
    return m["host"], m["lang"], m["site"]


def parse(data: dict, company: str, feed_url: str) -> list[RawJob]:
    out = []
    for item in data.get("items") or []:
        for q in item.get("requisitionList") or []:
            jid = str(q.get("Id"))
            url = f"{feed_url.rstrip('/')}/job/{jid}"
            locs = [q.get("PrimaryLocation") or ""] + [s.get("Name", "") for s in q.get("secondaryLocations") or []]
            out.append(RawJob(source="oracle", source_job_id=jid, company_name=company, title=(q.get("Title") or "").strip(),
                              url=url, apply_url=url, location=", ".join(x for x in locs if x) or None,
                              remote_type=remote_type(q.get("WorkplaceType"), q.get("Title")),
                              posted_at=parse_dt(q.get("PostedDate")), description=html_to_text(q.get("ShortDescriptionStr")) or None))
    return [j for j in out if j.title]


async def fetch(client, t: Target) -> list[RawJob]:
    host, _, site = _parts(t.feed_url)
    seen: dict[str, RawJob] = {}
    for q in config.search_terms().get("board_queries", []):
        url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
               f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},keyword={q},limit=50,sortBy=POSTING_DATES_DESC")
        r = await client.get(url)
        r.raise_for_status()
        for job in parse(r.json(), t.name, t.feed_url):
            seen.setdefault(job.source_job_id, job)
    return list(seen.values())


async def details(client, job: RawJob) -> str | None:
    host, _, site = _parts(job.url.rsplit("/job/", 1)[0])
    r = await client.get(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
                         f"&finder=ById;Id=\"{job.source_job_id}\",siteNumber={site}")
    if r.status_code != 200 or not r.json().get("items"):
        return None
    d = r.json()["items"][0]
    parts = [d.get(k) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr", "CorporateDescriptionStr")]
    return html_to_text("\n".join(p for p in parts if p)) or None
