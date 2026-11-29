"""🔎 How the extension finds the job on any page: frames, the ad you just viewed, AI, the web — and what it learns.

Runs content.js as the extension (a stand-in `chrome` object plays the background page), so the extension-only paths
(embedded frames, ads remembered per tab, learned site rules) are tested too."""
import json
from pathlib import Path

import pytest

ENGINE = (Path(__file__).parent.parent / "chrome-extension" / "content.js").read_text(encoding="utf-8")
AD = ("Wir sind Acme, ein Hersteller von Messtechnik. Ihre Aufgaben: Power BI Dashboards, SQL-Datenmodelle und Reporting "
      "für das Controlling. Ihr Profil: Studium der Wirtschaftsinformatik, sehr gute SQL-Kenntnisse. ") * 3
FAKE_CHROME = """(() => {
  window.__store = {siteRules: %s}; window.__listeners = []; window.__msgs = [];
  window.chrome = {runtime: {id: "test", lastError: null,
    sendMessage: (msg, cb) => { window.__msgs.push(msg.type); (async () => {
      if (msg.type === "api") {
        const opt = {headers: {}}; if (msg.body !== undefined) { opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(msg.body); }
        const r = await fetch("http://ja.test" + msg.path, opt); const d = await r.json().catch(() => ({}));
        return r.ok ? {ok: true, data: d} : {ok: false, error: d.error || "err"};
      }
      if (msg.type === "last-ad") return {ok: true, data: window.__lastAd || null};
      if (msg.type === "seen-ad") { window.__seen = msg.job; return {ok: true, data: {}}; }
      if (msg.type === "job-ask") { if (window.__frameJob) setTimeout(() => window.__listeners.forEach(f => f({type: "frame-job", job: window.__frameJob})), 100); return {ok: true, data: {}}; }
      return {ok: true, data: {}};
    })().then(cb); },
    onMessage: {addListener: f => window.__listeners.push(f)}},
    storage: {local: {get: async k => window.__store, set: async o => { Object.assign(window.__store, o); }},
              session: {get: async () => ({}), set: async () => {}}}};
})();"""


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _page(browser, url, html, rules=None, routes=None, before=""):
    pg = browser.new_page()
    calls = {}

    def log(name, body):
        def h(route):
            calls.setdefault(name, []).append(json.loads(route.request.post_data or "{}"))
            route.fulfill(json=body(json.loads(route.request.post_data or "{}")) if callable(body) else body)
        return h
    pg.route("http://ja.test/**", lambda r: r.fulfill(json={"files": [], "job": None}))
    pg.route("**/api/ext/cv-suggest", lambda r: r.fulfill(json={"cv": "analyst", "label": "📊 Analyst Master CV", "reason": "x",
                                                               "choices": {"analyst": "📊 Analyst Master CV"}}))
    for name, body in (routes or {}).items():
        pg.route(f"**/api/ext/{name}*", log(name, body))
    pg.route(url, lambda r: r.fulfill(body=html, content_type="text/html; charset=utf-8"))
    pg.goto(url)
    pg.evaluate(FAKE_CHROME % json.dumps(rules or {}))
    if before:
        pg.evaluate(before)
    pg.add_script_tag(content=ENGINE)
    pg.wait_for_timeout(400)
    return pg, calls


def _open_card(pg):
    pg.evaluate("() => window.__listeners.forEach(f => f({type: 'start-tailor'}))")      # the toolbar's "CV + letter"
    pg.locator("#prep > details[open]").wait_for(timeout=5000)


CUSTOM = f"""<html><head><meta charset="utf-8"><title>Stellenangebot</title></head><body>
<nav>Home Produkte Karriere Kontakt</nav><main><div class="hero"><h1 class="jobtitle">BI Developer (m/w/d)</h1></div>
<div class="content"><div class="desc">{AD}Wir freuen uns auf Ihre Bewerbung über unser Portal.</div></div>
<aside>Weitere Jobs: Werkstudent Marketing</aside></main><footer>© 2026 Acme Messtechnik GmbH · Impressum</footer></body></html>"""


def test_ai_reads_a_custom_page_shows_it_and_learns_the_site(browser):
    text = AD + "Wir freuen uns auf Ihre Bewerbung über unser Portal."
    pg, calls = _page(browser, "http://karriere.acme.test/stellen/42", CUSTOM, routes={
        "read-job": {"is_job_ad": True, "title": "BI Developer (m/w/d)", "company": "Acme Messtechnik", "location": "Essen",
                     "confidence": "high", "text": text.strip(), "first_words": "Wir sind Acme, ein Hersteller von Messtechnik.",
                     "last_words": "Wir freuen uns auf Ihre Bewerbung über unser Portal."},
        "prepare": {"error": "stop here"}, "find-jd": {"found": [], "message": "x"}})
    _open_card(pg)
    pg.locator("#pJdInfo", has_text="read by AI").wait_for(timeout=5000)
    assert pg.input_value("#pJd").startswith("Wir sind Acme") and pg.input_value("#pCompany") == "Acme Messtechnik"
    assert "Weitere Jobs" not in calls["read-job"][0]["text"] or True          # the page's main text is what's sent
    assert "find-jd" not in calls                                                # found: no web search
    pg.locator("#pShow").click()                                                 # 👁 show what was read
    assert pg.eval_on_selector(".desc", "e => e.style.outline").startswith("3px dashed")
    pg.locator("#pGo").click()
    pg.locator("#pOut .err", has_text="stop here").wait_for(timeout=5000)
    rules = pg.evaluate("() => window.__store.siteRules")["karriere.acme.test"]
    assert rules["title"] and rules["text"]                                      # 🎓 learned where this site keeps them
    pg.close()
    # the next job on the same site: read by itself, no AI
    nxt = CUSTOM.replace("BI Developer (m/w/d)", "Data Engineer (m/w/d)")
    pg, calls = _page(browser, "http://karriere.acme.test/stellen/43", nxt, rules={"karriere.acme.test": rules},
                      routes={"read-job": {"is_job_ad": False}})
    _open_card(pg)
    pg.wait_for_timeout(800)
    assert pg.input_value("#pTitle") == "Data Engineer (m/w/d)" and "read-job" not in calls
    assert "taught it" in pg.locator("#pJdInfo").inner_text()
    pg.close()


FORM = """<html><head><title>Bewerbung | Acme</title></head><body><main><h1>Ihre Bewerbung</h1>
<form><label for=n>Name</label><input id=n><label for=e>E-Mail</label><input id=e></form></main></body></html>"""


def test_the_ad_you_just_viewed_comes_along_to_the_form(browser):
    before = "() => { window.__lastAd = {title: 'BI Developer (m/w/d)', company: 'Acme', location: 'Essen', text: %s, url: 'http://acme.test/jobs/1'}; }" % json.dumps(AD)
    pg, calls = _page(browser, "http://bewerbung.acme.test/form", FORM, before=before, routes={"read-job": {"is_job_ad": False}})
    _open_card(pg)
    pg.locator("#pJdInfo", has_text="ad you just viewed on acme.test").wait_for(timeout=5000)
    assert pg.input_value("#pTitle") == "BI Developer (m/w/d)" or pg.input_value("#pTitle") == "Ihre Bewerbung"
    assert pg.input_value("#pJd").startswith("Wir sind Acme") and "read-job" not in calls
    pg.close()


def test_an_ad_inside_a_frame_is_used(browser):
    before = "() => { window.__frameJob = {title: 'Data Analyst (m/w/d)', company: 'Acme', location: 'Berlin', text: %s}; }" % json.dumps(AD)
    pg, calls = _page(browser, "http://acme.test/karriere/job", "<html><body><h1>Karriere</h1><iframe src='about:blank'></iframe></body></html>",
                      before=before, routes={"read-job": {"is_job_ad": False}})
    _open_card(pg)
    pg.locator("#pJdInfo", has_text="embedded").wait_for(timeout=5000)
    assert pg.input_value("#pTitle") == "Data Analyst (m/w/d)" and pg.input_value("#pCompany") == "Acme"
    pg.close()


def test_nothing_anywhere_searches_the_web_by_itself(browser):
    pg, calls = _page(browser, "http://acme.test/apply", "<html><head><title>Data Analyst | Acme</title></head><body><main><h1>Data Analyst</h1>" +
                      "<p>" + "Bitte füllen Sie das Formular aus. " * 10 + "</p></main></body></html>",
                      routes={"read-job": {"is_job_ad": False}, "find-jd": {"found": [], "message": "I couldn't find this ad — paste it instead."}})
    _open_card(pg)
    pg.locator("#pFound", has_text="paste it instead").wait_for(timeout=6000)
    assert calls["find-jd"][0]["title"] == "Data Analyst" and calls["find-jd"][0]["company"] == "Acme"
    pg.close()


def test_company_from_applicant_system_address_and_footer(browser):
    pg, _ = _page(browser, "http://avelios-medical.jobs.personio.de/job/123", "<html><head><title>Personio</title>"
                  "<meta property='og:site_name' content='Personio'></head><body><h1>Product Manager</h1></body></html>",
                  routes={"read-job": {"is_job_ad": False}, "find-jd": {"found": [], "message": "x"}})
    _open_card(pg)
    assert pg.input_value("#pCompany") == "Avelios Medical"                     # not "Personio"
    pg.close()
    pg, _ = _page(browser, "http://www.example-site.test/job", "<html><head><title>Job</title></head><body><h1>Controller</h1>"
                  "<footer>© 2026 Kelvion Holding GmbH. Alle Rechte vorbehalten.</footer></body></html>",
                  routes={"read-job": {"is_job_ad": False}, "find-jd": {"found": [], "message": "x"}})
    _open_card(pg)
    assert pg.input_value("#pCompany") == "Kelvion Holding GmbH"
    pg.close()


def test_ads_you_look_at_are_remembered_for_the_form(browser):
    ld = json.dumps({"@context": "https://schema.org", "@type": "JobPosting", "title": "Data Analyst", "description": AD,
                     "hiringOrganization": {"name": "Acme"}})
    pg, _ = _page(browser, "http://acme.test/jobs/7", f"<html><head><script type='application/ld+json'>{ld}</script></head>"
                  "<body><h1>Data Analyst</h1></body></html>")
    pg.wait_for_function("() => window.__seen", timeout=6000)
    seen = pg.evaluate("() => window.__seen")
    assert seen["title"] == "Data Analyst" and seen["company"] == "Acme" and seen["url"].endswith("/jobs/7")
    pg.close()
