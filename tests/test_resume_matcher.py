import json
from pathlib import Path

import httpx
import pytest

from jobagent.master_select import choose_master, normalise_title
from jobagent.resume_matcher import ResumeMatcher, settings

FIX = Path(__file__).parent / "fixtures" / "resume_matcher" / "resume.json"


def _transport():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/health":
            return httpx.Response(200, json={"status": "healthy"})
        if req.url.path == "/api/v1/resumes":
            return httpx.Response(200, json=json.loads(FIX.read_text()))
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_base_cv_text_excludes_contact_details():
    rm = ResumeMatcher(base_url="http://rm", transport=_transport())
    assert rm.health()
    cv = rm.base_cv("analyst")
    text = cv.as_text()
    assert "QuickSight" in text and "Power BI" in text and "German (A2)" in text
    assert "+49" not in text and "t@example.com" not in text and "TEST PERSON" not in text


def test_three_masters_configured():
    assert {"analyst", "developer", "ai"} <= set(settings()["masters"])


@pytest.mark.parametrize("title,family", [
    ("Data Analyst (m/w/d)", "analyst"),
    ("Senior Business Intelligence Analyst", "analyst"),
    ("Business Analyst SAP (w/m/d)", "analyst"),
    ("Analytics Engineer", "analyst"),
    ("Software Engineer Backend (m/w/d)", "developer"),
    ("Softwareentwickler C# .NET (m/w/d)", "developer"),
    ("Data Engineer – Azure", "developer"),
    ("Machine Learning Engineer", "ai"),
    ("AI Engineer – GenAI", "ai"),
    ("KI-Entwickler (m/w/d)", "ai"),
    ("Data Scientist", "ai"),
    ("Python Developer LLM Applications", "ai"),
    ("AI Software Engineer", "ai"),
])
def test_choose_master_by_title(title, family):
    assert choose_master(title).family == family


def test_choose_master_falls_back_to_jd_then_default():
    assert choose_master("Consultant", "We use PyTorch and LangChain to build RAG").family == "ai"
    assert choose_master("Consultant").family == "analyst"


def test_normalise_title_strips_gender_suffix():
    assert normalise_title("Data Analyst (m/w/d)") == "data analyst"
    assert normalise_title("KI-Entwickler (w/m/d)") == "ki entwickler"
