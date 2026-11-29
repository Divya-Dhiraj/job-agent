"""A throw-away copy of Job Agent with fake data, for clicking through every screen safely.

    uv run python tests/e2e/sandbox.py <folder>      # builds it
    JOBAGENT_ROOT=<folder> JOBAGENT_SANDBOX=1 JOBAGENT_PORT=8799 uv run uvicorn jobagent.ui.server:app --port 8799

JOBAGENT_SANDBOX hides every Keychain secret (no Gmail, Gemini, Telegram) and Resume Matcher points at a closed
port, so nothing real can be sent, filled or changed.
"""
from __future__ import annotations

import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def build(root: Path) -> None:
    db_file = root / "data" / "jobagent.db"
    if root.exists():   # reset in place: a running sandbox server keeps the same database file
        for child in root.iterdir():
            if child.name != "data":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        if db_file.exists():
            import sqlite3
            con = sqlite3.connect(db_file)
            for (name,) in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'").fetchall():
                con.execute(f'drop table if exists "{name}"')
            con.commit(); con.close()
    for d in ("config", "profile/documents", "data", "output/applications"):
        (root / d).mkdir(parents=True, exist_ok=True)
    # shared config from the repo; personal config = the tests' made-up person (never the real user's settings)
    personal = {f.name: f for f in (REPO / "tests" / "fixtures" / "config").glob("*.yaml") if f.name != "answer_bank.yaml"}
    shared = {f.name: f for f in (REPO / "config").glob("*.yaml") if f.name not in personal
              and f.name not in ("profiles.yaml", "machine.yaml", "remote.yaml")}
    for f in [*shared.values(), *personal.values()]:
        text = f.read_text(encoding="utf-8")
        if f.name == "resume_matcher.yaml":
            text = text.replace("http://localhost:8000", "http://127.0.0.1:9").replace("http://localhost:3000", "http://127.0.0.1:9")
        (root / "config" / f.name).write_text(text, encoding="utf-8")
    (root / "profile" / "answer_bank.yaml").write_text(
        "phone: '+49 000 000000'\ncity: Berlin\nwork_permit: EU Blue Card\nneeds_visa_sponsorship: false\n"
        "earliest_start: immediately\nnotice_period: none\nsalary:\n  expected_eur_gross_year: 60000\n"
        "willing_to_relocate: true\ncustom:\n  Notice period: none\n", encoding="utf-8")
    pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    (root / "profile" / "documents" / "Degree_certificate.pdf").write_bytes(pdf)

    import os
    os.environ["JOBAGENT_ROOT"] = str(root)
    os.environ["JOBAGENT_SANDBOX"] = "1"
    sys.path.insert(0, str(REPO / "src"))
    from jobagent import db
    from jobagent.models import Application, Event, Job, JobExtract, RecentView, Run, Score
    db.init_db()
    now = datetime.now(timezone.utc)
    jobs = [  # title, company, url, status, score, app status, channel, extras
        ("Data Analyst (m/w/d)", "Northwind Analytics", "https://www.linkedin.com/jobs/view/1000001", "awaiting_approval", 92, "awaiting_approval", "pack", {}),
        ("BI Developer Power BI", "Contoso GmbH", "mailto:jobs@contoso.example", "awaiting_approval", 84, "awaiting_approval", "email", {}),
        ("Business Analyst", "Fabrikam AG", "https://www.linkedin.com/jobs/view/1000003", "approved", 88, "approved", "pack", {}),
        ("Junior Data Scientist", "Tailspin Labs", "https://www.linkedin.com/jobs/view/1000004", "qa_failed", 75, "qa_failed", "pack",
         {"hard_fail": ["no cover letter generated"]}),
        ("Analytics Engineer", "Litware Inc", "https://www.linkedin.com/jobs/view/1000005", "queued", 81, "queued", None, {}),
        ("Reporting Analyst", "Adventure Works", "https://www.linkedin.com/jobs/view/1000006", "submitted", 79, "submitted", "pack", {}),
        ("Data Engineer", "Wide World Importers", "https://www.linkedin.com/jobs/view/1000007", "received", 86, "received", "pack", {}),
        ("Product Analyst", "Proseware", "https://www.linkedin.com/jobs/view/1000008", "scored", 77, None, None, {}),
        ("Office Manager", "Coho Winery", "https://www.linkedin.com/jobs/view/1000009", "filtered_out", None, None, None, {}),
    ]
    real_ad = ("Northwind Analytics helps 300 retailers understand their sales.\n\n**What you'll do:**\n"
               "* Build Power BI dashboards for finance and sales\n* Write SQL to model revenue and churn\n"
               "* Define KPIs with stakeholders in 4 countries\n\n**What you bring**\n- 2+ years as a data analyst\n"
               "- Strong SQL and Power BI\n- Fluent English\n\nNice to have\n- dbt\n\nWhat we offer\n- 30 days holiday\n")
    with db.session() as s:
        s.add(Run(trigger="schedule", started=now - timedelta(hours=3), finished=now - timedelta(hours=2),
                  per_source_counts={"collected": 12000, "new": 420, "kept": 60, "scored": 55, "tailored": 6, "queued": 6}, errors=[]))
        for i, (title, company, url, jstatus, score, astatus, channel, extra) in enumerate(jobs, 1):
            j = Job(title=title, company_name=company, url=url, source="jobspy_linkedin", source_job_id=f"sb{i}", dedupe_key=f"sb{i}",
                    location="Berlin, Germany", status=jstatus, posted_at=now - timedelta(days=i),
                    description=real_ad if i == 1 else f"{company} is hiring a {title}. SQL, Power BI, stakeholders. Send applications to jobs@contoso.example" if channel == "email" else f"{company} is hiring a {title}. SQL, Python, Power BI.",
                    filter_reason="title doesn't match your roles" if jstatus == "filtered_out" else None)
            s.add(j); s.commit(); s.refresh(j)
            if i == 1:
                s.add(JobExtract(job_id=j.id, seniority="mid", years_exp=2, english_required=True,
                                 must_have=["SQL", "Power BI", "dbt"], nice_to_have=["dbt"]))
            if score:
                s.add(Score(job_id=j.id, score=score, tier="A" if score >= 85 else "B", matched_skills=["SQL", "Power BI"],
                            missing_skills=["dbt"], reason=f"[analyst CV] Strong SQL and Power BI match for {title}."))
            if astatus:
                folder = root / "output" / "applications" / f"{company.replace(' ', '_')}"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "CV.pdf").write_bytes(pdf); (folder / "Letter.pdf").write_bytes(pdf)
                (folder / "letter.txt").write_text("Dear Hiring Team, …", encoding="utf-8")
                qr = {"passed": astatus != "qa_failed", "warnings": ["not in your CV: dbt, Looker"] if i == 1 else [],
                      "base_cv": "analyst", "language": "en", "options": {"language": "en", "style": "nudge", "stretch": "conservative"},
                      **extra}
                a = Application(job_id=j.id, status=astatus, channel=channel, tailored_cv_path=str(folder / "CV.pdf") if astatus != "queued" else None,
                                letter_path=str(folder / "Letter.pdf") if astatus != "queued" else None, quality_report=qr,
                                applied_at=now - timedelta(days=2) if astatus in ("submitted", "received") else None,
                                follow_up_due=now + timedelta(days=12) if astatus in ("submitted", "received") else None,
                                created_at=now - timedelta(hours=i))
                s.add(a); s.commit(); s.refresh(a)
                if astatus == "received":
                    s.add(Event(application_id=a.id, type="received", summary="Confirmation that the application arrived."))
                s.add(RecentView(job_id=j.id, application_id=a.id, action="opened", at=now - timedelta(minutes=10 * i)))
        s.commit()
    print(f"sandbox ready: {root}")


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())
