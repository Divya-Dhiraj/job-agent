"""What happens after the user taps Approve / Submit on Telegram.

Nothing is ever marked "applied" here: sending makes it "submitted", and only the company's
confirmation email (tracking/gmail_poll.py) turns it into "received" = applied.
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config, db
from ..bot import notify
from ..models import Application, Job
from ..resume_matcher import ResumeMatcher
from . import answers, email_apply, form_prefill, pack
from .routing import channel_for

e = html.escape


def _extra_docs() -> list[str]:
    from ..documents import all_docs
    return [str(d.path) for d in all_docs()]


def _person() -> dict:
    """Name, email, LinkedIn: from your master CV in Resume Matcher; your profile (setup) fills any gaps."""
    prof = config.load("profile")
    out = {"first_name": prof.get("first_name") or "", "last_name": prof.get("last_name") or "",
           "email": prof.get("email") or "", "linkedin": prof.get("linkedin") or None}
    try:
        rm = config.load("resume_matcher")
        rm_ = ResumeMatcher()
        fam = rm.get("default_master", "analyst")
        cv = rm_.get_resume(rm_.resolve_master_id(fam))
        pi = (cv.get("processed_resume") or {}).get("personalInfo") or {}
        parts = (pi.get("name") or "").title().split()
        if parts:
            out.update(first_name=parts[0], last_name=" ".join(parts[1:]))
        out["email"] = pi.get("email") or out["email"]
        out["linkedin"] = pi.get("linkedin") or out["linkedin"]
    except Exception:
        if not (out["first_name"] or out["email"]):
            raise
    return out


def mark_submitted(s, app: Application, job: Job, channel: str, proof: str | None = None, thread: str | None = None):
    now = datetime.now(timezone.utc)
    app.status, job.status, app.channel = "submitted", "submitted", channel
    app.applied_at = now
    app.follow_up_due = now + timedelta(days=config.rules()["followups"]["follow_up_after_days"])
    app.proof_path = proof or app.proof_path
    app.gmail_thread_id = thread or app.gmail_thread_id
    s.add(app); s.add(job)


def approve(app_id: int) -> str:
    with db.session() as s:
        app, job = s.get(Application, app_id), None
        if not app:
            return "Unknown application."
        job = s.get(Job, app.job_id)
        if app.status not in ("awaiting_approval",):
            return f"Already {app.status}."
        app.approved_at = datetime.now(timezone.utc)
        app.status = "approved"
        ch = channel_for(job.apply_url or job.url, job.description, job.source)
        app.channel = ch.kind
        s.add(app); s.commit()
        language = (app.quality_report or {}).get("language", "en")

        if ch.kind == "email":
            from ..tracking import gmail_client
            if not gmail_client.configured():
                pack.send_pack(app, job, f"email to {ch.detail} — Gmail not connected yet, send it yourself")
                return "Gmail isn't connected, so I sent a pack instead."
            from . import email_body
            from ..tailor import sync_from_resume_matcher
            sync_from_resume_matcher(app.id)           # your latest Resume Matcher edits are what gets attached
            mail = email_body.get(app.id)          # the short email you saw (and maybe edited) on the card
            sent = email_apply.send_application(ch.detail, job.title, language, mail["body"], app.tailored_cv_path,
                                                app.letter_path, subject=mail["subject"])
            mark_submitted(s, app, job, "email", thread=sent.get("threadId"))
            s.commit()
            return f"📧 Sent to {ch.detail}. I'll mark it ✅ applied when their confirmation email arrives."

        if ch.kind == "form":
            return _prefill_form(s, app, job, ch.detail)

        pack.send_pack(app, job, ch.detail)
        return "📦 Pack sent."


def submit(app_id: int, force: bool = False) -> str:
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        if app.status != "approved" or app.channel != "form":
            return f"Can't submit: status is {app.status}."
        missing = [r for r in (app.quality_report or {}).get("check") or [] if r["status"] == "missing"]
        if missing and not force:
            return "❌ Some required fields are still empty: " + ", ".join(r["label"] for r in missing) + ". Fix them first."
        proof = Path(app.tailored_cv_path).with_name("proof.png")
        from ..tailor import sync_from_resume_matcher
        sync_from_resume_matcher(app.id)
        rep = form_prefill.submit(job.apply_url or job.url, answers.bank(), _person(), app.tailored_cv_path,
                                  app.letter_path, proof, job.id, (app.quality_report or {}).get("form_answers"), _extra_docs())
        if rep.screenshot:
            notify.send_file(rep.screenshot, "After submitting")
        if rep.submitted:
            mark_submitted(s, app, job, "form", proof=str(proof))
            s.commit()
            return ("🚀 Submitted — their confirmation page is saved. I'll mark it ✅ applied as soon as "
                    "their confirmation email reaches your inbox.")
        app.quality_report = {**(app.quality_report or {}), "last_submit": {"blocked": rep.blocked, "errors": rep.form_errors,
                                                                           "note": rep.confirmation}}
        s.add(app); s.commit()
        if rep.blocked:
            _send_last_step(app, job, rep)
            return f"🧩 {rep.blocked}"
        if rep.form_errors:
            return "⚠️ The form didn't accept it: " + "; ".join(rep.form_errors) + " — check the screenshot."
        return ("I clicked submit but didn't see a confirmation page. Check the screenshot. "
                "If it went through, their confirmation email will mark it ✅ applied automatically.")


def _send_last_step(app: Application, job: Job, rep) -> None:
    """The form stopped at a CAPTCHA: give the user everything for the last click, on Mac or phone."""
    form_link = rep.url or job.apply_url or job.url
    text = (f"🧩 <b>Last step needed — {e(job.company_name)}</b>\n{e(job.title)}\n\n"
            "Their form asks for a CAPTCHA, which only you can do. Everything else is filled in.\n\n"
            "🖥 <b>On your Mac:</b> tap <i>Open on my Mac</i> — the form opens fully filled; solve the CAPTCHA and click Submit.\n"
            "📱 <b>On your phone:</b> the link opens an <i>empty</i> form — paste from <i>Answers to copy</i> and attach the CV/letter.\n\n"
            "Once submitted, their confirmation email marks it ✅ applied automatically.")
    buttons = form_buttons(app, job) + [[{"text": "🔄 Check my email now", "callback_data": "cm"}]]
    try:
        notify.send(text, buttons)
    except Exception:
        pass


def mark_submitted_manual(app_id: int) -> str:
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        mark_submitted(s, app, job, app.channel or "pack")
        s.commit()
    return ("📤 Noted as submitted. I'll mark it ✅ applied only when their confirmation email arrives "
            "(I check your inbox every 3 hours).")


mark_applied_manual = mark_submitted_manual  # old button name

CONFIRMED = ("received", "info_request", "interview", "offer", "rejected")


def check_confirmation_email(app_id: int) -> bool | None:
    """Look in Gmail now for this application's confirmation (runs the normal poll). None = Gmail not connected."""
    from ..tracking import gmail_client, gmail_poll
    if not gmail_client.configured():
        return None
    try:
        gmail_poll.poll("newer_than:2d -from:me -in:chats -category:promotions -category:social")
    except Exception:
        return None                                # couldn't check (not "no email")
    with db.session() as s:
        return s.get(Application, app_id).status in CONFIRMED


def confirm_submitted(app_id: int, sure: bool = False) -> dict:
    """"I submitted it": check the inbox first. Email found → applied (confirmed). No email → ask "are you sure?";
    only after "yes, I'm sure" is it marked applied (by you), and it turns ✅ confirmed when their email arrives."""
    with db.session() as s:
        app = s.get(Application, app_id)
        company = s.get(Job, app.job_id).company_name
    found = check_confirmation_email(app_id)
    if found:
        return {"state": "confirmed", "message": f"✅ {company}'s confirmation email is in your inbox — marked as applied."}
    if not sure:
        from ..tracking import gmail_client
        why = (("Gmail isn't connected, so I couldn't check your inbox." if not gmail_client.configured() else
                "I couldn't check your inbox right now.") if found is None else
               f"No confirmation email from {company} in your inbox yet.")
        return {"state": "needs_confirm", "message": f"📭 {why} Are you sure you submitted it?"}
    mark_submitted_manual(app_id)
    with db.session() as s:
        app = s.get(Application, app_id)
        app.quality_report = {**(app.quality_report or {}),
                              "user_confirmed_submit": datetime.now(timezone.utc).isoformat()}
        s.add(app); s.commit()
    return {"state": "marked", "message": "📤 Marked as applied (you confirmed). It turns ✅ confirmed when their "
                                          "email arrives — I keep checking your inbox."}


def skip(app_id: int) -> str:
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        app.status, job.status = "skipped", "skipped"
        s.add(app); s.add(job); s.commit()
    return "⏭ Skipped."


def remove(app_id: int) -> str:
    """🗑 Out of Review, in any state (even while the CV is still being made). The job stays in Jobs with ✨ Prepare."""
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        app.status = "removed"
        if job.status not in ("submitted", "applied", "received"):
            job.status = "scored"
        s.add(app); s.add(job); s.commit()
    return "🗑 Removed from Review — the job is still in Jobs if you want to ✨ Prepare it later."


def to_pack(app_id: int) -> str:
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        app.channel = "pack"
        s.add(app); s.commit()
        pack.send_pack(app, job, "you chose to submit it yourself")
    return "📦 Pack sent."


PENDING_Q = config.DATA_DIR / "pending_questions.json"


def _pending() -> dict:
    import json
    return json.loads(PENDING_Q.read_text()) if PENDING_Q.exists() else {}


def _save_pending(data: dict) -> None:
    import json
    PENDING_Q.write_text(json.dumps(data, ensure_ascii=False, indent=1))


def _remember_question(key: str, app_id: int, question: str, draft: str | None = None, message_id: int | None = None) -> None:
    data = _pending()
    data[key] = {"app_id": app_id, "question": question, "draft": draft, "message_id": message_id}
    _save_pending(data)


def pending_for(app_id: int) -> list[dict]:
    return [dict(v, key=k) for k, v in _pending().items() if v["app_id"] == app_id]


def refill(app_id: int) -> dict:
    """Re-run the form pre-fill for one application (own DB session; safe to call from a worker thread)."""
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        _prefill_form(s, app, job, "form", quiet_questions=True)
        return (app.quality_report or {}).get("prefill") or {}


def _resolve(key: str, text: str) -> dict | None:
    """Store the answer for a pending question; re-fill the form when none are left. Returns what happened."""
    data = _pending()
    item = data.pop(key, None)
    if item is None:
        return None
    _save_pending(data)
    from ..assistant import is_free_text, save_form_answer
    if is_free_text(item["question"]):
        save_form_answer(item["app_id"], item["question"], text)        # role-specific (this job only)
    else:
        answers.save_custom_answer(item["question"], text.strip())      # general fact, reused for all forms
    remaining = [v for v in data.values() if v["app_id"] == item["app_id"]]
    out = {"app_id": item["app_id"], "question": item["question"], "remaining": len(remaining), "refilled": False}
    if not remaining:
        pre = refill(item["app_id"])
        out.update(refilled=True, still_unknown=pre.get("unknown_required") or [])
    return out


def answer_pending(reply_to_message_id: int, text: str) -> dict | None:
    """User replied to a question message."""
    key = next((k for k, v in _pending().items() if v.get("message_id") == reply_to_message_id or k == str(reply_to_message_id)), None)
    return _resolve(key, text) if key else None


def use_draft(key: str) -> dict | None:
    item = _pending().get(key)
    return _resolve(key, item["draft"]) if item and item.get("draft") else None


def redraft(key: str) -> str | None:
    from ..assistant import answer
    data = _pending()
    item = data.get(key)
    if not item:
        return None
    item["draft"] = answer(item["app_id"], item["question"], style="again", previous=item.get("draft")).answer
    _save_pending(data)
    return item["draft"]


def drop_question(app_id: int) -> str:
    _save_pending({k: v for k, v in _pending().items() if v["app_id"] != app_id})
    return "OK — I'll send it as a pack instead." if to_pack(app_id) else ""


def filled_answers(app_id: int) -> dict:
    """Copy-paste answers for any application form, on any device.

    Uses what the agent filled on the real form when it did; otherwise (packs on LinkedIn, Indeed, get-in-it…)
    the standard answers from your profile and answer bank. Shared by Telegram and the app."""
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
    pre = (app.quality_report or {}).get("prefill") or {}
    role = (app.quality_report or {}).get("form_answers") or {}
    pairs: list[tuple[str, str]] = list((pre.get("filled") or {}).items())
    if not pairs:  # never pre-filled: standard answers from the profile
        person, b = _person(), answers.bank()
        pairs = [("First name", person["first_name"]), ("Last name", person["last_name"]), ("Email", person["email"])]
        if b:
            pairs += [("Phone", b.phone), ("City", f"{b.city}, Germany"), ("Salary expectation (€/year)", str(b.salary.expected_eur_gross_year)),
                      ("Earliest start", b.earliest_start), ("Notice period", b.notice_period), ("Work permit", b.work_permit),
                      ("Visa sponsorship needed", "Yes" if b.needs_visa_sponsorship else "No"),
                      ("Willing to relocate", "Yes" if b.willing_to_relocate else "No")]
            pairs += [(k.title(), v) for k, v in b.links.items()]
        elif person.get("linkedin"):
            pairs.append(("LinkedIn", person["linkedin"]))
    shown = {k[:60] for k, _ in pairs}
    pairs += [(k, v) for k, v in role.items() if k[:60] not in shown]
    return {"title": job.title, "company": job.company_name, "link": pre.get("url") or job.apply_url or job.url,
            "pairs": [{"label": str(k), "value": str(v)} for k, v in pairs if v not in (None, "", "TODO")],
            "cv": bool(app.tailored_cv_path), "letter": bool(app.letter_path),
            "still_open": pre.get("unknown_required") or []}


def filled_answers_text(app_id: int) -> str:
    d = filled_answers(app_id)
    lines = [f"📋 <b>Answers for the form</b> — {e(d['title'])} @ {e(d['company'])}",
             f'🔗 <a href="{e(d["link"], quote=True)}">Open the form</a> (it opens empty — paste the answers below)', ""]
    lines += [f"<b>{e(p['label'])}</b>\n<code>{e(p['value'])}</code>" for p in d["pairs"]]
    files = [x for x in ("CV" if d["cv"] else "", "cover letter" if d["letter"] else "") if x]
    if files:
        lines.append(f"\n📎 Attach your tailored {' and '.join(files)} — tap 📄 / ✉️ below.")
    if d["still_open"]:
        lines.append(f"❓ Still open: {e('; '.join(d['still_open']))} — tap 💬 Ask for help with an answer.")
    lines.append("\nTap any grey text to copy it.")
    return "\n".join(lines)


def phone_fill_button(app_id: int) -> dict | None:
    """📱 the pre-filled form, live on the phone (the app's /live page through Tailscale), opened inside Telegram."""
    from ..remote import url
    link = url()
    return {"text": "📱 Fill on phone (pre-filled)", "web_app": {"url": f"{link}/live/{app_id}"}} if link else None


def form_buttons(app: Application, job: Job) -> list[list[dict]]:
    """Buttons to finish any application yourself: pre-filled on the phone or the Mac, or copy-paste."""
    pre = (app.quality_report or {}).get("prefill") or {}
    files = [b for b in ([{"text": "📄 CV", "callback_data": f"cv:{app.id}"}] if app.tailored_cv_path else [])
             + ([{"text": "✉️ Letter", "callback_data": f"lt:{app.id}"}] if app.letter_path else [])]
    mac_label = "🖥 Open pre-filled form on Mac" if pre else "🖥 Try pre-filling on my Mac"
    phone = phone_fill_button(app.id)
    return ([[phone]] if phone else [[{"text": "📲 Open on Mac, finish from phone", "callback_data": f"op:{app.id}"}]]) + [
            [{"text": mac_label, "callback_data": f"of:{app.id}"}],
            [{"text": "📋 Answers to copy", "callback_data": f"fa:{app.id}"}] + files,
            [{"text": "📱 Open empty form on phone", "url": pre.get("url") or job.apply_url or job.url}]]


def open_form_on_mac(app_id: int, phone: bool = False) -> str:
    """Launch a visible, pre-filled browser window on the Mac (separate process so it stays open).

    Works for every application: supported forms are filled fully; other sites (company pages behind job boards)
    get a best-effort fill of the fields it recognises. Never submits.
    phone=True: also wakes the display, keeps the Mac awake and messages Telegram when it's ready to view remotely."""
    import subprocess
    import sys
    from . import live
    if live.is_open(app_id):
        live.post(app_id, {"do": "shot"})
        return "🖥 That form is already open on your Mac — sending you a fresh picture of it."
    logf = config.SHARED_DATA_DIR / "logs" / "open_form.log"
    logf.parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([sys.executable, "-m", "jobagent.apply.open_form", str(app_id)] + (["--phone"] if phone else []),
                     cwd=str(config.ROOT), stdout=open(logf, "a"), stderr=subprocess.STDOUT, start_new_session=True)
    if phone:
        return ("📲 Filling the form on your Mac now (about 20 seconds). I'll send you a picture and a button for "
                "every field I couldn't fill — your answers go straight into that window. To tick a CAPTCHA or "
                "press Submit, connect to the Mac with Chrome Remote Desktop or a screen-sharing app.")
    return ("🖥 Opening the form on your Mac with your details filled in (about 20 seconds). I'll send you a picture and "
            "a button for anything I couldn't fill. Check it and submit it there yourself. LinkedIn/Indeed pages need "
            "you to log in first, so they may open unfilled.")


def _prefill_form(s, app: Application, job: Job, ats: str, quiet_questions: bool = False) -> str:
    import uuid
    from ..tailor import sync_from_resume_matcher
    sync_from_resume_matcher(app.id)  # your latest edits in Resume Matcher are what gets attached
    from ..assistant import answer as draft_answer, is_free_text
    b = answers.bank()
    if not b:
        pack.send_pack(app, job, "answer bank not set up — fill the form yourself")
        return "No answer bank yet, so I sent a pack."
    shot = Path(app.tailored_cv_path).with_name("prefill.png")
    role_answers = (app.quality_report or {}).get("form_answers") or {}
    rep = form_prefill.prefill(job.apply_url or job.url, b, _person(), app.tailored_cv_path, app.letter_path, shot,
                               job.id, role_answers, _extra_docs())
    app.quality_report = {**(app.quality_report or {}), "prefill": rep.__dict__}
    s.add(app); s.commit()
    lines = [f"📝 Pre-filled <b>{e(job.title)}</b> @ {e(job.company_name)} ({e(ats)})",
             f"✅ {len(rep.filled)} field(s) filled"] + [f"📎 {e(u)}" for u in rep.uploaded]
    if rep.not_attached:
        lines.append(f"⚠️ No upload field for: {e(', '.join(rep.not_attached))} — attach them yourself if the form allows.")
    if rep.consents:
        lines.append(f"☑️ Submitting will tick: {e('; '.join(rep.consents))}")
    if rep.unknown_required:
        if quiet_questions:
            lines.append(f"❓ Still open: {e('; '.join(rep.unknown_required))}")
        existing = {v["question"] for v in pending_for(app.id)}
        for i, q in enumerate(rep.unknown_required, 1):
            if q in existing:
                continue
            key = uuid.uuid4().hex[:8]
            header = f"❓ <b>{e(job.company_name)}</b>'s form asks ({i}/{len(rep.unknown_required)}):\n<b>{e(q)}</b>"
            if is_free_text(q):
                try:
                    d = draft_answer(app.id, q)
                    draft, note = d.answer, (f"\n⚠️ {e(d.needs_user_input)}" if d.needs_user_input else "")
                except Exception:
                    draft, note = None, ""
            else:
                draft, note = None, ""
            if draft:
                msg = notify.send(f"{header}\n\n🤖 <b>Suggested answer</b> (from the job ad and your CV):\n<code>{e(draft)}</code>{note}",
                                  [[{"text": "✅ Use it", "callback_data": f"ua:{key}"}, {"text": "🔁 Another version", "callback_data": f"ur:{key}"}],
                                   [{"text": "✏️ I'll write my own", "callback_data": f"uw:{key}"}]])
            else:
                msg = notify.send(f"{header}\n\nType your answer below — I'll remember it for future forms.", force_reply="Your answer…")
            _remember_question(key, app.id, q, draft, msg["message_id"] if msg else None)
        if not quiet_questions:
            lines.append("I'll finish the form once the question(s) above are answered.")
            notify.send("\n".join(lines), [[{"text": "📦 Skip — I'll apply myself", "callback_data": f"noq:{app.id}"}]])
        return "Pre-filled; waiting for your answers."
    if rep.screenshot and Path(rep.screenshot).exists():
        notify.send_photo(rep.screenshot, "\n".join(lines))
    else:
        notify.send("\n".join(lines))
    run_check(app.id)
    return "Pre-filled — please check the fields before submitting."


def _candidate_facts() -> str:
    person, b = _person(), answers.bank()
    facts = [f"name: {person['first_name']} {person['last_name']}", f"email: {person['email']}"]
    if b:
        from datetime import date
        start = b.earliest_start
        if start.strip().lower() in ("immediately", "sofort", "asap", "now", "ab sofort"):
            start = f"immediately, i.e. today {date.today():%d/%m/%Y} or any later date"
        facts += [f"city: {b.city}", f"earliest start: {start}", f"notice: {b.notice_period}",
                  f"salary expectation EUR/year: {b.salary.expected_eur_gross_year}", f"willing to relocate: {b.willing_to_relocate}"]
    return "\n".join(facts)


def run_check(app_id: int, notify_user: bool = True) -> list[dict]:
    """Check every pre-filled field; store the result and (by default) send the checklist to Telegram."""
    from . import form_check
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        pre = (app.quality_report or {}).get("prefill") or {}
        rows = form_check.check(pre.get("fields") or [], job.title, job.company_name, _candidate_facts())
        app.quality_report = {**(app.quality_report or {}), "check": rows}
        s.add(app); s.commit()
    if notify_user:
        text, buttons = check_message(app_id)
        notify.send(text, buttons)
    return rows


def check_message(app_id: int) -> tuple[str, list[list[dict]]]:
    from .form_check import summary
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
    rows = (app.quality_report or {}).get("check") or []
    missing, warn = summary(rows)
    icon = {"ok": "✅", "warn": "⚠️", "missing": "❌"}
    lines = [f"📝 <b>Check before submitting</b> — {e(job.company_name)}", f"{e(job.title)}", ""]
    for r in rows:
        value = "—" if not r["value"] else (r["value"] if len(str(r["value"])) < 60 else str(r["value"])[:57] + "…")
        lines.append(f"{icon[r['status']]} <b>{r['index']}. {e(r['label'][:60])}</b>: {e(str(value))}")
        if r["problem"]:
            lines.append(f"      ↳ {e(r['problem'])}" + (f" (suggested: <i>{e(r['fix'])}</i>)" if r.get("fix") else ""))
    if not rows:
        lines.append("I couldn't read the fields back — please check the screenshot.")
    problems = [r for r in rows if r["status"] != "ok" and r["kind"] in ("text", "choice")]
    buttons: list[list[dict]] = []
    if missing or warn:
        lines.append(f"\n{missing} missing · {warn} to check. Fix them below — type it yourself, or let the agent do it.")
        fix_row = [{"text": f"✏️ Fix {r['index']}", "callback_data": f"fx:{app_id}:{r['index']}"} for r in problems[:6]]
        buttons += [fix_row[i:i + 3] for i in range(0, len(fix_row), 3)]
        if problems:
            buttons.append([{"text": "🤖 Let the agent fix them", "callback_data": f"fxa:{app_id}"}])
        buttons.append([{"text": "✏️ Change another field", "callback_data": f"fxl:{app_id}"},
                        {"text": "🚀 Submit anyway", "callback_data": f"sb:{app_id}"}])
    else:
        lines.append("\n✅ Everything looks right.")
        buttons.append([{"text": "🚀 Submit", "callback_data": f"sb:{app_id}"},
                        {"text": "✏️ Change a field", "callback_data": f"fxl:{app_id}"}])
    buttons.append([{"text": "🖥 Open on Mac", "callback_data": f"of:{app_id}"}, {"text": "🖼 Screenshot", "callback_data": f"ss:{app_id}"}])
    return "\n".join(lines), buttons


def fix_field(app_id: int, index: int, value: str) -> None:
    """Your corrected value for one field: remembered for this application, then the form is re-filled and re-checked."""
    from ..assistant import save_form_answer
    with db.session() as s:
        rows = (s.get(Application, app_id).quality_report or {}).get("check") or []
    row = next(r for r in rows if r["index"] == index)
    save_form_answer(app_id, row["label"], value)
    refill(app_id)


def agent_fix(app_id: int) -> list[str]:
    """The agent fixes what it can: the checker's suggestion, else an answer written from the job ad + your CV."""
    from ..assistant import answer, is_free_text, save_form_answer
    with db.session() as s:
        rows = (s.get(Application, app_id).quality_report or {}).get("check") or []
    changed, left = [], []
    for r in rows:
        if r["status"] == "ok" or r["kind"] not in ("text", "choice"):
            continue
        value = r.get("fix")
        if not value and is_free_text(r["label"]):
            value = answer(app_id, r["label"]).answer
        if value:
            save_form_answer(app_id, r["label"], value)
            changed.append(f"{r['index']}. {r['label'][:40]} → {value[:60]}")
        else:
            left.append(f"{r['index']}. {r['label'][:40]}")
    if changed:
        refill(app_id)
    return changed + ([f"Needs you: {', '.join(left)}"] if left else [])
