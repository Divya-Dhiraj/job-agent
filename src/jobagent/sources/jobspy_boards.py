"""LinkedIn / Indeed / Glassdoor / Google via python-jobspy. Anonymous only — never logs in.

Small result counts, one site at a time, pauses between calls. Applications found here are
NEVER auto-submitted; they get a pack (see apply/pack.py).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Iterable

from .. import config
from ..schemas import RawJob
from .util import parse_dt

log = logging.getLogger(__name__)

SITES = ("linkedin", "indeed", "glassdoor", "google")
RESULTS_PER_QUERY = 15
PAUSE_S = 6


def _rows_to_jobs(df) -> list[RawJob]:
    out = []
    if df is None or len(df) == 0:
        return out
    for row in df.to_dict(orient="records"):
        def val(key):
            v = row.get(key)
            return None if v is None or (isinstance(v, float) and v != v) else v  # drop NaN
        title, url = val("title"), val("job_url")
        if not title or not url:
            continue
        posted = val("date_posted")
        out.append(RawJob(
            source=f"jobspy_{val('site') or 'board'}", source_job_id=str(val("id") or url),
            company_name=str(val("company") or "").strip(), title=str(title).strip(), url=str(url),
            apply_url=str(val("job_url_direct") or url), location=val("location"),
            remote_type="remote" if val("is_remote") is True else None,
            posted_at=parse_dt(posted.isoformat() if hasattr(posted, "isoformat") else posted),
            description=val("description"),
        ))
    return out


def scrape_sync(queries: Iterable[str], sites: Iterable[str] = SITES) -> tuple[list[RawJob], dict[str, str]]:
    from jobspy import scrape_jobs
    jobs: list[RawJob] = []
    errors: dict[str, str] = {}
    for site in sites:
        for q in queries:
            try:
                df = scrape_jobs(
                    site_name=[site], search_term=q, location="Germany", country_indeed="Germany",
                    google_search_term=f"{q} jobs in Germany since yesterday" if site == "google" else None,
                    results_wanted=RESULTS_PER_QUERY, hours_old=24, description_format="markdown",
                    verbose=0,
                )
                jobs += _rows_to_jobs(df)
            except Exception as exc:  # one failing site must not stop the others
                errors[site] = f"{type(exc).__name__}: {str(exc)[:150]}"
                log.warning("jobspy %s failed: %s", site, exc)
                break
            time.sleep(PAUSE_S)
    return jobs, errors


async def fetch(queries: Iterable[str] | None = None, sites: Iterable[str] = SITES) -> tuple[list[RawJob], dict[str, str]]:
    queries = list(queries or config.search_terms().get("board_queries", []))
    return await asyncio.to_thread(scrape_sync, queries, list(sites))
