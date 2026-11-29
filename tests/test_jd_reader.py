"""🧠 Reading a job ad on any page: the AI only points at where the ad starts/ends — the text is the page's own."""
from jobagent import jd_reader

AD = ("Wir sind Acme, ein Hersteller von Messtechnik. Ihre Aufgaben: Power BI Dashboards, SQL-Datenmodelle und "
      "Reporting für das Controlling. Ihr Profil: Studium der Wirtschaftsinformatik, sehr gute SQL-Kenntnisse. ") * 3
PAGE = ("Menu Jobs Login\nCookie settings\n" + AD + "Wir freuen uns auf Ihre Bewerbung über unser Portal.\n"
        "Impressum Datenschutz Weitere Jobs: Werkstudent Marketing")


def test_text_is_cut_from_the_page_not_written(monkeypatch):
    def fake(task, prompt, schema, system=None, cache=None):
        assert task == "page_read" and "<page_text" in prompt or "page_text" in prompt
        return schema(is_job_ad=True, title="BI Developer (m/w/d)", company="Acme", location="Essen", language="de",
                      first_words="Wir sind Acme, ein Hersteller von Messtechnik.",
                      last_words="Wir freuen uns auf Ihre Bewerbung über unser Portal.", confidence="high"), "gemini-3.5-flash-lite"
    monkeypatch.setattr(jd_reader, "run_task", fake)
    r = jd_reader.read("https://acme.de/jobs/1", "BI Developer | Acme", PAGE)
    assert r["is_job_ad"] and r["company"] == "Acme"
    assert r["text"].startswith("Wir sind Acme") and r["text"].endswith("über unser Portal.")
    assert "Impressum" not in r["text"] and "Cookie" not in r["text"] and r["text"] in PAGE      # verbatim slice


def test_anchors_found_despite_small_differences():
    t = "Intro. Your   tasks: build dashboards for sales and finance every day. More text here. " * 5 + "Apply now via our portal today."
    out = jd_reader.cut(t, "your tasks: build dashboards for sales", "apply now via our portal today.")
    assert out.startswith("Your   tasks") and out.endswith("today.")
    assert jd_reader.cut(t, "nothing like this at all here", "x") == ""


def test_not_a_job_ad_or_ai_out(monkeypatch):
    monkeypatch.setattr(jd_reader, "run_task", lambda *a, **k: (jd_reader.PageJob(is_job_ad=False), "m"))
    assert jd_reader.read("u", "t", PAGE)["is_job_ad"] is False
    assert jd_reader.read("u", "t", "short")["is_job_ad"] is False

    def boom(*a, **k):
        raise RuntimeError("quota")
    monkeypatch.setattr(jd_reader, "run_task", boom)
    assert "Couldn't read" in jd_reader.read("u", "t", PAGE)["message"]
