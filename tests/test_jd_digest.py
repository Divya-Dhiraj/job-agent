"""📝 JD at a glance — local parsing of job ads (no AI)."""
from types import SimpleNamespace as NS

from jobagent import jd_digest

EN_AD = """About us
We are a fast-growing fintech in Berlin.

**What you'll do:**
* Build and maintain Power BI dashboards for the finance and sales teams across 4 countries in Europe
* Write SQL to model revenue and churn data
* Work with stakeholders to define KPIs

**What you bring**
- 2+ years as a data analyst
- Strong SQL and Python
- Fluent English

Nice to have
- dbt
- German B1

What we offer
- 30 days holiday
- Free lunch
"""

DE_AD = """Als Data Analyst (m/w/d) gestaltest du unser Reporting aktiv mit.

### **Deine Aufgaben:**
- Aufbau und Pflege von Dashboards in Power BI
- Analyse von Vertriebsdaten mit SQL
- Abstimmung mit den Fachbereichen

### **Dein Profil:**
- Studium der Wirtschaftsinformatik oder vergleichbar
- Sehr gute SQL-Kenntnisse

### **Das bieten wir:**
- Hybrides Arbeiten
"""


def job(desc, **kw):
    return NS(id=1, title="Data Analyst", company_name="Acme", description=desc, location="Berlin, Germany",
              remote_type=kw.get("remote_type"))


def test_english_sections_and_benefits_skipped():
    sec = jd_digest.sections(EN_AD)
    assert len(sec["resp"]) == 3 and sec["resp"][1] == "Write SQL to model revenue and churn data"
    assert "Strong SQL and Python" in sec["req"]
    assert sec["nice"] == ["dbt", "German B1"]
    assert not any("holiday" in x for x in sec["resp"] + sec["req"] + sec["nice"])


def test_german_sections():
    d = jd_digest.build(job(DE_AD), allow_ai=False)
    assert d["responsibilities"][0] == "Aufbau und Pflege von Dashboards in Power BI"
    assert "Sehr gute SQL-Kenntnisse" in d["requirements"]
    assert not any("Hybrides" in x for x in d["responsibilities"] + d["requirements"])
    assert d["role"].startswith("Als Data Analyst")


def test_shorten_keeps_front_and_marks_cut():
    long = "Build and maintain Power BI dashboards for the finance and sales teams across 4 countries in Europe and Asia"
    out = jd_digest.shorten(long)
    assert out.startswith("Build and maintain Power BI dashboards") and out.endswith("…")
    assert len(out.split()) <= jd_digest.MAX_WORDS
    assert jd_digest.shorten("Write SQL.") == "Write SQL"


def test_plain_lines_are_items_not_headings():
    ad = "Requirements\nStrong programming skills in Python\nExperience with dbt\nNice to have\nAirflow\n"
    sec = jd_digest.sections(ad)
    assert sec["req"] == ["Strong programming skills in Python", "Experience with dbt"]
    assert sec["nice"] == ["Airflow"]


def test_skills_marked_from_match_and_facts():
    ex = NS(must_have=["SQL", "Power BI", "Golang"], nice_to_have=["dbt"], seniority="mid", years_exp=2.0,
            german_level_required="B1", english_required=True, salary_min=55000, salary_max=65000)
    sc = NS(matched_skills=["SQL", "Power BI"], missing_skills=["Golang"], red_flags=[])
    d = jd_digest.build(job(EN_AD, remote_type="hybrid"), ex, sc, allow_ai=False)
    assert [(s["name"], s["have"]) for s in d["skills"]] == [("SQL", True), ("Power BI", True), ("Golang", False)]
    assert d["facts"] == ["Mid", "2+ yrs", "German B1", "English", "€55–65k", "Hybrid", "Berlin"]


def test_unstructured_ad_asks_ai_once(monkeypatch):
    calls = []
    monkeypatch.setattr(jd_digest, "_ai", lambda j: calls.append(1) or jd_digest.JDDigestOut(
        role="Analyst for the sales team", responsibilities=["Build reports", "Clean data"]))
    flat = "We are a company. " * 60
    d = jd_digest.build(job(flat))
    assert calls == [1] and d["source"] == "ai" and d["responsibilities"] == ["Build reports", "Clean data"]
    d2 = jd_digest.build(job(EN_AD))
    assert calls == [1] and d2["source"] == "local"     # structured ads never call the AI


def test_missing_skill_not_listed_twice():
    long = "Mehrjährige Berufserfahrung als Analytics Engineer, BI Developer oder Data Engineer"
    out = jd_digest.skills([long, "SQL"], ["SQL"], [long])
    assert [s["have"] for s in out] == [False, True] and len(out) == 2
