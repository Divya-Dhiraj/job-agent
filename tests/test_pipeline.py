from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import select

from jobagent import db, filters
from jobagent.apply.routing import application_email, channel_for
from jobagent.dedupe import ingest, make_dedupe_key
from jobagent.models import Application, Job, Score
from jobagent.quality_gate import keyword_coverage, pdf_pages
from jobagent.schemas import RawJob
from jobagent.sources.gmail_alerts import parse_message


@pytest.fixture
def b2_threshold(monkeypatch):
    """These tests check the B2 rule itself, whatever the user's own setting is."""
    from jobagent import config
    real = config.rules()
    rules = {**real, "language": {**real["language"], "reject_if_german_required_at_least": "B2", "german_level": "A2"}}
    monkeypatch.setattr(config, "rules", lambda: rules)

NOW = datetime.now(timezone.utc)


# ---------------------------------------------------------------- filters

@pytest.mark.parametrize("title,keep", [
    ("Data Analyst (m/w/d)", True), ("Werkstudent Data Analytics (m/w/d)", False),
    ("Praktikum Business Intelligence", False), ("Head of Data", False), ("Lead Data Scientist", False),
    ("Machine Learning Engineer", True), ("Softwareentwickler Python (w/m/d)", True),
    ("Vertriebsmitarbeiter Innendienst", False), ("Senior Business Analyst", True),
    ("Masterarbeit im Bereich KI", False), ("Backend Engineer (Java)", True),
])
def test_title_rules(title, keep):
    v = filters.prefilter(title, "Example GmbH", "Berlin, Deutschland", None, NOW)
    assert v.keep is keep, v.reason


def test_location_freshness_agency():
    assert not filters.prefilter("Data Analyst", "X GmbH", "Paris, France", None, NOW).keep
    assert filters.prefilter("Data Analyst", "X GmbH", "Remote - Europe", "remote", NOW).keep
    assert not filters.prefilter("Data Analyst", "X GmbH", "Berlin", None, NOW - timedelta(days=5)).keep
    assert not filters.prefilter("Data Analyst", "Hays AG", "München", None, NOW).keep


@pytest.mark.parametrize("text,lang,keep", [
    ("We need fluent German and English skills.", "en", False),
    ("Sehr gute Deutschkenntnisse in Wort und Schrift setzen wir voraus.", "de", False),
    ("Verhandlungssichere Deutschkenntnisse", "de", False),
    ("Our working language is English. German is a plus.", "en", True),
    ("Fluent English required; German is nice to have.", "en", True),
    ("Du arbeitest in einem internationalen Team, Arbeitssprache ist Englisch.", "de", True),
    ("Du analysierst Daten mit SQL und Power BI und berichtest an das Management.", "de", False),
])
def test_german_level_filter(text, lang, keep, b2_threshold):
    assert filters.language_filter(text, lang).keep is keep


def test_german_none_keeps_everything(monkeypatch):
    from jobagent import config
    real = config.rules()
    monkeypatch.setattr(config, "rules", lambda: {**real, "language": {**real["language"], "reject_if_german_required_at_least": None}})
    assert filters.language_filter("Verhandlungssichere Deutschkenntnisse (C1)", "de", "C1").keep


def test_extracted_level_overrides(b2_threshold):
    assert not filters.language_filter("English JD", "en", "C1").keep
    assert filters.language_filter("English JD", "en", "none").keep


def test_language_detection():
    assert filters.detect_language("We are looking for a data analyst to join our growing analytics team in Berlin.") == "en"
    assert filters.detect_language("Wir suchen eine engagierte Datenanalystin für unser wachsendes Team in Hamburg.") == "de"


# ---------------------------------------------------------------- dedupe

def raw(source, sid, company="ACME GmbH", title="Data Analyst (m/w/d)", loc="Berlin", url=None, desc=None):
    return RawJob(source=source, source_job_id=sid, company_name=company, title=title,
                  url=url or f"https://{source}.example/{sid}", location=loc, description=desc, posted_at=NOW)


def test_same_job_from_three_sources_appears_once():
    jobs = [raw("jobspy_linkedin", "l1", title="Data Analyst (f/m/d)", loc="Berlin, Germany"),
            raw("arbeitsagentur", "ba1", company="ACME", loc="Berlin, Deutschland"),
            raw("greenhouse", "gh1", url="https://boards.greenhouse.io/acme/jobs/1")]
    with db.session() as s:
        new, seen, merged = ingest(s, jobs)
        assert len(new) == 1 and merged == 2
        assert new[0].source == "greenhouse"          # company portal is canonical
        assert s.exec(select(Job).where(Job.merged_into == new[0].id)).all()
    with db.session() as s:                            # next run: nothing new
        new2, seen2, _ = ingest(s, jobs)
        assert new2 == [] and seen2 == 3


def test_different_jobs_stay_separate():
    with db.session() as s:
        new, _, _ = ingest(s, [raw("greenhouse", "1"), raw("greenhouse", "2", title="Data Engineer"),
                               raw("greenhouse", "3", loc="Munich")])
    assert len(new) == 3


def test_dedupe_key_normalises():
    assert make_dedupe_key("ACME GmbH", "Data Analyst (m/w/d)", "München, Bayern") == \
           make_dedupe_key("Acme", "Data Analyst (w/m/d)", "Muenchen".replace("ue", "ü"))


# ---------------------------------------------------------------- routing / gate / alerts

def test_channel_routing():
    assert channel_for("https://www.linkedin.com/jobs/view/1", None, "jobspy_linkedin").kind == "pack"
    assert channel_for("https://acme.wd3.myworkdayjobs.com/x/job/1", None, "workday").kind == "pack"
    assert channel_for("https://jobs.lever.co/acme/123", None, "lever").kind == "form"
    assert channel_for("https://acme.de/jobs/1", "Bitte senden Sie Ihre Bewerbung an jobs@acme.de", "jsonld").detail == "jobs@acme.de"
    assert channel_for("https://acme.de/jobs/1", "Datenschutz: datenschutz@acme.de", "jsonld").kind == "pack"
    assert application_email(None, "mailto:hr@acme.de?subject=x") == "hr@acme.de"


def test_keyword_coverage_counts_only_supported_terms():
    cov, ach = keyword_coverage(["SQL", "Power BI", "Kubernetes"], "Built SQL models in Power BI", "SQL, Power BI, Python")
    assert round(cov, 2) == 0.67 and ach == 1.0


def test_pdf_pages():
    fake = b"%PDF-1.7\n1 0 obj << /Type /Pages >>\n2 0 obj << /Type /Page >>\n3 0 obj << /Type /Page >>"
    assert pdf_pages(fake) == 2 and pdf_pages(b"not a pdf") == 0


def test_alert_email_parsing():
    html = ('<a href="https://www.stepstone.de/stellenangebote--Data-Analyst-Berlin-ACME--123.html?utm=x">'
            'Data Analyst (m/w/d)<br>ACME GmbH</a><a href="https://www.linkedin.com/comm/jobs/view/987?ref=1">ML Engineer · Beta AG</a>'
            '<a href="https://example.com/unsubscribe">Abmelden</a>')
    jobs = parse_message(html)
    assert [(j.title, j.company_name) for j in jobs] == [("Data Analyst (m/w/d)", "ACME GmbH"), ("ML Engineer", "Beta AG")]


# ---------------------------------------------------------------- queue, excel, lock

def _queue_with(monkeypatch, skip_in_progress):
    from jobagent import config, scoring
    rules = dict(config.rules())
    rules["caps"] = {"daily_applications": 3, "per_company_per_30_days": 2, "skip_companies_in_progress": skip_in_progress}
    monkeypatch.setattr(config, "rules", lambda: rules)
    with db.session() as s:
        for i, (comp, score) in enumerate([("A1", 95), ("A1", 93), ("A1", 91), ("B2", 75), ("C3", 60)]):
            j = Job(company_name=comp, title=f"Data Analyst {i}", url=f"u{i}", source="greenhouse", status="scored")
            s.add(j); s.commit(); s.refresh(j)
            s.add(Score(job_id=j.id, score=score, tier=scoring.tier_for(score))); s.commit()
        return [j.company_name for j, _ in scoring.build_queue(s)]


def test_queue_one_role_per_company_in_progress(monkeypatch):
    assert _queue_with(monkeypatch, True) == ["A1", "B2"]          # 2nd A1 role skipped: A1 already in progress; C never queued


def test_queue_cooldown_without_in_progress_rule(monkeypatch):
    assert _queue_with(monkeypatch, False) == ["A1", "A1", "B2"]   # 3rd A1 blocked by the 2-per-30-days cooldown


def test_excel_export_roundtrips_notes(tmp_path):
    from openpyxl import load_workbook
    from jobagent.reports.excel_export import export
    with db.session() as s:
        j = Job(company_name="ACME", title="Data Analyst", url="https://x", source="greenhouse", status="applied")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="applied", channel="email", applied_at=NOW)
        s.add(a); s.commit(); s.refresh(a)
    path = tmp_path / "Job_Tracker.xlsx"
    export(path)
    wb = load_workbook(path)
    assert wb.sheetnames == ["New jobs", "Applications", "Companies", "Daily stats"]
    ws = wb["Applications"]
    head = [c.value for c in ws[1]]
    ws.cell(row=2, column=head.index("My notes") + 1, value="called HR on Monday")
    wb.save(path)
    export(path)   # re-export must keep the note
    ws = load_workbook(path)["Applications"]
    assert ws.cell(row=2, column=head.index("My notes") + 1).value == "called HR on Monday"


def test_run_lock_is_exclusive(tmp_path, monkeypatch):
    from jobagent import orchestrator
    monkeypatch.setattr(orchestrator, "LOCK_PATH", tmp_path / "run.lock")
    with orchestrator.run_lock():
        with pytest.raises(orchestrator.RunInProgress):
            with orchestrator.run_lock():
                pass


def test_sap_and_student_titles():
    assert not filters.prefilter("Senior SAP HCM Payroll Consultant", "X", "Berlin", None, NOW).keep
    assert filters.prefilter("SAP BW/4HANA Consultant (m/w/d)", "X", "Berlin", None, NOW).keep
    assert not filters.prefilter("Bachelor angewandte Mathematik & Data Science", "X", "Berlin", None, NOW).keep


def test_slow_hosts_get_longer_delay():
    from jobagent.sources.http import PoliteClient
    c = PoliteClient(per_host_delay=0.5)
    assert c._delay_for("ag.wd3.myworkdayjobs.com") == 6.0 and c._delay_for("api.lever.co") == 0.5


def test_coverage_handles_sentence_requirements():
    cov, _ = keyword_coverage(
        ["Degree in Informatics, Computer Science, or a related field", "Hands-on experience with PyTorch and LangChain",
         "Experience with Kubernetes and Terraform"],
        "M.Sc. Computer Science, University of Musterstadt. Built agents with LangGraph and LangChain; PyTorch YOLOv8.", "")
    assert round(cov, 2) == 0.67


def test_workday_tenants_share_one_pace():
    from jobagent.sources.http import PoliteClient
    assert PoliteClient._pace_key("ag.wd3.myworkdayjobs.com") == PoliteClient._pace_key("db.wd3.myworkdayjobs.com")
