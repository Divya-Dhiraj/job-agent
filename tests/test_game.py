"""Points, streaks, levels: worked out from what the agent records, each thing scored once."""
from datetime import date, datetime, timedelta, timezone

import pytest

from jobagent import db, game
from jobagent.models import Application, Event, Job


@pytest.fixture(autouse=True)
def no_real_documents(monkeypatch):
    """Never count the user's real documents library in these tests."""
    from jobagent import documents
    monkeypatch.setattr(documents, "all_docs", lambda: [])


def _app(s, status="awaiting_approval", **kw):
    j = Job(title="Data Analyst", company_name="ACME", url="https://x/1", source="t")
    s.add(j); s.commit(); s.refresh(j)
    a = Application(job_id=j.id, status=status, tailored_cv_path="/tmp/cv.pdf", **kw)
    s.add(a); s.commit(); s.refresh(a)
    return a


def test_levels():
    assert game.level_for(0)["level"] == 1
    assert game.level_for(99)["level"] == 1
    assert game.level_for(100)["level"] == 2
    assert game.level_for(300) == {"level": 3, "name": game.LEVELS[2], "xp_in_level": 0, "xp_for_next": 300, "next_at": 600}


def test_streak_rest_weekends_and_open_today():
    mon = date(2026, 11, 23)                     # a Monday
    fri, thu = mon - timedelta(days=3), mon - timedelta(days=4)
    xp = {thu: 30, fri: 40}
    st = game.streak_from(xp, 30, mon)           # weekend rested, Monday not done yet → still alive
    assert st["days"] == 2 and st["at_risk"] and not st["today_done"]
    st = game.streak_from({**xp, mon: 30}, 30, mon)
    assert st["days"] == 3 and st["today_done"] and st["best"] == 3
    assert game.streak_from({thu: 30}, 30, mon)["days"] == 0          # Friday missed → broken
    assert game.streak_from({fri: 10}, 30, mon)["days"] == 0          # goal not met
    assert game.streak_from(xp, 30, mon, rest_weekends=False)["days"] == 0


def test_sync_scores_once_and_summary():
    now = datetime.now(timezone.utc)
    with db.session() as s:
        a = _app(s, status="submitted", approved_at=now, applied_at=now,
                 quality_report={"language": "de", "form_answers": {"Why us?": "…"}})
        _app(s, status="skipped")
        s.add(Event(application_id=a.id, type="interview", at=now)); s.commit()
    new = game.sync()
    kinds = sorted(x.kind for x in new)
    assert kinds == sorted(["prepared", "prepared", "german", "approve", "skip", "submit", "answer", "interview"])
    assert game.sync() == []                                          # nothing twice
    g = game.summary()
    assert g["xp"] == 5 + 5 + 10 + 10 + 2 + 30 + 5 + 100
    assert g["goal_done"] and g["streak"]["days"] == 1
    earned = {b["id"] for b in g["badges"] if b["earned"]}
    assert {"first_approve", "first_submit", "german", "first_interview"} <= earned
    assert next(q for q in g["quests"] if q["id"] == "submit")["done"] == 1
    assert "1-day streak" in game.line()


def test_first_sync_dates_undated_work_in_the_past():
    old = datetime.now(timezone.utc) - timedelta(days=10)
    with db.session() as s:
        _app(s, status="skipped", created_at=old)
    game.sync()
    assert game.summary()["today_xp"] == 0                            # an old skip isn't today's XP


def test_tailor_options_and_telegram_remake_screen():
    from jobagent import tailor
    from jobagent.bot import ui
    assert tailor.clean_options({"language": "de", "style": "bogus", "stretch": "aggressive"}) == {"language": "de", "stretch": "aggressive"}
    opts = {**tailor.default_options(), "language": "de"}
    assert "Deutsch" in tailor.options_text(opts)
    text, rows = ui.remake_screen(12345, opts)
    datas = [b["callback_data"] for r in rows for b in r if "callback_data" in b]
    assert "mkg:12345" in datas and "mko:12345:language:de" in datas
    assert all(len(d.encode()) <= 64 for d in datas)
    assert any(b["text"].startswith("✅ 🇩🇪") for b in rows[0])


def test_local_new_terms_safety_net():
    from jobagent.quality_gate import new_terms
    base = "SKILLS: Python, PyTorch, LangChain, LLM, RAG, SQL\nBuilt RAG pipelines with LangChain."
    tailored = ("SUMMARY\nEngineer experienced in LLMs, Pydantic validation and Qdrant vector search.\n"
                "- Formulated RAG pipelines in Python with PyTorch.\n- Built ASR models.")
    got = new_terms(base, tailored)
    assert {"pydantic", "qdrant", "asr"} <= set(got)
    assert "formulated" not in got and "llms" not in got and "python" not in got


def test_new_terms_ignores_ordinary_german_nouns():
    from jobagent.quality_gate import new_terms
    base = "Built dashboards in Power BI and SQL for 3 teams. Python, pandas."
    de = ("- Entwicklung von Dashboards in Power BI für 3 Teams\n"
          "- Datenanalyse mit SQL sowie Python; Einführung von Kafka für die Berichterstattung")
    found = new_terms(base, de)
    assert "kafka" in found                      # an invented tool is still caught
    assert "datenanalyse" not in found and "berichterstattung" not in found


def test_style_flags_repeated_and_inflated_verbs():
    from jobagent.quality_gate import style_notes
    cv = {"workExperience": [{"description": ["Built a dashboard for 200 users.", "Built ETL pipelines in Python.",
                                              "Built a regression model.", "Spearheaded the move to Power BI.",
                                              "Designed a data model."]}]}
    notes = " ".join(style_notes(cv))
    assert "“Built” 3×" in notes and "“Spearheaded”" in notes and "Designed" not in notes.split("—")[1][:20]
    ok = {"workExperience": [{"description": ["Built a dashboard.", "Built ETL.", "Designed a model.", "Wrote tests."]}]}
    assert style_notes(ok) == []                                   # twice is fine
