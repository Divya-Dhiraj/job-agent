"""Phone bookmark: fills a form in the phone's own browser from the Mac's answers; token + tailnet protected."""
import json
import subprocess
from urllib.parse import unquote

import pytest

from jobagent import db, phonefill
from jobagent.models import Application, Job
from jobagent.ui import server
from tests.test_assist import bank

HOST = "macbook.tail1234.ts.net"
ME = "me@example.com"
BASE = f"https://{HOST}"

FORM = """<html><head><meta charset=utf-8></head><body><form>
<label for=f>First name *</label><input id=f required>
<label for=l>Last name *</label><input id=l required>
<label for=e>Email *</label><input id=e type=email required>
<label for=c>Country *</label><select id=c required><option>- Select -</option><option>France</option><option>Germany</option></select>
<fieldset><legend>Make my profile visible to *</legend>
 <label><input type=radio name=v value=a required>All recruiters</label><label><input type=radio name=v value=b>Only my jobs</label></fieldset>
<label for=k>Kündigungsfrist *</label><input id=k required>
<label for=p>Password *</label><input id=p type=password required>
<label for=cv>CV</label><input id=cv type=file>
<button type=submit onclick="window.sent=1;return false">Submit</button>
</form></body></html>"""

PACK = {"fields": [["first.?name|vorname", "Alex"], ["last.?name|nachname", "Muster"], ["e-?mail", "d@example.com"],
                   ["notice|kündigungsfrist", "4 weeks"]],
        "saved": {"Country": "Germany", "Make my profile visible to": "All recruiters"},
        "job": {"app_id": 1, "title": "Engineer", "company": "Allianz"},
        "files": {"cv": BASE + "/api/fill/file?t=x&app=1&f=cv"}, "copy": {"Why Allianz?": "Because " * 20}, "apps": []}


@pytest.fixture
def tok(monkeypatch):
    store = {}
    monkeypatch.setattr(phonefill.secrets, "get", lambda k: store.get(k))
    monkeypatch.setattr(phonefill.secrets, "put", lambda k, v: store.__setitem__(k, v))
    return phonefill.token()


def test_bookmarklet_is_one_valid_javascript_url(tok, tmp_path):
    code = phonefill.bookmarklet(BASE)
    assert code.startswith("javascript:") and "\n" not in code and " " not in code
    js = unquote(code[len("javascript:"):])
    assert BASE in js and tok in js
    f = tmp_path / "b.js"
    f.write_text(js)
    subprocess.run(["node", "--check", str(f)], check=True)


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def test_bookmark_fills_page_and_offers_chips(browser, tok):
    page = browser.new_page()
    calls = []
    def route(r):
        u = r.request.url
        if u.startswith("https://careers.example.com/"):
            return r.fulfill(body=FORM, content_type="text/html")
        if u.startswith(BASE + "/api/fill/pack"):
            calls.append(u)
            return r.fulfill(body=json.dumps(PACK), content_type="application/json", headers={"Access-Control-Allow-Origin": "*"})
        if u.startswith(BASE + "/api/fill/remember"):
            calls.append(u)
            return r.fulfill(body="{}", content_type="application/json")
        r.abort()
    page.route("**/*", route)
    page.goto("https://careers.example.com/apply/1")
    page.add_script_tag(content=unquote(phonefill.bookmarklet(BASE)[len("javascript:"):]))
    page.wait_for_timeout(800)
    assert page.input_value("#f") == "Alex" and page.input_value("#l") == "Muster" and page.input_value("#e") == "d@example.com"
    assert page.eval_on_selector("#c", "e => e.value") == "Germany"
    assert page.is_checked("input[value=a]")
    assert page.input_value("#k") == "4 weeks"
    assert page.input_value("#p") == ""                       # passwords are never filled by the bookmark
    assert not page.evaluate("window.sent")                    # never submits
    panel = page.evaluate("window.__jaFill.shadowRoot.innerHTML")
    assert "6 filled" in panel and "Download CV" in panel and "Why Allianz?" in panel
    assert "u=https%3A%2F%2Fcareers.example.com%2Fapply%2F1" in calls[0]
    page.close()


def test_chips_for_unknown_required_field(browser, tok):
    page = browser.new_page()
    form = "<label for=q>Preferred location *</label><select id=q required><option></option><option>Berlin</option><option>Munich</option></select>"
    pack = dict(PACK, saved={"Preferred work location": "Munich"}, copy={}, files={})
    page.route("**/*", lambda r: r.fulfill(body=form, content_type="text/html") if r.request.url.startswith("https://careers") else
               r.fulfill(body=json.dumps(pack), content_type="application/json", headers={"Access-Control-Allow-Origin": "*"}))
    page.goto("https://careers.example.com/x")
    page.add_script_tag(content=unquote(phonefill.bookmarklet(BASE)[len("javascript:"):]))
    page.wait_for_timeout(800)
    chip = page.locator("button.c.a")      # shadow DOM is pierced by Playwright locators
    assert chip.first.inner_text() == "Munich"
    chip.first.click()
    assert page.eval_on_selector("#q", "e => e.value") == "Munich"
    page.close()


def make_app(tmp_path):
    cv = tmp_path / "Alex_Muster_CV_Allianz.pdf"
    cv.write_bytes(b"%PDF-1.4")
    with db.session() as s:
        j = Job(company_name="Allianz", title="Engineer", url="https://www.get-in-it.de/jobsuche/p313595",
                apply_url="https://career5.successfactors.eu/careers?company=AZ&career_job_req_id=103055", source="x")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="approved", channel="form", tailored_cv_path=str(cv),
                        quality_report={"form_answers": {"Why Allianz?": "Long answer " * 10, "Start": "ASAP"}})
        s.add(a); s.commit(); s.refresh(a)
        return a.id


def test_pack_matches_the_application_by_site(tmp_path, tok, monkeypatch):
    app_id = make_app(tmp_path)
    monkeypatch.setattr("jobagent.apply.answers.bank", bank)
    monkeypatch.setattr("jobagent.apply.dispatch._person", lambda: {"first_name": "Alex", "last_name": "Muster",
                                                                    "email": "d@example.com", "linkedin": None})
    p = phonefill.pack("https://career5.successfactors.eu/career?company=AZ&login_ns=register", BASE)
    assert p["job"]["app_id"] == app_id and p["saved"]["Start"] == "ASAP" and "Why Allianz?" in p["copy"]
    assert p["files"]["cv"].startswith(BASE + "/api/fill/file?t=")
    assert ["e-?mail", "d@example.com"] in p["fields"]
    assert phonefill.pack("https://unknown.example/apply", BASE)["job"] is None


def test_endpoints_need_tailnet_and_token(tmp_path, tok, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(server, "_remote", lambda: {"enabled": True, "host": HOST, "login": ME})
    monkeypatch.setattr("jobagent.remote.url", lambda: BASE)
    monkeypatch.setattr(phonefill, "pack", lambda u, base, app=None: {"fields": [], "saved": {}, "job": None})
    c = TestClient(server.app, base_url=BASE)
    mine = {"tailscale-user-login": ME, "origin": "https://careers.example.com"}
    r = c.get(f"/api/fill/pack?t={tok}&u=x", headers=mine)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    assert c.get("/api/fill/pack?t=wrong&u=x", headers=mine).status_code == 403
    assert c.get(f"/api/fill/pack?t={tok}&u=x", headers={"tailscale-user-login": "friend@example.com"}).status_code == 403
    pre = c.options("/api/fill/pack", headers={**mine, "access-control-request-private-network": "true"})
    assert pre.status_code == 204 and pre.headers["access-control-allow-private-network"] == "true"
    page = c.get("/fill/install", headers=mine)
    assert page.status_code == 200 and "javascript:" in page.text and tok in page.text


def _valid_pdf(path):
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    with path.open("wb") as fh:
        w.write(fh)
    return path


def test_mobile_vault_bundle_combined_pdf_and_remember(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jobagent import documents

    doc_dir = tmp_path / "docs"
    monkeypatch.setattr(documents, "DOC_DIR", doc_dir)
    monkeypatch.setattr(documents, "INDEX", doc_dir / "index.yaml")
    cert_src = _valid_pdf(tmp_path / "Master_Certificate.pdf")
    added_doc = documents.add(cert_src, "certificate", "Master Degree")

    cv = _valid_pdf(tmp_path / "Alex_Muster_CV_Avelios.pdf")
    letter = _valid_pdf(tmp_path / "Alex_Muster_Letter_Avelios.pdf")
    with db.session() as s:
        j = Job(company_name="Avelios Medical", title="Machine Learning Engineer",
                url="https://jobs.ashbyhq.com/avelios-medical/1234",
                apply_url="https://jobs.ashbyhq.com/avelios-medical/1234", source="ashby")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="approved", channel="form",
                        tailored_cv_path=str(cv), letter_path=str(letter),
                        quality_report={"form_answers": {"Why Avelios?": "Medical AI impact"}})
        s.add(a); s.commit(); s.refresh(a)
        app_id = a.id

    b = bank()
    saved_custom = {}
    monkeypatch.setattr("jobagent.apply.answers.bank", lambda: b)
    monkeypatch.setattr("jobagent.apply.answers.save_custom_answer", lambda q, v: saved_custom.__setitem__(q, v))
    monkeypatch.setattr("jobagent.apply.dispatch._person",
                        lambda: {"first_name": "Alex", "last_name": "Muster", "email": "d@example.com", "linkedin": None})
    monkeypatch.setattr(server, "_remote", lambda: {"enabled": True, "host": HOST, "login": ME})

    c = TestClient(server.app, base_url=BASE)
    mine = {"tailscale-user-login": ME}

    # Unauthenticated / other tailnet user is blocked
    assert c.get("/api/mobile/sync", headers={"tailscale-user-login": "other@example.com"}).status_code == 403

    r = c.get("/api/mobile/sync", headers=mine)
    assert r.status_code == 200
    bundle = r.json()
    assert ["e-?mail", "d@example.com"] in bundle["fields"]
    assert any(d["id"] == added_doc.id and d["label"] == "Master Degree" for d in bundle["docs"])

    app_entry = next(x for x in bundle["apps"] if x["app_id"] == app_id)
    assert app_entry["form_url"] == "https://jobs.ashbyhq.com/avelios-medical/1234/application"
    assert app_entry["answers"]["Why Avelios?"] == "Medical AI impact"
    kinds = {f["kind"] for f in app_entry["files"]}
    assert kinds == {"cv", "letter", "combined"}

    # Download CV, combined PDF, and library document
    assert c.get(f"/api/mobile/file?app={app_id}&kind=cv", headers=mine).status_code == 200
    comb_resp = c.get(f"/api/mobile/file?app={app_id}&kind=combined", headers=mine)
    assert comb_resp.status_code == 200 and comb_resp.content.startswith(b"%PDF")
    assert c.get(f"/api/mobile/doc/{added_doc.id}", headers=mine).status_code == 200

    # Sync learned answers back to Mac; passwords & consent are ignored
    rem = c.post("/api/mobile/remember",
                 json={"items": [
                     {"label": "Notice period *", "value": "Immediately", "kind": "text"},
                     {"label": "Password", "value": "Secret123!", "kind": "text"},
                     {"label": "I agree to privacy policy", "value": "yes", "kind": "text"},
                     {"label": "Why do you want to join Avelios?", "value": "Clinical ML workflows", "kind": "text", "app_id": app_id},
                 ]},
                 headers={**mine, "x-jobagent": "1", "origin": BASE})
    assert rem.status_code == 200 and rem.json()["saved"] == 2
    assert saved_custom.get("Notice period") == "Immediately"
    assert "Password" not in saved_custom
    with db.session() as s:
        updated = s.get(Application, app_id)
        assert updated.quality_report["form_answers"]["Why do you want to join Avelios?"] == "Clinical ML workflows"


def test_mobile_bundle_full_name_priority_and_doc_groups(tmp_path, monkeypatch):
    import re
    from fastapi.testclient import TestClient
    from jobagent import documents

    doc_dir = tmp_path / "docs2"
    monkeypatch.setattr(documents, "DOC_DIR", doc_dir)
    monkeypatch.setattr(documents, "INDEX", doc_dir / "index.yaml")
    monkeypatch.setattr("jobagent.config.DATA_DIR", tmp_path)
    documents.add(_valid_pdf(tmp_path / "Ref1.pdf"), "reference", "Amazon Ref")
    documents.add(_valid_pdf(tmp_path / "Ref2.pdf"), "reference", "Attocube Ref")

    b = bank()
    b.willing_to_relocate = True
    monkeypatch.setattr("jobagent.apply.answers.bank", lambda: b)
    monkeypatch.setattr("jobagent.apply.dispatch._person",
                        lambda: {"first_name": "Alex", "last_name": "Muster", "email": "d@example.com", "linkedin": None})
    monkeypatch.setattr(server, "_remote", lambda: {"enabled": True, "host": HOST, "login": ME})

    bundle = phonefill.mobile_bundle()
    # Full name must match BEFORE first name even if helper text mentions "first name and last name"
    title_with_helper = "Full name Please enter your first name and last name"
    matched_name = next(v for rx, v in bundle["fields"] if re.search(rx, title_with_helper, re.I))
    assert matched_name == "Alex Muster"

    # Relocation question matches "open to relocating"
    reloc_q = "Are you currently based in Munich, or willing to relocate?"
    matched_reloc = next(v for rx, v in bundle["fields"] if re.search(rx, reloc_q, re.I))
    assert matched_reloc == "open to relocating"

    # 2 reference letters produce a pre-merged All_Reference_Letters.pdf bundle
    grp = next(d for d in bundle["docs"] if d["id"] == "group_reference")
    assert grp["type"] == "reference_bundle" and grp["filename"] == "All_Reference_Letters.pdf"
    c = TestClient(server.app, base_url=BASE)
    r = c.get(grp["url"], headers={"tailscale-user-login": ME})
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


def test_ashby_style_pills_and_hidden_file_datatransfer(browser):
    import base64
    page = browser.new_page()
    ashby_html = """<html><body>
      <div><span>Autofill from resume</span><button type="button">Upload file</button><input id="af" type="file" style="display:none"></div>
      <div><label for="fn">Full name</label><p>Please enter your first name and last name</p><input id="fn"></div>
      <div><label for="sal">Salary expectations</label><input id="sal" type="number"></div>
      <div><label>Type of Bachelor Degree</label>
        <button type="button" onclick="this.setAttribute('aria-pressed','true');window.pickedDeg=this.innerText">Bachelor of Arts</button>
        <button type="button" onclick="this.setAttribute('aria-pressed','true');window.pickedDeg=this.innerText">Bachelor of Technology</button>
      </div>
      <div><label for="res">Resume *</label><button type="button">Upload file</button><input id="res" type="file" style="display:none"></div>
    </body></html>"""
    page.set_content(ashby_html)

    # Verify hidden <input type=file> inside visible container accepts DataTransfer File injection cleanly
    b64 = base64.b64encode(b"%PDF-1.4\n%test").decode()
    attached_name = page.evaluate("""([b64, fname]) => {
      const bin = atob(b64), bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const dt = new DataTransfer();
      dt.items.add(new File([bytes], fname, {type: 'application/pdf'}));
      const el = document.getElementById('res');
      el.files = dt.files;
      el.dispatchEvent(new Event('change', {bubbles: true}));
      return el.files[0].name;
    }""", [b64, "Alex_Muster_CV_Avelios.pdf"])
    assert attached_name == "Alex_Muster_CV_Avelios.pdf"
    assert page.evaluate("document.getElementById('af').files.length") == 0
    page.close()
