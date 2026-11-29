"""EU CV style checks (local, no AI): bullets up to 23 words, no weak openings; German ads get German CVs."""
from jobagent import quality_gate


def test_style_notes_flag_long_bullets_and_weak_openings():
    cv = {"workExperience": [{"description": [
            "Built a Power BI sales dashboard used by 40 managers across 3 countries.",
            "Responsible for the weekly reporting of all KPIs to the management team.",
            "Designed and implemented an automated end to end ETL pipeline in Python and SQL that loads, cleans and validates "
            "data from six source systems every night for the finance team."]}],
          "customSections": {"x": {"items": [{"description": ["Verantwortlich für die Pflege der Stammdaten."]}]}}}
    notes = quality_gate.style_notes(cv)
    assert len(notes) == 2
    assert notes[0].startswith("style: 1 bullet over 23 words") and "“Designed and implemented an automated end" in notes[0]
    assert "weak opening" in notes[1] and "Responsible for" in notes[1] and "Verantwortlich für" in notes[1]
    assert quality_gate.style_notes({"workExperience": [{"description": ["Built a dashboard for 40 managers."]}]}) == []


def test_german_ad_gets_german_cv_even_without_a_stored_language(monkeypatch):
    from types import SimpleNamespace
    from jobagent import tailor
    seen = {}

    class RM:
        def base_cv(self, fam): return SimpleNamespace(resume_id="m", data={}, as_text=lambda: "")
        def upload_job(self, jd, master): raise RuntimeError("stop here")
    monkeypatch.setattr(tailor, "choose_master", lambda t, d: SimpleNamespace(family="analyst", reason=""))
    monkeypatch.setattr(tailor, "jd_for_rm", lambda job: seen.setdefault("lang", None) or "jd")
    job = SimpleNamespace(title="Datenanalyst (m/w/d)", language=None, company_name="ACME", id=1,
                          description="Wir suchen eine engagierte Persönlichkeit für unser Team in Berlin. Sie analysieren Daten mit SQL "
                                      "und Power BI, erstellen Berichte für das Controlling und arbeiten eng mit den Fachabteilungen zusammen.")
    real = tailor.detect_language
    monkeypatch.setattr(tailor, "detect_language", lambda text: seen.__setitem__("detected", real(text)) or seen["detected"])
    try:
        tailor.tailor_one(RM(), SimpleNamespace(quality_report={}), job, None)
    except RuntimeError:
        pass
    assert seen["detected"] == "de"
