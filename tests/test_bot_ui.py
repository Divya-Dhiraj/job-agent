"""Telegram UI builders: review carousel, settings and answers screens (no Telegram needed)."""
import pytest

from jobagent import db, settings_store
from jobagent.bot import ui
from jobagent.models import Application, Job, Score


@pytest.fixture
def three_apps(tmp_path):
    ids = []
    with db.session() as s:
        for i, (status, score, channel) in enumerate([("awaiting_approval", 90, None), ("approved", 85, "pack"),
                                                      ("qa_failed", 70, None)]):
            j = Job(company_name=f"Co{i}", title=f"Data Analyst {i}", url=f"https://co{i}.de/job", source="personio",
                    status=status, description="Send your application to jobs@co0.de" if i == 0 else "x")
            s.add(j); s.commit(); s.refresh(j)
            s.add(Score(job_id=j.id, score=score, tier="A" if score >= 85 else "B", reason="[ai CV] good fit",
                        missing_skills=["dbt"]))
            cv = tmp_path / f"cv{i}.pdf"; cv.write_bytes(b"%PDF")
            a = Application(job_id=j.id, status=status, channel=channel, tailored_cv_path=str(cv),
                            quality_report={"base_cv": "ai", "hard_fail": ["PDF missing"] if status == "qa_failed" else []})
            s.add(a); s.commit(); s.refresh(a); ids.append(a.id)
    return ids


def flat(kb):
    return [b.get("callback_data") or b.get("url") for row in kb for b in row]


def test_review_carousel_order_and_buttons(three_apps):
    items = ui.review_items()
    assert [a.status for a, _, _ in items] == ["awaiting_approval", "approved", "qa_failed"]
    text, kb = ui.review_card(0, items)
    assert "1/3" in text and "Needs your OK" in text and "jobs@co0.de" in text and "⭐ <b>90</b>" in text
    assert f"ap:{three_apps[0]}" in flat(kb) and f"cv:{three_apps[0]}" in flat(kb) and "rv:1" in flat(kb) and "rv:-1" in flat(kb)
    text, kb = ui.review_card(1, items)
    assert "Submit it yourself" in text and f"ma:{three_apps[1]}" in flat(kb)
    text, kb = ui.review_card(2, items)
    assert "Tailoring problem" in text and f"rt:{three_apps[2]}" in flat(kb)
    assert ui.review_card(3, items)[0].startswith("<b>1/3</b>")      # wraps around


def test_empty_review():
    text, kb = ui.review_card(0, [])
    assert "All caught up" in text and flat(kb) == ["menu:search"]


def test_untrusted_job_text_is_escaped(tmp_path):
    with db.session() as s:
        j = Job(company_name="<b>Evil</b>", title="<a href='x'>Click</a>", url="https://x.de", source="manual", status="awaiting_approval")
        s.add(j); s.commit(); s.refresh(j)
        s.add(Application(job_id=j.id, status="awaiting_approval")); s.commit()
    text, _ = ui.review_card(0)
    assert "<a href='x'>" not in text and "&lt;b&gt;Evil" in text


def test_settings_and_answers_screens(monkeypatch, tmp_path):
    rules = tmp_path / "rules.yaml"
    from jobagent import config
    rules.write_text((config.CONFIG_DIR / "rules.yaml").read_text())
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.load.cache_clear()
    text, kb = ui.settings_screen(paused=False)
    labels = [b["text"] for row in kb for b in row]
    assert "📅 Most applications per day: 15 per day" in labels and "sx:daily_applications" in flat(kb)
    text, kb = ui.setting_screen("daily_applications")
    assert "ℹ️" in text and "sv:daily_applications:20" in flat(kb)
    settings_store.update_settings({"daily_applications": 20})
    assert "📅 Most applications per day: 20 per day" in [b["text"] for row in ui.settings_screen(False)[1] for b in row]
    with pytest.raises(settings_store.SettingsError):
        settings_store.update_settings({"tier_b_min": 90})            # B can't be above A
    config.load.cache_clear()


def test_answer_editing(monkeypatch, tmp_path):
    import jobagent.profile_schema as ps
    path = tmp_path / "answer_bank.yaml"
    path.write_text("phone: '+49 1'\ncity: Berlin\nsalary:\n  expected_eur_gross_year: TODO\nwilling_to_relocate: TODO\n")
    monkeypatch.setattr(ps, "ANSWER_BANK_PATH", path)
    assert settings_store.set_answer("salary.expected_eur_gross_year", "58.000 €") == 58000
    assert settings_store.set_answer("willing_to_relocate", True) is True
    with pytest.raises(settings_store.SettingsError):
        settings_store.set_answer("salary.expected_eur_gross_year", "a lot")
    text, kb = ui.answers_screen()
    assert "58000" in text and "Yes" in text and "ae:salary.expected_eur_gross_year" in flat(kb)
    assert ui.answer_choice_buttons("willing_to_relocate", "bool")[0][0]["callback_data"] == "av:willing_to_relocate:yes"


def test_dashboard_summary(three_apps):
    from jobagent.bot import dashboard
    text = dashboard.summary_text()
    assert "To review: <b>3</b>" in text and "Confirmed applications: <b>0</b>" in text
    assert [b["callback_data"] for row in dashboard.page_buttons("home") for b in row][:2] == ["db:home", "db:review"]
