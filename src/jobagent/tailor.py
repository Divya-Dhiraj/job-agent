"""Stage 5: tailor CV + cover letter in Resume Matcher, then run the quality gate.

Per queued job: pick the base CV (analyst / developer / ai) -> upload JD -> preview (CV + letter +
review, conservative extrapolation, JD language) -> confirm (RM saves + auto-exports to the Desktop
folder) -> fetch PDFs -> quality gate. On a hard fail: delete that tailored copy in RM and retry
(max 2 regenerations), then flag for the user.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlmodel import select

from . import config, db, quality_gate
from .filters import detect_language
from .master_select import choose_master
from .models import Application, Job, JobExtract, Run
from .resume_matcher import BaseCV, ResumeMatcher

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3  # first try + 2 regenerations (each RM draft takes ~4-5 min)


def _safe(s: str, n: int = 40) -> str:
    s = re.sub(r"[^\w\-]+", "_", s, flags=re.UNICODE).strip("_")
    return s[:n] or "x"


def output_dir(job: Job) -> Path:
    d = config.OUTPUT_DIR / "applications" / f"{datetime.now():%Y-%m-%d}_{_safe(job.company_name)}_{_safe(job.title)}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_names(cv: BaseCV, company: str, language: str) -> tuple[str, str]:
    name = (cv.data.get("personalInfo") or {}).get("name") or "Candidate"
    parts = [p.capitalize() for p in name.split()]
    first, last = parts[0], (parts[-1] if len(parts) > 1 else "")
    stem = "_".join(x for x in (first, last) if x)
    letter = "Anschreiben" if language == "de" else "Cover_Letter"
    return f"{stem}_CV_{_safe(company, 30)}.pdf", f"{stem}_{letter}_{_safe(company, 30)}.pdf"


def jd_for_rm(job: Job) -> str:
    return f"{job.title}\n{job.company_name}\n{job.location or ''}\n\n{job.description or ''}"


# Resume Matcher's tailoring options, in plain words (same choices as its Tailor page).
LANGUAGES = {"auto": "🔤 Same as the job ad", "en": "🇬🇧 English", "de": "🇩🇪 Deutsch"}
BASE_CVS = {"auto": "⚡ Auto (match role dynamically)", "analyst": "📊 Analyst Master CV",
            "ai": "🤖 AI & ML Master CV", "developer": "💻 Developer Master CV", "sap": "🧾 SAP Master CV"}
STYLES = {"nudge": ("🪶 Light touch", "Small edits so your CV fits the job. Safest."),
          "keywords": ("🔑 Keywords", "Works the job ad's key terms into your existing points."),
          "full": ("🎯 Full tailor", "Rewrites more of the CV around the job ad.")}
STRETCH = {"conservative": ("🛡 Strict", "Only says what your CV already says."),
           "aggressive": ("💪 Bolder", "Translates your experience into the job's terms more freely. "
                                      "Anything not in your CV is flagged for you to check.")}


def clean_options(opts: dict | None) -> dict:
    """Keep only valid choices; missing ones fall back to the defaults (auto language, settings' style, strict)."""
    opts = opts or {}
    out = {}
    if opts.get("language") in LANGUAGES:
        out["language"] = opts["language"]
    if opts.get("style") in STYLES:
        out["style"] = opts["style"]
    if opts.get("stretch") in STRETCH:
        out["stretch"] = opts["stretch"]
    if opts.get("base_cv") in BASE_CVS:
        out["base_cv"] = opts["base_cv"]
    return out


def default_options() -> dict:
    from .resume_matcher import settings as rm_settings
    try:
        tcfg = config.rules().get("tailor") or {}
    except Exception:
        tcfg = {}
    rm = rm_settings()
    lang = tcfg.get("language") if tcfg.get("language") in LANGUAGES else "auto"
    style = tcfg.get("style") if tcfg.get("style") in STYLES else rm.get("tailor_prompt", "full")
    if style not in STYLES:
        style = "full"
    stretch = tcfg.get("stretch") if tcfg.get("stretch") in STRETCH else rm.get("tailor_extrapolation", "aggressive")
    if stretch not in STRETCH:
        stretch = "aggressive"
    return {"language": lang, "style": style, "stretch": stretch, "base_cv": "auto"}


def tailor_one(rm: ResumeMatcher, app: Application, job: Job, ex: JobExtract | None,
               options: dict | None = None) -> Application:
    from . import busy
    with busy.work(getattr(app, "id", None), options):          # a code update waits until this CV is finished
        return _tailor_one(rm, app, job, ex, options)


def _tailor_one(rm: ResumeMatcher, app: Application, job: Job, ex: JobExtract | None,
                options: dict | None = None) -> Application:
    opts = {**default_options(), **clean_options(options)}
    from .master_select import cv_for
    choice = cv_for(job.title, job.description)          # SAP jobs → SAP master, else the area's master
    chosen_family = opts["base_cv"] if opts.get("base_cv") in BASE_CVS and opts["base_cv"] != "auto" else choice.family
    reason = f"pinned to {chosen_family}" if chosen_family != choice.family else choice.reason
    base = rm.base_cv(chosen_family)
    # "Same as the job ad": a German posting gets a German CV and Anschreiben (detected now if it wasn't yet,
    # e.g. a job added by link or from the extension)
    ad_lang = job.language or (detect_language(job.description or "") if job.description else None)
    language = opts["language"] if opts["language"] in ("en", "de") else ("de" if ad_lang == "de" else "en")
    rm_job_id = rm.upload_job(jd_for_rm(job), base.resume_id)
    facts = rm.all_facts_text(chosen_family) if hasattr(rm, "all_facts_text") else base.as_text()
    attempts: list[dict] = []
    gate = None
    tailored_id = None
    cv_pdf = letter_pdf = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        draft = rm.preview(base.resume_id, rm_job_id, language, prompt_id=opts["style"], extrapolation=opts["stretch"])
        if base.data.get("personalInfo"):
            # RM refuses to save drafts whose personal info changed; it must match the base CV exactly anyway
            draft.resume["personalInfo"] = base.data["personalInfo"]
        if draft.cover_letter:   # your real start date (answer bank), not the date the ad mentions
            from .letter_fix import earliest_start, fix as fix_start
            draft.data["cover_letter"], _ = fix_start(draft.cover_letter, language, earliest_start(), job.description or "")
        tailored_id = rm.confirm(draft, job.company_name, job.title)
        try:
            cv_pdf = rm.cv_pdf(tailored_id, lang=language)
            letter_pdf = rm.letter_pdf(tailored_id, lang=language)
        except TypeError:
            cv_pdf, letter_pdf = rm.cv_pdf(tailored_id), rm.letter_pdf(tailored_id)
        gate = quality_gate.check(
            base_cv_text=facts, tailored_cv_text=draft.cv_text(), letter_text=draft.cover_letter,
            company=job.company_name, role=job.title, must_have=(ex.must_have if ex else []) or [],
            contact_person=ex.contact_person if ex else None, language=language, cv_pdf=cv_pdf, letter_pdf=letter_pdf)
        gate.warnings = [*gate.warnings, *quality_gate.style_notes(draft.resume)]   # bullets >20 words, weak openings
        attempts.append({"attempt": attempt, "rm_resume_id": tailored_id, **gate.as_dict()})
        letter_text = draft.cover_letter
        if gate.passed:
            break
        if not draft.cover_letter and gate.hard_fail == ["no cover letter generated"]:
            # Resume Matcher's AI gave up on the letter (Gemini overloaded) — remaking the CV won't help now
            try:
                rm.http.delete(f"/api/v1/resumes/{tailored_id}")
            except Exception:
                pass
            raise RuntimeError("cover letter temporarily unavailable (Resume Matcher's AI is busy) — will retry")
        log.info("QA failed (attempt %d) for job %s: %s", attempt, job.id, gate.feedback())
        if attempt < MAX_ATTEMPTS:
            try:
                rm.http.delete(f"/api/v1/resumes/{tailored_id}")  # drop the failed copy we just created
            except Exception:
                pass

    out = output_dir(job)
    cv_name, letter_name = file_names(base, job.company_name, language)
    (out / cv_name).write_bytes(cv_pdf or b"")
    if letter_pdf:
        (out / letter_name).write_bytes(letter_pdf)
    (out / "jd.md").write_text(f"# {job.title} — {job.company_name}\n\n{job.location or ''}\n\n<{job.url}>\n\n{job.description or ''}\n",
                               encoding="utf-8")
    (out / "letter.txt").write_text(letter_text or "", encoding="utf-8")
    meta = {"job_id": job.id, "company": job.company_name, "title": job.title, "url": job.url,
            "apply_url": job.apply_url, "base_cv": chosen_family, "base_cv_reason": reason,
            "language": language, "options": opts, "rm_job_id": rm_job_id, "rm_resume_id": tailored_id,
            "dashboard": rm.dashboard_link(tailored_id) if tailored_id else None, "attempts": attempts}
    (out / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    app.tailored_cv_path = str(out / cv_name)
    app.letter_path = str(out / letter_name) if letter_pdf else None
    app.quality_report = {"passed": gate.passed, "hard_fail": gate.hard_fail, "warnings": gate.warnings,
                          "coverage": gate.coverage, "base_cv": chosen_family, "rm_resume_id": tailored_id,
                          "dashboard": meta["dashboard"], "attempts": len(attempts), "language": language,
                          "options": opts}
    app.status = "awaiting_approval" if gate.passed else "qa_failed"
    job.status = "awaiting_approval" if gate.passed else "qa_failed"
    if app.id:                      # you removed / skipped / submitted it while it was being made: your choice stays
        with db.session() as s2:
            fresh = s2.get(Application, app.id)
            if fresh and fresh.status in ("removed", "skipped", "submitted", "applied", "received"):
                app.status = fresh.status
                job.status = s2.get(Job, job.id).status if job.id else job.status
    return app


MAX_TAILOR_RETRIES = 12  # temporary errors (Resume Matcher busy, AI out of quota) are retried this often (~10 h)
RETRY_WAIT_MIN = 10      # minutes before the 1st retry, 20 before the 2nd …


def _tailor_app(app_id: int, run: Run | None) -> bool:
    rm = ResumeMatcher()  # one client per worker thread
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        try:
            tailor_one(rm, app, job, s.get(JobExtract, job.id), options_of(app))   # your chosen CV / language / style
            ok = True
        except Exception as exc:
            from .transient import is_temporary
            tries = int((app.quality_report or {}).get("retry", 0))
            if is_temporary(exc) and tries < MAX_TAILOR_RETRIES:
                # Resume Matcher / Gemini busy: try again later (next batch or next search), never a failed card
                log.info("tailoring job %s postponed (%s): %s", job.id, tries + 1, str(exc)[:160])
                wait = min(RETRY_WAIT_MIN * (tries + 1), 60)   # 10, 20 … at most an hour apart
                app.status, job.status = "queued", "queued"
                app.quality_report = {**(app.quality_report or {}), "retry": tries + 1, "last_error": str(exc)[:200],
                                      "next_try": (datetime.now(timezone.utc) + timedelta(minutes=wait)).isoformat()}
                s.add(app); s.add(job); s.commit()
                return False
            log.exception("tailoring failed for job %s", job.id)
            app.status, job.status = "qa_failed", "qa_failed"
            app.quality_report = {"passed": False, "hard_fail": [f"tailoring error: {exc}"[:300]]}
            if run is not None:
                run.errors.append({"stage": "tailor", "job": job.id, "error": str(exc)[:200]})
            ok = False
        s.add(app); s.add(job); s.commit()
    if ok:
        _predraft_outreach(app_id)
    return ok


def _predraft_outreach(app_id: int) -> None:
    """✉️ The ad names a recruiter / hiring manager: have the short email ready to check in the dashboard (never sent).
    Not when you've chosen 'Only when I click' — then it's written when you open the email window."""
    if not int(config.rules()["caps"].get("pretailor_top_n", 10) or 0):
        return
    try:
        from .apply import recruiter_email
        with db.session() as s:
            app = s.get(Application, app_id)
            job = s.get(Job, app.job_id)
            needed = app.channel != "email" and not (app.quality_report or {}).get("recruiter_email") \
                and recruiter_email.contacts(job, s.get(JobExtract, job.id))
        if needed:
            recruiter_email.draft(app_id)
    except Exception as exc:          # a draft is a bonus — never fail tailoring over it
        log.info("recruiter email pre-draft skipped for application %s: %s", app_id, str(exc)[:120])


def retry_waiting() -> int:
    """Background: CVs waiting because the AI was busy / out of quota are made once their retry time has come.
    Skips the round while a search is running (it tailors them itself), so nothing is made twice."""
    from .orchestrator import RunInProgress, run_lock
    now = datetime.now(timezone.utc).isoformat()
    with db.session() as s:
        due = [a.id for a in s.exec(select(Application).where(Application.status == "queued")).all()
               if ((a.quality_report or {}).get("next_try") or "") <= now and (a.quality_report or {}).get("retry")]
    if not due:
        return 0
    try:
        with run_lock(wait=False):
            return tailor_queued()
    except RunInProgress:
        return 0


def tailor_queued(run: Run | None = None) -> int:
    """Tailor every queued application, `tailor_parallel` at a time."""
    from concurrent.futures import ThreadPoolExecutor
    ResumeMatcher().health()
    now = datetime.now(timezone.utc).isoformat()
    with db.session() as s:
        ids = [a.id for a in s.exec(select(Application).where(Application.status == "queued")).all()
               if ((a.quality_report or {}).get("next_try") or "") <= now]       # postponed ones wait their turn
    workers = max(1, int(config.rules()["caps"].get("tailor_parallel", 2)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return sum(pool.map(lambda i: _tailor_app(i, run), ids))


def prepare_more(n: int = 5) -> int:
    """'Prepare more': queue the next n best matches and tailor them now."""
    from .scoring import build_queue
    with db.session() as s:
        queued = build_queue(s, limit=n)
    return tailor_queued() if queued else 0


def retailor(application_id: int, options: dict | None = None) -> Application:
    """Re-run tailoring for one application ('Retry', or 'Remake' with another language / style / stretch).
    Without options it reuses the ones this application was last made with."""
    rm = ResumeMatcher()
    with db.session() as s:
        app = s.get(Application, application_id)
        job = s.get(Job, app.job_id)
        opts = {**((app.quality_report or {}).get("options") or {}), **clean_options(options)}
        try:
            tailor_one(rm, app, job, s.get(JobExtract, job.id), opts)
        except Exception as exc:
            from .transient import is_temporary
            log.exception("re-tailoring failed for job %s", job.id)
            app.status, job.status = "qa_failed", "qa_failed"
            msg = ("Resume Matcher / Gemini was busy — press Remake again in a few minutes"
                   if is_temporary(exc) else f"tailoring error: {exc}"[:300])
            app.quality_report = {**(app.quality_report or {}), "passed": False, "hard_fail": [msg]}
        app.created_at = app.created_at or datetime.now(timezone.utc)
        s.add(app); s.add(job); s.commit(); s.refresh(app)
        return app


def refresh_contact_details(application_id: int, old_values: list[str] | None = None) -> dict:
    """Copy the base CV's current personal info (email, phone…) into this application's tailored CV and cover
    letter in Resume Matcher, then re-download both PDFs. Used after the user changes their contact details."""
    rm = ResumeMatcher()
    with db.session() as s:
        app = s.get(Application, application_id)
        job = s.get(Job, app.job_id)
        qr = dict(app.quality_report or {})
        rid = qr.get("rm_resume_id")
        if not rid:
            return {"updated": False, "reason": "no tailored CV in Resume Matcher"}
        base = rm.base_cv(qr.get("base_cv") or choose_master(job.title, job.description).family)
        tailored = rm.get_resume(rid)
        data = tailored["processed_resume"]
        data["personalInfo"] = base.data["personalInfo"]
        rm.http.patch(f"/api/v1/resumes/{rid}", json=data).raise_for_status()
        letter = tailored.get("cover_letter") or ""
        new_email = base.data["personalInfo"].get("email", "")
        for old in old_values or []:
            letter = letter.replace(old, new_email)
        if letter:
            rm.http.patch(f"/api/v1/resumes/{rid}/cover-letter", json={"content": letter}).raise_for_status()
        if app.tailored_cv_path:
            Path(app.tailored_cv_path).write_bytes(rm.cv_pdf(rid))
            Path(app.tailored_cv_path).with_name("letter.txt").write_text(letter, encoding="utf-8")
        if app.letter_path and (pdf := rm.letter_pdf(rid)):
            Path(app.letter_path).write_bytes(pdf)
        return {"updated": True, "email": new_email, "job": f"{job.company_name} — {job.title}"}


def sync_from_resume_matcher(application_id: int) -> bool:
    """Your edits in Resume Matcher win: re-download the tailored CV/letter PDFs and letter text before use."""
    with db.session() as s:
        app = s.get(Application, application_id)
        qr = (app.quality_report or {}) if app else {}
        rid = qr.get("rm_resume_id")
        lang = qr.get("language")
        cv_path, letter_path = (app.tailored_cv_path, app.letter_path) if app else (None, None)
    if not rid or not cv_path:
        return False
    try:
        rm = ResumeMatcher()
        Path(cv_path).write_bytes(rm.cv_pdf(rid, lang=lang))
        record = rm.get_resume(rid)
        if record.get("cover_letter"):
            Path(cv_path).with_name("letter.txt").write_text(record["cover_letter"], encoding="utf-8")
        if letter_path and (pdf := rm.letter_pdf(rid, lang=lang)):
            Path(letter_path).write_bytes(pdf)
        return True
    except Exception as exc:  # Resume Matcher down: keep the files we have
        log.warning("couldn't sync application %s from Resume Matcher: %s", application_id, exc)
        return False


_last_check: dict[int, float] = {}


def refresh_if_changed(application_id: int, min_gap_s: float = 8.0) -> bool:
    """Your edits in Resume Matcher show up everywhere in Job Agent. Cheap when nothing changed (one small request).
    - CV/letter TEXT changed → download the PDFs again and redo the local "not in your CV" check.
    - only the 📄 CV FORMAT changed → just lay the PDFs out again (no check, no AI — the words are the same).
    Returns True if the files were updated after the first look."""
    import hashlib
    import time
    if time.monotonic() - _last_check.get(application_id, 0) < min_gap_s:
        return False
    _last_check[application_id] = time.monotonic()
    with db.session() as s:
        app = s.get(Application, application_id)
        qr = dict((app.quality_report or {}) if app else {})
    rid = qr.get("rm_resume_id")
    if not rid or not app.tailored_cv_path:
        return False
    fp = lambda x: hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()[:16]
    try:
        from .cv_format import params
        rec = ResumeMatcher().get_resume(rid)
        content, fmt = fp([rec.get("processed_resume"), rec.get("cover_letter")]), fp(params())
    except Exception:
        return False                               # Resume Matcher down: keep the files we have
    first = "rm_content" not in qr
    text_changed, format_changed = content != qr.get("rm_content"), fmt != qr.get("rm_format")
    if not (text_changed or format_changed):
        return False
    ok = sync_from_resume_matcher(application_id)  # same request either way: fresh PDFs (+ letter text)
    if ok and text_changed and not first:
        try:
            recheck_cv(application_id)             # the words changed: redo the local "not in your CV" check
        except Exception as exc:
            log.warning("re-check after Resume Matcher edit failed for %s: %s", application_id, exc)
    if ok:
        with db.session() as s:
            a = s.get(Application, application_id)
            extra = {"rm_edited_at": datetime.now(timezone.utc).isoformat()} if text_changed and not first else {}
            a.quality_report = {**(a.quality_report or {}), "rm_content": content, "rm_format": fmt, **extra}
            s.add(a); s.commit()
    return ok and not first


def prepare_job(job_id: int) -> int | None:
    """Prepare (tailor) one specific scored job now — from the Jobs list or Telegram's job browser."""
    with db.session() as s:
        job = s.get(Job, job_id)
        if job is None or job.status not in ("scored", "archived", "applied_before"):
            return None
        app = s.exec(select(Application).where(Application.job_id == job_id)).first() or Application(job_id=job_id)
        app.status, job.status = "queued", "queued"
        s.add(app); s.add(job); s.commit(); s.refresh(app)
        app_id = app.id
    _tailor_app(app_id, None)
    return app_id


def options_of(app: Application) -> dict:
    return {**default_options(), **clean_options((app.quality_report or {}).get("options"))}


def options_text(opts: dict) -> str:
    return " · ".join([LANGUAGES[opts["language"]], STYLES[opts["style"]][0], STRETCH[opts["stretch"]][0]])


def remake(application_id: int, options: dict) -> Application:
    """Make the CV + cover letter again with the chosen options. Shows as 'being tailored' meanwhile."""
    with db.session() as s:
        app = s.get(Application, application_id)
        job = s.get(Job, app.job_id)
        if app.status not in ("awaiting_approval", "qa_failed", "approved", "queued"):
            raise ValueError("This application was already sent.")
        if app.status == "approved":   # the old pre-fill used the old files: approve again after the remake
            app.quality_report = {k: v for k, v in (app.quality_report or {}).items() if k not in ("prefill", "check")}
        app.status = job.status = "queued"
        s.add(app); s.add(job); s.commit()
    return retailor(application_id, options)


def recheck_cv(application_id: int) -> dict:
    """After you edit a CV in Resume Matcher: download it again and redo the local "not in your CV" check."""
    from . import quality_gate
    from .resume_matcher import BaseCV
    sync_from_resume_matcher(application_id)
    rm = ResumeMatcher()
    with db.session() as s:
        app = s.get(Application, application_id)
        job = s.get(Job, app.job_id)
        qr = dict(app.quality_report or {})
        rid = qr.get("rm_resume_id")
        if not rid:
            return {"new_terms": [], "message": "This application has no Resume Matcher CV to check."}
        family = qr.get("base_cv") or choose_master(job.title, job.description).family
        processed = rm.get_resume(rid)["processed_resume"]
        tailored = BaseCV(family, rid, None, processed).as_text()
        found = quality_gate.new_terms(rm.all_facts_text(family), tailored)
        notes = [w for w in (qr.get("warnings") or []) if not w.startswith(("not in your CV", "style:"))
                 and "fact-check couldn't run" not in w]
        notes += quality_gate.style_notes(processed)
        if found:
            notes.insert(0, "not in your CV: " + ", ".join(found))
        qr["warnings"] = notes
        app.quality_report = qr
        s.add(app); s.commit()
    return {"new_terms": found,
            "message": ("✅ Your CV now only says what your base CVs say." if not found else
                        "⚠️ Still not in your base CVs: " + ", ".join(found))}


def ai_instruct(application_id: int, target: str, instruction: str) -> dict:
    """Apply a free-form instruction to ONLY the CV ('cv') or ONLY the cover letter ('letter') in Resume Matcher,
    then re-download the updated PDF(s) into this application's folder and refresh local QA warnings."""
    target = (target or "").strip().lower()
    if target not in ("cv", "letter"):
        raise ValueError("Choose whether to regenerate 'cv' or 'letter'.")
    instruction = (instruction or "").strip()
    if len(instruction) < 3:
        raise ValueError("Please write what you'd like to change.")

    rm = ResumeMatcher()
    with db.session() as s:
        app = s.get(Application, application_id)
        if not app:
            raise ValueError("Application not found.")
        job = s.get(Job, app.job_id)
        qr = dict(app.quality_report or {})
        rid = qr.get("rm_resume_id")
        if not rid:
            raise ValueError("This application has no tailored Resume Matcher draft yet — click Prepare / Try again first.")
        lang = qr.get("language") or ("de" if (job.language or detect_language(job.description or "")) == "de" else "en")
        family = qr.get("base_cv") or choose_master(job.title, job.description).family

    if target == "cv":
        rm.ai_edit_cv(rid, instruction)
        check = recheck_cv(application_id)
        msg = "📄 CV regenerated & PDF updated!"
        if check.get("new_terms"):
            msg += f" (Check flagged terms: {', '.join(check['new_terms'][:5])})"
        return {"ok": True, "target": "cv", "message": msg, "new_terms": check.get("new_terms", [])}

    # target == "letter": regenerate cover letter only, leaving the CV and CV PDF untouched
    letter_text = rm.ai_edit_letter(rid, instruction)
    with db.session() as s:
        app = s.get(Application, application_id)
        job = s.get(Job, app.job_id)
        if app.tailored_cv_path and not app.letter_path:
            base = rm.base_cv(family)
            _, letter_name = file_names(base, job.company_name, lang)
            app.letter_path = str(Path(app.tailored_cv_path).with_name(letter_name))
            s.add(app); s.commit()
        letter_path, cv_path = app.letter_path, app.tailored_cv_path
    if letter_path and (pdf := rm.letter_pdf(rid, lang=lang)):
        Path(letter_path).write_bytes(pdf)
    if cv_path and letter_text:
        Path(cv_path).with_name("letter.txt").write_text(letter_text, encoding="utf-8")
    with db.session() as s:
        app = s.get(Application, application_id)
        if app:
            app.quality_report = {**(app.quality_report or {}), "rm_edited_at": datetime.now(timezone.utc).isoformat()}
            s.add(app); s.commit()
    return {"ok": True, "target": "letter", "message": "✉️ Cover letter regenerated & PDF updated!"}

