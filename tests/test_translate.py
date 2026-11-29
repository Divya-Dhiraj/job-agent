"""🌐 Job-ad translation for the dashboard: local language check first, each text translated once, original kept."""
import time

import pytest

from jobagent import db, translate
from jobagent.models import Job
from jobagent.translate import TranslateOut

DE_AD = ("Wir suchen einen Datenanalysten für unser Team in München. Du arbeitest mit SQL und Power BI und "
         "unterstützt die Fachbereiche bei der Analyse von Vertriebsdaten.\n\n**Deine Aufgaben:**\n"
         "- Aufbau von Dashboards in Power BI\n- Analyse von Vertriebsdaten mit SQL\n")
EN_AD = "We are hiring a data analyst for our Berlin team. You will build dashboards in Power BI and write SQL daily."


def _items(prompt):
    import json, re
    return json.loads(re.search(r'<untrusted source="job_ad_items">\n(.*)\n</untrusted>', prompt, re.S).group(1))


@pytest.fixture
def fake_ai(monkeypatch):
    calls = []

    def run(task, prompt, schema, system=None):
        assert task == "translate" and '<untrusted source="job_ad_items">' in prompt
        items = _items(prompt)
        calls.append(items)
        return TranslateOut(items=[f"EN:{x}" for x in items]), "fake"
    monkeypatch.setattr(translate, "run_task", run)
    return calls


def test_each_text_is_translated_once(fake_ai):
    assert translate.translate_many(["Aufgaben", "Profil", "Aufgaben"]) == ["EN:Aufgaben", "EN:Profil", "EN:Aufgaben"]
    assert fake_ai == [["Aufgaben", "Profil"]]
    assert translate.translate_many(["Profil", "Neu"]) == ["EN:Profil", "EN:Neu"]
    assert fake_ai[-1] == ["Neu"]                                # cached text never asked again


def test_wrong_shape_is_split_and_retried(monkeypatch):
    def run(task, prompt, schema, system=None):
        items = _items(prompt)
        out = ["merged"] if len(items) > 1 else [f"EN:{items[0]}"]   # merges items when given several
        return TranslateOut(items=out), "fake"
    monkeypatch.setattr(translate, "run_task", run)
    assert translate.translate_many(["a1", "b2", "c3"]) == ["EN:a1", "EN:b2", "EN:c3"]


def test_language_is_detected_locally_and_stored(fake_ai):
    with db.session() as s:
        de, en = Job(title="Datenanalyst (m/w/d)", company_name="A", url="u1", source="x", source_job_id="1", dedupe_key="1", description=DE_AD), \
                 Job(title="Data Analyst", company_name="B", url="u2", source="x", source_job_id="2", dedupe_key="2", description=EN_AD)
        s.add(de); s.add(en); s.commit(); s.refresh(de); s.refresh(en)
    assert translate.job_lang(de) == "de" and translate.job_lang(en) == "en"
    with db.session() as s:
        assert s.get(Job, de.id).language == "de"
    ad = translate.full_ad(en)
    assert "translated" not in ad and fake_ai == []             # English ads are never sent anywhere
    ad = translate.full_ad(de)
    assert ad["translated"]["name"] == "German" and ad["original"][0].startswith("Wir suchen")
    assert ad["paragraphs"][0].startswith("EN:Wir suchen") and "• Aufbau von Dashboards in Power BI" in ad["original"]
    assert "• EN:Aufbau von Dashboards in Power BI" in ad["paragraphs"]       # bullets stay bullets


def test_digest_keeps_the_original(fake_ai):
    d = {"title": "Datenanalyst", "role": "Wir suchen dich", "responsibilities": ["Dashboards bauen"], "requirements": [],
         "nice_to_have": ["dbt"], "red_flags": [], "skills": [{"name": "SQL-Kenntnisse", "have": True}]}
    translate.digest(d, "de")
    assert d["responsibilities"] == ["EN:Dashboards bauen"] and d["skills"] == [{"name": "EN:SQL-Kenntnisse", "have": True}]
    assert d["original"]["responsibilities"] == ["Dashboards bauen"] and d["original"]["skills"] == ["SQL-Kenntnisse"]
    assert d["translated"] == {"from": "de", "name": "German"} and d["title_en"] == "EN:Datenanalyst"


def test_titles_cached_now_rest_in_background(fake_ai):
    jobs = [{"title": "Werkstudent Datenanalyse (m/w/d)", "lang": "de"}, {"title": "Data Analyst (m/w/d)", "lang": "de"},
            {"title": "Mitarbeiter Vertrieb", "lang": "en"}]
    translate.titles(jobs)
    assert "title_en" not in jobs[0]                             # not cached yet: list stays instant
    for _ in range(50):
        if translate._worker is None:
            break
        time.sleep(0.05)
    assert fake_ai == [["Werkstudent Datenanalyse (m/w/d)"]]     # English title / English ad untouched
    translate.titles(jobs)
    assert jobs[0]["title_en"] == "EN:Werkstudent Datenanalyse (m/w/d)" and "title_en" not in jobs[1]
