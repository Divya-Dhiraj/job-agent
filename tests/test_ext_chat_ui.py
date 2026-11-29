"""💬 The chat box in the extension panel (content.js, phone-bookmark mode) carries out the server's actions."""
import json
from pathlib import Path

import pytest

ENGINE = (Path(__file__).parent.parent / "chrome-extension" / "content.js").read_text(encoding="utf-8")
PAGE = """<html><body><form>
<label for=li>LinkedIn</label><input id=li value="old value">
<label for=np>Notice period</label><select id=np><option value="">Please select</option><option>1 month</option><option>3 months</option></select>
<div><label for=ph>Bewerbungsfoto</label><input id=ph type=file accept="image/*"></div>
</form></body></html>"""


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def test_chat_fills_the_focused_field_and_offers_the_new_document(browser):
    pg = browser.new_page()
    seen = {}

    def chat(route):
        body = json.loads(route.request.post_data)
        seen.update(body)
        li = next(f for f in body["fields"] if f.get("id") == "li")
        np_ = next(f for f in body["fields"] if f.get("id") == "np")
        ph = next(f for f in body["fields"] if f.get("id") == "ph")
        route.fulfill(json={"reply": "Done — and here's your note.", "actions": [
            {"type": "fill", "key": body["focused"], "value": "https://linkedin.com/in/alex"},
            {"type": "fill", "key": np_["key"], "value": "3 months"},
            {"type": "attach", "key": ph["key"], "spec": {"ids": ["photo"], "combine": False, "app": None}},
            {"type": "saved", "question": "Notice period", "value": "3 months"}],
            "document": {"ids": ["chat:Note.pdf"], "combine": False, "app": None, "label": "📝 Short note"}})

    jpg = b"\xff\xd8\xff\xe0" + b"0" * 64
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/chat", chat)
    pg.route("**/api/ext/file?*", lambda r: r.fulfill(body=jpg, headers={"X-Filename": "Alex_Muster_Photo.jpg", "Content-Type": "image/jpeg"}))
    pg.route("http://ja.test/form", lambda r: r.fulfill(body=PAGE, content_type="text/html"))
    pg.goto("http://ja.test/form")
    pg.evaluate("() => { window.__JA = {base: 'http://ja.test', token: 't'}; }")
    pg.add_script_tag(content=ENGINE)
    pg.wait_for_timeout(400)

    pg.click("#li")                                   # "this field"
    pg.locator("#q").fill("put my LinkedIn in this field, notice 3 months, attach my photo")
    pg.locator("#q").press("Enter")
    pg.locator(".m.agent .did").wait_for(timeout=8000)

    assert seen["message"].startswith("put my LinkedIn")
    assert next(f for f in seen["fields"] if f.get("id") == "li")["value"] == "old value"   # current value sent
    assert pg.input_value("#li") == "https://linkedin.com/in/alex"   # you asked → it may replace
    assert pg.eval_on_selector("#np", "e => e.options[e.selectedIndex].text") == "3 months"
    assert pg.eval_on_selector("#ph", "e => [e.files.length, e.files[0].type, e.files[0].name]") == [1, "image/jpeg", "Alex_Muster_Photo.jpg"]
    did = pg.locator(".m.agent .did").inner_text()
    assert "Filled “LinkedIn”" in did and "Saved “Notice period”" in did
    assert "Short note" in pg.locator(".m.agent .chip").inner_text()          # the new document, ready to drag / ⬇
    assert pg.locator(".m.you").inner_text().startswith("put my LinkedIn")
    pg.close()


JOB_AD = """<html><head><title>Data Analyst – Acme Careers</title>
<script type="application/ld+json">{"@type": "JobPosting", "title": "Data Analyst (m/w/d)", "hiringOrganization": {"name": "Acme GmbH"},
 "jobLocation": {"address": {"addressLocality": "Berlin"}}, "description": "<p>Wir suchen einen Data Analyst mit SQL und Power BI für unser Team in Berlin. Aufgaben: Dashboards bauen, Kennzahlen definieren.</p>"}</script>
</head><body><h1>Data Analyst (m/w/d)</h1><p>Wir suchen einen Data Analyst.</p></body></html>"""

FORM_DE = """<html><body><p>Ihre Bewerbung bei der Acme GmbH. Bitte füllen Sie alle Felder aus, damit wir Ihre Unterlagen prüfen können.</p>
<form><label for=w>Warum möchten Sie bei uns arbeiten?</label><textarea id=w required></textarea>
<label for=r>Reisebereitschaft</label><select id=r required><option value="">Bitte wählen</option><option>Keine</option><option>Gelegentlich</option></select>
<label for=g>Geschlecht</label><select id=g><option value="">Bitte wählen</option><option>weiblich</option><option>männlich</option></select></form></body></html>"""


def _engine(pg, url, html):
    pg.route(url, lambda r: r.fulfill(body=html, content_type="text/html; charset=utf-8"))
    pg.goto(url)
    pg.evaluate("() => { window.__JA = {base: 'http://ja.test', token: 't'}; }")
    pg.add_script_tag(content=ENGINE)
    pg.wait_for_timeout(500)


def test_own_job_ad_offers_cv_and_letter(browser):
    pg = browser.new_page()
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={"files": [], "job": None}))
    _engine(pg, "http://ja.test/job", JOB_AD)
    box = pg.locator("#prep > details")
    box.wait_for(timeout=5000)                         # appears by itself on a job ad Job Agent doesn't know
    assert pg.input_value("#pTitle") == "Data Analyst (m/w/d)" and pg.input_value("#pCompany") == "Acme GmbH"
    pg.close()


def test_left_questions_shown_in_english_and_guesses_marked(browser):
    pg = browser.new_page()
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/fill", lambda r: r.fulfill(json={"values": {}, "files": {}, "skipped": {}, "job": None, "cv": None}))

    def agent(route):
        f = {x["label"]: x["key"] for x in json.loads(route.request.post_data)["fields"]}
        route.fulfill(json={"answers": {f["Geschlecht"]: {"value": "weiblich", "kind": "guess", "why": "from your saved Anrede: Frau"}}})
    pg.route("**/api/ext/agent", agent)
    pg.route("**/api/ext/translate", lambda r: r.fulfill(json={"lang": "de", "en": {
        "Warum möchten Sie bei uns arbeiten?": "Why do you want to work with us?", "Reisebereitschaft": "Willingness to travel",
        "Keine": "None", "Gelegentlich": "Occasionally", "Geschlecht": "Gender"}}))
    _engine(pg, "http://ja.test/form", FORM_DE)
    pg.locator("#fill").click()
    pg.locator("#work .need").first.wait_for(timeout=8000)
    work = pg.locator("#work").inner_text()
    assert "Warum möchten Sie bei uns arbeiten?" in work and "🌐 Why do you want to work with us?" in work
    assert "🌐 Willingness to travel" in work and "Gelegentlich — Occasionally" in pg.locator("#work select").first.inner_text()
    folded = pg.locator("#work").text_content()            # "Agent wrote" is folded while questions are left
    assert "🤔 weiblich" in folded and "from your saved Anrede" in folded
    assert "Bitte wählen" not in pg.locator("#work select").first.inner_text()            # placeholder isn't a choice
    assert pg.eval_on_selector("#g", "e => e.options[e.selectedIndex].text") == "weiblich"
    pg.close()


KELVION_LIKE = """<html><head><meta charset="utf-8"><title>Detail | Kelvion</title></head><body>
<header><input placeholder="Suche"><input name="newsletter" placeholder="E-Mail"></header>
<h1 style="text-transform:uppercase">Inhouse Consultant SAP Controlling(CO) / S/4HANA (m/w/d)</h1>
<p>Ihre Aufgaben: SAP CO, S/4HANA ...</p>
<form><input name="name" placeholder="Name"><input name="mail" placeholder="E-Mail"><textarea name="msg"></textarea></form>
</body></html>"""


def test_cv_and_letter_button_always_there(browser):
    """A job page with other fields (search, newsletter, contact form): the button is always in the panel."""
    pg = browser.new_page()
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={"files": [], "job": None}))
    pg.route("**/api/ext/cv-suggest", lambda r: r.fulfill(json={"cv": "sap", "label": "🧾 SAP Master CV", "reason": "SAP in the job title",
        "choices": {"analyst": "📊 Analyst Master CV", "ai": "🤖 AI & ML Master CV", "developer": "💻 Developer Master CV", "sap": "🧾 SAP Master CV"}}))
    _engine(pg, "http://ja.test/de/karriere/jobs/detail/inhouse-consultant-sap", KELVION_LIKE)
    pg.locator("#prep > details").wait_for(state="attached", timeout=5000)     # folded card offered by itself
    pg.locator("#tailor").click()
    assert pg.locator("#prep > details").evaluate("d => d.open")
    assert pg.input_value("#pTitle") == "Inhouse Consultant SAP Controlling(CO) / S/4HANA (m/w/d)"   # not CSS capitals
    assert pg.input_value("#pCompany") == "Kelvion"            # from the page title "Detail | Kelvion"
    pg.locator("#pCvWhy", has_text="SAP in the job title").wait_for(timeout=5000)
    assert pg.locator("#pCv option").first.inner_text() == "⚡ Auto — 🧾 SAP Master CV"     # suggested, shown before you start
    sent = []
    pg.route("**/api/ext/prepare", lambda r: sent.append(r.request.post_data) or r.fulfill(json={"error": "boom"}))
    pg.locator("#pCompany").fill("")
    pg.locator("#pGo").click()
    pg.wait_for_timeout(300)
    assert sent == [] and "Type the company first" in pg.locator("#pOut").inner_text()   # checked before sending
    pg.locator("#pCompany").fill("Kelvion")
    pg.locator("#pJd").fill("Ihre Aufgaben: SAP CO und S/4HANA Einführung, Controlling-Prozesse. " * 5)   # tiny page: ad pasted
    pg.locator("#pCv").select_option("analyst")                                           # yours to change
    pg.locator("#pGo").click()
    pg.locator("#pOut .err", has_text="boom").wait_for(timeout=5000)
    assert len(sent) == 1 and "boom" in pg.locator("#pOut").inner_text()                   # server message shown
    assert json.loads(sent[0])["base_cv"] == "analyst"                                      # your choice is sent
    pg.close()


def test_copy_for_claude(browser):
    ctx = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
    pg = ctx.new_page()
    seen = {}
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/claude-brief", lambda r: seen.update(json.loads(r.request.post_data)) or
             r.fulfill(json={"text": "Please fill the job application form… ABOUT ME"}))
    _engine(pg, "http://ja.test/form", FORM_DE)
    # http test page: no clipboard API, so the fallback copy runs — record what it copies
    pg.evaluate("""() => { window.__copied = null; const sel = HTMLTextAreaElement.prototype.select;
        HTMLTextAreaElement.prototype.select = function(){ window.__copied = this.value; return sel.call(this); };
        document.execCommand = () => true; }""")
    pg.locator("#toClaude").click()
    pg.locator("#out .res", has_text="Copied for Claude").wait_for(timeout=5000)
    assert pg.evaluate("window.__copied").startswith("Please fill the job application form")
    assert seen["url"] == "http://ja.test/form"
    ctx.close()


MODAL_PAGE = """<html><head><meta charset="utf-8"></head><body><h1>Apply</h1>
<dialog id="d"><h2>Apply to Unit8</h2><textarea id="msg"></textarea><button>Next</button></dialog>
<div id="trap" role="dialog" aria-modal="true" hidden style="position:fixed;inset:10% 20%;background:#fff;border:1px solid">
  <input id="t1"><button>Weiter</button></div>
<script>
// a typical focus trap: focus outside the pop-up is pulled back into it
document.addEventListener("focusin", e => { const t = document.getElementById("trap");
  if (!t.hidden && !t.contains(e.target)) document.getElementById("t1").focus(); }, true);
</script></body></html>"""


@pytest.mark.parametrize("kind", ["native modal dialog", "focus trap"])
def test_panel_works_while_a_site_popup_is_open(browser, kind):
    pg = browser.new_page()
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    _engine(pg, "http://ja.test/apply", MODAL_PAGE)
    pg.locator("#q").wait_for()                                      # panel is open (it opens itself in this test mode)
    if kind == "native modal dialog":
        pg.evaluate("document.getElementById('d').showModal()")
    else:
        pg.evaluate("document.getElementById('trap').hidden = false")
    pg.wait_for_timeout(500)                                           # the panel moves into the pop-up
    pg.locator("#q").click()
    pg.keyboard.type("put my LinkedIn here")
    assert pg.locator("#q").input_value() == "put my LinkedIn here"   # typing reaches the panel
    pg.locator("#tailor").click()                                      # buttons work
    assert pg.locator("#prep > details").evaluate("d => d.open")
    if kind == "native modal dialog":
        pg.evaluate("document.getElementById('d').close()")
    else:
        pg.evaluate("document.getElementById('trap').hidden = true")
    pg.wait_for_timeout(500)
    assert pg.evaluate("document.getElementById('job-agent-autofill').parentNode === document.documentElement")   # back home
    assert pg.locator("#q").input_value() == "put my LinkedIn here"   # nothing lost on the move
    pg.close()


def test_files_refresh_after_you_edit_them(browser):
    """Coming back to the tab after changing the CV in the dashboard: the extension hands out the new file."""
    pg = browser.new_page()
    state = {"v": "1", "downloads": []}
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/kit", lambda r: r.fulfill(json={"job": None, "files": [
        {"ids": ["cv"], "combine": False, "app": 7, "label": "📄 CV", "v": state["v"]}]}))
    def file(route):
        state["downloads"].append(state["v"])
        route.fulfill(body=f"%PDF-1 version {state['v']}".encode(), headers={"X-Filename": "CV.pdf", "Content-Type": "application/pdf"})
    pg.route("**/api/ext/file?*", file)
    _engine(pg, "http://ja.test/apply", "<html><body><form><input type=file id=up></form></body></html>")
    pg.wait_for_timeout(800)
    assert state["downloads"] == ["1"]                          # fetched once and kept
    state["v"] = "2"                                            # edited in the dashboard
    pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    pg.wait_for_timeout(800)
    assert state["downloads"] == ["1", "2"]                     # the new version, downloaded right away
    pg.close()


LINKEDIN_SEARCH = """<html><head><meta charset="utf-8"><title>(3) Jobs | LinkedIn</title></head><body>
<nav><a>Home</a><a>My Network</a><input placeholder="Search"></nav>
<main><ul class="jobs-list"><li>Werkstudent Marketing — Foo AG</li><li>Junior Data Analyst — Bar GmbH</li></ul>
<div class="jobs-search__job-details">
 <div class="job-details-jobs-unified-top-card__company-name"><a href="#">Siemens</a></div>
 <div class="job-details-jobs-unified-top-card__job-title"><h1>SAP FICO Consultant (m/w/d)</h1></div>
 <div class="job-details-jobs-unified-top-card__primary-description-container"><span class="tvm__text">München, Bayern</span></div>
 <div id="job-details"><h2>About the job</h2><p>%s</p></div>
</div></main></body></html>""" % ("You configure SAP FI and CO modules in S/4HANA and support month-end closing. " * 8)


def test_linkedin_reads_the_clicked_job_and_follows_clicks(browser):
    """LinkedIn search: title / company / ad text come from the job pane; clicking another job updates the card;
    the four master CVs are always offered, even when Job Agent can't be asked."""
    pg = browser.new_page()
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={"files": [], "job": None}))
    asked = []
    pg.route("**/api/ext/cv-suggest", lambda r: asked.append(json.loads(r.request.post_data)) or r.fulfill(status=500, body="down"))
    _engine(pg, "http://www.linkedin.com/jobs/search/?currentJobId=111", LINKEDIN_SEARCH)
    pg.locator("#tailor").click()
    pg.locator("#prep > details[open]").wait_for(timeout=5000)
    assert pg.input_value("#pTitle") == "SAP FICO Consultant (m/w/d)" and pg.input_value("#pCompany") == "Siemens"
    vals = pg.eval_on_selector_all("#pCv option", "os => os.map(o => o.value)")
    assert vals == ["auto", "analyst", "ai", "developer", "sap"]                  # not just "Auto"
    pg.locator("#pCvWhy", has_text="pick one yourself").wait_for(timeout=5000)     # the failure is said, not swallowed
    assert asked and "month-end closing" in asked[0]["text"] and "My Network" not in asked[0]["text"]   # the ad, not the page
    # you click another job in the list: LinkedIn swaps the pane and the URL without a reload
    pg.evaluate("""() => { history.pushState({}, '', '/jobs/search/?currentJobId=222');
      document.querySelector('.job-details-jobs-unified-top-card__job-title h1').textContent = 'Junior Data Analyst';
      document.querySelector('.job-details-jobs-unified-top-card__company-name a').textContent = 'Bar GmbH';
      document.querySelector('#job-details p').textContent = 'SQL, Power BI and Python dashboards for sales. '.repeat(10); }""")
    pg.wait_for_timeout(2000)
    assert pg.input_value("#pTitle") == "Junior Data Analyst" and pg.input_value("#pCompany") == "Bar GmbH"
    assert "Power BI" in asked[-1]["text"]                                         # suggestion re-asked for the new job
    # what you typed yourself stays
    pg.locator("#pCompany").fill("Bar Analytics GmbH")
    pg.evaluate("""() => { history.pushState({}, '', '/jobs/search/?currentJobId=333');
      document.querySelector('.job-details-jobs-unified-top-card__job-title h1').textContent = 'BI Developer';
      document.querySelector('.job-details-jobs-unified-top-card__company-name a').textContent = 'Baz SE'; }""")
    pg.wait_for_timeout(2000)
    assert pg.input_value("#pTitle") == "BI Developer" and pg.input_value("#pCompany") == "Bar Analytics GmbH"
    sent = []
    pg.route("**/api/ext/prepare", lambda r: sent.append(json.loads(r.request.post_data)) or r.fulfill(json={"error": "stop"}))
    pg.locator("#pCv").select_option("sap")
    pg.locator("#pGo").click()
    pg.locator("#pOut .err").wait_for(timeout=5000)
    assert sent[0]["base_cv"] == "sap" and "Power BI" in sent[0]["text"] and sent[0]["location"] == "München, Bayern"
    pg.close()


def test_cv_progress_says_clearly_when_it_is_done(browser):
    """While Resume Matcher works: a checklist + timer ('not ready yet'); when done: ✅ ready, files refreshed."""
    pg = browser.new_page()
    kits = []
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={"files": [], "job": None}))
    pg.route("**/api/ext/kit*", lambda r: kits.append(1) or r.fulfill(json={"files": [], "job": None}))
    pg.route("**/api/ext/cv-suggest", lambda r: r.fulfill(json={"cv": "analyst", "label": "📊 Analyst Master CV",
        "reason": "the ad is mostly analyst work", "choices": {"analyst": "📊 Analyst Master CV"}}))
    polls = []

    def prepare(route):
        if route.request.method == "POST":
            return route.fulfill(json={"key": "k1", "status": "running", "steps": []})
        polls.append(1)
        steps = ["Job: Consultant Finance — 5D Institut", "Filters: passed", "Read the ad (m): German C1",
                 "Match score (m, analyst CV): 70/100", "Tailoring CV + cover letter in Resume Matcher (takes a few minutes)…"]
        if len(polls) < 2:
            return route.fulfill(json={"status": "running", "steps": steps})
        route.fulfill(json={"status": "ready", "application_id": 9, "quality_ok": True,
                            "steps": steps + ["Quality check passed after 1 attempt(s). Ready in Review."]})
    pg.route("**/api/ext/prepare*", prepare)
    _engine(pg, "http://www.linkedin.com/jobs/search/?currentJobId=111", LINKEDIN_SEARCH)
    pg.locator("#tailor").click()
    pg.locator("#prep > details[open]").wait_for(timeout=5000)
    pg.locator("#pGo").click()
    pg.locator("#pOut", has_text="Not ready yet").wait_for(timeout=5000)
    out = pg.locator("#pOut").inner_text()
    assert "✅ Read the job ad" in out and "🔄 Tailoring CV + letter in Resume Matcher" in out and "▫️ Fact-check" in out
    assert "general files" in out and pg.locator("#pGo").inner_text().startswith("Working… 0:0")
    before = len(kits)
    pg.locator("#prep", has_text="are ready").wait_for(timeout=9000)
    assert "Took 0:0" in pg.locator("#prep").inner_text()
    pg.wait_for_timeout(500)
    assert len(kits) > before                                  # files list reloaded with the new CV + letter
    pg.wait_for_timeout(1200)                                  # the job-change watcher doesn't crash on the done card
    pg.close()


def test_site_search_bar_is_not_learned(browser):
    """LinkedIn's "Describe the job you want" search bar is never saved as a form answer."""
    pg = browser.new_page()
    learned = []
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/learn", lambda r: learned.append(json.loads(r.request.post_data)) or r.fulfill(json={"saved": 0, "items": []}))
    pg.route("**/api/ext/fill", lambda r: r.fulfill(json={"values": {}, "files": {}, "skipped": {}, "job": None, "cv": None}))
    _engine(pg, "http://www.linkedin.com/jobs/apply", """<html><body>
      <header><input role="combobox" aria-label="Describe the job you want"></header>
      <form><label for=c>City</label><input id=c><button type=submit>Next</button></form></body></html>""")
    pg.locator("#fill").click()
    pg.wait_for_timeout(800)
    pg.fill("header input", "analyst posted in the past 24 hours")
    pg.fill("#c", "Stuttgart")
    pg.evaluate("() => document.querySelector('form').dispatchEvent(new Event('submit', {bubbles: true}))")
    pg.wait_for_timeout(800)
    labels = [i["label"] for x in learned for i in x["items"]]
    assert "City" in labels and not any("Describe" in l for l in labels)
    pg.close()


NO_AD = """<html><head><meta charset="utf-8"><title>Bewerbung | Acme</title></head><body>
<main><h1>Data Analyst (m/w/d)</h1><p>Jetzt bewerben</p></main></body></html>"""
AD_TEXT = "Your tasks: SQL, Power BI dashboards and Python for the sales team. " * 8


def test_paste_or_find_the_ad_when_the_page_has_none(browser):
    pg = browser.new_page()
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={"files": [], "job": None}))
    pg.route("**/api/ext/cv-suggest", lambda r: r.fulfill(json={"cv": "analyst", "label": "📊 Analyst Master CV", "reason": "x",
                                                               "choices": {"analyst": "📊 Analyst Master CV"}}))
    pg.route("**/api/ext/find-jd", lambda r: r.fulfill(json={"message": "Found 1 matching ad — check it and press Use this ad.",
        "found": [{"url": "https://acme.jobs.personio.de/job/1", "title": "Data Analyst (m/w/d)", "company": "Acme",
                   "location": "Berlin", "words": 96, "preview": AD_TEXT[:300], "text": AD_TEXT}]}))
    sent = []
    pg.route("**/api/ext/prepare*", lambda r: sent.append(json.loads(r.request.post_data)) or r.fulfill(json={"error": "stop"}))
    _engine(pg, "http://acme.test/bewerbung", NO_AD)
    pg.locator("#tailor").click()
    pg.locator("#prep > details[open]").wait_for(timeout=5000)
    pg.locator("#pCompany").fill("Acme")
    assert "no job ad found on this page" in pg.locator("#pJdInfo").inner_text()
    assert pg.locator("#pJdBox").evaluate("d => d.open")                            # opened for you
    pg.locator("#pGo").click()
    pg.locator("#pOut .err", has_text="paste it under Job description").wait_for(timeout=3000)
    assert sent == []                                                                 # not sent without an ad
    pg.locator("#pFind").click()
    pg.locator("#pFound", has_text="personio.de").wait_for(timeout=5000)
    assert sent == [] and pg.input_value("#pJd") == ""                               # nothing used before you confirm
    pg.locator("[data-use='0']").click()
    assert pg.input_value("#pJd") == AD_TEXT and "from acme.jobs.personio.de" in pg.locator("#pJdInfo").inner_text()
    pg.locator("#pGo").click()
    pg.locator("#pOut .err", has_text="stop").wait_for(timeout=5000)
    assert sent[0]["text"] == AD_TEXT.strip()
    # or simply paste it yourself
    pg.locator("#pJd").fill("Pasted ad. " + AD_TEXT)
    assert "pasted by you" in pg.locator("#pJdInfo").inner_text()
    pg.close()


def test_panel_starts_over_when_you_open_another_job(browser):
    """LinkedIn: the previous job's result, header and files go when you click another job; ↺ does it by hand."""
    pg = browser.new_page()
    kits = []

    def kit(route):
        kits.append(1)
        job = {"app_id": 26, "title": "Consultant Finance", "company": "5D Institut"} if len(kits) == 1 else None
        route.fulfill(json={"job": job, "files": [{"ids": ["cv"], "combine": False, "app": 26, "label": "📄 CV — made for 5D Institut", "v": "1"}]
                            if job else [{"ids": ["base:analyst"], "combine": False, "app": None, "label": "📄 CV — general (Analyst master, not tailored)", "v": "1"}]})
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/kit*", kit)
    pg.route("**/api/ext/file?*", lambda r: r.fulfill(body=b"%PDF-1.4", headers={"X-Filename": "cv.pdf", "Content-Type": "application/pdf"}))
    pg.route("**/api/ext/cv-suggest", lambda r: r.fulfill(json={"cv": "analyst", "label": "📊 Analyst Master CV", "reason": "x",
                                                               "choices": {"analyst": "📊 Analyst Master CV"}}))
    _engine(pg, "http://www.linkedin.com/jobs/search/?currentJobId=111", LINKEDIN_SEARCH)
    pg.locator("#tailor").click()
    pg.locator("#kit", has_text="5D Institut").wait_for(timeout=5000)
    pg.evaluate("() => {}")
    pg.evaluate("""() => { history.pushState({}, '', '/jobs/search/?currentJobId=222');
      document.querySelector('.job-details-jobs-unified-top-card__job-title h1').textContent = 'Data Analyst (m/w/d)';
      document.querySelector('.job-details-jobs-unified-top-card__company-name a').textContent = 'SQLI'; }""")
    pg.locator("#kit", has_text="general").wait_for(timeout=5000)
    assert "5D Institut" not in pg.locator("#kit").inner_text() and len(kits) >= 2       # files asked again for the new job
    assert pg.input_value("#pTitle") == "Data Analyst (m/w/d)" and pg.input_value("#pCompany") == "SQLI"
    assert "5D" not in pg.locator("#who").inner_text()
    n = len(kits)
    pg.locator("#reset").click()                                                          # ↺ by hand
    pg.locator("#out", has_text="Started over").wait_for(timeout=3000)
    pg.wait_for_timeout(500)
    assert len(kits) > n
    pg.close()


def test_carried_files_are_labelled_and_reset_stops_them(browser):
    pg = browser.new_page()
    unpinned = []
    state = {"pinned": True}

    def kit(route):
        job = {"app_id": 9, "title": "Data Analyst", "company": "SQLI", "pinned": True} if state["pinned"] else None
        route.fulfill(json={"job": job, "files": [{"ids": ["cv"] if job else ["base:analyst"], "combine": False, "app": 9,
                                                   "label": "📄 CV — made for SQLI" if job else "📄 CV — general", "v": "1"}]})
    pg.route("**/api/ext/**", lambda r: r.fulfill(json={}))
    pg.route("**/api/ext/kit*", kit)
    pg.route("**/api/ext/file?*", lambda r: r.fulfill(body=b"%PDF-1.4", headers={"X-Filename": "cv.pdf", "Content-Type": "application/pdf"}))
    pg.route("**/api/ext/unpin", lambda r: (unpinned.append(1), state.update(pinned=False), r.fulfill(json={"ok": True})))
    _engine(pg, "http://careers.sqli.test/apply/77", "<html><body><h1>Apply</h1><form><label for=n>Name</label><input id=n></form></body></html>")
    pg.locator("#tailor").click()
    pg.locator("#kit", has_text="Carried over").wait_for(timeout=5000)
    assert "SQLI — Data Analyst" in pg.locator("#kit").text_content()
    pg.locator("#reset").click()
    pg.locator("#kit", has_text="general files").wait_for(timeout=5000)
    assert unpinned == [1]
    pg.close()
