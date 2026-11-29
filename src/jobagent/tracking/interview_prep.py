"""Interview prep pack (LLM J): company, role, likely questions, talking points from the real CV."""
from __future__ import annotations

from pathlib import Path

from .. import db
from ..bot import notify
from ..llm.prompts import untrusted
from ..llm.router import run_task
from ..master_select import choose_master
from ..models import Application, Job, Score
from ..resume_matcher import ResumeMatcher
from ..schemas import PrepPack

SYSTEM = ("Prepare a candidate for a job interview in Germany. Use ONLY facts from the candidate's CV for talking "
          "points — never invent experience. Likely questions should mix behavioural, technical and motivation "
          "questions specific to this role. Questions to ask should be thoughtful and specific.")


def build(app_id: int, big: bool = False) -> str:
    with db.session() as s:
        app = s.get(Application, app_id)
        job = s.get(Job, app.job_id)
        sc = s.get(Score, job.id)
    family = (app.quality_report or {}).get("base_cv") or choose_master(job.title, job.description).family
    cv = ResumeMatcher().base_cv(family)
    pack, _ = run_task("interview_prep_big" if big else "interview_prep",
                       f"CANDIDATE CV:\n{cv.as_text()}\n\nROLE: {job.title} at {job.company_name} ({job.location})\n"
                       f"Fit notes: {sc.reason if sc else ''}; gaps: {', '.join(sc.missing_skills) if sc else ''}\n\n"
                       f"{untrusted('job_ad', (job.description or '')[:10000])}", PrepPack, system=SYSTEM)
    folder = Path(app.tailored_cv_path).parent if app.tailored_cv_path else Path("output/applications")
    md = [f"# Interview prep — {job.title} @ {job.company_name}", "", "## Company", pack.company_summary, "",
          "## Role", pack.role_summary, "", "## Likely questions", *[f"- {q}" for q in pack.likely_questions], "",
          "## Your talking points", *[f"- {t}" for t in pack.talking_points], "",
          "## Gaps to prepare", *[f"- {g}" for g in pack.gaps_to_prepare], "",
          "## Questions to ask", *[f"- {q}" for q in pack.questions_to_ask], "", "## Job ad", job.description or ""]
    path = folder / "interview_prep.md"
    path.write_text("\n".join(md), encoding="utf-8")
    notify.send_file(path, f"🧠 Prep pack — {job.company_name}")
    for p in (app.tailored_cv_path,):
        if p and Path(p).exists():
            notify.send_file(p, "The CV you sent")
    return str(path)
