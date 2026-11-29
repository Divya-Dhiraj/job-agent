"""Finish "verify your email" steps by itself: find the site's verification email in Gmail (read-only search),
then open its link in the same browser session or type its code into the waiting form.

Only emails that arrived after the sign-up started and that come from / mention the site are used.
"""
from __future__ import annotations

import html as htmlmod
import re
import time
from urllib.parse import urlparse

LINK_RX = re.compile(r"""href=["']([^"']+)["']""", re.I)
LINK_WORDS = re.compile(r"verif|activat|confirm|validat|bestätig|aktivier|registration|token", re.I)
CODE_RX = re.compile(r"(?:code|pin|otp|passcode|bestätigungscode|sicherheitscode)\D{0,40}?\b([A-Z0-9]{4,8})\b", re.I)
SUBJECT_WORDS = re.compile(r"verif|activat|confirm|bestätig|aktivier|registr|account|konto|code", re.I)


def _site_words(page_url: str, company: str) -> list[str]:
    host = (urlparse(page_url).hostname or "").lower()
    parts = [p for p in re.split(r"[.\-]", host) if len(p) > 3 and p not in ("www", "career", "careers", "jobs", "com")]
    words = [w.lower() for w in re.findall(r"[A-Za-zÄÖÜäöü]{4,}", company or "")][:2]
    return list(dict.fromkeys(parts + words))


def find(page_url: str, company: str, since: float) -> dict | None:
    """{"link": url} or {"code": "123456"} from a verification email that arrived after `since` (epoch secs)."""
    from ..tracking import gmail_client
    if not gmail_client.configured():
        return None
    words = _site_words(page_url, company)
    for ref in gmail_client.search("newer_than:1d -from:me", 15):
        msg = gmail_client.get_message(ref["id"])
        if int(msg.get("internalDate", "0")) / 1000 < since - 60:
            continue
        subject = gmail_client.header(msg, "Subject")
        sender = gmail_client.header(msg, "From").lower()
        plain, htm = gmail_client.body_text(msg)
        blob = f"{subject}\n{sender}\n{plain}\n{htm}".lower()
        if not SUBJECT_WORDS.search(subject) or (words and not any(w in blob for w in words)):
            continue
        for href in LINK_RX.findall(htm or ""):
            href = htmlmod.unescape(href)
            if href.startswith("http") and LINK_WORDS.search(href) and not re.search(r"unsubscribe|privacy|datenschutz", href, re.I):
                return {"link": href, "subject": subject}
        for m in re.finditer(r"https?://\S+", plain or ""):
            if LINK_WORDS.search(m.group(0)):
                return {"link": m.group(0).rstrip(").,>\"'"), "subject": subject}
        m = CODE_RX.search(plain or re.sub(r"<[^>]+>", " ", htm or ""))
        if m:
            return {"code": m.group(1), "subject": subject}
    return None


CODE_FIELD = re.compile(r"code|pin|otp|token|verification|bestätigung", re.I)


def use(page, found: dict) -> str:
    """Open the link (new tab in the same session) or type the code. Returns what was done."""
    if found.get("link"):
        tab = page.context.new_page()
        tab.goto(found["link"], wait_until="domcontentloaded", timeout=45000)
        tab.wait_for_timeout(2000)
        return "opened the verification link"
    if found.get("code"):
        from . import form_prefill
        for el in page.query_selector_all("input:not([type=hidden]):not([type=password])"):
            if el.is_visible() and not el.input_value() and CODE_FIELD.search(form_prefill._label_for(page, el)):
                el.fill(found["code"])
                return "typed the verification code"
    return ""


class Waiter:
    """Polls Gmail every `every` seconds for up to `minutes` after a verification page appears."""

    def __init__(self, page_url: str, company: str, minutes: int = 10, every: int = 15):
        self.url, self.company = page_url, company
        self.since = time.time()
        self.until = self.since + minutes * 60
        self.every, self.next = every, self.since + 5
        self.done = False

    def due(self) -> bool:
        return not self.done and time.time() >= self.next and time.time() < self.until

    def check(self) -> dict | None:
        self.next = time.time() + self.every
        try:
            found = find(self.url, self.company, self.since)
        except Exception:
            found = None
        if found:
            self.done = True
        return found

    @property
    def expired(self) -> bool:
        return not self.done and time.time() >= self.until
