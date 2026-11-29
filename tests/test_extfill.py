from pathlib import Path
"""Chrome extension backend: values per field, dropdown options, documents per upload field, never consent/passwords."""
from types import SimpleNamespace

import pytest

from jobagent import extfill


@pytest.fixture(autouse=True)
def fake_profile(monkeypatch, tmp_path):
    from jobagent import documents, phonefill
    rules = [[r"first.?name", "Alex"], [r"e-?mail", "d@example.com"], [r"city|country", "Musterstadt, Germany"],
             [r"sponsorship", "No"], [r"salary", "60000"]]
    monkeypatch.setattr(phonefill, "mobile_bundle", lambda: {"fields": rules})
    monkeypatch.setattr(phonefill, "match_app", lambda url: None)
    monkeypatch.setattr(extfill, "_saved", lambda app_id: {"How did you hear about us?": "LinkedIn"})
    cv = tmp_path / "base_cv_analyst.pdf"; cv.write_bytes(b"%PDF")
    monkeypatch.setattr(extfill, "_cv_for", lambda app_id, title, text: ("base:analyst", cv))
    docs = [SimpleNamespace(id="c1", type="certificate", label="Degree", path=cv),
            SimpleNamespace(id="r1", type="reference", label="Ref A", path=cv),
            SimpleNamespace(id="r2", type="reference", label="Ref B", path=cv)]
    monkeypatch.setattr(documents, "all_docs", lambda: docs)
    monkeypatch.setattr(extfill, "attachment_rules", lambda: extfill._default_rules())   # not the user's own rules file
    monkeypatch.setattr(extfill, "OPENS", tmp_path / "opens.json")                          # nor the user's opened tabs


def test_rule_matching():
    rules = [{"label": "Certificate / Degree", "ids": ["doc:c1"], "rest": False},
             {"label": "Additional documents / Anlagen", "ids": ["doc:r1"], "rest": True}]
    assert extfill.rule_for("Upload your degree certificate *", rules)["ids"] == ["doc:c1"]
    assert extfill.rule_for("Weitere Anlagen", rules)["rest"] is True
    assert extfill.rule_for("Phone number", rules) is None


def test_option_picking():
    assert extfill._pick_option("Musterstadt, Germany", ["Please select", "France", "Germany"]) == "Germany"
    assert extfill._pick_option("No", ["Ja", "Nein"]) == "Nein"
    assert extfill._pick_option("Germany", ["Deutschland", "Österreich"]) == "Deutschland"
    assert extfill._pick_option("Mars", ["France", "Germany"]) is None


def test_values_consent_and_passwords():
    fields = [{"key": "a", "type": "text", "label": "First name"},
              {"key": "b", "type": "text", "label": "E-mail address"},
              {"key": "c", "type": "select", "label": "Country of residence", "options": ["Select", "India", "Germany"]},
              {"key": "d", "type": "radio", "label": "Do you need visa sponsorship?", "options": ["Yes", "No"]},
              {"key": "e", "type": "text", "label": "How did you hear about us?"},
              {"key": "f", "type": "checkbox", "label": "I agree to the privacy policy"},
              {"key": "g", "type": "password", "label": "Password"},
              {"key": "h", "type": "text", "label": "Favourite colour"}]
    r = extfill.fill("https://jobs.example.com/apply", "Data Analyst", "", fields)
    assert r["values"] == {"a": "Alex", "b": "d@example.com", "c": "Germany", "d": "No", "e": "LinkedIn"}
    assert "consent" in r["skipped"]["f"] and "password" in r["skipped"]["g"]


def test_documents_go_where_they_belong():
    fields = [{"key": "cv", "type": "file", "label": "Resume"}, {"key": "cert", "type": "file", "label": "Certificate"},
              {"key": "refs", "type": "file", "label": "References"}, {"key": "more", "type": "file", "label": "Additional documents"}]
    f = extfill.fill("https://x", "Analyst", "", fields)["files"]
    assert f["cv"]["ids"] == ["base:analyst"]
    assert f["cert"]["ids"] == ["doc:c1"]
    assert f["refs"] == {"ids": ["doc:r1", "doc:r2"], "combine": True, "app": None}
    assert "more" not in f                                   # nothing left over


def test_one_general_field_gets_everything():
    multi = extfill.fill("https://x", "Analyst", "", [{"key": "u", "type": "file", "label": "Upload your documents", "multiple": True}])
    assert multi["files"]["u"] == {"ids": ["base:analyst", "doc:c1", "doc:r1", "doc:r2"], "combine": False, "app": None}
    single = extfill.fill("https://x", "Analyst", "", [{"key": "u", "type": "file", "label": "Bewerbungsunterlagen"}])
    assert single["files"]["u"]["combine"] is True and single["files"]["u"]["ids"][0] == "base:analyst"


def test_opened_from_job_agent(monkeypatch, tmp_path):
    import json, time
    monkeypatch.setattr(extfill, "OPENS", tmp_path / "opens.json")
    extfill.remember_open(7, "https://jobs.ashbyhq.com/acme/123/application")
    assert extfill.opened_app("https://jobs.ashbyhq.com/acme/123/application?x=1") == 7
    monkeypatch.setattr(extfill, "_mentions_company", lambda app_id, text: "acme" in text.lower())
    assert extfill.opened_app("https://boards.greenhouse.io/acme/jobs/9", text="Apply to ACME") == 7   # redirected, just opened
    assert extfill.opened_app("https://boards.greenhouse.io/other/jobs/9", text="Apply to Other Co") is None   # another job
    old = json.loads((tmp_path / "opens.json").read_text())
    old[0]["t"] = time.time() - 30 * 60                                              # 30 minutes ago
    (tmp_path / "opens.json").write_text(json.dumps(old))
    assert extfill.opened_app("https://boards.greenhouse.io/acme/jobs/9", text="ACME") is None   # not fresh any more
    assert extfill.opened_app("https://jobs.ashbyhq.com/acme/123/application") == 7  # same site still matches


def test_prepare_for_a_job_found_elsewhere(monkeypatch, tmp_path):
    import time
    from jobagent import single
    calls = []

    def fake_try_job(url, *, text, title, company, location, res, options=None):
        calls.append((url, title, company))
        res.steps.append("Tailoring…"); res.application_id = 42; res.status = "awaiting_approval"
        return res
    monkeypatch.setattr(single, "try_job", fake_try_job)
    monkeypatch.setattr(extfill, "_existing_app", lambda url, *a: None)
    monkeypatch.setattr(extfill, "PREP", {})
    assert "title" in extfill.prepare("https://x/job/1", "", "ACME", "", "x" * 400)["error"]
    assert "too little" in extfill.prepare("https://x/job/1", "Analyst", "ACME", "", "short")["error"]
    r = extfill.prepare("https://careers.acme.com/job/1", "Data Analyst", "ACME", "Berlin", "We need SQL. " * 40)
    for _ in range(50):
        st = extfill.prepare_status(r["key"])
        if st["status"] != "running":
            break
        time.sleep(0.05)
    assert st["status"] == "ready" and st["application_id"] == 42 and calls == [("https://careers.acme.com/job/1", "Data Analyst", "ACME")]
    assert extfill.opened_app("https://careers.acme.com/apply/1") == 42          # the form on that site now uses these files


def test_kit_lists_every_file(monkeypatch):
    """The panel's drag / download list: CV, each document, everything combined — and the photo on its own."""
    from jobagent import documents
    monkeypatch.setattr(documents, "photo", lambda: None)
    k = extfill.kit("https://de.indeed.com/onboarding/resume-preview", "", "Data Analyst", "")
    labels = [f["label"] for f in k["files"]]
    assert labels[0].startswith("📄 CV — general") and k["files"][0]["ids"] == ["base:analyst"]
    assert len(k["files"]) == 5 and k["files"][-1]["combine"] and k["files"][-1]["ids"][0] == "base:analyst"
    monkeypatch.setattr(documents, "photo", lambda: Path("/x/Alex_Photo.jpg"))
    k = extfill.kit("https://de.indeed.com/onboarding/resume-preview", "", "Data Analyst", "")
    assert {x: v for x, v in k["files"][-1].items() if x != "v"} == {"ids": ["photo"], "combine": False, "app": None, "label": "📸 Photo"}
    assert "photo" not in k["files"][-2]["ids"]           # never inside "Everything in one PDF"


def test_job_boards_need_the_same_job():
    """Indeed / LinkedIn pages share one host for every job and your profile: only the same job id matches."""
    from jobagent.phonefill import same_job_site as s
    job = "https://de.indeed.com/viewjob?jk=a1b2c3d4e5f6"
    assert s("https://de.indeed.com/onboarding/resume-preview", job) == 0            # your profile setup ≠ that job
    assert s("https://de.indeed.com/viewjob?jk=zzzzzz999999", job) == 0               # another Indeed job
    assert s("https://smartapply.indeed.com/beta/indeedapply/form?jk=a1b2c3d4e5f6", job) == 0   # other host
    assert s("https://de.indeed.com/rc/clk?jk=a1b2c3d4e5f6&from=x", job) == 1000       # same job, other page
    assert s("https://www.linkedin.com/jobs/view/4012345678/apply", "https://www.linkedin.com/jobs/view/4012345678") == 1000
    assert s("https://jobs.ashbyhq.com/other/123", "https://jobs.ashbyhq.com/acme/456") == 0   # other company, same ATS
    assert s("https://jobs.ashbyhq.com/acme/456/application", "https://jobs.ashbyhq.com/acme/456") > 10
    assert s("https://careers.acme.com/apply/1", "https://careers.acme.com/jobs/1") >= 10      # own careers site


def test_bot_traps_are_never_filled_or_saved(monkeypatch):
    from jobagent import phonefill
    trap = "Enter website. This input is for robots only, do not enter if you're human."
    assert phonefill.is_trap(trap) and phonefill.is_trap("Bitte leer lassen") and not phonefill.is_trap("Website / Portfolio")
    r = extfill.fill("https://x.wd1.myworkdayjobs.com/apply", "Analyst", "",
                     [{"key": "w", "type": "text", "label": trap}, {"key": "p", "type": "password", "label": "Password"},
                      {"key": "e", "type": "text", "label": "Email Address"}])
    assert "w" not in r["values"] and r["skipped"]["w"] == "trap" and "password manager" in r["skipped"]["p"]
    assert r["values"]["e"] == "d@example.com"
    saved = []
    monkeypatch.setattr(phonefill, "mobile_remember", lambda items: saved.extend(items) or len(items))
    out = extfill.learn("https://x", [{"label": trap, "value": "Tommy"}, {"label": "Password", "value": "x"},
                                       {"label": "Email Address", "value": "d@example.com"},
                                       {"label": "Notice period", "value": "1 month"}], dry=True)
    st = {i["label"]: i["status"] for i in out["items"]}
    assert st == {trap: "skip", "Password": "skip", "Email Address": "known", "Notice period": "new"} and out["saved"] == 0
    out = extfill.learn("https://x", [{"label": trap, "value": "Tommy"}, {"label": "Notice period", "value": "1 month"}])
    assert out["saved"] == 1 and [s["label"] for s in saved] == ["Notice period"]


def test_salutation_synonyms_and_aliases():
    from jobagent.extfill import _pick_option, _value_for
    assert _pick_option("Frau", ["Bitte wählen", "Herr", "Frau", "Divers"]) == "Frau"
    assert _pick_option("Frau", ["Mr.", "Ms.", "Mx."]) == "Ms."
    assert _pick_option("Frau", ["male", "female"]) == "female"
    saved = {"Anrede": "Frau"}
    assert _value_for({"label": "Salutation *"}, [], saved) == "Frau"
    assert _value_for({"label": "Title"}, [], saved) == "Frau"
    assert _value_for({"label": "Job title"}, [], saved) is None          # not the same question


def test_captcha_fields_are_never_filled_or_learned():
    from jobagent.extfill import SKIP_RX
    for label in ("Dargestellte Zeichen", "Bitte geben Sie die angezeigten Zeichen ein", "Security code", "Captcha"):
        assert SKIP_RX.search(label)


def test_already_prepared_by_company_and_title(tmp_path):
    """A job added earlier by pasting its text (no link) is recognised on its real page — no duplicate CV."""
    from jobagent import db
    from jobagent.models import Application, Job
    with db.session() as s:
        j = Job(title="Inhouse Consultant SAP Controlling(CO) / S/4HANA", company_name="Kelvion", url="https://example.invalid/manual",
                source="manual", source_job_id="m1", dedupe_key="m1")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="awaiting_approval", tailored_cv_path=str(tmp_path / "cv.pdf"))
        s.add(a); s.commit(); s.refresh(a)
    url = "https://www.kelvion.com/de/karriere/jobs/detail/inhouse-consultant-sap"
    assert extfill._existing_app(url, "Inhouse Consultant SAP Controlling(CO) / S/4HANA (m/w/d)", "Kelvion") == a.id
    assert extfill._existing_app(url, "Data Analyst", "Kelvion") is None
    r = extfill.prepare(url, "Inhouse Consultant SAP Controlling(CO) / S/4HANA (m/w/d)", "Kelvion", "", "x" * 200)
    assert r["status"] == "ready" and r["application_id"] == a.id


def test_kit_version_changes_when_a_file_changes(monkeypatch, tmp_path):
    import os, time
    from jobagent import documents
    cv = tmp_path / "Alex_CV_Acme.pdf"; cv.write_bytes(b"%PDF-1 old")
    monkeypatch.setattr(extfill, "_match", lambda *a: (7, {"app_id": 7}))
    monkeypatch.setattr(extfill, "_cv_for", lambda *a: ("cv", cv))
    monkeypatch.setattr(extfill.phonefill, "file_path", lambda app, which: cv if which == "cv" else None)
    monkeypatch.setattr(documents, "all_docs", lambda: [])
    monkeypatch.setattr(documents, "photo", lambda: None)
    monkeypatch.setattr("jobagent.tailor.refresh_if_changed", lambda app_id, **k: False)
    v1 = extfill.kit("https://acme/jobs/1")["files"][0]["v"]
    cv.write_bytes(b"%PDF-1 new and longer")              # you edited the CV in the dashboard
    os.utime(cv, (time.time() + 5, time.time() + 5))
    v2 = extfill.kit("https://acme/jobs/1")["files"][0]["v"]
    assert v1 != v2 and v1 != "0"


def test_linkedin_search_label_never_learned():
    from jobagent import extfill
    assert extfill.SKIP_RX.search("Describe the job you want")


def test_address_split_over_three_boxes_and_common_sense(monkeypatch):
    """ifm: one "Adresse:" label over street / postal code / city boxes; "worked for ifm before?" → Nein;
    "Immediately" on a German date line → today's date."""
    from datetime import date
    from types import SimpleNamespace
    from jobagent import extfill
    from jobagent.apply import answers
    monkeypatch.setattr(answers, "bank", lambda: SimpleNamespace(street_address="Musterstr. 1", postal_code="70173", city="Stuttgart"))
    fields = [{"key": "a1", "label": "Adresse:", "type": "text", "name": "address1"},
              {"key": "a2", "label": "Adresse:", "type": "text"},
              {"key": "a3", "label": "Adresse:", "type": "text", "placeholder": "Ort"}]
    assert extfill._address_parts(fields, []) == {"a1": "Musterstr. 1", "a3": "Stuttgart", "a2": "70173"}
    q = "Haben Sie jemals für ifm oder eine Tochtergesellschaft gearbeitet?:*"
    assert next(a for rx, a in extfill.COMMON if rx.search(q)) == "No"
    assert extfill._pick_option("No", ["Ja", "Nein"]) == "Nein"
    from jobagent.field_format import fit
    assert fit({"label": "Gewünschtes Eintrittsdatum:", "type": "text"}, "Immediately") == date.today().strftime("%d.%m.%Y")
    assert fit({"label": "Ab wann können Sie anfangen?", "type": "text"}, "Immediately") == "ab sofort"
    assert fit({"label": "Earliest start", "type": "text"}, "Immediately") == "Immediately"


def test_linkedin_search_page_is_not_one_job():
    """Every LinkedIn search page has the same address: only the same currentJobId is the same job."""
    from jobagent import phonefill
    a = "https://www.linkedin.com/jobs/search-results/?currentJobId=4494100050&eBP=x"
    b = "https://www.linkedin.com/jobs/search-results/?currentJobId=4494616532&eBP=y"
    assert not phonefill.same_page(a, b) and phonefill.same_page(a, a + "&z=1")
    assert phonefill.same_page("https://jobs.acme.de/job/123", "https://jobs.acme.de/job/123/")
    assert not phonefill.same_page("https://jobs.acme.de/job?id=11111", "https://jobs.acme.de/job?id=22222")


def test_existing_app_needs_the_same_linkedin_job(monkeypatch):
    from types import SimpleNamespace
    from jobagent import extfill
    a = SimpleNamespace(id=26)
    j = SimpleNamespace(url="https://www.linkedin.com/jobs/search-results/?currentJobId=4494100050", apply_url=None,
                        company_name="5D Institut", title="Consultant Finance")

    class S:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def exec(self, q): return SimpleNamespace(all=lambda: [(a, j)])
    monkeypatch.setattr(extfill.db, "session", lambda: S())
    other = "https://www.linkedin.com/jobs/search-results/?currentJobId=4494616532"
    assert extfill._existing_app(other, "Data Analyst (m/w/d)", "SQLI") is None
    assert extfill._existing_app("https://www.linkedin.com/jobs/search-results/?currentJobId=4494100050") == 26

