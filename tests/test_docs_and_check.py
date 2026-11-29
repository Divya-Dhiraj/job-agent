"""Documents library, pre-submit field check, field fixes."""
from pathlib import Path

import pytest

from jobagent import db, documents
from jobagent.apply import dispatch, form_check
from jobagent.models import Application, Job

def _pdf() -> bytes:
    import io
    from pypdf import PdfWriter
    w = PdfWriter(); w.add_blank_page(width=100, height=100)
    buf = io.BytesIO(); w.write(buf)
    return buf.getvalue()


PDF = _pdf()


@pytest.fixture
def docdir(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "DOC_DIR", tmp_path / "documents")
    monkeypatch.setattr(documents, "INDEX", tmp_path / "documents" / "index.yaml")
    return tmp_path


def test_documents_add_guess_order_and_dropins(docdir):
    src = docdir / "Amazon_Reference_Letter.pdf"; src.write_bytes(PDF)
    d = documents.add(src, "auto-guess")
    assert d.type == "reference" and d.label == "Amazon Reference Letter"
    (documents.DOC_DIR / "Provisional_Certificate_MSc.pdf").write_bytes(PDF)    # dropped into the folder by hand
    docs = documents.all_docs()
    assert [x.type for x in docs] == ["certificate", "reference"]                 # certificates before references
    out = documents.combine([x.path for x in docs], docdir / "combined.pdf")
    from pypdf import PdfReader
    assert len(PdfReader(str(out)).pages) == 2
    assert documents.remove(d.id) and len(documents.all_docs()) == 1


def test_guess_type():
    assert documents.guess_type("Arbeitszeugnis_attocube.pdf") == "reference"
    assert documents.guess_type("Notenspiegel.pdf") == "transcript"
    assert documents.guess_type("Provisional certificate Master.pdf") == "certificate"


def test_form_check_flags_missing_and_mismatches(monkeypatch):
    def fake(task, prompt, schema, system=None):
        assert "<untrusted source=\"form_fields\">" in prompt
        return form_check.FormCheck(issues=[form_check.FieldIssue(field="Why do you want to join?", problem="That's a name, not a motivation.")]), "fake"
    monkeypatch.setattr(form_check, "run_task", fake)
    rows = form_check.check([{"label": "Email", "value": "x@y.de", "required": True, "kind": "text"},
                             {"label": "Why do you want to join?", "value": "Alex", "required": True, "kind": "text"},
                             {"label": "Phone", "value": "", "required": True, "kind": "text"},
                             {"label": "Portfolio", "value": "", "required": False, "kind": "text"}], "Analyst", "ACME", "facts")
    assert [r["status"] for r in rows] == ["ok", "warn", "missing", "ok"]
    assert form_check.summary(rows) == (1, 1)


def test_check_message_and_fixes(monkeypatch, tmp_path):
    with db.session() as s:
        j = Job(company_name="ACME", title="Data Analyst", url="https://x", source="lever", status="approved")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="approved", channel="form", quality_report={"check": [
            {"index": 1, "label": "Email", "value": "x@y.de", "kind": "text", "required": True, "status": "ok", "problem": None, "fix": None},
            {"index": 2, "label": "Start date", "value": "", "kind": "text", "required": True, "status": "missing", "problem": "required but empty", "fix": "01.01.2027"},
            {"index": 3, "label": "Why ACME?", "value": "Alex", "kind": "text", "required": True, "status": "warn", "problem": "not a motivation", "fix": None}]})
        s.add(a); s.commit(); s.refresh(a)
        app_id = a.id
    text, kb = dispatch.check_message(app_id)
    cbs = [b.get("callback_data") for row in kb for b in row]
    assert "❌ <b>2. Start date</b>" in text and f"fx:{app_id}:2" in cbs and f"fxa:{app_id}" in cbs and f"sb:{app_id}" in cbs
    assert dispatch.submit(app_id).startswith("❌")                     # missing required field blocks a normal submit
    refills = []
    monkeypatch.setattr(dispatch, "refill", lambda aid: refills.append(aid))
    import jobagent.assistant as asst
    monkeypatch.setattr(asst, "answer", lambda aid, q, **k: asst.RoleAnswer(answer="Because of your data culture."))
    changes = dispatch.agent_fix(app_id)
    assert any("Start date" in c and "01.01.2027" in c for c in changes) and any("Why ACME?" in c for c in changes)
    with db.session() as s:
        fa = s.get(Application, app_id).quality_report["form_answers"]
    assert fa == {"Start date": "01.01.2027", "Why ACME?": "Because of your data culture."} and refills == [app_id]
