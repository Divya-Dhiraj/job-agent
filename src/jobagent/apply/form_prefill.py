"""Playwright pre-fill for Greenhouse / Lever / Ashby / Personio / Recruitee / SmartRecruiters forms.

prefill(): open the form, fill known fields from the answer bank, upload PDFs, screenshot. Never submits.
submit():  same fill, then tick the consent boxes listed in the Telegram prompt and click submit,
           only after the user tapped "Submit" on Telegram. Saves a confirmation screenshot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..profile_schema import AnswerBank
from .answers import answer_question

FORM_URL = [
    (re.compile(r"jobs\.(eu\.)?lever\.co/[^/]+/[\w-]+/?$"), lambda u: u.rstrip("/") + "/apply"),
    (re.compile(r"jobs\.ashbyhq\.com/[^/]+/[\w-]+/?$"), lambda u: u.rstrip("/") + "/application"),
]
# 📸 an upload box for your application photo (never "Ausbildung"/"Bildung": whole words only)
PHOTO_RX = re.compile(r"\b(photo|foto|bewerbungsfoto|lichtbild|profilbild|passbild|portrait|portr[aä]t|headshot|picture|"
                      r"bild|profile (image|picture|photo))\b", re.I)


def is_photo_field(label: str, accept: str = "") -> bool:
    """A photo field: its own label asks for a photo and not a CV/letter, or it only accepts images."""
    acc = (accept or "").lower()
    only_images = bool(re.search(r"image|jpe?g|png|heic|webp|gif", acc)) and not re.search(r"pdf|doc|txt|rtf|odt", acc)
    label = label or ""
    return only_images or bool(PHOTO_RX.search(label) and not CV_RX.search(label) and not LETTER_RX.search(label))


CV_RX = re.compile(r"resume|résumé|\bcv\b|lebenslauf|curriculum", re.I)
LETTER_RX = re.compile(r"cover|anschreiben|motivation|letter|begleitschreiben", re.I)
EXTRA_RX = re.compile(r"additional|weitere|sonstig|anlage|attachment|anhang|certificate|zeugnis|zertifikat|reference|referenz|"
                      r"document|dokument|unterlagen|transcript|portfolio|other|optional|nachweis", re.I)
CONSENT_RX = re.compile(r"privacy|datenschutz|consent|einwillig|agree|zustimm|terms|gdpr|dsgvo", re.I)
SUBMIT_RX = re.compile(r"submit|apply|send|bewerb|absenden|senden", re.I)
SUBMIT_BUTTON_RX = re.compile(r"submit|apply now|send application|bewerbung (absenden|senden)|jetzt bewerben|absenden|abschicken", re.I)
STEP_TIMEOUT_MS = 6000   # per click / fill / select (Playwright's default 30 s made forms look stuck)
SUCCESS_RX = re.compile(r"thank|danke|received|erhalten|success|erfolgreich|submitted|eingegangen", re.I)


@dataclass
class FillReport:
    url: str
    filled: dict[str, str] = field(default_factory=dict)
    uploaded: list[str] = field(default_factory=list)
    unknown_required: list[str] = field(default_factory=list)
    consents: list[str] = field(default_factory=list)
    screenshot: str | None = None
    not_attached: list[str] = field(default_factory=list)
    fields: list[dict] = field(default_factory=list)      # every visible field as filled: label, value, required, kind
    submitted: bool = False
    confirmation: str | None = None
    blocked: str | None = None
    form_errors: list[str] = field(default_factory=list)


def form_url(url: str) -> str:
    for rx, fn in FORM_URL:
        if rx.search(url):
            return fn(url)
    return url


def field_values(b: AnswerBank, first: str, last: str, email: str, linkedin: str | None) -> list[tuple[re.Pattern, str]]:
    links = {k.lower(): v for k, v in b.links.items()}
    pairs = [
        (r"first.?name|vorname|given", first), (r"last.?name|nachname|surname|family", last),
        (r"^name$|full.?name|ihr name|your name", f"{first} {last}"),
        (r"e-?mail", email), (r"phone|telefon|mobile|handy", b.phone),
        (r"residence|country and city|city|stadt|\bort\b|location|wohnort|where.*based", f"{b.city}, Germany"),
        (r"postal|zip|plz|postleitzahl", b.postal_code or ""),
        (r"street|straße|strasse|adresse|address", b.street_address or ""),
        (r"linkedin", linkedin or links.get("linkedin", "")), (r"github", links.get("github", "")),
        (r"website|portfolio|homepage", links.get("website", links.get("portfolio", ""))),
        (r"salary|gehalt|compensation|vergütung", str(b.salary.expected_eur_gross_year)),
        (r"start date|starting date|earliest|eintritt|verfügbar|available from|when can you start", b.earliest_start),
        (r"notice|kündigungsfrist", b.notice_period),
        (r"hear|erfahren|source|quelle|aufmerksam", b.how_did_you_hear_default),
    ]
    return [(re.compile(p, re.I), v) for p, v in pairs if v]


LABEL_JS = r"""e => {
    const txt = x => (x && x.innerText) ? x.innerText.trim().replace(/\s+/g, ' ').slice(0, 200) : '';
    const byFor = e.id ? document.querySelector(`label[for="${CSS.escape(e.id)}"]`) : null;
    const lb = e.getAttribute('aria-labelledby');
    const byAria = lb ? lb.split(' ').map(i => document.getElementById(i)).filter(Boolean).map(txt).join(' ') : '';
    // the question text shown above the field (custom widgets rarely link it with for=)
    // the label/legend closest ABOVE the field (custom widgets rarely link it with for=)
    let question = '';
    let node = e.parentElement;
    for (let i = 0; i < 6 && node && !question; i++, node = node.parentElement) {
        const before = [...node.querySelectorAll('label, legend')].filter(c => !c.contains(e) && txt(c) &&
            (c.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
        if (before.length) question = txt(before[before.length - 1]);
    }
    const fs = e.closest('fieldset');
    const legend = fs ? txt(fs.querySelector('legend')) : '';
    const own = e.closest('label');
    const tickable = ['checkbox', 'radio'].includes((e.type || '').toLowerCase());
    const parts = tickable  // a checkbox/radio is described by its own label ("I agree to …"), not the text above it
        ? [own ? txt(own) : '', txt(byFor), byAria, legend, question]
        : [txt(byFor), byAria, legend, question, own ? txt(own) : ''];
    return [...parts, e.getAttribute('aria-label') || '', e.getAttribute('placeholder') || '',
            e.getAttribute('name') || ''].filter(Boolean).join(' | ');
}"""


def _label_for(page, el) -> str:
    return el.evaluate(LABEL_JS)


OPTION_LABEL_JS = r"""e => {
  const l = e.closest('label') || (e.id && document.querySelector(`label[for="${CSS.escape(e.id)}"]`));
  if (l) return l.innerText.trim();
  // SuccessFactors & co: <span><input></span><label>text</label> side by side, or only an aria-label
  let n = e; for (let i = 0; i < 3 && n; i++, n = n.parentElement) {
    const sib = n.nextElementSibling; if (sib && sib.tagName === 'LABEL' && sib.innerText.trim()) return sib.innerText.trim();
  }
  return (e.getAttribute('aria-label') || e.value || '').replace(/\s+/g, ' ').trim();
}"""


def _option_label(el) -> str:
    return el.evaluate(OPTION_LABEL_JS)


def _norm_q(q: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", " ", q.lower()).strip()


READ_FIELDS_BODY = r"""
    const out = [], radios = {};
    for (const e of document.querySelectorAll('input, textarea, select')) {
        const t = (e.type || '').toLowerCase();
        if (['hidden', 'submit', 'button', 'reset', 'image'].includes(t)) continue;
        const r = e.getBoundingClientRect();
        if (t !== 'file' && (r.width === 0 || r.height === 0)) continue;
        const label = (labelOf(e) || '').split(' | ')[0].replace(/\s*\*$/, '').slice(0, 120);
        const required = e.required || e.getAttribute('aria-required') === 'true' || /\*\s*$/.test(labelOf(e).split(' | ')[0]);
        if (t === 'radio') {
            const g = radios[e.name] || (radios[e.name] = {label: '', value: '', required: false, kind: 'choice', name: e.name});
            g.required = g.required || required;
            if (e.checked) { const l = e.closest('label') || document.querySelector(`label[for="${e.id}"]`); g.value = l ? l.innerText.trim() : e.value; }
            continue;
        }
        let value = '';
        if (t === 'checkbox') value = e.checked ? 'ticked' : '';
        else if (t === 'file') value = [...(e.files || [])].map(f => f.name).join(', ');
        else if (t === 'password') value = e.value ? '••••••••' : '';   // passwords never leave the Mac
        else if (e.tagName === 'SELECT') {   // "Please select" / "-- Bitte wählen --" placeholders count as empty
            const o = e.options[e.selectedIndex];
            value = e.selectedIndex > 0 ? o.text : (o && o.value && !/^\s*(-+|please|select|choose|bitte|wählen|auswählen)/i.test(o.text) ? o.text : '');
        }
        else value = e.value || '';
        out.push({label, value, required, kind: t === 'file' ? 'file' : t === 'checkbox' ? 'checkbox' : t === 'password' ? 'password' : e.tagName === 'SELECT' ? 'choice' : 'text'});
    }
    return [out, Object.values(radios)];
"""


def read_fields(page, radio_questions: dict[str, str] | None = None) -> list[dict]:
    # label helper embedded as source (no eval/new Function: some sites' security policy forbids it)
    fields, groups = page.evaluate("() => { const labelOf = " + LABEL_JS + ";" + READ_FIELDS_BODY + "}")
    for g in groups:
        g["label"] = (radio_questions or {}).get(g.pop("name", ""), g.get("label") or "Choice")
        fields.append(g)
    return [f for f in fields if f["label"] or f["value"]]


# "already has something": a real option chosen in a dropdown (not the "Please select" placeholder) …
SELECT_CHOSEN_JS = r"""e => { const o = e.options[e.selectedIndex];
    return !!o && e.selectedIndex >= 0 && !!o.value && !/^\s*(-+|please|select|choose|bitte|wählen|auswählen)/i.test(o.text || ''); }"""
# … or an upload box that already holds / shows a file (sites often keep the uploaded CV outside the <input>)
HAS_UPLOAD_JS = r"""e => { if (e.files && e.files.length) return true;
    // this field's own box: climb while the parent holds no other upload field (max 5 levels)
    let z = e; for (let i = 0; i < 5 && z.parentElement && z.parentElement !== document.body; i++) {
      const up = z.parentElement;
      if (up.getBoundingClientRect().height > 260 || [...up.querySelectorAll('input[type=file]')].some(x => x !== e)) break; z = up; }
    const t = (z.innerText || '');
    return /\w\.(pdf|docx?|odt|rtf)\b/i.test(t) || /hochgeladen|uploaded|upload complete|datei entfernen|remove file|ersetzen|replace file/i.test(t); }"""


def has_upload(f) -> bool:
    try:
        return bool(f.evaluate(HAS_UPLOAD_JS))
    except Exception:
        return False


def _attach(page, inputs, cv: str, letter: str | None, extra_docs: list[str], rep: FillReport) -> None:
    """Put each file in the right upload field.

    CV → the CV/resume field (else the first field); cover letter → its own field, otherwise it joins the
    additional documents; certificates/references → the "additional documents" field. A field that takes only
    one file gets a single combined PDF. Anything without a suitable field is reported, never silently dropped."""
    kinds = []
    from ..documents import photo
    pic = photo()
    for f in inputs:
        if has_upload(f):        # never replace a file you (or the site's profile) already put there
            continue
        label = _label_for(page, f)
        if is_photo_field(label.split(" | ")[0], f.get_attribute("accept") or ""):
            if pic:              # 📸 the photo goes only here — never a CV in a photo box, never the photo in a PDF
                f.set_input_files(str(pic))
                rep.uploaded.append(f"Photo → {label.split(' | ')[0][:40] or 'photo'}")
            continue
        own = label.split(" | ")[0]
        kind = ("letter" if LETTER_RX.search(own) else "cv" if CV_RX.search(own) else
                "extra" if EXTRA_RX.search(own) else "letter" if LETTER_RX.search(label) else
                "cv" if CV_RX.search(label) else "extra" if EXTRA_RX.search(label) else "unknown")
        kinds.append([f, kind, own[:40] or "upload"])
    generic = {id(f) for f, k, _ in kinds if k == "unknown"}   # "Upload", "Documents", "Bewerbungsunterlagen"…
    if not any(k == "cv" for _, k, _ in kinds):
        # no field meant for the CV: the first general/documents field gets the CV first, then everything else
        host = next((item for item in kinds if item[1] == "unknown"), None) or \
            next((item for item in kinds if item[1] == "extra"), None)
        if host:
            host[1] = "cv"
            generic.add(id(host[0]))
    for item in kinds:
        if item[1] == "unknown":
            item[1] = "extra"
    has_letter_field = any(k == "letter" for _, k, _ in kinds)
    extras = ([letter] if letter and not has_letter_field else []) + [d for d in extra_docs if d]
    placed_extras = False
    has_extra_field = any(k == "extra" for _, k, _ in kinds)
    for f, kind, label in kinds:
        if kind == "cv" and extras and not has_extra_field and (f.get_attribute("multiple") is not None or id(f) in generic):
            # no separate field for the other documents: put everything here, wherever the field allows it
            if f.get_attribute("multiple") is not None:
                f.set_input_files([cv] + extras)
                rep.uploaded.append(f"CV + {len(extras)} document(s) → {label}")
            else:
                from ..documents import combine
                out = Path(cv).with_name(Path(cv).name.replace("_CV_", "_Bewerbungsunterlagen_") if "_CV_" in Path(cv).name
                                         else "Bewerbungsunterlagen.pdf")
                combine([cv] + extras, out)
                f.set_input_files(str(out))
                rep.uploaded.append(f"CV + {len(extras)} document(s) in one PDF ({out.name}) → {label}")
            placed_extras = True
        elif kind == "cv":
            f.set_input_files(cv)
            rep.uploaded.append(f"CV → {label}")
        elif kind == "letter" and letter:
            f.set_input_files(letter)
            rep.uploaded.append(f"Cover letter → {label}")
        elif kind == "extra" and extras and not placed_extras:
            if f.get_attribute("multiple") is not None:
                f.set_input_files(extras)
                rep.uploaded.append(f"{len(extras)} document(s) → {label}")
            else:
                from ..documents import combine
                out = Path(cv).with_name(Path(cv).name.replace("_CV_", "_Documents_") if "_CV_" in Path(cv).name
                                         else "Documents.pdf")
                combine(extras, out)
                f.set_input_files(str(out))   # (this line was missing: the combined PDF was made but never attached)
                rep.uploaded.append(f"{len(extras)} document(s) combined into {out.name} → {label}")
            placed_extras = True
    if extras and not placed_extras:
        rep.not_attached = [Path(x).name for x in extras]


def _fill(page, b: AnswerBank, person: dict, cv: str, letter: str | None, rep: FillReport, job_id: int | None,
          role_answers: dict[str, str] | None = None, extra_docs: list[str] | None = None,
          llm: bool = True, uploads: bool = True):
    """llm=False: never ask the LLM for unknown answers (fast live autofill); uploads=False: leave file fields."""
    values = field_values(b, person["first_name"], person["last_name"], person["email"], person.get("linkedin"))
    role = {_norm_q(k): v for k, v in (role_answers or {}).items()}
    for el in page.query_selector_all("input:not([type=hidden]):not([type=file]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=password]), textarea, select"):
        if not el.is_visible():
            continue
        label = _label_for(page, el)
        first_line = label.split(" | ")[0]
        from ..phonefill import is_trap
        if is_trap(label):                         # bot trap: a person leaves it empty
            continue
        is_sel = el.evaluate("e => e.tagName") == "SELECT"
        current = el.evaluate(SELECT_CHOSEN_JS) if is_sel else el.input_value().strip()
        if current:              # never overwrite what's already there (typed by you or pre-filled by the site)
            continue
        # match the field's own label first (exact patterns like ^name$ need the bare label text)
        segments = [seg.strip() for seg in label.split(" | ") if seg.strip()]
        value = role.get(_norm_q(first_line.rstrip(" *"))) or role.get(_norm_q(first_line))
        if value is None:  # only the field's own label decides (a neighbouring label must never leak in)
            value = next((v for rx, v in values if rx.search(first_line.rstrip(" *"))), None)
        is_select = el.evaluate("e => e.tagName") == "SELECT"
        is_date = el.evaluate("e => e.type === 'date'") or re.search(r"pick date|dd\.|mm/|date", label, re.I)
        if value is not None and is_date and not re.match(r"\d{4}-\d{2}-\d{2}|\d{2}[./]\d{2}[./]\d{4}", value):
            from datetime import date
            # 'immediately' etc. -> today's date; the form wants a real date
            value = date.today().isoformat() if el.evaluate("e => e.type === 'date'") else date.today().strftime("%d/%m/%Y")
        required = el.evaluate("e => e.required || e.getAttribute('aria-required') === 'true'")
        if value is None and required and llm:
            options = el.evaluate("e => Array.from(e.options || []).map(o => o.text)") if is_select else None
            value = answer_question(first_line, options, job_id)
        if value is None:
            if required:
                rep.unknown_required.append(first_line[:150])
            continue
        try:
            if is_select:
                el.select_option(label=value)
            else:
                try:
                    el.fill(value)
                except Exception:
                    pass
                if el.evaluate("e => e.getAttribute('role') === 'combobox' || !!e.getAttribute('aria-autocomplete')"):
                    page.wait_for_timeout(1500)       # autocomplete: choose the first suggestion
                    el.press("ArrowDown"); el.press("Enter")
                if is_date:
                    _pick_date(page, el, value)        # calendar widgets reset typed text on blur
                elif not el.input_value():             # other custom widgets ignore fill(): type like a person
                    el.click()
                    page.keyboard.type(value, delay=40)
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(500)
                if not el.input_value():
                    raise ValueError("value did not stick")
            rep.filled[first_line[:60]] = value if len(value) < 60 else value[:57] + "..."
        except Exception:
            if required:
                rep.unknown_required.append(first_line[:150])
    def _is_autofill(f) -> bool:  # "Autofill from resume" boxes re-parse the CV and may overwrite fields
        around = f.evaluate("e => { let n = e; for (let i = 0; i < 4 && n.parentElement; i++) n = n.parentElement; return n.innerText.slice(0, 300); }")
        return bool(re.search(r"autofill|auto-fill|parse your resume", around + _label_for(page, f), re.I))
    if uploads:
        _attach(page, [f for f in page.query_selector_all("input[type=file]") if not _is_autofill(f)], cv, letter,
                extra_docs or [], rep)
    if rep.uploaded:
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(2500)  # let the ATS finish processing uploads before the screenshot
    _radios(page, values, rep, job_id, role, llm)
    for cb in page.query_selector_all("input[type=checkbox]"):
        label = _label_for(page, cb)
        if CONSENT_RX.search(label):
            rep.consents.append(_option_label(cb)[:150] or label.split(" | ")[0][:150])


def _pick_date(page, el, value: str) -> None:
    """Open the calendar and click the day (current month only); verify it survives a blur."""
    from datetime import date, datetime
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})|(\d{2})[./](\d{2})[./](\d{4})", value)
    target = (date(int(m[1]), int(m[2]), int(m[3])) if m[1] else date(int(m[6]), int(m[5]), int(m[4]))) if m else date.today()
    if el.input_value():
        page.mouse.click(5, 5)                 # blur: does the typed date survive?
        page.wait_for_timeout(300)
        if el.input_value():
            return
    if (target.year, target.month) != (date.today().year, date.today().month):
        raise ValueError("date is not in the current month; pick it yourself")
    el.click()
    page.wait_for_timeout(600)
    day = page.get_by_text(str(target.day), exact=True)
    for i in range(day.count()):
        cand = day.nth(i)
        if cand.is_visible() and not cand.evaluate("e => !!e.closest('label, p, h1, h2, h3')"):
            cand.click()
            break
    page.wait_for_timeout(400)
    page.mouse.click(5, 5)
    page.wait_for_timeout(300)


RADIO_QUESTION_JS = r"""els => {
    // a radiogroup that names its question (aria-labelledby) wins
    const rg = els[0].closest('[role=radiogroup][aria-labelledby], fieldset[aria-labelledby]');
    if (rg) { const t = rg.getAttribute('aria-labelledby').split(' ').map(i => document.getElementById(i))
        .filter(Boolean).map(x => x.innerText.trim()).join(' ').replace(/\s*\*\s*$/, '').replace(/\s+/g, ' ');
      if (t) return t.slice(0, 200); }
    // smallest container holding every option of the group, then the closest text before it that isn't an option
    let box = els[0].parentElement;
    while (box && !els.every(r => box.contains(r))) box = box.parentElement;
    for (let n = box; n && n !== document.body; n = n.parentElement) {
        const before = [...n.querySelectorAll('legend, label, p, span, div, h3, h4')].filter(x =>
            !x.querySelector('input') && (x.innerText || '').trim().length > 8 &&
            (x.compareDocumentPosition(els[0]) & Node.DOCUMENT_POSITION_FOLLOWING));
        if (before.length) return before[before.length - 1].innerText.trim().replace(/\s+/g, ' ').slice(0, 200);
    }
    return '';
}"""


def _radios(page, values, rep: FillReport, job_id: int | None, role: dict[str, str] | None = None,
            llm: bool = True) -> None:
    """Radio groups (Yes/No questions): your saved answer for this job, else the answer bank, else ask."""
    groups: dict[str, list] = {}
    rep._radio_q = {}
    for r in page.query_selector_all("input[type=radio]"):
        groups.setdefault(r.get_attribute("name") or str(len(groups)), []).append(r)
    for name, radios in groups.items():
        if any(r.is_checked() for r in radios):
            rep._radio_q = getattr(rep, "_radio_q", {})
            rep._radio_q[name] = (page.evaluate(RADIO_QUESTION_JS, radios) or "")[:120]
            continue
        options = [_option_label(r) for r in radios]
        question = page.evaluate(RADIO_QUESTION_JS, radios) or _label_for(page, radios[0]).split(" | ")[0]
        rep._radio_q[name] = question[:120]
        saved = (role or {}).get(_norm_q(question))
        if saved and any(o.strip().lower() == saved.strip().lower() for o in options):
            answer = saved
        elif any(o.lower().startswith(("yes", "ja")) for o in options) and re.search(r"relocat|umzug|umziehen|move", question, re.I):
            from .answers import bank
            b = bank()
            answer = next((o for o in options if o.lower().startswith(("yes", "ja"))), None) if b and b.willing_to_relocate else \
                     next((o for o in options if o.lower().startswith(("no", "nein"))), None)
        elif llm:
            answer = answer_question(question, options, job_id)
        else:
            answer = None
        choice = next((r for r, o in zip(radios, options) if answer and o.strip().lower() == answer.strip().lower()), None)
        if choice is None:
            rep.unknown_required.append(question[:150])
            continue
        try:
            choice.check(force=True)
        except Exception:
            page.get_by_text(_option_label(choice), exact=True).first.click()
        rep.filled[question[:60]] = _option_label(choice)


PHONE_VIEWPORT = {"width": 412, "height": 860}


def _open(url: str, headless: bool = True, phone: bool = False):
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    if phone:  # driven from the phone page: no window on the Mac, phone-sized so the form shows its mobile layout
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(locale="en-US", viewport=PHONE_VIEWPORT, device_scale_factor=2)
    else:
        # visible windows (Open on Mac) fill the screen, so they're readable on the Mac and via screen sharing
        browser = pw.chromium.launch(headless=headless, args=[] if headless else ["--start-maximized"])
        page = browser.new_page(locale="en-US", **({"viewport": {"width": 1280, "height": 1800}} if headless
                                                     else {"no_viewport": True}))
    page.set_default_timeout(STEP_TIMEOUT_MS)   # one stubborn field must never freeze the whole fill
    page.goto(form_url(url), wait_until="domcontentloaded", timeout=45000)
    try:  # some sites keep a connection open forever and never become "idle"
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    for txt in ("Apply", "Apply now", "Jetzt bewerben", "Bewerben", "I'm interested"):
        if not page.query_selector("input[type=file]"):
            btn = page.get_by_role("button", name=re.compile(rf"^{txt}", re.I)).first
            link = page.get_by_role("link", name=re.compile(rf"^{txt}", re.I)).first
            for cand in (btn, link):
                try:
                    if cand.count() and cand.is_visible():
                        cand.click(timeout=5000)
                        page.wait_for_load_state("networkidle", timeout=20000)
                        break
                except Exception:
                    continue
    return pw, browser, page


def prefill(url: str, b: AnswerBank, person: dict, cv: str, letter: str | None, shot: Path,
            job_id: int | None = None, role_answers: dict | None = None, extra_docs: list[str] | None = None) -> FillReport:
    rep = FillReport(url=form_url(url))
    pw, browser, page = _open(url)
    try:
        _fill(page, b, person, cv, letter, rep, job_id, role_answers, extra_docs)
        try:
            rep.fields = read_fields(page, getattr(rep, "_radio_q", {}))
        except Exception:
            rep.fields = []
        page.screenshot(path=str(shot), full_page=True)
        rep.screenshot = str(shot)
    finally:
        browser.close(); pw.stop()
    return rep


def submit(url: str, b: AnswerBank, person: dict, cv: str, letter: str | None, proof: Path,
           job_id: int | None = None, role_answers: dict | None = None, extra_docs: list[str] | None = None) -> FillReport:
    rep = FillReport(url=form_url(url))
    pw, browser, page = _open(url)
    try:
        _fill(page, b, person, cv, letter, rep, job_id, role_answers, extra_docs)
        if rep.unknown_required:
            raise RuntimeError(f"required fields still unanswered: {rep.unknown_required}")
        for cb in page.query_selector_all("input[type=checkbox]"):
            if CONSENT_RX.search(_label_for(page, cb)) and not cb.is_checked():
                cb.check()
        # the real submit button is the one labelled Submit/Apply/Send — not e.g. an "Upload file" button
        candidates = page.get_by_role("button", name=SUBMIT_BUTTON_RX)
        button = None
        for i in range(candidates.count() - 1, -1, -1):
            cand = candidates.nth(i)
            if cand.is_visible() and not re.search(r"upload|autofill|hochladen", cand.inner_text(), re.I):
                button = cand
                break
        if button is None:
            raise RuntimeError("couldn't find the form's Submit button")
        rep.confirmation = f"clicked: {button.inner_text().strip()[:40]}"
        button.click(timeout=10000)
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        page.wait_for_timeout(3000)
        page.screenshot(path=str(proof), full_page=True)
        rep.screenshot = str(proof)
        if page.locator("iframe[src*='recaptcha'], iframe[src*='hcaptcha'], iframe[src*='turnstile'], iframe[title*='challenge' i]").count():
            rep.blocked = "The form shows a CAPTCHA — please finish it yourself (🖥 Open form on Mac)."
        errors = page.locator("[aria-invalid='true'], [class*='error' i]:visible").all_inner_texts()
        rep.form_errors = [e.strip()[:120] for e in errors if e.strip()][:5]
        body = page.inner_text("body")[:3000]
        rep.submitted = bool(SUCCESS_RX.search(body))
        rep.confirmation = body[:300]
    finally:
        browser.close(); pw.stop()
    return rep


def activate_browser(pw) -> None:
    """Make the Playwright browser the front app on the Mac (so it's what you see, also via screen sharing)."""
    import subprocess
    from ..osutil import IS_MAC
    if not IS_MAC:
        return                     # Windows / Linux bring a new browser window to the front by themselves
    try:
        exe = Path(pw.chromium.executable_path)
        bundle = next((p for p in exe.parents if p.suffix == ".app"), None)
        if bundle:
            subprocess.run(["open", "-a", str(bundle)], capture_output=True, timeout=10)
    except Exception:
        pass


def open_for_user(url: str, b: AnswerBank, person: dict, cv: str, letter: str | None,
                  role_answers: dict | None = None, extra_docs: list[str] | None = None, on_ready=None,
                  phone: bool = False) -> None:
    """Open the form pre-filled and leave it for the user (a visible window on the Mac, or a phone-sized
    session driven from the app's live page). Never submits."""
    rep = FillReport(url=form_url(url))
    pw, browser, page = _open(url, headless=False, phone=phone)
    try:
        try:
            _fill(page, b, person, cv, letter, rep, None, role_answers, extra_docs)
        except Exception as exc:  # stuck somewhere: keep the window, tell the user, let them take over
            rep.blocked = f"stopped while filling: {str(exc).splitlines()[0][:160]}"
        try:
            page.evaluate("window.scrollTo(0, 0)")
        except Exception:
            pass
        if not phone:
            page.bring_to_front()
            activate_browser(pw)
        if on_ready:
            on_ready(page, rep)   # e.g. the Telegram live loop; returns when the window is closed
        else:
            page.wait_for_event("close", timeout=0)   # stays open until the user closes the tab/window
    except Exception:
        pass
    finally:
        try:
            browser.close()
        finally:
            pw.stop()


# ---------------------------------------------------------------- live window: fill / click on the user's request

GROUPS_JS = r"""() => {
  const star = el => !!el && (/required/i.test(String(el.className || '')) || /\*\s*$/.test(el.innerText || '') ||
      /\*/.test(getComputedStyle(el, '::after').content) || /\*/.test(getComputedStyle(el, '::before').content) ||
      !!el.querySelector('[class*=required i], abbr[title*=required i]'));
  const groups = new Map();
  for (const e of document.querySelectorAll('input[type=radio], input[type=checkbox]')) {
    const box = e.closest('fieldset, [role=radiogroup], [role=group]') || e.parentElement?.parentElement?.parentElement || e.parentElement;
    const key = e.type === 'radio' && e.name ? 'r:' + e.name : box;
    if (!groups.has(key)) groups.set(key, {box, inputs: [], radio: e.type === 'radio'});
    groups.get(key).inputs.push(e);
  }
  const out = [];
  for (const g of groups.values()) {
    const r = g.box.getBoundingClientRect(); if (!r.width || !r.height) continue;
    const isOption = x => x.tagName === 'LABEL' && x.control && ['radio', 'checkbox'].includes(x.control.type);
    const single = g.inputs.length === 1 && !g.radio;   // e.g. "I agree to the privacy policy": its own label is the question
    let q = single ? (g.inputs[0].closest('label') || (g.inputs[0].labels || [])[0]) : null;
    const lb = g.box.getAttribute && g.box.getAttribute('aria-labelledby');   // role=radiogroup aria-labelledby=…
    if (!q && lb) q = lb.split(' ').map(i => document.getElementById(i)).find(Boolean) || null;
    if (!q) q = [...g.box.querySelectorAll('legend, label, h3, h4, p, span, div')].find(x => !x.querySelector('input') && !isOption(x)
        && (x.innerText || '').trim().length > 3 && (x.compareDocumentPosition(g.inputs[0]) & Node.DOCUMENT_POSITION_FOLLOWING));
    const required = g.inputs.some(i => i.required || i.getAttribute('aria-required') === 'true') ||
        g.box.getAttribute('aria-required') === 'true' || star(q);
    out.push({label: ((q && q.innerText) || '').trim().replace(/\s*\*\s*$/, '').replace(/\s+/g, ' ').slice(0, 120),
              value: g.inputs.some(i => i.checked) ? 'answered' : '', required, kind: single ? 'checkbox' : 'choice'});
  }
  return out;
}"""


def missing_fields(page) -> list[dict]:
    """Required fields that are still empty in the open form: text/select fields plus choice questions and
    tick-box groups (their * is often drawn by CSS on the question, not on each option)."""
    try:  # text fields and dropdowns only (radio/checkbox questions come from GROUPS_JS)
        fields, _ = page.evaluate("() => { const labelOf = " + LABEL_JS + ";" + READ_FIELDS_BODY + "}")
    except Exception:
        fields = []
    try:
        groups = page.evaluate(GROUPS_JS)
    except Exception:
        groups = []
    out = [f for f in fields if f["kind"] in ("text", "choice", "password") and f["required"] and not f["value"] and f["label"]]
    out += [g for g in groups if g["required"] and not g["value"] and g["label"]]
    return out


def fill_by_label(page, label: str, value: str) -> bool:
    """Type/select `value` into the field whose own label matches `label` (as shown in Telegram). True if it stuck."""
    want = _norm_q(label.rstrip(" *"))
    if not want:
        return False
    # radio groups: pick the option whose text matches the value
    groups: dict[str, list] = {}
    for r in page.query_selector_all("input[type=radio]"):
        groups.setdefault(r.get_attribute("name") or "", []).append(r)
    for radios in groups.values():
        q = _norm_q(page.evaluate(RADIO_QUESTION_JS, radios) or _label_for(page, radios[0]).split(" | ")[0])
        if q and (q == want or want in q):
            for r in radios:
                opt = _option_label(r)
                if _norm_q(opt) == _norm_q(value) or _norm_q(opt).startswith(_norm_q(value)):
                    try:
                        r.check(force=True)
                    except Exception:
                        page.get_by_text(opt, exact=True).first.click()
                    return True
            return False
    best = None
    for el in page.query_selector_all("input:not([type=hidden]):not([type=file]):not([type=radio]):not([type=submit]), textarea, select"):
        if not el.is_visible():
            continue
        own = _norm_q(_label_for(page, el).split(" | ")[0].rstrip(" *"))
        if own == want:
            best = el
            break
        if best is None and own and (want in own or own in want):
            best = el
    if best is None:
        return False
    el = best
    kind = el.evaluate("e => e.tagName === 'SELECT' ? 'select' : (e.type || '').toLowerCase()")
    try:
        if kind == "select":
            options = el.evaluate("e => Array.from(e.options).map(o => o.text)")
            pick = next((o for o in options if _norm_q(o) == _norm_q(value)), None) or \
                next((o for o in options if _norm_q(value) and _norm_q(value) in _norm_q(o)), None)
            if not pick:
                return False
            el.select_option(label=pick)
            return True
        if kind == "checkbox":
            yes = _norm_q(value) in ("yes", "ja", "y", "true", "tick", "ticked", "x", "1")
            el.check() if yes else el.uncheck()
            return True
        if kind == "date" or re.search(r"pick date|dd\.|mm/|date", _label_for(page, el), re.I):
            _pick_date(page, el, value)
            return bool(el.input_value())
        el.fill(value)
        if el.evaluate("e => e.getAttribute('role') === 'combobox' || !!e.getAttribute('aria-autocomplete')"):
            page.wait_for_timeout(1500)
            el.press("ArrowDown"); el.press("Enter")
        if not el.input_value():
            el.click()
            page.keyboard.type(value, delay=40)
        return bool(el.input_value())
    except Exception:
        return False


def click_text(page, text: str) -> str:
    """Click a button/link by its visible text (e.g. "Next", "Accept", "Continue"). Never the final Submit."""
    text = text.strip()
    if not text:
        return "empty"
    if SUBMIT_BUTTON_RX.search(text):
        return "submit"
    rx = re.compile(re.escape(text), re.I)
    for loc in (page.get_by_role("button", name=rx), page.get_by_role("link", name=rx), page.get_by_text(rx)):
        for i in range(loc.count()):
            cand = loc.nth(i)
            try:
                if cand.is_visible():
                    if SUBMIT_BUTTON_RX.search(cand.inner_text() or ""):
                        return "submit"
                    cand.click()
                    try:
                        page.wait_for_load_state("networkidle", timeout=8000)
                    except Exception:
                        pass
                    return "ok"
            except Exception:
                continue
    return "not found"
