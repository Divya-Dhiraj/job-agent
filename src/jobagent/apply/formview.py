"""📝 Form view for the live fill page: the open form's fields as a plain list the phone shows as a normal form.

The Mac reads every field of the current page (text, dropdowns, choice questions, tick boxes, uploads), marks each
element with data-jobagent-f, and applies the phone's edits to that exact element. Passwords are never sent to the
phone. Uploads can be removed, replaced from the documents library, or replaced with a file sent from the phone.
Nothing here ever presses a final Submit/Apply.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import assist, form_prefill

FORM_JS = r"""() => {
  const labelOf = __LABEL_JS__;
  const star = el => !!el && (/required/i.test(String(el.className || '')) || /\*\s*$/.test(el.innerText || '') ||
      /\*/.test(getComputedStyle(el, '::after').content) || /\*/.test(getComputedStyle(el, '::before').content));
  const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(), s = getComputedStyle(e);
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const clean = s => (s || '').trim().replace(/\s+/g, ' ');
  const optLabel = e => { const l = e.closest('label') || (e.labels || [])[0]; return clean((l && l.innerText) || e.value).replace(/\s*\*$/, '').slice(0, 120); };
  document.querySelectorAll('[data-jobagent-f]').forEach(e => { e.removeAttribute('data-jobagent-f'); e.removeAttribute('data-jobagent-opt'); });
  const out = [], groups = new Map();
  for (const e of document.querySelectorAll('input, textarea, select')) {
    const t = (e.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(t)) continue;
    const tick = t === 'radio' || t === 'checkbox';
    if (t !== 'file' && !vis(e) && !(tick && vis(e.closest('label') || (e.labels || [])[0]))) continue;
    if (t === 'file' && !vis(e) && !vis(e.parentElement) && !vis((e.labels || [])[0])) continue;   // upload on a hidden step
    const raw = labelOf(e), first = raw.split(' | ')[0];
    const required = e.required || e.getAttribute('aria-required') === 'true' || /\*\s*$/.test(first);
    if (t === 'radio') {
      const key = e.name || ('radio' + out.length);
      let g = groups.get(key);
      if (!g) {
        const box = e.closest('fieldset, [role=radiogroup]') || e.parentElement?.parentElement?.parentElement || e.parentElement;
        g = {i: out.length, kind: 'radio', label: '', value: '', required: false, options: [], box, first: e};
        groups.set(key, g); out.push(g);
      }
      const o = optLabel(e);
      e.setAttribute('data-jobagent-f', g.i); e.setAttribute('data-jobagent-opt', o);
      g.options.push(o); if (e.checked) g.value = o; g.required = g.required || required;
      continue;
    }
    const f = {i: out.length, label: clean(first).replace(/\s*\*$/, '').slice(0, 160), value: '', required};
    e.setAttribute('data-jobagent-f', f.i);
    if (t === 'checkbox') { f.kind = 'checkbox'; f.label = optLabel(e) || f.label; f.value = e.checked ? 'yes' : ''; }
    else if (t === 'file') {
      f.kind = 'file'; f.multiple = e.multiple; f.accept = e.accept || '';
      f.files = [...(e.files || [])].map(x => x.name);
      let box = e.parentElement;   // many upload widgets show the file name next to a hidden <input type=file>
      const ext = String.raw`\.(?:pdf|PDF|docx?|DOCX?|png|PNG|jpe?g|JPE?G)(?![a-z])`;   // "Old_CV.pdfRemove" has no space
      const own = n => [...n.querySelectorAll('input:not([type=hidden]), select, textarea')].every(x => x === e);
      for (let k = 0; k < 4 && box && box.parentElement && own(box.parentElement) && !new RegExp(ext).test(box.innerText || ''); k++) box = box.parentElement;
      if (box && !own(box)) box = null;   // never read file names that belong to another field
      f.shown = [...new Set(((box && box.innerText) || '').match(new RegExp(String.raw`[\w()\-.]+(?: [\w()\-.]+){0,6}` + ext, 'g')) || [])].slice(0, 5);
      if (!f.label || /^(file|upload|resume|cv)$/i.test(f.label)) f.label = clean(raw.split(' | ').find(x => x.length > 2) || 'Upload').slice(0, 120);
    }
    else if (e.tagName === 'SELECT') {
      f.kind = 'select'; f.multiple = e.multiple;
      f.options = [...e.options].map(o => clean(o.text)).filter(Boolean).slice(0, 300);
      const o = e.options[e.selectedIndex];
      f.value = o && !(e.selectedIndex === 0 && /^(-+|please|select|choose|bitte|wählen|auswählen)/i.test(clean(o.text))) ? clean(o.text) : '';
    }
    else if (t === 'password') { f.kind = 'password'; f.value = e.value ? 'filled' : ''; }
    else {
      f.kind = e.tagName === 'TEXTAREA' ? 'textarea' : 'text';
      f.inputType = ['email', 'tel', 'number', 'date', 'url', 'month'].includes(t) ? t : 'text';
      f.value = e.value || ''; f.placeholder = clean(e.placeholder).slice(0, 80);
      f.combo = e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') === 'list';
    }
    out.push(f);
  }
  for (const g of groups.values()) {   // the question above a group of radio buttons
    const isOption = x => x.tagName === 'LABEL' && x.control && x.control.type === 'radio';
    const lb = g.box.getAttribute && g.box.getAttribute('aria-labelledby');
    let q = lb ? lb.split(' ').map(i => document.getElementById(i)).find(Boolean) : null;
    if (!q) q = [...g.box.querySelectorAll('legend, label, h3, h4, p, span, div')].find(x => !x.querySelector('input') && !isOption(x)
        && clean(x.innerText).length > 3 && (x.compareDocumentPosition(g.first) & Node.DOCUMENT_POSITION_FOLLOWING));
    g.label = clean(q && q.innerText).replace(/\s*\*$/, '').slice(0, 160) || clean(labelOf(g.first).split(' | ').slice(-1)[0]) || 'Choose one';
    g.required = g.required || star(q);
    delete g.box; delete g.first;
  }
  return out.filter(f => f.label || f.kind === 'file');
}"""

REMOVE_JS = r"""e => {   // a widget's own Remove/Delete button next to the upload (only inside the field's box)
  const rx = /\b(remove|delete|entfernen|löschen|clear)\b|^\s*[×✕✖]\s*$/i;
  let box = e.parentElement;
  for (let k = 0; k < 5 && box; k++, box = box.parentElement) {
    const b = [...box.querySelectorAll('button, [role=button], a')].find(x => rx.test(((x.innerText || '') + ' ' +
        (x.getAttribute('aria-label') || '') + ' ' + (x.title || '')).trim()) && !/submit|apply|absenden|bewerben/i.test(x.innerText || ''));
    if (b) { b.click(); return true; }
  }
  return false;
}"""


def read(page) -> list[dict]:
    return page.evaluate(FORM_JS.replace("__LABEL_JS__", form_prefill.LABEL_JS))


def _el(page, i: int):
    loc = page.locator(f'[data-jobagent-f="{int(i)}"]')
    if loc.count() == 0:      # the page re-rendered and lost the marks: read it again
        read(page)
        loc = page.locator(f'[data-jobagent-f="{int(i)}"]')
    return loc


def _click_tick(loc) -> None:
    try:
        lab = loc.evaluate_handle("e => e.closest('label') || (e.labels || [])[0] || e")
        lab.as_element().click()
    except Exception:
        loc.check(force=True)


def set_field(page, i: int, value: str) -> dict:
    loc = _el(page, i)
    if loc.count() == 0:
        return {"ok": False, "error": "That field is gone — the page changed. Pull to refresh the list."}
    info = loc.first.evaluate("e => ({tag: e.tagName, type: (e.type || '').toLowerCase(), checked: !!e.checked,"
                              " combo: e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') === 'list'})")
    value = str(value)[:5000]
    if info["type"] == "radio":
        opt = page.locator(f'[data-jobagent-f="{int(i)}"][data-jobagent-opt={json.dumps(value)}]')
        if opt.count() == 0:
            return {"ok": False, "error": "That option isn't there any more."}
        _click_tick(opt.first)
    elif info["type"] == "checkbox":
        want = value.strip().lower() in ("yes", "true", "1", "ticked", "on")
        if want != info["checked"]:
            _click_tick(loc.first)
    elif info["type"] in ("password", "file"):
        return {"ok": False, "error": "Not editable here."}
    elif info["tag"] == "SELECT":
        try:
            loc.first.select_option(label=value)
        except Exception:
            opts = loc.first.evaluate("e => [...e.options].map(o => o.text.trim())")
            best = next((o for o in opts if o.lower() == value.lower()), None) or \
                next((o for o in opts if value.lower() in o.lower()), None)
            if not best:
                return {"ok": False, "error": "That choice isn't in the list."}
            loc.first.select_option(label=best)
    else:
        loc.first.fill(value)
        if info["combo"] and value:   # type-ahead dropdowns: pick the matching suggestion
            page.wait_for_timeout(500)
            options = page.locator("[role=option]:visible")
            hit = None
            for k in range(min(options.count(), 30)):
                t = (options.nth(k).inner_text() or "").strip()
                if t.lower() == value.lower() or (hit is None and value.lower() in t.lower()):
                    hit = options.nth(k)
                    if t.lower() == value.lower():
                        break
            if hit is not None:
                hit.click()
            else:
                loc.first.press("Enter")
        try:
            loc.first.evaluate("e => e.blur()")
        except Exception:
            pass
    page.wait_for_timeout(250)
    return {"ok": True}


def clear_file(page, i: int) -> dict:
    loc = _el(page, i)
    if loc.count() == 0:
        return {"ok": False, "error": "That upload field is gone — refresh the list."}
    clicked = False
    try:
        clicked = bool(loc.first.evaluate(REMOVE_JS))
    except Exception:
        pass
    page.wait_for_timeout(400)
    try:
        if loc.count():
            loc.first.set_input_files([])
    except Exception:
        pass
    return {"ok": True, "widget": clicked}


ALLOWED_ROOTS: list[Path] = []   # filled by open_form: documents library, application files, phone uploads


KNOWN: dict[str, str] = {}      # file name → path of files we attached (to keep them when adding more)


def _order_key(path: str, ctx: dict) -> tuple:
    """CV first, then the cover letter, then certificates, transcripts, references, others (German custom)."""
    if ctx.get("cv") and Path(path).resolve() == Path(ctx["cv"]).resolve():
        return (0, "")
    if ctx.get("letter") and Path(path).resolve() == Path(ctx["letter"]).resolve():
        return (1, "")
    try:
        from ..documents import ORDER, all_docs
        d = next((d for d in all_docs() if d.path.resolve() == Path(path).resolve()), None)
        if d:
            return (2 + (ORDER.index(d.type) if d.type in ORDER else 9), d.label.lower())
    except Exception:
        pass
    return (20, Path(path).name.lower())


def _as_pdf(path: str) -> str:
    if Path(path).suffix.lower() == ".pdf":
        return path
    from ..documents import _to_pdf
    return str(_to_pdf(Path(path)))   # photos → PDF; Word files can't go into a combined PDF


def attach_paths(page, i: int, paths: list[str], ctx: dict, add: bool = False) -> dict:
    """Attach files to upload field i. A field that takes several files gets them as separate files (added to the
    ones already there when add=True); a field that takes one file gets one combined PDF in the usual order."""
    roots = [r.resolve() for r in ALLOWED_ROOTS]
    files = list(dict.fromkeys(str(Path(p).resolve()) for p in paths if Path(p).is_file()))
    if not files or any(not any(r in Path(f).parents for r in roots) for f in files):
        return {"ok": False, "error": "That file can't be attached."}
    loc = _el(page, i)
    if loc.count() == 0:
        return {"ok": False, "error": "That upload field is gone — refresh the list."}
    multiple = bool(loc.first.evaluate("e => e.multiple"))
    if add and multiple:   # keep what the field already holds (only files we know the path of)
        current = loc.first.evaluate("e => [...(e.files || [])].map(f => f.name)")
        keep = [KNOWN[n] for n in current if n in KNOWN and Path(KNOWN[n]).is_file()]
        files = list(dict.fromkeys(keep + files))
    files.sort(key=lambda f: _order_key(f, ctx))
    combined = False
    if len(files) > 1 and not multiple:
        from ..documents import combine
        try:
            pdfs = [_as_pdf(f) for f in files]
        except Exception:
            return {"ok": False, "error": "This field takes one file, and Word files can't be combined — pick PDFs or photos."}
        person = ctx.get("person") or {}
        stem = "_".join(x for x in (str(person.get("first_name", "")).strip(), str(person.get("last_name", "")).strip()) if x)
        base = Path(ctx.get("cv") or pdfs[0])
        out = base.with_name(f"{stem + '_' if stem else ''}Bewerbungsunterlagen.pdf")
        combine(pdfs, out)
        files, combined = [str(out)], True
    for f in files:
        KNOWN[Path(f).name] = f
    loc.first.set_input_files(files)
    page.wait_for_timeout(600)
    return {"ok": True, "uploaded": [Path(f).name for f in files], "combined": combined, "multiple": multiple}


def attach_docs(page, i: int, doc_ids: list[str], ctx: dict, paths: list[str] | None = None, add: bool = False) -> dict:
    docs = {d["id"]: d["path"] for d in assist.documents(ctx)}
    chosen = [docs[d] for d in doc_ids if d in docs] + list(paths or [])
    if not chosen:
        return {"ok": False, "error": "Pick a document first."}
    return attach_paths(page, i, chosen, ctx, add=add)


def next_page(page) -> dict:
    found = assist.step_button(page)   # Next / Continue / Weiter — never Submit / Apply / Send
    if not found:
        return {"ok": False, "error": "No Next button on this page. If this is the last step, switch to 🖼 Picture "
                                      "and press the form's own Submit yourself."}
    b, text = found
    if re.search(form_prefill.SUBMIT_BUTTON_RX, text):
        return {"ok": False, "error": "That button would send the application — press it yourself in 🖼 Picture."}
    b.click()
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(1200)
    return {"ok": True, "clicked": text}
