"""Parsing helpers shared by adapters."""
from __future__ import annotations

import html as htmllib
import re
from datetime import datetime, timedelta, timezone

from selectolax.lexbor import LexborHTMLParser as HTMLParser

DE_HINTS = ("deutschland", "germany", "berlin", "münchen", "munich", "hamburg", "frankfurt", "köln",
            "cologne", "stuttgart", "düsseldorf", "dusseldorf", "leipzig", "dresden", "hannover",
            "nürnberg", "nuremberg", "bremen", "essen", "dortmund", "bonn", "karlsruhe", "mannheim",
            "heidelberg", "darmstadt", "wiesbaden", "mainz", "aachen", "münster", "freiburg", "augsburg",
            "regensburg", "ingolstadt", "wolfsburg", "braunschweig", "salzgitter", "passau", "jena",
            "potsdam", "kiel", "lübeck", "rostock", "magdeburg", "erlangen", "ulm", "bielefeld",
            "walldorf", "garching", "eschborn", "herzogenaurach", "gütersloh", "bochum", "duisburg",
            "würzburg", "remote germany", "remote (germany)", "germany remote")
# country code "DE" only as a whole token ("Berlin, DE", "(DE)") — never inside "Denmark"/"Delaware"
DE_CODE = re.compile(r"(?:^|[\s,(/|-])de(?:$|[\s,)/|-])")


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    if "&lt;" in s and "<" not in s:
        s = htmllib.unescape(s)
    tree = HTMLParser(s)
    for tag in tree.css("script, style"):
        tag.decompose()
    for br in tree.css("br, p, li, h1, h2, h3, h4, div"):
        br.insert_after("\n")
    text = tree.body.text(separator=" ") if tree.body else tree.text(separator=" ")
    text = htmllib.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def parse_dt(value) -> datetime | None:
    """ISO strings, epoch ms/s, or 'YYYY-MM-DD'. Always returns aware UTC."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            v = value / 1000 if value > 1e11 else value
            return datetime.fromtimestamp(v, tz=timezone.utc)
        s = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None


def parse_relative(text: str | None, now: datetime | None = None) -> datetime | None:
    """Workday-style 'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / '30+ Days Ago'."""
    if not text:
        return None
    now = now or datetime.now(timezone.utc)
    t = text.lower()
    if "today" in t or "heute" in t:
        return now
    if "yesterday" in t or "gestern" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*(day|tag)", t)
    if m:
        return now - timedelta(days=int(m.group(1)))
    return None


def looks_german(location: str | None) -> bool:
    if not location:
        return False
    loc = f" {location.lower()} "
    return any(h in loc for h in DE_HINTS) or bool(DE_CODE.search(loc))


def remote_type(*texts: str | None) -> str | None:
    t = " ".join(x for x in texts if x).lower()
    if not t:
        return None
    if "hybrid" in t:
        return "hybrid"
    if re.search(r"\bremote\b|home ?office|fully remote|100% remote|mobiles arbeiten", t):
        return "remote"
    return None
