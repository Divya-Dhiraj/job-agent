"""One pipeline run (spec §4). Single run lock; every stage records counts and errors."""
from __future__ import annotations

import asyncio
import fcntl
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from . import config, db, filters
from .dedupe import ingest
from .discover import discover
from .llm.router import LLMFlagged
from .models import Company, Job, Run
from .schemas import RawJob
from .sources import arbeitsagentur, jobspy_boards
from .sources.ats import Target, registry
from .sources.http import PoliteClient

log = logging.getLogger("jobagent.run")
WORK_PARALLEL = 8   # jobs in flight at once
BATCH_SIZE = 25     # jobs checked, scored and tailored together before the next batch (caps.batch_size)
PORTAL_S = 240          # seconds one career page may take
SLOW_PORTAL_S = 900     # big, rate-limited platforms (Airbus on Workday has 100+ jobs over many pages)
SLOW_ATS = {"workday", "successfactors", "phenom", "oracle", "avature"}
LOCK_PATH = config.DATA_DIR / "run.lock"
PAUSE_FLAG = config.DATA_DIR / "paused"
DETAIL_SOURCES = {"arbeitsagentur": arbeitsagentur.details}


class RunInProgress(RuntimeError):
    pass


@contextmanager
def run_lock(wait: bool = False):
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        fh.close()
        raise RunInProgress("a run is already in progress")
    try:
        fh.write(str(os.getpid()))
        fh.flush()
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def is_paused() -> bool:
    return PAUSE_FLAG.exists()


def set_paused(paused: bool) -> None:
    PAUSE_FLAG.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FLAG.touch() if paused else PAUSE_FLAG.unlink(missing_ok=True)


def due_companies() -> list[Company]:
    now = datetime.now(timezone.utc)
    with db.session() as s:
        comps = s.exec(select(Company).where(Company.status.in_(["active", "weekly"]),
                                             Company.blacklisted == False, Company.ats_type.is_not(None))).all()  # noqa: E712
    out = []
    for c in comps:
        last = c.last_checked.replace(tzinfo=timezone.utc) if c.last_checked and c.last_checked.tzinfo is None else c.last_checked
        if c.crawl_freq == "weekly" and last and now - last < timedelta(days=7):
            continue
        out.append(c)
    return out


async def collect_portals(client, run: Run) -> list[RawJob]:
    comps = due_companies()
    reg = registry()
    pause_after = config.rules()["crawl"]["pause_after_failures"]
    recent_days = config.rules()["crawl"]["daily_if_relevant_within_days"]

    known = _known_ids()
    live = {"done": 0, "total": len(comps), "jobs": 0, "new": 0}
    save_progress(run, stage="portals", **live)

    async def one(c: Company) -> tuple[Company, list[RawJob] | None, str | None]:
        try:
            limit = SLOW_PORTAL_S if c.ats_type in SLOW_ATS else PORTAL_S
            jobs = await asyncio.wait_for(reg[c.ats_type].fetch(client, Target(c.name, c.ats_id, c.feed_url, c.id)), limit)
            res = c, jobs, None
        except Exception as exc:
            jobs, res = [], (c, None, f"{type(exc).__name__}: {str(exc)[:120]}")
        live["done"] += 1
        live["jobs"] += len(jobs)
        live["new"] += sum(1 for j in jobs if (j.source, j.source_job_id) not in known)
        _live_progress(run, stage="portals", **live)
        return res

    results = await asyncio.gather(*(one(c) for c in comps))
    out: list[RawJob] = []
    failed: list[str] = []
    with db.session() as s:
        for c, jobs, err in results:
            row = s.get(Company, c.id)
            row.last_checked = datetime.now(timezone.utc)
            if err:
                row.consecutive_failures += 1
                failed.append(f"{c.name}: {err}")
                if row.consecutive_failures >= pause_after:
                    row.status = "paused"
            else:
                row.consecutive_failures = 0
                row.last_jobs_found = len(jobs)
                now = datetime.now(timezone.utc)
                if any(filters.title_matches_role(j.title) for j in jobs):
                    row.last_relevant_at = now
                ref = row.last_relevant_at or row.discovered_at
                ref = ref.replace(tzinfo=timezone.utc) if ref and ref.tzinfo is None else ref
                row.crawl_freq = "daily" if ref and now - ref < timedelta(days=recent_days) else "weekly"
                for j in jobs:
                    j.company_name = j.company_name or c.name
                out += jobs
            s.add(row)
        s.commit()
    run.per_source_counts["portals_active"] = len(comps)
    run.per_source_counts["portals_ok"] = len(comps) - len(failed)
    run.per_source_counts["portal_jobs"] = len(out)
    if failed:
        run.errors.append({"stage": "portals", "failed": failed})
    return out


async def collect_boards(client, run: Run) -> list[RawJob]:
    from .master_select import board_queries_for
    out: list[RawJob] = []
    known = _known_ids()
    queries = board_queries_for(run.per_source_counts.get("roles"))

    def step(name: str) -> None:
        save_progress(run, stage="boards", step=name, jobs=len(out),
                      new=sum(1 for j in out if (j.source, j.source_job_id) not in known))
    step("Arbeitsagentur")
    try:
        ba = await arbeitsagentur.fetch(client, queries=queries)
        run.per_source_counts["arbeitsagentur"] = len(ba)
        out += ba
    except Exception as exc:
        run.errors.append({"stage": "arbeitsagentur", "error": str(exc)[:200]})
        run.per_source_counts["arbeitsagentur"] = 0
    step("LinkedIn, Indeed, Glassdoor")
    try:
        js, errs = await jobspy_boards.fetch(queries=queries)
        for site in jobspy_boards.SITES:
            run.per_source_counts[f"jobspy_{site}"] = sum(1 for j in js if j.source == f"jobspy_{site}")
        if errs:
            run.errors.append({"stage": "jobspy", "errors": errs})
        out += js
    except Exception as exc:
        run.errors.append({"stage": "jobspy", "error": str(exc)[:200]})
    step("job alert emails")
    try:
        from .sources import gmail_alerts
        alerts = await asyncio.to_thread(gmail_alerts.fetch)
        run.per_source_counts["gmail_alerts"] = len(alerts)
        out += alerts
    except Exception as exc:
        run.errors.append({"stage": "gmail_alerts", "error": str(exc)[:200]})
    return out


def backlog(status: str, days: int = 3) -> list[Job]:
    """Jobs left unprocessed by earlier runs (quota hit, crash, cap) — retried before they go stale."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with db.session() as s:
        q = select(Job).where(Job.status == status, Job.first_seen_at >= since, Job.merged_into.is_(None))
        if status == "kept":
            from .models import Score
            q = q.where(~Job.id.in_(select(Score.job_id)))
        return s.exec(q.order_by(Job.first_seen_at)).all()


RETRY_PAUSE_S = 90      # pause before jobs that met a busy AI are tried once more (rest: next search)
FETCH_TIMEOUT = 90      # seconds for one job description download
JOB_TIMEOUT = 600       # one job may take at most 10 minutes; after that it simply waits for the next batch / run
MAX_ERROR_ROWS = 40     # keep the run record small: further errors are only counted


def _err(run: Run, entry: dict) -> None:
    if len(run.errors) < MAX_ERROR_ROWS:
        run.errors.append(entry)
    else:
        run.per_source_counts["more_errors"] = run.per_source_counts.get("more_errors", 0) + 1


def _add(run: Run, counts: dict) -> None:
    for k, v in counts.items():
        run.per_source_counts[k] = run.per_source_counts.get(k, 0) + v


def _known_ids() -> set[tuple[str, str]]:
    """Jobs already in the database — to count how many collected jobs are new while collecting."""
    try:
        with db.session() as s:
            return set(s.exec(select(Job.source, Job.source_job_id)).all())
    except Exception:
        return set()


_last_save = {"t": 0.0}


def _live_progress(run: Run, **progress) -> None:
    """save_progress at most every 2 seconds (called for every finished career page)."""
    import time
    if time.monotonic() - _last_save["t"] >= 2 or progress.get("done") == progress.get("total"):
        _last_save["t"] = time.monotonic()
        save_progress(run, **progress)


def save_progress(run: Run, **progress) -> None:
    """Write how far the run is into its DB row, so the dashboard / bot can show it while it works.
    A failure here never stops the run."""
    if progress:
        run.per_source_counts["progress"] = {**progress, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        with db.session() as s:
            row = s.get(Run, run.id)
            row.per_source_counts, row.errors = dict(run.per_source_counts), list(run.errors)
            s.add(row); s.commit()
    except Exception as exc:
        log.warning("couldn't save run progress: %s", exc)


async def _each(run: Run, stage: str, ids: list[int], fn) -> list:
    """Run fn(job_id) for every job, WORK_PARALLEL at a time, each with a time limit and its own safety net:
    one broken job is noted and skipped, it never stops the others."""
    work = asyncio.Semaphore(WORK_PARALLEL)

    async def guarded(job_id: int):
        async with work:
            try:
                return await asyncio.wait_for(fn(job_id), JOB_TIMEOUT)
            except Exception as exc:
                run.per_source_counts[f"{stage}_errors"] = run.per_source_counts.get(f"{stage}_errors", 0) + 1
                _err(run, {"stage": stage, "job": job_id, "error": f"{type(exc).__name__}: {exc}"[:200]})
                return None
    return await asyncio.gather(*(guarded(i) for i in ids))


async def enrich_and_filter(client, run: Run, jobs: list[Job], budget: dict | None = None) -> list[Job]:
    """Prefilter, fetch missing JDs, language filter, LLM extraction — several jobs at once.

    The database is only touched in short steps before and after the slow parts (download, AI), so waiting
    jobs never hold a database connection. At most caps.max_llm_jobs_per_run jobs per run get an LLM
    extraction (`budget` is shared by all batches of a run); the rest stay 'found' for the next run."""
    from . import scoring
    from .ats_detect import normalise_company
    caps = config.rules()["caps"]
    max_llm = caps.get("max_llm_jobs_per_run", 150)
    llm_slots = asyncio.Semaphore(caps.get("llm_parallel", 4))
    budget = budget if budget is not None else {"used": 0}
    reg = registry()
    with db.session() as s:
        companies = {c.name_norm: c for c in s.exec(select(Company)).all()}
    counts = {"filtered_out": 0, "kept": 0, "extract_failed": 0, "deferred": 0, "retry_later": 0}

    def save(job_id: int, job: Job, status: str | None, reason: str | None, ex=None, model=None) -> Job:
        with db.session() as s:
            row = s.get(Job, job_id)
            row.description, row.language = job.description, job.language
            if ex is not None:
                scoring.save_extract(s, row, ex, model)
            if status:
                row.status, row.filter_reason = status, reason
            s.add(row); s.commit(); s.refresh(row)
            return row

    async def one(job_id: int) -> Job | None:
        with db.session() as s:                                   # 1. quick local checks
            job = s.get(Job, job_id)
            if job is None or job.status != "found":
                return None
        comp = companies.get(normalise_company(job.company_name))
        v = filters.prefilter(job.title, job.company_name, job.location, job.remote_type, job.posted_at,
                              job.first_seen_at, comp.blacklisted if comp else False, comp.is_agency if comp else False)
        if not v.keep:
            counts["filtered_out"] += 1
            save(job_id, job, "filtered_out", v.reason or None)
            return None
        if not job.description:                                   # 2. download the job ad (no DB held)
            fetcher = DETAIL_SOURCES.get(job.source) or getattr(reg.get(job.source), "details", None)
            if fetcher:
                try:
                    job.description = await asyncio.wait_for(fetcher(client, RawJob(
                        source=job.source, source_job_id=job.source_job_id, company_name=job.company_name,
                        title=job.title, url=job.url, posted_at=job.posted_at)), FETCH_TIMEOUT)
                except Exception as exc:
                    log.info("details failed for %s: %s", job.url, type(exc).__name__)
        job.language = filters.detect_language(job.description or "")
        v = filters.language_filter(job.description, job.language)
        ex = model = None
        if v.keep and job.description:                            # 3. AI reads the ad (no DB held)
            if budget["used"] >= max_llm:
                counts["deferred"] += 1
                save(job_id, job, None, None)                     # stays 'found'; next run picks it up
                return None
            budget["used"] += 1
            try:
                async with llm_slots:
                    ex, model = await asyncio.to_thread(scoring.extract, job)
                v = filters.language_filter(job.description, job.language, ex.german_level_required)
            except LLMFlagged as exc:
                from .transient import is_temporary
                if is_temporary(exc):                     # Gemini busy / quota: try this job again later
                    counts["retry_later"] += 1
                    budget.setdefault("retry_found", set()).add(job_id)
                    save(job_id, job, None, None)         # keeps the downloaded ad; stays 'found'
                    return None
                counts["extract_failed"] += 1
                _err(run, {"stage": "extract", "job": job_id, "error": str(exc)[:200]})
        if v.keep and not job.description:
            v = filters.Verdict(False, "no job description available")
        counts["kept" if v.keep else "filtered_out"] += 1
        row = save(job_id, job, "kept" if v.keep else "filtered_out", v.reason or None, ex, model)   # 4. save
        return row if v.keep else None

    results = await _each(run, "filter", [j.id for j in jobs], one)
    _add(run, counts)
    return [j for j in results if j]


async def score_jobs(run: Run, jobs: list[Job], retry: set | None = None) -> None:
    """Score several jobs at once against the right base CV (base CVs are fetched once per run)."""
    from . import scoring
    slots = asyncio.Semaphore(config.rules()["caps"].get("llm_parallel", 4))
    counts = {"scored": 0, "score_failed": 0, "retry_later": 0}
    families = {j.id: scoring.cv_key_for(j) for j in jobs}   # the CV each job is scored against (SAP jobs → SAP CV)
    for fam in set(families.values()):           # warm the base-CV cache before going parallel
        try:
            await asyncio.to_thread(scoring.base_cv, fam)
        except Exception as exc:
            _err(run, {"stage": "score", "error": f"base CV {fam}: {exc}"[:200]})

    async def one(job_id: int) -> None:
        with db.session() as s:
            job = s.get(Job, job_id)
            ex = s.get(scoring.JobExtract, job_id)
        try:
            cv = scoring.base_cv(families[job_id])
            exo = scoring.JobExtractOut.model_validate(ex.model_dump()) if ex else None
            async with slots:
                sc, model = await asyncio.to_thread(scoring.score, job, exo, cv)
        except Exception as exc:                          # stays 'kept'; scored again in the retry pass / next run
            from .transient import is_temporary
            if is_temporary(exc):
                counts["retry_later"] += 1
                if retry is not None:
                    retry.add(job_id)
                return
            counts["score_failed"] += 1
            _err(run, {"stage": "score", "job": job_id, "error": str(exc)[:200]})
            return
        with db.session() as s:
            scoring.save_score(s, s.get(Job, job_id), sc, model, families[job_id])
            s.commit()
        counts["scored"] += 1

    await _each(run, "score", [j.id for j in jobs], one)
    _add(run, counts)


def _prepare_batch(run: Run, tailor: bool, state: dict, families: set[str] | None = None) -> int:
    """Queue this batch's best matches (within the per-run 'prepare in advance' number) and tailor them now.
    When pretailor_top_n is 0 ('Only when I click'), never auto-queue or auto-tailor during a search."""
    from . import scoring
    if state["top_n"] <= 0:
        return 0
    left = max(0, state["top_n"] - state["queued"])
    with db.session() as s:
        queue = scoring.build_queue(s, limit=left, families=families) if left else []
    state["queued"] += len(queue)
    if not tailor:
        return 0
    if not queue:                                  # nothing new — but postponed ones (RM/Gemini was busy) may be due
        from .models import Application
        with db.session() as s:
            if not s.exec(select(Application.id).where(Application.status == "queued")).first():
                return 0
    try:
        from .tailor import tailor_queued
        return tailor_queued(run)
    except Exception as exc:                       # e.g. Resume Matcher down: they stay queued and are retried
        _err(run, {"stage": "tailor", "error": f"{type(exc).__name__}: {exc}"[:200]})
        return 0


def _batch_notice(made: int, batch: int, batches: int) -> None:
    try:
        from .bot.notify import send
        more = f" · still checking (batch {batch}/{batches})" if batch < batches else ""
        send(f"✨ <b>{made} new application(s) ready</b>{more}",
             [[{"text": "📋 Review now", "callback_data": "rv:0"}]])
    except Exception as exc:
        log.warning("batch notice failed: %s", exc)


def prioritised(jobs: list[Job]) -> list[Job]:
    """Order in which waiting jobs are checked: the preferred role family first (rules.yaml
    caps.prioritise_family, default analyst), then the other clear roles, then unclear titles;
    newest first within each group. So analyst jobs reach Review first and get the 'prepare in advance' slots."""
    from .master_select import title_family
    first = config.rules()["caps"].get("prioritise_family", "analyst")

    def key(j: Job):
        fam = title_family(j.title or "")
        when = (j.posted_at or j.first_seen_at)
        ts = when.replace(tzinfo=timezone.utc).timestamp() if when and when.tzinfo is None else (when.timestamp() if when else 0)
        return (0 if fam == first else 1 if fam else 2, -ts)
    return sorted(jobs, key=key)


def _filter_by_selected_roles(jobs: list[Job], active_roles: set[str], run: Run) -> list[Job]:
    """When searching a subset of role families (e.g. Analyst only):
    - Non-target roles (e.g. HR/Sales/Werkstudent) are still dropped as 'filtered_out' so they don't pile up.
    - Target jobs belonging to UNSELECTED families (e.g. AI or Developer during an Analyst-only search)
      stay untouched in DB so a later search for AI/Developer can still process them."""
    from .master_select import FAMILIES, choose_master, title_family
    if active_roles >= set(FAMILIES):
        return jobs
    kept_for_run: list[Job] = []
    drop_ids: list[tuple[int, str]] = []
    for j in jobs:
        if (excl := filters.title_excluded(j.title or "")):
            drop_ids.append((j.id, f"title excluded ({excl})"))
            continue
        if not filters.title_matches_role(j.title or ""):
            drop_ids.append((j.id, "title not a target role"))
            continue
        fam = title_family(j.title or "") or choose_master(j.title or "", j.description).family
        if fam in active_roles:
            kept_for_run.append(j)
    if drop_ids:
        with db.session() as s:
            for jid, reason in drop_ids:
                row = s.get(Job, jid)
                if row and row.status == "found":
                    row.status, row.filter_reason = "filtered_out", reason
                    s.add(row)
            s.commit()
        _add(run, {"filtered_out": len(drop_ids)})
    return kept_for_run


async def process_waiting(client, run: Run, *, tailor: bool = True, notify: bool = True) -> None:
    """Work through every waiting job in small batches. Each batch is filtered, scored and its best matches
    tailored and saved before the next starts — new applications show up while the run is still going, and a
    crash or restart loses at most the batch in progress."""
    from .master_select import FAMILIES, choose_master, title_family
    active_roles = set(run.per_source_counts.get("roles") or FAMILIES)
    role_subset = active_roles if active_roles < set(FAMILIES) else None
    caps = config.rules()["caps"]
    size = max(1, int(caps.get("batch_size", BATCH_SIZE)))
    found = _filter_by_selected_roles(prioritised(backlog("found")), active_roles, run)
    batches = [found[i:i + size] for i in range(0, len(found), size)] or [[]]
    state = {"top_n": caps.get("pretailor_top_n", 10), "queued": 0}
    budget = {"used": 0}
    kept_before = [j for j in backlog("kept")
                   if not role_subset or (title_family(j.title or "") or choose_master(j.title or "", j.description).family) in role_subset]
    total = len(found)
    run.per_source_counts["waiting"] = total
    for b, chunk in enumerate(batches, 1):
        save_progress(run, stage="checking", batch=b, batches=len(batches), done=(b - 1) * size, total=total)
        kept = await enrich_and_filter(client, run, chunk, budget)
        if b == 1:
            kept = {j.id: j for j in kept_before + kept}.values()
        await score_jobs(run, list(kept), budget.setdefault("retry_kept", set()))
        made = await asyncio.to_thread(_prepare_batch, run, tailor, state, role_subset)
        _add(run, {"tailored": made})
        run.per_source_counts["queued"] = state["queued"]
        if notify and made:
            _batch_notice(made, b, len(batches))
    again_found, again_kept = budget.get("retry_found", set()), budget.get("retry_kept", set())
    if again_found or again_kept:                  # jobs that hit a busy AI get one more go after a pause
        save_progress(run, stage="finishing", batch=len(batches), batches=len(batches), done=total, total=total)
        await asyncio.sleep(RETRY_PAUSE_S)
        budget["retry_found"], budget["retry_kept"] = set(), set()
        with db.session() as s:
            redo = [j for j in (s.get(Job, i) for i in again_found) if j and j.status == "found"]
            rescore = [j for j in (s.get(Job, i) for i in again_kept) if j and j.status == "kept"]
        kept = await enrich_and_filter(client, run, redo, budget)
        await score_jobs(run, rescore + kept)
        made = await asyncio.to_thread(_prepare_batch, run, tailor, state, role_subset)
        _add(run, {"tailored": made})
        if notify and made:
            _batch_notice(made, len(batches), len(batches))
    save_progress(run, stage="finishing", batch=len(batches), batches=len(batches), done=total, total=total)


def progress_info(counts: dict | None) -> dict:
    """How far a running search is: a sentence, a percentage and the numbers so far (dashboard + bot)."""
    c = counts or {}
    p = c.get("progress") or {}
    st = p.get("stage")
    made, kept = c.get("tailored", 0), c.get("kept", 0)
    n = lambda x: f"{x:,}".replace(",", ".")
    stats = {"seen": c.get("collected") or c.get("waiting", 0), "new": c.get("new") or c.get("waiting", 0),
             "checked": 0, "matched": kept, "ready": made}
    pct, text = 0, "Starting…"
    if st == "portals":
        stats.update(seen=p.get("jobs", 0), new=p.get("new", 0))
        pct = round(100 * p.get("done", 0) / max(1, p.get("total", 1)))
        text = f"Career pages: {p.get('done', 0)} of {p.get('total', 0)} checked · {n(p.get('jobs', 0))} jobs · {n(p.get('new', 0))} new"
    elif st == "boards":
        stats.update(seen=c.get("collected", 0) + p.get("jobs", 0), new=c.get("new", 0) + p.get("new", 0))
        pct = 100
        text = f"Job boards: {p.get('step', '…')} · {n(stats['new'])} new jobs so far"
    elif st in ("checking", "finishing"):
        stats["checked"] = p.get("done", 0)
        pct = round(100 * p.get("done", 0) / max(1, p.get("total", 1))) if st == "checking" else 100
        text = (f"Checking new jobs: batch {p.get('batch')} of {p.get('batches')} · {kept} match your rules · "
                f"{made} application(s) ready" if st == "checking" else f"Finishing up · {made} application(s) ready")
    return {"stage": st or "start", "text": text, "pct": pct, "stats": stats}


def progress_text(counts: dict | None) -> str:
    return progress_info(counts)["text"]


def _self_heal() -> None:
    """Small repairs before a run (never stop it)."""
    try:
        from .llm.claude_cli import repair_link
        if (done := repair_link()):
            log.info(done)
    except Exception as exc:
        log.warning("claude link repair failed: %s", exc)


def _close_interrupted() -> None:
    """Runs that never finished (Mac restarted, process killed) are closed; their jobs are simply still waiting."""
    with db.session() as s:
        for r in s.exec(select(Run).where(Run.finished.is_(None))).all():
            r.finished = datetime.now(timezone.utc)
            r.errors = [*(r.errors or []), {"stage": "run", "error": "interrupted — its jobs were picked up by the next run"}]
            s.add(r)
        s.commit()


async def run_pipeline(trigger: str = "schedule", scope: str = "all", *, tailor: bool = True,
                       notify: bool = True, wait: bool = False,
                       roles: list[str] | str | None = None) -> Run:
    with run_lock(wait=wait):
        from . import scoring
        from .master_select import FAMILIES, normalise_roles
        from .settings_store import get_search_roles
        _close_interrupted()
        _self_heal()
        scoring.base_cv.cache_clear()
        if roles is not None:
            active_roles = normalise_roles(roles)
        elif trigger == "schedule":
            active_roles = get_search_roles()
        else:
            active_roles = list(FAMILIES)
        with db.session() as s:
            run = Run(trigger=trigger)
            s.add(run); s.commit(); s.refresh(run)
        run.per_source_counts, run.errors = {"roles": active_roles}, []
        totals = {"collected": 0, "new": 0, "already_seen": 0, "merged": 0}

        def keep(raws: list[RawJob]) -> None:      # saved straight away: a later crash can't lose them
            with db.session() as s:
                new, seen, merged = ingest(s, raws)
            for k, v in zip(totals, (len(raws), len(new), seen, merged)):
                totals[k] += v
            run.per_source_counts.update(totals)

        try:
            async with PoliteClient() as client:
                if scope in ("all", "portals"):
                    try:
                        keep(await collect_portals(client, run))
                    except Exception as exc:
                        log.exception("portals failed")
                        _err(run, {"stage": "portals", "error": f"{type(exc).__name__}: {exc}"[:300]})
                if scope in ("all", "boards"):
                    save_progress(run, stage="boards")
                    try:
                        board = await collect_boards(client, run)
                        keep(board)
                        run.per_source_counts["new_companies"] = await discover(client, board)
                    except Exception as exc:
                        log.exception("boards failed")
                        _err(run, {"stage": "boards", "error": f"{type(exc).__name__}: {exc}"[:300]})
                await process_waiting(client, run, tailor=tailor, notify=notify)
        except Exception as exc:
            log.exception("run failed")
            _err(run, {"stage": "run", "error": f"{type(exc).__name__}: {exc}"[:300]})
        finally:
            run.per_source_counts.pop("progress", None)
            run.finished = datetime.now(timezone.utc)
            with db.session() as s:
                row = s.get(Run, run.id)
                row.finished, row.per_source_counts, row.errors = run.finished, run.per_source_counts, run.errors
                s.add(row); s.commit(); s.refresh(row)
                run = row
        _after_run(run, notify)
        return run


def _after_run(run: Run, notify: bool) -> None:
    try:
        from .reports.excel_export import export
        export()
    except Exception as exc:
        log.warning("excel export failed: %s", exc)
    try:
        from .reports.health import check_after_run
        check_after_run(run)
    except Exception as exc:
        log.warning("health check failed: %s", exc)
    if notify:
        try:
            from .bot.notify import send_digest
            send_digest(run)
        except Exception as exc:
            log.warning("telegram digest failed: %s", exc)
