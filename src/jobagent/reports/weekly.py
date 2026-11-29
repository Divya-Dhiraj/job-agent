"""/stats and the Sunday report (LLM K). Suggestions are only applied after the user approves."""
from __future__ import annotations

import html
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from .. import db
from ..bot import notify
from ..llm.router import run_task
from ..models import Application, Company, Event, Job, Score
from ..schemas import WeeklyAnalysis

e = html.escape
REPLIED = {"received", "interview", "info_request", "offer", "rejected"}
POSITIVE = {"interview", "offer"}


def _rows(since: datetime | None = None):
    with db.session() as s:
        q = select(Application, Job, Score).join(Job, Job.id == Application.job_id).join(Score, Score.job_id == Job.id, isouter=True)
        if since:
            q = q.where(Application.created_at >= since)
        return s.exec(q).all()


def breakdown(rows) -> dict[str, dict[str, tuple[int, int, int]]]:
    """dimension -> value -> (applied, replied, interviews)."""
    dims: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    for app, job, sc in rows:
        if app.status in ("queued", "awaiting_approval", "qa_failed", "skipped", "approved"):
            continue
        band = f"{(sc.score // 10) * 10}s" if sc else "?"
        for dim, val in (("source", job.source), ("tier", sc.tier if sc else "?"), ("score band", band),
                         ("base CV", (app.quality_report or {}).get("base_cv", "?")), ("channel", app.channel or "?")):
            d = dims[dim][val]
            d[0] += 1
            d[1] += app.status in REPLIED
            d[2] += app.status in POSITIVE
    return {k: {v: tuple(x) for v, x in vals.items()} for k, vals in dims.items()}


def stats_text() -> str:
    rows = _rows()
    st = Counter(a.status for a, _, _ in rows)
    applied = sum(v for k, v in st.items() if k not in ("queued", "awaiting_approval", "qa_failed", "skipped", "approved"))
    replied = sum(st[k] for k in REPLIED)
    lines = [f"<b>Totals</b>: {applied} applied · {replied} replies ({(replied / applied * 100) if applied else 0:.0f}%) · "
             f"{st['interview'] + st['offer']} interviews · {st['offer']} offers",
             "Statuses: " + ", ".join(f"{e(k)} {v}" for k, v in st.most_common())]
    for dim, vals in breakdown(rows).items():
        lines.append(f"\n<b>By {e(dim)}</b>")
        lines += [f"  {e(str(v))}: {a} applied, {r} replies, {i} interviews" for v, (a, r, i) in sorted(vals.items(), key=lambda x: -x[1][0])]
    return "\n".join(lines)


def weekly_report() -> str:
    since = datetime.now(timezone.utc) - timedelta(days=7)
    rows = _rows(since)
    with db.session() as s:
        new_comp = s.exec(select(Company).where(Company.discovered_at >= since, Company.discovered_from != "seed")).all()
        broken = s.exec(select(Company).where(Company.status == "paused")).all()
        events = s.exec(select(Event).where(Event.at >= since)).all()
    facts = (f"Last 7 days: {len(rows)} applications created. Breakdown (applied, replied, interviews): {breakdown(_rows())}\n"
             f"Events this week: {Counter(ev.type for ev in events)}\nNew companies discovered: {len(new_comp)}\n"
             f"Paused/broken portals: {[c.name for c in broken][:30]}\n"
             "Current rules: tiers A>=85, B>=70, daily cap 15, German level A2 filter, freshness 48h.")
    analysis, _ = run_task("weekly_analysis", facts, WeeklyAnalysis,
                           system="You analyse a job search funnel and suggest concrete, small tuning changes.")
    text = (f"📊 <b>Weekly report</b>\n{e(analysis.summary)}\n\n" + stats_text() +
            (f"\n\n<b>What works</b>\n" + "\n".join(f"• {e(x)}" for x in analysis.what_works) if analysis.what_works else "") +
            (f"\n\n<b>Suggestions</b> (nothing changes until you say so)\n" + "\n".join(f"• {e(x)}" for x in analysis.suggestions)
             if analysis.suggestions else "") +
            f"\n\nNew companies: {len(new_comp)} · paused portals: {len(broken)}")
    notify.send(text)
    return text
