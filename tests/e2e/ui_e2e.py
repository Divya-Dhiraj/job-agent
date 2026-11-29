"""Clicks through every screen of the dashboard (sandbox copy, fake data) on desktop and phone sizes.

    uv run python tests/e2e/ui_e2e.py [base_url]        # default http://127.0.0.1:8799 (see sandbox.py)

Endpoints that reach the outside world (searches, Resume Matcher, Mac windows, AI writing) are answered with fakes.
Every step is checked; console errors and page errors fail the run.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8799"
FAKE = {  # url regex → json answer
    r"/api/run$": {"started": True, "running": True},
    r"/api/review/prepare_more": {"message": "➕ Preparing 5 more (fake)"},
    r"/api/review/approve_a": {"message": "✅ Approved (fake)"},
    r"/api/jobs/\d+/prepare": {"message": "Preparing (fake)"},
    r"/api/app/\d+/remake": {"message": "Making it again (fake)"},
    r"/api/app/\d+/chrome": {"message": "ok"},
    r"/api/app/\d+/openmac": {"message": "🖥 Opened on your Mac (fake)"},
    r"/api/app/\d+/prep": {"message": "ok", "text": "Prep pack (fake)"},
    r"/api/app/\d+/followup": {"message": "📤 Follow-up sent (fake)"},
    r"/api/app/\d+/ask": {"answer": "Because I build Power BI dashboards (fake).", "needs_user_input": None},
    r"/api/app/\d+/email": {"subject": "Application: BI Developer", "body": "Dear Hiring Team,\n\nShort and crisp (fake).\n\nBest regards", "model": "fake"},
    r"/api/open$": {"opened": "x"},
    r"/api/launchd/": {"output": "fake"},
    r"/api/checkmail": {"message": "📬 No new replies (fake)"},
    r"/api/companies/add": {"message": "🏢 Added (fake)"},
}
problems: list[str] = []


def ok(cond, what):
    print(("  ✓ " if cond else "  ✗ ") + what)
    if not cond:
        problems.append(what)


def toast_text(pg: Page) -> str:
    pg.wait_for_timeout(350)
    return pg.locator("#toast").inner_text()


def fake_routes(pg: Page):
    def handler(route):
        url = route.request.url
        for rx, body in FAKE.items():
            if re.search(rx, url.split("?")[0]) and (route.request.method == "POST" or "/email" in url):
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        return route.continue_()
    pg.route("**/api/**", handler)


EXPECTED_FAIL = (r"/api/cv-format/(pages|preview)",)   # sandbox: Resume Matcher is switched off → the preview says so


def watch(pg: Page, errs: list):
    pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    pg.on("console", lambda m: m.type == "error" and not m.text.startswith("Failed to load resource") and errs.append(f"console: {m.text[:160]}"))
    pg.on("response", lambda r: r.status >= 400 and "/api/" in r.url and not any(re.search(x, r.url) for x in EXPECTED_FAIL)
          and errs.append(f"HTTP {r.status} {r.url.split('8799')[-1][:80]}"))


def go(pg: Page, view: str):
    pg.goto(f"{BASE}/#{view}"); pg.wait_for_timeout(900)


def desktop(pg: Page):
    print("HOME")
    go(pg, "home")
    ok(pg.locator(".bubble").is_visible(), "Pip greets you")
    ok(pg.locator(".stat").count() >= 4, "four numbers")
    pg.click("#try-go"); ok("Paste a job link" in toast_text(pg) and "invalid" in pg.get_attribute("#try-url", "class"), "Add-a-job: empty → message + red field")
    pg.fill("#try-url", "not a link"); pg.click("#try-go"); ok("start with https" in toast_text(pg), "Add-a-job: not a link → message")
    pg.fill("#try-url", "https://example.com/jobs/42"); pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    pg.wait_for_timeout(1800); pg.evaluate("render()"); pg.wait_for_timeout(1200)
    ok(pg.input_value("#try-url") == "https://example.com/jobs/42", "typed text survives leaving the tab / auto-refresh")
    pg.fill("#try-url", "")
    pg.click("#run"); pg.wait_for_timeout(400); ok(pg.locator("#rp-start").is_visible(), "Find new jobs → asks which job areas")
    pg.locator("[data-preset=analyst]").click(); ok("Analyst" in pg.inner_text("#rp-start"), "Analyst only → button says so")
    pg.click("#rp-start"); ok("Searching" in toast_text(pg), "Start search → toast")
    go(pg, "home"); pg.locator("[data-go=review]").first.click(); pg.wait_for_timeout(700); ok("#review" in pg.url, "Review button → Review")

    print("REVIEW")
    go(pg, "review")
    cards = pg.locator(".rc"); ok(cards.count() == 5, f"5 review cards (got {cards.count()})")
    first = cards.first
    first.locator("details.box-warn summary").click(); ok(first.locator("[data-a=recheck]").is_visible(), "warning section opens with Re-check")
    first.locator("[data-a=more]").click(); pg.wait_for_timeout(300)
    ok(pg.locator("#dlg[open] .menu button").count() >= 2, "⋯ menu opens with options")
    pg.locator("#dlg-actions .btn").click(); pg.wait_for_timeout(300); ok(not pg.locator("#dlg[open]").count(), "menu closes")
    first.locator("[data-a=more]").click(); pg.locator("#dlg .menu button", has_text="Language").click(); pg.wait_for_timeout(300)
    ok(pg.locator("#dlg[open] .opt").count() >= 6, "Language & style dialog shows options")
    pg.locator("#dlg .opt").nth(1).click(); pg.click("#rm-go"); ok("Making it again" in toast_text(pg), "remake → toast")
    go(pg, "review")
    pg.locator(".rc").first.locator("[data-a=more]").click(); pg.locator("#dlg .menu button", has_text="Help me answer").click(); pg.wait_for_timeout(300)
    pg.click("#ask-go"); ok("invalid" in (pg.get_attribute("#ask-q", "class") or ""), "Help-answer: empty question → red field")
    pg.fill("#ask-q", "Why us?"); pg.click("#ask-go"); pg.wait_for_timeout(500); ok("Power BI" in pg.locator("#ask-a").inner_text(), "Help-answer writes an answer")
    pg.locator("#dlg .chip", has_text="Shorter").click(); pg.wait_for_timeout(500); ok(pg.locator("#ask-a").is_visible(), "style chip rewrites")
    pg.keyboard.press("Escape")
    # email card: the email that goes out
    mail = pg.locator(".rc", has_text="Contoso"); mail.locator("details.mailbox summary").click(); pg.wait_for_timeout(700)
    ok("Short and crisp" in mail.locator(".m-body").input_value(), "✉️ email box loads the email")
    mail.locator(".m-body").fill(""); mail.locator(".m-save").click(); ok("can't be empty" in toast_text(pg), "empty email → message")
    # approve (pack channel, sandbox: nothing leaves) with confirm, and the card leaves
    n0 = pg.locator(".rc").count()
    pg.locator(".rc").first.locator("[data-a=approve]").click(); pg.wait_for_timeout(300)
    pg.locator("#dlg-no").click(); pg.wait_for_timeout(300); ok(pg.locator(".rc").count() == n0, "approve → Cancel keeps the card")
    pg.locator(".rc").first.locator("[data-a=approve]").click(); pg.locator("#dlg-yes").click(); pg.wait_for_timeout(1800)
    ok(pg.locator(".rc").first.locator(".pill", has_text="Approved").count() or "Approved" in pg.inner_text("#cards"), "approve → card becomes ‘Approved — finish it’")
    # approved card: ⋯ shows finishing options
    ap = pg.locator(".rc", has_text="Approved").first
    ap.locator("[data-a=more]").click(); pg.wait_for_timeout(300)
    labels = pg.locator("#dlg .menu").inner_text(); ok("Answers to copy" in labels and "Skip this job" in labels, "approved ⋯: answers + skip")
    pg.locator("#dlg .menu button", has_text="Open in a window on your computer").click(); ok("Opened on your Mac" in toast_text(pg), "Mac window → toast")
    # I submitted it → are you sure? → yes → leaves Review
    go(pg, "review")
    ap = pg.locator(".rc", has_text="Approved").first; title = ap.locator(".t").inner_text()
    ap.locator("[data-a=applied]").click(); pg.wait_for_timeout(900)
    ok(pg.locator("#dlg[open]").count() == 1, "I submitted it → ‘are you sure?’")
    pg.locator("#dlg-yes").click(); pg.wait_for_timeout(1800); ok(title not in pg.inner_text("#cards"), "confirmed → card leaves Review")
    # skip with confirm
    n1 = pg.locator(".rc").count()
    pg.locator(".rc", has_text="Needs a fix").locator("[data-a=skip]").click(); pg.locator("#dlg-yes").click(); pg.wait_for_timeout(1600)
    ok(pg.locator(".rc").count() == n1 - 1, "skip → card leaves")

    queued = pg.locator(".rc", has_text="being made").first if pg.locator(".rc", has_text="being made").count() else pg.locator(".rc").last
    queued.locator("[data-a=more]").click(); pg.wait_for_timeout(300)
    menu = pg.locator("#dlg .menu").inner_text()
    ok(all(x in menu for x in ("I applied myself", "Skip this job", "Remove from Review", "Copy for Claude")), "⋯ on every card: applied / skip / remove / Claude")
    pg.keyboard.press("Escape")

    print("APPLIED")
    go(pg, "applications")
    ok(pg.locator(".item").count() >= 2, "applied list")
    row = pg.locator(".item", has_text="Adventure Works")
    row.locator("[data-note]").click(); row.locator("textarea").fill("Called them on Monday"); pg.click("h1"); ok("Note saved" in toast_text(pg), "note saves on leaving the box")
    row.locator("[data-menu]").click(); pg.wait_for_timeout(300); ok("Interview" in pg.locator("#dlg .menu").inner_text(), "⋯ menu with Interview/Offer/Rejected")
    pg.locator("#dlg .menu button", has_text="Interview prep").click(); pg.wait_for_timeout(600); ok("Prep pack" in pg.locator("#dlg-body").inner_text(), "prep pack opens")
    pg.keyboard.press("Escape")
    go(pg, "applications"); pg.locator(".item", has_text="Adventure Works").locator("[data-done]").click(); pg.wait_for_timeout(1200)
    ok("confirmed" in pg.locator(".item", has_text="Adventure Works").inner_text().lower(), "✅ I applied → confirmed")
    pg.click("#cm"); ok("No new replies" in toast_text(pg), "Check email now → toast")

    print("JOBS")
    go(pg, "jobs")
    ok(pg.locator(".tabs button").count() == 3, "three tabs")
    pg.select_option("[data-f=show]", index=1); pg.wait_for_timeout(800); ok(pg.locator("#jobbody").is_visible(), "filter change reloads")
    jd = pg.locator(".item details.jd").first; jd.locator("summary").click(); pg.wait_for_timeout(900)
    ok(jd.locator(".jdbox").is_visible() and jd.locator(".jdbox").inner_text().strip() != "", "📝 Job at a glance opens")
    pg.locator(".tabs button", has_text="Recent").click(); pg.wait_for_timeout(800); ok(pg.locator(".item").count() >= 3, "Recent lists touched jobs")
    nw = pg.locator(".item", has_text="Northwind").first; nw.locator("details.jd summary").click()
    nw.locator(".jdbox h4").first.wait_for(timeout=8000)
    t = nw.locator(".jdbox").inner_text()
    ok("WHAT YOU'D DO" in t.upper() and "Write SQL to model revenue and churn" in t and "holiday" not in t, "glance: tasks shown, benefits left out")
    ok("✓ SQL" in t and "✗ dbt" in t, "glance: skills marked ✓ have / ✗ missing")
    pg.fill("#gsearch", "fabrikam"); pg.wait_for_timeout(1200); ok("Fabrikam" in pg.inner_text("#jobbody") and "Search" in pg.inner_text(".tabs"), "top search → results")
    pg.press("#gsearch", "Escape"); pg.wait_for_timeout(900)
    pg.locator(".tabs button", has_text="Companies").click(); pg.wait_for_timeout(800)
    pg.click("#cadd"); ok("company name" in toast_text(pg), "Add company: empty → message")
    pg.fill("#curl", "Siemens"); pg.click("#cadd"); ok("Added" in toast_text(pg), "Add company → toast")

    print("DOCUMENTS")
    go(pg, "docs")
    pg.click("#d-up"); ok("Choose a file" in toast_text(pg), "Upload without a file → message")
    tmp = Path(tempfile.mkdtemp()) / "Reference_Test.pdf"; tmp.write_bytes(b"%PDF-1.4\n%%EOF")
    pg.set_input_files("#d-file", str(tmp)); pg.click("#d-up"); pg.wait_for_timeout(1500); ok("Reference_Test" in pg.inner_text("main") or "Reference Test" in pg.inner_text("main"), "upload adds the document")
    pg.locator(".item", has_text="Reference").locator("[data-ren]").click(); pg.fill("#pb", ""); pg.click("#pb-ok")
    ok(pg.locator("#dlg[open]").count() == 1 and "invalid" in (pg.get_attribute("#pb", "class") or ""), "rename: empty → stays open, red")
    pg.fill("#pb", "Reference — Test GmbH"); pg.click("#pb-ok"); pg.wait_for_timeout(900); ok("Test GmbH" in pg.inner_text("main"), "rename works")
    pg.locator(".item", has_text="Test GmbH").locator("[data-del]").click(); pg.locator("#dlg-yes").click(); pg.wait_for_timeout(900)
    ok("Test GmbH" not in pg.inner_text("main"), "delete works")

    print("PROGRESS")
    go(pg, "me")
    ok(pg.locator(".bdg").count() >= 5, "badges")
    pg.locator("[data-goal='50']").click(); ok("Daily goal: 50" in toast_text(pg), "daily goal chip saves")

    print("SETTINGS")
    go(pg, "settings")
    pg.fill("[data-k=daily_applications]", "99"); pg.click("#st-save"); ok("Please check" in toast_text(pg), "out-of-range number → message")
    pg.fill("[data-k=daily_applications]", "15"); pg.fill("[data-k=tier_b_min]", "90"); pg.fill("[data-k=tier_a_min]", "80"); pg.click("#st-save")
    ok("below" in toast_text(pg), "good > strong → message")
    pg.fill("[data-k=tier_b_min]", "70"); pg.fill("[data-k=tier_a_min]", "85"); pg.click("#st-save"); ok("Saved" in toast_text(pg), "valid settings save")
    pg.locator(".tabs button", has_text="CV format").click(); pg.wait_for_timeout(1500)
    ok(pg.locator("#cf-prev").is_visible(), "CV format with preview area (Resume Matcher is off in the sandbox → message)")
    pg.fill("[data-f=marginTop]", "3"); pg.click("#cf-save"); ok("between 5 and 25" in toast_text(pg), "bad margin → message")
    pg.fill("[data-f=marginTop]", "12"); pg.click("#cf-save"); ok("Saved" in toast_text(pg), "CV format saves")
    pg.locator(".tabs button", has_text="Form answers").click(); pg.wait_for_timeout(900)
    pg.fill("[data-k='salary.expected_eur_gross_year']", "lots"); pg.click("#ab-save"); ok("numbers only" in toast_text(pg), "salary not a number → message")
    pg.fill("[data-k='salary.expected_eur_gross_year']", "60000"); pg.fill("[data-k='links.linkedin']", "linkedin.com/in/x"); pg.click("#ab-save"); ok("https" in toast_text(pg), "link without https → message")
    pg.fill("[data-k='links.linkedin']", "https://linkedin.com/in/x"); pg.click("#ab-save"); ok("saved" in toast_text(pg).lower(), "answers save")
    pg.locator(".tabs button", has_text="Connections").click(); pg.wait_for_timeout(900)
    ok(pg.locator(".check").count() == 5, "five connection checks")
    pg.click("#pause"); ok("paused" in toast_text(pg).lower(), "pause scheduled searches"); pg.wait_for_timeout(600)
    pg.click("#pause"); ok("on" in toast_text(pg).lower(), "resume scheduled searches")
    pg.click("[data-open=excel]"); ok("Opened" in toast_text(pg), "tools open on the Mac")
    pg.locator(".tabs button", has_text="Extension").click(); pg.wait_for_timeout(900)
    ok(pg.locator("#ext-code").inner_text() not in ("", "…"), "pairing code shown")
    ok("telegram" not in pg.content().lower(), "no Telegram anywhere on this page")


def phone(pg: Page):
    print("PHONE")
    go(pg, "home")
    ok(pg.locator(".tabbar").is_visible() and not pg.locator("#nav").is_visible(), "bottom tab bar instead of the side menu")
    pg.locator(".tabbar [data-v=more]").click(); pg.wait_for_timeout(300); ok(pg.locator("#dlg .menu").is_visible(), "More opens the menu")
    pg.locator("#dlg .menu button", has_text="Settings").click(); pg.wait_for_timeout(800); ok("#settings" in pg.url, "More → Settings")
    pg.locator(".tabbar [data-v=review]").click(); pg.wait_for_timeout(800); ok(pg.locator(".rc").count() >= 1, "Review on the phone")
    w = pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"); ok(w, "no sideways scrolling")
    pg.click("#gsbtn"); pg.wait_for_timeout(900); ok("#jobs" in pg.url and pg.locator("#rq").is_visible(), "🔍 → search")
    for v in ("applications", "jobs", "docs", "me", "settings"):
        go(pg, v); ok(pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), f"{v}: fits the phone screen")


with sync_playwright() as p:
    b = p.chromium.launch()
    for name, size, fn in (("desktop", {"width": 1280, "height": 900}, desktop), ("phone", {"width": 390, "height": 844}, phone)):
        ctx = b.new_context(viewport=size); pg = ctx.new_page(); errs: list[str] = []
        watch(pg, errs); fake_routes(pg)
        celebrations = []   # a celebration (goal done, new badge…) is dismissed like a person would: Continue
        pg.add_locator_handler(pg.locator(".celebrate"), lambda: (celebrations.append(1), pg.locator(".celebrate button").click()))
        try:
            fn(pg)
        except Exception as e:
            problems.append(f"{name}: crashed at a step: {e}"); print("  ✗ CRASH", str(e)[:300])
            pg.screenshot(path=str(Path(tempfile.gettempdir()) / f"e2e_{name}_crash.png"))
        for e in errs:
            problems.append(f"{name}: {e}")
        print(f"  (celebrations dismissed: {len(celebrations)})")
        ctx.close()
    b.close()
print("\n" + ("ALL GOOD ✅" if not problems else f"{len(problems)} PROBLEM(S):\n - " + "\n - ".join(problems)))
sys.exit(1 if problems else 0)
