"""Choose how to apply: email / form (pre-fill + confirm) / pack (user submits)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .. import config

FORM_HOSTS = {
    "greenhouse": re.compile(r"(boards|job-boards)\.greenhouse\.io|gh_jid=", re.I),
    "lever": re.compile(r"jobs\.(eu\.)?lever\.co", re.I),
    "ashby": re.compile(r"jobs\.ashbyhq\.com", re.I),
    "personio": re.compile(r"\.jobs\.personio\.(de|com)", re.I),
    "recruitee": re.compile(r"\.recruitee\.com", re.I),
    "smartrecruiters": re.compile(r"(jobs|careers)\.smartrecruiters\.com", re.I),
}
NEVER = re.compile(r"linkedin\.|indeed\.|stepstone\.|glassdoor\.|myworkdayjobs\.com|successfactors\.|xing\.com", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
EMAIL_CONTEXT = re.compile(r"bewerbung|bewerben|application|apply|lebenslauf|\bcv\b|unterlagen|resume", re.I)
EMAIL_IGNORE = re.compile(r"noreply|no-reply|datenschutz|privacy|dsb@|dpo@|gdpr|support@|info@example", re.I)


@dataclass
class Channel:
    kind: str            # email / form / pack
    detail: str = ""     # address, ATS name, or reason


def application_email(text: str | None, apply_url: str | None) -> str | None:
    if apply_url and apply_url.lower().startswith("mailto:"):
        return apply_url[7:].split("?")[0]
    for m in EMAIL.finditer(text or ""):
        addr = m.group(0).rstrip(".")
        window = (text or "")[max(0, m.start() - 160): m.end() + 40]
        if not EMAIL_IGNORE.search(addr) and EMAIL_CONTEXT.search(window):
            return addr
    return None


def channel_for(apply_url: str | None, description: str | None, source: str) -> Channel:
    url = apply_url or ""
    never = [s.lower() for s in config.rules()["apply"]["never_auto_submit"]]
    if NEVER.search(url) or any(n in source.lower() for n in never):
        return Channel("pack", "board/ATS that must be submitted by you")
    if (addr := application_email(description, apply_url)):
        return Channel("email", addr)
    for ats, rx in FORM_HOSTS.items():
        if rx.search(url):
            return Channel("form", ats)
    host = urlsplit(url).netloc or "unknown site"
    return Channel("pack", f"no supported form on {host}")
