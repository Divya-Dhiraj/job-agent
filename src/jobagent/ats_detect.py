"""Find a company's ATS portal: URL fingerprints -> slug probes on public APIs -> careers page."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlsplit

from rapidfuzz import fuzz

from .sources.ats import Target, registry
from .sources.ats.jsonld_generic import _ld_objects

LEGAL = re.compile(
    r"\b(anstalt des offentlichen rechts|korperschaft des offentlichen rechts|stiftung des offentlichen rechts|"
    r"gemeinnutzige gmbh|aktiengesellschaft|ggmbh|ador|aor|kdor|sdor|"
    r"gmbh\s*&\s*co\.?\s*kgaa?|gmbh\s*&\s*co\.?\s*kg|se\s*&\s*co\.?\s*kgaa|ag\s*&\s*co\.?\s*kgaa|gmbh|mbh|ag|se|kgaa|kg|ohg|"
    r"e\.?\s?v\.?|ug|ltd\.?|limited|inc\.?|llc|plc|s\.?a\.?r?\.?l?\.?|b\.?v\.?|n\.?v\.?|co\.?|corp\.?|holding|group|gruppe|"
    r"deutschland|germany)\b", re.I)


def normalise_company(name: str) -> str:
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"\((?:[mwfdix]\s*/\s*)+[mwfdix]\)", " ", n)
    n = re.sub(r"\([^)]*\)", " ", n)
    n = LEGAL.sub(" ", n.replace("&", " & "))
    n = re.sub(r"[^a-z0-9]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def slug_candidates(name: str, hints: list[str] | None = None) -> list[str]:
    base = normalise_company(name)
    words = base.split()
    cands = list(hints or [])
    if words:
        cands += ["".join(words), "-".join(words), words[0]]
        cands.append("".join(w.capitalize() for w in words))           # SmartRecruiters style
        cands.append("".join(w.capitalize() for w in words) + "Group")
    return list(dict.fromkeys(c for c in cands if c and len(c) > 1))


@dataclass
class Detected:
    ats: str
    ats_id: str | None = None
    feed_url: str | None = None
    evidence: str = ""
    jobs_found: int = 0

    def target(self, name: str) -> Target:
        return Target(name=name, ats_id=self.ats_id, feed_url=self.feed_url)


FINGERPRINTS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?:job-)?boards(?:-api)?\.greenhouse\.io/(?:v1/boards/|embed/job_board\?for=)?([\w-]+)", re.I), "greenhouse"),
    (re.compile(r"jobs\.(eu\.)?lever\.co/([\w.-]+)", re.I), "lever"),
    (re.compile(r"jobs\.ashbyhq\.com/([\w.-]+)", re.I), "ashby"),
    (re.compile(r"([\w-]+)\.jobs\.personio\.(de|com)", re.I), "personio"),
    (re.compile(r"([\w-]+)\.recruitee\.com", re.I), "recruitee"),
    (re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I), "smartrecruiters"),
    (re.compile(r"https://[\w-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[\w-]+", re.I), "workday"),
    (re.compile(r"([\w-]+)\.softgarden\.io", re.I), "softgarden"),
    (re.compile(r"join\.com/companies/([\w-]+)", re.I), "join"),
    (re.compile(r"https://(?:career\d*|jobs)\.(?:sap)?successfactors\.(?:eu|com)/career\?[^\"' <>]*company=[\w-]+[^\"' <>]*", re.I), "successfactors"),
]
IGNORE_SLUGS = {"embed", "api", "www", "jobs", "careers", "app", "v1", "o", "job_app"}


def detect_page_platform(html: str, final_url: str) -> Detected | None:
    """Career-site platforms recognised from the page itself (not from a link)."""
    from urllib.parse import urlsplit
    p = urlsplit(final_url)
    root = f"{p.scheme}://{p.netloc}"
    if "rmkcdn.successfactors.com" in html or "/services/rss/job/" in html:
        return Detected("successfactors", feed_url=root, evidence=f"SuccessFactors career site {root}")
    if "eagerLoadRefineSearch" in html or "phenompeople" in html.lower():
        segs = [s for s in p.path.split("/") if s][:2]
        base = root + ("/" + "/".join(segs) if len(segs) == 2 and all(len(x) <= 6 for x in segs) else "")
        return Detected("phenom", feed_url=base, evidence=f"Phenom career site {base}")
    return None


def detect_from_text(text: str) -> Detected | None:
    """Find an ATS reference in a URL or an HTML page."""
    for rx, ats in FINGERPRINTS:
        for m in rx.finditer(text or ""):
            if ats == "workday":
                return Detected("workday", feed_url=m.group(0), evidence=m.group(0))
            if ats == "successfactors":
                return Detected("successfactors", feed_url=m.group(0).replace("&amp;", "&"), evidence=m.group(0))
            if ats == "lever":
                slug = m.group(2)
                return Detected("lever", ats_id=slug, feed_url="https://api.eu.lever.co" if m.group(1) else None, evidence=m.group(0))
            if ats == "personio":
                slug = m.group(1)
                return Detected("personio", ats_id=slug, feed_url=f"https://{slug}.jobs.personio.{m.group(2)}", evidence=m.group(0))
            slug = m.group(1)
            if slug.lower() not in IGNORE_SLUGS:
                return Detected(ats, ats_id=slug, evidence=m.group(0))
    return None


def _same_company(expected: str, jobs) -> bool:
    names = {j.company_name for j in jobs if j.company_name}
    if not names:
        return True
    e = normalise_company(expected)
    return any(fuzz.token_set_ratio(e, normalise_company(n)) >= 80 for n in names)


def german_relevant(jobs) -> bool:
    from .sources.util import looks_german
    return any(looks_german(j.location) or j.remote_type == "remote" for j in jobs)


async def validate(client, name: str, d: Detected, *, require_jobs: bool, require_germany: bool = False) -> bool:
    try:
        jobs = await registry()[d.ats].fetch(client, d.target(name))
    except Exception:
        return False
    d.jobs_found = len(jobs)
    if require_jobs and not jobs:
        return False
    if require_germany and not german_relevant(jobs):
        return False  # e.g. slug "eon" on Ashby is a US startup, not E.ON
    return _same_company(name, jobs) if d.ats in ("greenhouse", "smartrecruiters", "personio", "recruitee") else True


PROBE_ORDER = ("greenhouse", "lever", "ashby", "smartrecruiters", "personio", "recruitee")


async def probe_slugs(client, name: str, hints: list[str] | None = None) -> Detected | None:
    for slug in slug_candidates(name, hints)[:3]:
        for ats in PROBE_ORDER:
            mod = registry()[ats]
            for url in mod.probe_urls(slug):
                try:
                    r = await client.get(url)
                except Exception:
                    continue
                if r.status_code != 200:
                    continue
                feed = None
                if ats == "lever" and "api.eu." in url:
                    feed = "https://api.eu.lever.co"
                if ats == "personio":
                    feed = url.removesuffix("/xml")
                d = Detected(ats, ats_id=slug, feed_url=feed, evidence=url)
                if await validate(client, name, d, require_jobs=True, require_germany=True):
                    return d
    return None


CAREER_PATHS = ("/karriere", "/careers", "/jobs", "/de/karriere", "/en/careers", "/career", "/de/karriere/stellenangebote")


async def probe_careers_page(client, name: str, website: str | None, careers_url: str | None = None) -> Detected | None:
    urls = [careers_url] if careers_url else []
    if website:
        root = website if website.startswith("http") else f"https://{website}"
        urls += [urljoin(root, p) for p in CAREER_PATHS]
    for url in dict.fromkeys(u for u in urls if u):
        try:
            r = await client.get(url, html_page=True)
        except Exception:
            continue
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            continue
        d = detect_from_text(str(r.url)) or detect_from_text(r.text) or detect_page_platform(r.text, str(r.url))
        if d and await validate(client, name, d, require_jobs=d.ats in ("successfactors", "phenom")):
            d.evidence = f"{url} -> {d.evidence}"
            return d
        if _ld_objects(r.text):
            d = Detected("jsonld", feed_url=str(r.url), evidence=f"JobPosting JSON-LD on {r.url}")
            if await validate(client, name, d, require_jobs=True):
                return d
        if careers_url and url == careers_url:
            d = Detected("jsonld", feed_url=str(r.url), evidence=f"careers page {r.url}")
            if await validate(client, name, d, require_jobs=True):
                return d
    return None


async def detect(client, name: str, *, website: str | None = None, careers_url: str | None = None,
                 urls: list[str] | None = None, hints: list[str] | None = None) -> Detected | None:
    for u in urls or []:
        d = detect_from_text(u)
        if d and await validate(client, name, d, require_jobs=False):
            return d
    if careers_url and (d := detect_from_text(careers_url)) and await validate(client, name, d, require_jobs=False):
        return d
    return (await probe_careers_page(client, name, website, careers_url)
            or await probe_slugs(client, name, hints))
