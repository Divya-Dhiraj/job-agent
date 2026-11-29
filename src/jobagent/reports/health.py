"""Health alerts (spec Stage 8) and daily SQLite backups."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from sqlmodel import func, select

from .. import config, db
from ..bot import notify
from ..models import Company, Run

SOURCES = ("arbeitsagentur", "jobspy_linkedin", "jobspy_indeed", "jobspy_glassdoor", "jobspy_google", "portal_jobs")


def check_after_run(run: Run) -> list[str]:
    issues: list[str] = []
    with db.session() as s:
        prev = s.exec(select(Run).where(Run.id < run.id, Run.finished.is_not(None)).order_by(Run.id.desc())).first()
        active = s.exec(select(func.count()).select_from(Company).where(Company.status == "active")).one()
    cur = run.per_source_counts or {}
    for src in SOURCES:
        if src in cur and cur.get(src) == 0 and prev and (prev.per_source_counts or {}).get(src) == 0:
            issues.append(f"{src} returned 0 jobs two runs in a row")
    if any(e.get("stage") == "run" for e in run.errors or []):
        issues.append("the run failed: " + next(str(e.get("error")) for e in run.errors if e.get("stage") == "run")[:200])
    quota = [e for e in run.errors or [] if "quota" in str(e).lower() or "rate limit" in str(e).lower() or "usage limit" in str(e).lower()]
    if quota:
        issues.append(f"LLM quota/rate limits hit {len(quota)}×")
    if active < 200:
        issues.append(f"only {active} active portals (target 200)")
    free_gb = shutil.disk_usage(config.ROOT).free / 1e9
    if free_gb < 5:
        issues.append(f"low disk: {free_gb:.1f} GB free")
    if issues:
        notify.alert("Health: " + " · ".join(issues))
    return issues


def backup(keep: int | None = None) -> Path:
    keep = keep or config.rules()["output"]["backups_keep"]
    dest_dir = config.DATA_DIR / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"jobagent_{datetime.now():%Y%m%d_%H%M}.db"
    src = sqlite3.connect(config.DB_PATH)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close(); dst.close()
    for old in sorted(dest_dir.glob("jobagent_*.db"))[:-keep]:
        old.unlink()
    return dest
