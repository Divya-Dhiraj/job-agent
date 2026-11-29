"""Beesite search API (Mercedes-Benz public job board — verified 2026-11-23).

feed_url = the PUBLIC search host, e.g. https://mercedes-benz-beesite-production-gjb.app.beesite.de
(never the '-intranet' host: that's the employees' internal board). Job pages carry JSON-LD for details.
"""
from __future__ import annotations

import json

from ... import config
from ...schemas import RawJob
from ..util import html_to_text, parse_dt, remote_type
from . import Target, jsonld_generic

FIELDS = ["ID", "PositionID", "PositionTitle", "PositionURI", "PositionLocation.CityName", "PositionLocation.CountryName",
          "OrganizationName", "PublicationStartDate"]


def parse(data: dict, company: str) -> list[RawJob]:
    out = []
    for it in (data.get("SearchResult") or {}).get("SearchResultItems") or []:
        m = it.get("MatchedObjectDescriptor") or {}
        uri = m.get("PositionURI") or ""
        if not uri or "intranet" in uri or "corpintra" in uri:
            continue  # internal postings are not for external applicants
        locs = m.get("PositionLocation") or []
        loc = ", ".join(f"{l.get('CityName', '')}, {l.get('CountryName', '')}".strip(", ") for l in locs)
        out.append(RawJob(source="beesite", source_job_id=str(m.get("ID") or uri), company_name=company,
                          title=(m.get("PositionTitle") or "").strip(), url=uri, apply_url=uri, location=loc or None,
                          remote_type=remote_type(m.get("PositionTitle")), posted_at=parse_dt(m.get("PublicationStartDate"))))
    return [j for j in out if j.title]


async def fetch(client, t: Target) -> list[RawJob]:
    if "intranet" in (t.feed_url or ""):
        raise ValueError("refusing the internal (intranet) job board")
    seen: dict[str, RawJob] = {}
    for q in config.search_terms().get("board_queries", []):
        query = {"LanguageCode": "EN", "SearchParameters": {
                     "FirstItem": 1, "CountItem": 50, "MatchedObjectDescriptor": FIELDS,
                     "Sort": [{"Criterion": "PublicationStartDate", "Direction": "DESC"}]},
                 "SearchCriteria": [{"CriterionName": "PositionFormattedDescription.Content", "CriterionValue": [q]}]}
        r = await client.get(f"{t.feed_url.rstrip('/')}/search/", params={"data": json.dumps(query)})
        r.raise_for_status()
        for job in parse(r.json(), t.name):
            seen.setdefault(job.url, job)
    return list(seen.values())


async def details(client, job: RawJob) -> str | None:
    r = await client.get(job.url, html_page=True)
    if r.status_code != 200:
        return None
    lds = jsonld_generic._ld_objects(r.text)
    return html_to_text(lds[0].get("description")) if lds else None
