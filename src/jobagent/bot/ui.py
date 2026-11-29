"""Telegram UI building blocks: menu keyboard, review cards, settings and answer screens.

Pure functions returning (text, inline_keyboard) so they're easy to test. All job/email text is
untrusted and escaped with html.escape before it goes into a parse_mode=HTML message.
"""
from __future__ import annotations

import html
from typing import Any

from sqlmodel import select

from .. import db
from ..models import Application, Job, Score

e = html.escape

# Bottom menu (ReplyKeyboard). Tapping a button sends its text; the bot maps it to an action.
MENU_ROWS = [["🔎 Search now", "📋 Review"], ["🔍 Browse jobs", "🗂 Applications"], ["📈 Dashboard", "🏢 Companies"],
             ["📁 Files", "⚙️ Settings", "❓ Help"]]
MENU_ACTIONS = {
    "🔎 Search now": "search", "📋 Review": "review", "📊 Status": "status", "🗂 Applications": "apps",
    "🏢 Companies": "companies", "📈 Dashboard": "dashboard", "📁 Files": "files", "⚙️ Settings": "settings", "❓ Help": "help",
    "📊 Status": "status", "🔍 Browse jobs": "browse",
}
CONFIRMED = ("received", "info_request", "interview", "offer", "rejected")
SUBMITTED = ("submitted", "applied", "ghosted")
STATUS_TEXT = {"submitted": "📤 submitted — waiting for confirmation email", "applied": "📤 submitted — waiting for confirmation email",
               "received": "✅ applied (confirmed by email)", "info_request": "📝 they asked for more information",
               "interview": "🎉 interview", "offer": "🏆 offer", "rejected": "📭 rejected", "ghosted": "👻 no reply after 30 days"}


def status_text(status: str) -> str:
    return STATUS_TEXT.get(status, status.replace("_", " "))
REVIEW_STATES = ("awaiting_approval", "approved", "qa_failed")
BOT_COMMANDS = [
    ("review", "Applications waiting for you"), ("jobs", "Browse jobs: newest, best fit, by company"),
    ("dashboard", "Your numbers + screenshots of the app"), ("app", "Open the full app (via Tailscale)"),
    ("refresh", "Search for new jobs now"),
    ("prepareall", "Fill all approved forms on the Mac; I ping you when one needs you"),
    ("phonefill", "Set up the Fill bookmark: fill forms in your phone's browser"),
    ("status", "Last search and health"), ("apps", "Applications confirmed by email"),
    ("settings", "Daily limit, scores, German level, pause"), ("answers", "Your answers for forms"),
    ("checkmail", "Check Gmail now for confirmations and replies"),
    ("files", "Generated CVs, letters and your documents"), ("documents", "Your certificates and references"),
    ("stats", "Totals and response rates"), ("excel", "Get the Excel tracker"),
    ("companies", "Companies by group; add new ones"), ("ask", "Answer a form question for a job"),
    ("addcompany", "Add a company by name or careers link"), ("mute", "Never show a company again"),
    ("help", "How to use the bot"),
]


def button(text: str, data: str | None = None, url: str | None = None, web_app: str | None = None) -> dict:
    if web_app:
        return {"text": text, "web_app": {"url": web_app}}  # Telegram API shape (WebAppInfo)
    return {"text": text, "url": url} if url else {"text": text, "callback_data": data}


def app_buttons() -> list[list[dict]]:
    """🌐 Open my app (inside Telegram) + in the phone's browser — only once remote access is set up."""
    from ..remote import url
    link = url()
    if not link:
        return []
    return [[button("🌐 Open my app", web_app=link), button("🧭 In browser", url=link)]]


def app_text() -> str:
    from ..remote import url
    link = url()
    if not link:
        return ("🌐 <b>Open my app from anywhere</b>\n\nNot set up yet. On the Mac: install Tailscale "
                "(and on your phone, same account), then run <code>uv run jobagent remote setup</code>.")
    return (f"🌐 <b>Your app</b> — {e(link)}\n\nWorks on devices signed in to <b>your</b> Tailscale "
            "account only (keep the Tailscale app connected on the phone). The Mac must be awake.")


# ---------------------------------------------------------------- review carousel

def review_items() -> list[tuple[Application, Job, Score | None]]:
    """Waiting applications: needs-OK first, then approved-but-not-submitted, then QA problems."""
    order = {"awaiting_approval": 0, "approved": 1, "qa_failed": 2}
    with db.session() as s:
        rows = s.exec(select(Application, Job, Score).join(Job, Job.id == Application.job_id)
                      .join(Score, Score.job_id == Job.id, isouter=True)
                      .where(Application.status.in_(REVIEW_STATES))).all()
    return sorted(rows, key=lambda r: (order[r[0].status], -(r[2].score if r[2] else 0)))


def _channel(app: Application, job: Job):
    from ..apply.routing import channel_for
    return channel_for(job.apply_url or job.url, job.description, job.source)


def _status_line(app: Application, job: Job) -> str:
    qr = app.quality_report or {}
    pre = qr.get("prefill") or {}
    if app.status == "awaiting_approval":
        ch = _channel(app, job)
        what = {"email": f"sends an email to {e(ch.detail)}", "form": "pre-fills the application form (you confirm before it's sent)",
                "pack": "gives you a pack to submit yourself"}[ch.kind]
        return f"🟡 <b>Needs your OK</b> — Approve {what}."
    if app.status == "approved" and app.channel == "form":
        blocked = (qr.get("last_submit") or {}).get("blocked")
        if blocked:
            return "🧩 <b>CAPTCHA</b> — tap 🖥 Open form on Mac, solve it and click Submit there. Its confirmation email marks it ✅ applied."
        if pre and not pre.get("unknown_required"):
            return "🟢 <b>Form pre-filled</b> — check the screenshot, then Submit."
        if pre.get("unknown_required"):
            return f"❓ <b>Waiting for your answer:</b> {e('; '.join(pre['unknown_required'][:3]))}"
        return "⏳ Pre-filling the form…"
    if app.status == "approved":
        return "📦 <b>Submit it yourself</b> using the link, then tap “I submitted it” — it becomes ✅ applied when their confirmation email arrives."
    return f"❌ <b>Tailoring problem:</b> {e('; '.join((qr.get('hard_fail') or ['unknown'])[:2]))[:300]}"


def review_card(idx: int, items=None) -> tuple[str, list[list[dict]]]:
    items = review_items() if items is None else items
    from ..scoring import ready_to_prepare
    with db.session() as s:
        more = ready_to_prepare(s)
    more_btn = [button(f"➕ Prepare 5 more ({more} ready)", "pm:5")] if more else []
    if not items:
        return ("🎉 <b>All caught up.</b>\nNothing is waiting for you."
                + (f"\n\n➕ {more} more good match(es) are ready to be prepared." if more else
                   " New applications appear here after each search."),
                [more_btn] if more_btn else [[button("🔎 Search now", "menu:search")]])
    idx %= len(items)
    app, job, sc = items[idx]
    qr = app.quality_report or {}
    from ..game import line as game_line
    lines = [f"<b>{idx + 1}/{len(items)}</b> · {_status_line(app, job)}", f"<i>{e(game_line())}</i>", "",
             f"<b>{e(job.title)}</b>", f"🏢 {e(job.company_name)} · 📍 {e(job.location or '—')}"]
    if sc:
        lines.append(f"⭐ <b>{sc.score}</b>/100 · tier {sc.tier} · {e(str(qr.get('base_cv', '?')))} CV · {e(str(qr.get('language', 'en')))}")
        lines.append(f"<i>{e(sc.reason.split('] ', 1)[-1])[:350]}</i>")
        if sc.missing_skills:
            lines.append(f"➖ Missing: {e(', '.join(sc.missing_skills[:4]))[:250]}")
        if sc.red_flags:
            lines.append(f"🚩 {e('; '.join(sc.red_flags[:2]))[:250]}")
    notes = [w for w in (qr.get("warnings") or []) if w.startswith("not in your CV")]
    if notes:
        lines.append(f"📝 {len(notes)} note(s) on the CV wording — see the CV before approving.")

    kb: list[list[dict]] = []
    if app.status == "approved":  # the pre-filled form, live on the phone (via Tailscale)
        from ..apply.dispatch import phone_fill_button
        if (pb := phone_fill_button(app.id)):
            kb.append([pb])
    if app.status == "awaiting_approval":
        kb.append([button("✅ Approve", f"ap:{app.id}"), button("⏭ Skip", f"sk:{app.id}")])
    elif app.status == "approved" and app.channel == "form":
        pre = qr.get("prefill") or {}
        if pre and not pre.get("unknown_required"):
            kb.append([button("🚀 Submit", f"sb:{app.id}"), button("📦 I'll do it myself", f"pk:{app.id}")])
        if pre:
            kb.append([button("🖥 Open pre-filled form on Mac", f"of:{app.id}"), button("📋 Answers to copy", f"fa:{app.id}")])
            kb.append([button("📱 Open empty form on phone", url=pre.get("url") or job.apply_url or job.url)])
    elif app.status == "approved":
        kb.append([button("📤 I submitted it", f"ma:{app.id}"), button("📦 Show pack", f"pk:{app.id}")])
        kb.append([button("🖥 Try pre-filling on my Mac", f"of:{app.id}"), button("📋 Answers to copy", f"fa:{app.id}")])
    elif app.status == "qa_failed":
        kb.append([button("🔁 Retry", f"rt:{app.id}"), button("⏭ Skip", f"sk:{app.id}")])
    files = []
    if app.tailored_cv_path:
        files.append(button("📄 CV", f"cv:{app.id}"))
    if app.letter_path:
        files.append(button("✉️ Letter", f"lt:{app.id}"))
    if (qr.get("prefill") or {}).get("screenshot"):
        files.append(button("🖼 Form", f"ss:{app.id}"))
    if files:
        kb.append(files)
    if app.status in ("awaiting_approval", "qa_failed", "approved"):
        kb.append([button("🌐 Language & style (e.g. 🇩🇪 German)", f"mk:{app.id}")])
    links = [button("🔗 Job ad", url=job.apply_url or job.url), button("💬 Ask", f"qa:{app.id}")]
    if qr.get("dashboard"):
        links.append(button("✏️ Edit", f"ed:{app.id}"))
    kb.append(links)
    if len(items) > 1:
        kb.append([button("⬅️", f"rv:{idx - 1}"), button(f"{idx + 1} / {len(items)}", f"rv:{idx}"), button("➡️", f"rv:{idx + 1}")])
    if more_btn and idx == len(items) - 1:
        kb.append(more_btn)
    return "\n".join(lines), kb


def remake_screen(app_id: int, cur: dict) -> tuple[str, list[list[dict]]]:
    """Make the CV + letter again: language / how much to change / how freely to word it (Resume Matcher's options)."""
    from ..tailor import LANGUAGES, STRETCH, STYLES
    mark = lambda g, k: "✅ " if cur.get(g) == k else ""  # noqa: E731
    text = ("🌐 <b>Make the CV &amp; letter again</b>\nPick the options, then tap ✨ Make it. "
            "Anything that isn't in your CV is flagged for you to check.\n\n"
            + "\n".join(f"{v[0]} — {e(v[1])}" for v in STYLES.values()) + "\n"
            + "\n".join(f"{v[0]} — {e(v[1])}" for v in STRETCH.values()))
    rows = [[button(mark("language", k) + v, f"mko:{app_id}:language:{k}") for k, v in LANGUAGES.items()],
            [button(mark("style", k) + v[0], f"mko:{app_id}:style:{k}") for k, v in STYLES.items()],
            [button(mark("stretch", k) + v[0], f"mko:{app_id}:stretch:{k}") for k, v in STRETCH.items()],
            [button("✨ Make it (about 5 min)", f"mkg:{app_id}"), button("Cancel", f"rv:{index_of(app_id)}")]]
    return text, rows


def index_of(app_id: int, items=None) -> int:
    items = review_items() if items is None else items
    return next((i for i, (a, _, _) in enumerate(items) if a.id == app_id), 0)


# ---------------------------------------------------------------- settings & answers screens

def settings_screen(paused: bool) -> tuple[str, list[list[dict]]]:
    from ..settings_store import SETTING_INFO, get_settings
    st = get_settings()
    def val(key):
        info = SETTING_INFO[key]
        v = st.get(key)
        if v is None:
            v = 0   # "no limit" / "any age"
        return info.get("labels", {}).get(v, f"{v} {info['unit']}")
    text = ("⚙️ <b>Settings</b>\nTap any line to see what it means and change it.\n\n"
            f"Searching: <b>{'⏸ paused' if paused else '▶️ automatic at 07:00 and 13:00'}</b>\n"
            f"Your German: <b>{e(str(st['german_level']))}</b> · Cities: <b>{e(', '.join(st['cities'] or []) or 'all of Germany')}</b>")
    kb = [[button(f"{SETTING_INFO[k]['title']}: {val(k)}", f"sx:{k}")]
          for k in ("pretailor_top_n", "tailor_style", "tailor_stretch", "tailor_language",
                    "tier_b_min", "tier_a_min", "daily_applications", "per_company_per_30_days",
                    "max_posted_age_hours", "daily_goal_xp")]
    kb += [[button(f"🇩🇪 My German level: {st['german_level']}", "gl:menu")],
           [button(f"🏙 Cities: {', '.join(st['cities'] or []) or 'all of Germany'}"[:60], "ask:cities")],
           [button("▶️ Turn automatic searching back on" if paused else "⏸ Pause automatic searching", "pause:toggle")],
           [button("📝 My answers for forms", "ans:menu"), button("📎 My documents", "docs:menu")]]
    return text, kb


def setting_screen(key: str) -> tuple[str, list[list[dict]]]:
    from ..settings_store import SETTING_INFO, get_settings
    info, cur = SETTING_INFO[key], get_settings().get(key)
    cur = 0 if cur is None else cur
    label = lambda v: info.get("labels", {}).get(v, f"{v} {info['unit']}")  # noqa: E731
    text = f"{info['title']}\n\nℹ️ {e(info['help'])}\n\nNow: <b>{e(label(cur))}</b>\nChoose a new value:"
    opts = [button(("✅ " if c == cur else "") + label(c), f"sv:{key}:{c}") for c in info["choices"]]
    rows = [opts[i:i + 3] for i in range(0, len(opts), 3)]
    rows.append([button("⬅️ Back to settings", "menu:settings")])
    return text, rows


def german_screen(current: str) -> tuple[str, list[list[dict]]]:
    from ..settings_store import LEVELS
    row = [button(("✅ " if lv == current else "") + lv, f"gl:{lv}") for lv in LEVELS[:6]]
    return ("🇩🇪 <b>Your German level</b>\nJobs that require German above your level are dropped automatically.",
            [row[:3], row[3:], [button("⬅️ Back", "menu:settings")]])


def answers_screen() -> tuple[str, list[list[dict]]]:
    from ..settings_store import ANSWER_FIELDS, answer_value, get_answers
    data = get_answers()
    lines = ["📝 <b>Your answers for application forms</b>", "Tap one to change it.", ""]
    kb: list[list[dict]] = []
    row: list[dict] = []
    for key, label, kind in ANSWER_FIELDS:
        v = answer_value(data, key)
        shown = "—" if v in (None, "", "TODO") else ("Yes" if v is True else "No" if v is False else str(v))
        if key == "phone" and shown != "—":
            shown = shown[:4] + "…" + shown[-3:]
        lines.append(f"{label}: <b>{e(shown)}</b>")
        row.append(button(label.split(" ", 1)[1][:22], f"ae:{key}"))
        if len(row) == 2:
            kb.append(row); row = []
    if row:
        kb.append(row)
    learned = len(data.get("custom") or {})
    lines += ["", f"🧠 Learned answers to screening questions: <b>{learned}</b>"]
    kb.append([button("⬅️ Back to settings", "menu:settings")])
    return "\n".join(lines), kb


def answer_choice_buttons(key: str, kind: str) -> list[list[dict]] | None:
    from ..settings_store import ANSWER_HELP
    h = ANSWER_HELP.get(key, {})
    if kind == "bool":
        return [[button(h.get("yes", "✅ Yes"), f"av:{key}:yes")], [button(h.get("no", "❌ No"), f"av:{key}:no")],
                [button("⬅️ Back", "ans:menu")]]
    if kind.startswith("choice:"):
        opts = kind.split(":", 1)[1].split(",")
        labels = h.get("labels", {})
        return [[button(labels.get(o, o), f"av:{key}:{o}") for o in opts[:2]],
                [button(labels.get(o, o), f"av:{key}:{o}") for o in opts[2:]], [button("⬅️ Back", "ans:menu")]]
    return None


def answer_help(key: str) -> str:
    from ..settings_store import ANSWER_HELP
    return ANSWER_HELP.get(key, {}).get("help", "")


HELP = ("<b>How to use your job agent</b>\n\n"
        "💬 <b>Ask</b> on any job — paste a form question and get an answer written from that job ad and your CV.\n"
        "📈 <b>Dashboard</b> — your numbers and live screenshots of the app's screens.\n"
        "📋 <b>Review</b> — flip through tailored applications (⬅️ ➡️). Tap ✅ Approve to apply; "
        "📄/✉️ show the CV and letter. Nothing is sent without your tap.\n"
        "🔎 <b>Search now</b> — run a search immediately (also runs at 07:00 and 13:00).\n"
        "🔗 <b>Paste a job link</b> — I'll score and tailor it for you, or add the company.\n"
        "❓ When a form asks something I don't know, I'll ask you — just reply.\n"
        "⚙️ <b>Settings</b> — daily limit, score thresholds, German level, pause, your form answers.\n"
        "🗂 <b>Applications</b> — applications confirmed by email, and their status.\n"
        "🏢 <b>Companies</b> — grouped (DAX, scale-ups, consulting…); add one by name or careers link; 🔎 see a company's jobs.\n"
        "📁 <b>Files</b> — every application's CV, letter and screenshots, plus your documents. Send me a PDF to add a document.\n\n"
        "Commands: /review /refresh /status /apps /companies /ask /settings /answers /stats /excel /addcompany /mute")


# ---------------------------------------------------------------- companies

def companies_screen() -> tuple[str, list[list[dict]]]:
    from ..companies import grouped
    groups = grouped()
    total = sum(len(i) for _, _, i in groups)
    direct = sum(c.status == "active" for _, _, i in groups for c in i)
    lines = ["🏢 <b>Companies</b>", f"{direct} searched directly · {total - direct} via job boards · {total} total", ""]
    kb, row = [], []
    for key, label, items in groups:
        d = sum(c.status == "active" for c in items)
        lines.append(f"• {e(label)}: <b>{d}</b> direct / {len(items)}")
        row.append(button(f"{label} ({len(items)})"[:30], f"cg:{key}:0"))
        if len(row) == 2:
            kb.append(row); row = []
    if row:
        kb.append(row)
    kb.append([button("🔎 Jobs at a company", "co:jobs")])
    kb.append([button("➕ Add company", "co:add"), button("🔇 Mute a company", "co:mute")])
    return "\n".join(lines), kb


def company_group(key: str, page: int, per_page: int = 20) -> tuple[str, list[list[dict]]]:
    from ..companies import grouped
    label, items = next(((lb, it) for k, lb, it in grouped() if k == key), (key, []))
    pages = max(1, (len(items) + per_page - 1) // per_page)
    page %= pages
    chunk = items[page * per_page:(page + 1) * per_page]
    lines = [f"🏢 <b>{e(label)}</b> — page {page + 1}/{pages}", "✅ searched directly · 📰 via job boards · 🔇 muted", ""]
    for c in chunk:
        icon = "🔇" if c.blacklisted else ("✅" if c.status == "active" else "📰")
        extra = f" · {c.ats_type}, {c.last_jobs_found} jobs" if c.status == "active" else ""
        lines.append(f"{icon} {e(c.name)}{e(extra)}")
    nav = []
    if pages > 1:
        nav = [button("⬅️", f"cg:{key}:{page - 1}"), button(f"{page + 1}/{pages}", "noop"), button("➡️", f"cg:{key}:{page + 1}")]
    kb = [nav] if nav else []
    kb.append([button("⬅️ All groups", "menu:companies"), button("➕ Add company", "co:add")])
    return "\n".join(lines), kb


# ---------------------------------------------------------------- role assistant

def answer_controls(app_id: int) -> list[list[dict]]:
    return [[button("✂️ Shorter", "qs:short"), button("➕ More detail", "qs:long"), button("🔁 Another", "qs:again")],
            [button("🇩🇪 German", "qs:de"), button("🇬🇧 English", "qs:en"), button("🎩 More formal", "qs:formal")],
            [button("✅ Use in the form", "qu"), button("💬 Another question", f"qa:{app_id}")]]



# ---------------------------------------------------------------- documents & files

def documents_screen() -> tuple[str, list[list[dict]]]:
    from ..documents import TYPES, all_docs
    docs = all_docs()
    lines = ["📎 <b>My documents</b>", "Attached to applications automatically: certificates and references go into the "
             "“additional documents” field (with the cover letter if the form has no field for it).", ""]
    kb = []
    for d in docs:
        lines.append(f"{TYPES.get(d.type, '📎').split(' ')[0]} {e(d.label)}")
        kb.append([button(f"📄 {d.label[:30]}", f"dg:{d.id}"), button("✏️", f"dn:{d.id}"), button("🗑", f"dd:{d.id}")])
    if not docs:
        lines.append("No documents yet.")
    lines.append("\n➕ <b>To add one, just send me the file</b> (PDF or a photo) in this chat.")
    kb.append([button("⬅️ Settings", "menu:settings"), button("📁 Files", "menu:files")])
    return "\n".join(lines), kb


def files_screen() -> tuple[str, list[list[dict]]]:
    from ..documents import all_docs
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.tailored_cv_path.is_not(None)).order_by(Application.created_at.desc())).all()
    lines = ["📁 <b>Files</b>", "Tap an application to get its CV, cover letter and form screenshots, or open your documents.", ""]
    kb = [[button(f"📎 My documents ({len(all_docs())})", "docs:menu")]]
    for a, j in rows[:12]:
        kb.append([button(f"{status_text(a.status).split(' ')[0]} {j.company_name[:20]} — {j.title[:22]}", f"fl:{a.id}")])
    if not rows:
        lines.append("No tailored applications yet.")
    return "\n".join(lines), kb



# ---------------------------------------------------------------- browse jobs

def search_roles_screen(selected: list[str] | None = None, scope: str = "all") -> tuple[str, list[list[dict]]]:
    """Prompt shown before every Telegram search: pick Analyst, AI, Developer (any 1, any 2, or all 3)."""
    from ..master_select import FAMILIES, FAMILY_LABELS
    from ..settings_store import get_search_roles
    sel = [r for r in FAMILIES if r in (selected if selected is not None else get_search_roles())] or ["analyst"]
    chosen_text = ", ".join(FAMILY_LABELS[r] for r in sel)
    text = ("🔎 <b>Which job areas should I search?</b>\n"
            "Pick one, any two, or all three — then tap <b>Start search</b>.\n\n"
            f"Selected: <b>{e(chosen_text)}</b>")
    toggle_row = [button(("✅ " if r in sel else "⬜️ ") + FAMILY_LABELS[r], f"sr:t:{r}:{scope}") for r in FAMILIES]
    presets = [button("📊 Analyst only", f"sr:p:analyst:{scope}"), button("✅ All three", f"sr:p:all:{scope}")]
    go_row = [button(f"🚀 Start search ({len(sel)})", f"sr:go:{scope}")]
    return text, [toggle_row, presets, go_row]


BROWSE_DEFAULT = {"hours": 48, "sort": "fit", "show": "good", "origin": "all", "family": "analyst", "group": False, "page": 0}


def _ago(iso: str | None) -> str:
    from datetime import datetime, timezone
    if not iso:
        return "—"
    secs = (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()
    return "just now" if secs < 3600 else f"{int(secs // 3600)} h ago" if secs < 86400 else f"{int(secs // 86400)} d ago"


def browse_screen(state: dict, per_page: int = 8) -> tuple[str, list[list[dict]]]:
    from ..jobs_query import ORIGINS, SHOW, SORTS, WINDOWS, count_by_family, group_by_company, query
    from ..master_select import FAMILIES, FAMILY_LABELS
    st = {**BROWSE_DEFAULT, **(state or {})}
    if st.get("family") not in FAMILIES:
        st["family"] = "analyst"
    all_jobs = query(hours=st["hours"], sort=st["sort"], show=st["show"], origin=st["origin"], limit=1500)
    area_counts = count_by_family(all_jobs)
    jobs = [j for j in all_jobs if j["family"] == st["family"]]
    pages = max(1, (len(jobs) + per_page - 1) // per_page)
    page = st["page"] % pages
    chunk = jobs[page * per_page:(page + 1) * per_page]
    lines = [f"🪟 <b>{FAMILY_LABELS[st['family']]} Window</b> — {SHOW[st['show']]} · {WINDOWS[st['hours']]} · {SORTS[st['sort']].split(' ', 1)[1]}"
             + (f" · {ORIGINS[st['origin']]}" if st["origin"] != "all" else ""),
             f"{len(jobs)} job(s) in {FAMILY_LABELS[st['family']]} · separated by job area", ""]
    numbered = []
    if st["group"]:
        for company, items in group_by_company(chunk):
            lines.append(f"🏢 <b>{e(company)}</b>")
            for j in items:
                numbered.append(j)
                lines.append(f"  {len(numbered)}. {_badge(j)} {e(j['title'][:60])} · {e((j['location'] or '')[:22])} · "
                             f"{_ago(j['posted'])} · {_src(j)}")
    else:
        for j in chunk:
            numbered.append(j)
            lines.append(f"{len(numbered)}. {_badge(j)} <b>{e(j['title'][:60])}</b>\n     {e(j['company'][:30])} · "
                         f"{e((j['location'] or '')[:22])} · {_ago(j['posted'])} · {_src(j)}")
    if not jobs:
        lines.append(f"Nothing in {FAMILY_LABELS[st['family']]} with these filters — tap another job-area window below or widen the time filter.")
    prep = [button(f"🧪 Prepare {i}", f"bjp:{j['id']}") for i, j in enumerate(numbered, 1) if j["can_prepare"]]
    area_row = [button(("🪟 " if st["family"] == f else "") + f"{FAMILY_LABELS[f]} ({area_counts.get(f, 0)})", f"bj:f:{f}")
                for f in FAMILIES]
    kb = [area_row,
          [button(("✅ " if st["hours"] == h else "") + label, f"bj:h:{h}") for h, label in WINDOWS.items()],
          [button(("✅ " if st["sort"] == k else "") + label, f"bj:s:{k}") for k, label in list(SORTS.items())[:2]],
          [button(("✅ " if st["sort"] == k else "") + label, f"bj:s:{k}") for k, label in list(SORTS.items())[2:]],
          [button(("✅ " if st["origin"] == k else "") + label, f"bj:o:{k}") for k, label in list(ORIGINS.items())[:3]],
          [button(("✅ " if st["origin"] == k else "") + label, f"bj:o:{k}") for k, label in list(ORIGINS.items())[3:7]],
          [button(("✅ " if st["show"] == k else "") + label, f"bj:w:{k}") for k, label in list(SHOW.items())[:2]],
          [button(("✅ " if st["show"] == k else "") + label, f"bj:w:{k}") for k, label in list(SHOW.items())[2:]],
          [button(("✅ " if st["group"] else "⬜️ ") + "Group by company", "bj:g:1")]]
    kb += [prep[i:i + 3] for i in range(0, len(prep), 3)]
    if pages > 1:
        kb.append([button("⬅️", f"bj:p:{page - 1}"), button(f"{page + 1}/{pages}", "noop"), button("➡️", f"bj:p:{page + 1}")])
    lines.append("\nℹ️ Score = how well the job fits your CV (0–100). 🏢 = company's own career site, 📰 = job board. "
                 "🧪 Prepare = tailor a CV + letter for that job now.")
    return "\n".join(lines), kb


def _src(j: dict) -> str:
    base = ("🏢 " if j["origin"] == "portal" else "📰 ") + j["source_label"]
    return base + (f" (+{', '.join(j['also_on'][:2])})" if j.get("also_on") else "")


def _badge(j: dict) -> str:
    if j["tier"] == "A":
        return f"🟢{j['score']}"
    if j["tier"] == "B":
        return f"🟡{j['score']}"
    return f"⚪️{j['score']}" if j["score"] is not None else "⚪️"
