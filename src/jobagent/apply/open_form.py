"""`python -m jobagent.apply.open_form <application_id> [--phone | --remote]` — pre-filled form, never submitted.

Default: a visible window on the Mac. After filling, it stays open and listens to Telegram: fields it couldn't
fill are sent to you as buttons; your replies (or agent drafts) are typed into this same window.
--phone:  also wake the Mac's display and keep it awake for 20 minutes (screen sharing).
--remote: no window — a phone-sized session you drive from the app's live page (/live/<id>, via Tailscale).

Every session runs a small control server on 127.0.0.1 (random port + token, written to data/live/<id>/state.json)
that the app uses for pictures, taps, typing and scrolling. Only the app talks to it.
"""
from __future__ import annotations

import html
import json
import logging
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import config, db
from ..models import Application, Job
from . import answers, assist, form_prefill, live
from .dispatch import _extra_docs, _person

e = html.escape
log = logging.getLogger("jobagent.open_form")
AWAKE_SECONDS = 20 * 60
LIVE_HOURS = 3   # stop listening after this long even if the window is left open
IDLE_MINUTES = 30  # a phone session with nobody looking closes itself
# Page size for whole-page pictures; inner=True when the form scrolls inside its own box (SuccessFactors, Workday…),
# so the phone must scroll it on the Mac instead of scrolling a long picture.
# an open CAPTCHA puzzle (hCaptcha / reCAPTCHA image grid / Cloudflare): its iframe, if big and visible
CHALLENGE_JS = r"""() => {
  for (const f of document.querySelectorAll('iframe')) {
    const src = f.src || '';
    if (!/hcaptcha\.com.*(frame=challenge|challenge)|recaptcha\/(api2|enterprise)\/bframe|challenges\.cloudflare\.com/i.test(src)) continue;
    const r = f.getBoundingClientRect(), st = getComputedStyle(f);
    let hidden = st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0;
    for (let n = f.parentElement; n && !hidden; n = n.parentElement) {
      const s = getComputedStyle(n); if (s.visibility === 'hidden' || s.display === 'none' || Number(s.opacity) === 0) hidden = true;
    }
    if (!hidden && r.width > 150 && r.height > 150) return {top: r.top, bottom: r.bottom, h: r.height};
  }
  return null;
}"""

DOC_JS = """() => {
  const de = document.documentElement, b = document.body;
  const h = Math.max(de.scrollHeight, b ? b.scrollHeight : 0);
  let inner = false;
  if (h <= innerHeight + 4) {
    for (const el of document.querySelectorAll("body *")) {
      if (el.scrollHeight <= el.clientHeight + 40 || el.clientHeight < innerHeight * 0.4) continue;
      const oy = getComputedStyle(el).overflowY;
      if (oy === "auto" || oy === "scroll") { inner = true; break; }
    }
  }
  return {w: de.clientWidth || innerWidth, h, inner};
}"""
# A site's own anti-spam / bot check refused the automated browser — we never try to get around it.
SITE_BLOCK_RX = re.compile(r"flagged as (possible |potential )?spam|unusual traffic|are you a robot|automated (queries|requests|access)|"
                           r"request (was )?blocked|access (is )?denied|bot (activity )?detected|verify you are (a )?human|"
                           r"als spam (markiert|eingestuft)|ungewöhnliche(n)? (aktivität|datenverkehr)", re.I)
FULL_MAX_H = 9000   # whole-page pictures stop here (very long pages: use Screen mode for the rest)
KEYS = {"Backspace", "Enter", "Tab", "Shift+Tab", "Escape", "ArrowDown", "ArrowUp", "Space"}


def viewer_text() -> str:
    from ..remote import settings
    host = settings().get("host")
    return ("To see the Mac's screen from your phone: <b>Chrome Remote Desktop</b> → your Mac, or a VNC app → "
            + (f"<code>vnc://{e(host)}</code>" if host else "your Mac's address") + ".")


def report(page, app_id: int, job: Job, rep=None, *, head: str | None = None, phone: bool = False) -> None:
    """Picture of the open form + one button per required field that's still empty."""
    from ..bot import notify
    missing = form_prefill.missing_fields(page)
    live.write_state(app_id, missing)
    lines = [head or f"🖥 <b>Open on your Mac:</b> {e(job.title)} @ {e(job.company_name)}"]
    if rep is not None:
        lines.append(f"✅ {len(rep.filled)} field(s) filled" + (f" · 📎 {len(rep.uploaded)} file(s)" if rep.uploaded else ""))
        if rep.blocked:
            lines.append(f"⚠️ I got stuck ({e(rep.blocked)}). The window is still open — tell me what to do below.")
    if missing:
        lines.append(f"❓ <b>{len(missing)} required field(s) still empty</b> — tap one to answer it:")
    else:
        lines.append("Nothing required is empty that I can see.")
    if phone:
        lines.append(viewer_text())
    lines.append("You press Submit yourself — I never send it from here.")
    rows = [[{"text": f"✏️ {m['label'][:40] or 'field'}", "callback_data": f"lf:{app_id}:{i}"}] for i, m in enumerate(missing[:8])]
    rows.append([{"text": "✏️ Another field", "callback_data": f"lo:{app_id}"},
                 {"text": "➡️ Click a button", "callback_data": f"lc:{app_id}"}])
    rows.append([{"text": "📸 New picture", "callback_data": f"ls:{app_id}"}])
    shot = config.DATA_DIR / "live" / str(app_id) / "form.png"
    try:
        page.screenshot(path=str(shot), full_page=False)
        notify.send_photo(shot, "\n".join(lines), rows)
    except Exception:
        notify.send("\n".join(lines), rows)


class Session:
    """The open form: current page (follows new tabs), command queue from the control server."""

    def __init__(self, page, ctx: dict | None = None):
        self.page = page
        self.ctx = ctx or {}          # bank, person, cv, letter, extra_docs, role_answers (for autofill/suggestions)
        self.autofilled: set[str] = set()   # page URLs already auto-filled once
        self.last_cmd = 0.0                  # last tap/typing from the phone (autopilot waits while you work)
        self.jobs: queue.Queue = queue.Queue()
        self.last_seen = time.time()
        self.closed = False
        page.context.on("page", self._new_page)

    def _new_page(self, pg) -> None:
        self.page = pg

    def current(self):
        if self.page.is_closed():
            alive = [p for p in self.page.context.pages if not p.is_closed()]
            if alive:
                self.page = alive[-1]
        return self.page

    def call(self, cmd: dict, timeout: float = 40):
        """From the HTTP thread: run `cmd` on the browser thread and wait for the result."""
        done = threading.Event()
        box: dict = {}
        self.jobs.put((cmd, box, done))
        if not done.wait(timeout):
            return {"error": "the form is busy, try again"}
        return box.get("result")

    def run_pending(self) -> None:
        while True:
            try:
                cmd, box, done = self.jobs.get_nowait()
            except queue.Empty:
                return
            try:
                box["result"] = self.execute(cmd)
            except Exception as exc:
                box["result"] = {"error": str(exc).splitlines()[0][:200]}
            done.set()

    def execute(self, cmd: dict):
        page = self.current()
        what = cmd.get("cmd")
        self.last_seen = time.time()
        if what not in ("frame", "missing", "suggest", "files", "fields", "sitecheck"):
            self.last_cmd = time.time()
        if what == "frame":   # fast = phone-size picture (1/4 of the pixels), sharp = full retina
            size = page.viewport_size or page.evaluate("({width: innerWidth, height: innerHeight})")
            sharp = cmd.get("quality") == "sharp"
            puzzle = page.evaluate(CHALLENGE_JS)
            if puzzle:   # a CAPTCHA puzzle is open: never resize/scroll under it (it re-positions itself); show the screen
                vh0 = size["height"]
                if puzzle["top"] < 0 or puzzle["bottom"] > vh0:
                    page.evaluate(f"window.scrollBy(0, {puzzle['top'] - max(0, (vh0 - puzzle['h']) / 2)})")
                    page.wait_for_timeout(300)
                jpeg = page.screenshot(type="jpeg", quality=70 if sharp else 55, scale="device" if sharp else "css")
            elif cmd.get("full"):   # the whole page in one picture: the phone scrolls it locally, no round trips
                doc = page.evaluate(DOC_JS)
                h = int(min(max(doc["h"], size["height"]), FULL_MAX_H))
                jpeg = page.screenshot(type="jpeg", quality=62 if sharp else 45, scale="device" if sharp else "css",
                                       full_page=True, clip={"x": 0, "y": 0, "width": doc["w"] or size["width"], "height": h})
                size = {"width": doc["w"] or size["width"], "height": h, "inner": bool(doc.get("inner"))}
            else:
                jpeg = page.screenshot(type="jpeg", quality=70 if sharp else 50, scale="device" if sharp else "css")
            import hashlib
            tag = hashlib.md5(jpeg).hexdigest()[:16]
            vh = (page.viewport_size or {}).get("height") or 860
            meta = {"w": size["width"], "h": size["height"], "vh": vh, "inner": size.get("inner", False),
                    "url": page.url, "etag": tag, "captcha": bool(puzzle)}
            if cmd.get("etag") == tag:   # nothing changed: don't send the picture again
                return dict(meta, same=True)
            return dict(meta, jpeg=jpeg)
        if what == "tap":
            x, y = float(cmd["x"]), float(cmd["y"])
            if cmd.get("page") and not page.evaluate(CHALLENGE_JS):
                # a point on the whole-page picture: scroll only if it's off screen, then use screen coordinates
                vh, sy = page.evaluate("[innerHeight, scrollY]")
                if not (sy + 40 <= y <= sy + vh - 40):
                    page.evaluate(f"window.scrollTo(0, {max(0.0, y - vh / 2)})")
                    page.wait_for_timeout(120)
                    sy = page.evaluate("scrollY")
                y -= sy
            hit = page.evaluate(HIT_JS, [x, y])
            if hit and hit.get("select"):
                return {"select": hit}
            if hit and hit.get("file"):
                return {"note": "Uploads: switch to 📝 Form to see, replace or remove the attached files."}
            page.mouse.click(x, y)
            page.wait_for_timeout(250)
            return {"focus": page.evaluate(FOCUS_JS)}
        if what == "type":
            text = str(cmd.get("text", ""))[:5000]
            if cmd.get("replace"):
                page.keyboard.press("ControlOrMeta+A")
                page.keyboard.press("Backspace")
            page.keyboard.type(text, delay=15)
            return {"focus": page.evaluate(FOCUS_JS)}
        if what == "key":
            if cmd.get("key") not in KEYS:
                return {"error": "key not allowed"}
            page.keyboard.press(cmd["key"])
            return {"focus": page.evaluate(FOCUS_JS)}
        if what == "scroll":
            page.mouse.move(float(cmd.get("x", 200)), float(cmd.get("y", 400)))
            page.mouse.wheel(0, float(cmd.get("dy", 400)))
            page.wait_for_timeout(200)
            return {"ok": True}
        if what == "choose":
            ok = page.evaluate(CHOOSE_JS, str(cmd.get("option", "")))
            return {"ok": bool(ok)}
        if what == "fill":
            ok = form_prefill.fill_by_label(page, cmd["label"], cmd["value"])
            if ok and cmd.get("remember"):
                assist.remember(cmd["label"], cmd["value"], cmd.get("kind", "text"), self.ctx)
            return {"ok": ok}
        if what == "missing":
            return {"missing": form_prefill.missing_fields(page)}
        if what == "autofill":   # fill everything known on the current page (sign-up pages included)
            self.autofilled.add(page.url)
            res = assist.autofill(page, self.ctx)
            res["missing"] = assist.missing_with_suggestions(page, self.ctx)
            return res
        if what == "suggest":    # empty required fields with tap-to-fill chips; or chips for one field
            if cmd.get("label"):
                return {"suggestions": assist.suggestions(page, {"label": cmd["label"], "kind": cmd.get("kind", "text")}, self.ctx)}
            return {"missing": assist.missing_with_suggestions(page, self.ctx)}
        if what == "fill_many":  # several answers in one round trip ("Accept all suggestions")
            done = {}
            for it in (cmd.get("items") or [])[:40]:
                ok = assist.apply_value(page, str(it.get("label", "")), str(it.get("value", "")))
                done[it.get("label", "")] = ok
                if ok and it.get("remember", True):
                    assist.remember(str(it.get("label", "")), str(it.get("value", "")), str(it.get("kind", "text")), self.ctx)
            return {"done": done, "missing": assist.missing_with_suggestions(page, self.ctx)}
        if what == "sitecheck":   # the site refuses automated browsers (spam / bot check): the phone shows other steps
            text = page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 20000)")
            m = SITE_BLOCK_RX.search(text or "")
            return {"blocked": bool(m), "text": m.group(0)[:160] if m else ""}
        if what in ("fields", "set_field", "clear_file", "attach", "attach_paths", "next"):   # 📝 Form view
            from . import formview
            if not formview.ALLOWED_ROOTS:
                from .. import config
                from ..documents import DOC_DIR
                formview.ALLOWED_ROOTS[:] = [DOC_DIR, config.OUTPUT_DIR, config.DATA_DIR / "uploads"]
            if what == "set_field":
                res = formview.set_field(page, int(cmd["i"]), str(cmd.get("value", "")))
                if res.get("ok") and cmd.get("remember") and cmd.get("label"):
                    assist.remember(str(cmd["label"]), str(cmd.get("value", "")), str(cmd.get("kind", "text")), self.ctx)
            elif what == "clear_file":
                res = formview.clear_file(page, int(cmd["i"]))
            elif what == "attach":
                res = formview.attach_docs(page, int(cmd["i"]), [str(x) for x in (cmd.get("docs") or [])], self.ctx,
                                           [str(x) for x in (cmd.get("paths") or [])], bool(cmd.get("add")))
            elif what == "attach_paths":
                res = formview.attach_paths(page, int(cmd["i"]), [str(x) for x in (cmd.get("paths") or [])], self.ctx,
                                            add=bool(cmd.get("add")))
            elif what == "next":
                res = formview.next_page(page)
            else:
                res = {"ok": True}
            res["fields"] = formview.read(self.current())
            res["docs"] = [{"id": d["id"], "label": d["label"]} for d in assist.documents(self.ctx)]
            res["url"] = self.current().url
            return res
        if what == "files":
            return {"fields": assist.upload_fields(page),
                    "docs": [{"id": d["id"], "label": d["label"]} for d in assist.documents(self.ctx)]}
        if what == "upload":
            return assist.upload(page, self.ctx, [str(x) for x in (cmd.get("docs") or [])], cmd.get("field"))
        if what == "back":
            page.go_back()
            return {"ok": True}
        if what == "close":
            self.closed = True
            return {"ok": True}
        return {"error": f"unknown command {what}"}


# what is under the finger: native <select> (rendered by the OS, invisible in pictures) or a file input
HIT_JS = r"""([x, y]) => {
  const el = document.elementFromPoint(x, y); if (!el) return null;
  const lab = el.closest('label'); const target = (lab && lab.control) || el;
  const sel = target.closest && target.closest('select');
  if (sel) { document.querySelectorAll('[data-jobagent-sel]').forEach(e => e.removeAttribute('data-jobagent-sel'));
    sel.setAttribute('data-jobagent-sel', '1');
    const l = sel.labels && sel.labels[0] ? sel.labels[0].innerText.trim() : (sel.getAttribute('aria-label') || '');
    return {select: true, label: l.slice(0, 80), options: [...sel.options].map(o => o.text), current: sel.selectedIndex}; }
  if (target.type === 'file') return {file: true};
  return {tag: el.tagName};
}"""
FOCUS_JS = r"""() => { const e = document.activeElement;
  if (!e || !(e.isContentEditable || ['INPUT', 'TEXTAREA'].includes(e.tagName))) return null;
  if (['checkbox', 'radio', 'submit', 'button', 'file'].includes((e.type || '').toLowerCase())) return null;
  const l = (e.labels && e.labels[0] ? e.labels[0].innerText : (e.getAttribute('aria-label') || e.placeholder || '')).trim();
  const secret = (e.type || '').toLowerCase() === 'password';   // a password is never sent to the phone
  return {label: l.slice(0, 80), value: secret ? '' : (e.isContentEditable ? e.innerText : e.value),
          multiline: e.tagName === 'TEXTAREA', secret}; }"""
CHOOSE_JS = r"""opt => { const s = document.querySelector('[data-jobagent-sel]'); if (!s) return false;
  const i = [...s.options].findIndex(o => o.text === opt); if (i < 0) return false;
  s.selectedIndex = i; s.dispatchEvent(new Event('input', {bubbles: true})); s.dispatchEvent(new Event('change', {bubbles: true}));
  return true; }"""


def start_control(session: Session, app_id: int) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def do_POST(self):
            if self.headers.get("X-Token") != token:
                self.send_response(403); self.end_headers(); return
            try:
                cmd = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                cmd = {}
            slow = cmd.get("cmd") in ("autofill", "fill_many", "upload", "suggest", "attach", "attach_paths", "next", "set_field")
            res = session.call(cmd, 95 if slow else 40) or {}
            if isinstance(res, dict) and "jpeg" in res:
                body = res.pop("jpeg")
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("X-Meta", json.dumps(res))
            else:
                body = json.dumps(res).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    live.write_state(app_id, port=server.server_address[1], token=token)
    return server


MAX_AUTO_STEPS = 12   # Next/Continue clicks per session (a loop guard)


class Autopilot:
    """Runs between commands on the browser thread: when the visible form changes (new page or step), fill it,
    press Next/Continue/Create account when nothing required is empty, finish email verification from Gmail,
    log in with the saved password. Stops before any final Submit and whenever you're needed."""

    def __init__(self, session: "Session", app_id: int, job: Job, ctx: dict, first_filled: bool = True):
        self.s, self.app_id, self.job, self.ctx = session, app_id, job, ctx
        self.sig, self.sig_at = None, time.time()
        self.done: set[str] = set()      # signatures already handled
        self.steps: list[str] = []       # buttons clicked, in order
        self.waiter = None               # verification email waiter
        self.notified: set[str] = set()
        self.first_filled = first_filled
        self.total_filled = 0

    def tick(self) -> None:
        pg = self.s.current()
        if time.time() - self.s.last_cmd < 4:   # you're tapping/typing right now: don't move the page under you
            return
        if self.waiter is not None:
            return self._verify(pg)
        sig = assist.form_signature(pg)
        if sig != self.sig:
            self.sig, self.sig_at = sig, time.time()
            return
        if sig in self.done or time.time() - self.sig_at < 1.5:
            return
        self.done.add(sig)
        res = {}
        if self.first_filled:
            self.first_filled = False      # page 1 was filled by open_for_user
        else:
            try:
                res = assist.autofill(pg, self.ctx)
                self.total_filled += res.get("filled", 0)
            except Exception:
                log.info("auto-fill failed", exc_info=True)
        if assist.verification_needed(pg) and not form_prefill.missing_fields(pg):
            from .verify_email import Waiter
            self.waiter = Waiter(pg.url, self.job.company_name)
            self._state(pg, res, note="📧 waiting for the verification email…")
            return
        clicked = None
        if len(self.steps) < MAX_AUTO_STEPS:
            clicked = assist.advance(pg)
        if clicked:
            self.steps.append(clicked)
            self._state(pg, res, note=f"➡️ pressed “{clicked}”")
            self.sig = None                 # look at the next page fresh
            return
        self._state(pg, res)
        self._maybe_notify(pg)

    def _verify(self, pg) -> None:
        from .verify_email import use
        if self.waiter.expired:
            self.waiter = None
            self._state(pg, {}, note="📧 no verification email arrived in 10 minutes — open it from your inbox")
            return self._maybe_notify(pg, force_text="📧 Please confirm your email from your inbox, then continue.")
        if not self.waiter.due():
            return
        found = self.waiter.check()
        if found:
            self.waiter = None
            try:
                did = use(pg, found)
            except Exception as exc:
                did = f"couldn't use it ({str(exc).splitlines()[0][:80]})"
            self._state(pg, {}, note=f"📧 verification email found — {did}")
            self.sig = None

    def _state(self, pg, res: dict, note: str | None = None) -> None:
        auto = {"url": pg.url, "filled": self.total_filled or res.get("filled", 0), "password": res.get("password"),
                "password_note": res.get("password_note"), "steps": self.steps[-6:], "note": note}
        try:
            live.write_state(self.app_id, auto=auto, missing=form_prefill.missing_fields(pg))
        except Exception:
            pass

    def _maybe_notify(self, pg, force_text: str | None = None) -> None:
        """Background mode: one Telegram message when the form needs you (or is ready for your Submit)."""
        if not self.ctx.get("notify") or self.sig in self.notified:
            return
        self.notified.add(self.sig)
        from ..bot import notify
        from .dispatch import phone_fill_button
        miss = form_prefill.missing_fields(pg)
        if force_text:
            why = force_text
        elif assist.has_captcha(pg):
            why = "🧩 A CAPTCHA needs you."
        elif miss or assist.consent_links(pg):
            why = f"❓ {len(miss) or 1} thing(s) need you: " + ", ".join(m["label"][:40] for m in miss[:3])
        else:
            why = "✅ Filled in — check it and press the form's Submit yourself."
        btn = phone_fill_button(self.app_id)
        text = (f"📝 <b>{e(self.job.title)}</b> @ {e(self.job.company_name)}\n{why}"
                + (f"\nSteps done: {e(' → '.join(self.steps))}" if self.steps else ""))
        try:
            shot = config.DATA_DIR / "live" / str(self.app_id) / "form.png"
            pg.screenshot(path=str(shot), type="png", scale="css")
            notify.send_photo(shot, text, [[btn]] if btn else None)
        except Exception:
            notify.send(text, [[btn]] if btn else None)


def serve_live(page, app_id: int, job: Job, rep, phone: bool, remote: bool = False, ctx: dict | None = None) -> None:
    session = Session(page, ctx)
    session.autofilled.add(page.url)   # the first page was just filled by open_for_user
    server = start_control(session, app_id)
    live.write_state(app_id, phase="ready", mode="remote" if remote else "window", blocked=rep.blocked, version=live.VERSION,
                     filled=len(rep.filled), uploaded=rep.uploaded)
    if remote:
        live.write_state(app_id, missing=form_prefill.missing_fields(page))
    else:
        report(page, app_id, job, rep, phone=phone)
    pilot = Autopilot(session, app_id, job, ctx) if remote and ctx else None
    idle = IDLE_MINUTES * (3 if ctx and ctx.get("notify") else 1)   # background sessions wait longer for you
    deadline = time.time() + LIVE_HOURS * 3600
    try:
        while not session.closed and time.time() < deadline:
            pg = session.current()
            if pg.is_closed():
                break
            if remote and time.time() - session.last_seen > idle * 60:
                break
            session.run_pending()
            if pilot:
                try:
                    pilot.tick()
                except Exception:
                    log.info("autopilot step failed", exc_info=True)
            for req in live.take(app_id):
                if remote and req.get("do") == "fill":
                    form_prefill.fill_by_label(pg, req["label"], req["value"])
                else:
                    handle(pg, app_id, job, req)
            pg.wait_for_timeout(60)
    except Exception:
        log.info("form window closed")
    finally:
        server.shutdown()
        live.close(app_id)


def handle(page, app_id: int, job: Job, req: dict) -> None:
    from ..bot import notify
    what = req.get("do")
    try:
        if what == "fill":
            ok = form_prefill.fill_by_label(page, req["label"], req["value"])
            head = (f"✅ Typed into <b>{e(req['label'][:60])}</b>" if ok else
                    f"⚠️ Couldn't put that into <b>{e(req['label'][:60])}</b> — check the field name, or do it by screen sharing.")
            return report(page, app_id, job, head=head)
        if what == "click":
            res = form_prefill.click_text(page, req.get("text", ""))
            head = {"ok": f"➡️ Clicked “{e(req['text'][:40])}”.",
                    "submit": "🛑 That looks like the final Submit — press it yourself on the Mac (or by screen sharing).",
                    "not found": f"⚠️ No button called “{e(req.get('text', '')[:40])}” on the page."}.get(res, "⚠️ Nothing to click.")
            return report(page, app_id, job, head=head)
        if what == "shot":
            return report(page, app_id, job)
    except Exception as exc:
        notify.send(f"⚠️ {e(str(exc).splitlines()[0][:200])}")


def main(app_id: int, phone: bool = False, remote: bool = False, notify: bool = False) -> None:
    """notify=True (background queue): message Telegram when the form needs you or is ready for your Submit."""
    import os
    logging.basicConfig(level=logging.INFO)
    for noisy in ("httpx", "httpx2", "httpcore", "telegram"):   # request URLs can contain secrets (Telegram bot key)
        logging.getLogger(noisy).setLevel(logging.WARNING)
    from ..tailor import sync_from_resume_matcher
    live.write_state(app_id, phase="filling", mode="remote" if remote else "window")
    from ..osutil import keep_awake
    if phone:  # wake the display now (the fill takes ~20 s) and keep the computer awake while you work on it
        keep_awake(seconds=AWAKE_SECONDS)
    if remote:  # keep the computer from sleeping while this session lives (the display may stay off)
        keep_awake(pid=os.getpid())
    try:
        sync_from_resume_matcher(app_id)
    except Exception:
        log.warning("couldn't sync from Resume Matcher", exc_info=True)
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
    bank, person, extra = answers.bank(), _person(), _extra_docs()
    role = (app.quality_report or {}).get("form_answers")
    ctx = {"bank": bank, "person": person, "cv": app.tailored_cv_path, "letter": app.letter_path,
           "extra_docs": extra, "role_answers": role, "app_id": app_id, "notify": notify}
    try:
        form_prefill.open_for_user(job.apply_url or job.url, bank, person, app.tailored_cv_path,
                                   app.letter_path, role, extra,
                                   on_ready=lambda page, rep: serve_live(page, app_id, job, rep, phone, remote, ctx),
                                   phone=remote)
    except Exception as exc:
        live.write_state(app_id, phase="failed", error=str(exc).splitlines()[0][:200])
        time.sleep(30)  # let the live page read the error
        raise
    finally:
        if live.read_state(app_id).get("phase") != "failed":
            live.close(app_id)


if __name__ == "__main__":
    main(int(sys.argv[1]), phone="--phone" in sys.argv[2:], remote="--remote" in sys.argv[2:] or "--background" in sys.argv[2:],
         notify="--background" in sys.argv[2:])
