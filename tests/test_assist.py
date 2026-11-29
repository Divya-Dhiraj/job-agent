"""Tap-only phone form: password rules, account autofill, suggestion chips, accept-all, uploads."""
import re

import pytest

from jobagent.apply import assist, form_prefill
from jobagent.profile_schema import AnswerBank

ALLIANZ_RULES = """Password must be at least 10 characters long.
Password must not be longer than 18 characters.
Password must contain at least one upper case and one lower case letter.
Password must contain at least one number or punctuation character.
Password must not contain space or unicode characters."""

SIGNUP = f"""<html><body><form>
<label for=e1>Email Address: *</label><input id=e1 required>
<label for=e2>Retype Email Address: *</label><input id=e2 required>
<label for=p1>Choose Password: *</label><input id=p1 type=password required>
<ul>{''.join(f'<li>{l}</li>' for l in ALLIANZ_RULES.splitlines())}</ul>
<label for=p2>Retype Password: *</label><input id=p2 type=password required>
<label for=f>First Name: *</label><input id=f required>
<label for=l>Last Name: *</label><input id=l required>
<label for=c>Country *</label><select id=c required><option>Please select</option><option>France</option><option>Germany</option></select>
<fieldset><legend>Do you require visa sponsorship? *</legend>
 <label><input type=radio name=v value=y required> Yes</label><label><input type=radio name=v value=n> No</label></fieldset>
<label for=s>Desired salary *</label><input id=s required>
<label><input type=checkbox id=dp required> I agree to the privacy policy (Datenschutz)</label>
<label for=cv>Resume</label><input id=cv type=file>
<label for=docs>Additional documents</label><input id=docs type=file>
</form></body></html>"""


def bank():
    return AnswerBank(phone="+49 1", city="Munich", work_permit="EU Blue Card eligible", needs_visa_sponsorship=False,
                      earliest_start="immediately", notice_period="4 weeks",
                      salary={"expected_eur_gross_year": 60000}, willing_to_relocate=True,
                      custom={"Country of residence": "Germany"})


@pytest.fixture
def ctx(tmp_path):
    from pypdf import PdfWriter
    paths = []
    for n in ("Alex_Muster_CV_Allianz.pdf", "Alex_Muster_Cover_Letter_Allianz.pdf"):
        w = PdfWriter(); w.add_blank_page(100, 100); p = tmp_path / n; w.write(str(p)); paths.append(str(p))
    return {"bank": bank(), "person": {"first_name": "Alex", "last_name": "Muster", "email": "alex.muster@example.com"},
            "cv": paths[0], "letter": paths[1], "extra_docs": [], "role_answers": {}}


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    pg = browser.new_page()
    pg.set_default_timeout(form_prefill.STEP_TIMEOUT_MS)
    pg.set_content(SIGNUP)
    yield pg
    pg.close()


@pytest.fixture
def keychain(monkeypatch):
    store = {}
    monkeypatch.setattr(assist.secrets, "get", lambda k: store.get(k))
    monkeypatch.setattr(assist.secrets, "put", lambda k, v: store.__setitem__(k, v))
    return store


def test_password_rules_from_allianz_page():
    r = assist.password_rules(ALLIANZ_RULES)
    assert r["min"] == 10 and r["max"] == 18
    for _ in range(200):
        pw = assist.make_password(r)
        assert 10 <= len(pw) <= 18 and " " not in pw and pw.isascii()
        assert re.search(r"[A-Z]", pw) and re.search(r"[a-z]", pw) and re.search(r"\d", pw)


def test_password_rules_short_max_and_no_special():
    r = assist.password_rules("Between 8 and 12 characters. Must not contain special characters.")
    pw = assist.make_password(r)
    assert 8 <= len(pw) <= 12 and pw.isalnum()


def test_autofill_signup_page(page, ctx, keychain):
    res = assist.autofill(page, ctx)
    assert page.input_value("#e1") == page.input_value("#e2") == "alex.muster@example.com"
    assert page.input_value("#f") == "Alex" and page.input_value("#l") == "Muster"
    pw = page.input_value("#p1")
    assert pw and pw == page.input_value("#p2") and 10 <= len(pw) <= 18
    assert list(keychain.values()) == [pw] and res["password"].startswith("new strong password")
    assert not page.is_checked("#dp")                      # consent is never ticked by autofill
    assert any("CV" in u for u in res["uploaded"])
    # the password never shows up in what is read back for the phone / Telegram
    values = [f["value"] for f in form_prefill.read_fields(page)]
    assert pw not in values and "••••••••" in values


def test_password_reused_on_same_site(page, ctx, keychain):
    keychain["ats_pw:site"] = "Saved-Pass123"
    page.set_content(SIGNUP)
    assert assist.fill_passwords(page)["password"] == "reused the one saved for this site"
    assert page.input_value("#p1") == "Saved-Pass123"


def test_suggestions_and_accept_all(page, ctx, keychain):
    # chips: page options ranked by the answer bank; one clear match is picked by autofill itself
    assert assist.suggestions(page, {"label": "Country", "kind": "choice"}, ctx) == ["Germany"]
    assert assist.suggestions(page, {"label": "Do you require visa sponsorship?", "kind": "choice"}, ctx) == ["No"]
    assert assist.suggestions(page, {"label": "Desired salary", "kind": "text"}, ctx)[:3] == ["60000", "60.000", "65.000"]
    assist.autofill(page, ctx)
    assert page.eval_on_selector("#c", "e => e.value") == "Germany" and page.is_checked("input[value=n]")
    assert page.input_value("#s") == "60000"
    missing = assist.missing_with_suggestions(page, ctx)
    assert [m["suggestions"] for m in missing] == [["✅ I agree"]]    # only the consent box is left, for the user
    assert assist.apply_value(page, missing[0]["label"], "✅ I agree") and page.is_checked("#dp")
    # several answers in one go (Accept all)
    page.set_content(SIGNUP)
    for label, v in (("Country", "Germany"), ("Do you require visa sponsorship?", "No")):
        assert assist.apply_value(page, label, v)
    assert page.eval_on_selector("#c", "e => e.value") == "Germany"


def test_upload_chips_merge_into_single_field(page, ctx, tmp_path):
    docs = assist.documents(ctx)
    assert [d["id"] for d in docs][:2] == ["cv", "letter"]
    fields = assist.upload_fields(page)
    assert [f["label"] for f in fields] == ["Resume", "Additional documents"]
    r = assist.upload(page, ctx, ["cv", "letter"], field=1)
    assert r["ok"] and r["uploaded"] == ["Alex_Muster_Bewerbungsunterlagen_Allianz.pdf"]
    assert assist.upload_fields(page)[1]["files"] == ["Alex_Muster_Bewerbungsunterlagen_Allianz.pdf"]


def test_session_commands(page, ctx, keychain):
    from jobagent.apply.open_form import Session
    sess = Session(page, ctx)
    r = sess.execute({"cmd": "autofill"})
    assert r["filled"] >= 6 and r["missing"]
    box = page.query_selector("#p1").bounding_box()
    tap = sess.execute({"cmd": "tap", "x": box["x"] + 5, "y": box["y"] + 5})
    assert tap["focus"]["secret"] and tap["focus"]["value"] == ""   # password not sent to the phone
    r = sess.execute({"cmd": "fill_many", "items": [{"label": "Desired salary", "value": "65000"}]})
    assert r["done"]["Desired salary"] and page.input_value("#s") == "65000"
    assert sess.execute({"cmd": "suggest", "label": "Notice period"})["suggestions"] == ["4 weeks"]
    f = sess.execute({"cmd": "files"})
    assert len(f["fields"]) == 2 and f["docs"][0]["id"] == "cv"


def test_usual_password_used_when_it_fits(page, ctx, keychain):
    keychain["preferred_password"] = "Tommy@10xyz"          # 11 chars: fits Allianz' 10–18
    res = assist.fill_passwords(page)
    assert page.input_value("#p1") == page.input_value("#p2") == "Tommy@10xyz"
    assert res["password"] == "your usual password" and "password_note" not in res


def test_usual_password_too_short_gets_a_fitting_one_and_a_chip(page, ctx, keychain):
    keychain["preferred_password"] = "Tommy@10"             # 8 chars: Allianz needs 10–18
    res = assist.fill_passwords(page)
    pw = page.input_value("#p1")
    assert pw != "Tommy@10" and 10 <= len(pw) <= 18 and "doesn't meet" in res["password_note"]
    missing_pw = {"label": "Choose Password", "kind": "password"}
    assert assist.suggestions(page, missing_pw, ctx) == [assist.USUAL_CHIP, assist.NEW_CHIP]
    assert assist.apply_value(page, "Choose Password", assist.USUAL_CHIP)   # the user's tap overrides
    assert page.input_value("#p1") == page.input_value("#p2") == "Tommy@10"
    assert keychain["ats_pw:site"] == "Tommy@10"             # the site now remembers the chosen password


def test_password_chip_text_never_contains_the_password(page, ctx, keychain):
    keychain["preferred_password"] = "Tommy@10"
    chips = assist.suggestions(page, {"label": "Password", "kind": "password"}, ctx)
    assert all("Tommy" not in c for c in chips)


SF_LIKE = """<html><body><form>
<h2>Career Opportunities: Create an Account</h2>
<span id=vis>Make my profile visible to:*</span>
<div role=radiogroup aria-required=true aria-labelledby=vis>
 <div><span><input type=radio name=sp value=1 aria-label="All recruiters worldwide (recommended)"></span><label>All recruiters worldwide (recommended): may contact you.</label></div>
 <div><span><input type=radio name=sp value=0 aria-label="Only my jobs"></span><label>Only recruiters managing jobs I apply for.</label></div>
</div>
<a id=dp role=button aria-label="Consent Provide consent to create my candidate profile Required" href="#"
   onclick="document.getElementById('dlg').hidden=false;return false;">Provide consent to create my candidate profile</a>
<div id=dlg hidden>Privacy Information <button type=button>Proceed</button></div>
</form></body></html>"""

LOGIN = """<html><body><h2>Sign In</h2>Already have an account?
<label for=e>Email Address:*</label><input id=e required><label for=p>Password:*</label><input id=p type=password required>
<button>Sign In</button> Not a registered user yet? Create an account</body></html>"""


def test_signin_page_uses_saved_or_usual_password_and_never_invents_one(page, ctx, keychain):
    page.set_content(LOGIN)
    assert assist.is_signin(page)
    assert assist.fill_passwords(page)["password"].startswith("sign-in page")   # nothing known: no new password
    assert page.input_value("#p") == "" and keychain == {}
    keychain["preferred_password"] = "Tommy@10"
    assert "your usual password" in assist.fill_passwords(page)["password"]
    assert page.input_value("#p") == "Tommy@10" and list(keychain) == ["preferred_password"]
    page.set_content(SIGNUP)
    assert not assist.is_signin(page)


def test_successfactors_radiogroup_side_labels_and_consent_dialog(page, ctx):
    page.set_content(SF_LIKE)
    missing = {m["label"]: m for m in assist.missing_with_suggestions(page, ctx)}
    vis = missing["Make my profile visible to:"]
    assert vis["suggestions"][0].startswith("All recruiters worldwide (recommended)")
    consent = missing["Provide consent to create my candidate profile"]
    assert consent["kind"] == "consent" and consent["suggestions"] == [assist.CONSENT_CHIP]
    assert assist.apply_value(page, vis["label"], vis["suggestions"][0]) and page.is_checked("input[value='1']")
    assert assist.apply_value(page, consent["label"], assist.CONSENT_CHIP) and page.is_visible("#dlg")


def test_frame_fast_is_small_and_unchanged_frames_are_skipped(page, ctx):
    from jobagent.apply.open_form import Session
    page.set_viewport_size({"width": 412, "height": 860})
    sess = Session(page, ctx)
    fast = sess.execute({"cmd": "frame"})
    assert "jpeg" in fast and sess.execute({"cmd": "frame", "etag": fast["etag"]}).get("same")
    sharp = sess.execute({"cmd": "frame", "quality": "sharp"})
    assert len(fast["jpeg"]) <= len(sharp["jpeg"])


PREFILLED = """<html><body><form>
<label for=e1>Email Address: *</label><input id=e1 required value="my.other@mail.de">
<label for=f>First Name: *</label><input id=f required>
<label for=l>Last Name: *</label><input id=l required value="D.">
<label for=c>Country *</label><select id=c required><option value="">Please select</option><option>France</option><option selected>Germany</option></select>
<label for=c2>Country of residence *</label><select id=c2 required><option value="">Please select</option><option>France</option><option>Germany</option></select>
<fieldset><legend>Do you require visa sponsorship? *</legend>
 <label><input type=radio name=v value=y required checked> Yes</label><label><input type=radio name=v value=n> No</label></fieldset>
<label for=s>Desired salary *</label><input id=s required value="70000">
<label><input type=checkbox id=nl checked> Send me job alerts</label>
<div class=box><label for=cv>Resume</label><input id=cv type=file><span>My_Old_CV.pdf ✓ uploaded</span></div>
<div class=box><label for=cl>Cover letter</label><input id=cl type=file></div>
</form></body></html>"""


def test_autofill_never_overwrites_what_is_already_there(page, ctx, keychain):
    """You (or the site) filled some fields before pressing Fill: those stay exactly as they were."""
    page.set_content(PREFILLED)
    res = assist.autofill(page, ctx)
    assert page.input_value("#e1") == "my.other@mail.de"         # typed text kept
    assert page.input_value("#l") == "D."
    assert page.input_value("#s") == "70000"
    assert page.input_value("#f") == "Alex"                     # empty fields still get filled
    assert page.eval_on_selector("#c", "e => e.options[e.selectedIndex].text") == "Germany"
    assert page.eval_on_selector("#c2", "e => e.options[e.selectedIndex].text") == "Germany"   # placeholder = empty
    assert page.is_checked("input[name=v][value=y]")             # chosen radio kept (bank says no visa needed)
    assert page.is_checked("#nl")                                # ticked box never unticked
    assert page.eval_on_selector("#cv", "e => e.files.length") == 0                 # shown upload not replaced
    assert page.eval_on_selector("#cl", "e => e.files.length") == 1                 # empty letter box filled
    assert not any(u.startswith("CV") for u in res["uploaded"])


def test_upload_hint_text_elsewhere_does_not_block_the_cv(page, ctx, keychain):
    page.set_content("""<form><p>Files uploaded here are kept for 6 months. Accepted: .pdf, .docx</p>
      <div style="height:300px">Intro text</div><div><label for=cv>Resume</label><input id=cv type=file></div></form>""")
    assist.autofill(page, ctx)
    assert page.eval_on_selector("#cv", "e => e.files.length") == 1
