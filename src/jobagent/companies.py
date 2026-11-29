"""Company registry: seed import, ATS detection, coverage report, /addcompany."""
from __future__ import annotations

import asyncio
import csv
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path

from sqlmodel import select

from . import config, db
from .ats_detect import Detected, detect, detect_from_text, normalise_company
from .models import Company
from .sources.http import PoliteClient

SEED_PATH = config.SHARED_CONFIG_DIR / "companies_seed.csv"
MANUAL_PATH = config.SHARED_CONFIG_DIR / "portals_manual.yaml"
REPORT_PATH = config.OUTPUT_DIR / "coverage_report.md"


CATEGORY_LABELS = {
    "dax": "DAX 40", "mdax": "MDAX", "sdax": "SDAX", "scaleup": "Tech & scale-ups", "consulting": "Consulting & IT services",
    "industrial": "Industry & automotive", "finance": "Banks & insurance", "research": "Research institutes",
    "retail": "Retail & consumer", "media": "Media", "telecom": "Telecom", "energy": "Energy", "mobility": "Mobility & logistics",
    "health": "Health", "mine": "Added by you", "discovered": "Discovered from job boards",
}


def category_for(name_norm: str, discovered_from: str | None) -> str:
    seed = _seed_categories()
    if name_norm in seed:
        return seed[name_norm]
    return "mine" if discovered_from in ("telegram", "app", "manual") else "discovered"


@lru_cache(maxsize=1)
def _seed_categories() -> dict[str, str]:
    return {normalise_company(r["name"]): r.get("category") or "discovered" for r in read_seed()}


def backfill_categories() -> int:
    n = 0
    with db.session() as s:
        for c in s.exec(select(Company).where(Company.category.is_(None))).all():
            c.category = category_for(c.name_norm, c.discovered_from)
            s.add(c); n += 1
        s.commit()
    return n


def upsert(name: str, d: Detected | None, *, website: str | None = None, discovered_from: str = "seed",
           is_agency: bool = False) -> Company:
    norm = normalise_company(name)
    with db.session() as s:
        c = s.exec(select(Company).where(Company.name_norm == norm)).first()
        if c is None:
            c = Company(name=name, name_norm=norm, discovered_from=discovered_from)
        c.website = website or c.website
        c.is_agency = is_agency or c.is_agency
        c.category = c.category or category_for(norm, discovered_from)
        c.last_checked = datetime.now(timezone.utc)
        if d:
            c.ats_type, c.ats_id, c.feed_url = d.ats, d.ats_id, d.feed_url
            c.status, c.crawl_freq = "active", "daily"
            c.last_jobs_found, c.consecutive_failures = d.jobs_found, 0
        elif not c.ats_type:
            c.status = "board_only"
        s.add(c)
        s.commit()
        s.refresh(c)
        return c


def read_seed(path: Path = SEED_PATH) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if r.get("name")]


async def seed(limit: int | None = None, only_missing: bool = True, concurrency: int = 12) -> dict:
    rows = read_seed()[:limit] if limit else read_seed()
    with db.session() as s:
        done = {c.name_norm for c in s.exec(select(Company).where(Company.ats_type.is_not(None))).all()}
    todo = [r for r in rows if not (only_missing and normalise_company(r["name"]) in done)]
    results: dict[str, Detected | None] = {}
    gate = asyncio.Semaphore(concurrency)

    async with PoliteClient(concurrency=concurrency, per_host_delay=0.5) as client:
        async def one(row: dict) -> None:
            async with gate:
                hints = [h for h in (row.get("hints") or "").split(";") if h]
                try:
                    d = await asyncio.wait_for(detect(client, row["name"], website=row.get("website") or None,
                                                      careers_url=row.get("careers_url") or None, hints=hints), 180)
                except Exception:
                    d = None
                results[row["name"]] = d
                upsert(row["name"], d, website=row.get("website") or None)
                print(f"  {'✓' if d else '·'} {row['name']:<34} {d.ats + ' ' + (d.ats_id or d.feed_url or '') if d else 'board only'}", flush=True)
        await asyncio.gather(*(one(r) for r in todo))
    apply_manual()
    return results


def write_report() -> str:
    with db.session() as s:
        comps = s.exec(select(Company).order_by(Company.name)).all()
    active = [c for c in comps if c.status == "active"]
    by_ats: dict[str, int] = {}
    for c in active:
        by_ats[c.ats_type] = by_ats.get(c.ats_type, 0) + 1
    lines = [f"# Portal coverage — {datetime.now():%Y-%m-%d %H:%M}", "",
             f"**{len(active)} active portals** of {len(comps)} companies "
             f"({len(comps) - len(active)} covered only through job boards).", "",
             "| ATS | portals |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in sorted(by_ats.items(), key=lambda kv: -kv[1])]
    lines += ["", "## Active", "", "| Company | ATS | id / feed | open jobs |", "|---|---|---|---|"]
    lines += [f"| {c.name} | {c.ats_type} | {c.ats_id or c.feed_url} | {c.last_jobs_found} |" for c in active]
    lines += ["", "## No portal found (board-only)", ""]
    lines += [f"- {c.name} ({c.website or 'no website'})" for c in comps if c.status != "active"]
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(REPORT_PATH)


async def add_from_url(url: str, name: str | None = None) -> Company | None:
    """/addcompany <careers-url>: detect the ATS from a careers page or job URL."""
    async with PoliteClient(per_host_delay=0.5) as client:
        d = detect_from_text(url)
        guess = name or (d.ats_id if d and d.ats_id else url.split("//")[-1].split("/")[0].split(".")[-2])
        found = await detect(client, guess, careers_url=url, urls=[url])
    return upsert(name or guess, found, discovered_from="telegram") if found else None


async def add_by_name(name: str) -> tuple[Company, bool]:
    """Add a company by its name: guess its website/careers page and probe the job systems.

    Returns (company, has_portal). Without a portal it's still recorded (covered via job boards)."""
    import re as _re
    norm = normalise_company(name)
    slug = _re.sub(r"[^a-z0-9]", "", norm)
    sites = [f"{slug}.de", f"{slug}.com", f"{'-'.join(norm.split())}.de"] if slug else []
    async with PoliteClient(per_host_delay=0.5) as client:
        found = await detect(client, name, website=None, hints=[slug, "-".join(norm.split())])
        for site in sites:
            if found:
                break
            try:
                found = await asyncio.wait_for(detect(client, name, website=site), 60)
            except Exception:
                found = None
    c = upsert(name, found, discovered_from="telegram", website=None)
    return c, bool(found)


def grouped() -> list[tuple[str, str, list[Company]]]:
    """[(category key, label, companies)] in a friendly order, active portals first within each group."""
    with db.session() as s:
        comps = s.exec(select(Company)).all()
    groups: dict[str, list[Company]] = {}
    for c in comps:
        groups.setdefault(c.category or category_for(c.name_norm, c.discovered_from), []).append(c)
    order = list(CATEGORY_LABELS)
    out = []
    for key in sorted(groups, key=lambda k: order.index(k) if k in order else 99):
        items = sorted(groups[key], key=lambda c: (c.status != "active", c.name.lower()))
        out.append((key, CATEGORY_LABELS.get(key, key.title()), items))
    return out


async def verify() -> dict:
    """Re-fetch every active portal; drop ones with no German-relevant jobs that were matched by slug guess."""
    from .ats_detect import german_relevant
    from .sources.ats import Target, registry
    with db.session() as s:
        comps = s.exec(select(Company).where(Company.status == "active")).all()
    result = {"ok": 0, "dropped": [], "failed": []}
    async with PoliteClient(per_host_delay=0.5) as client:
        async def one(c: Company):
            try:
                jobs = await asyncio.wait_for(registry()[c.ats_type].fetch(client, Target(c.name, c.ats_id, c.feed_url)), 180)
            except Exception as exc:
                result["failed"].append(f"{c.name}: {type(exc).__name__}")
                return
            with db.session() as s:
                row = s.get(Company, c.id)
                row.last_jobs_found = len(jobs)
                if jobs and not german_relevant(jobs):
                    result["dropped"].append(f"{c.name} ({c.ats_type} {c.ats_id or c.feed_url})")
                    row.ats_type = row.ats_id = row.feed_url = None
                    row.status = "board_only"
                else:
                    result["ok"] += 1
                s.add(row); s.commit()
        await asyncio.gather(*(one(c) for c in comps))
    write_report()
    return result


def apply_manual() -> list[str]:
    """Wire the hand-verified big-company portals (config/portals_manual.yaml)."""
    import yaml
    if not MANUAL_PATH.exists():
        return []
    done = []
    for row in yaml.safe_load(MANUAL_PATH.read_text(encoding="utf-8")) or []:
        d = Detected(row["ats"], ats_id=row.get("ats_id"), feed_url=row.get("feed_url"), evidence="portals_manual.yaml")
        c = upsert(row["name"], d, discovered_from="manual")
        done.append(f"{c.name} ({c.ats_type})")
    write_report()
    return done



def find_company(name: str) -> Company | None:
    from rapidfuzz import fuzz
    norm = normalise_company(name)
    with db.session() as s:
        comps = s.exec(select(Company)).all()
    exact = next((c for c in comps if c.name_norm == norm), None)
    if exact:
        return exact
    best = max(comps, key=lambda c: fuzz.token_set_ratio(norm, c.name_norm), default=None)
    return best if best and fuzz.token_set_ratio(norm, best.name_norm) >= 88 else None


async def jobs_at(name: str):
    """Current matching jobs at one company: its own portal if known, otherwise Arbeitsagentur by employer name.
    Returns (company or None, jobs, where-from text)."""
    from . import filters
    from .sources import arbeitsagentur
    from .sources.ats import Target, registry
    comp = find_company(name)
    if comp is None:
        comp, _ = await add_by_name(name)
    jobs, source = [], ""
    async with PoliteClient(per_host_delay=0.5) as client:
        if comp.status == "active" and comp.ats_type:
            jobs = await registry()[comp.ats_type].fetch(client, Target(comp.name, comp.ats_id, comp.feed_url, comp.id))
            source = f"its career portal ({comp.ats_type})"
        if not jobs:
            r = await client.get(f"{arbeitsagentur.BASE}/pc/v6/jobs", headers=arbeitsagentur.HEADERS,
                                 params={"arbeitgeber": comp.name, "angebotsart": 1, "size": 50, "page": 1})
            if r.status_code == 200:
                jobs = arbeitsagentur.parse(r.json())
                source = "Arbeitsagentur"
            if not jobs:  # employer filter needs the exact legal name ("Zalando SE"): search by keyword instead
                from rapidfuzz import fuzz
                r = await client.get(f"{arbeitsagentur.BASE}/pc/v6/jobs", headers=arbeitsagentur.HEADERS,
                                     params={"was": comp.name, "angebotsart": 1, "size": 100, "page": 1})
                if r.status_code == 200:
                    jobs = [j for j in arbeitsagentur.parse(r.json())
                            if fuzz.token_set_ratio(normalise_company(j.company_name), comp.name_norm) >= 85]
                    source = "Arbeitsagentur"
    fresh_any = [j for j in jobs if filters.location_ok(j.location, j.remote_type)
                 and filters.title_matches_role(j.title) and not filters.title_excluded(j.title)]
    fresh_any.sort(key=lambda j: j.posted_at.timestamp() if j.posted_at else 0, reverse=True)
    return comp, fresh_any, source
