"""The Chrome extension's fill engine (content.js, phone-bookmark mode) never overwrites what's already on the page."""
import json
from pathlib import Path

import pytest

ENGINE = (Path(__file__).parent.parent / "chrome-extension" / "content.js").read_text(encoding="utf-8")

PAGE = """<html><body><form>
<label for=e>Email *</label><input id=e required value="my.other@mail.de">
<label for=f>First name *</label><input id=f required>
<label for=c>Country *</label><select id=c required><option value="">Please select</option><option>France</option><option selected>Germany</option></select>
<label for=c2>Residence *</label><select id=c2 required><option value="">Please select</option><option>France</option><option>Germany</option></select>
<fieldset><legend>Visa sponsorship? *</legend><label><input type=radio name=v value=y checked> Yes</label><label><input type=radio name=v value=n> No</label></fieldset>
<label><input type=checkbox id=nl checked> Send me job alerts</label>
<label><input type=checkbox id=rel> Willing to relocate</label>
<div class=box><label for=cv>Resume</label><input id=cv type=file><span>My_Old_CV.pdf ✓ uploaded</span></div>
<div class=box><label for=cl>Cover letter</label><input id=cl type=file></div>
</form></body></html>"""

# what Job Agent would answer for every field (keys f0.. in page order, as content.js numbers them)
ANSWERS = {"my.other": "alex.muster@example.com", "First": "Alex", "Country": "France", "Residence": "Germany",
           "Visa": "No", "alerts": "no", "relocate": "yes"}


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _open(browser):
    pg = browser.new_page()
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"

    def fill(route):
        fields = json.loads(route.request.post_data)["fields"]
        values, files = {}, {}
        for f in fields:
            text = " ".join(str(f.get(k) or "") for k in ("label", "id", "name"))
            if f["type"] == "file":
                files[f["key"]] = {"ids": ["cv" if "Resume" in text else "letter"], "app": 1}
                continue
            for needle, v in ANSWERS.items():
                if needle.lower() in text.lower() or (needle == "my.other" and f.get("id") == "e"):
                    values[f["key"]] = v
                    break
        route.fulfill(json={"values": values, "files": files, "skipped": {}, "job": None, "cv": None})

    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))   # registered first = matched last (Playwright order)
    pg.route("**/api/ext/fill", fill)
    pg.route("**/api/ext/agent", lambda r: r.fulfill(json={"answers": {}}))
    pg.route("**/api/ext/file?*", lambda r: r.fulfill(body=pdf, headers={"X-Filename": "Alex_CV.pdf", "Content-Type": "application/pdf"}))
    pg.route("http://ja.test/form", lambda r: r.fulfill(body=PAGE, content_type="text/html"))
    pg.goto("http://ja.test/form")
    pg.evaluate("() => { window.__JA = {base: 'http://ja.test', token: 't'}; }")
    pg.add_script_tag(content=ENGINE)
    pg.wait_for_timeout(500)
    pg.locator("#fill").click()          # Playwright pierces the panel's open shadow root
    pg.wait_for_timeout(4500)
    return pg


def test_fill_keeps_existing_values(browser):
    pg = _open(browser)

    assert pg.input_value("#e") == "my.other@mail.de"                                     # typed text kept
    assert pg.input_value("#f") == "Alex"                                                # empty text filled
    assert pg.eval_on_selector("#c", "e => e.options[e.selectedIndex].text") == "Germany"  # chosen option kept
    assert pg.eval_on_selector("#c2", "e => e.options[e.selectedIndex].text") == "Germany" # placeholder = empty → filled
    assert pg.is_checked("input[name=v][value=y]")                                       # chosen radio kept
    assert pg.is_checked("#nl")                                                           # never unticked
    assert pg.is_checked("#rel")                                                          # empty box may be ticked
    assert pg.eval_on_selector("#cv", "e => e.files.length") == 0                         # shown upload kept
    assert pg.eval_on_selector("#cl", "e => e.files.length") == 1                         # empty upload filled
    pg.close()


def test_asks_before_overwriting(browser):
    pg = _open(browser)
    card = pg.locator("#ovbox")
    card.wait_for(timeout=15000)
    text = card.inner_text()
    assert "Already filled" in text and "my.other@mail.de" in text and "alex.muster@example.com" in text
    assert "Germany" in text and "France" in text and "Resume" in text
    pg.locator("#ovno").click()
    assert "nothing changed" in card.inner_text()
    assert pg.input_value("#e") == "my.other@mail.de"
    pg.close()

    pg = _open(browser)
    pg.locator("#ovbox").wait_for(timeout=15000)
    boxes = pg.locator("[data-ov]")
    labels = pg.locator("#ovbox label.need")
    for i in range(boxes.count()):                     # keep only the email ticked
        if "Email" not in labels.nth(i).inner_text():
            boxes.nth(i).uncheck()
    pg.locator("#ovyes").click()
    pg.locator("#ovbox .res").wait_for(timeout=15000)
    assert "Overwrote 1" in pg.locator("#ovbox").inner_text(), pg.locator("#ovbox").evaluate("e => e.outerHTML + ' open=' + e.open")
    assert pg.input_value("#e") == "alex.muster@example.com"
    assert pg.eval_on_selector("#c", "e => e.options[e.selectedIndex].text") == "Germany"   # unticked → kept
    assert pg.is_checked("#nl") and pg.eval_on_selector("#cv", "e => e.files.length") == 0
    pg.close()
