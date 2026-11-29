"""Stage 3: dedupe + merge (spec §8). Keeps one canonical job; prefers the direct company URL."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

from rapidfuzz import fuzz
from sqlmodel import Session, select

from .ats_detect import normalise_company
from .master_select import normalise_title
from .models import Job
from .schemas import RawJob

BOARD_SOURCES = ("arbeitsagentur", "jobspy_", "gmail_alert")
SENIORITY = re.compile(r"\b(junior|jr|senior|sr|mid|level|i{1,3}|iv)\b\.?")


def source_rank(source: str) -> int:
    """Lower is better: company portals first, then Arbeitsagentur, then other boards."""
    if source.startswith("jobspy_") or source == "gmail_alert":
        return 2
    return 1 if source == "arbeitsagentur" else 0


def first_city(location: str | None, remote_type: str | None = None) -> str:
    if not location:
        return "remote" if remote_type == "remote" else ""
    city = re.split(r"[,;/|(]", location)[0]
    city = normalise_company(city)  # reuse: ascii-fold + punctuation strip
    return {"munchen": "munich", "koln": "cologne", "nurnberg": "nuremberg", "frankfurt am main": "frankfurt"}.get(city, city)


def title_key(title: str) -> str:
    t = normalise_title(title)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def make_dedupe_key(company: str, title: str, location: str | None, remote_type: str | None = None) -> str:
    return f"{normalise_company(company)}|{title_key(title)}|{first_city(location, remote_type)}"


def desc_hash(description: str | None) -> str | None:
    if not description or len(description) < 200:
        return None
    norm = re.sub(r"\W+", "", description.lower())[:3000]
    return hashlib.sha1(norm.encode()).hexdigest()


def same_job(a_company: str, a_title: str, a_city: str, b_company: str, b_title: str, b_city: str) -> bool:
    if normalise_company(a_company) != normalise_company(b_company):
        if fuzz.token_set_ratio(normalise_company(a_company), normalise_company(b_company)) < 90:
            return False
    ta, tb = SENIORITY.sub("", title_key(a_title)), SENIORITY.sub("", title_key(b_title))
    if fuzz.token_sort_ratio(ta, tb) < 90:
        return False
    return not a_city or not b_city or a_city == b_city or "remote" in (a_city, b_city)


def ingest(session: Session, raws: list[RawJob], lookback_days: int = 60) -> tuple[list[Job], int, int]:
    """Insert unseen jobs. Returns (new canonical jobs, already_seen count, merged duplicates count)."""
    since = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    existing = session.exec(select(Job).where(Job.first_seen_at >= since, Job.merged_into.is_(None))).all()
    by_source_id = {(j.source, j.source_job_id) for j in session.exec(select(Job.source, Job.source_job_id)).all()}
    by_key: dict[str, Job] = {j.dedupe_key: j for j in existing}
    # description match only within the same company (boilerplate can repeat across employers)
    by_hash: dict[tuple[str, str], Job] = {(normalise_company(j.company_name), j.desc_hash): j for j in existing if j.desc_hash}
    by_company: dict[str, list[Job]] = {}
    for j in existing:
        by_company.setdefault(normalise_company(j.company_name), []).append(j)

    new: list[Job] = []
    seen = merged = 0
    for r in sorted(raws, key=lambda r: source_rank(r.source)):  # best source becomes canonical
        if (r.source, r.source_job_id) in by_source_id:
            seen += 1
            continue
        key = make_dedupe_key(r.company_name, r.title, r.location, r.remote_type)
        h = desc_hash(r.description)
        canon = by_key.get(key) or (by_hash.get((normalise_company(r.company_name), h)) if h else None)
        if canon is None:
            city = first_city(r.location, r.remote_type)
            for cand in by_company.get(normalise_company(r.company_name), []):
                if same_job(r.company_name, r.title, city, cand.company_name, cand.title,
                            first_city(cand.location, cand.remote_type)):
                    canon = cand
                    break
        job = Job(company_name=r.company_name, title=r.title, title_norm=title_key(r.title), location=r.location,
                  remote_type=r.remote_type, url=r.url, apply_url=r.apply_url, source=r.source,
                  source_job_id=r.source_job_id, posted_at=r.posted_at, description=r.description,
                  dedupe_key=key, desc_hash=h)
        if canon is not None:
            if canon.id is None:
                session.flush()
            job.merged_into = canon.id
            job.status = "merged"
            # a better source supplies the canonical apply link and missing details
            if source_rank(r.source) < source_rank(canon.source):
                canon.apply_url = r.apply_url or canon.apply_url
            canon.description = canon.description or r.description
            canon.posted_at = canon.posted_at or r.posted_at
            session.add(canon)
            merged += 1
        else:
            new.append(job)
            by_key[key] = job
            if h:
                by_hash[(normalise_company(r.company_name), h)] = job
            by_company.setdefault(normalise_company(r.company_name), []).append(job)
        session.add(job)
        by_source_id.add((r.source, r.source_job_id))
    session.commit()
    for j in new:
        session.refresh(j)
    return new, seen, merged
