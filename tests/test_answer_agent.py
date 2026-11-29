"""🧠 Answer agent: only leftover questions go to the AI, never private data, traps, consent or passwords;
choice answers must be one of the options; 'unknown' stays empty for you."""
from jobagent import answer_agent, extfill


def test_agent_sends_only_what_it_should_and_checks_answers(monkeypatch):
    seen = {}
    monkeypatch.setattr(answer_agent, "_cv_text", lambda app_id, title, text: "EXPERIENCE\n- BI Engineer — X (2021–2025)\n    • SQL, Power BI")
    monkeypatch.setattr(answer_agent, "_facts", lambda app_id: {"profile": {"work_permit": "EU Blue Card"}, "saved_answers": {}})
    monkeypatch.setattr(extfill, "_match", lambda *a: (None, None))

    def fake_run(task, prompt, schema, system=None):
        seen["task"], seen["prompt"] = task, prompt
        return schema(answers=[
            {"key": "years", "kind": "fact", "value": "4", "why": "BI Engineer 2021–2025"},
            {"key": "why", "kind": "draft", "value": "I build Power BI dashboards and SQL models…"},
            {"key": "lic", "kind": "fact", "value": "Maybe"},            # not one of the options → dropped
            {"key": "car", "kind": "unknown", "why": "driving licence not in your CV"},
            {"key": "ghost", "kind": "fact", "value": "x"}]), "fake-model"
    monkeypatch.setattr(answer_agent, "run_task", fake_run)
    qs = [{"key": "years", "label": "Years of experience with SQL", "type": "text"},
          {"key": "why", "label": "Why do you want to work with us?", "type": "textarea"},
          {"key": "lic", "label": "Do you have a work permit?", "type": "select", "options": ["Yes", "No"]},
          {"key": "car", "label": "Driving licence class B?", "type": "radio", "options": ["Yes", "No"]},
          {"key": "trap", "label": "This input is for robots only", "type": "text"},
          {"key": "tos", "label": "I agree to the privacy policy", "type": "text"},
          {"key": "tel", "label": "Mobile phone number", "type": "text"},
          {"key": "pw", "label": "Password", "type": "password"}]
    r = answer_agent.answer("https://jobs.acme.com/apply", "", "Data Analyst", "ACME is hiring", qs)
    a = r["answers"]
    assert seen["task"] == "form_answers" and r["model"] == "fake-model"
    for never in ("robots only", "privacy policy", "Mobile phone", "Password"):
        assert never not in seen["prompt"]                       # not sent to the AI at all
    assert a["years"] == {"value": "4", "kind": "fact", "why": "BI Engineer 2021–2025"}
    assert a["why"]["kind"] == "draft" and a["why"]["value"].startswith("I build")
    assert a["lic"]["value"] is None and "options" in a["lic"]["why"]
    assert a["car"]["value"] is None and "driving" in a["car"]["why"]
    assert "ghost" not in a and set(a) == {"years", "why", "lic", "car"}


def test_private_facts_never_reach_the_agent(monkeypatch):
    from types import SimpleNamespace
    from jobagent.apply import answers
    bank = SimpleNamespace(model_dump=lambda: {"phone": "+49 1", "street_address": "X 1", "salary": "60000", "custom": {}})
    monkeypatch.setattr(answers, "bank", lambda: bank)
    monkeypatch.setattr(answers, "public_facts", lambda b: {k: v for k, v in b.model_dump().items() if k not in answers.PRIVATE})
    monkeypatch.setattr(extfill, "_saved", lambda app_id: {"Telefonnummer": "+49 1", "Notice period": "1 month",
                                                         "Enter website (robots only)": "x"})
    f = answer_agent._facts(None)
    assert f == {"profile": {"salary": "60000"}, "saved_answers": {"Notice period": "1 month"}}


def test_past_answers_are_used_and_answers_fit_the_field(monkeypatch):
    """Your answers from earlier applications reach the agent (private ones never); its answers come in the field's shape."""
    from datetime import date
    from jobagent import db
    from jobagent.models import AnswerBankLog
    with db.session() as s:
        s.add(AnswerBankLog(question="Notice period", answer="none"))
        s.add(AnswerBankLog(question="Expected annual salary (EUR)", answer="60000"))
        s.add(AnswerBankLog(question="Home address", answer="Musterstraße 1"))       # private: never sent
        s.add(AnswerBankLog(question="Favourite colour", answer="blue"))            # unrelated: not sent
        s.commit()
    monkeypatch.setattr(answer_agent, "_cv_text", lambda *a: "CV")
    monkeypatch.setattr(answer_agent, "_facts", lambda app_id: {"profile": {}, "saved_answers": {}})
    monkeypatch.setattr(extfill, "_match", lambda *a: (None, None))
    monkeypatch.setattr(extfill, "_saved", lambda app_id: {})
    seen = {}

    def fake_run(task, prompt, schema, system=None):
        seen["prompt"] = prompt
        return schema(answers=[
            {"key": "start", "kind": "fact", "value": "immediately"},          # date field → today's date
            {"key": "sal", "kind": "fact", "value": "60.000 EUR"},             # number field → digits
            {"key": "note", "kind": "draft", "value": "I am motivated. I build dashboards. I love data a lot."},
            {"key": "dob", "kind": "fact", "value": "sometime"}]), "fake"
    monkeypatch.setattr(answer_agent, "run_task", fake_run)
    qs = [{"key": "start", "label": "Earliest start date", "type": "text", "input": "date"},
          {"key": "sal", "label": "Salary expectation", "type": "text", "input": "number"},
          {"key": "note", "label": "Short note", "type": "textarea", "maxlength": 35},
          {"key": "dob", "label": "When can you start?", "type": "text", "placeholder": "TT.MM.JJJJ"}]
    a = answer_agent.answer("https://jobs.acme.com/apply", "", "Analyst", "", qs)["answers"]
    assert "Notice period" in seen["prompt"] and "60000" in seen["prompt"]
    assert "Musterstraße" not in seen["prompt"] and "Favourite colour" not in seen["prompt"]
    assert "input: date" in seen["prompt"] and "maxlength: '35'" in seen["prompt"]
    assert a["start"]["value"] == date.today().isoformat()
    assert a["sal"]["value"] == "60000"
    assert a["note"]["value"] == "I am motivated. I build dashboards."      # cut at a full sentence within 35
    assert a["dob"]["value"] is None and "doesn't fit" in a["dob"]["why"]


def test_guesses_are_filled_and_marked(monkeypatch):
    monkeypatch.setattr(answer_agent, "_cv_text", lambda *a: "CV")
    monkeypatch.setattr(answer_agent, "_facts", lambda app_id: {"profile": {}, "saved_answers": {"Anrede": "Frau"}})
    monkeypatch.setattr(extfill, "_match", lambda *a: (None, None))
    monkeypatch.setattr(answer_agent, "_history", lambda *a, **k: [])
    seen = {}

    def fake_run(task, prompt, schema, system=None):
        seen["system"] = system
        return schema(answers=[{"key": "g", "kind": "guess", "value": "female", "why": "from your saved Anrede: Frau"}]), "fake"
    monkeypatch.setattr(answer_agent, "run_task", fake_run)
    a = answer_agent.answer("https://x.example/apply", "", "Analyst", "", [
        {"key": "g", "label": "Gender", "type": "select", "options": ["Please select", "male", "female", "diverse"]}])["answers"]
    assert a["g"] == {"value": "female", "kind": "guess", "why": "from your saved Anrede: Frau"}
    assert "guess" in seen["system"] and "Anrede" in seen["system"]
