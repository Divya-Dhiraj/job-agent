"""Telegram bot (long polling, allowlisted chat only). Run: `jobagent bot`.

UX: a persistent menu keyboard, a single review card you flip through (edited in place), files on
demand, button-driven settings and answer editing, and "paste a job link" to try a job or add a company.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlmodel import select
from telegram import (BotCommand, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto,
                      MenuButtonCommands, MenuButtonWebApp, WebAppInfo,
                      ReplyKeyboardMarkup, Update)
from telegram.error import BadRequest
from telegram.ext import (Application as TgApp, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from .. import config, db, orchestrator, secrets
from ..models import Application, Company, Event, Job, Run, Score
from . import notify, ui

log = logging.getLogger("jobagent.bot")
e = html.escape
URL_RX = re.compile(r"https?://\S+")
APPLIED_STATES = ["submitted", "received", "info_request", "interview", "offer", "rejected", "ghosted"]


# ---------------------------------------------------------------- helpers

def _kb(rows: list[list[dict]] | None):
    if not rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], callback_data=b.get("callback_data"), url=b.get("url"),
                                                       web_app=WebAppInfo(b["web_app"]["url"]) if b.get("web_app") else None)
                                  for b in row] for row in rows])


MENU = ReplyKeyboardMarkup(ui.MENU_ROWS, resize_keyboard=True, is_persistent=True,
                           input_field_placeholder="Tap a button, paste a job link, or type /help")


async def say(update: Update, text: str, rows=None, *, menu: bool = False) -> None:
    await update.effective_message.reply_html(text[:4090], disable_web_page_preview=True,
                                              reply_markup=MENU if menu else _kb(rows))


async def show(update: Update, text: str, rows=None) -> None:
    """Edit the message the button belongs to (keeps the chat tidy); otherwise send a new one."""
    q = update.callback_query
    if q:
        try:
            await q.edit_message_text(text[:4090], parse_mode="HTML", reply_markup=_kb(rows), disable_web_page_preview=True)
            return
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return
    await say(update, text, rows)


async def ask(update: Update, ctx: ContextTypes.DEFAULT_TYPE, prompt: str, placeholder: str, awaiting: dict) -> None:
    ctx.user_data["awaiting"] = awaiting
    await update.effective_message.reply_html(prompt, reply_markup=ForceReply(selective=True, input_field_placeholder=placeholder[:64]))


async def send_file(update: Update, path: str | None, caption: str = "") -> None:
    if not path or not Path(path).exists():
        return await say(update, "That file isn't available.")
    with open(path, "rb") as fh:
        if path.endswith(".png"):
            await update.effective_message.reply_photo(fh, caption=caption[:1000])
        else:
            await update.effective_message.reply_document(fh, filename=Path(path).name, caption=caption[:1000])


def _app(app_id: int) -> tuple[Application, Job]:
    with db.session() as s:
        a = s.get(Application, app_id)
        return a, s.get(Job, a.job_id)


# ---------------------------------------------------------------- menu actions

async def act_help(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await say(update, ui.HELP, menu=True)


async def act_review(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = await asyncio.to_thread(ui.review_card, 0)
    await say(update, text, rows)


async def _launch_search(update: Update, scope: str, roles: list[str]) -> None:
    from ..master_select import FAMILY_LABELS
    from ..settings_store import save_search_roles
    cleaned = save_search_roles(roles)
    try:
        with orchestrator.run_lock():
            busy = False
    except orchestrator.RunInProgress:
        busy = True
    if busy:                                       # never stack a second run behind the first
        with db.session() as s:
            run = s.exec(select(Run).order_by(Run.id.desc())).first()
        text = orchestrator.progress_text(run.per_source_counts if run and not run.finished else None)
        return await show(update, f"⏳ <b>A search is running</b>\n{text}\n\nNew applications arrive here batch by batch.")
    subprocess.Popen([sys.executable, "-m", "jobagent.cli", "run", "--trigger", "telegram", "--scope", scope,
                      "--roles", ",".join(cleaned)],
                     cwd=str(config.ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    label = ", ".join(FAMILY_LABELS[r] for r in cleaned)
    await show(update, f"🔎 <b>Searching {e(label)}…</b> Jobs are checked in small batches — I'll message you as soon as "
               "a batch has new applications ready. Send /refresh again anytime to see how far it is.")


async def act_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    from ..master_select import FAMILIES, normalise_roles
    from ..settings_store import get_search_roles
    args = [a.lower() for a in (getattr(ctx, "args", None) or [])]
    scope = args[0] if args and args[0] in ("all", "portals", "boards") else "all"
    role_args = [a for a in args if a not in ("all", "portals", "boards") or (a == "all" and len(args) > 1)]
    if args and args[0] not in ("all", "portals", "boards", *FAMILIES) and "," not in args[0]:
        return await say(update, "Usage: /refresh [portals|boards|all] [analyst|ai|developer|all]")
    try:
        with orchestrator.run_lock():
            busy = False
    except orchestrator.RunInProgress:
        busy = True
    if busy:
        with db.session() as s:
            run = s.exec(select(Run).order_by(Run.id.desc())).first()
        text = orchestrator.progress_text(run.per_source_counts if run and not run.finished else None)
        return await say(update, f"⏳ <b>A search is running</b>\n{text}\n\nNew applications arrive here batch by batch.")
    if role_args:
        return await _launch_search(update, scope, normalise_roles(",".join(role_args)))
    sel = get_search_roles()
    ctx.user_data["search_roles"] = list(sel)
    text, rows = ui.search_roles_screen(sel, scope)
    await show(update, text, rows)


async def act_status(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    with db.session() as s:
        run = s.exec(select(Run).order_by(Run.id.desc())).first()
        portals = len(s.exec(select(Company.id).where(Company.status == "active")).all())
    waiting = len(await asyncio.to_thread(ui.review_items))
    try:
        with orchestrator.run_lock():
            running = False
    except orchestrator.RunInProgress:
        running = True
    lines = [f"📊 <b>Status</b>", f"{'🔎 A search is running now' if running else '💤 No search running'}"
             + (" · ⏸ schedule paused" if orchestrator.is_paused() else " · next at 07:00 / 13:00"),
             f"🏢 {portals} company portals · 📋 {waiting} waiting for you"]
    if run:
        c = run.per_source_counts or {}
        when = run.finished or run.started
        lines += ["", f"<b>Last search</b> #{run.id} ({e(run.trigger)}) · {when:%d.%m %H:%M} UTC",
                  f"collected {c.get('collected', 0)} · new {c.get('new', 0)} · passed filters {c.get('kept', 0)} · "
                  f"scored {c.get('scored', 0)} · tailored {c.get('tailored', 0)}",
                  "sources: " + ", ".join(f"{k.replace('jobspy_', '')} {v}" for k, v in c.items()
                                          if k.startswith(("jobspy_", "arbeitsagentur", "portal_jobs")))]
        if run.errors:
            lines.append(f"⚠️ {len(run.errors)} issue(s): {e(', '.join(str(x.get('stage')) for x in run.errors[:5]))}")
    await say(update, "\n".join(lines), [[ui.button("📋 Review", "menu:review"), ui.button("🔎 Search now", "menu:search")]])


async def act_apps(update: Update, _: ContextTypes.DEFAULT_TYPE, waiting: bool = False) -> None:
    """Confirmed applications (a confirmation email arrived). Submitted-but-unconfirmed are one line + a button."""
    states = ui.SUBMITTED if waiting else ui.CONFIRMED
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.status.in_(states)).order_by(Application.applied_at.desc())).all()
        n_wait = len(s.exec(select(Application.id).where(Application.status.in_(ui.SUBMITTED))).all())
    icon = {"submitted": "📤", "applied": "📤", "received": "✅", "info_request": "📝", "interview": "🎉", "offer": "🏆", "rejected": "📭", "ghosted": "👻"}
    title = "📨 <b>Submitted — waiting for a confirmation email</b>" if waiting else "🗂 <b>Applications confirmed by email</b>"
    lines = [title, ""]
    kb = []
    for a, j in rows[:15]:
        lines.append(f"{icon.get(a.status, '•')} <b>{e(j.company_name)}</b> — {e(j.title[:50])} · {ui.status_text(a.status)}"
                     + (f" · {a.applied_at:%d.%m}" if a.applied_at else ""))
        kb.append([ui.button(f"{icon.get(a.status, '•')} {j.company_name[:28]}", f"ad:{a.id}")])
    if not rows:
        lines.append("Nothing here yet." if waiting else
                     "No confirmations yet. An application appears here as soon as the company's confirmation email arrives.")
    if not waiting and n_wait:
        lines.append(f"\n📨 {n_wait} submitted, waiting for a confirmation email.")
        kb.append([ui.button(f"📨 Waiting for confirmation ({n_wait})", "aw:0")])
    if waiting:
        kb.append([ui.button("⬅️ Confirmed applications", "menu:apps")])
    await show(update, "\n".join(lines) + ("\n\nTap one to update it." if rows else ""), kb[:12])


async def act_app(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await say(update, ui.app_text(), ui.app_buttons() or None)


async def act_dashboard(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    from . import dashboard
    await say(update, await asyncio.to_thread(dashboard.summary_text), ui.app_buttons() or None)
    await _dashboard_shot(update, "home")


async def _dashboard_shot(update: Update, page: str) -> None:
    """Send (or swap in place) a screenshot of one app screen."""
    from . import dashboard
    q = update.callback_query
    note = None if q else await update.effective_message.reply_html("📸 Taking a picture of your dashboard…")
    try:
        path = await asyncio.to_thread(dashboard.screenshot, page)
    except Exception as exc:
        msg = f"⚠️ Couldn't capture the dashboard: {e(str(exc))[:200]}"
        return await (note.edit_text(msg, parse_mode="HTML") if note else say(update, msg))
    caption = f"📈 <b>{dashboard.PAGES[page]}</b> · {datetime.now():%H:%M}"
    kb = _kb(dashboard.page_buttons(page))
    with open(path, "rb") as fh:
        if q and q.message and q.message.photo:
            await q.edit_message_media(InputMediaPhoto(fh, caption=caption, parse_mode="HTML"), reply_markup=kb)
        else:
            await update.effective_message.reply_photo(fh, caption=caption, parse_mode="HTML", reply_markup=kb)
    if note:
        await note.delete()


async def act_browse(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = await asyncio.to_thread(ui.browse_screen, ctx.user_data.get("browse") or {})
    await show(update, text, rows)


async def act_files(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = await asyncio.to_thread(ui.files_screen)
    await show(update, text, rows)


async def act_documents(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = await asyncio.to_thread(ui.documents_screen)
    await show(update, text, rows)


async def on_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """A document or photo sent to the bot becomes one of 'My documents'."""
    from ..documents import TYPES, guess_type
    m = update.effective_message
    if m.document:
        tg_file, name = await m.document.get_file(), m.document.file_name or "document.pdf"
    else:
        tg_file, name = await m.photo[-1].get_file(), f"photo_{m.message_id}.jpg"
    inbox = config.DATA_DIR / "incoming"
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / name
    await tg_file.download_to_drive(str(path))
    ctx.user_data["newdoc"] = {"path": str(path), "name": name}
    guess = guess_type(name)
    await say(update, f"📎 Got <b>{e(name)}</b>. What kind of document is it?\n"
              "ℹ️ This decides where it goes in application forms.",
              [[ui.button(("⭐ " if t == guess else "") + label, f"dt:{t}")] for t, label in TYPES.items()]
              + [[ui.button("Cancel", "dt:cancel")]])


async def _send_app_files(update: Update, app_id: int) -> None:
    from ..tailor import sync_from_resume_matcher
    await asyncio.to_thread(sync_from_resume_matcher, app_id)
    a, j = _app(app_id)
    folder = Path(a.tailored_cv_path).parent if a.tailored_cv_path else None
    sent = 0
    for p in [a.tailored_cv_path, a.letter_path] + ([str(x) for x in sorted(folder.glob("*.png"))] if folder else []):
        if p and Path(p).exists():
            await send_file(update, p, f"{j.company_name} — {Path(p).name}")
            sent += 1
    await say(update, f"📁 Sent {sent} file(s) for <b>{e(j.company_name)}</b>.",
              [[ui.button("📎 My documents", "docs:menu"), ui.button("📁 All files", "menu:files")]])


async def act_companies(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = await asyncio.to_thread(ui.companies_screen)
    await show(update, text, rows)


async def act_settings(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = ui.settings_screen(orchestrator.is_paused())
    await show(update, text, rows)


async def act_answers(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    text, rows = ui.answers_screen()
    await show(update, text, rows)


ACTIONS = {"help": act_help, "review": act_review, "search": act_search, "status": act_status, "apps": act_apps,
           "settings": act_settings, "companies": act_companies, "dashboard": act_dashboard, "files": act_files,
           "browse": act_browse}


# ---------------------------------------------------------------- other commands

async def cmd_excel(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    from ..reports.excel_export import export
    await send_file(update, await asyncio.to_thread(export), "📊 Your job tracker")


async def cmd_stats(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    from ..reports.weekly import stats_text
    await say(update, await asyncio.to_thread(stats_text))


async def cmd_addcompany(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not ctx.args:
        return await ask(update, ctx, "🏢 Send the <b>company name</b> or its <b>careers page link</b>.",
                         "e.g. Siemens Healthineers  or  https://company.com/careers", {"type": "addco"})
    await _add_company(update, " ".join(ctx.args))


async def _add_company(update: Update, text: str) -> None:
    from ..companies import add_by_name, add_from_url
    text = text.strip()
    if URL_RX.match(text):
        await say(update, "🔎 Checking that careers page for a job system I can read…")
        c = await add_from_url(text)
        if c:
            return await say(update, f"✅ Added <b>{e(c.name)}</b> — searched directly ({e(c.ats_type)}, {c.last_jobs_found} open jobs).",
                             [[ui.button("🏢 Companies", "menu:companies")]])
        return await say(update, "I couldn't find a readable job feed on that page. Send the company <b>name</b> instead and "
                         "I'll record it; its jobs will still reach you through LinkedIn, Indeed and Arbeitsagentur.")
    await say(update, f"🔎 Looking for <b>{e(text)}</b>'s job portal (Personio, Greenhouse, Workday, …) — about a minute.")
    c, direct = await add_by_name(text)
    await say(update, (f"✅ Added <b>{e(c.name)}</b> — searched directly via {e(c.ats_type)} ({c.last_jobs_found} open jobs)." if direct else
                       f"✅ Added <b>{e(c.name)}</b>. I couldn't find its job portal, so its jobs come through job boards. "
                       "If you know its careers page, send me the link to search it directly."),
              [[ui.button("🏢 Companies", "menu:companies")]])


async def cmd_mute(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(ctx.args)
    if not name:
        return await ask(update, ctx, "🔇 Which company should I never show again?", "Company name", {"type": "mute"})
    await _mute(update, name)


async def _mute(update: Update, name: str) -> None:
    from ..companies import upsert
    c = upsert(name, None, discovered_from="telegram")
    with db.session() as s:
        row = s.get(Company, c.id)
        row.blacklisted = True
        s.add(row); s.commit()
    await say(update, f"🔇 Muted <b>{e(name)}</b>. Its jobs won't appear again.")


async def cmd_ask(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    items = await asyncio.to_thread(ui.review_items)
    with db.session() as s:
        applied = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                         .where(Application.status.in_(ui.SUBMITTED + ui.CONFIRMED))).all()
    choices = [(a, j) for a, j, _ in items] + list(applied)
    if not choices:
        return await say(update, "There's no job to ask about yet. Open 📋 Review after a search.")
    await say(update, "💬 Which job is the question for?",
              [[ui.button(f"{j.company_name[:18]} — {j.title[:22]}", f"qa:{a.id}")] for a, j in choices[:10]])


async def cmd_checkmail(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    from ..tracking import gmail_poll
    await say(update, "📬 Checking your inbox for replies and confirmation emails…")
    res = await asyncio.to_thread(gmail_poll.poll)
    if res.get("skipped"):
        return await say(update, "Gmail isn't connected yet (app → Setup → Connect Gmail).")
    await say(update, f"📬 Checked {res['checked']} new email(s); {res['matched']} matched your applications."
              + ("" if res["matched"] else " Confirmations can take a few minutes — try again later, or I'll check automatically every 3 hours."))


async def cmd_prepareall(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """Background queue: every approved company form is filled and stepped through on the Mac."""
    import subprocess
    import sys
    from ..apply import queue_runner
    ids = await asyncio.to_thread(queue_runner.eligible)
    if not ids:
        return await say(update, "🤖 Nothing to prepare: no approved company-form applications waiting "
                                 "(job-board and email applications aren't automated).")
    logf = config.SHARED_DATA_DIR / "logs" / "queue.log"
    logf.parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([sys.executable, "-m", "jobagent.apply.queue_runner", "--max", "2"], cwd=str(config.ROOT),
                     stdout=open(logf, "a"), stderr=subprocess.STDOUT, start_new_session=True)


async def cmd_phonefill(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """Link to the one-time setup of the phone bookmark that fills forms in the phone's own browser."""
    from ..remote import url
    link = url()
    if not link:
        return await say(update, "This needs phone access to your Mac first (Tailscale): app → Setup → Phone access.")
    await say(update, "📲 <b>Fill forms in your phone's own browser</b>\n"
                      "Open the link in <b>Chrome</b> (⋮ → Open in Chrome), copy the code, save it as a bookmark called "
                      "<code>Fill</code>. Then on any application form type <code>Fill</code> in the address bar and tap it.\n"
                      f"{link}/fill/install",
              [[{"text": "📲 Set up the Fill bookmark", "url": f"{link}/fill/install"}]])


async def cmd_pause(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    orchestrator.set_paused(True)
    await say(update, "⏸ Scheduled searches paused. 🔎 Search now still works.")


async def cmd_resume(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    orchestrator.set_paused(False)
    await say(update, "▶️ Scheduled searches resumed (07:00 and 13:00).")


async def cmd_answer(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    from ..apply import answers
    raw = " ".join(ctx.args)
    if "=" in raw:
        q, a = (x.strip() for x in raw.split("=", 1))
        answers.save_custom_answer(q, a)
        return await say(update, f"💾 Saved: <b>{e(q)}</b> → {e(a)}")
    await act_answers(update, ctx)


# ---------------------------------------------------------------- try a job from a pasted link / text

async def _try_job(update: Update, *, url: str | None = None, text: str | None = None, title: str | None = None,
                   company: str | None = None) -> None:
    from ..single import TryResult, try_job
    res = TryResult()
    msg = await update.effective_message.reply_html("🧪 <b>Trying this job…</b>")
    t = threading.Thread(target=try_job, kwargs=dict(url=url, text=text, title=title, company=company, res=res), daemon=True)
    t.start()
    shown = ""
    while t.is_alive():
        await asyncio.sleep(4)
        body = "🧪 <b>Trying this job…</b>\n" + "\n".join(f"• {e(s)[:300]}" for s in res.steps[-6:]) + "\n⏳ working…"
        if body != shown:
            try:
                await msg.edit_text(body, parse_mode="HTML")
                shown = body
            except BadRequest:
                pass
    final = "🧪 <b>Done</b>\n" + "\n".join(f"• {e(s)[:300]}" for s in res.steps[-6:])
    if res.error:
        final += f"\n❌ {e(res.error)}"
    await msg.edit_text(final[:4090], parse_mode="HTML")
    if res.application_id:
        items = await asyncio.to_thread(ui.review_items)
        text_, rows = ui.review_card(ui.index_of(res.application_id, items), items)
        await say(update, text_, rows)


async def _role_answer(update: Update, ctx: ContextTypes.DEFAULT_TYPE, app_id: int, question: str, style: str | None = None) -> None:
    from ..assistant import answer
    prev = (ctx.user_data.get("qa") or {}).get("answer") if style else None
    note = await update.effective_message.reply_html("✍️ Writing an answer from the job ad and your CV…")
    try:
        res = await asyncio.to_thread(answer, app_id, question, style=style, previous=prev)
    except Exception as exc:
        return await note.edit_text(f"❌ Couldn't write an answer: {e(str(exc))[:200]}", parse_mode="HTML")
    ctx.user_data["qa"] = {"id": app_id, "question": question, "answer": res.answer}
    await note.edit_text(f"💬 <b>{e(question[:200])}</b>\n\n<code>{e(res.answer)}</code>"
                         + (f"\n\n⚠️ Add yourself: {e(res.needs_user_input)}" if res.needs_user_input else "")
                         + "\n\nTap the grey text to copy it.", parse_mode="HTML", reply_markup=_kb(ui.answer_controls(app_id)))


async def _after_answer(update: Update, result: dict) -> None:
    """Tell the user exactly what happened after they answered a form question."""
    q = e(result["question"][:120])
    if result["remaining"]:
        return await say(update, f"✅ Saved your answer to “{q}”.\n⏳ {result['remaining']} more question(s) above, then I'll re-fill the form.")
    still = result.get("still_unknown") or []
    if still:
        return await say(update, f"✅ Saved. I re-filled the form, but it still needs: {e('; '.join(still))} — I've asked above.")
    await say(update, "✅ All questions answered — I re-filled the form with your answers. The new screenshot is above; "
              "nothing is sent until you tap 🚀 Submit.")
    items = await asyncio.to_thread(ui.review_items)
    text, rows = ui.review_card(ui.index_of(result["app_id"], items), items)
    await say(update, text, rows)


# ---------------------------------------------------------------- buttons

async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    from ..apply import dispatch, pack
    q = update.callback_query
    data = q.data or ""
    action, _, arg = data.partition(":")
    app_id = int(arg) if arg.isdigit() else None
    try:
        await q.answer()
        if action == "noop":
            return
        if action == "menu":
            return await ACTIONS[arg](update, ctx)
        if action == "rv":
            text, rows = await asyncio.to_thread(ui.review_card, int(arg))
            return await show(update, text, rows)

        # ---- review actions (new + legacy callback names)
        if action in ("ap", "approve") and app_id:
            await show(update, "⏳ Working on it…")
            msg = await asyncio.to_thread(dispatch.approve, app_id)
            await say(update, e(msg) if "<" not in msg else msg)
            items = await asyncio.to_thread(ui.review_items)
            text, rows = ui.review_card(ui.index_of(app_id, items), items)
            return await say(update, text, rows)
        if action in ("sk", "skip") and app_id:
            a, j = _app(app_id)
            await asyncio.to_thread(dispatch.skip, app_id)
            await say(update, f"⏭ Skipped <b>{e(j.title)}</b> at {e(j.company_name)}.", [[ui.button("↩️ Undo", f"uk:{app_id}")]])
            text, rows = await asyncio.to_thread(ui.review_card, 0)
            return await show(update, text, rows)
        if action == "uk" and app_id:
            with db.session() as s:
                a = s.get(Application, app_id); j = s.get(Job, a.job_id)
                a.status = j.status = "awaiting_approval" if a.tailored_cv_path else "qa_failed"
                s.add(a); s.add(j); s.commit()
            items = await asyncio.to_thread(ui.review_items)
            text, rows = ui.review_card(ui.index_of(app_id, items), items)
            return await show(update, "↩️ Restored.\n\n" + text, rows)
        if action in ("sb", "submit") and app_id:
            a, j = _app(app_id)
            consents = ((a.quality_report or {}).get("prefill") or {}).get("consents") or []
            text = (f"🚀 <b>Submit your application to {e(j.company_name)}?</b>\n{e(j.title)}\n\n"
                    + (f"This will also tick:\n" + "\n".join(f"☑️ {e(c)}" for c in consents) + "\n\n" if consents else "")
                    + "This sends it for real.")
            return await show(update, text, [[ui.button("✅ Yes, submit", f"sbok:{app_id}"), ui.button("Cancel", f"rv:{ui.index_of(app_id)}")]])
        if action == "sbok" and app_id:
            await show(update, "🚀 Submitting… (about a minute)")
            msg = await asyncio.to_thread(dispatch.submit, app_id, True)
            return await say(update, e(msg), [[ui.button("📋 Back to review", "menu:review")]])
        if action in ("ma", "applied", "mas") and app_id:
            await show(update, "📬 Checking your inbox for their confirmation…")
            r = await asyncio.to_thread(dispatch.confirm_submitted, app_id, action == "mas")
            if r["state"] == "needs_confirm":
                return await say(update, e(r["message"]), [[ui.button("✅ Yes, I'm sure", f"mas:{app_id}"),
                                                             ui.button("❌ Not yet", "menu:review")]])
            await say(update, e(r["message"]))
            text, rows = await asyncio.to_thread(ui.review_card, 0)
            return await show(update, text, rows)
        if action in ("pk", "packit") and app_id:
            a, j = _app(app_id)
            if a.channel == "form" or action == "packit":
                return await say(update, e(await asyncio.to_thread(dispatch.to_pack, app_id)))
            return await asyncio.to_thread(pack.send_pack, a, j, "submit it on the company's site")
        if action in ("rt", "retry") and app_id:
            from ..tailor import retailor
            await show(update, "🔁 Re-tailoring in Resume Matcher… (about 5 minutes)")
            await asyncio.to_thread(retailor, app_id)
            items = await asyncio.to_thread(ui.review_items)
            text, rows = ui.review_card(ui.index_of(app_id, items), items)
            return await say(update, text, rows)
        if action in ("mk", "mko", "mkg"):   # remake the CV + letter: language / style / stretch
            from ..tailor import options_of, remake
            aid, _, rest = arg.partition(":")
            aid = int(aid)
            cur = ctx.user_data.get("mk") if (ctx.user_data.get("mk") or {}).get("id") == aid else None
            if cur is None:
                a, _ = _app(aid)
                cur = {"id": aid, **options_of(a)}
            if action == "mko":
                g, _, v = rest.partition(":")
                cur[g] = v
            ctx.user_data["mk"] = cur
            if action != "mkg":
                text, rows = ui.remake_screen(aid, cur)
                return await show(update, text, rows)
            ctx.user_data.pop("mk", None)
            await show(update, "✨ Making your CV and cover letter again in Resume Matcher… (about 5 minutes)")
            await asyncio.to_thread(remake, aid, {k: v for k, v in cur.items() if k != "id"})
            items = await asyncio.to_thread(ui.review_items)
            text, rows = ui.review_card(ui.index_of(aid, items), items)
            return await say(update, "✅ Ready.\n\n" + text, rows)
        if action in ("cv", "lt", "ss") and app_id:
            if action in ("cv", "lt"):
                from ..tailor import sync_from_resume_matcher
                await asyncio.to_thread(sync_from_resume_matcher, app_id)   # include your Resume Matcher edits
            a, j = _app(app_id)
            path = {"cv": a.tailored_cv_path, "lt": a.letter_path,
                    "ss": ((a.quality_report or {}).get("prefill") or {}).get("screenshot")}[action]
            return await send_file(update, path, f"{j.company_name} — {j.title}")
        if action in ("ed", "edit") and app_id:
            a, _ = _app(app_id)
            link = (a.quality_report or {}).get("dashboard")
            if link:
                __import__("jobagent.osutil", fromlist=["open_url"]).open_url(link)
            return await say(update, "✏️ Opened it in Resume Matcher on your Mac. Save there, then come back and approve." if link
                             else "No Resume Matcher link for this one.")
        if action in ("aa", "approve_all_a"):
            items = await asyncio.to_thread(ui.review_items)
            ids = [a.id for a, _, sc in items if a.status == "awaiting_approval" and sc and sc.tier == "A"]
            results = [await asyncio.to_thread(dispatch.approve, i) for i in ids]
            return await say(update, f"Approved {len(ids)} A-tier application(s).\n" + "\n".join(e(r) for r in results))
        if action == "noq" and app_id:
            return await say(update, e(await asyncio.to_thread(dispatch.drop_question, app_id)))

        # ---- talk to a form window that's open on the Mac
        if action in ("lf", "lo", "lc", "ls"):
            from ..apply import live
            aid, _, idx = arg.partition(":")
            aid = int(aid)
            if not live.is_open(aid):
                return await say(update, "That form window on your Mac is closed. Open it again from the application.",
                                 [[ui.button("🖥 Open on Mac", f"of:{aid}"), ui.button("📲 Finish from phone", f"op:{aid}")]])
            if action == "ls":
                live.post(aid, {"do": "shot"})
                return await say(update, "📸 Taking a new picture…")
            if action == "lc":
                return await ask(update, ctx, "➡️ Which button should I click? Type its text as you see it, e.g. "
                                 "<i>Next</i>, <i>Continue</i>, <i>Reject all cookies</i>. (Never the final Submit.)",
                                 "e.g. Next", {"type": "live_click", "id": aid})
            if action == "lo":
                return await ask(update, ctx, "✏️ Which field? Type its name as shown on the form.",
                                 "e.g. Salary expectations", {"type": "live_label", "id": aid})
            label = live.missing_label(aid, int(idx or 0))
            if not label:
                return await say(update, "That field list is out of date — tap 📸 New picture.")
            return await ask(update, ctx, f"✏️ <b>{e(label)}</b>\nType your answer — or send <b>draft</b> and I'll write "
                             "one from your CV for this job.", "your answer, or: draft", {"type": "live_fill", "id": aid, "label": label})

        # ---- form access, role assistant, drafted answers
        if action in ("of", "op") and app_id:
            return await say(update, e(await asyncio.to_thread(dispatch.open_form_on_mac, app_id, action == "op")))
        if action == "fa" and app_id:
            return await say(update, await asyncio.to_thread(dispatch.filled_answers_text, app_id))
        if action == "qa" and app_id:
            a, j = _app(app_id)
            return await ask(update, ctx, f"💬 <b>{e(j.title)}</b> at {e(j.company_name)}\nPaste the question from the form "
                             "(or anything you want help answering):", "e.g. Why do you want to work with us?", {"type": "roleq", "id": app_id})
        if action == "qs":
            qa = ctx.user_data.get("qa")
            if not qa:
                return await say(update, "That answer has expired — tap 💬 Ask again.")
            return await _role_answer(update, ctx, qa["id"], qa["question"], style=arg)
        if action == "qu":
            qa = ctx.user_data.get("qa")
            if not qa:
                return await say(update, "That answer has expired — tap 💬 Ask again.")
            from ..assistant import save_form_answer
            await asyncio.to_thread(save_form_answer, qa["id"], qa["question"], qa["answer"])
            a, j = _app(qa["id"])
            if a.status == "approved" and a.channel == "form":
                await say(update, "💾 Saved for this job. ⏳ Re-filling the form with it…")
                await asyncio.to_thread(dispatch.refill, a.id)
                return await say(update, "✅ Form updated — see the new screenshot above.")
            return await say(update, "💾 Saved for this job — I'll use it when I fill its application form.")
        if action == "ua":
            await show(update, "💾 Using that answer. ⏳ Re-filling the form…")
            res = await asyncio.to_thread(dispatch.use_draft, arg)
            return await (_after_answer(update, res) if res else say(update, "That question was already answered."))
        if action == "ur":
            await q.edit_message_reply_markup(None)
            draft = await asyncio.to_thread(dispatch.redraft, arg)
            if not draft:
                return await say(update, "That question was already answered.")
            return await say(update, f"🤖 <b>Another version:</b>\n<code>{e(draft)}</code>",
                             [[ui.button("✅ Use it", f"ua:{arg}"), ui.button("🔁 Another version", f"ur:{arg}")],
                              [ui.button("✏️ I'll write my own", f"uw:{arg}")]])
        if action == "uw":
            ctx.user_data["awaiting"] = {"type": "formq", "key": arg}
            return await update.effective_message.reply_html("✏️ Type your own answer:", reply_markup=ForceReply(input_field_placeholder="Your answer…"))
        if action == "aw":
            return await act_apps(update, ctx, waiting=True)
        if action == "cm":
            return await cmd_checkmail(update, ctx)

        # ---- dashboard
        if action == "db":
            if arg == "summary":
                from . import dashboard
                return await say(update, await asyncio.to_thread(dashboard.summary_text))
            return await _dashboard_shot(update, arg)

        # ---- check fields before submitting
        if action == "fxl" and app_id:
            a, _ = _app(app_id)
            rows = [r for r in (a.quality_report or {}).get("check") or [] if r["kind"] in ("text", "choice")]
            kb = [[ui.button(f"{r['index']}. {r['label'][:34]}", f"fx:{app_id}:{r['index']}")] for r in rows[:15]]
            return await show(update, "✏️ Which field do you want to change?", kb + [[ui.button("⬅️ Back to the check", f"ck:{app_id}")]])
        if action == "ck" and app_id:
            text, rows = await asyncio.to_thread(dispatch.check_message, app_id)
            return await show(update, text, rows)
        if action == "fx":
            aid, idx = (int(x) for x in arg.split(":"))
            a, _ = _app(aid)
            row = next(r for r in (a.quality_report or {}).get("check") or [] if r["index"] == idx)
            kb = [[ui.button(f"✅ Use: {row['fix'][:40]}", f"fxs:{aid}:{idx}")]] if row.get("fix") else None
            ctx.user_data["awaiting"] = {"type": "fixfield", "id": aid, "index": idx}
            text = (f"✏️ <b>{e(row['label'])}</b>\nNow: {e(str(row['value']) or '—')}"
                    + (f"\n↳ {e(row['problem'])}" if row.get("problem") else "")
                    + "\n\nType the correct value" + (" — or use the suggestion:" if kb else ":"))
            if kb:
                return await say(update, text, kb)
            return await update.effective_message.reply_html(text, reply_markup=ForceReply(input_field_placeholder=row["label"][:60]))
        if action == "fxs":
            aid, idx = (int(x) for x in arg.split(":"))
            a, _ = _app(aid)
            row = next(r for r in (a.quality_report or {}).get("check") or [] if r["index"] == idx)
            ctx.user_data.pop("awaiting", None)
            await show(update, f"💾 Using “{e(row['fix'][:80])}”. ⏳ Re-filling and re-checking the form…")
            await asyncio.to_thread(dispatch.fix_field, aid, idx, row["fix"])
            return
        if action == "fxa" and app_id:
            await show(update, "🤖 Fixing the flagged fields from the job ad and your CV… ⏳ then re-filling and re-checking.")
            changes = await asyncio.to_thread(dispatch.agent_fix, app_id)
            return await say(update, "🤖 <b>Agent changes</b>\n" + ("\n".join(f"• {e(c)}" for c in changes) or "Nothing to change.")
                             + "\n\nThe updated check is above.")

        # ---- search role picker
        if action == "sr":
            from ..master_select import FAMILIES
            from ..settings_store import get_search_roles
            parts = arg.split(":")
            kind = parts[0]
            cur = list(ctx.user_data.get("search_roles") or get_search_roles())
            if kind == "t":
                role, scope = parts[1], (parts[2] if len(parts) > 2 else "all")
                if role in cur:
                    if len(cur) > 1:
                        cur.remove(role)
                    else:
                        await q.answer("Keep at least one job area selected")
                elif role in FAMILIES:
                    cur = [r for r in FAMILIES if r in (*cur, role)]
                ctx.user_data["search_roles"] = cur
                text, rows = ui.search_roles_screen(cur, scope)
                return await show(update, text, rows)
            if kind == "p":
                preset, scope = parts[1], (parts[2] if len(parts) > 2 else "all")
                cur = list(FAMILIES) if preset == "all" else ["analyst"]
                ctx.user_data["search_roles"] = cur
                return await _launch_search(update, scope, cur)
            if kind == "go":
                scope = parts[1] if len(parts) > 1 else "all"
                return await _launch_search(update, scope, cur)

        # ---- browse jobs
        if action == "bj":
            key, val = arg.split(":", 1)
            st = {**ui.BROWSE_DEFAULT, **(ctx.user_data.get("browse") or {})}
            if key == "h":
                st.update(hours=int(val), page=0)
            elif key == "f":
                st.update(family=val, page=0)
            elif key == "s":
                st.update(sort=val, page=0)
            elif key == "w":
                st.update(show=val, page=0)
            elif key == "o":
                st.update(origin=val, page=0)
            elif key == "g":
                st.update(group=not st["group"], page=0)
            elif key == "p":
                st["page"] = int(val)
            ctx.user_data["browse"] = st
            return await act_browse(update, ctx)
        if action == "bjp":
            from ..tailor import prepare_job
            await q.answer("Preparing — about 3–5 minutes")
            await say(update, "🧪 Preparing a tailored CV and cover letter for that job in Resume Matcher… (about 3–5 minutes)")
            app_id_new = await asyncio.to_thread(prepare_job, int(arg))
            if not app_id_new:
                return await say(update, "That job is already prepared or no longer available.")
            items = await asyncio.to_thread(ui.review_items)
            text, rows = ui.review_card(ui.index_of(app_id_new, items), items)
            return await say(update, "✅ Ready.\n\n" + text, rows)

        # ---- prepare more applications
        if action == "pm":
            from ..tailor import prepare_more
            n = int(arg or 5)
            await show(update, f"➕ Preparing CVs and cover letters for the next {n} best matches… "
                       "(about 3 minutes each, 2 at a time — I'll show them in Review when ready)")
            done = await asyncio.to_thread(prepare_more, n)
            items = await asyncio.to_thread(ui.review_items)
            text, rows = ui.review_card(0, items)
            return await say(update, f"✅ Prepared {done} more.\n\n" + text, rows)

        # ---- documents & files
        if action == "docs":
            return await act_documents(update, ctx)
        if action == "dt":
            from ..documents import TYPES, add
            nd = ctx.user_data.pop("newdoc", None)
            if arg == "cancel" or not nd:
                return await show(update, "OK, not saved.")
            try:
                doc = await asyncio.to_thread(add, nd["path"], arg, Path(nd["name"]).stem.replace("_", " "))
            except Exception as exc:
                return await show(update, f"⚠️ {e(str(exc))}")
            return await show(update, f"✅ Saved as {TYPES[doc.type]}: <b>{e(doc.label)}</b>\nIt will be attached to your applications.",
                              [[ui.button("✏️ Rename", f"dn:{doc.id}"), ui.button("📎 My documents", "docs:menu")]])
        if action == "dg":
            from ..documents import get
            d = get(arg)
            return await (send_file(update, str(d.path), d.label) if d else say(update, "That document is gone."))
        if action == "dn":
            return await ask(update, ctx, "✏️ Send the new name for this document:", "e.g. Amazon reference letter", {"type": "docname", "id": arg})
        if action == "dd":
            from ..documents import get
            d = get(arg)
            return await show(update, f"🗑 Delete <b>{e(d.label if d else '?')}</b> from your documents?",
                              [[ui.button("Yes, delete it", f"ddok:{arg}"), ui.button("Keep it", "docs:menu")]])
        if action == "ddok":
            from ..documents import remove
            await asyncio.to_thread(remove, arg)
            await q.answer("Deleted")
            return await act_documents(update, ctx)
        if action == "fl" and app_id:
            return await _send_app_files(update, app_id)
        if action == "cj":
            found = ctx.user_data.get("cjobs") or []
            i = int(arg)
            if i >= len(found):
                return await say(update, "That list has expired — search the company again.")
            return await _try_job(update, url=found[i]["url"])

        # ---- companies
        if action == "co" and arg == "jobs":
            return await ask(update, ctx, "🔎 Which company? Type its name.", "e.g. Zalando", {"type": "cjobs"})
        if action == "cg":
            key, page = arg.rsplit(":", 1)
            text, rows = await asyncio.to_thread(ui.company_group, key, int(page))
            return await show(update, text, rows)
        if action == "co" and arg == "add":
            return await ask(update, ctx, "🏢 Send the <b>company name</b> or its <b>careers page link</b>.",
                             "e.g. Siemens Healthineers  or  https://company.com/careers", {"type": "addco"})
        if action == "co" and arg == "mute":
            return await ask(update, ctx, "🔇 Which company should I never show again?", "Company name", {"type": "mute"})

        # ---- settings (one screen per setting, with an explanation and preset choices)
        if action == "sx":
            text, rows = ui.setting_screen(arg)
            return await show(update, text, rows)
        if action == "sv":
            key, value = arg.rsplit(":", 1)
            from ..settings_store import INT_KEYS, SETTING_INFO, SettingsError, update_settings
            try:
                parsed_val = int(value) if key in INT_KEYS else value
                update_settings({key: parsed_val})
                shown = SETTING_INFO[key].get("labels", {}).get(parsed_val, str(parsed_val))
                await q.answer(f"Saved: {SETTING_INFO[key]['title'].split(' ', 1)[1]} = {shown}")
            except SettingsError as exc:
                await q.answer(str(exc), show_alert=True)
                text, rows = ui.setting_screen(key)
                return await show(update, text, rows)
            return await act_settings(update, ctx)
        if action == "st":
            key, delta = arg.rsplit(":", 1)
            from ..settings_store import SettingsError, get_settings, update_settings
            try:
                update_settings({key: int(get_settings()[key] or 0) + int(delta)})
            except SettingsError as exc:
                await q.answer(str(exc), show_alert=True)
            return await act_settings(update, ctx)
        if action == "gl":
            from ..settings_store import get_settings, update_settings
            if arg != "menu":
                update_settings({"german_level": arg})
                return await act_settings(update, ctx)
            text, rows = ui.german_screen(get_settings()["german_level"])
            return await show(update, text, rows)
        if action == "pause":
            orchestrator.set_paused(not orchestrator.is_paused())
            return await act_settings(update, ctx)
        if action == "ask" and arg == "cities":
            return await ask(update, ctx, "🏙 Which cities? Send them separated by commas, or <b>all</b> for all of Germany.",
                             "Berlin, Munich, Hamburg", {"type": "cities"})
        if action == "ans":
            return await act_answers(update, ctx)
        if action == "ae":
            from ..settings_store import ANSWER_FIELDS
            label, kind = next((lb, k) for key, lb, k in ANSWER_FIELDS if key == arg)
            rows = ui.answer_choice_buttons(arg, kind)
            help_ = ui.answer_help(arg)
            if rows:
                return await show(update, f"<b>{label}</b>" + (f"\nℹ️ {e(help_)}" if help_ else "") + "\n\nChoose one:", rows)
            return await ask(update, ctx, f"<b>{label}</b>" + (f"\nℹ️ {e(help_)}" if help_ else "") + "\n\nType the new value:",
                             label.split(" ", 1)[1], {"type": "answer", "key": arg})
        if action == "av":
            key, value = arg.rsplit(":", 1)
            from ..settings_store import set_answer
            await asyncio.to_thread(set_answer, key, True if value == "yes" else False if value == "no" else value)
            await q.answer("💾 Saved")
            return await act_answers(update, ctx)

        # ---- applications
        if action == "ad" and app_id:
            a, j = _app(app_id)
            with db.session() as s:
                evs = s.exec(select(Event).where(Event.application_id == app_id).order_by(Event.at)).all()
            text = (f"🗂 <b>{e(j.title)}</b>\n🏢 {e(j.company_name)} · <b>{ui.status_text(a.status)}</b>"
                    + (f" · applied {a.applied_at:%d.%m.%Y}" if a.applied_at else "")
                    + ("\n" + "\n".join(f"• {ev.at:%d.%m} {e(ev.type)} — {e(ev.summary or '')}" for ev in evs[-5:]) if evs else "")
                    + (f"\n📝 {e(a.notes_user)}" if a.notes_user else "")
                    + ("\n\n📤 Not confirmed yet. If you haven't sent it, finish it below — or tap 🔄 once you have."
                       if a.status in ui.SUBMITTED + ("approved",) else "")
                    + "\n\nGot news by phone or another channel? Update it:")
            finish = dispatch.form_buttons(a, j) if a.status in ui.SUBMITTED + ("approved",) else []
            return await show(update, text, finish + [
                [ui.button("🎉 Interview", f"as:{app_id}:interview"), ui.button("📭 Rejected", f"as:{app_id}:rejected")],
                [ui.button("🏆 Offer", f"as:{app_id}:offer"), ui.button("📝 Add note", f"an:{app_id}")],
                [ui.button("🧠 Interview prep pack", f"prep:{app_id}"), ui.button("🔄 Check email now", "cm")],
                [ui.button("⬅️ All applications", "menu:apps")]])
        if action == "as":
            aid, status = arg.split(":")
            with db.session() as s:
                a = s.get(Application, int(aid)); j = s.get(Job, a.job_id)
                a.status = j.status = status
                a.follow_up_due = None
                s.add(Event(application_id=a.id, type=status if status != "rejected" else "rejection", summary="updated in Telegram"))
                s.add(a); s.add(j); s.commit()
            extra = [[ui.button("🧠 Get a prep pack", f"prep:{aid}")]] if status == "interview" else None
            return await show(update, f"✅ Marked <b>{e(j.company_name)}</b> as {status}." + (" Good luck! 🍀" if status == "interview" else ""), extra)
        if action == "an" and app_id:
            return await ask(update, ctx, "📝 Send your note for this application:", "e.g. called HR on Monday", {"type": "note", "id": app_id})
        if action == "prep" and app_id:
            from ..tracking.interview_prep import build as build_prep
            await say(update, "🧠 Building your interview prep pack… (about a minute)")
            await asyncio.to_thread(build_prep, app_id)
            return
        if action == "cal" and app_id:
            from ..tracking import gmail_client
            a, j = _app(app_id)
            start = datetime.fromisoformat((a.quality_report or {})["interview_at"])
            await asyncio.to_thread(gmail_client.create_event, f"Interview: {j.company_name} — {j.title}",
                                    start.isoformat(), (start + timedelta(hours=1)).isoformat(), j.apply_url or j.url)
            return await say(update, f"📅 Added to your calendar: {start:%a %d.%m %H:%M}")
        if action == "followup" and app_id:
            from ..tracking.followups import send_followup
            return await say(update, e(await asyncio.to_thread(send_followup, app_id)))

        # ---- pasted link
        if action == "try":
            link = ctx.user_data.pop("link", None)
            if arg == "go" and link:
                return await _try_job(update, url=link)
            if arg == "co" and link:
                return await _add_company(update, link)
            return await show(update, "OK, ignored.")
        if action == "paste":
            if arg == "go":
                return await ask(update, ctx, "What's the <b>job title</b>?", "e.g. Data Analyst (m/w/d)", {"type": "paste_title"})
            ctx.user_data.pop("pasted", None)
            return await show(update, "OK, ignored.")
        await say(update, "That button has expired. Open 📋 Review for the latest.")
    except Exception as exc:
        log.exception("button %s failed", data)
        await say(update, f"❌ Something went wrong: {e(type(exc).__name__)}: {e(str(exc))[:300]}")


# ---------------------------------------------------------------- free text

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    from ..apply import dispatch
    m = update.effective_message
    text = (m.text or "").strip()
    if text in ui.MENU_ACTIONS:
        ctx.user_data.pop("awaiting", None)
        return await ACTIONS[ui.MENU_ACTIONS[text]](update, ctx)

    if m.reply_to_message:  # answer to a form question?
        key_known = any(v.get("message_id") == m.reply_to_message.message_id for v in dispatch._pending().values())
        if key_known:
            await say(update, "💾 Got it — saving your answer…")
            res = await asyncio.to_thread(dispatch.answer_pending, m.reply_to_message.message_id, text)
            return await (_after_answer(update, res) if res else say(update, "That question was already answered."))

    awaiting = ctx.user_data.pop("awaiting", None)
    if awaiting:
        kind = awaiting["type"]
        try:
            if kind == "answer":
                from ..settings_store import set_answer
                await asyncio.to_thread(set_answer, awaiting["key"], text)
                await say(update, "💾 Saved.")
                return await act_answers(update, ctx)
            if kind == "cities":
                from ..settings_store import update_settings
                cities = [] if text.lower() in ("all", "alle", "-") else [c.strip() for c in text.split(",") if c.strip()]
                update_settings({"cities": cities})
                await say(update, f"🏙 Cities set to: <b>{e(', '.join(cities) or 'all of Germany')}</b>")
                return await act_settings(update, ctx)
            if kind == "note":
                with db.session() as s:
                    a = s.get(Application, awaiting["id"])
                    a.notes_user = text
                    s.add(a); s.commit()
                return await say(update, "📝 Note saved.")
            if kind == "addco":
                return await _add_company(update, text)
            if kind == "fixfield":
                await say(update, f"💾 Saved. ⏳ Re-filling and re-checking the form…")
                await asyncio.to_thread(dispatch.fix_field, awaiting["id"], awaiting["index"], text)
                return
            if kind in ("live_fill", "live_label", "live_click"):
                return await _live_text(update, ctx, awaiting, text)
            if kind == "docname":
                from ..documents import relabel
                d = await asyncio.to_thread(relabel, awaiting["id"], text)
                return await say(update, f"✏️ Renamed to <b>{e(d.label)}</b>.", [[ui.button("📎 My documents", "docs:menu")]])
            if kind == "cjobs":
                from ..companies import jobs_at
                await say(update, f"🔎 Looking at <b>{e(text)}</b>'s current jobs…")
                comp, found, source = await jobs_at(text)
                if not found:
                    return await say(update, f"No current jobs matching your roles at <b>{e(comp.name)}</b>"
                                     + (f" (checked {e(source)})." if source else "."))
                ctx.user_data["cjobs"] = [{"url": j.url, "title": j.title} for j in found[:10]]
                lines = [f"🔎 <b>{e(comp.name)}</b> — {len(found)} matching job(s) via {e(source)}", ""]
                for i, j in enumerate(found[:10], 1):
                    lines.append(f"{i}. <b>{e(j.title)}</b> · {e((j.location or '')[:40])}"
                                 + (f" · {j.posted_at:%d.%m}" if j.posted_at else ""))
                lines.append("\nTap a number to score and tailor that job.")
                kb = [[ui.button(f"🧪 {i}", f"cj:{i - 1}") for i in range(r, min(r + 5, len(found[:10])) + 1)]
                      for r in range(1, len(found[:10]) + 1, 5)]
                return await say(update, "\n".join(lines), kb)
            if kind == "roleq":
                return await _role_answer(update, ctx, awaiting["id"], text)
            if kind == "formq":
                await say(update, "💾 Got it — saving your answer…")
                res = await asyncio.to_thread(dispatch._resolve, awaiting["key"], text)
                return await (_after_answer(update, res) if res else say(update, "That question was already answered."))
            if kind == "mute":
                return await _mute(update, text)
            if kind == "paste_title":
                ctx.user_data["pasted_title"] = text
                return await ask(update, ctx, "And the <b>company</b>?", "e.g. ACME GmbH", {"type": "paste_company"})
            if kind == "paste_company":
                return await _try_job(update, text=ctx.user_data.pop("pasted", ""), title=ctx.user_data.pop("pasted_title", ""),
                                      company=text)
        except Exception as exc:
            ctx.user_data["awaiting"] = awaiting  # let them try again
            return await say(update, f"⚠️ {e(str(exc))[:300]} — please send it again.")

    if (link := URL_RX.search(text)):
        ctx.user_data["link"] = link.group(0)
        return await say(update, "🔗 What should I do with this link?",
                         [[ui.button("🧪 Try this job", "try:go"), ui.button("🏢 Add company", "try:co")],
                          [ui.button("Cancel", "try:no")]])
    if len(text) > 400:
        ctx.user_data["pasted"] = text
        return await say(update, "📄 Looks like a job description. Score and tailor it?",
                         [[ui.button("🧪 Yes, try it", "paste:go"), ui.button("Cancel", "paste:no")]])
    await say(update, "Tap a button below, paste a job link, or send /help.", menu=True)


async def _live_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE, awaiting: dict, text: str) -> None:
    """Replies for a form window open on the Mac: field answers (typed or drafted) and buttons to click."""
    from ..apply import live
    from .. import assistant
    aid, kind = awaiting["id"], awaiting["type"]
    if not live.is_open(aid):
        return await say(update, "That form window on your Mac is closed — open it again from the application.")
    if kind == "live_click":
        live.post(aid, {"do": "click", "text": text})
        return await say(update, f"➡️ Clicking “{e(text[:40])}”…")
    if kind == "live_label":
        return await ask(update, ctx, f"✏️ <b>{e(text)}</b>\nType your answer — or send <b>draft</b>.",
                         "your answer, or: draft", {"type": "live_fill", "id": aid, "label": text})
    label = awaiting["label"]
    value = text
    if text.strip().lower() in ("draft", "agent", "ai"):
        await say(update, "✍️ Writing an answer from your CV for this job…")
        out = await asyncio.to_thread(assistant.answer, aid, label)
        value = out.answer
        await say(update, f"✍️ <b>Draft for “{e(label[:60])}”</b>\n\n{e(value)}"
                  + (f"\n\n⚠️ Needs your input: {e(out.needs_user_input)}" if out.needs_user_input else ""))
    await asyncio.to_thread(assistant.save_form_answer, aid, label, value)  # reused next time this form is filled
    live.post(aid, {"do": "fill", "label": label, "value": value})
    await say(update, f"⌨️ Typing it into <b>{e(label[:60])}</b> on your Mac…")


# ---------------------------------------------------------------- setup

def build(token: str, chat_id: int) -> TgApp:
    async def _post_init(app: TgApp) -> None:
        await app.bot.set_my_commands([BotCommand(c, d) for c, d in ui.BOT_COMMANDS])
        from ..remote import url
        link = url()
        try:  # the "menu" button left of the text box opens the app inside Telegram (this chat only)
            await app.bot.set_chat_menu_button(chat_id=chat_id, menu_button=MenuButtonWebApp("🌐 App", WebAppInfo(link))
                                               if link else MenuButtonCommands())
        except Exception:
            logging.getLogger(__name__).warning("couldn't set the chat menu button", exc_info=True)
        asyncio.get_running_loop().create_task(_stop_when_switched_off(app))

    async def _stop_when_switched_off(app: TgApp) -> None:
        while not notify.is_off():
            await asyncio.sleep(10)
        logging.getLogger(__name__).info("Telegram switched off in the app — bot going quiet")
        app.stop_running()

    from ..autoreload import watch
    watch("com.jobagent.bot")   # under launchd: restart by itself when the code is updated
    app = TgApp.builder().token(token).post_init(_post_init).build()
    only_me = filters.Chat(chat_id=chat_id)
    commands = [("start", act_help), ("help", act_help), ("review", act_review), ("today", act_review),
                ("refresh", act_search), ("search", act_search), ("status", act_status), ("apps", act_apps),
                ("settings", act_settings), ("answers", act_answers), ("answer", cmd_answer), ("excel", cmd_excel),
                ("stats", cmd_stats), ("addcompany", cmd_addcompany), ("mute", cmd_mute), ("pause", cmd_pause),
                ("companies", act_companies), ("ask", cmd_ask), ("dashboard", act_dashboard), ("app", act_app), ("checkmail", cmd_checkmail),
                ("files", act_files), ("documents", act_documents), ("jobs", act_browse),
                ("resume", cmd_resume), ("prepareall", cmd_prepareall), ("phonefill", cmd_phonefill)]
    for name, fn in commands:
        app.add_handler(CommandHandler(name, fn, filters=only_me))

    async def guarded_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        # Button presses aren't covered by the Chat filter: enforce the allowlist here too.
        if update.effective_chat and update.effective_chat.id == chat_id:
            await on_button(update, ctx)
    app.add_handler(CallbackQueryHandler(guarded_button, block=False))
    app.add_handler(MessageHandler(only_me & filters.TEXT & ~filters.COMMAND, on_text, block=False))
    app.add_handler(MessageHandler(only_me & (filters.Document.ALL | filters.PHOTO), on_file, block=False))
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore"):   # request URLs contain the bot key
        logging.getLogger(noisy).setLevel(logging.WARNING)
    import time
    if notify.is_off():                 # switched off in the app: wait quietly (launchd keeps this process alive)
        logging.getLogger(__name__).info("Telegram is switched off in the app — waiting until it's switched on")
        while notify.is_off():
            time.sleep(10)
    token, chat = secrets.require("telegram_bot_token"), int(secrets.require("telegram_chat_id"))
    app = build(token, chat)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


def bot_username(token: str) -> str:
    """Check a token with Telegram; returns the bot's @username."""
    import httpx
    me = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=20).json()
    if not me.get("ok"):
        raise RuntimeError("Telegram rejected this token — copy it again from @BotFather")
    return me["result"]["username"]


def new_pairing_code() -> str:
    import secrets as pysecrets
    return f"{pysecrets.randbelow(900000) + 100000}"


def wait_for_pairing(token: str, code: str, timeout_s: int = 300, should_stop=lambda: False) -> int | None:
    """Poll getUpdates until someone sends '/start <code>'; store that chat as the only allowed one."""
    import time

    import httpx
    offset, deadline = None, time.time() + timeout_s
    while time.time() < deadline and not should_stop():
        r = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates",
                      params={"timeout": 10, **({"offset": offset} if offset else {})}, timeout=20).json()
        if not r.get("ok"):
            raise RuntimeError(f"Telegram: {r.get('description')} — is the bot already running? Stop it while pairing.")
        for upd in r.get("result", []):
            offset = upd["update_id"] + 1
            msg = upd.get("message") or {}
            if (msg.get("text") or "").strip() == f"/start {code}":
                chat_id = msg["chat"]["id"]
                secrets.put("telegram_chat_id", str(chat_id))
                httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                           data={"chat_id": chat_id, "text": "✅ Paired. Only this chat can control your job agent."})
                httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", params={"offset": offset}, timeout=20)
                return chat_id
    return None


def setup_pairing(timeout_s: int = 300) -> int | None:
    """`jobagent telegram setup`: pair the bot with the user's chat using a one-time code."""
    token = secrets.require("telegram_bot_token")
    code = new_pairing_code()
    print(f"Open Telegram, find @{bot_username(token)}, and send:  /start {code}")
    return wait_for_pairing(token, code, timeout_s)
