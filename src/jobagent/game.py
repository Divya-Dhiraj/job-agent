"""Points, streaks, levels, quests and badges — to make applying a little more fun.

Everything is worked out from what the agent already records (applications, approvals, submissions, replies,
saved answers, documents), so nothing needs to be logged twice and past work counts too. `sync()` turns new
records into XP entries (each one only once, by key); `summary()` builds what the app and Telegram show.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlmodel import select

from . import config, db
from .models import Application, Event, XpEvent

TZ = ZoneInfo("Europe/Berlin")

# kind -> (points, counts as your own action for the daily goal / streak, plain words)
POINTS: dict[str, tuple[int, bool, str]] = {
    "prepared": (5, False, "CV + letter prepared"),
    "approve": (10, True, "Approved an application"),
    "skip": (2, True, "Reviewed and skipped a job"),
    "submit": (30, True, "Submitted an application"),
    "answer": (5, True, "Answered a form question"),
    "document": (5, True, "Added a document"),
    "german": (10, True, "Made a German CV"),
    "received": (20, False, "Confirmation email arrived"),
    "info_request": (15, False, "Company asked for more info"),
    "interview": (100, False, "Interview invitation 🎉"),
    "offer": (300, False, "Job offer 🏆"),
    "rejection": (10, False, "A 'no' — one step closer to a yes"),
    "follow_up_sent": (10, True, "Sent a follow-up"),
}

LEVELS = ["Fresh Starter", "Job Scout", "Applicant", "Go-Getter", "Pipeline Builder", "Interview Magnet",
          "Offer Hunter", "Career Pilot", "Hiring Legend"]

BADGES = [  # id, emoji, title, how
    ("first_approve", "✅", "First yes", "Approve your first application"),
    ("first_submit", "🚀", "Lift-off", "Submit your first application"),
    ("submit_5", "🖐", "High five", "Submit 5 applications"),
    ("submit_10", "🔟", "Perfect ten", "Submit 10 applications"),
    ("submit_25", "🏅", "Quarter century", "Submit 25 applications"),
    ("submit_50", "💯", "Unstoppable", "Submit 50 applications"),
    ("first_confirmed", "📬", "It landed", "Get your first confirmation email"),
    ("first_interview", "🎤", "On stage", "Get your first interview"),
    ("first_offer", "🏆", "The prize", "Get a job offer"),
    ("streak_3", "🔥", "Warming up", "Reach a 3-day streak"),
    ("streak_7", "⚡", "One whole week", "Reach a 7-day streak"),
    ("streak_30", "🌋", "Volcano", "Reach a 30-day streak"),
    ("german", "🇩🇪", "Auf Deutsch", "Make a German CV + Anschreiben"),
    ("answers_10", "💬", "Smooth talker", "Answer 10 form questions"),
    ("thick_skin", "🛡", "Thick skin", "Handle 5 rejections and keep going"),
]


def settings() -> dict:
    g = config.rules().get("game") or {}
    return {"daily_goal": int(g.get("daily_goal_xp", 30)), "rest_weekends": bool(g.get("rest_weekends", True))}


def _aware(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _found() -> list[tuple]:
    """Everything that should be worth XP right now: (key, kind, when, fallback when, application id).
    `when` None = no timestamp of its own: it counts now, or at `fallback` when scoring past work the first time."""
    out: list[tuple] = []
    with db.session() as s:
        for a in s.exec(select(Application)).all():
            qr = a.quality_report or {}
            if a.tailored_cv_path:
                out.append((f"prepared:{a.id}", "prepared", a.created_at, None, a.id))
            if qr.get("language") == "de" and a.tailored_cv_path:
                out.append((f"german:{a.id}", "german", None, a.created_at, a.id))
            if a.approved_at:
                out.append((f"approve:{a.id}", "approve", a.approved_at, None, a.id))
            if a.status == "skipped":
                out.append((f"skip:{a.id}", "skip", None, a.created_at, a.id))
            if a.applied_at:
                out.append((f"submit:{a.id}", "submit", a.applied_at, None, a.id))
            for label in (qr.get("form_answers") or {}):
                out.append((f"answer:{a.id}:{label[:80]}", "answer", None, a.approved_at or a.created_at, a.id))
        for ev in s.exec(select(Event)).all():
            if ev.type in POINTS:
                out.append((f"event:{ev.id}", ev.type, ev.at, None, ev.application_id))
    try:
        from .documents import all_docs
        out += [(f"document:{d.id}", "document", None, datetime.fromtimestamp(Path(d.path).stat().st_mtime, timezone.utc)
                 if Path(d.path).exists() else None, None) for d in all_docs()]
    except Exception:
        pass
    return out


def sync() -> list[XpEvent]:
    """Score anything new. Returns the new XP entries (for '+30 XP' celebrations)."""
    found = _found()
    new: list[XpEvent] = []
    with db.session() as s:
        have = set(s.exec(select(XpEvent.key)).all())
        first = not have   # scoring past work for the first time: date it when it happened, not today
        for key, kind, when, fallback, app_id in found:
            when = when or (fallback if first else None)
            if key in have:
                continue
            pts, own, _ = POINTS[kind]
            x = XpEvent(key=key, kind=kind, points=pts, own=own, at=_aware(when), application_id=app_id)
            s.add(x)
            have.add(key)
            new.append(x)
        if new:
            s.commit()
            for x in new:
                s.refresh(x)
    return new


def level_for(xp: int) -> dict:
    """Level n starts at 50·n·(n−1) XP: 0, 100, 300, 600, 1000, 1500…"""
    n = 1
    while 50 * (n + 1) * n <= xp:
        n += 1
    start, nxt = 50 * n * (n - 1), 50 * (n + 1) * n
    return {"level": n, "name": LEVELS[min(n - 1, len(LEVELS) - 1)], "xp_in_level": xp - start,
            "xp_for_next": nxt - start, "next_at": nxt}


def _day(dt: datetime) -> date:
    return _aware(dt).astimezone(TZ).date()


def streak_from(day_xp: dict[date, int], goal: int, today: date, rest_weekends: bool = True) -> dict:
    """Days in a row with the daily goal met. Weekends are rest days (they never break it; they count if you play).
    Today still open doesn't break it either — 'keep it alive' instead."""
    met = {d for d, xp in day_xp.items() if xp >= goal}

    def rest(d: date) -> bool:
        return rest_weekends and d.weekday() >= 5

    count, d = 0, today
    if d not in met:            # today isn't done yet: start counting from yesterday
        d -= timedelta(days=1)
    while True:
        if d in met:
            count += 1
        elif not rest(d):
            break
        d -= timedelta(days=1)
        if count == 0 and (today - d).days > 7:   # nothing recent
            break
        if (today - d).days > 3660:
            break
    best, run = 0, 0
    if met:
        d, end = min(met), today
        while d <= end:
            if d in met:
                run += 1
            elif not rest(d):
                run = 0
            best = max(best, run)
            d += timedelta(days=1)
    return {"days": count, "best": max(best, count), "today_done": today in met, "at_risk": today not in met and count > 0}


def summary(now: datetime | None = None) -> dict:
    sync()
    now = _aware(now)
    today = _day(now)
    st = settings()
    with db.session() as s:
        xs = s.exec(select(XpEvent).order_by(XpEvent.at)).all()
        statuses = [a.status for a in s.exec(select(Application)).all()]
    total = sum(x.points for x in xs)
    day_xp: dict[date, int] = {}
    for x in xs:
        if x.own:
            day_xp[_day(x.at)] = day_xp.get(_day(x.at), 0) + x.points
    today_all = sum(x.points for x in xs if _day(x.at) == today)
    today_own = day_xp.get(today, 0)
    streak = streak_from(day_xp, st["daily_goal"], today, st["rest_weekends"])
    kinds_today = [x.kind for x in xs if _day(x.at) == today]
    count = lambda k: sum(1 for x in xs if x.kind == k)  # noqa: E731

    quests = [
        {"id": "review", "title": "Review 3 applications", "emoji": "📋",
         "done": min(3, kinds_today.count("approve") + kinds_today.count("skip")), "goal": 3},
        {"id": "submit", "title": "Submit 1 application", "emoji": "🚀", "done": min(1, kinds_today.count("submit")), "goal": 1},
        {"id": "xp", "title": f"Earn {max(50, st['daily_goal'])} XP", "emoji": "⭐",
         "done": min(max(50, st["daily_goal"]), today_all), "goal": max(50, st["daily_goal"])},
    ]
    rejections = count("rejection")
    earned = {
        "first_approve": count("approve") >= 1, "first_submit": count("submit") >= 1, "submit_5": count("submit") >= 5,
        "submit_10": count("submit") >= 10, "submit_25": count("submit") >= 25, "submit_50": count("submit") >= 50,
        "first_confirmed": count("received") >= 1 or any(x in statuses for x in ("received", "interview", "offer")),
        "first_interview": count("interview") >= 1 or "interview" in statuses,
        "first_offer": count("offer") >= 1 or "offer" in statuses,
        "streak_3": streak["best"] >= 3, "streak_7": streak["best"] >= 7, "streak_30": streak["best"] >= 30,
        "german": count("german") >= 1, "answers_10": count("answer") >= 10, "thick_skin": rejections >= 5,
    }
    badges = [{"id": b, "emoji": em, "title": t, "how": how, "earned": earned.get(b, False)} for b, em, t, how in BADGES]
    week = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        week.append({"date": d.isoformat(), "dow": d.strftime("%a")[:2], "xp": day_xp.get(d, 0),
                     "met": day_xp.get(d, 0) >= st["daily_goal"], "rest": st["rest_weekends"] and d.weekday() >= 5,
                     "today": d == today})
    recent = [{"id": x.id, "own": x.own, "kind": x.kind, "points": x.points, "label": POINTS[x.kind][2], "at": _aware(x.at).isoformat(),
               "application_id": x.application_id} for x in sorted(xs, key=lambda x: x.at, reverse=True)[:12]]
    return {"xp": total, "today_xp": today_all, "today_own_xp": today_own, "daily_goal": st["daily_goal"],
            "goal_done": today_own >= st["daily_goal"], "streak": streak, "level": level_for(total),
            "quests": quests, "badges": badges, "week": week, "recent": recent,
            "last_id": max((x.id for x in xs), default=0), "points": {k: v[0] for k, v in POINTS.items()}}


def line() -> str:
    """One short line for Telegram messages: 🔥 4-day streak · ⭐ 20/30 XP today · Level 3."""
    try:
        g = summary()
    except Exception:
        return ""
    st = g["streak"]
    fire = f"🔥 {st['days']}-day streak" if st["days"] else "🔥 start a streak today"
    goal = "✅ daily goal done" if g["goal_done"] else f"⭐ {g['today_own_xp']}/{g['daily_goal']} XP today"
    return f"{fire} · {goal} · Lv {g['level']['level']} {g['level']['name']}"
