"""Bundesagentur für Arbeit Jobsuche API (verified 2026-11-23).

Search: GET /pc/v6/jobs (response key `ergebnisliste`), details: GET /pc/v4/jobdetails/{base64(refnr)}.
Header X-API-Key: jobboerse-jobsuche (public client id, documented by bundesAPI).
"""
from __future__ import annotations

import base64
from typing import Iterable

from .. import config
from ..schemas import RawJob
from .util import html_to_text, parse_dt

BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
HEADERS = {"X-API-Key": "jobboerse-jobsuche"}
PAGE_SIZE = 50
MAX_PAGES = 3


def job_page(refnr: str) -> str:
    return f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}"


def parse(data: dict) -> list[RawJob]:
    out = []
    for j in data.get("ergebnisliste") or data.get("stellenangebote") or []:
        ref = j.get("referenznummer") or j.get("refnr")
        if not ref:
            continue
        locs = [((l.get("adresse") or {}).get("ort") or "") for l in j.get("stellenlokationen") or []]
        if not any(locs) and j.get("arbeitsort"):
            locs = [j["arbeitsort"].get("ort") or ""]
        out.append(RawJob(
            source="arbeitsagentur", source_job_id=ref,
            company_name=(j.get("firma") or j.get("arbeitgeber") or "").strip(),
            title=(j.get("stellenangebotsTitel") or j.get("titel") or j.get("beruf") or "").strip(),
            url=job_page(ref), apply_url=j.get("externeURL") or j.get("externeUrl") or job_page(ref),
            location=", ".join(dict.fromkeys(l for l in locs if l)) + ", Deutschland" if any(locs) else "Deutschland",
            remote_type="hybrid" if j.get("homeofficemoeglich") else None,
            posted_at=parse_dt(j.get("datumErsteVeroeffentlichung") or j.get("aktuelleVeroeffentlichungsdatum")),
            description=None,
        ))
    return out


async def fetch(client, queries: Iterable[str] | None = None, days: int = 1) -> list[RawJob]:
    skip_agencies = config.rules().get("agencies", {}).get("skip", True)
    queries = list(queries or config.search_terms().get("board_queries", []))
    seen: dict[str, RawJob] = {}
    for q in queries:
        for page in range(1, MAX_PAGES + 1):
            params = {"was": q, "wo": "Deutschland", "veroeffentlichtseit": days, "angebotsart": 1,
                      "page": page, "size": PAGE_SIZE}
            if skip_agencies:
                params |= {"zeitarbeit": "false", "pav": "false"}
            r = await client.get(f"{BASE}/pc/v6/jobs", params=params, headers=HEADERS)
            r.raise_for_status()
            batch = parse(r.json())
            for job in batch:
                seen.setdefault(job.source_job_id, job)
            if len(batch) < PAGE_SIZE:
                break
    return list(seen.values())


async def details(client, job: RawJob) -> str | None:
    code = base64.b64encode(job.source_job_id.encode()).decode()
    r = await client.get(f"{BASE}/pc/v4/jobdetails/{code}", headers=HEADERS)
    if r.status_code != 200:
        return None
    d = r.json()
    return html_to_text(d.get("stellenangebotsBeschreibung") or d.get("stellenbeschreibung")) or None
