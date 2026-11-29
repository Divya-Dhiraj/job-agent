"""Tap-only help for the phone form (live page): account sign-up, passwords, suggestion chips, uploads.

- autofill(): fills everything known on the CURRENT page (new pages too, e.g. an ATS sign-up after "Apply"):
  email + "retype email", names, the usual answer-bank fields, and password + "retype password".
- Passwords: generated to fit the rules printed on the page (e.g. 10–18 chars, upper+lower, digit/punctuation,
  no spaces), stored in macOS Keychain per site (`ats_pw:<host>`) and reused on that site's login page.
  A password never leaves the Mac: it is never sent to the phone, Telegram, logs, SQLite or Excel.
- suggestions(): 1–4 tap-to-fill values per empty field, from local data only (no LLM, so it's instant):
  the page's own options, your saved answers for this job, the answer bank, earlier similar answers.
- upload(): put chosen documents into an upload field; several files into a single-file field become one PDF.
"""
from __future__ import annotations

import re
import secrets as pysecrets
import string
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

from .. import secrets
from . import form_prefill
from .form_prefill import _label_for, _norm_q

PUNCT = "!#%*-_.?"
USUAL_CHIP = "🔑 My usual password"      # the value stays on the Mac (Keychain: preferred_password)
NEW_CHIP = "🔐 New strong password"


# ---------------------------------------------------------------- passwords

def password_rules(text: str) -> dict:
    """Read password rules from the page text. Unknown parts fall back to safe defaults."""
    t = re.sub(r"\s+", " ", text or "").lower()
    rules = {"min": 12, "max": 16, "upper": True, "lower": True, "digit": True, "punct": False, "no_space": True}

    def num(rx):
        m = re.search(rx, t)
        return int(m.group(1)) if m else None
    mn = num(r"(?:at least|minimum(?: of)?|min\.?|mindestens) (\d{1,2}) (?:characters|chars|zeichen)")
    mx = num(r"(?:not (?:be )?longer than|no more than|at most|maximum(?: of)?|max\.?|höchstens|maximal) (\d{1,2}) (?:characters|chars|zeichen)")
    rng = re.search(r"(\d{1,2}) ?(?:-|–|to|bis|and|und) ?(\d{1,2}) (?:characters|chars|zeichen)", t)
    if rng:
        mn, mx = mn or int(rng.group(1)), mx or int(rng.group(2))
    if mn:
        rules["min"] = mn
    if mx:
        rules["max"] = mx
    rules["max"] = max(rules["max"], rules["min"])
    if re.search(r"special|punctuation|symbol|sonderzeichen", t):
        rules["punct"] = True
    # "a number OR punctuation": a digit satisfies it; we still add one punctuation char unless it's banned
    if re.search(r"(?:no|not contain|ohne|keine)[^.]{0,30}(?:special|punctuation|symbol|sonderzeichen)", t):
        rules["punct"] = False
        rules["no_punct"] = True
    return rules


def make_password(rules: dict) -> str:
    """A random password that satisfies `rules` (length within min..max, aiming for 14)."""
    length = min(max(14, rules.get("min", 12)), rules.get("max", 16))
    pools = [string.ascii_uppercase, string.ascii_lowercase, string.digits]
    if not rules.get("no_punct"):
        pools.append(PUNCT)
    chars = [pysecrets.choice(p) for p in pools]
    allc = "".join(pools)
    chars += [pysecrets.choice(allc) for _ in range(length - len(chars))]
    pysecrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def fits(pw: str, rules: dict) -> bool:
    """Does `pw` satisfy the page's rules?"""
    if not (rules.get("min", 1) <= len(pw) <= rules.get("max", 128)):
        return False
    if rules.get("upper") and not re.search(r"[A-Z]", pw) or rules.get("lower") and not re.search(r"[a-z]", pw):
        return False
    if rules.get("digit") and not re.search(r"\d", pw) and not re.search(r"[^\w\s]", pw):
        return False
    if rules.get("punct") and not re.search(r"[^\w\s]", pw):
        return False
    if rules.get("no_punct") and re.search(r"[^\w]", pw):
        return False
    return " " not in pw and pw.isascii()


def usual_password() -> str | None:
    try:
        return secrets.get("preferred_password")
    except Exception:
        return None


def _host(page) -> str:
    """Account key for the site. Shared ATS hosts (SuccessFactors career5…) also carry the company id."""
    from urllib.parse import parse_qs
    u = urlparse(page.url)
    host = (u.hostname or "site").lower()
    company = (parse_qs(u.query).get("company") or [""])[0]
    return f"{host}/{company}" if company else host


SIGNIN_RX = re.compile(r"sign in|log ?in|anmelden|einloggen|already have an account|bereits registriert", re.I)
SIGNUP_RX = re.compile(r"create (an )?account|register|registrier|sign up|konto erstellen|retype|confirm|bestätig|wiederhol", re.I)


def is_signin(page) -> bool:
    """A login page (one password box, "Sign in"), not a sign-up: never invent or save a password there."""
    inputs = _pw_inputs(page)
    if len(inputs) != 1:
        return False
    labels = " ".join(_label_for(page, el) for el in inputs)
    if SIGNUP_RX.search(labels):
        return False
    try:
        body = page.inner_text("body")[:3000]
    except Exception:
        body = ""
    return bool(SIGNIN_RX.search(body)) and "login_ns=register" not in page.url


def _pw_inputs(page):
    return [el for el in page.query_selector_all("input[type=password]") if el.is_visible()]


def fill_passwords(page, choice: str | None = None) -> dict:
    """Fill the visible password fields (new + retype).

    Default (autofill, empty fields only): the password saved for this site, else your usual password
    (Keychain `preferred_password`) if it fits the page's rules, else a new one that fits.
    choice=USUAL_CHIP / NEW_CHIP (a tapped chip): overwrite all password fields with that one."""
    inputs = _pw_inputs(page) if choice else [el for el in _pw_inputs(page) if not el.input_value()]
    if not inputs:
        return {}
    key = f"ats_pw:{_host(page)}"
    if not choice and is_signin(page):   # login: the saved site password, else your usual one; nothing new
        try:
            known = secrets.get(key)
        except Exception:
            known = None
        pw = known or usual_password()
        if not pw:
            return {"password": "sign-in page: tap a password chip"}
        for el in inputs:
            el.fill(pw)
        return {"password": "signed-in details filled (" + ("saved for this site" if known else "your usual password") + ")"}
    try:
        body = page.inner_text("body")[:20000]
    except Exception:
        body = ""
    rules = password_rules(body)
    usual = usual_password()
    try:
        stored = None if choice else secrets.get(key)
    except Exception:
        stored = None
    note = None
    if stored:
        pw, how = stored, "reused the one saved for this site"
    elif choice == NEW_CHIP:
        pw, how = make_password(rules), "new strong password, saved in Keychain"
    elif usual and (choice == USUAL_CHIP or fits(usual, rules)):
        pw, how = usual, "your usual password"
        if not fits(usual, rules):
            note = (f"⚠️ your usual password may not meet this site's rules "
                    f"({rules['min']}–{rules['max']} characters)")
    else:
        pw = make_password(rules)
        how = "new strong password, saved in Keychain"
        if usual:
            note = (f"your usual password doesn't meet this site's rules ({rules['min']}–{rules['max']} characters), "
                    "so I made one that does")
    for el in inputs:
        try:
            el.fill(pw)
        except Exception:
            continue
    out = {"password": how}
    if note:
        out["password_note"] = note
    if not stored:
        try:
            secrets.put(key, pw)
        except Exception:
            out["password"] = how + " (couldn't save to Keychain)"
    return out


# ---------------------------------------------------------------- autofill the current page

def autofill(page, ctx: dict) -> dict:
    """Fill all known fields on the page now. Fast: no LLM calls. Never submits, never ticks consent."""
    rep = form_prefill.FillReport(url=page.url)
    out = fill_passwords(page)
    b = ctx.get("bank")
    person = ctx.get("person") or {}
    if b is not None and person:
        try:
            form_prefill._fill(page, b, person, ctx.get("cv") or "", ctx.get("letter"), rep, None,
                               ctx.get("role_answers"), ctx.get("extra_docs"), llm=False, uploads=False)
        except Exception as exc:
            out["stopped"] = str(exc).splitlines()[0][:160]
        if ctx.get("cv"):
            empty = [f for f in page.query_selector_all("input[type=file]") if not form_prefill.has_upload(f)]
            if empty:
                try:
                    form_prefill._attach(page, empty, ctx["cv"], ctx.get("letter"), ctx.get("extra_docs") or [], rep)
                except Exception:
                    pass
    # dropdowns/questions with exactly one clear match (e.g. country code "Germany (+49)", residence "Germany")
    picked = 0
    try:
        picked += fill_saved(page, ctx)
    except Exception:
        pass
    try:
        for f in form_prefill.missing_fields(page):
            if f.get("kind") == "choice":
                sug = suggestions(page, f, ctx)
                if len(sug) == 1 and apply_value(page, f["label"], sug[0]):
                    picked += 1
    except Exception:
        pass
    out["filled"] = len(rep.filled) + picked + (len(_pw_inputs(page)) if out.get("password") else 0)
    out["uploaded"] = rep.uploaded
    return out


# ---------------------------------------------------------------- suggestion chips



def _options_for(page, label: str) -> list[str]:
    """The choices a dropdown / radio group with this label offers (empty for text fields)."""
    want = _norm_q(label)
    groups: dict[str, list] = {}
    for r in page.query_selector_all("input[type=radio]"):
        groups.setdefault(r.get_attribute("name") or "", []).append(r)
    for radios in groups.values():
        q = _norm_q(page.evaluate(form_prefill.RADIO_QUESTION_JS, radios) or _label_for(page, radios[0]).split(" | ")[0])
        if q and (q == want or want in q):
            return [form_prefill._option_label(r) for r in radios]
    for el in page.query_selector_all("select"):
        if el.is_visible() and _norm_q(_label_for(page, el).split(" | ")[0].rstrip(" *")) in (want,):
            return [o for o in el.evaluate("e => Array.from(e.options).map(o => o.text.trim())") if o and not
                    re.match(r"^(-+|bitte|please|select|choose|wählen|auswählen)", o, re.I)]
    return []


def _rank(options: list[str], hints: list[str]) -> list[str]:
    """Options most like the known answers first; with a clear match, weak options are dropped (no noise chips)."""
    from rapidfuzz import fuzz
    if not hints:   # nothing known: the option the site recommends first
        return sorted(options, key=lambda o: not re.search(r"recommended|empfohlen", o, re.I))
    def score(o):
        if any(h.startswith("(+") and h in o for h in hints):   # country code like "(+49)"
            return 101
        return max(fuzz.token_set_ratio(_norm_q(o), _norm_q(h)) for h in hints)
    ranked = sorted(options, key=score, reverse=True)
    if ranked and score(ranked[0]) >= 90:
        return [o for o in ranked if score(o) >= 70] or ranked[:1]
    return ranked


def _first_of_next_month() -> date:
    d = date.today().replace(day=1)
    return (d + timedelta(days=32)).replace(day=1)


def _local_values(label: str, ctx: dict) -> list[str]:
    """Known answers for this label: saved for this job, regex field map, answer bank, similar past answers."""
    from rapidfuzz import fuzz
    out: list[str] = []
    q = _norm_q(label.rstrip(" *"))
    role = {_norm_q(k): v for k, v in (ctx.get("role_answers") or {}).items()}
    if q in role:
        out.append(role[q])
    b = ctx.get("bank")
    person = ctx.get("person") or {}
    if b is not None:
        for rx, v in form_prefill.field_values(b, person.get("first_name", ""), person.get("last_name", ""),
                                               person.get("email", ""), person.get("linkedin")):
            if rx.search(label):
                out.append(v)
                break
        best = sorted(((fuzz.token_set_ratio(q, _norm_q(k)), v) for k, v in (b.custom or {}).items()), reverse=True)
        out += [v for s, v in best[:2] if s >= 80]
        if re.search(r"salary|gehalt|compensation|vergütung", label, re.I):
            exp = b.salary.expected_eur_gross_year
            out += [f"{exp:,}".replace(",", "."), f"{exp + 5000:,}".replace(",", ".")]
        if re.search(r"start|eintritt|verfügbar|available|earliest", label, re.I):
            out += [date.today().strftime("%d.%m.%Y"), _first_of_next_month().strftime("%d.%m.%Y")]
        if re.search(r"notice|kündigungsfrist", label, re.I):
            out.append(b.notice_period)
        if re.search(r"visa|sponsor", label, re.I):
            out.append("Yes" if b.needs_visa_sponsorship else "No")
        if re.search(r"work permit|arbeitserlaubnis|authori[sz]ed to work|right to work", label, re.I):
            out.append(b.work_permit)
        if re.search(r"relocat|umzug", label, re.I):
            out.append("Yes" if b.willing_to_relocate else "No")
        if re.search(r"hours|stunden", label, re.I):
            out.append(str(b.weekly_hours))
        if re.search(r"country.{0,10}code|region code|vorwahl|dial", label, re.I):
            m = re.match(r"\s*\+(\d{1,3})", b.phone or "")
            if m:
                out.append(f"(+{m.group(1)})")
        elif re.search(r"country|land|residence|wohnsitz|nationality|staatsang", label, re.I):
            out.append(b.nationality if re.search(r"nationality|staatsang|citizen", label, re.I) and b.nationality
                       else "Germany")
    return [v for v in out if v]


def suggestions(page, field: dict, ctx: dict) -> list[str]:
    label = field.get("label") or ""
    if field.get("kind") == "password":   # chips only name the choice; the password itself never leaves the Mac
        return ([USUAL_CHIP] if usual_password() else []) + [NEW_CHIP]
    if field.get("kind") == "checkbox":   # single tick box, e.g. privacy consent: the user's tap is the consent
        return ["✅ I agree"] if form_prefill.CONSENT_RX.search(label) else ["Yes"]
    hints = _local_values(label, ctx)
    options = _options_for(page, label)
    if options:
        return _rank(options, hints)[:4]
    seen, out = set(), []
    for v in hints:
        if v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out[:4]


CONSENT_CHIP = "✅ I agree (consent)"
CONSENT_LINK_JS = r"""() => [...document.querySelectorAll('a[aria-label], button[aria-label], [role=button][aria-label]')]
  .filter(e => e.offsetParent && /required|pflicht/i.test(e.getAttribute('aria-label')) &&
               /consent|einwillig|datenschutz|privacy/i.test(e.getAttribute('aria-label') + ' ' + e.innerText))
  .map(e => (e.innerText || e.getAttribute('aria-label')).trim().replace(/\s+/g, ' ').slice(0, 100))"""


_CONSENTED: dict[int, set] = {}   # per open page: consent links you already accepted (the link stays on the page)


def consent_links(page) -> list[str]:
    """Required consent shown as a link/button that opens a dialog (SuccessFactors "Provide consent…")."""
    try:
        links = page.evaluate(CONSENT_LINK_JS)
    except Exception:
        return []
    done = _CONSENTED.get(id(page), set())
    return [t for t in links if t not in done]


ACCEPT_RX = re.compile(r"^\s*(proceed|accept|i accept|agree|i agree|zustimmen|akzeptieren|einverstanden|"
                       r"ich stimme zu|weiter|continue|ok|confirm|bestätigen)\b", re.I)
DIALOG = "[role=dialog], [role=alertdialog], dialog[open], .modal.show, .modal.in, .ui-dialog, [aria-modal=true]"


def accept_consent(page, label: str) -> bool:
    """Open a consent link/dialog and press its Proceed/Accept button. Only called after the user's tap."""
    if form_prefill.click_text(page, label) != "ok":
        return False
    page.wait_for_timeout(1200)
    for scope in (page.locator(DIALOG), page.locator("body")):
        btns = scope.get_by_role("button", name=ACCEPT_RX)
        for i in range(btns.count()):
            b = btns.nth(i)
            try:
                if b.is_visible() and not form_prefill.SUBMIT_BUTTON_RX.search(b.inner_text() or ""):
                    b.click()
                    page.wait_for_timeout(800)
                    _CONSENTED.setdefault(id(page), set()).update(t for t in page.evaluate(CONSENT_LINK_JS)
                                                                  if t[:40].lower() in label.lower() or label[:40].lower() in t.lower())
                    return True
            except Exception:
                continue
        if scope is not None and page.locator(DIALOG).count():
            break   # a dialog is open but has no accept button we trust: leave it to the user
    return False


# ---------------------------------------------------------------- step buttons (Next / Continue / Create account)

STEP_RX = re.compile(r"^\s*(next|continue|weiter|fortfahren|nächste|save (and|&) continue|speichern (und|&) weiter|"
                     r"create (an )?account|konto (erstellen|anlegen)|register|registrieren|sign in|log ?in|anmelden|"
                     r"einloggen|start application|bewerbung starten|los geht)", re.I)
FINAL_RX = re.compile(form_prefill.SUBMIT_BUTTON_RX.pattern + r"|^\s*apply\s*$|^\s*bewerben\s*$|finish|complete|abschließen|"
                      r"fertigstellen|review (and|&) submit|send\b|senden|übermitteln|einreichen", re.I)
CAPTCHA = "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], iframe[src*='turnstile'], iframe[title*='challenge' i]"


def has_captcha(page) -> bool:
    try:
        return page.locator(CAPTCHA).count() > 0
    except Exception:
        return False


def step_button(page):
    """The visible Next/Continue/Create-account button, never a final Submit/Apply/Send."""
    cands = page.locator("button, input[type=submit], input[type=button], a[role=button], [role=button]")
    best = None
    for i in range(min(cands.count(), 80)):
        b = cands.nth(i)
        try:
            if not b.is_visible() or not b.is_enabled():
                continue
            text = (b.inner_text() or b.get_attribute("value") or b.get_attribute("aria-label") or "").strip()
        except Exception:
            continue
        if text and STEP_RX.search(text) and not FINAL_RX.search(text):
            best = (b, text[:40])   # the last one on the page is usually the primary action
    return best


def advance(page) -> str | None:
    """Click the step button if the page is complete (nothing required empty, no CAPTCHA). Returns its text."""
    if has_captcha(page) or form_prefill.missing_fields(page) or consent_links(page):
        return None
    found = step_button(page)
    if not found:
        return None
    b, text = found
    if re.search(r"sign in|log ?in|anmelden|einloggen", text, re.I):
        # log in by itself only with the password saved for this site (one try) — a guessed password could lock you out
        try:
            if not secrets.get(f"ats_pw:{_host(page)}"):
                return None
        except Exception:
            return None
    try:
        b.click()
    except Exception:
        return None
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(1500)
    return text


VERIFY_RX = re.compile(r"verify your e-?mail|check your (e-?mail|inbox)|we('ve| have)? sent (you )?(an? )?(e-?mail|code|link)|"
                       r"verification (code|link|e-?mail)|activation (link|e-?mail)|activate your account|"
                       r"bestätigungs(link|code|-?e-?mail)|aktivierungs(link|e-?mail)|bestätigen sie ihre e-?mail", re.I)


def verification_needed(page) -> bool:
    try:
        return bool(VERIFY_RX.search(page.inner_text("body")[:6000]))
    except Exception:
        return False


def form_signature(page) -> str:
    """Changes when the visible form changes (new step), also on one-URL multi-step apps (Workday)."""
    try:
        sig = page.evaluate("""() => [...document.querySelectorAll('input, select, textarea, button')]
            .filter(e => e.offsetParent).slice(0, 60).map(e => (e.name || e.id || e.type || '') + ':' + (e.innerText || '').slice(0, 20)).join(',')""")
    except Exception:
        sig = ""
    return page.url.split("#")[0] + "|" + str(hash(sig))


# ---------------------------------------------------------------- remember what the user chose

def remember(label: str, value: str, kind: str, ctx: dict) -> None:
    """A tapped/typed answer is used next time without asking: short facts and choices go to the answer bank,
    long job-specific texts to this application's own answers. Passwords and consent are never stored."""
    label, value = (label or "").strip(), (value or "").strip()
    if not label or not value or kind in ("password", "consent", "checkbox") or value in (USUAL_CHIP, NEW_CHIP, CONSENT_CHIP, "✅ I agree"):
        return
    try:
        from ..assistant import is_free_text
        job_specific = kind != "choice" and is_free_text(label)   # "Why us?" answers belong to this job only
        if not job_specific and (kind == "choice" or (len(value) <= 80 and "\n" not in value)):
            from .answers import save_custom_answer
            save_custom_answer(label.rstrip(" *:"), value)
            b = ctx.get("bank")
            if b is not None:
                b.custom[label.rstrip(" *:")] = value
        elif ctx.get("app_id"):
            from ..assistant import save_form_answer
            save_form_answer(ctx["app_id"], label, value)
            ctx.setdefault("role_answers", {})
            ctx["role_answers"] = {**(ctx.get("role_answers") or {}), label: value}
    except Exception:
        pass


def fill_saved(page, ctx: dict) -> int:
    """Empty required fields whose question you answered before (same wording, ≥90 % similar): fill them."""
    from rapidfuzz import fuzz
    b = ctx.get("bank")
    saved = dict(b.custom) if b is not None else {}
    saved.update(ctx.get("role_answers") or {})
    if not saved:
        return 0
    n = 0
    for f in form_prefill.missing_fields(page):
        if f.get("kind") not in ("text", "choice"):
            continue
        q = _norm_q(f["label"].rstrip(" *:"))
        best = max(((fuzz.ratio(q, _norm_q(k.rstrip(" *:"))), v) for k, v in saved.items()), default=(0, None))
        if best[0] >= 90 and apply_value(page, f["label"], best[1]):
            n += 1
    return n


def missing_with_suggestions(page, ctx: dict) -> list[dict]:
    fields = form_prefill.missing_fields(page)
    fields += [{"label": t, "value": "", "required": True, "kind": "consent", "suggestions": [CONSENT_CHIP]}
               for t in consent_links(page)]
    for f in fields:
        if f.get("kind") == "consent":
            continue
        try:
            f["suggestions"] = suggestions(page, f, ctx)
        except Exception:
            f["suggestions"] = []
    return fields


def apply_value(page, label: str, value: str) -> bool:
    if value in (USUAL_CHIP, NEW_CHIP):
        return bool(fill_passwords(page, value))
    if value == CONSENT_CHIP:   # the user's tap is the consent: open the site's dialog and accept it
        return accept_consent(page, label)
    if value == "✅ I agree":
        value = "yes"
    return form_prefill.fill_by_label(page, label, value)


# ---------------------------------------------------------------- uploads

FILES_JS = r"""() => [...document.querySelectorAll('input[type=file]')].map((e, i) => ({i,
  multiple: e.multiple, files: [...(e.files || [])].map(f => f.name)}))"""


def documents(ctx: dict) -> list[dict]:
    """Documents the user can attach with one tap: tailored CV, cover letter, then the documents library."""
    out = []
    if ctx.get("cv") and Path(ctx["cv"]).exists():
        out.append({"id": "cv", "label": "📄 CV (tailored)", "path": ctx["cv"]})
    if ctx.get("letter") and Path(ctx["letter"]).exists():
        out.append({"id": "letter", "label": "✉️ Cover letter", "path": ctx["letter"]})
    try:
        from ..documents import TYPES, all_docs
        for d in all_docs():
            out.append({"id": d.id, "label": f"{TYPES.get(d.type, '📎').split(' ')[0]} {d.label}", "path": str(d.path)})
    except Exception:
        pass
    return out


def upload_fields(page) -> list[dict]:
    els = page.query_selector_all("input[type=file]")
    info = page.evaluate(FILES_JS)
    for f, el in zip(info, els):
        f["label"] = (_label_for(page, el).split(" | ")[0] or "Upload").strip()[:60]
    return info


def upload(page, ctx: dict, doc_ids: list[str], field: int | None = None) -> dict:
    docs = {d["id"]: d["path"] for d in documents(ctx)}
    paths = [docs[i] for i in doc_ids if i in docs]
    if not paths:
        return {"error": "no such document"}
    els = page.query_selector_all("input[type=file]")
    if not els:
        return {"error": "this page has no upload field"}
    if field is None:   # first empty field, else the first field
        field = next((i for i, el in enumerate(els) if not el.evaluate("e => e.files && e.files.length > 0")), 0)
    el = els[int(field)]
    if len(paths) > 1 and el.get_attribute("multiple") is None:
        from ..documents import combine
        base = Path(ctx.get("cv") or paths[0])
        out = base.with_name(base.name.replace("_CV_", "_Bewerbungsunterlagen_") if "_CV_" in base.name
                             else "Bewerbungsunterlagen.pdf")
        combine(paths, out)
        paths = [str(out)]
    el.set_input_files(paths)
    return {"ok": True, "uploaded": [Path(p).name for p in paths]}
