"""Chrome extension backend: autofill job forms in YOUR own Chrome (no automated browser, so sites see a person).

The extension sends the form's fields (labels, types, options) and the page address; this module answers with a
value per field (your profile, answer bank, saved answers, this job's answers), which documents go into which upload
field, and stores new answers you type so the next form fills them too. It never fills passwords, never ticks
consent boxes and never submits — that's always you.
"""
from __future__ import annotations

import re
from pathlib import Path

from rapidfuzz import fuzz

from . import config, db, phonefill
from .models import Application, Job

CONSENT_RX = re.compile(r"privacy|datenschutz|consent|einwillig|agree|zustimm|terms|gdpr|dsgvo|conditions|"
                        r"bedingungen|accept|akzeptier|newsletter|marketing", re.I)
SKIP_RX = re.compile(r"password|passwort|kennwort|captcha|dargestellte zeichen|angezeigte zeichen|sicherheitscode|"
                     r"security code|verification code|bestätigungscode|zeichen (ein|eingeben)|characters (shown|above|you see)|"
                     r"credit card|iban|search|suche|describe the job you want|job title, skill|title, skill or company|"
                     r"jobtitel, kompetenz|stichwort|keyword", re.I)
TYPE_RX = {"certificate": r"certificat|degree|diploma|abschluss|urkunde|bachelor|master|(?<!arbeits)zeugnis",
           "transcript": r"transcript|records|grades|noten|leistungs",
           "reference": r"reference|referenz|recommendation|empfehlung|arbeitszeugnis"}
YES = ("yes", "ja", "true", "y")
NO = ("no", "nein", "false", "n")


SYNONYMS = [{"frau", "ms", "mrs", "miss", "madam", "female", "weiblich", "w", "f"},
            {"herr", "mr", "mister", "sir", "male", "männlich", "maennlich", "m"},
            {"divers", "diverse", "mx", "non binary", "nonbinary", "other", "andere", "d", "x"}]
# the same question, worded differently: a saved answer for one is used for the others
ALIASES = [re.compile(r"^(anrede|salutation|ansprache|form of address|title|titel|prefix|mr\W+ms)\b", re.I),
           re.compile(r"^(nationalit|staatsangehörigkeit|staatsbürgerschaft|citizenship)", re.I),
           re.compile(r"^(geburtsort|place of birth|birthplace)", re.I)]


SALARY_RX = re.compile(r"salary|gehalt|vergütung|verguetung|compensation|einkommen|jahresbrutto|pay expectation", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def _saved(app_id: int | None) -> dict[str, str]:
    from .apply import answers
    b = answers.bank()
    out = dict((b.custom or {}) if b is not None else {})
    if app_id:
        with db.session() as s:
            a = s.get(Application, app_id)
        out.update(((a.quality_report or {}).get("form_answers") or {}) if a else {})
    return out


def _pick_option(value: str, options: list[str]) -> str | None:
    """The option that means `value` (Yes/Ja, Germany/Deutschland…); None if nothing fits well."""
    if not options or not value:
        return None
    if "," in value:   # "Salzgitter, Germany" → try "Germany", then "Salzgitter"
        for part in reversed([x.strip() for x in value.split(",") if x.strip()]):
            hit = _pick_option(part, options)
            if hit:
                return hit
        return None
    v = _norm(value)
    opts = [(o, _norm(o)) for o in options if o and not re.match(r"^\s*(-+|please|select|choose|bitte|wählen)", o, re.I)]
    for o, n in opts:
        if n == v:
            return o
    if v in YES or v in NO:
        group = YES if v in YES else NO
        for o, n in opts:
            if n.split(" ")[0] in group:
                return o
    for group in SYNONYMS:                 # Frau ↔ Ms./Mrs., Herr ↔ Mr., weiblich ↔ female/Frau …
        if v in group:
            for o, n in opts:
                if n in group or (n.split(" ")[0] if n else "") in group:
                    return o
    if v in ("germany", "deutschland"):
        for o, n in opts:
            if n in ("germany", "deutschland", "de"):
                return o
    for o, n in opts:
        if n.startswith(v) or (len(v) > 3 and v in n):
            return o
    best = max(((fuzz.ratio(v, n), o) for o, n in opts), default=(0, None))
    return best[1] if best[0] >= 82 else None


# common-sense answers when nothing saved says otherwise (you've never worked there, no relatives there…)
COMMON = [(re.compile(r"(jemals|bereits|schon|früher|zuvor|previously|ever|before).{0,60}(gearbeitet|beschäftigt|tätig|angestellt|"
                      r"worked|employed)|(gearbeitet|beschäftigt|worked|employed).{0,40}(tochtergesellschaft|subsidiar|bei uns|for us)", re.I), "No"),
          (re.compile(r"(verwandt|angehörig|relatives?|family members?).{0,60}(beschäftigt|arbeite|work|employ)", re.I), "No"),
          (re.compile(r"(schon|bereits|previously|before).{0,40}(beworben|applied)", re.I), "No")]
ADDRESS_RX = re.compile(r"^\s*(adresse|address|anschrift|wohnort|postanschrift)\b", re.I)


def _address_parts(fields: list[dict], rules: list[list[str]]) -> dict[str, str]:
    """One label ("Adresse:") over several boxes → street, postal code, city (by the box's own name/placeholder,
    else in the usual order) — never the street in every box."""
    from .apply import answers
    from collections import defaultdict
    try:
        b = answers.bank()
    except Exception:
        b = None
    if b is None:
        return {}
    parts = [("street", r"street|straße|strasse|str\b|address.?line|adresszeile", b.street_address),
             ("postal", r"postal|zip|plz|postleitzahl|postcode", b.postal_code),
             ("city", r"city|stadt|\bort\b|town|wohnort", b.city),
             ("country", r"country|land\b", "Germany")]
    groups: dict[str, list[dict]] = defaultdict(list)
    for f in fields:
        if (f.get("type") or "text") in ("text", "select") and ADDRESS_RX.search(f.get("label") or ""):
            groups[_norm(f.get("label") or "")].append(f)
    out = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        free = list(parts)
        for f in group:                           # 1) the box says what it is (name / id / placeholder)
            own = " ".join(str(f.get(k) or "") for k in ("name", "id", "placeholder", "aria"))
            hit = next((p for p in free if re.search(p[1], own, re.I)), None)
            if hit:
                out[str(f["key"])] = hit[2] or ""
                free.remove(hit)
        for f in group:                           # 2) otherwise: street, postal code, city, country in that order
            if str(f["key"]) not in out and free:
                out[str(f["key"])] = free.pop(0)[2] or ""
    return {k: v for k, v in out.items() if v}


def _value_for(f: dict, rules: list[list[str]], saved: dict[str, str]) -> str | None:
    label = (f.get("label") or "").strip()
    hay = " | ".join(x for x in (label, f.get("name"), f.get("id"), f.get("placeholder"), f.get("aria")) if x)
    if not hay or SKIP_RX.search(hay) or phonefill.is_trap(hay):
        return None
    # 1) the same question answered before (your words win over generic rules) — except salary: your profile's
    #    salary always wins, so an old form answer can never bring back an outdated figure
    if label and not SALARY_RX.search(label):
        q = _norm(label.rstrip(" *:"))
        best = max(((fuzz.ratio(q, _norm(k.rstrip(" *:"))), v) for k, v in saved.items()), default=(0, None))
        if best[0] >= 88:
            return best[1]
        for rx in ALIASES:                 # "Salutation" ← your saved "Anrede: Frau"
            if rx.search(label.strip()):
                hit = next((v for k, v in saved.items() if rx.search(k.strip())), None)
                if hit:
                    return hit
    # 2) profile rules (name, email, phone, salary, start date, work permit…) — label first, then name/id/placeholder
    for text in (label, hay):
        for rx, val in rules:
            try:
                if text and val and re.search(rx, text, re.I):
                    return val
            except re.error:
                continue
    return None


def _cv_for(app_id: int | None, title: str, text: str) -> tuple[str | None, Path | None]:
    """The tailored CV of the matched application; otherwise your best-fitting base CV from Resume Matcher."""
    if app_id:
        p = phonefill.file_path(app_id, "cv")
        if p:
            return "cv", p
    try:
        from .master_select import choose_master
        from .resume_matcher import ResumeMatcher
        family = choose_master(title or "", text or "").family
        out = config.DATA_DIR / "uploads" / f"base_cv_{family}.pdf"
        if not out.is_file():
            rm = ResumeMatcher()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(rm.cv_pdf(rm.base_cv(family).resume_id))
        return f"base:{family}", out
    except Exception:
        return None, None


OPENS = config.DATA_DIR / "ext_opens.json"   # applications you opened in Chrome from Job Agent (recent first)


def form_url(app_id: int) -> str | None:
    """The application form's address (the pre-filled form's if known, else the job's apply link)."""
    from .apply import form_prefill
    with db.session() as s:
        a = s.get(Application, app_id)
        j = s.get(Job, a.job_id) if a else None
    if not a or not j:
        return None
    pre = ((a.quality_report or {}).get("prefill") or {}).get("url")
    raw = pre or j.apply_url or j.url
    try:
        return form_prefill.form_url(raw) if raw and not pre else raw
    except Exception:
        return raw


def remember_open(app_id: int, url: str) -> None:
    import json
    import time
    items = json.loads(OPENS.read_text()) if OPENS.exists() else []
    items = [x for x in items if time.time() - x["t"] < 7200 and x["app_id"] != app_id]
    items.insert(0, {"app_id": app_id, "url": url, "t": time.time()})
    OPENS.parent.mkdir(parents=True, exist_ok=True)
    OPENS.write_text(json.dumps(items[:20]))


def _mentions_company(app_id: int, text: str) -> bool:
    with db.session() as s:
        a = s.get(Application, app_id)
        j = s.get(Job, a.job_id) if a else None
    words = [w for w in re.findall(r"[A-Za-zÄÖÜäöüß0-9]{3,}", (j.company_name if j else "") or "")
             if w.lower() not in ("gmbh", "inc", "ltd", "the", "und", "and", "group", "deutschland", "germany")]
    return bool(words) and words[0].lower() in (text or "").lower()


def opened_app(url: str, *alts: str, minutes: int = 120, fresh_minutes: int = 10, text: str = "") -> int | None:
    """The application you opened from Job Agent for this tab: same site within 2 hours, or — when the site
    redirected somewhere else (careers page → Greenhouse…) — the one you opened in the last 10 minutes, but only if
    this page mentions that company (so another job you open yourself never gets the wrong CV)."""
    import json
    import time
    if not OPENS.exists():
        return None
    items = [x for x in json.loads(OPENS.read_text()) if time.time() - x["t"] < minutes * 60]
    for x in items:                                # same site as the tab opened from Job Agent (job boards: same job)
        if any(u and phonefill.same_job_site(u, x["url"]) for u in (url, *alts)):
            return x["app_id"]
    on_board = phonefill.is_job_board(phonefill._key(url)[0])      # a job list mentions many companies
    if items and not on_board and time.time() - items[0]["t"] < fresh_minutes * 60 and _mentions_company(items[0]["app_id"], text):
        return items[0]["app_id"]
    return None


def expected(url: str, alt_url: str = "", text: str = "") -> dict:
    """Was this tab opened from Job Agent? Then the extension fills it by itself."""
    app_id = opened_app(url, alt_url, minutes=20, fresh_minutes=5, text=text)
    if not app_id:
        return {"job": None}
    with db.session() as s:
        a = s.get(Application, app_id)
        j = s.get(Job, a.job_id) if a else None
    return {"job": {"app_id": app_id, "title": j.title, "company": j.company_name} if j else None}


# 📌 the CV + letter you made last (in the extension) go along to every tab — LinkedIn → the company's own form —
# until you press ↺ in the panel or make one for another job. A page that clearly belongs to another saved job wins.
PIN_PATH = config.DATA_DIR / "ext_pinned.json"


def pin(app_id: int) -> None:
    import json
    import time
    try:
        PIN_PATH.parent.mkdir(parents=True, exist_ok=True)
        PIN_PATH.write_text(json.dumps({"app_id": int(app_id), "t": time.time()}))
    except OSError:
        pass


def unpin() -> None:
    PIN_PATH.unlink(missing_ok=True)


def pinned() -> int | None:
    import json
    try:
        app_id = int(json.loads(PIN_PATH.read_text())["app_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    with db.session() as s:
        a = s.get(Application, app_id)
    return app_id if a and a.status not in ("removed", "skipped") else None


def _match(url: str, alt_url: str, title: str, text: str) -> tuple[int | None, dict | None]:
    """Which saved application this page belongs to (opened from Job Agent, the same job URL — else the pinned one)."""
    app_id = (opened_app(url, alt_url, text=f"{title} {text}") or phonefill.match_app(url)
              or (phonefill.match_app(alt_url) if alt_url and alt_url != url else None))
    is_pin = False
    if not app_id:
        app_id = pinned()
        is_pin = bool(app_id)
    job = None
    if app_id:
        with db.session() as s:
            a = s.get(Application, app_id)
            j = s.get(Job, a.job_id) if a else None
        if a and j:
            job = {"app_id": a.id, "title": j.title, "company": j.company_name, "status": a.status, "pinned": is_pin}
    return app_id, job


def kit(url: str, alt_url: str = "", title: str = "", text: str = "") -> dict:
    """Every file for this application, for the panel's drag / download list — the way to get files into upload
    boxes that ignore files put in by a script (Indeed, some Workday steps)."""
    from . import documents
    app_id, job = _match(url, alt_url, title, text)
    if app_id:
        try:                                       # your latest edits (dashboard / Resume Matcher) first
            from .tailor import refresh_if_changed
            refresh_if_changed(int(app_id))
        except Exception:
            pass
    cv_id, cv_path = _cv_for(app_id, title, text)
    out = []
    company = (job or {}).get("company") if isinstance(job, dict) else None
    if cv_path:   # say which CV it is: made for this job, or your general master (no tailored one yet)
        label = (f"📄 CV — made for {company}" if cv_id == "cv" and company else "📄 CV — made for this job" if cv_id == "cv"
                 else f"📄 CV — general ({str(cv_id).split(':')[-1].upper() if str(cv_id).endswith('sap') else str(cv_id).split(':')[-1].capitalize()} master, not tailored)")
        out.append({"ids": [cv_id], "combine": False, "app": app_id, "label": label})
    if app_id and phonefill.file_path(app_id, "letter"):
        out.append({"ids": ["letter"], "combine": False, "app": app_id,
                    "label": f"✉️ Cover letter — made for {company}" if company else "✉️ Cover letter — made for this job"})
    for d in documents.all_docs():
        out.append({"ids": [f"doc:{d.id}"], "combine": False, "app": app_id,
                    "label": f"{documents.TYPES.get(d.type, '📎').split(' ')[0]} {d.label}"})
    if len(out) > 1:
        out.append({"ids": [i for x in out for i in x["ids"]], "combine": True, "app": app_id, "label": "📚 Everything in one PDF"})
    if documents.photo():                          # never part of the combined PDF
        out.append({"ids": ["photo"], "combine": False, "app": app_id, "label": "📸 Photo"})
    for f in out:                                  # a version per file: the extension re-downloads when it changes
        f["v"] = _version(f["ids"], app_id)
    return {"job": job, "files": out}


def _version(ids: list[str], app_id: int | None) -> str:
    """Changes whenever any underlying file changes (your edits in the dashboard / Resume Matcher)."""
    from . import documents
    parts = []
    for i in ids:
        p = None
        if i in ("cv", "letter") and app_id:
            p = phonefill.file_path(int(app_id), i)
        elif i.startswith("base:"):
            p = config.DATA_DIR / "uploads" / f"base_cv_{re.sub(r'[^a-z]', '', i[5:])}.pdf"
        elif i.startswith("doc:"):
            d = documents.get(i[4:])
            p = d.path if d else None
        elif i == "photo":
            p = documents.photo()
        elif i.startswith("chat:"):
            from .ext_chat import chat_file
            p = chat_file(i[5:])
        try:
            st = Path(p).stat() if p else None
            parts.append(f"{st.st_mtime_ns}-{st.st_size}" if st else "0")
        except OSError:
            parts.append("0")
    return ".".join(parts)


def fill(url: str, title: str, text: str, fields: list[dict], alt_url: str = "") -> dict:
    from . import documents
    from .apply import form_prefill
    from .phonefill import mobile_bundle
    app_id, job = _match(url, alt_url, title, text)
    if app_id:
        from . import recent
        recent.note(None, app_id, "fill")
    rules = mobile_bundle()["fields"]
    saved = _saved(app_id)
    values, skipped, files = {}, {}, {}
    uploads = []
    address = _address_parts(fields[:300], rules)
    for f in fields[:300]:
        key, kind = str(f.get("key")), f.get("type") or "text"
        label = f.get("label") or ""
        if kind == "file":
            uploads.append(f)
            continue
        if phonefill.is_trap(" ".join(str(f.get(k) or "") for k in ("label", "name", "id", "placeholder", "aria"))):
            skipped[key] = "trap"                  # bot trap: the panel tells you to leave it empty
            continue
        if kind == "password":
            skipped[key] = "password — Chrome's password manager fills this (key icon in the address bar, or 'Suggest strong password')"
            continue
        if kind == "checkbox":
            if CONSENT_RX.search(label):
                skipped[key] = "consent — tick it yourself"
                continue
            v = _value_for(f, rules, saved)
            if v and _norm(v) in YES + NO:
                values[key] = "yes" if _norm(v) in YES else "no"
            continue
        v = address.get(key) or _value_for(f, rules, saved)
        if v is None and kind in ("radio", "select") and label:
            v = next((ans for rx, ans in COMMON if rx.search(label)), None)
        if v is None:
            continue
        from .field_format import fit
        shaped = fit(f, v)          # in the field's shape (date format, number, an exact option, length…)
        if shaped is None:
            continue                # doesn't fit this field: the answer agent writes one that does
        values[key] = shaped
    # documents: the same rules as pre-fill — CV field gets the CV, letter field the letter, a documents field the rest;
    # a form with one general field gets everything (one combined PDF if it takes a single file)
    cv_id, cv_path = _cv_for(app_id, title, text)
    letter = "letter" if app_id and phonefill.file_path(app_id, "letter") else None
    docs = [f"doc:{d.id}" for d in documents.all_docs()]
    # 1) your attachment rules (popup → 📎 Attachments): specific fields first, then "what's left" fields
    att_rules = attachment_rules()
    placed: set[str] = set()

    def resolve(ids: list[str]) -> list[str]:
        out = []
        for i in ids:
            if i == "cv" and cv_id:
                out.append(cv_id)
            elif i == "letter" and letter:
                out.append(letter)
            elif i.startswith("doc:") and i in docs:
                out.append(i)
        return list(dict.fromkeys(out))
    ruled = {}
    for f in uploads:
        r = rule_for(f.get("label") or f.get("aria") or f.get("name") or "", att_rules)
        if r:
            ruled[str(f.get("key"))] = r
    for rest_pass in (False, True):
        for f in uploads:
            key, r = str(f.get("key")), ruled.get(str(f.get("key")))
            if not r or r["rest"] != rest_pass:
                continue
            ids = [x for x in resolve(r["ids"]) if not (rest_pass and x in placed)]
            if ids:
                placed.update(ids)
                files[key] = {"ids": ids, "combine": len(ids) > 1 and not f.get("multiple"), "app": app_id}
    uploads = [f for f in uploads if str(f.get("key")) not in ruled]
    # 📸 photo fields get your photo and nothing else; your photo never goes anywhere else
    pic = documents.photo()
    for f in list(uploads):
        own = f.get("label") or f.get("aria") or ""
        if form_prefill.is_photo_field(own, f.get("accept") or ""):
            uploads.remove(f)
            if pic:
                files[str(f.get("key"))] = {"ids": ["photo"], "combine": False, "app": app_id}
    # 2) fields no rule covers: the automatic placement
    kinds = []
    for f in uploads:
        own = f.get("label") or ""
        hay = " | ".join(x for x in (own, f.get("name"), f.get("id"), f.get("aria")) if x)
        k = ("letter" if form_prefill.LETTER_RX.search(own) else "cv" if form_prefill.CV_RX.search(own) else
             "extra" if form_prefill.EXTRA_RX.search(own) else "letter" if form_prefill.LETTER_RX.search(hay) else
             "cv" if form_prefill.CV_RX.search(hay) else "extra" if form_prefill.EXTRA_RX.search(hay) else "unknown")
        kinds.append([f, k])
    generic = {id(f) for f, k in kinds if k == "unknown"}
    if not any(k == "cv" for _, k in kinds):
        host = next((x for x in kinds if x[1] == "unknown"), None) or next((x for x in kinds if x[1] == "extra"), None)
        if host:
            host[1] = "cv"
            generic.add(id(host[0]))
    for x in kinds:
        if x[1] == "unknown":
            x[1] = "extra"
    has_letter = any(k == "letter" for _, k in kinds)
    has_extra = any(k == "extra" for _, k in kinds)
    by_type = {d.id: d.type for d in documents.all_docs()}
    has_letter = has_letter or any("letter" in r["ids"] for r in ruled.values())
    extras = [x for x in ([letter] if letter and not has_letter else []) + docs if x not in placed]

    def wanted(f) -> set[str] | None:   # which document types a documents field asks for (None = anything)
        own = " ".join(x for x in (f.get("label"), f.get("name"), f.get("id"), f.get("aria")) if x)
        types = {t for t, rx in TYPE_RX.items() if re.search(rx, own, re.I)}
        return types or None

    extra_fields = [f for f, k in kinds if k == "extra"]
    specific = {str(f.get("key")): wanted(f) for f in extra_fields}
    for f, k in kinds:
        multi, key = bool(f.get("multiple")), str(f.get("key"))
        ids: list[str] = []
        if k == "cv" and cv_id:
            ids = [cv_id] + ([x for x in extras if x not in placed] if extras and not has_extra and (multi or id(f) in generic) else [])
        elif k == "letter" and letter:
            ids = [letter]
        elif k == "extra":
            want = specific[key]
            if want:   # "Certificate", "Transcript", "References"…: just those documents
                ids = [x for x in docs if x not in placed and by_type.get(x[4:]) in want]
            else:      # "Additional documents", "Other": what no specific field took
                later_specific = set().union(*[w for kk, w in specific.items() if w and kk != key]) if specific else set()
                ids = [x for x in extras if x not in placed and (x == "letter" or by_type.get(x[4:]) not in later_specific)]
        if ids:
            placed.update(ids)
            files[key] = {"ids": ids, "combine": len(ids) > 1 and not multi, "app": app_id}
    return {"job": job, "values": values, "files": files, "skipped": skipped,
            "cv": cv_path.name if cv_path else None, "docs": len(docs)}


def display_name(path: Path, ids: list[str]) -> str:
    """The file name the employer sees: your name, never an internal one like base_cv_analyst.pdf."""
    if path.name.startswith("base_cv_"):
        try:
            from .apply.dispatch import _person
            p = _person()
            return f"{p['first_name']}_{p['last_name']}_CV.pdf".replace(" ", "_")
        except Exception:
            return "CV.pdf"
    return path.name


def file_for(ids: list[str], app_id: int | None, combine: bool) -> Path | None:
    """One file (or one combined PDF) for the extension to put into an upload field."""
    from . import documents
    paths: list[Path] = []
    for i in ids[:20]:
        p = None
        if i in ("cv", "letter") and app_id:
            from .tailor import refresh_if_changed
            refresh_if_changed(int(app_id))        # attach your latest Resume Matcher version
            p = phonefill.file_path(int(app_id), i)
        elif i.startswith("base:"):
            p = config.DATA_DIR / "uploads" / f"base_cv_{re.sub(r'[^a-z]', '', i[5:])}.pdf"
        elif i.startswith("doc:"):
            d = documents.get(i[4:])
            p = d.path if d else None
        elif i == "photo":
            p = documents.photo()
        elif i.startswith("chat:"):                # a document you made in the chat
            from .ext_chat import chat_file
            p = chat_file(i[5:])
        if p and Path(p).is_file():
            paths.append(Path(p))
    if not paths:
        return None
    if combine:                                    # only PDFs can be merged; the photo stays a photo
        paths = [p for p in paths if p.suffix.lower() == ".pdf"] or paths[:1]
    if len(paths) == 1 or not combine:
        return paths[0]
    from .apply.dispatch import _person
    try:
        person = _person()
        stem = f"{person['first_name']}_{person['last_name']}".strip("_")
    except Exception:
        stem = "Application"
    types = {documents.get(i[4:]).type for i in ids if i.startswith("doc:") and documents.get(i[4:])}
    only_docs = all(i.startswith("doc:") for i in ids)
    what = ({"reference": "References", "certificate": "Certificates", "transcript": "Transcripts"}.get(next(iter(types)))
            if only_docs and len(types) == 1 else "Bewerbungsunterlagen")   # named after what's inside
    out = config.DATA_DIR / "uploads" / f"{stem}_{what}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    documents.combine(paths, out)
    return out


def learn_check(url: str, items: list[dict]) -> tuple[list[dict], list[dict], int | None]:
    """Which typed answers are new, which you've saved already, which are never saved (and why)."""
    from .phonefill import mobile_bundle
    app_id = opened_app(url) or phonefill.match_app(url)
    rules, saved = mobile_bundle()["fields"], _saved(app_id)
    new, report = [], []
    from collections import Counter
    seen_labels = Counter(_norm(str(it.get("label") or "")) for it in (items or [])[:100])
    for it in (items or [])[:100]:
        label = str(it.get("label") or "").strip()
        value = str(it.get("value") or "").strip()
        if not label or not value:
            continue
        why = ("split into several boxes (e.g. day / month / year) — not saved, it would keep only one part"
               if seen_labels[_norm(label)] > 1 else
               "salary — set it once in Settings → Form answers" if SALARY_RX.search(label) else
               "bot trap — leave it empty" if phonefill.is_trap(label) else
               "consent — never saved" if CONSENT_RX.search(label) else
               "password — Chrome's password manager keeps these" if re.search(r"password|passwort|kennwort", label, re.I) else
               "not saved (search box / payment / captcha)" if SKIP_RX.search(label) else None)
        if why:
            report.append({"label": label, "status": "skip", "why": why})
            continue
        known = _value_for({"label": label, "type": it.get("kind") or "text"}, rules, saved)
        if known is not None and _norm(known) == _norm(value):
            report.append({"label": label, "status": "known", "why": "already saved"})
            continue
        report.append({"label": label, "value": value[:120], "status": "new" if known is None else "changed",
                       "why": "new answer" if known is None else f"you had “{known[:40]}”"})
        new.append({"label": label, "value": value, "kind": "choice" if it.get("kind") in ("select", "radio") else "text",
                    "app_id": app_id})
    return new, report, app_id


def learn(url: str, items: list[dict], dry: bool = False) -> dict:
    """New answers you typed on a form: short facts → answer bank (for every job), job-specific texts → this job.
    dry=True only says what's new (the panel lists them with a Save button)."""
    new, report, _ = learn_check(url, items)
    saved = 0 if dry or not new else phonefill.mobile_remember(new)
    return {"saved": saved, "items": report}


def answers_list() -> list[dict]:
    from .apply import answers
    b = answers.bank()
    return [{"q": q, "a": a} for q, a in ((b.custom or {}) if b is not None else {}).items()]


def answer_set(q: str, a: str | None) -> None:
    """Add, change (a given) or delete (a None) a saved answer."""
    import yaml
    from .profile_schema import ANSWER_BANK_PATH
    q = q.strip()[:200]
    if not q:
        return
    raw = ANSWER_BANK_PATH.read_text(encoding="utf-8") if ANSWER_BANK_PATH.exists() else ""
    header = "".join(l for l in raw.splitlines(True) if l.startswith("#"))
    data = yaml.safe_load(raw) or {}
    custom = data.setdefault("custom", {})
    if a is None:
        custom.pop(q, None)
    else:
        custom[q] = a.strip()[:2000]
    ANSWER_BANK_PATH.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


# ---------------------------------------------------------------- personal details & attachment rules (shown in the popup)

DETAILS = [   # key, label as forms ask it, kind
    ("phone", "Phone", "text"), ("street_address", "Street address", "text"), ("postal_code", "Postal code", "text"),
    ("city", "City", "text"), ("nationality", "Nationality", "text"), ("work_permit", "Work permit / right to work", "text"),
    ("needs_visa_sponsorship", "Do you need visa sponsorship?", "bool"), ("earliest_start", "Earliest start date", "text"),
    ("notice_period", "Notice period", "text"), ("salary.expected_eur_gross_year", "Salary expectation (€ gross / year)", "int"),
    ("salary.minimum_eur_gross_year", "Minimum salary (€ / year)", "int"), ("willing_to_relocate", "Willing to relocate?", "bool"),
    ("remote_preference", "Work mode (remote / hybrid / onsite)", "choice:any,remote,hybrid,onsite"),
    ("drivers_license", "Driver's licence?", "bool"), ("weekly_hours", "Weekly hours", "int"),
    ("links.linkedin", "LinkedIn", "text"), ("links.github", "GitHub", "text"), ("links.website", "Portfolio / website", "text"),
    ("how_did_you_hear_default", "How did you hear about us?", "text"),
]
RULES_PATH = config.PROFILE_DIR / "attachment_rules.yaml"


def _bank_raw() -> tuple[dict, str]:
    import yaml
    from .profile_schema import ANSWER_BANK_PATH
    raw = ANSWER_BANK_PATH.read_text(encoding="utf-8") if ANSWER_BANK_PATH.exists() else ""
    return (yaml.safe_load(raw) or {}), "".join(l for l in raw.splitlines(True) if l.startswith("#"))


def _get(d: dict, dotted: str):
    for k in dotted.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


def details() -> list[dict]:
    """Everything the extension fills about you: name/email from your CV in Resume Matcher (change them there),
    the rest from your answer bank (editable here)."""
    out = []
    try:
        from .apply.dispatch import _person
        p = _person()
        for label, v in (("First name", p.get("first_name")), ("Last name", p.get("last_name")),
                         ("Full name", f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()), ("Email", p.get("email"))):
            out.append({"key": "", "label": label, "value": v or "", "kind": "text", "readonly": True,
                        "note": "from your CV in Resume Matcher"})
    except Exception:
        pass
    data, _ = _bank_raw()
    for key, label, kind in DETAILS:
        v = _get(data, key)
        out.append({"key": key, "label": label, "kind": kind, "readonly": False,
                    "value": "" if v in (None, "TODO") else ("yes" if v is True else "no" if v is False else str(v))})
    return out


def set_detail(key: str, value: str) -> None:
    import yaml
    from pydantic import ValidationError
    from .profile_schema import ANSWER_BANK_PATH, AnswerBank
    kind = next((k for kk, _, k in DETAILS if kk == key), None)
    if kind is None:
        raise ValueError("unknown detail")
    value = (value or "").strip()
    if not value:
        typed = None
    elif kind == "bool":
        typed = value.lower() in YES
    elif kind == "int":
        digits = "".join(c for c in value if c.isdigit())
        if not digits:
            raise ValueError("Please type a number, e.g. 55000")
        typed = int(digits)
    elif kind.startswith("choice:"):
        if value not in kind[7:].split(","):
            raise ValueError("Choose one of: " + kind[7:].replace(",", ", "))
        typed = value
    else:
        typed = value[:300]
    data, header = _bank_raw()
    node = data
    keys = key.split(".")
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    if typed is None:
        node.pop(keys[-1], None)
    else:
        node[keys[-1]] = typed
    try:
        AnswerBank.model_validate(data)
    except ValidationError as exc:   # only refuse problems with this field (others may still be TODO)
        mine = [e for e in exc.errors() if ".".join(str(x) for x in e["loc"]) == key]
        if mine:
            raise ValueError(mine[0]["msg"])
    ANSWER_BANK_PATH.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _default_rules() -> list[dict]:
    from . import documents
    by = lambda t: [f"doc:{d.id}" for d in documents.all_docs() if d.type == t]  # noqa: E731
    rules = [{"label": "Resume / CV / Lebenslauf", "ids": ["cv"], "rest": False},
             {"label": "Cover letter / Anschreiben / Motivation letter", "ids": ["letter"], "rest": False},
             {"label": "Certificate / Degree / Diploma / Zeugnis", "ids": by("certificate"), "rest": False},
             {"label": "Transcript / Grades / Notenspiegel", "ids": by("transcript"), "rest": False},
             {"label": "References / Reference letters / Arbeitszeugnis", "ids": by("reference"), "rest": False},
             {"label": "Additional documents / Other documents / Attachments / Anlagen", "ids": by("certificate") + by("transcript") + by("reference") + by("other"),
              "rest": True}]
    return [r for r in rules if r["ids"]]


def attachment_rules() -> list[dict]:
    """Which documents go into which upload field. 'rest' = only what no other field on the form took."""
    import yaml
    if RULES_PATH.exists():
        return (yaml.safe_load(RULES_PATH.read_text(encoding="utf-8")) or {}).get("rules") or []
    return _default_rules()


def save_attachment_rules(rules: list[dict]) -> list[dict]:
    import yaml
    clean = []
    for r in rules[:40]:
        label = str(r.get("label") or "").strip()[:150]
        ids = [str(i) for i in (r.get("ids") or []) if re.match(r"^(cv|letter|doc:[\w-]+)$", str(i))]
        if label and ids:
            clean.append({"label": label, "ids": ids, "rest": bool(r.get("rest"))})
    RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
    RULES_PATH.write_text("# Which documents go into which upload field (edited in the Chrome extension)\n"
                          + yaml.safe_dump({"rules": clean}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return clean


def rule_for(field_label: str, rules: list[dict]) -> dict | None:
    """The rule whose label (any of its "/" alternatives) best matches an upload field's label."""
    lab = _norm(field_label)
    if not lab:
        return None
    best, score = None, 0
    for r in rules:
        for alt in (a for a in re.split(r"\s*/\s*", r["label"]) if a.strip()):
            a = _norm(alt)
            words = a.split()
            hit = len(a) if words and all(w in lab.split() or (len(w) > 4 and w in lab) for w in words) else 0
            if not hit and fuzz.partial_ratio(a, lab) >= 90 and len(a) > 4:
                hit = len(a) - 1
            if hit > score:
                best, score = r, hit
    return best


def doc_choices(app_id: int | None = None) -> list[dict]:
    from . import documents
    return ([{"id": "cv", "label": "📄 CV (tailored for the job, else your base CV)"},
             {"id": "letter", "label": "✉️ Cover letter (when the job has one)"}]
            + [{"id": f"doc:{d.id}", "label": f"{documents.TYPES.get(d.type, '📎').split(' ')[0]} {d.label}"} for d in documents.all_docs()])


# ---------------------------------------------------------------- 🎯 jobs found outside Job Agent: prepare CV + letter on the spot

PREP: dict[str, dict] = {}   # page key → {"res": TryResult, "url": …}


def _existing_app(url: str, title: str = "", company: str = "") -> int | None:
    """Already prepared for this job (same page, or the same company + title — e.g. added before by pasting the
    text, which has no link), so a second tap doesn't make a duplicate."""
    from sqlmodel import select
    from .dedupe import normalise_company, normalise_title
    with db.session() as s:
        rows = s.exec(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.tailored_cv_path.is_not(None))).all()
    for a, j in rows:
        if any(phonefill.same_page(url, u) for u in (j.url, j.apply_url)):
            return a.id
    if title and company:
        t, c = normalise_title(title), normalise_company(company)
        for a, j in rows:
            if normalise_company(j.company_name or "") == c and normalise_title(j.title or "") == t:
                return a.id
    return None


def cv_suggestion(title: str, text: str) -> dict:
    """Which master CV a job would be tailored from (shown in the extension before you start)."""
    from .master_select import cv_for
    from .tailor import BASE_CVS
    c = cv_for(title or "", text or "")
    return {"cv": c.family, "label": BASE_CVS.get(c.family, c.family), "reason": c.reason,
            "choices": {k: v for k, v in BASE_CVS.items() if k != "auto"}}


def prepare(url: str, title: str, company: str, location: str, text: str, base_cv: str | None = None) -> dict:
    """Start tailoring a CV + cover letter in Resume Matcher for the job on this page (3–5 minutes)."""
    import threading
    from .single import TryResult, try_job
    title, company, text = (title or "").strip(), (company or "").strip(), (text or "").strip()
    if not title or not company:
        return {"error": "Type the job title and the company first."}
    if len(text) < 150:
        return {"error": "This page has too little job text — open the job ad itself (with the description), then try again."}
    done = _existing_app(url, title, company)
    if done:
        remember_open(done, url)
        pin(done)
        return {"key": url, "status": "ready", "application_id": done, "steps": ["Already prepared for this job."]}
    cur = PREP.get(url)
    if cur and cur["res"].status == "running":
        return {"key": url, "status": "running", "steps": cur["res"].steps}
    res = TryResult()
    PREP[url] = {"res": res, "url": url}

    def run():
        try_job(url, text=text[:20000], title=title[:200], company=company[:120], location=(location or "")[:120] or None, res=res,
                options={"base_cv": base_cv} if base_cv and base_cv != "auto" else None)
        try:
            if res.application_id and res.status in ("awaiting_approval", "qa_failed"):
                remember_open(res.application_id, url)
            if res.application_id and res.status != "error":
                pin(res.application_id)          # 📌 these files go along to every tab (the company's form…)
        finally:
            PREP[url]["done"] = True   # "ready" only once this site is linked to the new files
    threading.Thread(target=run, daemon=True).start()
    return {"key": url, "status": "running", "steps": res.steps}


def prepare_status(key: str) -> dict:
    cur = PREP.get(key)
    if not cur:
        done = _existing_app(key)
        if done:
            return {"status": "ready", "application_id": done, "steps": []}
        return {"status": "lost", "steps": [], "error": "Job Agent restarted while making it. If it was saved, it's made "
                "again by itself (see Job Agent → Review in a few minutes); otherwise press Try again."}
    r = cur["res"]
    status = ("running" if (r.status == "running" or not cur.get("done")) else "error" if r.status == "error"
              else "waiting" if r.status == "queued" else "ready")       # waiting = AI busy, retried by itself
    return {"status": status, "application_id": r.application_id, "steps": r.steps[-6:], "error": r.error,
            "quality_ok": r.status == "awaiting_approval"}
