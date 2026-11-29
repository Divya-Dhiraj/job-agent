"""Local app interface: `jobagent ui` -> http://127.0.0.1:8765 (this Mac only).

Security: binds to 127.0.0.1; rejects foreign Host headers (DNS rebinding) and any state-changing
request that lacks the X-JobAgent header or comes from another origin (CSRF). Files are served
only from the applications output folder.

Remote access (optional, `jobagent remote setup`): Tailscale Serve proxies https://<mac>.<tailnet>.ts.net
to 127.0.0.1. Such requests are recognised by the ts.net Host / Tailscale / X-Forwarded-For headers and
are only accepted when Tailscale says they come from YOUR login (config/remote.yaml).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlmodel import func, select

from .. import config, db, orchestrator, secrets
from ..models import Application, Company, Event, Job, JobExtract, Run, Score

log = logging.getLogger(__name__)

PORT = int(os.environ.get("JOBAGENT_PORT", "8765"))   # JOBAGENT_PORT: a second copy (sandbox) on another port
STATIC = Path(__file__).parent / "static"
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
BOT_PID = config.SHARED_DATA_DIR / "bot.pid"

app = FastAPI(title="Job Agent", docs_url=None, redoc_url=None, openapi_url=None)


@app.on_event("startup")
def _start_retry_loop() -> None:
    """⏳ CVs you asked for while the AI was busy / out of quota are made by themselves later (every 10 minutes)."""
    import time as _t

    def loop():
        try:
            from ..busy import recover
            recover()                      # CVs cut off by a restart are made again
        except Exception as exc:
            log.info("restart recovery skipped: %s", str(exc)[:160])
        _t.sleep(90)
        while True:
            try:
                from ..tailor import retry_waiting
                made = retry_waiting()
                if made:
                    log.info("made %s waiting CV(s)", made)
            except Exception as exc:
                log.info("waiting-CV retry skipped: %s", str(exc)[:160])
            _t.sleep(600)
    if os.environ.get("JOBAGENT_SANDBOX") != "1":
        threading.Thread(target=loop, daemon=True, name="retry-waiting").start()


from ..autoreload import watch as _watch   # noqa: E402

_watch("com.jobagent.ui")


def _remote() -> dict:
    from .. import remote
    try:
        s = remote.settings()
    except Exception:
        return {}
    return s if s.get("enabled") and s.get("host") and s.get("login") else {}


def check_request(headers, method: str) -> str | None:
    """None if the request may proceed, else the reason it is refused."""
    host = headers.get("host")
    rem = _remote()
    via_tailscale = (bool(rem) and host == rem["host"]) or any(
        headers.get(h) for h in ("tailscale-user-login", "tailscale-user-name", "x-forwarded-for"))
    allowed = set(ALLOWED_HOSTS)
    if via_tailscale:
        if not rem:
            return "remote access is off"
        if (headers.get("tailscale-user-login") or "").lower() != str(rem["login"]).lower():
            return "not your Tailscale account"
        allowed.add(rem["host"])
    if host not in allowed:
        return "forbidden host"
    if method != "GET":
        origin = headers.get("origin")
        if headers.get("x-jobagent") != "1" or (origin and origin.split("//")[-1] not in allowed):
            return "forbidden"
    return None


FILL_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET",
             "Access-Control-Allow-Private-Network": "true", "Access-Control-Max-Age": "600"}


EXT_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "X-Ext-Token, Content-Type", "Access-Control-Expose-Headers": "X-Filename",
            "Access-Control-Allow-Private-Network": "true", "Access-Control-Max-Age": "600"}


def _ext_ok(request: Request) -> bool:
    """Fill-engine calls (Chrome extension on this Mac, or the phone bookmark through your Tailscale): this Mac or
    your own Tailscale login only, plus your pairing code."""
    from .. import phonefill
    if check_request(request.headers, "GET"):   # not localhost and not your Tailscale account
        return False
    return phonefill.valid(request.headers.get("x-ext-token"))


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.url.path.startswith("/api/ext/"):   # the fill engine (extension or phone bookmark — any page origin)
        if request.method == "OPTIONS":
            return Response(status_code=403 if check_request(request.headers, "GET") else 204, headers=EXT_CORS)
        if not _ext_ok(request):
            return JSONResponse({"error": "not connected — paste your pairing code in the extension"}, status_code=403,
                                headers=EXT_CORS)
        resp = await call_next(request)
        resp.headers.update(EXT_CORS)
        return resp
    fill_api = request.url.path.startswith("/api/fill/")
    if fill_api and request.method == "OPTIONS":   # browser preflight from a form page (phone bookmark)
        reason = check_request(request.headers, "GET")
        return Response(status_code=403 if reason else 204, headers=FILL_CORS)
    reason = check_request(request.headers, request.method)
    if reason:
        return JSONResponse({"error": reason}, status_code=403, headers=FILL_CORS if fill_api else None)
    resp = await call_next(request)
    if fill_api:
        resp.headers.update(FILL_CORS)
    return resp


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def _iso(dt):
    return _aware(dt).isoformat() if dt else None


# ---------------------------------------------------------------- process helpers

def _launchd_pid(label: str) -> int | None:
    """>0 running, -1 installed but stopped, None not managed by the OS (launchd / Task Scheduler)."""
    from .. import services
    return services.pid(label.removeprefix("com.jobagent."))


def _agent_installed(label: str) -> bool:
    from .. import services
    return services.installed(label.removeprefix("com.jobagent."))


def bot_state() -> dict:
    lpid = _launchd_pid("com.jobagent.bot")
    if lpid and lpid > 0:
        return {"running": True, "managed_by": "launchd", "pid": lpid}
    if BOT_PID.exists():
        from .. import osutil
        try:
            pid = int(BOT_PID.read_text())
        except ValueError:
            pid = 0
        if pid and osutil.pid_alive(pid):
            return {"running": True, "managed_by": "app", "pid": pid}
        BOT_PID.unlink(missing_ok=True)
    return {"running": False, "managed_by": "launchd" if lpid == -1 else None}


def start_bot() -> dict:
    st = bot_state()
    if st["running"]:
        return st
    if _agent_installed("com.jobagent.bot"):
        from .. import services
        services.start("bot")
    else:
        log = (config.SHARED_DATA_DIR / "logs").resolve()
        log.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen([sys.executable, "-m", "jobagent.cli", "bot"], cwd=str(config.ROOT),
                             stdout=open(log / "bot.log", "a"), stderr=subprocess.STDOUT, **__import__("jobagent.osutil", fromlist=["detached"]).detached())
        BOT_PID.write_text(str(p.pid))
    return bot_state()


def stop_bot() -> dict:
    st = bot_state()
    if st.get("managed_by") == "launchd":
        from .. import services
        services.stop("bot")
    elif st["running"]:
        try:
            os.kill(st["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
        BOT_PID.unlink(missing_ok=True)
    return bot_state()


def run_running() -> bool:
    try:
        with orchestrator.run_lock():
            return False
    except orchestrator.RunInProgress:
        return True


# ---------------------------------------------------------------- pages

@app.get("/", response_class=HTMLResponse)
def index():   # never cached: phones and the apps always get the newest version
    return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- installable app (PWA): manifest, offline shell, icons

STATIC = Path(__file__).parent / "static"


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/download/JobAgent.apk")
def download_apk():
    """Your private Android app (built by `jobagent mobile apk`), for the phone to download through Tailscale."""
    p = config.SHARED_OUTPUT_DIR / "JobAgent.apk"
    if not p.is_file():
        raise HTTPException(404, "The Android app hasn't been built yet.")
    return FileResponse(p, media_type="application/vnd.android.package-archive", filename="JobAgent.apk",
                        headers={"Cache-Control": "no-cache"})


@app.get("/icons/{name}")
def icon(name: str):
    p = (STATIC / "icons" / name).resolve()
    if p.parent != (STATIC / "icons").resolve() or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "max-age=86400"})


# ---------------------------------------------------------------- phone bookmark ("Fill with Job Agent")

def _base(request: Request) -> str:
    from .. import remote
    return remote.url() or f"{request.url.scheme}://{request.headers.get('host')}"


def _fill_token_ok(t: str | None) -> None:
    from .. import phonefill
    if not phonefill.valid(t):
        raise HTTPException(403, "this bookmark is out of date — set it up again from /fill/install")


@app.get("/fill/install", response_class=HTMLResponse)
def fill_install(request: Request):
    from .. import phonefill
    return phonefill.install_page(_base(request))


@app.get("/fill/bridge", response_class=HTMLResponse)
def fill_bridge(t: str = ""):
    from .. import phonefill
    _fill_token_ok(t)
    return phonefill.BRIDGE


# ---------------------------------------------------------------- Chrome extension (autofill in your own Chrome)

def _ext_version() -> str:
    """Fingerprint of the extension's files: the extension reloads itself when it changes (no manual ↻)."""
    import hashlib
    h = hashlib.sha1()
    for f in sorted((config.ROOT / "chrome-extension").rglob("*")):
        if f.is_file() and f.suffix in (".js", ".json", ".html", ".css"):
            st = f.stat()
            h.update(f"{f.name}:{st.st_size}:{int(st.st_mtime)}".encode())
    return h.hexdigest()[:12]


@app.get("/api/ext/version")
def ext_version():
    return {"version": _ext_version()}


@app.get("/api/ext/ping")
def ext_ping():
    from ..apply.dispatch import _person
    try:
        p = _person()
        name = f"{p['first_name']} {p['last_name']}".strip()
    except Exception:
        name = ""
    return {"ok": True, "name": name}


@app.post("/api/ext/fill")
async def ext_fill(request: Request):
    from .. import extfill
    b = await request.json()
    return await asyncio.to_thread(extfill.fill, str(b.get("url") or ""), str(b.get("title") or "")[:300],
                                   str(b.get("text") or "")[:8000], list(b.get("fields") or []), str(b.get("alt_url") or ""))


@app.get("/api/ext/file")
def ext_file(ids: str = "", app: int | None = None, combine: int = 0):
    from .. import extfill
    id_list = [x for x in ids.split(",") if x]
    p = extfill.file_for(id_list, app, bool(combine))
    if not p:
        raise HTTPException(404, "file not found")
    name = extfill.display_name(p, id_list)
    mt = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(p.suffix.lower(), "application/pdf")
    return FileResponse(p, media_type=mt, filename=name, headers={"X-Filename": name})


@app.post("/api/ext/agent")
async def ext_agent(request: Request):
    """🧠 Answer agent for the questions the quick fill left empty (one AI call per page)."""
    from .. import answer_agent
    b = await request.json()
    try:
        return await asyncio.to_thread(answer_agent.answer, str(b.get("url") or ""), str(b.get("alt_url") or ""),
                                       str(b.get("title") or ""), str(b.get("text") or "")[:6000], list(b.get("fields") or []))
    except Exception as exc:
        log.warning("answer agent failed: %s", exc)
        return {"answers": {}, "error": "The answer agent couldn't run right now (AI busy) — fill these yourself or try ✨ again."}


@app.post("/api/ext/translate")
async def ext_translate(request: Request):
    """🌐 English for form questions on a non-English page (the panel shows both). Cached per text."""
    from .. import translate
    b = await request.json()
    texts = [str(t or "")[:500] for t in (b.get("texts") or [])][:120]
    lang = translate.lang_of(str(b.get("text") or "")[:3000])
    if not texts or not lang or lang == "en":
        return {"lang": lang, "en": {}}
    try:
        en = await asyncio.to_thread(translate.translate_many, texts, lang)
    except Exception as exc:
        log.info("form question translation failed: %s", exc)
        return {"lang": lang, "en": {}, "error": "couldn't translate right now"}
    return {"lang": lang, "en": {t: e for t, e in zip(texts, en) if e and e.strip().lower() != t.strip().lower()}}


@app.post("/api/ext/claude-brief")
async def ext_claude_brief(request: Request):
    """🤖 Copy for Claude (extension): instruction + everything about you (+ questions Job Agent left open)."""
    from .. import claude_brief
    b = await request.json()
    text = await asyncio.to_thread(claude_brief.prompt, None, str(b.get("url") or ""),
                                   [str(x)[:200] for x in (b.get("leftovers") or [])][:40])
    return {"text": text}


@app.post("/api/ext/chat")
async def ext_chat_ep(request: Request):
    """💬 Chat in the extension panel: a request about this page → reply + actions the panel carries out."""
    from .. import ext_chat
    b = await request.json()
    try:
        return await asyncio.to_thread(ext_chat.ask, str(b.get("message") or ""), str(b.get("url") or ""),
                                       str(b.get("alt_url") or ""), str(b.get("title") or ""),
                                       str(b.get("text") or "")[:6000], list(b.get("fields") or []),
                                       (str(b["focused"]) if b.get("focused") is not None else None),
                                       list(b.get("history") or []))
    except Exception as exc:
        log.warning("ext chat failed: %s", exc)
        return {"reply": "⚠️ I couldn't think right now (AI busy) — try again in a moment.", "actions": [], "error": True}


@app.post("/api/ext/kit")
async def ext_kit(request: Request):
    from .. import extfill
    b = await request.json()
    return await asyncio.to_thread(extfill.kit, str(b.get("url") or ""), str(b.get("alt_url") or ""),
                                   str(b.get("title") or ""), str(b.get("text") or "")[:3000])


@app.post("/api/ext/learn")
async def ext_learn(request: Request):
    from .. import extfill
    b = await request.json()
    return await asyncio.to_thread(extfill.learn, str(b.get("url") or ""), list(b.get("items") or []), bool(b.get("dry")))


@app.post("/api/ext/prepare")
async def ext_prepare(request: Request):
    from .. import extfill
    b = await request.json()
    return extfill.prepare(str(b.get("url") or ""), str(b.get("title") or ""), str(b.get("company") or ""),
                           str(b.get("location") or ""), str(b.get("text") or ""), str(b.get("base_cv") or "") or None)


@app.post("/api/ext/cv-suggest")
async def ext_cv_suggest(request: Request):
    """🎯 Which master CV this job ad would use (the extension shows it, with the other choices)."""
    from .. import extfill
    b = await request.json()
    return extfill.cv_suggestion(str(b.get("title") or "")[:200], str(b.get("text") or "")[:20000])


@app.get("/api/profiles")
def profiles_list():
    """👥 Who this Job Agent works for right now, and the other people set up here."""
    from .. import profiles
    return {"current": config.PROFILE_ID, "name": config.PROFILE_NAME or config.PROFILE_ID, "profiles": profiles.listing()}


@app.post("/api/profiles/use")
def profiles_use(body: dict):
    from .. import profiles
    try:
        return profiles.use(str(body.get("id") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/profiles")
def profiles_create(body: dict):
    """➕ A new person: folders, settings, their own Resume Matcher (starts in the background) and Desktop folder."""
    from .. import profiles
    try:
        out = profiles.create(str(body.get("name") or ""), start_rm=False)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    threading.Thread(target=profiles.start_resume_matcher, args=(out["id"],), daemon=True).start()
    return {**out, "message": f"👥 {out['name']} added. Their Resume Matcher is starting ({out['rm_dashboard']})."}


@app.get("/api/ext/whoami")
def ext_whoami():
    """The extension shows whose files it's using (the active profile)."""
    return {"id": config.PROFILE_ID, "name": config.PROFILE_NAME}


@app.post("/api/ext/unpin")
def ext_unpin():
    """↺ in the panel: stop carrying the last CV + letter to every tab."""
    from .. import extfill
    extfill.unpin()
    return {"ok": True}


@app.post("/api/ext/read-job")
async def ext_read_job(request: Request):
    """🧠 Read the job ad on a page the extension couldn't read by itself (title, company, the ad's own text)."""
    from starlette.concurrency import run_in_threadpool
    from .. import jd_reader
    b = await request.json()
    return await run_in_threadpool(jd_reader.read, str(b.get("url") or ""), str(b.get("title") or ""),
                                   str(b.get("text") or ""), str(b.get("site_name") or ""), str(b.get("h1") or ""))


@app.post("/api/ext/find-jd")
async def ext_find_jd(request: Request):
    """🔎 The ad isn't on this page: find it on the web (you confirm before it's used)."""
    from starlette.concurrency import run_in_threadpool
    from .. import jd_search
    b = await request.json()
    return await run_in_threadpool(jd_search.find, str(b.get("title") or ""), str(b.get("company") or ""),
                                   str(b.get("location") or ""))


@app.get("/api/ext/prepare")
def ext_prepare_status(key: str = ""):
    from .. import extfill
    return extfill.prepare_status(key)


@app.get("/api/ext/expected")
def ext_expected(url: str = "", alt: str = "", t: str = ""):
    from .. import extfill
    return extfill.expected(url, alt, t[:4000])


@app.get("/api/ext/answers")
def ext_answers():
    from .. import extfill
    return {"answers": extfill.answers_list()}


@app.post("/api/ext/answers")
async def ext_answer_set(request: Request):
    from .. import extfill
    b = await request.json()
    extfill.answer_set(str(b.get("q") or ""), None if b.get("delete") else str(b.get("a") or ""))
    return {"answers": extfill.answers_list()}


@app.get("/api/ext/profile")
def ext_profile():
    from .. import extfill
    return {"details": extfill.details(), "attachments": extfill.attachment_rules(), "docs": extfill.doc_choices()}


@app.post("/api/ext/profile")
async def ext_profile_set(request: Request):
    from .. import extfill
    b = await request.json()
    try:
        await asyncio.to_thread(extfill.set_detail, str(b.get("key") or ""), str(b.get("value") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"details": extfill.details()}


@app.post("/api/ext/attachments")
async def ext_attachments(request: Request):
    from .. import extfill
    b = await request.json()
    return {"attachments": extfill.save_attachment_rules(list(b.get("rules") or []))}


@app.get("/api/extension")
def extension_info():
    """For the Setup page: the pairing code and where the extension folder is."""
    from .. import phonefill
    return {"code": phonefill.token(), "folder": str(config.ROOT / "chrome-extension")}


@app.get("/fill/engine.js")
def fill_engine():
    """The fill engine (same code as the Chrome extension) for the phone bookmark."""
    js = (config.ROOT / "chrome-extension" / "content.js").read_text(encoding="utf-8")
    return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-cache", **EXT_CORS})


@app.get("/api/fill/pack")
def fill_pack(request: Request, t: str = "", u: str = "", app: int | None = None):
    from .. import phonefill
    _fill_token_ok(t)
    return phonefill.pack(u, _base(request), app)


@app.get("/api/fill/file")
def fill_file(t: str = "", app: int = 0, f: str = "cv"):
    from .. import phonefill
    _fill_token_ok(t)
    if f in ("cv", "letter") and app:
        from ..tailor import refresh_if_changed
        refresh_if_changed(app)
    p = phonefill.file_path(app, f)
    if not p:
        raise HTTPException(404, "file not found")
    return FileResponse(p, media_type="application/pdf", filename=p.name)


@app.get("/api/fill/remember")
def fill_remember(t: str = "", q: str = "", a: str = ""):
    """A chip tapped in the phone bookmark's panel: remember it for next time (short answers only)."""
    from ..apply.answers import save_custom_answer
    _fill_token_ok(t)
    q, a = q.strip()[:200], a.strip()[:300]
    if q and a and len(a) <= 120:
        save_custom_answer(q, a)
    return {"ok": True}


# ---------------------------------------------------------------- native phone vault sync (Tailscale-only)

@app.get("/api/mobile/sync")
def mobile_sync():
    from .. import phonefill
    return phonefill.mobile_bundle()


@app.get("/api/mobile/file")
def mobile_file_dl(app: int = 0, kind: str = "cv"):
    from .. import phonefill
    if kind in ("cv", "letter") and app:          # the phone app's files: your latest Resume Matcher edits
        from ..tailor import refresh_if_changed
        refresh_if_changed(app)
    p = phonefill.mobile_file(app, kind)
    if not p or not p.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(p, media_type="application/pdf", filename=p.name, headers={"Cache-Control": "no-cache"})


@app.get("/api/mobile/doc/{doc_id}")
def mobile_doc_dl(doc_id: str):
    from .. import documents
    d = documents.get(doc_id)
    if not d or not d.path.is_file():
        raise HTTPException(404, "document not found")
    return FileResponse(d.path, media_type="application/pdf", filename=d.file, headers={"Cache-Control": "no-cache"})


@app.get("/api/mobile/doc_group/{doc_type}")
def mobile_doc_group_dl(doc_type: str):
    from .. import phonefill
    p = phonefill.mobile_doc_group(doc_type)
    if not p or not p.is_file():
        raise HTTPException(404, "document group not found")
    return FileResponse(p, media_type="application/pdf", filename=p.name, headers={"Cache-Control": "no-cache"})


@app.post("/api/mobile/remember")
def mobile_remember_post(body: dict[str, Any]):
    from .. import phonefill
    saved = phonefill.mobile_remember(body.get("items") or [])
    return {"ok": True, "saved": saved}


@app.get("/live/{app_id}", response_class=HTMLResponse)
def live_page(app_id: int):
    from .. import recent
    recent.note(None, app_id, "fill")
    return HTMLResponse((STATIC / "live.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- live form (pre-filled form driven from the phone)

LIVE_CMDS = {"tap", "type", "key", "scroll", "choose", "fill", "missing", "back", "close",
             "autofill", "suggest", "fill_many", "files", "upload",
             "fields", "set_field", "clear_file", "attach", "next", "sitecheck"}   # attach_paths: only from /phonefile below


def _live_app(app_id: int) -> tuple[Application, Job]:
    with db.session() as s:
        a = s.get(Application, app_id)
        if not a:
            raise HTTPException(404, "no such application")
        return a, s.get(Job, a.job_id)


async def _live_call(app_id: int, cmd: dict, timeout: float = 45):
    from ..apply import live
    st = live.read_state(app_id)
    if not live.is_open(app_id) or not st.get("port"):
        raise HTTPException(409, "the form isn't open")
    async with httpx.AsyncClient(timeout=timeout) as c:
        return await c.post(f"http://127.0.0.1:{st['port']}/", json=cmd, headers={"X-Token": st["token"]})


@app.get("/api/live/{app_id}")
def live_state(app_id: int):
    from ..apply import live
    a, j = _live_app(app_id)
    st = live.read_state(app_id)
    phase = st.get("phase") if (live.is_open(app_id) or st.get("phase") == "failed") else "closed"
    if phase == "ready" and st.get("version") != live.VERSION:
        phase = "outdated"   # opened by older code: the page restarts it
    return {"title": j.title, "company": j.company_name, "status": a.status, "phase": phase,
            "mode": st.get("mode"), "blocked": st.get("blocked"), "error": st.get("error"),
            "filled": st.get("filled"), "uploaded": st.get("uploaded") or [], "missing": st.get("missing") or [],
            "auto": st.get("auto")}


@app.post("/api/live/{app_id}/start")
async def live_start(app_id: int):
    from ..apply import live
    _live_app(app_id)
    if live.is_open(app_id):
        return {"started": False, "phase": live.read_state(app_id).get("phase")}
    log = config.SHARED_DATA_DIR / "logs"
    log.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([sys.executable, "-m", "jobagent.apply.open_form", str(app_id), "--remote"], cwd=str(config.ROOT),
                     stdout=open(log / "open_form.log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
    return {"started": True, "phase": "filling"}


@app.post("/api/live/{app_id}/restart")
async def live_restart(app_id: int):
    """Close a form session started by older code and open a fresh one."""
    from ..apply import live
    try:
        await _live_call(app_id, {"cmd": "close"}, timeout=10)
    except Exception:
        pass
    for _ in range(25):
        if not live.is_open(app_id):
            break
        await asyncio.sleep(0.4)
    if live.is_open(app_id):
        try:
            os.kill(int(live.read_state(app_id)["pid"]), signal.SIGTERM)
        except Exception:
            pass
        await asyncio.sleep(1)
    live.close(app_id)
    return await live_start(app_id)


@app.get("/api/live/{app_id}/frame")
async def live_frame(app_id: int, request: Request, q: str = "fast", full: int = 0):
    r = await _live_call(app_id, {"cmd": "frame", "quality": q, "full": bool(full),
                                  "etag": request.headers.get("if-none-match", "").strip('"')})
    if r.headers.get("content-type") != "image/jpeg":
        meta = r.json() if r.headers.get("content-type") == "application/json" else {}
        if meta.get("same"):
            return Response(status_code=304, headers={"ETag": f'"{meta["etag"]}"', "X-Meta": json.dumps(meta)})
        raise HTTPException(502, r.text[:200])
    return Response(r.content, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store", "X-Meta": r.headers.get("x-meta", "{}")})


@app.post("/api/live/{app_id}/cmd")
async def live_cmd(app_id: int, request: Request):
    body = await request.json()
    if body.get("cmd") not in LIVE_CMDS:
        raise HTTPException(400, "unknown command")
    if body["cmd"] == "attach":   # files sent from the phone become paths here — the phone never sends paths
        ids = [str(x) for x in (body.get("docs") or [])]
        body["paths"] = [str(_staged[x]) for x in ids if x in _staged and _staged[x].is_file()]
        body["docs"] = [x for x in ids if not x.startswith("up:")]
    slow = body["cmd"] in ("autofill", "fill_many", "upload", "suggest", "attach", "next", "set_field")
    r = await _live_call(app_id, body, timeout=100 if slow else 45)
    out = r.json()
    if isinstance(out, dict) and "missing" in out:
        from ..apply import live
        live.write_state_external(app_id, missing=[{k: v for k, v in m.items() if k != "suggestions"}
                                                   for m in out.get("missing") or []])
    return out


_staged: dict[str, Path] = {}   # "up:<id>" → a file sent from the phone and not kept in the library


@app.post("/api/live/{app_id}/stage")
async def live_stage(app_id: int, request: Request):
    """One file picked on the phone → saved on the Mac. Kept in the documents library (default) it gets a normal
    document id; otherwise a temporary "up:…" id. The phone then attaches any mix of ids in one go."""
    import secrets as pysecrets
    import tempfile
    from urllib.parse import unquote
    from ..documents import TYPES, add, guess_type
    name = Path(unquote(request.headers.get("X-Filename") or "document.pdf")).name
    if Path(name).suffix.lower() not in (".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg"):
        raise HTTPException(400, "Send a PDF, Word file or photo.")
    data = await request.body()
    if not data or len(data) > 20_000_000:
        raise HTTPException(400, "The file is empty or bigger than 20 MB.")
    up = config.DATA_DIR / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=up)) / name
    tmp.write_bytes(data)
    if request.headers.get("X-Keep", "1") == "1":
        doc = await asyncio.to_thread(add, tmp, request.headers.get("X-Doc-Type") or guess_type(name),
                                      Path(name).stem.replace("_", " "))
        return {"id": doc.id, "label": f"{TYPES.get(doc.type, '📎').split(' ')[0]} {doc.label}", "saved": True}
    key = "up:" + pysecrets.token_hex(8)
    _staged[key] = tmp
    return {"id": key, "label": f"📱 {name}", "saved": False}


@app.post("/api/live/{app_id}/phonefile")
async def live_phonefile(app_id: int, request: Request):
    """A file picked on the phone → saved on the Mac (kept in your documents library unless you say no) →
    attached to the chosen upload field of the open form."""
    import tempfile
    from urllib.parse import unquote
    from ..documents import add, guess_type
    name = Path(unquote(request.headers.get("X-Filename") or "document.pdf")).name
    if Path(name).suffix.lower() not in (".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg"):
        raise HTTPException(400, "Send a PDF, Word file or photo.")
    data = await request.body()
    if not data or len(data) > 20_000_000:
        raise HTTPException(400, "The file is empty or bigger than 20 MB.")
    field = int(request.headers.get("X-Field") or 0)
    keep = request.headers.get("X-Keep", "1") == "1"
    up = config.DATA_DIR / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=up)) / name
    tmp.write_bytes(data)
    path = tmp
    saved = None
    if keep:
        doc = await asyncio.to_thread(add, tmp, request.headers.get("X-Doc-Type") or guess_type(name),
                                      Path(name).stem.replace("_", " "))
        path, saved = doc.path, doc.label
    r = await _live_call(app_id, {"cmd": "attach_paths", "i": field, "paths": [str(path)]}, timeout=100)
    out = r.json()
    out["saved"] = saved
    return out


@app.post("/api/live/{app_id}/draft")
async def live_draft(app_id: int, request: Request):
    """Let the role assistant write an answer for one field, then type it into the open form."""
    from .. import assistant
    label = str((await request.json()).get("label", "")).strip()
    if not label:
        raise HTTPException(400, "which field?")
    out = await asyncio.to_thread(assistant.answer, app_id, label)
    await asyncio.to_thread(assistant.save_form_answer, app_id, label, out.answer)
    r = await _live_call(app_id, {"cmd": "fill", "label": label, "value": out.answer})
    return {"answer": out.answer, "needs_user_input": out.needs_user_input, "typed": (r.json() or {}).get("ok")}


@app.post("/api/live/{app_id}/done")
async def live_done(app_id: int, request: Request):
    from ..apply import dispatch
    body = await request.json()
    msg = None
    if body.get("submitted"):
        r = await asyncio.to_thread(dispatch.confirm_submitted, app_id, bool(body.get("sure")))
        if r["state"] == "needs_confirm":
            return {"needs_confirm": True, "message": r["message"]}   # the form stays open
        msg = r["message"]
    try:
        await _live_call(app_id, {"cmd": "close"}, timeout=10)
    except HTTPException:
        pass
    return {"message": msg}


@app.get("/api/file")
def file(path: str):
    p = Path(path).resolve()
    root = (config.OUTPUT_DIR / "applications").resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(404)
    with db.session() as s:                        # an application's CV/letter: your latest Resume Matcher edits first
        a = s.exec(select(Application).where((Application.tailored_cv_path == str(p)) | (Application.letter_path == str(p)))).first()
    if a:
        from ..tailor import refresh_if_changed
        refresh_if_changed(a.id)
    return FileResponse(p, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- status

def _rm_health() -> dict:
    out = {"backend": False, "bridge": False}
    try:
        out["backend"] = httpx.get(f"{config.load('resume_matcher')['base_url']}/api/v1/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        pass
    try:
        out["bridge"] = httpx.get("http://127.0.0.1:11435/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        pass
    return out


def _answer_bank_state() -> dict:
    from ..profile_schema import ANSWER_BANK_PATH, load_answer_bank
    if not ANSWER_BANK_PATH.exists():
        return {"ok": False, "missing": ["file"]}
    import yaml
    raw = yaml.safe_load(ANSWER_BANK_PATH.read_text(encoding="utf-8")) or {}
    todo = [k for k, v in raw.items() if v == "TODO"] + [f"salary.{k}" for k, v in (raw.get("salary") or {}).items() if v == "TODO"]
    try:
        load_answer_bank()
        return {"ok": not todo, "missing": todo}
    except Exception:
        return {"ok": False, "missing": todo or ["invalid values"]}


@app.get("/api/status")
def status():
    from ..tracking import gmail_client
    with db.session() as s:
        last = s.exec(select(Run).order_by(Run.id.desc())).first()
        active = s.exec(select(func.count()).select_from(Company).where(Company.status == "active")).one()
        total = s.exec(select(func.count()).select_from(Company)).one()
        by_status = dict(s.exec(select(Application.status, func.count()).group_by(Application.status)).all())
        since = datetime.now(timezone.utc) - timedelta(days=7)
        new_week = s.exec(select(func.count()).select_from(Job).where(Job.first_seen_at >= since, Job.merged_into.is_(None))).one()
    rm = _rm_health()
    tg_token, tg_chat = bool(secrets.get("telegram_bot_token")), bool(secrets.get("telegram_chat_id"))
    return {
        "gemini": bool(secrets.get("gemini_api_key")),
        "telegram": {"token": tg_token, "paired": tg_chat, "bot": bot_state(), "off": _tg_off()},
        "gmail": gmail_client.configured(),
        "answer_bank": _answer_bank_state(),
        "resume_matcher": rm,
        "portals": {"active": active, "total": total},
        "paused": orchestrator.is_paused(),
        "running": (running := run_running()),
        "progress": (prog := orchestrator.progress_info(last.per_source_counts) if running and last and not last.finished else None) and prog["text"] or "",
        "progress_info": prog,
        "launchd": {k: _agent_installed(f"com.jobagent.{k}") for k in ("bot", "run", "gmail", "weekly", "backup", "resumematcher")},
        "applications": by_status,
        "new_jobs_7d": new_week,
        "last_run": None if not last else {"id": last.id, "trigger": last.trigger, "started": _iso(last.started),
                                           "finished": _iso(last.finished), "counts": last.per_source_counts,
                                           "errors": last.errors},
        "excel": str(Path(os.path.expanduser(config.rules()["output"]["excel_path"]))),
        "dashboard_url": config.load("resume_matcher")["dashboard_url"],
        "search_roles": __import__("jobagent.settings_store", fromlist=["get_search_roles"]).get_search_roles(),
    }


@app.get("/api/runs")
def runs(limit: int = 15):
    with db.session() as s:
        rows = s.exec(select(Run).order_by(Run.id.desc()).limit(limit)).all()
    return [{"id": r.id, "trigger": r.trigger, "started": _iso(r.started), "finished": _iso(r.finished),
             "counts": r.per_source_counts, "errors": len(r.errors or [])} for r in rows]


@app.post("/api/run")
async def run_now(request: Request):
    from ..master_select import FAMILIES, FAMILY_LABELS, normalise_roles
    from ..settings_store import get_search_roles, save_search_roles
    body = await request.json()
    scope = body.get("scope", "all")
    if scope not in ("all", "portals", "boards"):
        raise HTTPException(400, "bad scope")
    raw_roles = body.get("roles")
    roles = save_search_roles(normalise_roles(raw_roles)) if raw_roles is not None else get_search_roles()
    if any(r not in FAMILIES for r in roles):
        raise HTTPException(400, "bad roles")
    if run_running():                              # one run at a time; pressing again just shows how far it is
        return {"started": False, "running": True, "progress": _run_progress(), "roles": roles}
    subprocess.Popen([sys.executable, "-m", "jobagent.cli", "run", "--trigger", "cli", "--scope", scope,
                      "--roles", ",".join(roles)],
                     cwd=str(config.ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return {"started": True, "running": True, "roles": roles,
            "roles_label": ", ".join(FAMILY_LABELS[r] for r in roles)}


def _tg_off() -> bool:
    from ..bot import notify
    return notify.is_off()


def _run_progress() -> str:
    with db.session() as s:
        last = s.exec(select(Run).order_by(Run.id.desc())).first()
    return orchestrator.progress_text(last.per_source_counts if last and not last.finished else None)


@app.post("/api/pause")
async def pause(request: Request):
    orchestrator.set_paused(bool((await request.json()).get("paused")))
    return {"paused": orchestrator.is_paused()}


@app.post("/api/open")
async def open_target(request: Request):
    target = (await request.json()).get("target")
    paths = {
        "excel": os.path.expanduser(config.rules()["output"]["excel_path"]),
        "rm": config.load("resume_matcher")["dashboard_url"],
        "applications": str(config.OUTPUT_DIR / "applications"),
        "answers": str(config.PROFILE_DIR / "answer_bank.yaml"),
        "coverage": str(config.OUTPUT_DIR / "coverage_report.md"),
        "extension": str(config.ROOT / "chrome-extension"),
    }
    if target not in paths:
        raise HTTPException(400)
    if target == "excel" and not Path(paths["excel"]).exists():
        from ..reports.excel_export import export
        export()
    Path(paths["applications"]).mkdir(parents=True, exist_ok=True)
    from .. import osutil
    osutil.open_path(paths[target])
    return {"opened": target}


# ---------------------------------------------------------------- applications & jobs

def _opts(app_: Application) -> dict:
    from ..tailor import options_of
    try:
        return options_of(app_)
    except Exception:
        return {}


def _pending_q(app_id: int) -> list[dict]:
    from ..apply.dispatch import pending_for
    try:
        return [{"key": q["key"], "question": q["question"], "draft": q.get("draft")} for q in pending_for(app_id)]
    except Exception:
        return []


def _form_url(app_id: int) -> str | None:
    from .. import extfill
    try:
        return extfill.form_url(app_id)
    except Exception:
        return None


def _live_open(app_id: int) -> bool:
    from ..apply import live
    try:
        return live.is_open(app_id)
    except Exception:
        return False


def _outreach_summary(app_: Application, job: Job, ex, qr: dict) -> dict | None:
    """✉️ Is there a recruiter / hiring-manager email in the ad (for applications not sent by email anyway)?"""
    if app_.channel == "email":
        return None
    e = qr.get("recruiter_email") or {}
    if e:
        return {"to": e.get("to"), "name": e.get("name"), "sent_at": e.get("sent_at")}
    from ..apply.recruiter_email import contacts
    found = contacts(job, ex)
    return {"to": found[0]["email"], "name": found[0]["name"], "role": found[0]["role"], "sent_at": None} if found else None


def _card(app_: Application, job: Job, sc: Score | None, ex: JobExtract | None = None) -> dict:
    from ..apply import form_prefill
    from ..apply.routing import channel_for
    from ..jobs_query import _job_family
    from ..master_select import FAMILY_LABELS
    qr = app_.quality_report or {}
    raw_url = job.apply_url or job.url
    ch = channel_for(raw_url, job.description, job.source)
    fam = _job_family(job, sc, app_)
    rid = qr.get("rm_resume_id")
    dash_url = qr.get("dashboard")
    if rid and dash_url and "/resumes/" in str(dash_url):
        dash_url = str(dash_url).split("/resumes/")[0] + f"/builder?id={rid}"
    elif rid and not dash_url:
        from ..resume_matcher import ResumeMatcher
        dash_url = ResumeMatcher().dashboard_link(rid)
    qual = {k: qr.get(k) for k in ("passed", "hard_fail", "warnings", "coverage", "base_cv", "language", "attempts", "rm_resume_id")}
    qual["dashboard"] = dash_url
    return {
        "id": app_.id, "status": app_.status, "family": fam, "family_label": FAMILY_LABELS.get(fam, fam),
        "channel": app_.channel or ch.kind, "channel_detail": ch.detail,
        "created": _iso(app_.created_at), "applied": _iso(app_.applied_at), "follow_up_due": _iso(app_.follow_up_due),
        "notes": app_.notes_user,
        "cv": app_.tailored_cv_path, "letter": app_.letter_path,
        "quality": qual,
        "prefill": qr.get("prefill"),
        "options": _opts(app_),
        "check": [r for r in (qr.get("check") or []) if r.get("status") != "ok"][:12],
        "questions": _pending_q(app_.id),
        "live_open": _live_open(app_.id),
        "form_url": _form_url(app_.id),
        "outreach": _outreach_summary(app_, job, ex, qr),
        "job": {"id": job.id, "title": job.title, "company": job.company_name, "location": job.location,
                "remote": job.remote_type, "url": raw_url, "form_url": form_prefill.form_url(raw_url) if raw_url else "",
                "source": job.source, "posted": _iso(job.posted_at)},
        "score": None if not sc else {"score": sc.score, "tier": sc.tier, "reason": sc.reason,
                                      "matched": sc.matched_skills, "missing": sc.missing_skills, "flags": sc.red_flags},
        "extract": None if not ex else {"german": ex.german_level_required, "seniority": ex.seniority,
                                        "contact": ex.contact_person, "salary": [ex.salary_min, ex.salary_max]},
    }


def _apps(statuses: list[str] | None = None, limit: int = 300) -> list[dict]:
    with db.session() as s:
        q = (select(Application, Job, Score, JobExtract).join(Job, Job.id == Application.job_id)
             .join(Score, Score.job_id == Job.id, isouter=True).join(JobExtract, JobExtract.job_id == Job.id, isouter=True))
        if statuses:
            q = q.where(Application.status.in_(statuses))
        rows = s.exec(q.order_by(Application.created_at.desc()).limit(limit)).all()
    cards = [_card(a, j, sc, ex) for a, j, sc, ex in rows]
    from .. import translate
    translate.annotate([c["job"] for c in cards], "id")
    return cards


_rm_sweep = {"t": 0.0}


def _sweep_rm_edits() -> None:
    """Background: pick up edits you saved in Resume Matcher for everything waiting in Review."""
    from ..tailor import refresh_if_changed
    with db.session() as s:
        ids = [a.id for a in s.exec(select(Application).where(Application.status.in_(("awaiting_approval", "qa_failed", "approved")))).all()]
    for i in ids:
        refresh_if_changed(i)


@app.get("/api/queue")
def queue():
    import time
    if time.monotonic() - _rm_sweep["t"] > 60:      # at most once a minute
        _rm_sweep["t"] = time.monotonic()
        threading.Thread(target=_sweep_rm_edits, daemon=True).start()
    return _apps(["awaiting_approval", "qa_failed", "approved", "queued"])


@app.get("/api/cv-format")
def cv_format_get():
    from .. import cv_format
    return {"format": cv_format.load(), "default": cv_format.DEFAULT, "templates": cv_format.TEMPLATES,
            "fonts": cv_format.FONTS, "accents": cv_format.ACCENTS}


@app.post("/api/cv-format")
async def cv_format_save(request: Request):
    from .. import cv_format
    b = await request.json()
    fmt = cv_format.save(b.get("format") or {})
    n = await asyncio.to_thread(cv_format.apply_to_waiting) if b.get("apply") else 0
    return {"format": fmt, "remade": n, "message": "📄 Saved — new CVs use this format" +
            (f"; {n} CV(s) waiting in Review were re-made in it." if b.get("apply") else ".")}


@app.get("/api/cv-format/pages")
async def cv_format_pages(request: Request, family: str = "analyst"):
    from .. import cv_format
    if family not in ("analyst", "developer", "ai"):
        raise HTTPException(400)
    try:
        pages = await asyncio.to_thread(cv_format.preview_pages, dict(request.query_params), family)
    except Exception as exc:
        raise HTTPException(503, f"Resume Matcher couldn't make the preview: {exc}")
    return {"pages": pages}


@app.get("/api/cv-format/preview")
async def cv_format_preview(request: Request, family: str = "analyst"):
    from .. import cv_format
    if family not in ("analyst", "developer", "ai"):
        raise HTTPException(400)
    try:
        pdf = await asyncio.to_thread(cv_format.preview, dict(request.query_params), family)
    except Exception as exc:
        raise HTTPException(503, f"Resume Matcher couldn't make the preview: {exc}")
    return Response(pdf, media_type="application/pdf", headers={"Cache-Control": "no-store"})


@app.get("/api/search")
def search_jobs(q: str = "", limit: int = 60):
    """🕘 Recent (empty q) or search over every job and application."""
    from .. import recent
    from .. import translate
    return {"items": translate.annotate(recent.search(q, min(max(limit, 1), 200)), "job_id"), "q": q}


@app.post("/api/recent")
async def recent_note(request: Request):
    """The app tells us you opened a job link / card (shown in 🕘 Recent)."""
    from .. import recent
    b = await request.json()
    await asyncio.to_thread(recent.note, int(b["job_id"]) if b.get("job_id") else None,
                            int(b["app_id"]) if b.get("app_id") else None, str(b.get("action") or "opened"))
    return {"ok": True}


@app.get("/api/applications")
def applications():
    """Confirmed = a confirmation email arrived (or a later reply). Waiting = submitted, no confirmation yet."""
    return {"confirmed": _apps(["received", "info_request", "interview", "offer", "rejected"]),
            "waiting": _apps(["submitted", "applied", "ghosted"])}


# ---------------------------------------------------------------- everything Telegram can do, in the app too

def _bg(fn, *args) -> None:
    def run():
        try:
            fn(*args)
        except Exception:
            log.exception("background task %s failed", getattr(fn, "__name__", fn))
    threading.Thread(target=run, daemon=True).start()


@app.get("/api/game")
def game_state():
    from .. import game
    return game.summary()


@app.get("/api/tailor/options")
def tailor_options():
    from ..tailor import BASE_CVS, LANGUAGES, STRETCH, STYLES, default_options
    return {"language": LANGUAGES, "base_cv": BASE_CVS,
            "style": {k: {"label": v[0], "help": v[1]} for k, v in STYLES.items()},
            "stretch": {k: {"label": v[0], "help": v[1]} for k, v in STRETCH.items()}, "default": default_options()}


@app.post("/api/review/approve_a")
async def approve_all_a():
    from ..apply import dispatch
    with db.session() as s:
        ids = [a.id for a, sc in s.exec(select(Application, Score).join(Job, Job.id == Application.job_id)
                                        .join(Score, Score.job_id == Job.id)
                                        .where(Application.status == "awaiting_approval", Score.tier == "A")).all()]
    results = [await asyncio.to_thread(dispatch.approve, i) for i in ids]
    return {"approved": len(ids), "message": f"Approved {len(ids)} strong match(es)." if ids else "No strong (A) matches waiting.",
            "details": results}


@app.post("/api/review/prepare_more")
async def prepare_more_now(request: Request):
    from ..tailor import prepare_more
    n = max(1, min(15, int((await request.json()).get("n", 5))))
    _bg(prepare_more, n)
    return {"message": f"Preparing CVs and cover letters for the next {n} best matches (about 3 minutes each). "
                       "They appear here when ready."}


@app.get("/api/app/{app_id}/answers")
def app_answers(app_id: int):
    from urllib.parse import quote
    from ..apply.dispatch import filled_answers
    out = filled_answers(app_id)
    with db.session() as s:
        a = s.get(Application, app_id)
    for key, path in (("cv_url", a.tailored_cv_path), ("letter_url", a.letter_path)):   # links the apps open as files
        out[key] = f"/api/file?path={quote(path)}" if path else None
    return out


@app.post("/api/app/{app_id}/ask")
async def app_ask(app_id: int, request: Request):
    from ..assistant import answer
    body = await request.json()
    q = (body.get("question") or "").strip()
    if not q:
        raise HTTPException(400, "Type the question first.")
    r = await asyncio.to_thread(answer, app_id, q[:2000], style=body.get("style"), previous=body.get("previous"))
    return {"answer": r.answer, "needs_user_input": r.needs_user_input, "facts_used": r.facts_used}


@app.post("/api/app/{app_id}/save_answer")
async def app_save_answer(app_id: int, request: Request):
    from ..apply import dispatch
    from ..assistant import save_form_answer
    body = await request.json()
    q, text = (body.get("question") or "").strip(), (body.get("answer") or "").strip()
    if not q or not text:
        raise HTTPException(400, "Question and answer are both needed.")
    await asyncio.to_thread(save_form_answer, app_id, q, text)
    with db.session() as s:
        a = s.get(Application, app_id)
        refill = a.status == "approved" and a.channel == "form"
    if refill:
        _bg(dispatch.refill, app_id)
    return {"message": "💾 Saved for this job." + (" Re-filling the form with it…" if refill else
                                                   " I'll use it when I fill its application form.")}


@app.post("/api/questions/{key}/{action}")
async def question_action(key: str, action: str, request: Request):
    from ..apply import dispatch
    if action == "use":
        res = await asyncio.to_thread(dispatch.use_draft, key)
    elif action == "redraft":
        draft = await asyncio.to_thread(dispatch.redraft, key)
        if not draft:
            raise HTTPException(404, "That question was already answered.")
        return {"draft": draft}
    elif action == "answer":
        text = ((await request.json()).get("text") or "").strip()
        if not text:
            raise HTTPException(400, "Type your answer first.")
        res = await asyncio.to_thread(dispatch._resolve, key, text)
    else:
        raise HTTPException(400)
    if not res:
        raise HTTPException(404, "That question was already answered.")
    msg = "💾 Answer saved."
    if res.get("refilled"):
        left = res.get("still_unknown") or []
        msg += " Form re-filled" + (f" — still open: {'; '.join(left)}" if left else " — ready to submit.")
    elif res.get("remaining"):
        msg += f" {res['remaining']} more question(s) for this form."
    return {"message": msg}


@app.post("/api/app/{app_id}/check")
async def app_check(app_id: int):
    from ..apply import dispatch
    rows = await asyncio.to_thread(dispatch.run_check, app_id, False)
    return {"rows": rows}


@app.get("/api/app/{app_id}/check")
def app_check_rows(app_id: int):
    with db.session() as s:
        return {"rows": (s.get(Application, app_id).quality_report or {}).get("check") or []}


@app.post("/api/app/{app_id}/fix")
async def app_fix(app_id: int, request: Request):
    from ..apply import dispatch
    body = await request.json()
    value = (body.get("value") or "").strip()
    if not value:
        raise HTTPException(400, "Type the correct value.")
    await asyncio.to_thread(dispatch.fix_field, app_id, int(body["index"]), value)
    rows = await asyncio.to_thread(dispatch.run_check, app_id, False)
    return {"message": "💾 Saved and re-filled.", "rows": rows}


@app.post("/api/app/{app_id}/agentfix")
async def app_agentfix(app_id: int):
    from ..apply import dispatch
    changes = await asyncio.to_thread(dispatch.agent_fix, app_id)
    rows = await asyncio.to_thread(dispatch.run_check, app_id, False)
    return {"changes": changes, "rows": rows}


@app.post("/api/app/{app_id}/status")
async def app_status(app_id: int, request: Request):
    status = (await request.json()).get("status")
    from .. import recent
    await asyncio.to_thread(recent.note, None, app_id, "status")
    if status not in ("interview", "rejected", "offer", "received", "submitted"):
        raise HTTPException(400)
    with db.session() as s:
        a = s.get(Application, app_id); j = s.get(Job, a.job_id)
        a.status = j.status = status
        if status in ("received", "submitted"):
            # "I already applied" (confirmation came another way / to another inbox) or undo: keep the follow-up date
            a.applied_at = a.applied_at or datetime.now(timezone.utc)
            s.add(Event(application_id=a.id, type="confirmed_by_you" if status == "received" else "unconfirmed",
                        summary="you marked it in the app"))
        else:
            a.follow_up_due = None
            s.add(Event(application_id=a.id, type=status if status != "rejected" else "rejection", summary="updated in the app"))
        s.add(a); s.add(j); s.commit()
    return {"message": {"interview": "🎉 Interview! Good luck 🍀", "offer": "🏆 An offer — congratulations!",
                        "rejected": "📭 Noted. Every no brings you closer to a yes.",
                        "received": "✅ Marked as applied (confirmed). Replies still update it by themselves.",
                        "submitted": "↩ Back to 'waiting for their email'."}[status]}


@app.get("/api/app/{app_id}/email")
async def app_email_get(app_id: int, redo: int = 0):
    """✉️ The short application email (written on first open; redo=1 writes a new one)."""
    from ..apply import email_body
    return await asyncio.to_thread(email_body.draft if redo else email_body.get, app_id)


@app.post("/api/app/{app_id}/email")
async def app_email_save(app_id: int, request: Request):
    from ..apply import email_body
    b = await request.json()
    subject, body = str(b.get("subject") or "").strip()[:150], str(b.get("body") or "").strip()[:5000]
    if not body:
        raise HTTPException(400, "The email is empty.")
    old = await asyncio.to_thread(email_body.get, app_id, False) or {}
    await asyncio.to_thread(email_body.save, app_id, {**old, "subject": subject or old.get("subject", ""), "body": body, "edited": True})
    return {"message": "✉️ Email saved — this is what goes out when you approve."}


@app.get("/api/app/{app_id}/outreach")
async def app_outreach_get(app_id: int, redo: int = 0, to: str = ""):
    """✉️ The short email to the recruiter / hiring manager named in the ad (drafted on first open; redo = new version)."""
    from ..apply import recruiter_email
    try:
        if redo or to:
            return await asyncio.to_thread(recruiter_email.draft, app_id, to or None)
        return await asyncio.to_thread(recruiter_email.get, app_id)
    except Exception as exc:
        log.warning("recruiter email draft failed: %s", exc)
        raise HTTPException(503, "Couldn't write it right now (AI busy) — try again in a minute.")


@app.post("/api/app/{app_id}/outreach")
async def app_outreach_save(app_id: int, request: Request):
    from ..apply import recruiter_email
    b = await request.json()
    to, subject, body = str(b.get("to") or "").strip(), str(b.get("subject") or "").strip(), str(b.get("body") or "").strip()
    if not to or not body:
        raise HTTPException(400, "Add the address and the text first.")
    return await asyncio.to_thread(recruiter_email.save, app_id, to, subject, body)


@app.post("/api/app/{app_id}/outreach/send")
async def app_outreach_send(app_id: int):
    """Sends the saved email from your Gmail (only when you press Send and confirm in the dashboard)."""
    from ..apply import recruiter_email
    try:
        return await asyncio.to_thread(recruiter_email.send, app_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        log.warning("recruiter email send failed: %s", exc)
        raise HTTPException(503, "Couldn't send — is Gmail connected (Settings → Connections)? " + str(exc)[:100])


@app.post("/api/app/{app_id}/prep")
async def app_prep(app_id: int):
    from ..tracking.interview_prep import build
    path = await asyncio.to_thread(build, app_id)
    return {"message": "🧠 Prep pack ready.", "path": path,
            "text": Path(path).read_text(encoding="utf-8")[:20000]}


@app.post("/api/app/{app_id}/followup")
async def app_followup(app_id: int):
    from ..tracking.followups import send_followup
    return {"message": await asyncio.to_thread(send_followup, app_id)}


@app.post("/api/checkmail")
async def check_mail():
    from ..tracking import gmail_poll
    res = await asyncio.to_thread(gmail_poll.poll)
    if res.get("skipped"):
        return {"message": "Gmail isn't connected yet (Setup → Connect Gmail)."}
    return {"message": f"📬 Checked {res['checked']} new email(s); {res['matched']} matched your applications."}


# documents (certificates, references…) — attached to applications automatically
@app.get("/api/photo")
def photo_get(full: int = 0):
    """📸 Your application photo (web-sized copy, or the original with full=1)."""
    from .. import documents
    p = documents.PHOTO_ORIGINAL if full else documents.photo()
    if not p or not p.is_file():
        raise HTTPException(404, "no photo yet")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@app.post("/api/photo")
async def photo_upload(request: Request):
    """Raw image body (like /api/docs/upload). Replaces the earlier photo."""
    import tempfile
    from urllib.parse import unquote
    from .. import documents
    name = Path(unquote(request.headers.get("X-Filename") or "photo.jpg")).name
    data = await request.body()
    if not data or len(data) > 20_000_000:
        raise HTTPException(400, "The photo is empty or bigger than 20 MB.")
    tmp = Path(tempfile.mkdtemp()) / name
    tmp.write_bytes(data)
    try:
        p = await asyncio.to_thread(documents.save_photo, tmp)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "file": p.name}


@app.post("/api/photo/delete")
def photo_delete():
    from .. import documents
    return {"ok": documents.remove_photo()}


@app.get("/api/docs")
def docs_list():
    from ..documents import TYPES, all_docs
    from ..documents import photo
    pic = photo()
    return {"types": TYPES, "docs": [{"id": d.id, "type": d.type, "label": d.label, "file": d.file} for d in all_docs()],
            "photo": {"file": pic.name, "kb": round(pic.stat().st_size / 1024), "t": int(pic.stat().st_mtime)} if pic else None}


@app.post("/api/docs/upload")
async def docs_upload(request: Request):
    """Raw file body; name and type in headers (no multipart dependency)."""
    import tempfile
    from urllib.parse import unquote
    from ..documents import add, guess_type
    name = Path(unquote(request.headers.get("X-Filename") or "document.pdf")).name
    if Path(name).suffix.lower() not in (".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg"):
        raise HTTPException(400, "Send a PDF, Word file or photo.")
    data = await request.body()
    if not data or len(data) > 20_000_000:
        raise HTTPException(400, "The file is empty or bigger than 20 MB.")
    tmp = Path(tempfile.mkdtemp()) / name
    tmp.write_bytes(data)
    doc = await asyncio.to_thread(add, tmp, request.headers.get("X-Doc-Type") or guess_type(name),
                                  Path(name).stem.replace("_", " "))
    return {"id": doc.id, "label": doc.label, "type": doc.type}


@app.post("/api/docs/{doc_id}/{action}")
async def docs_action(doc_id: str, action: str, request: Request):
    from ..documents import relabel, remove
    if action == "delete":
        return {"ok": remove(doc_id)}
    if action == "edit":
        body = await request.json()
        d = relabel(doc_id, label=(body.get("label") or None), doc_type=(body.get("type") or None))
        if not d:
            raise HTTPException(404)
        return {"ok": True}
    raise HTTPException(400)


@app.get("/api/docs/{doc_id}/file")
def docs_file(doc_id: str):
    from ..documents import get
    d = get(doc_id)
    if not d or not d.path.is_file():
        raise HTTPException(404)
    return FileResponse(d.path)


@app.post("/api/app/{app_id}/{action}")
async def app_action(app_id: int, action: str, request: Request):
    from ..apply import dispatch, pack
    from .. import recent
    await asyncio.to_thread(recent.note, None, app_id, action)
    if action == "notes":
        body = await request.json()
        with db.session() as s:
            a = s.get(Application, app_id)
            a.notes_user = (body.get("notes") or "").strip() or None
            s.add(a); s.commit()
        return {"ok": True}
    if action == "edit":
        with db.session() as s:
            qr = (s.get(Application, app_id).quality_report or {})
            rid, link = qr.get("rm_resume_id"), qr.get("dashboard")
        if rid and link and "/resumes/" in str(link):
            link = str(link).split("/resumes/")[0] + f"/builder?id={rid}"
        if link:
            from .. import osutil
            osutil.open_url(link)
        return {"message": "Opened in Resume Matcher Builder." if link else "No Resume Matcher link for this one."}
    if action == "instruct":   # 🪄 regenerate ONLY CV or ONLY cover letter with custom instructions, then sync PDFs
        from ..tailor import ai_instruct
        body = await request.json()
        try:
            return await asyncio.to_thread(ai_instruct, app_id, body.get("target", ""), body.get("instruction", ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:
            raise HTTPException(500, f"{type(exc).__name__}: {exc}")
    if action == "pack":
        with db.session() as s:
            a = s.get(Application, app_id)
            j = s.get(Job, a.job_id)
        return {"html": pack.pack_text(a, j, "submit it yourself")}
    if action == "retry":
        from ..tailor import retailor
        await asyncio.to_thread(retailor, app_id)
        return {"message": "Re-tailored."}
    if action == "recheck":   # after editing the CV in Resume Matcher
        from ..tailor import recheck_cv
        return await asyncio.to_thread(recheck_cv, app_id)
    if action == "chrome":   # 🧩 open the form as a normal Chrome tab — the extension fills it with this job's files
        from .. import extfill
        url = extfill.form_url(app_id)
        if not url:
            raise HTTPException(404, "no link for this job")
        extfill.remember_open(app_id, url)
        body = await request.json()
        if not body.get("here"):   # pressed on the phone: open the tab in Chrome on the computer
            from .. import osutil
            if osutil.IS_MAC:
                script = ['on run argv', 'tell application "Google Chrome"', 'if (count of windows) = 0 then make new window',
                          'tell front window to make new tab with properties {URL:item 1 of argv}', 'activate', 'end tell', 'end run']
                args = ["osascript"] + sum([["-e", x] for x in script], []) + [url]
                await asyncio.to_thread(subprocess.run, args, capture_output=True, timeout=20)
            else:
                osutil.open_url(url)
        return {"url": url, "message": "🧩 Opened in Chrome — the extension fills it with this job's CV, letter and documents."}
    if action == "openmac":   # a visible, pre-filled browser window on this Mac
        msg = await asyncio.to_thread(dispatch.open_form_on_mac, app_id)
        return {"message": msg}
    if action == "remake":   # CV + letter again in another language / style / stretch (runs in the background)
        from ..tailor import clean_options, remake
        opts = clean_options(await request.json())
        threading.Thread(target=remake, args=(app_id, opts), daemon=True).start()
        return {"message": "Making the CV and cover letter again in Resume Matcher (about 5 minutes). It shows as "
                           "'being tailored' until it's ready."}
    if action in ("applied", "applied_sure"):
        r = await asyncio.to_thread(dispatch.confirm_submitted, app_id, action == "applied_sure")
        return {"message": r["message"], "confirm": r["state"] == "needs_confirm"}
    handlers = {"approve": dispatch.approve, "skip": dispatch.skip, "submit": dispatch.submit,
                "packit": dispatch.to_pack, "remove": dispatch.remove}
    if action not in handlers:
        raise HTTPException(400)
    try:
        msg = await asyncio.to_thread(handlers[action], app_id)
    except Exception as exc:
        raise HTTPException(500, f"{type(exc).__name__}: {exc}")
    return {"message": msg}


@app.get("/api/jobs")
def jobs(hours: int = 48, sort: str = "fit", show: str = "good", q: str | None = None, group: bool = False,
         origin: str = "all", family: str | None = None):
    from ..jobs_query import ORIGINS, SHOW, SORTS, WINDOWS, count_by_family, group_by_company, query
    from ..master_select import FAMILIES, FAMILY_LABELS
    all_items = query(hours=hours, sort=sort, show=show, q=q, origin=origin, limit=1500)
    area_counts = count_by_family(all_items)
    items = [j for j in all_items if j["family"] == family][:300] if family in FAMILIES else all_items[:300]
    from .. import translate
    translate.titles(items)                       # 🌐 cached English titles now; the rest translate in the background
    out = {"jobs": items, "count": len(items), "total_count": len(all_items), "area_counts": area_counts,
           "options": {"show": SHOW, "sort": SORTS, "hours": WINDOWS, "origin": ORIGINS, "areas": FAMILY_LABELS}}
    if group:
        out["groups"] = [{"company": c, "jobs": js} for c, js in group_by_company(items)]
    return out


@app.get("/api/jobs/{job_id}/digest")
async def job_digest(job_id: int, translate: int = 0):
    """📝 JD at a glance: role line, key facts, responsibilities, needed skills (✓ you have / ✗ missing)."""
    from .. import jd_digest

    from .. import translate as tr

    def build():
        with db.session() as s:
            job = s.get(Job, job_id)
            if not job:
                raise HTTPException(404, "job not found")
            d = jd_digest.build(job, s.get(JobExtract, job_id), s.get(Score, job_id))
        d["lang"] = tr.job_lang(job)
        if translate and d["lang"] and d["lang"] != "en":
            try:
                tr.digest(d, d["lang"])
            except Exception as exc:
                d["translate_error"] = "Couldn't translate right now (AI busy) — showing the original."
                log.info("digest translation failed: %s", exc)
        return d
    return await asyncio.to_thread(build)


@app.get("/api/jobs/{job_id}/match")
async def job_match(job_id: int):
    """🎯 JD match: your CV (tailored if there is one) with the ad's keywords — same / related / missing."""
    from .. import jd_match
    try:
        return await asyncio.to_thread(jd_match.for_job, job_id)
    except LookupError:
        raise HTTPException(404, "job not found")
    except Exception as exc:
        log.warning("jd match failed for job %s: %s", job_id, exc)
        raise HTTPException(503, "Couldn't compare right now (AI or Resume Matcher busy) — try again in a minute.")


@app.post("/api/agent")
async def dash_agent_ask(request: Request):
    """💬 Dashboard agent: a question/request + what's on screen → answer, proposed CV/letter edits, documents."""
    from .. import dash_agent
    b = await request.json()
    num = lambda k: int(b[k]) if str(b.get(k) or "").isdigit() else None   # noqa: E731
    try:
        return await asyncio.to_thread(dash_agent.ask, str(b.get("message") or ""), str(b.get("view") or ""),
                                       str(b.get("screen") or "")[:6000], num("job_id"), num("app_id"),
                                       list(b.get("history") or []))
    except Exception as exc:
        log.warning("dashboard agent failed: %s", exc)
        return {"reply": "⚠️ I couldn't think right now (AI busy) — try again in a moment.", "error": True}


@app.post("/api/agent/apply")
async def dash_agent_apply(request: Request):
    from .. import dash_agent
    b = await request.json()
    try:
        return await asyncio.to_thread(dash_agent.apply, str(b.get("id") or ""))
    except Exception as exc:
        log.warning("agent apply failed: %s", exc)
        return {"ok": False, "message": f"Couldn't update Resume Matcher: {str(exc)[:120]}"}


@app.get("/api/agent/doc/{name}")
def dash_agent_doc(name: str):
    from ..ext_chat import chat_file
    p = chat_file(name)
    if not p:
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf", filename=p.name)


@app.get("/api/claude-brief")
async def claude_brief_api(app: int | None = None, private: int = 1):
    from .. import claude_brief
    return {"text": await asyncio.to_thread(claude_brief.prompt, app, "", None, bool(private))}


@app.get("/claude", response_class=HTMLResponse)
async def claude_brief_page(app: int | None = None, private: int = 1):
    """🤖 The Claude brief as a page — tell Claude in Chrome: "read 127.0.0.1:8765/claude first, then fill this form"."""
    import html as _h
    from .. import claude_brief
    text = await asyncio.to_thread(claude_brief.build, app, bool(private))
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>About me — Claude brief</title><style>
:root{{--bg:#faf9fd;--text:#1d1730;--muted:#6c6584;--accent:#6b3ff0;--panel:#fff;--line:#e7e2f3}}
@media (prefers-color-scheme: dark){{:root{{--bg:#16121f;--text:#f1eeff;--muted:#a39bbd;--accent:#9d7dff;--panel:#1c1830;--line:#2f2950}}}}
body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,sans-serif}}
main{{max-width:860px;margin:0 auto;padding:24px 16px}} h1{{font-size:20px;margin:0 0 6px}} p{{color:var(--muted);margin:0 0 14px}}
button{{background:var(--accent);color:#fff;border:0;border-radius:10px;padding:9px 14px;font-weight:700;cursor:pointer}}
pre{{white-space:pre-wrap;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;font:13.5px/1.55 ui-monospace,Menlo,monospace}}
</style></head><body><main><h1>🤖 About me — for Claude</h1>
<p>Claude: use this page to fill the job application form in my other tab. Everything below is true; follow the rules at the end.</p>
<button onclick="navigator.clipboard.writeText(document.querySelector('pre').innerText).then(()=>this.textContent='✓ Copied')">📋 Copy all</button>
<pre>{_h.escape(text)}</pre></main></body></html>""", headers={"Cache-Control": "no-store"})


@app.get("/api/jobs/{job_id}/ad")
async def job_ad(job_id: int, translate: int = 1):
    """📄 The full job ad as paragraphs — in English (translated, marked) when the ad isn't."""
    from .. import translate as tr

    def build():
        with db.session() as s:
            job = s.get(Job, job_id)
            if not job:
                raise HTTPException(404, "job not found")
        try:
            return tr.full_ad(job, bool(translate))
        except Exception as exc:
            log.info("ad translation failed: %s", exc)
            res = tr.full_ad(job, False)
            res["translate_error"] = "Couldn't translate right now (AI busy) — showing the original."
            return res
    return await asyncio.to_thread(build)


@app.post("/api/jobs/{job_id}/prepare")
async def jobs_prepare(job_id: int):
    from ..tailor import prepare_job
    from .. import recent
    recent.note(job_id, None, "prepare")
    threading.Thread(target=prepare_job, args=(job_id,), daemon=True).start()
    return {"message": "Preparing the CV and cover letter in Resume Matcher (about 3–5 minutes). It will appear in Review."}


# ---------------------------------------------------------------- try one job

_try: dict[str, Any] = {}


@app.post("/api/try")
async def try_start(request: Request):
    from ..single import TryResult, try_job
    if _try.get("res") and _try["res"].status == "running":
        raise HTTPException(409, "A test job is already running.")
    body = await request.json()
    res = TryResult()
    _try["res"] = res
    threading.Thread(target=try_job, kwargs=dict(url=(body.get("url") or "").strip() or None, text=body.get("text"),
                     title=body.get("title"), company=body.get("company"), location=body.get("location"), res=res),
                     daemon=True).start()
    return {"started": True}


@app.get("/api/try")
def try_state():
    res = _try.get("res")
    return {"status": None} if not res else {"status": res.status, "steps": res.steps, "error": res.error,
                                            "application_id": res.application_id}


# ---------------------------------------------------------------- companies

@app.get("/api/companies")
def companies(status: str | None = None):
    with db.session() as s:
        stmt = select(Company)
        if status:
            stmt = stmt.where(Company.status == status)
        rows = s.exec(stmt.order_by(Company.status, Company.name)).all()
    from ..companies import CATEGORY_LABELS, category_for
    out = []
    for c in rows:
        cat = c.category or category_for(c.name_norm, c.discovered_from)
        out.append({"id": c.id, "name": c.name, "ats": c.ats_type, "status": c.status, "freq": c.crawl_freq,
                    "jobs": c.last_jobs_found, "failures": c.consecutive_failures, "checked": _iso(c.last_checked),
                    "from": c.discovered_from, "muted": c.blacklisted, "website": c.website,
                    "category": cat, "group": CATEGORY_LABELS.get(cat, cat.title())})
    return out


@app.post("/api/companies/add")
async def companies_add(request: Request):
    """Add by careers link or by company name."""
    import re as _re
    from ..companies import add_by_name, add_from_url
    text = ((await request.json()).get("url") or "").strip()
    if not text:
        raise HTTPException(400, "Enter a company name or careers link.")
    if _re.match(r"https?://", text):
        c = await add_from_url(text)
        if not c:
            return {"ok": False, "message": "No readable job feed on that page. Try the company name instead."}
        return {"ok": True, "message": f"Added {c.name} — searched directly ({c.ats_type}, {c.last_jobs_found} open jobs)."}
    c, direct = await add_by_name(text)
    return {"ok": True, "message": f"Added {c.name} — " + (f"searched directly via {c.ats_type} ({c.last_jobs_found} open jobs)."
                                                          if direct else "no job portal found; its jobs come through job boards.")}


@app.post("/api/companies/{cid}/mute")
async def companies_mute(cid: int, request: Request):
    muted = bool((await request.json()).get("muted", True))
    with db.session() as s:
        c = s.get(Company, cid)
        c.blacklisted = muted
        s.add(c); s.commit()
    return {"muted": muted}


# ---------------------------------------------------------------- Telegram setup

_pair: dict[str, Any] = {"state": "idle"}


@app.post("/api/telegram/token")
async def telegram_token(request: Request):
    from ..bot.telegram_bot import bot_username
    token = ((await request.json()).get("token") or "").strip()
    if ":" not in token:
        raise HTTPException(400, "That doesn't look like a bot token (it has the form 123456789:ABC…).")
    try:
        username = await asyncio.to_thread(bot_username, token)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    secrets.put("telegram_bot_token", token)
    _pair.update({"state": "idle", "username": username})
    return {"username": username}


@app.get("/api/telegram/bot")
async def telegram_bot_info():
    from ..bot.telegram_bot import bot_username
    token = secrets.get("telegram_bot_token")
    if not token:
        return {"username": None}
    try:
        return {"username": _pair.get("username") or await asyncio.to_thread(bot_username, token)}
    except Exception as exc:
        return {"username": None, "error": str(exc)}


@app.post("/api/telegram/pair")
async def telegram_pair():
    from ..bot.telegram_bot import bot_username, new_pairing_code, wait_for_pairing
    token = secrets.get("telegram_bot_token")
    if not token:
        raise HTTPException(400, "Save the bot token first.")
    was_running = bot_state()["running"]
    if was_running:
        stop_bot()  # only one process may read Telegram updates at a time
    code = new_pairing_code()
    username = _pair.get("username") or bot_username(token)
    _pair.update({"state": "waiting", "code": code, "username": username, "error": None, "restart": was_running})

    def worker():
        try:
            chat = wait_for_pairing(token, code, timeout_s=300, should_stop=lambda: _pair.get("code") != code)
            if _pair.get("code") == code:
                _pair["state"] = "paired" if chat else "expired"
        except Exception as exc:
            _pair.update({"state": "error", "error": str(exc)})
        if _pair.get("state") == "paired":
            start_bot()

    threading.Thread(target=worker, daemon=True).start()
    return {"code": code, "username": username}


@app.get("/api/telegram/pair")
def telegram_pair_state():
    return {k: _pair.get(k) for k in ("state", "code", "username", "error")}


@app.post("/api/telegram/test")
async def telegram_test():
    from ..bot import notify
    await asyncio.to_thread(notify.send, "👋 Hello from your Job Agent app. Send /help to see what I can do.")
    return {"ok": True}


@app.post("/api/telegram/forget")
async def telegram_forget():
    stop_bot()
    for k in ("telegram_bot_token", "telegram_chat_id"):
        try:
            secrets.delete(k)
        except Exception:
            pass
    _pair.clear(); _pair["state"] = "idle"
    return {"ok": True}


@app.post("/api/telegram/switch")
async def telegram_switch(request: Request):
    """On/off for everything Telegram: off = no messages from searches, the bot stops answering (even after a
    restart). On = back to normal. The bot key and chat link stay saved either way."""
    from ..bot import notify
    on = bool((await request.json()).get("on"))
    notify.set_off(not on)
    if on and secrets.get("telegram_bot_token") and secrets.get("telegram_chat_id"):
        if _agent_installed("com.jobagent.bot") and _launchd_pid("com.jobagent.bot") is None:   # was unloaded by an old Stop
            from .. import services
            services.install(["bot"])
        start_bot()
    elif not on and bot_state().get("managed_by") == "app":
        stop_bot()                                 # a bot started by the app (not launchd) just stops
    return {"on": not notify.is_off()}


@app.post("/api/bot/{action}")
async def bot_control(action: str):
    if action == "start":
        if not (secrets.get("telegram_bot_token") and secrets.get("telegram_chat_id")):
            raise HTTPException(400, "Connect Telegram first.")
        return start_bot()
    if action == "stop":
        return stop_bot()
    raise HTTPException(400)


# ---------------------------------------------------------------- answer bank

@app.get("/api/answers")
def answers_get():
    import yaml
    from ..profile_schema import ANSWER_BANK_PATH
    raw = yaml.safe_load(ANSWER_BANK_PATH.read_text(encoding="utf-8")) if ANSWER_BANK_PATH.exists() else {}
    from ..apply.answers import pending_questions
    return {"data": raw or {}, "pending": [p.question for p in pending_questions()][:30]}


@app.post("/api/answers")
async def answers_save(request: Request):
    import yaml
    from pydantic import ValidationError
    from ..profile_schema import ANSWER_BANK_PATH, AnswerBank
    data = (await request.json()).get("data") or {}
    try:
        bank = AnswerBank.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(400, "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()))
    header = ("# Answers for application forms and packs. Local only (profile/ is gitignored).\n"
              "# phone / street_address / postal_code are used to fill forms only — never sent to an LLM.\n")
    ANSWER_BANK_PATH.write_text(header + yaml.safe_dump(bank.model_dump(), allow_unicode=True, sort_keys=False), encoding="utf-8")
    return {"ok": True}


# ---------------------------------------------------------------- Gmail

_gmail: dict[str, Any] = {"state": "idle"}


@app.post("/api/gmail/connect")
async def gmail_connect(request: Request):
    from ..tracking import gmail_client
    body = await request.json()
    try:
        cfg = json.loads(body.get("client_json") or "")
        assert "installed" in cfg, "This must be a Desktop app OAuth client (the JSON has an 'installed' section)."
    except (json.JSONDecodeError, AssertionError) as exc:
        raise HTTPException(400, str(exc) if isinstance(exc, AssertionError) else "That file isn't valid JSON.")
    tmp = config.DATA_DIR / "google_client.tmp.json"
    tmp.write_text(json.dumps(cfg))
    _gmail.update({"state": "waiting", "error": None})

    def worker():
        try:
            gmail_client.authorize(str(tmp))
            gmail_client.gmail.cache_clear()
            _gmail["state"] = "connected"
        except Exception as exc:
            _gmail.update({"state": "error", "error": str(exc)[:300]})
        finally:
            tmp.unlink(missing_ok=True)

    threading.Thread(target=worker, daemon=True).start()
    return {"state": "waiting"}


@app.get("/api/gmail")
def gmail_state():
    from ..tracking import gmail_client
    out = dict(_gmail)
    out["connected"] = gmail_client.configured()
    return out


# ---------------------------------------------------------------- settings (shared with the Telegram bot)

@app.get("/api/settings")
def settings_get():
    from ..settings_store import get_settings
    return get_settings()


@app.post("/api/settings")
async def settings_save(request: Request):
    from ..settings_store import SettingsError, update_settings
    try:
        update_settings(await request.json())
    except SettingsError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


# ---------------------------------------------------------------- background agents

@app.post("/api/launchd/{action}")
async def launchd_action(action: str, request: Request):
    from .. import launchd, osutil, services
    body = await request.json()
    if not body.get("confirm"):
        raise HTTPException(400, "confirmation required")
    if action == "install":
        if bot_state().get("managed_by") == "app":
            stop_bot()  # the OS takes over the bot
        return {"output": await asyncio.to_thread(services.install), "pmset": launchd.PMSET_HINT if osutil.IS_MAC else ""}
    if action == "uninstall":
        return {"output": await asyncio.to_thread(services.uninstall)}
    raise HTTPException(400)


def already_running() -> bool:
    try:
        return httpx.get(f"http://127.0.0.1:{PORT}/api/status", timeout=2, headers={"host": f"127.0.0.1:{PORT}"}).status_code == 200
    except httpx.HTTPError:
        return False


def serve(open_browser: bool = True) -> None:
    import uvicorn
    from .. import osutil
    url = f"http://127.0.0.1:{PORT}"
    if already_running():   # already running? just open it
        if open_browser:
            osutil.open_url(url)
        return
    if open_browser:
        threading.Timer(1.2, lambda: osutil.open_url(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
