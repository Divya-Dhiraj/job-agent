"""🔎 Finding a job ad on the web when it isn't on the page: only matching, readable pages are offered."""
from jobagent import jd_search
from jobagent.llm import claude_cli

AD = "Ihre Aufgaben: Power BI Dashboards für das Controlling, SQL, Datenmodelle. " * 10


def test_only_matching_pages_are_offered(monkeypatch):
    monkeypatch.setattr(jd_search, "run_task", lambda task, prompt, schema, system=None: (schema(urls=[
        "https://www.linkedin.com/jobs/view/1", "https://jobs.ifm.com/", "https://jobs.ifm.com/de/job/906", "javascript:alert(1)"]), "haiku"))
    pages = {"https://jobs.ifm.com/": {"title": "Karriere bei ifm", "company": "", "location": "", "text": "Jobs jobs jobs " * 50,
                                       "url": "https://jobs.ifm.com/"},
             "https://jobs.ifm.com/de/job/906": {"title": "BI Developer (m/w/d) im Controlling", "company": "ifm electronic gmbh",
                                                 "location": "Essen", "text": AD, "url": "https://jobs.ifm.com/de/job/906"}}
    fetched = []

    async def fake_fetch(url):
        fetched.append(url)
        return pages[url]
    monkeypatch.setattr(jd_search, "_fetch", fake_fetch)
    r = jd_search.find("BI Developer (m/w/d) im Controlling", "ifm", "Essen")
    assert [c["url"] for c in r["found"]] == ["https://jobs.ifm.com/de/job/906"]          # the careers home page isn't the ad
    assert "linkedin" not in " ".join(fetched) and r["found"][0]["text"].startswith("Ihre Aufgaben")
    assert "Use this ad" in r["message"]


def test_nothing_found_or_ai_out_says_paste_it(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("quota")
    monkeypatch.setattr(jd_search, "run_task", boom)
    assert "paste" in jd_search.find("Data Analyst", "Acme")["message"]
    assert jd_search.find("", "Acme")["found"] == []


def test_matches_is_strict_about_company_and_text():
    assert jd_search.matches("Data Analyst (m/w/d)", "Acme GmbH", "Data Analyst (w/m/d) – Acme", "", AD)
    assert not jd_search.matches("Data Analyst", "Acme GmbH", "Data Analyst – Other Corp", "Other Corp", AD)
    assert not jd_search.matches("Data Analyst", "Acme", "Data Analyst", "Acme", "short")


def test_claude_cli_only_ever_gets_websearch():
    cmd = claude_cli.build_cmd("haiku", None, ["WebSearch", "Bash", "WebFetch"])
    assert cmd[cmd.index("--tools") + 1] == "WebSearch" and cmd[cmd.index("--allowedTools") + 1] == "WebSearch"
    plain = claude_cli.build_cmd("sonnet", None)
    assert plain[plain.index("--tools") + 1] == "" and "--allowedTools" not in plain
