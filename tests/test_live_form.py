"""Open form window ↔ Telegram: fields filled on request, clicks, never the final Submit."""
import pytest

from jobagent.apply import form_prefill, live

FORM = """<html><body><form>
<label for=n>Full name *</label><input id=n required>
<label for=s>Salary expectations *</label><input id=s required>
<label for=c>Country</label><select id=c><option></option><option>Germany</option><option>France</option></select>
<fieldset><legend>Do you need visa sponsorship? *</legend>
 <label><input type=radio name=v value=y required> Yes</label><label><input type=radio name=v value=n> No</label></fieldset>
<label for=w>Why us? *</label><textarea id=w required></textarea>
<button type=button onclick="document.getElementById('step2').hidden=false">Next</button>
<div id=step2 hidden>step two</div>
<button type=submit>Submit application</button>
</form></body></html>"""


@pytest.fixture(scope="module")
def page():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_default_timeout(form_prefill.STEP_TIMEOUT_MS)
        pg.set_content(FORM)
        yield pg
        b.close()


def test_missing_then_fill_by_label(page):
    labels = [f["label"] for f in form_prefill.missing_fields(page)]
    assert "Full name" in labels and "Salary expectations" in labels and "Why us?" in labels
    assert form_prefill.fill_by_label(page, "Salary expectations", "55000")
    assert page.input_value("#s") == "55000"
    assert form_prefill.fill_by_label(page, "Country", "germany")
    assert form_prefill.fill_by_label(page, "Do you need visa sponsorship?", "No")
    assert page.is_checked("input[value=n]")
    assert form_prefill.fill_by_label(page, "Why us", "Because of the data team.")
    assert not form_prefill.fill_by_label(page, "Favourite colour", "blue")
    left = [f["label"] for f in form_prefill.missing_fields(page)]
    assert left == ["Full name"]


def test_click_never_submits(page):
    assert form_prefill.click_text(page, "Next") == "ok"
    assert page.is_visible("#step2")
    assert form_prefill.click_text(page, "Submit application") == "submit"
    assert form_prefill.click_text(page, "application") == "submit"   # partial text that hits the Submit button
    assert form_prefill.click_text(page, "Nope") == "not found"


def test_inbox_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(live, "LIVE_DIR", tmp_path)
    assert not live.is_open(7)
    live.write_state(7, [{"label": "Salary expectations"}])
    assert live.is_open(7) and live.missing_label(7, 0) == "Salary expectations" and live.missing_label(7, 3) is None
    live.post(7, {"do": "fill", "label": "Salary", "value": "55 000 €"})
    live.post(7, {"do": "shot"})
    assert [r["do"] for r in live.take(7)] == ["fill", "shot"]
    assert live.take(7) == []
    live.close(7)
    assert not live.is_open(7)


def test_session_commands_drive_the_page(page):
    """The phone page's commands (tap, type, choose, scroll, frame) work on a real page."""
    from jobagent.apply.open_form import Session
    page.set_content(FORM)
    sess = Session(page)
    box = page.query_selector("#n").bounding_box()
    r = sess.execute({"cmd": "tap", "x": box["x"] + 5, "y": box["y"] + 5})
    assert r["focus"]["label"].startswith("Full name")
    sess.execute({"cmd": "type", "text": "Alex Muster"})
    assert page.input_value("#n") == "Alex Muster"
    sess.execute({"cmd": "type", "text": "D. Muster", "replace": True})
    assert page.input_value("#n") == "D. Muster"
    box = page.query_selector("#c").bounding_box()
    r = sess.execute({"cmd": "tap", "x": box["x"] + 5, "y": box["y"] + 5})
    assert r["select"]["options"] == ["", "Germany", "France"]
    assert sess.execute({"cmd": "choose", "option": "France"})["ok"]
    assert page.eval_on_selector("#c", "e => e.value") == "France"
    assert sess.execute({"cmd": "key", "key": "Meta+Q"})["error"] == "key not allowed"
    f = sess.execute({"cmd": "frame"})
    assert f["jpeg"][:2] == b"\xff\xd8" and f["w"] > 0
    assert sess.execute({"cmd": "scroll", "dy": 300})["ok"]


ASHBY_LIKE = """<html><head><style>.req::after{content:'*';color:red}</style></head><body>
<fieldset><label class="title req">Type of Bachelor Degree</label>
 <div><label><input type=radio name=deg value=a> Bachelor of Arts</label></div>
 <div><label><input type=radio name=deg value=s> Bachelor of Science</label></div></fieldset>
<fieldset><label class="title req">What areas of Machine Learning would you like to work in?</label>
 <div><label><input type=checkbox name="Computer Vision"> Computer Vision</label></div>
 <div><label><input type=checkbox name="NLP"> NLP / LLMs</label></div></fieldset>
<fieldset><label class="title">Optional hobbies</label>
 <div><label><input type=checkbox name="a"> Chess</label></div><div><label><input type=checkbox name="b"> Running</label></div></fieldset>
<label><input type=checkbox required> I agree to the privacy policy</label>
</body></html>"""


def test_missing_finds_css_star_choice_and_checkbox_groups(page):
    page.set_content(ASHBY_LIKE)
    labels = [m["label"] for m in form_prefill.missing_fields(page)]
    assert labels == ["Type of Bachelor Degree", "What areas of Machine Learning would you like to work in?",
                      "I agree to the privacy policy"]
    page.check("input[value=s]"); page.check("input[name=NLP]")
    assert [m["label"] for m in form_prefill.missing_fields(page)] == ["I agree to the privacy policy"]
