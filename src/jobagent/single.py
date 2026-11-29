"""Run ONE job through the whole pipeline — for testing and for jobs the user found themselves.

Input: a job link (company ATS, Arbeitsagentur, any page with JobPosting JSON-LD) or pasted text.
LinkedIn / Indeed / StepStone pages can't be fetched without logging in, so paste the text for those.
Hard filters are reported but don't block (the user explicitly chose this job); cap/cooldown don't apply.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from . import db, filters, scoring
from .dedupe import ingest
from .models import Application, Job, JobExtract
from .schemas import RawJob
from .sources import arbeitsagentur
from .sources.ats import jsonld_generic, personio
from .sources.http import PoliteClient
from .sources.util import html_to_text, parse_dt

NO_FETCH = re.compile(r"linkedin\.com|indeed\.|stepstone\.|glassdoor\.|xing\.com", re.I)


@dataclass
class TryResult:
    steps: list[str] = field(default_factory=list)
    job_id: int | None = None
    application_id: int | None = None
    status: str = "running"
    error: str | None = None


async def fetch_one(url: str) -> RawJob:
    """Best-effort: ATS APIs first (reliable), then JSON-LD on the page."""
    async with PoliteClient(per_host_delay=0.5) as c:
        if m := re.search(r"(?:job-)?boards\.greenhouse\.io/([\w-]+)/jobs/(\d+)", url):
            r = await c.get(f"https://boards-api.greenhouse.io/v1/boards/{m[1]}/jobs/{m[2]}")
            r.raise_for_status()
            j = r.json()
            return RawJob(source="greenhouse", source_job_id=str(j["id"]), company_name=j.get("company_name") or m[1],
                          title=j["title"], url=j["absolute_url"], apply_url=j["absolute_url"],
                          location=(j.get("location") or {}).get("name"), posted_at=parse_dt(j.get("first_published")),
                          description=html_to_text(j.get("content")))
        if m := re.search(r"jobs\.(eu\.)?lever\.co/([\w.-]+)/([\w-]{20,})", url):
            host = "https://api.eu.lever.co" if m[1] else "https://api.lever.co"
            r = await c.get(f"{host}/v0/postings/{m[2]}/{m[3]}?mode=json")
            r.raise_for_status()
            from .sources.ats import lever
            return lever.parse([r.json()], m[2])[0]
        if m := re.search(r"jobs\.ashbyhq\.com/([\w.-]+)/([\w-]{20,})", url):
            from .sources.ats import ashby
            r = await c.get(ashby.API.format(name=m[1]))
            r.raise_for_status()
            for job in ashby.parse(r.json(), m[1]):
                if job.source_job_id == m[2]:
                    return job
        if m := re.search(r"https://([\w-]+)\.jobs\.personio\.(de|com)/job/(\d+)", url):
            base = f"https://{m[1]}.jobs.personio.{m[2]}"
            r = await c.get(f"{base}/xml?language=en")
            r.raise_for_status()
            for job in personio.parse(r.text, m[1], base):
                if job.source_job_id == m[3]:
                    return job
        if m := re.search(r"smartrecruiters\.com/([\w-]+)/(\d{6,})", url):
            from .sources.ats import smartrecruiters
            r = await c.get(f"{smartrecruiters.API.format(cid=m[1])}/{m[2]}")
            r.raise_for_status()
            j = r.json()
            loc = j.get("location") or {}
            job = RawJob(source="smartrecruiters", source_job_id=m[2], company_name=(j.get("company") or {}).get("name") or m[1],
                         title=j["name"], url=f"https://jobs.smartrecruiters.com/{m[1]}/{m[2]}",
                         location=", ".join(x for x in (loc.get("city"), (loc.get("country") or "").upper()) if x),
                         posted_at=parse_dt(j.get("releasedDate")))
            job.apply_url = job.url
            job.description = await smartrecruiters.details(c, job)
            return job
        if m := re.search(r"arbeitsagentur\.de/jobsuche/jobdetail/([\w-]+)", url):
            import base64
            code = base64.b64encode(m[1].encode()).decode()
            r = await c.get(f"{arbeitsagentur.BASE}/pc/v4/jobdetails/{code}", headers=arbeitsagentur.HEADERS)
            r.raise_for_status()
            d = r.json()
            locs = [(l.get("adresse") or {}).get("ort") for l in d.get("stellenlokationen") or []]
            return RawJob(source="arbeitsagentur", source_job_id=m[1], company_name=d.get("firma") or "",
                          title=d.get("stellenangebotsTitel") or "", url=url, apply_url=d.get("externeURL") or url,
                          location=", ".join(x for x in locs if x) + ", Deutschland",
                          posted_at=parse_dt(d.get("datumErsteVeroeffentlichung")),
                          description=html_to_text(d.get("stellenangebotsBeschreibung")))
        # generic page with schema.org JobPosting
        r = await c.get(url, html_page=True)
        r.raise_for_status()
        for jp in jsonld_generic._ld_objects(r.text):
            if job := jsonld_generic.from_jsonld(jp, "", str(r.url)):
                job.source = "manual"
                return job
    raise ValueError("Couldn't read the job from that page. Paste the job description text instead.")


def _known_company_name(raw: RawJob) -> None:
    """Ashby/Lever feeds carry only the slug ('avelios-medical'); use the registered company name."""
    from .models import Company
    with db.session() as s:
        for c in s.exec(select(Company).where(Company.ats_id.is_not(None))).all():
            if c.ats_id and c.ats_id.lower() == raw.company_name.lower():
                raw.company_name = c.name
                return
    if "-" in raw.company_name and " " not in raw.company_name:
        raw.company_name = raw.company_name.replace("-", " ").title()


def _short(exc: Exception) -> str:
    m = str(exc)
    return "AI quota used up" if _ai_out(exc) else (m[:80] + "…" if len(m) > 80 else m)


def _ai_out(exc: Exception) -> bool:
    return bool(re.search(r"quota|rate.?limit|limit · resets|5-hour limit|usage credits|429|503|unavailable|overloaded|"
                          r"high demand|every model", str(exc), re.I))


def _run(raw: RawJob, res: TryResult, options: dict | None = None) -> None:
    from .resume_matcher import ResumeMatcher
    from .tailor import tailor_one
    _known_company_name(raw)
    with db.session() as s:
        new, _, _ = ingest(s, [raw])
        if new:
            job = new[0]
        else:  # seen before, or merged into an existing job from another source
            job = s.exec(select(Job).where(Job.source == raw.source, Job.source_job_id == raw.source_job_id)).first()
            if job.merged_into:
                job = s.get(Job, job.merged_into)
            job.description = job.description or raw.description
        res.job_id = job.id
        res.steps.append(f"Job: {job.title} — {job.company_name} ({job.location or 'location n/a'})")

        v = filters.prefilter(job.title, job.company_name, job.location, job.remote_type, job.posted_at, job.first_seen_at)
        job.language = filters.detect_language(job.description or "")
        lv = filters.language_filter(job.description, job.language)
        notes = [x.reason for x in (v, lv) if not x.keep]
        res.steps.append("Filters: passed" if not notes else f"Filters would drop it ({'; '.join(notes)}) — continuing because you chose it")
        # short writes only: an open write while the AI works would make every other write (logs, cache, the
        # dashboard) wait up to 60 s each — that made "Make my CV" take 5+ minutes
        s.add(job); s.commit()

        # reading + scoring the ad are extras: you asked for a CV, so an AI that's busy / out of quota doesn't stop it
        ex = None
        try:
            ex, model = scoring.extract(job)
            scoring.save_extract(s, job, ex, model)
            s.commit()
            res.steps.append(f"Read the ad ({model}): German {ex.german_level_required or 'not stated'}, "
                             f"must-haves: {', '.join(ex.must_have[:6]) or '—'}")
            lang = filters.language_filter(job.description, job.language, ex.german_level_required)
            if not lang.keep:
                res.steps.append(f"⚠️ A normal search would drop this job: {lang.reason}")
        except Exception as exc:
            s.rollback()
            res.steps.append(f"Couldn't read the ad with AI right now ({_short(exc)}) — making the CV anyway.")
        family = (options or {}).get("base_cv") if (options or {}).get("base_cv") not in (None, "", "auto") else scoring.cv_key_for(job)
        try:
            cv = ResumeMatcher().base_cv(family)
            sc, model = scoring.score(job, ex, cv)
            row = scoring.save_score(s, job, sc, model, family)
            s.commit()
            res.steps.append(f"Match score ({model}, {family} CV): {sc.score}/100 → tier {row.tier}. {sc.reason}")
        except Exception as exc:
            s.rollback()
            res.steps.append(f"No match score right now ({_short(exc)}) — using your {family} CV.")

        app = s.exec(select(Application).where(Application.job_id == job.id)).first() or Application(job_id=job.id)
        app.status = "queued"
        job.status = "queued"
        s.add(app); s.add(job); s.commit(); s.refresh(app)
        res.application_id = app.id
        res.steps.append("Tailoring CV + cover letter in Resume Matcher (takes a few minutes)…")
        try:
            tailor_one(ResumeMatcher(), app, job, s.get(JobExtract, job.id), options)
        except Exception as exc:
            from .transient import is_temporary
            if is_temporary(exc) or _ai_out(exc):
                # the AI behind Resume Matcher is busy / out of quota: it waits and is retried by itself
                from .tailor import RETRY_WAIT_MIN
                app.status = job.status = "queued"
                app.quality_report = {**(app.quality_report or {}), "retry": 1, "last_error": str(exc)[:200],
                                      "options": options or {},
                                      "next_try": (datetime.now(timezone.utc) + timedelta(minutes=RETRY_WAIT_MIN)).isoformat()}
            else:                 # a real problem: flag it, keep a Retry button
                app.status = job.status = "qa_failed"
                app.quality_report = {**(app.quality_report or {}), "passed": False,
                                      "hard_fail": [f"tailoring error: {exc}"[:300]]}
        s.add(app); s.add(job); s.commit()
        q = app.quality_report or {}
        if app.status == "awaiting_approval":
            res.steps.append(f"Quality check passed after {q.get('attempts')} attempt(s). Ready in Review.")
        elif app.status == "queued":
            res.steps.append("⏳ Resume Matcher's AI is busy or out of quota right now. The job is saved and waits in Review — "
                             "I retry by myself every few minutes until the CV + letter are made.")
        else:
            res.steps.append(f"Quality check failed: {'; '.join((q.get('hard_fail') or [])[:3])}. It's in Review with a Retry button.")
        res.status = app.status


def try_job(url: str | None = None, *, text: str | None = None, title: str | None = None,
            company: str | None = None, location: str | None = None, res: TryResult | None = None,
            options: dict | None = None) -> TryResult:
    """options: e.g. {"base_cv": "sap"} — which master CV to tailor from ("auto" / missing = picked for you)."""
    res = res or TryResult()
    try:
        if text and text.strip():
            if not (title and company):
                raise ValueError("With pasted text, also give the job title and company.")
            raw = RawJob(source="manual", source_job_id=f"manual-{datetime.now(timezone.utc):%Y%m%d%H%M%S}",
                         company_name=company.strip(), title=title.strip(), url=url or "https://example.invalid/manual",
                         apply_url=url or None, location=location or "Deutschland", posted_at=datetime.now(timezone.utc),
                         description=text.strip())
        elif url:
            if NO_FETCH.search(url):
                raise ValueError("LinkedIn/Indeed/StepStone/XING pages need a login, so I can't read them. "
                                 "Open the ad, copy the description, and paste it with the title and company.")
            res.steps.append("Reading the job page…")
            raw = asyncio.run(fetch_one(url))
            if title:
                raw.title = title
            if company or not raw.company_name:
                raw.company_name = company or raw.company_name or "Unknown company"
        else:
            raise ValueError("Give a job link or paste the job description.")
        if not (raw.description and len(raw.description) > 150):
            raise ValueError("The job description is too short to tailor from. Paste the full text.")
        _run(raw, res, options)
    except Exception as exc:
        res.status, res.error = "error", f"{exc}"[:400]
    return res
