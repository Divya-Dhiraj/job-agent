"""Make an answer fit the field it goes into — locally, no AI.

A saved answer like "immediately" is right for "When can you start?" as text, but a date field needs 2026-11-25,
a field with placeholder TT.MM.JJJJ needs 25.11.2026, a number field needs 60000 (not "60.000 EUR"), a dropdown needs
one of its options. fit() returns the value in the field's shape, or None when it can't be made to fit (then the
answer agent writes one that does).
"""
from __future__ import annotations

import re
from datetime import date, datetime

_MONTHS = {m: i for i, ms in enumerate([("jan", "januar", "january"), ("feb", "februar", "february"), ("mar", "mär", "märz", "march"),
                                        ("apr", "april"), ("may", "mai"), ("jun", "juni", "june"), ("jul", "juli", "july"),
                                        ("aug", "august"), ("sep", "sept", "september"), ("oct", "okt", "oktober", "october"),
                                        ("nov", "november"), ("dec", "dez", "dezember", "december")], 1) for m in ms}
_NOW = re.compile(r"\b(immediately|sofort|ab sofort|asap|as soon as possible|right away|now|jederzeit|anytime)\b", re.I)
_GERMAN = re.compile(r"[äöüß]|\b(eintritt\w*|beginn|verfügbar\w*|ab wann|gewünscht\w*|datum|frühest\w*|kündigungsfrist|ihr|sie)\b", re.I)
_DATE_FIELD = re.compile(r"date|datum|start|beginn|eintritt|available from|verfügbar ab|birth|geburt|ab wann", re.I)


def parse_date(value: str) -> date | None:
    v = (value or "").strip()
    if _NOW.search(v):
        return date.today()
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", v)
    if m:
        return _safe(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", v)
    if m:
        return _safe(int(m[3]), int(m[2]), int(m[1]))
    m = re.search(r"\b(\d{1,2})\.?\s+([a-zäö]+)\.?\s+(\d{4})\b", v, re.I)
    if m and m[2].lower()[:4].rstrip(".") in _MONTHS or (m and m[2].lower() in _MONTHS):
        return _safe(int(m[3]), _MONTHS.get(m[2].lower(), _MONTHS.get(m[2].lower()[:3])), int(m[1]))
    m = re.search(r"\b([a-zäö]+)\.?\s+(\d{1,2}),?\s+(\d{4})\b", v, re.I)
    if m and m[1].lower() in _MONTHS:
        return _safe(int(m[3]), _MONTHS[m[1].lower()], int(m[2]))
    return None


def _safe(y: int, mo: int | None, d: int) -> date | None:
    try:
        return date(y, mo or 0, d)
    except (ValueError, TypeError):
        return None


def _date_format(hint: str) -> str | None:
    h = (hint or "").upper()
    for pat, fmt in (("TT.MM.JJJJ", "%d.%m.%Y"), ("DD.MM.YYYY", "%d.%m.%Y"), ("DD/MM/YYYY", "%d/%m/%Y"),
                     ("MM/DD/YYYY", "%m/%d/%Y"), ("YYYY-MM-DD", "%Y-%m-%d"), ("JJJJ-MM-TT", "%Y-%m-%d"), ("MM/YYYY", "%m/%Y")):
        if pat in h:
            return fmt
    return None


def parse_number(value: str) -> str | None:
    v = (value or "").lower().replace(" ", " ")
    m = re.search(r"(\d{1,3}(?:[.,\s]\d{3})+|\d+(?:[.,]\d+)?)\s*(k|tsd|tausend)?\b", v)
    if not m:
        return None
    raw, mult = m[1], m[2]
    if re.fullmatch(r"\d{1,3}(?:[.,\s]\d{3})+", raw):        # 60.000 / 60,000 / 60 000
        num = float(re.sub(r"[.,\s]", "", raw))
    else:
        num = float(raw.replace(",", "."))
    if mult:
        num *= 1000
    return str(int(num)) if num == int(num) else str(num)


def fit(f: dict, value: str | None) -> str | None:
    """value shaped for field f, or None if it doesn't fit."""
    from .extfill import NO, YES, _norm, _pick_option
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    kind = f.get("type") or "text"
    inp = (f.get("input") or "").lower()
    hint = " ".join(str(f.get(k) or "") for k in ("placeholder", "label", "help"))
    if kind in ("select", "radio"):
        return _pick_option(v, f.get("options") or [])
    if kind == "checkbox":
        n = _norm(v)
        return "yes" if n in YES else "no" if n in NO else None
    if inp == "email":
        m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", v)
        return m[0] if m else None
    if inp == "tel":
        return v if len(re.sub(r"\D", "", v)) >= 6 and re.fullmatch(r"[+\d\s()/.-]+", v) else None
    if inp == "url":
        if re.match(r"https?://", v):
            return v
        return f"https://{v}" if re.fullmatch(r"[\w.-]+\.[a-z]{2,}(/\S*)?", v, re.I) else None
    if inp == "number":
        n = parse_number(v)
        if n is None:
            return None
        try:
            if f.get("min") not in (None, "") and float(n) < float(f["min"]):
                return None
            if f.get("max") not in (None, "") and float(n) > float(f["max"]):
                return None
        except ValueError:
            pass
        return n
    if inp in ("date", "month", "datetime-local"):
        d = parse_date(v)
        if not d:
            return None
        return d.strftime("%Y-%m") if inp == "month" else d.isoformat() if inp == "date" else d.isoformat() + "T09:00"
    fmt = _date_format(f.get("placeholder") or "") or (_date_format(hint) if _DATE_FIELD.search(hint) else None)
    if fmt:                                                   # a text box that asks for a date in a given format
        d = parse_date(v)
        return d.strftime(fmt) if d else None
    if _NOW.search(v) and len(v) < 30 and _GERMAN.search(hint):     # "Immediately" on a German form
        return date.today().strftime("%d.%m.%Y") if re.search(r"datum", hint, re.I) else "ab sofort"
    ml = f.get("maxlength")
    if ml and str(ml).isdigit() and 0 < int(ml) < len(v):
        return None                                           # too long: the agent writes a shorter one
    pat = f.get("pattern")
    if pat:
        try:
            if not re.fullmatch(pat, v):
                return None
        except re.error:
            pass
    return v


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d (%A)")
