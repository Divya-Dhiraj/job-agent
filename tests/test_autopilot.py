"""Autopilot: Next/Continue clicking (never Submit), consent accept, remembered answers, email verification,
background notify, and the inbox check behind "I submitted it"."""
import pytest

from jobagent import db
from jobagent.apply import assist, dispatch, form_prefill, open_form, verify_email
from jobagent.models import Application, Job
from tests.test_assist import bank

STEPS = """<html><body><form id=f onsubmit="return false">
<div id=s1><label for=e>Email *</label><input id=e required>
 <button type=button onclick="if(document.getElementById('e').value){s1.hidden=true;s2.hidden=false}">Next</button></div>
<div id=s2 hidden><label for=c>City *</label><input id=c>
 <fieldset><legend>Work type</legend><label><input type=radio name=w value=a>Remote</label><label><input type=radio name=w value=b>Hybrid</label></fieldset>
 <button type=button onclick="s2.hidden=true;s3.hidden=false">Continue</button></div>
<div id=s3 hidden><label for=m>Message</label><textarea id=m></textarea>
 <button type=button id=send onclick="window.sent=1">Submit application</button></div>
</form></body></html>"""

CONSENT = """<html><body>
<a role=button aria-label="Consent Provide consent Required" href="#" onclick="dlg.hidden=false;return false;">Provide consent</a>
<div id=dlg role=dialog hidden><p>Privacy</p><button type=button onclick="window.ok=1;dlg.hidden=true">Proceed</button>
<button type=button>Decline</button></div></body></html>"""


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
    yield pg
    pg.close()


@pytest.fixture
def ctx():
    return {"bank": bank(), "person": {"first_name": "Alex", "last_name": "Muster", "email": "d@example.com"},
            "cv": None, "letter": None, "extra_docs": [], "role_answers": {}, "app_id": None}


def test_step_buttons_but_never_final_submit(page):
    for text, ok in (("Next", True), ("Continue", True), ("Weiter", True), ("Create Account", True), ("Sign In", True),
                     ("Submit application", False), ("Apply", False), ("Jetzt bewerben", False), ("Send", False),
                     ("Bewerbung absenden", False), ("Finish", False), ("Review and submit", False)):
        page.set_content(f"<button>{text}</button>")
        assert (assist.step_button(page) is not None) is ok, text


def test_advance_waits_for_required_fields_then_clicks(page):
    page.set_content(STEPS)
    assert assist.advance(page) is None                  # required email empty: don't move on
    page.fill("#e", "d@example.com")
    assert assist.advance(page) == "Next" and page.is_visible("#s2")
    assert assist.advance(page) is None                  # "City *" is required too
    page.fill("#c", "Munich")
    assert assist.advance(page) == "Continue" and page.is_visible("#s3")
    assert assist.advance(page) is None                  # only "Submit application" left
    assert not page.evaluate("window.sent")


def test_consent_tap_opens_and_accepts_dialog(page):
    page.set_content(CONSENT)
    assert assist.accept_consent(page, "Provide consent")
    assert page.evaluate("window.ok") == 1 and not page.is_visible("#dlg")


def test_remember_saves_choices_not_passwords(monkeypatch, ctx):
    saved, role = {}, {}
    monkeypatch.setattr("jobagent.apply.answers.save_custom_answer", lambda q, a: saved.__setitem__(q, a))
    monkeypatch.setattr("jobagent.assistant.save_form_answer", lambda app, q, a: role.__setitem__(q, a))
    ctx["app_id"] = 7
    assist.remember("Make my profile visible to:", "All recruiters", "choice", ctx)
    assist.remember("Choose Password", "Secret123!", "password", ctx)
    assist.remember("Consent", assist.CONSENT_CHIP, "consent", ctx)
    assist.remember("Why do you want to join us?", "Because " * 20, "text", ctx)
    assert saved == {"Make my profile visible to": "All recruiters"}
    assert list(role) == ["Why do you want to join us?"]
    assert ctx["bank"].custom["Make my profile visible to"] == "All recruiters"


def test_saved_answer_fills_next_time(page, ctx):
    ctx["bank"].custom["Preferred work type"] = "Hybrid"
    page.set_content("""<fieldset><legend>Preferred work type *</legend>
      <label><input type=radio name=w value=r required>Remote</label><label><input type=radio name=w value=h>Hybrid</label></fieldset>""")
    assert assist.fill_saved(page, ctx) == 1 and page.is_checked("input[value=h]")


def test_autopilot_walks_steps_and_notifies_in_background(page, ctx, monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr("jobagent.bot.notify.send_photo", lambda p, text, b=None: sent.append(text))
    monkeypatch.setattr("jobagent.bot.notify.send", lambda text, b=None: sent.append(text))
    monkeypatch.setattr("jobagent.apply.dispatch.phone_fill_button", lambda i: None)
    monkeypatch.setattr(open_form.live, "LIVE_DIR", tmp_path)
    monkeypatch.setattr(open_form.config, "DATA_DIR", tmp_path)
    (tmp_path / "live" / "1").mkdir(parents=True)
    page.set_content(STEPS)
    ctx["notify"] = True
    sess = open_form.Session(page, ctx)
    job = Job(company_name="ACME", title="Data Analyst", url="u", source="x")
    pilot = open_form.Autopilot(sess, 1, job, ctx, first_filled=False)
    import time
    for _ in range(40):
        pilot.sig_at -= 2           # skip the settle wait
        pilot.tick()
        if page.is_visible("#s3") and sent:
            break
        time.sleep(0.05)
    assert page.input_value("#e") == "d@example.com"            # filled by autopilot
    assert pilot.steps == ["Next", "Continue"] and page.is_visible("#s3")
    assert not page.evaluate("window.sent")                       # never the final submit
    assert sent and "Submit yourself" in sent[-1].replace("press the form's Submit yourself", "Submit yourself")


def test_verification_email_link_found(monkeypatch):
    import base64, time
    html = '<a href="https://career5.successfactors.eu/verify?token=abc">Verify</a> <a href="https://x.com/unsubscribe">u</a>'
    msg = {"id": "m", "internalDate": str(int(time.time() * 1000)),
           "payload": {"headers": [{"name": "Subject", "value": "Please verify your account"},
                                   {"name": "From", "value": "Allianz Careers <noreply@successfactors.eu>"}],
                       "mimeType": "text/html", "body": {"data": base64.urlsafe_b64encode(html.encode()).decode()}}}
    monkeypatch.setattr("jobagent.tracking.gmail_client.configured", lambda: True)
    monkeypatch.setattr("jobagent.tracking.gmail_client.search", lambda q, n=50: [{"id": "m"}])
    monkeypatch.setattr("jobagent.tracking.gmail_client.get_message", lambda i: msg)
    found = verify_email.find("https://career5.successfactors.eu/career?company=AZ", "Allianz in Deutschland", time.time() - 30)
    assert found["link"] == "https://career5.successfactors.eu/verify?token=abc"
    assert verify_email.find("https://other.example/x", "Bosch", time.time() + 3600) is None   # too old


def make_app():
    with db.session() as s:
        j = Job(company_name="Allianz", title="Engineer", url="u", source="x", status="approved")
        s.add(j); s.commit(); s.refresh(j)
        a = Application(job_id=j.id, status="approved", channel="form")
        s.add(a); s.commit(); s.refresh(a)
        return a.id


def test_i_submitted_it_checks_inbox_then_asks(monkeypatch):
    app_id = make_app()
    monkeypatch.setattr(dispatch, "check_confirmation_email", lambda i: False)
    r = dispatch.confirm_submitted(app_id)
    assert r["state"] == "needs_confirm" and "Are you sure" in r["message"]
    with db.session() as s:
        assert s.get(Application, app_id).status == "approved"       # nothing marked yet
    r = dispatch.confirm_submitted(app_id, sure=True)
    assert r["state"] == "marked"
    with db.session() as s:
        a = s.get(Application, app_id)
        assert a.status == "submitted" and a.quality_report["user_confirmed_submit"]


def test_i_submitted_it_with_email_found(monkeypatch):
    app_id = make_app()
    monkeypatch.setattr(dispatch, "check_confirmation_email", lambda i: True)
    assert dispatch.confirm_submitted(app_id)["state"] == "confirmed"


def test_queue_skips_job_boards_and_email(monkeypatch):
    from jobagent.apply import queue_runner
    with db.session() as s:
        for url, ch in (("https://jobs.lever.co/acme/1", "form"), ("https://www.linkedin.com/jobs/1", "pack"),
                        ("https://acme.de", "email")):
            j = Job(company_name="A", title="T", url=url, apply_url=url, source="x")
            s.add(j); s.commit(); s.refresh(j)
            s.add(Application(job_id=j.id, status="approved", channel=ch)); s.commit()
    monkeypatch.setattr(queue_runner.live, "is_open", lambda i: False)
    assert len(queue_runner.eligible()) == 1


def test_auto_login_only_with_the_sites_saved_password(page, monkeypatch):
    store = {}
    monkeypatch.setattr(assist.secrets, "get", lambda k: store.get(k))
    page.set_content("""<h2>Sign In</h2><label for=e>Email *</label><input id=e value=d@example.com>
      <label for=p>Password *</label><input id=p type=password value=x><button type=button onclick="window.in=1">Sign In</button>""")
    assert assist.advance(page) is None and not page.evaluate("window.in")      # usual/guessed password: you press it
    store["ats_pw:site"] = "Saved-123abc"
    assert assist.advance(page) == "Sign In" and page.evaluate("window.in") == 1


def test_whole_page_picture_and_tap_far_down(page, ctx):
    """Whole-page mode: one tall picture (scrolled on the phone); a tap far down lands on the right field."""
    page.set_viewport_size({"width": 412, "height": 860})
    page.set_content("<div style='height:2500px'>top</div><label for=z>Far field</label><input id=z>")
    sess = open_form.Session(page, ctx)
    f = sess.execute({"cmd": "frame", "full": True})
    assert f["h"] > 2500 and f["w"] == 412
    y = page.evaluate("document.getElementById('z').getBoundingClientRect().top + scrollY") + 5
    r = sess.execute({"cmd": "tap", "x": 20, "y": y, "page": True})
    assert r["focus"]["label"].startswith("Far field")
    sess.execute({"cmd": "type", "text": "hello"})
    assert page.input_value("#z") == "hello"


GRID = """<html><body style="margin:0">""" + "".join(
    f"<button id=t{i} style='width:180px;height:180px' onclick=\"this.dataset.on = this.dataset.on ? '' : '1'\">{i}</button>"
    for i in range(4)) + "</body></html>"


def test_captcha_puzzle_taps_select_several_squares(page, ctx):
    """A CAPTCHA grid: the picture shows the screen (no resizing under the puzzle) and every tapped square sticks."""
    page.set_viewport_size({"width": 412, "height": 860})
    page.route("https://newassets.hcaptcha.com/**", lambda r: r.fulfill(body=GRID, content_type="text/html"))
    page.set_content("<div style='height:1300px'>form</div><iframe id=ch style='position:absolute;top:1200px;left:10px;"
                     "width:380px;height:380px;border:0' src='https://newassets.hcaptcha.com/captcha/v1/x/static/hcaptcha.html#frame=challenge'></iframe>"
                     "<div style='height:1500px'></div>")
    page.wait_for_timeout(500)
    sess = open_form.Session(page, ctx)
    f = sess.execute({"cmd": "frame", "full": True})
    assert f["captcha"] and f["h"] == 860                     # one screen, puzzle scrolled into view
    frame = page.frame_locator("#ch")
    for i in (0, 3, 1):
        box = frame.locator(f"#t{i}").bounding_box()
        sess.execute({"cmd": "tap", "x": box["x"] + 20, "y": box["y"] + 20, "page": False})
        sess.execute({"cmd": "frame", "full": True})           # the phone refreshes the picture after each tap
    on = [frame.locator(f"#t{i}").get_attribute("data-on") for i in range(4)]
    assert on == ["1", "1", None, "1"]
