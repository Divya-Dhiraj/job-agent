"""📝 Form view: every field read in order, edits land on the exact element, uploads can be removed/attached,
and Next never presses Submit."""
import pytest

from jobagent.apply import formview

FORM = """<html><body><form onsubmit="document.title='SUBMITTED'; return false">
<label for=fn>First name *</label><input id=fn required value="Alex">
<label for=em>Email</label><input id=em type=email>
<label for=c>Country</label><select id=c><option>Please select</option><option>Germany</option><option>France</option></select>
<fieldset><legend>Do you need visa sponsorship? *</legend>
 <label><input type=radio name=v value=y> Yes</label><label><input type=radio name=v value=n> No</label></fieldset>
<label><input type=checkbox id=ok> I agree to the privacy policy</label>
<label for=pw>Password</label><input id=pw type=password value="secret123">
<label for=why>Why us?</label><textarea id=why></textarea>
<label for=att>Other documents</label><input id=att type=file multiple>
<div class=upload><label for=cv>Resume/CV *</label><input id=cv type=file style="display:none">
  <span id=shown>Old_CV.pdf</span><button type=button onclick="document.getElementById('shown').textContent=''">Remove</button></div>
<div hidden><label for=old>Step 3 upload</label><input id=old type=file></div>
<button type=button onclick="document.title='NEXT'">Next</button>
<button type=submit>Submit application</button>
</form></body></html>"""


@pytest.fixture()
def page(tmp_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(FORM)
        yield pg
        b.close()


def by(fields, label):
    return next(f for f in fields if f["label"].startswith(label))


def test_read_all_fields_in_order(page):
    f = formview.read(page)
    kinds = [x["kind"] for x in f]
    assert kinds == ["text", "text", "select", "radio", "checkbox", "password", "textarea", "file", "file"]
    assert by(f, "First name")["value"] == "Alex" and by(f, "First name")["required"]
    assert by(f, "Country")["value"] == "" and "Germany" in by(f, "Country")["options"]
    assert by(f, "Do you need visa")["options"] == ["Yes", "No"] and by(f, "Do you need visa")["required"]
    assert by(f, "Password")["value"] == "filled"             # never the password itself
    assert "secret123" not in str(f)
    up = next(x for x in f if x["kind"] == "file" and x["label"].startswith("Resume"))
    assert up["shown"] == ["Old_CV.pdf"]
    other = next(x for x in f if x["label"].startswith("Other documents"))
    assert other["shown"] == [] and other["multiple"]          # the CV shown above isn't this field's file


def test_set_each_kind(page):
    f = formview.read(page)
    assert formview.set_field(page, by(f, "Email")["i"], "me@example.com")["ok"]
    assert formview.set_field(page, by(f, "Country")["i"], "germany")["ok"]
    assert formview.set_field(page, by(f, "Do you need visa")["i"], "No")["ok"]
    assert formview.set_field(page, by(f, "I agree")["i"], "yes")["ok"]
    assert formview.set_field(page, by(f, "Why us")["i"], "Because of the data team.")["ok"]
    assert not formview.set_field(page, by(f, "Password")["i"], "x")["ok"]
    assert page.input_value("#em") == "me@example.com"
    assert page.eval_on_selector("#c", "e => e.options[e.selectedIndex].text") == "Germany"
    assert page.is_checked("input[value=n]") and page.is_checked("#ok")
    f2 = formview.read(page)
    assert by(f2, "Do you need visa")["value"] == "No" and by(f2, "I agree")["value"] == "yes"


def test_uploads_remove_and_attach(page, tmp_path):
    f = formview.read(page)
    up = next(x for x in f if x["kind"] == "file" and x["label"].startswith("Resume"))
    assert formview.clear_file(page, up["i"])["widget"]          # the widget's own Remove button was used
    assert next(x for x in formview.read(page) if x["label"].startswith("Resume"))["shown"] == []
    doc = tmp_path / "Reference_Amazon.pdf"
    doc.write_bytes(b"%PDF-1.4\n")
    formview.ALLOWED_ROOTS[:] = [tmp_path]
    assert formview.attach_paths(page, up["i"], [str(doc)], {})["ok"]
    assert next(x for x in formview.read(page) if x["label"].startswith("Resume"))["files"] == ["Reference_Amazon.pdf"]
    outside = tmp_path.parent / "elsewhere.pdf"
    outside.write_bytes(b"%PDF")
    assert not formview.attach_paths(page, up["i"], [str(outside)], {})["ok"]   # only allowed folders


def test_next_never_submits(page):
    assert formview.next_page(page)["clicked"] == "Next"
    assert page.title() == "NEXT"


ATTACH_FORMS = {
    "separate": "<label for=cv>Resume *</label><input id=cv type=file><label for=x>Additional documents</label><input id=x type=file>",
    "one_multi": "<label for=u>Upload your documents</label><input id=u type=file multiple>",
    "one_single": "<label for=u>Bewerbungsunterlagen</label><input id=u type=file>",
    "cv_only": "<label for=cv>Resume/CV *</label><input id=cv type=file>",
}


def _pdf(path, text="x"):
    from pypdf import PdfWriter
    w = PdfWriter(); w.add_blank_page(100, 100)
    with open(path, "wb") as fh:
        w.write(fh)
    return str(path)


@pytest.mark.parametrize("name", list(ATTACH_FORMS))
def test_prefill_puts_documents_wherever_possible(name, tmp_path):
    from playwright.sync_api import sync_playwright
    from jobagent.apply import form_prefill
    cv, letter = _pdf(tmp_path / "Alex_CV_ACME.pdf"), _pdf(tmp_path / "Alex_Cover_Letter_ACME.pdf")
    docs = [_pdf(tmp_path / "Reference.pdf"), _pdf(tmp_path / "Certificate.pdf")]

    class Rep:
        uploaded, not_attached = [], []
    Rep.uploaded, Rep.not_attached = [], []
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(); pg.set_content(f"<form>{ATTACH_FORMS[name]}</form>")
        form_prefill._attach(pg, pg.query_selector_all("input[type=file]"), cv, letter, docs, Rep)
        files = pg.evaluate("() => [...document.querySelectorAll('input[type=file]')].map(e => [...e.files].map(f => f.name))")
        b.close()
    if name == "separate":
        assert files == [["Alex_CV_ACME.pdf"], ["Alex_Documents_ACME.pdf"]]   # one-file extras field: letter + docs combined
    elif name == "one_multi":
        assert files == [["Alex_CV_ACME.pdf", "Alex_Cover_Letter_ACME.pdf", "Reference.pdf", "Certificate.pdf"]]
    elif name == "one_single":
        assert files == [["Alex_Bewerbungsunterlagen_ACME.pdf"]]
    else:   # a field clearly for the CV only gets the CV; the rest is reported, never silently dropped
        assert files == [["Alex_CV_ACME.pdf"]] and len(Rep.not_attached) == 3


def test_attach_several_add_and_combine(tmp_path):
    from playwright.sync_api import sync_playwright
    a, b2, c = (_pdf(tmp_path / n) for n in ("Alex_CV_X.pdf", "Ref_A.pdf", "Ref_B.pdf"))
    formview.ALLOWED_ROOTS[:] = [tmp_path]
    ctx = {"cv": a, "person": {"first_name": "Alex", "last_name": "Muster"}}
    with sync_playwright() as p:
        br = p.chromium.launch(); pg = br.new_page()
        pg.set_content("<label for=m>Attachments</label><input id=m type=file multiple><label for=s>One file</label><input id=s type=file>")
        f = formview.read(pg)
        m, single = f[0]["i"], f[1]["i"]
        assert formview.attach_paths(pg, m, [b2], ctx)["ok"]
        r = formview.attach_paths(pg, m, [c, a], ctx, add=True)            # added to Ref_A, CV first
        assert r["uploaded"] == ["Alex_CV_X.pdf", "Ref_A.pdf", "Ref_B.pdf"]
        r = formview.attach_paths(pg, single, [b2, a], ctx)               # one-file field: one combined PDF
        assert r["combined"] and r["uploaded"] == ["Alex_Muster_Bewerbungsunterlagen.pdf"]
        br.close()
