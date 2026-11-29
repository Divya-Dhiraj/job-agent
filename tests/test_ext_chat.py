"""💬 Extension chat: actions are checked on the server; the photo only goes into photo fields."""
from pathlib import Path

import pytest

from jobagent import ext_chat, extfill
from jobagent.ext_chat import ChatAction, ChatOut, NewDocument

FIELDS = [
    {"key": "f0", "type": "text", "label": "LinkedIn profile", "value": "old"},
    {"key": "f1", "type": "password", "label": "Password", "value": "secret"},
    {"key": "f2", "type": "select", "label": "Notice period", "options": ["Please select", "1 month", "3 months"]},
    {"key": "f3", "type": "checkbox", "label": "I agree to the privacy policy"},
    {"key": "f4", "type": "text", "label": "Leave this field blank", "name": "honeypot"},
    {"key": "f5", "type": "file", "label": "Motivation letter"},
    {"key": "f6", "type": "text", "label": "Mobile phone", "value": "+49 170 1234567"},
]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(extfill, "_match", lambda *a: (None, None))
    monkeypatch.setattr(ext_chat, "_cv_text", lambda *a: "CV: Data analyst, SQL, Power BI.")
    monkeypatch.setattr(ext_chat, "_facts", lambda *a: {"profile": {}, "saved_answers": {}})
    monkeypatch.setattr(ext_chat, "files_available", lambda *a: [{"id": "photo", "label": "Application photo"}])
    monkeypatch.setattr(ext_chat, "CHAT_DIR", tmp_path / "chat")
    seen = {}

    def run(out):
        def fake(task, prompt, schema, system=None):
            seen["prompt"] = prompt
            assert task == "ext_chat"
            return out, "fake-model"
        monkeypatch.setattr(ext_chat, "run_task", fake)
    return run, seen


def test_actions_are_checked_before_the_panel_sees_them(offline, monkeypatch):
    run, seen = offline
    saved = []
    monkeypatch.setattr(extfill, "learn", lambda url, items: saved.append(items) or {"saved": 1})
    run(ChatOut(reply="Done.", actions=[
        ChatAction(type="fill", key="f0", value="https://linkedin.com/in/alex"),
        ChatAction(type="fill", key="f1", value="hunter2"),             # password → refused
        ChatAction(type="fill", key="f2", value="3 Months"),            # option matched to the page's text
        ChatAction(type="fill", key="f3", value="yes"),                 # consent → refused
        ChatAction(type="fill", key="f4", value="x"),                   # bot trap → refused
        ChatAction(type="fill", key="f9", value="x"),                   # no such field → dropped
        ChatAction(type="save_answer", question="Notice period", value="3 months"),
        ChatAction(type="save_answer", question="Home address", value="Somewhere 1"),   # private → not saved
    ]))
    r = ext_chat.ask("fill these", "https://acme.example/apply", "", "Apply", "", FIELDS, focused="f0")
    fills = {a["key"]: a["value"] for a in r["actions"] if a["type"] == "fill"}
    assert fills == {"f0": "https://linkedin.com/in/alex", "f2": "3 months"}
    assert [a["question"] for a in r["actions"] if a["type"] == "saved"] == ["Notice period"]
    assert "password manager" in r["reply"] and "consent" in r["reply"] and "robot" in r["reply"]
    # private values never go to the AI; the focused field is named
    assert "secret" not in seen["prompt"] and "1234567" not in seen["prompt"] and "FOCUSED FIELD KEY: f0" in seen["prompt"]


def test_new_document_becomes_a_pdf_and_can_be_attached(offline):
    run, _ = offline
    run(ChatOut(reply="Here's your letter.", actions=[ChatAction(type="attach", key="f5", file="new")],
                document=NewDocument(title="Motivation", filename="Motivation Letter Acme",
                                     body="I am applying for the analyst role.\n\nI build Power BI dashboards.")))
    r = ext_chat.ask("write a motivation letter and attach it", "https://acme.example/apply", "", "Apply", "", FIELDS)
    assert r["document"]["ids"] == ["chat:Motivation_Letter_Acme.pdf"]
    pdf = ext_chat.chat_file("Motivation_Letter_Acme.pdf")
    assert pdf and pdf.read_bytes()[:4] == b"%PDF"
    assert r["actions"] == [{"type": "attach", "key": "f5", "spec": r["document"]}]
    assert ext_chat.chat_file("../../etc/passwd") is None


def test_photo_goes_only_into_photo_fields(monkeypatch, tmp_path):
    from jobagent import documents
    pic = tmp_path / "Alex_Muster_Photo.jpg"; pic.write_bytes(b"\xff\xd8\xff")
    monkeypatch.setattr(documents, "photo", lambda: pic)
    monkeypatch.setattr(documents, "all_docs", lambda: [])
    monkeypatch.setattr(extfill, "_match", lambda *a: (None, None))
    monkeypatch.setattr(extfill, "_cv_for", lambda *a: ("base:analyst", Path("/x/base_cv_analyst.pdf")))
    monkeypatch.setattr(extfill, "attachment_rules", lambda: [])
    monkeypatch.setattr(extfill, "_saved", lambda *a: {})
    fields = [{"key": "a", "type": "file", "label": "Bewerbungsfoto"},
              {"key": "b", "type": "file", "label": "Lebenslauf"},
              {"key": "c", "type": "file", "label": "Upload", "accept": "image/*"},
              {"key": "d", "type": "file", "label": "Ausbildungsnachweis"}]
    r = extfill.fill("https://acme.example/apply", "Apply", "", fields)
    assert r["files"]["a"]["ids"] == ["photo"] and r["files"]["c"]["ids"] == ["photo"]
    assert r["files"]["b"]["ids"] == ["base:analyst"]
    assert all("photo" not in v["ids"] for k, v in r["files"].items() if k in ("b", "d"))
    # never merged into a PDF
    assert extfill.file_for(["photo", "doc:none"], None, True) == pic


def test_prepare_action_passes_through_once(offline):
    run, _ = offline
    run(ChatOut(reply="Making them now.", actions=[ChatAction(type="prepare"), ChatAction(type="prepare")]))
    r = ext_chat.ask("make a CV for this job", "https://acme.example/job/1", "", "Data Analyst", "", FIELDS)
    assert r["actions"] == [{"type": "prepare"}]
