"""Ready-to-submit pack: link + PDFs + copy-paste answers. The user submits and taps 'Mark applied'."""
from __future__ import annotations

import html
from pathlib import Path

from ..bot import notify
from ..models import Application, Job
from .answers import bank

e = html.escape


def pack_text(app: Application, job: Job, reason: str) -> str:
    b = bank()
    lines = [f"📦 <b>Pack</b> — {e(job.title)} @ {e(job.company_name)}", f"<i>{e(reason)}</i>",
             f'🔗 <a href="{e(job.apply_url or job.url, quote=True)}">Open application page</a>', ""]
    if b:
        lines += ["<b>Copy-paste answers</b>",
                  f"Salary expectation: {b.salary.expected_eur_gross_year:,} € gross/year".replace(",", "."),
                  f"Earliest start: {e(b.earliest_start)}", f"Notice period: {e(b.notice_period)}",
                  f"Work permit: {e(b.work_permit)}",
                  f"Visa sponsorship needed: {'yes' if b.needs_visa_sponsorship else 'no'}"]
        lines += [f"{e(k)}: {e(v)}" for k, v in b.links.items()]
    else:
        lines.append("ℹ️ answer bank not set up yet (profile/answer_bank.yaml)")
    letter = Path(app.tailored_cv_path).with_name("letter.txt") if app.tailored_cv_path else None
    if letter and letter.exists() and letter.read_text().strip():
        lines += ["", "<b>Cover letter text</b>", f"<pre>{e(letter.read_text()[:2500])}</pre>"]
    return "\n".join(lines)


def send_pack(app: Application, job: Job, reason: str) -> None:
    from .dispatch import form_buttons
    notify.send(pack_text(app, job, reason) + "\n\nSubmit it on their site, then tap <b>I submitted it</b>. It turns ✅ applied when their confirmation email arrives.",
                form_buttons(app, job) + [[{"text": "📤 I submitted it", "callback_data": f"ma:{app.id}"},
                                           {"text": "⏭ Skip", "callback_data": f"sk:{app.id}"}]])
    for p in (app.tailored_cv_path, app.letter_path):
        if p and Path(p).exists():
            notify.send_file(p)
