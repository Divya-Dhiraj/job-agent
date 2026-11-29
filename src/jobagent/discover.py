"""Stage 1b: discover new companies from board jobs and add their ATS portals."""
from __future__ import annotations

import logging

from sqlmodel import select

from . import db
from .ats_detect import detect, normalise_company
from .companies import upsert
from .filters import is_agency
from .models import Company
from .schemas import RawJob

log = logging.getLogger(__name__)
MAX_NEW_PER_RUN = 25  # keep discovery polite; the rest is picked up next run


async def discover(client, raws: list[RawJob], max_new: int = MAX_NEW_PER_RUN) -> list[str]:
    with db.session() as s:
        known = {c.name_norm for c in s.exec(select(Company)).all()}
    candidates: dict[str, RawJob] = {}
    for r in raws:
        norm = normalise_company(r.company_name)
        if norm and norm not in known and norm not in candidates:
            candidates[norm] = r
    added = []
    # employers whose apply link already points at a known ATS first: cheapest and most likely to work
    from .ats_detect import detect_from_text
    ordered = sorted(candidates.items(), key=lambda kv: detect_from_text(kv[1].apply_url or '') is None)
    for norm, r in ordered[:max_new]:
        if is_agency(r.company_name):
            upsert(r.company_name, None, discovered_from=r.source, is_agency=True)
            continue
        try:
            d = await detect(client, r.company_name, urls=[u for u in (r.apply_url, r.url) if u])
        except Exception as exc:
            log.info("discovery failed for %s: %s", r.company_name, exc)
            d = None
        upsert(r.company_name, d, discovered_from=r.source)
        if d:
            added.append(f"{r.company_name} ({d.ats})")
    return added


async def bootstrap(days: int = 7, max_new: int = 200) -> list[str]:
    """One-off: a week of board results -> discover employers with supported ATS portals."""
    from .sources import arbeitsagentur, jobspy_boards
    from .sources.http import PoliteClient
    async with PoliteClient(per_host_delay=0.5) as client:
        raws = await arbeitsagentur.fetch(client, days=days)
        js, _ = await jobspy_boards.fetch(sites=("indeed", "linkedin"))
        raws += js
        print(f"collected {len(raws)} board jobs from {len({normalise_company(r.company_name) for r in raws})} employers")
        return await discover(client, raws, max_new=max_new)
