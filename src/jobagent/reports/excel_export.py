"""Excel tracker (spec §11) — a generated view of SQLite. Only 'My notes' is user-editable."""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlmodel import select

from .. import config, db
from ..models import Application, Company, Event, Job, Run, Score

TIER_FILL = {"A": "C6EFCE", "B": "FFF2CC", "C": "F2F2F2"}
STATUS_FILL = {"submitted": "FFF2CC", "applied": "FFF2CC", "received": "C6EFCE", "interview": "C6EFCE", "offer": "A9D08E", "rejected": "F8CBAD",
               "ghosted": "D9D9D9", "awaiting_approval": "FFF2CC", "qa_failed": "F4B084", "skipped": "EDEDED",
               "received": "DDEBF7"}
HEADER_FILL = PatternFill("solid", fgColor="1F3864")
NOTES_COL = "My notes"


def tracker_path() -> Path:
    return Path(os.path.expanduser(config.rules()["output"]["excel_path"]))


def _naive(dt):
    return dt.replace(tzinfo=None) if dt is not None and dt.tzinfo else dt


def import_notes(path: Path | None = None) -> int:
    """Read the user's 'My notes' column back into applications.notes_user."""
    path = path or tracker_path()
    if not path.exists():
        return 0
    try:
        ws = load_workbook(path, read_only=True)["Applications"]
    except Exception:
        return 0
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return 0
    head = list(rows[0])
    if NOTES_COL not in head or "App ID" not in head:
        return 0
    ni, ii = head.index(NOTES_COL), head.index("App ID")
    n = 0
    with db.session() as s:
        for r in rows[1:]:
            if r[ii] is None:
                continue
            app = s.get(Application, int(r[ii]))
            note = (r[ni] or "").strip() if isinstance(r[ni], str) else (str(r[ni]) if r[ni] is not None else None)
            if app and note != (app.notes_user or None) and note is not None:
                app.notes_user = note
                s.add(app)
                n += 1
        s.commit()
    return n


def _sheet(wb: Workbook, title: str, headers: list[str], rows: list[list], widths: dict[str, int] | None = None):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), HEADER_FILL
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(h, max(10, min(45, len(h) + 4)))
    return ws


def _link(cell, url: str | None, text: str = "open") -> None:
    if url:
        cell.value, cell.hyperlink, cell.font = text, url, Font(color="0563C1", underline="single")


def export(path: Path | None = None) -> str:
    path = path or tracker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    import_notes(path)
    since = datetime.now(timezone.utc) - timedelta(days=30)
    with db.session() as s:
        jobs = s.exec(select(Job, Score).join(Score, Score.job_id == Job.id, isouter=True)
                      .where(Job.first_seen_at >= since, Job.merged_into.is_(None),
                             Job.status != "filtered_out").order_by(Job.first_seen_at.desc())).all()
        apps = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .order_by(Application.created_at.desc())).all()
        last_event = {}
        for ev in s.exec(select(Event).order_by(Event.at)).all():
            last_event[ev.application_id] = ev
        comps = s.exec(select(Company).order_by(Company.status, Company.name)).all()
        runs = s.exec(select(Run).order_by(Run.started.desc()).limit(200)).all()

    wb = Workbook()
    wb.remove(wb.active)

    # --- New jobs
    ws = _sheet(wb, "New jobs", ["Date", "Tier", "Score", "Title", "Company", "City", "Remote", "Source", "Posted", "Link", "Status", "Reason"],
                [[_naive(j.first_seen_at), sc.tier if sc else "", sc.score if sc else None, j.title, j.company_name,
                  j.location, j.remote_type, j.source, _naive(j.posted_at), None, j.status, sc.reason if sc else ""]
                 for j, sc in jobs], {"Title": 40, "Company": 28, "City": 22, "Reason": 60})
    for row, (j, sc) in zip(ws.iter_rows(min_row=2), jobs):
        _link(row[9], j.apply_url or j.url)
        if sc and sc.tier in TIER_FILL:
            row[1].fill = PatternFill("solid", fgColor=TIER_FILL[sc.tier])
        row[0].number_format = row[8].number_format = "dd.mm.yyyy hh:mm"

    # --- Applications
    headers = ["Applied", "Company", "Title", "Channel", "Status", "Last update", "Follow-up due", "CV", "Letter",
               "Gmail", NOTES_COL, "App ID"]
    ws = _sheet(wb, "Applications", headers,
                [[_naive(a.applied_at), j.company_name, j.title, a.channel, a.status,
                  _naive((last_event.get(a.id).at if last_event.get(a.id) else None) or a.last_reply_at or a.applied_at or a.created_at),
                  _naive(a.follow_up_due), None, None, None, a.notes_user, a.id] for a, j in apps],
                {"Company": 28, "Title": 40, NOTES_COL: 50})
    for row, (a, j) in zip(ws.iter_rows(min_row=2), apps):
        _link(row[7], Path(a.tailored_cv_path).as_uri() if a.tailored_cv_path else None, "CV")
        _link(row[8], Path(a.letter_path).as_uri() if a.letter_path else None, "Letter")
        _link(row[9], f"https://mail.google.com/mail/u/0/#all/{a.gmail_thread_id}" if a.gmail_thread_id else None, "thread")
        if a.status in STATUS_FILL:
            row[4].fill = PatternFill("solid", fgColor=STATUS_FILL[a.status])
        for c in (row[0], row[5], row[6]):
            c.number_format = "dd.mm.yyyy"
        row[10].fill = PatternFill("solid", fgColor="FFFFE0")  # the one editable column
    ws.column_dimensions[get_column_letter(len(headers))].hidden = True

    # --- Companies
    _sheet(wb, "Companies", ["Name", "ATS", "Status", "Crawl freq", "Last checked", "Jobs found", "Failures", "Discovered from"],
           [[c.name, c.ats_type, c.status, c.crawl_freq, _naive(c.last_checked), c.last_jobs_found,
             c.consecutive_failures, c.discovered_from] for c in comps], {"Name": 34})

    # --- Daily stats
    keys = ["collected", "new", "kept", "scored", "queued", "tailored", "arbeitsagentur", "portal_jobs",
            "jobspy_linkedin", "jobspy_indeed", "jobspy_glassdoor", "jobspy_google", "gmail_alerts"]
    _sheet(wb, "Daily stats", ["Run", "Started", "Trigger", *keys, "Errors"],
           [[r.id, _naive(r.started), r.trigger, *[(r.per_source_counts or {}).get(k) for k in keys], len(r.errors or [])]
            for r in runs])

    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=str(path.parent))
    os.close(fd)
    wb.save(tmp)
    os.replace(tmp, path)  # atomic: Excel/iCloud never sees a half-written file
    return str(path)
