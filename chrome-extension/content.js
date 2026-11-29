// Job Agent Autofill — runs in every page/frame. Fills job forms from your Job Agent (on this computer) in YOUR Chrome.
// Never fills passwords, never ticks consent boxes, never presses Submit.
(() => {
  if (window.__jobAgentLoaded) { if (window.__jobAgentOpen) window.__jobAgentOpen(); return; }
  window.__jobAgentLoaded = true;
  const TOP = window === window.top;
  // PAGE = loaded by the phone bookmark (no extension): talk to Job Agent directly through Tailscale
  const PAGE = !(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
  const CFG = window.__JA || {}; try { delete window.__JA; } catch (e) {}
  async function pageSend(msg) {
    try {
      if (msg.type === "api") {
        const opt = {headers: {"X-Ext-Token": CFG.token}};
        if (msg.body !== undefined) { opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(msg.body); }
        const r = await fetch(CFG.base + msg.path, opt); const data = await r.json().catch(() => ({}));
        return r.ok ? {ok: true, data} : {ok: false, error: data.error || data.detail || `Job Agent said ${r.status}`};
      }
      if (msg.type === "file") {
        const q = new URLSearchParams({ids: msg.ids.join(","), combine: msg.combine ? "1" : "0"}); if (msg.app) q.set("app", msg.app);
        const r = await fetch(`${CFG.base}/api/ext/file?${q}`, {headers: {"X-Ext-Token": CFG.token}});
        if (!r.ok) return {ok: false, error: `couldn't get the document (${r.status})`};
        const buf = new Uint8Array(await r.arrayBuffer()); let bin = "";
        for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
        return {ok: true, data: {name: r.headers.get("X-Filename") || "document.pdf", b64: btoa(bin)}};
      }
      return {ok: true, data: {}};   // frame messages: the phone bookmark fills the top page only
    } catch (e) { return {ok: false, error: "Can't reach Job Agent — is Tailscale on and your computer awake?"}; }
  }
  const STALE = "🔄 Job Agent was updated — reload this page (⌘R) to use the new version.";
  const send = msg => PAGE ? pageSend(msg) : new Promise(res => {
    try {
      if (!chrome.runtime?.id) return res({ok: false, error: STALE});
      chrome.runtime.sendMessage(msg, r => res(r || {ok: false, error: /context invalidated|receiving end/i.test(chrome.runtime.lastError?.message || "") ? STALE : chrome.runtime.lastError?.message}));
    } catch (e) { res({ok: false, error: STALE}); }
  });
  const api = async (path, body) => { const r = await send({type: "api", path, body}); if (!r.ok) throw new Error(r.error); return r.data; };
  const clean = s => (s || "").replace(/\s+/g, " ").trim();
  const mimeOf = n => /\.jpe?g$/i.test(n || "") ? "image/jpeg" : /\.png$/i.test(n || "") ? "image/png" : "application/pdf";
  const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none"; };

  // ---------------------------------------------------------------- reading the form
  function labelOf(e) {
    const txt = x => x ? clean(x.innerText || x.textContent).slice(0, 200) : "";
    const byFor = e.id ? document.querySelector(`label[for="${CSS.escape(e.id)}"]`) : null;
    const lb = e.getAttribute("aria-labelledby");
    const byAria = lb ? lb.split(" ").map(i => document.getElementById(i)).filter(Boolean).map(txt).join(" ") : "";
    let question = "", node = e.parentElement;
    for (let i = 0; i < 6 && node && !question; i++, node = node.parentElement) {
      const before = [...node.querySelectorAll("label, legend")].filter(c => !c.contains(e) && txt(c) &&
        (c.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
      if (before.length) question = txt(before[before.length - 1]);
    }
    const fs = e.closest("fieldset"), legend = fs ? txt(fs.querySelector("legend")) : "";
    const own = e.closest("label"), tick = ["checkbox", "radio"].includes((e.type || "").toLowerCase());
    const parts = tick ? [own ? txt(own) : "", txt(byFor), byAria, legend, question] : [txt(byFor), byAria, legend, question, own ? txt(own) : ""];
    let found = parts.find(Boolean) || e.getAttribute("aria-label") || e.getAttribute("placeholder") || "";
    if (!found && (e.type || "").toLowerCase() === "file") found = txt(dropZone(e)).slice(0, 120);   // "Lebenslauf hochladen"
    return clean(found).replace(/\s*\*\s*$/, "");
  }
  const optText = e => { const l = e.closest("label") || (e.labels || [])[0]; return clean((l && (l.innerText || l.textContent)) || e.value).replace(/\s*\*$/, ""); };
  const isAutofillBox = e => { let n = e; for (let i = 0; i < 4 && n.parentElement; i++) n = n.parentElement;
    return /autofill|auto-fill|parse your resume|lebenslauf hochladen und.*automatisch/i.test((n.innerText || "").slice(0, 300)); };

  let fields = [], els = new Map(), filledByUs = new Map(), lastJob = null, notTaken = [];
  // bot traps ("honeypots"): only robots fill these — filling one flags the application as spam
  const TRAP_RX = /robots? only|for (bots|robots)|not (a |be )?(human|person)|if you('| a)re (a )?human|leave (this|it)?\s*(field\s*)?(blank|empty)|keep (this )?(field )?(blank|empty)|honey ?pot|do not (fill|enter|change)|nicht ausfüllen|leer lassen|nur für (bots|roboter)/i;
  const isTrapField = f => TRAP_RX.test([f.label, f.name, f.id, f.placeholder, f.aria].join(" "));
  function collect() {
    fields = []; els = new Map();
    const radios = new Map();
    for (const e of document.querySelectorAll("input, textarea, select")) {
      const t = (e.type || "").toLowerCase();
      if (["hidden", "submit", "button", "reset", "image", "search"].includes(t)) continue;
      const tick = t === "radio" || t === "checkbox";
      if (t === "file") {
        if (!vis(e) && !vis(e.parentElement) && !vis((e.labels || [])[0])) continue;   // upload on a hidden step
        if (isAutofillBox(e)) continue;                                                  // "autofill from resume" parsers
      } else if (!vis(e) && !(tick && vis(e.closest("label") || (e.labels || [])[0]))) continue;
      if (t === "radio") {
        const name = e.name || ("r" + fields.length);
        if (!radios.has(name)) {
          const box = e.closest("fieldset, [role=radiogroup]") || e.parentElement?.parentElement?.parentElement || e.parentElement;
          const lbIds = box?.getAttribute && box.getAttribute("aria-labelledby");
          let q = lbIds ? document.getElementById(lbIds.split(" ")[0]) : null;
          if (!q) q = [...box.querySelectorAll("legend, label, h3, h4, p, span, div")].find(x => !x.querySelector("input") &&
            !(x.tagName === "LABEL" && x.control && x.control.type === "radio") && clean(x.innerText).length > 3 &&
            (x.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
          const f = {key: "f" + fields.length, type: "radio", label: clean(q && q.innerText).replace(/\s*\*$/, "").slice(0, 200) || labelOf(e),
                     name: e.name, options: [], required: e.required};
          radios.set(name, f); fields.push(f); els.set(f.key, []);
        }
        const f = radios.get(name); f.options.push(optText(e)); els.get(f.key).push(e);
        continue;
      }
      const f = {key: "f" + fields.length, label: labelOf(e).slice(0, 200), name: e.name || "", id: e.id || "",
                 placeholder: e.placeholder || "", aria: e.getAttribute("aria-label") || "", required: e.required};
      if (t === "checkbox") { f.type = "checkbox"; f.label = optText(e) || f.label; }
      else if (t === "file") { f.type = "file"; f.multiple = e.multiple; f.accept = (e.accept || "").slice(0, 200); }
      else if (t === "password") f.type = "password";
      else if (e.tagName === "SELECT") { f.type = "select"; f.options = [...e.options].map(o => clean(o.text)).filter(Boolean).slice(0, 300); }
      else { f.type = e.tagName === "TEXTAREA" ? "textarea" : "text"; f.combo = e.getAttribute("role") === "combobox" || e.getAttribute("aria-autocomplete") === "list";
        // what the field accepts, so answers come in its shape (date format, number, length…)
        if (e.tagName === "INPUT" && t && t !== "text") f.input = t;
        if (e.maxLength > 0 && e.maxLength < 100000) f.maxlength = e.maxLength;
        for (const k of ["min", "max", "pattern"]) if (e.getAttribute(k)) f[k] = e.getAttribute(k).slice(0, 100);
        const help = (e.getAttribute("aria-describedby") || "").split(" ").map(id => id && document.getElementById(id)).filter(Boolean).map(x => clean(x.innerText)).join(" ");
        if (help) f.help = help.slice(0, 200); }
      fields.push(f); els.set(f.key, e);
    }
    return fields;
  }

  // ---------------------------------------------------------------- filling like a person (events React/Vue/Angular notice)
  function setText(e, v) {
    const proto = e.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
    e.focus(); setter.call(e, v);
    e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true}));
    e.dispatchEvent(new Event("blur", {bubbles: true}));
  }
  const isEmpty = e => e.tagName === "SELECT" ? (e.selectedIndex <= 0 || /^\s*(-+|please|select|choose|bitte|wählen)/i.test(e.options[e.selectedIndex]?.text || "")) : !e.value;
  async function apply(f, v) {
    const e = els.get(f.key); if (!e) return false;
    if (f.type === "radio") {
      const i = f.options.findIndex(o => o === v); const r = e[i]; if (!r || e.some(x => x.checked)) return false;
      (r.closest("label") || r).click(); if (!r.checked) r.click(); return r.checked;
    }
    if (f.type === "checkbox") {   // only ever tick an empty box — never untick what you or the site ticked
      if (v !== "yes" || e.checked) return false;
      (e.closest("label") || e).click(); return e.checked;
    }
    if (!isEmpty(e)) return false;   // never overwrite what's already there (typed by you or pre-filled by the site)
    if (f.type === "select") {
      const o = [...e.options].find(o => clean(o.text) === v); if (!o) return false;
      e.value = o.value; e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true})); return true;
    }
    setText(e, v);
    if (f.combo) {   // type-ahead dropdowns: pick the matching suggestion
      await new Promise(r => setTimeout(r, 450));
      const opts = [...document.querySelectorAll("[role=option]")].filter(vis);
      const hit = opts.find(o => clean(o.innerText).toLowerCase() === v.toLowerCase()) || opts.find(o => clean(o.innerText).toLowerCase().includes(v.toLowerCase()));
      if (hit) hit.click(); else e.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    }
    return true;
  }
  // an upload box that already has a file — in the input, or shown by the site (many keep the uploaded CV outside it)
  function hasUpload(e) {
    if (e.files && e.files.length) return true;
    let z = e;   // this field's own box: climb while the parent holds no other upload field (max 5 levels)
    for (let i = 0; i < 5 && z.parentElement && z.parentElement !== document.body; i++) {
      const up = z.parentElement;
      if (up.getBoundingClientRect().height > 260 || [...up.querySelectorAll("input[type=file]")].some(x => x !== e)) break; z = up; }
    const t = z.innerText || "";   // only this field's own box, so a CV shown next to the letter field doesn't count
    return /\w\.(pdf|docx?|odt|rtf)\b/i.test(t) || /hochgeladen|uploaded|upload complete|datei entfernen|remove file|ersetzen|replace file/i.test(t);
  }
  async function attach(f, spec) {
    const e = els.get(f.key); if (!e || hasUpload(e)) return [];   // never replace a file that's already there
    const parts = spec.combine || !f.multiple ? [{ids: spec.ids, combine: spec.combine}] : spec.ids.map(i => ({ids: [i], combine: false}));
    const dt = new DataTransfer(), names = [], files = [];
    for (const p of parts) {
      const r = await send({type: "file", ids: p.ids, app: spec.app, combine: p.combine});
      if (!r.ok) continue;
      const bytes = Uint8Array.from(atob(r.data.b64), c => c.charCodeAt(0));
      const file = new File([bytes], r.data.name, {type: mimeOf(r.data.name)});
      dt.items.add(file); files.push(file); names.push(r.data.name);
      if (!f.multiple) break;
    }
    if (!names.length) return [];
    const before = clean(document.body?.innerText);
    e.files = dt.files;
    e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true}));
    if (await taken(names, before)) return names;
    dropOn(dropZone(e), files);                    // upload boxes that ignore scripted files often accept a drop
    if (await taken(names, before)) return names;
    notTaken.push(...names);                       // shown in the panel with drag / download buttons
    return [];
  }
  // did the page show the file (its name, or a new upload/progress line)? Some sites rename files, so a page change counts too
  async function taken(names, before) {
    for (let i = 0; i < 8; i++) {
      await new Promise(r => setTimeout(r, 300));
      const now = clean(document.body?.innerText).toLowerCase();
      if (names.some(n => { const s = n.toLowerCase().replace(/\.pdf$/, ""); return now.includes(s) || now.includes(s.replace(/_/g, " ")); })) return true;
      if (signs(now) > signs(before.toLowerCase())) return true;
    }
    return false;
  }
  const signs = s => (s.match(/\.pdf|hochgeladen|uploaded|upload complete|uploading|entfernen|remove|löschen|delete|ersetzen|replace/g) || []).length;
  function dropZone(input) {
    let z = input;
    for (let i = 0; i < 7 && z.parentElement; i++) {
      z = z.parentElement; const r = z.getBoundingClientRect();
      if (vis(z) && r.width * r.height > 6000) return z;
    }
    return document.querySelector("[class*=drop i], [class*=upload i], [data-testid*=upload i]") || input;
  }
  function dropOn(zone, files) {
    const dt = new DataTransfer(); files.forEach(f => dt.items.add(f));   // own copy: the page may have cleared the input's list
    try {
      for (const type of ["dragenter", "dragover", "drop"])
        zone.dispatchEvent(new DragEvent(type, {bubbles: true, cancelable: true, composed: true, dataTransfer: dt}));
    } catch (err) {}
  }

  // ---------------------------------------------------------------- 📎 your files: drag onto any upload box, or download
  const kitFiles = new Map();
  async function fileFor(spec) {
    const key = keyOf(spec);
    if (kitFiles.has(key)) return kitFiles.get(key);
    const r = await send({type: "file", ids: spec.ids, app: spec.app, combine: spec.combine});
    if (!r.ok) throw new Error(r.error || "couldn't get the file");
    const f = new File([Uint8Array.from(atob(r.data.b64), c => c.charCodeAt(0))], r.data.name, {type: mimeOf(r.data.name)});
    kitFiles.set(key, f); return f;
  }
  let kitCache = null;
  async function loadKit(fresh) {
    if (kitCache && !fresh) return kitCache;
    kitCache = await api("/api/ext/kit", {url: location.href, alt_url: document.referrer || "", title: document.title,
                                          text: clean(document.body?.innerText).slice(0, 2000)});
    kitCache.files.forEach(f => fileFor(f).catch(() => {}));      // ready before you start dragging
    return kitCache;
  }
  const keyOf = f => f.ids.join(",") + (f.combine ? "+" : "") + "@" + (f.v || "");   // new version → downloaded again
  // you changed the CV / letter in the dashboard: coming back to this tab picks up the new files
  async function refreshKit() {
    if (!kitCache) return;
    const before = kitCache.files.map(keyOf).join("|");
    try { await loadKit(true); } catch (e) { return; }
    if (kitCache.files.map(keyOf).join("|") === before) return;
    for (const k of [...kitFiles.keys()]) if (!kitCache.files.some(f => keyOf(f) === k)) kitFiles.delete(k);
    if (root && root.getElementById("kit").innerHTML) showKit(null).catch(() => {});
    if (root && root.getElementById("tray")?.classList.contains("on")) showTray().catch(() => {});
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshKit(); });
  window.addEventListener("focus", () => refreshKit());
  // Dragging from the tray: Chrome doesn't reliably hand our file to the page on drop, so the extension catches the
  // drop itself and puts the file into the upload box under the mouse (its file field → a drop → its "Select files").
  let dragSpec = null, dragZone = null;
  function dragFile(ev, spec, label) {
    const file = kitFiles.get(keyOf(spec));
    if (!file) { ev.preventDefault(); if (label) label.textContent = "⏳ one moment…"; return; }
    dragSpec = spec;
    try { ev.dataTransfer.items.add(file); } catch (e) {}
    ev.dataTransfer.setData("text/plain", file.name); ev.dataTransfer.effectAllowed = "copy";
  }
  const zoneAt = el => {                           // the upload box around the element under the mouse
    const btn = el.closest && el.closest("button, [role=button], label");
    if (btn && (UPLOAD_RX.test(clean(btn.innerText || "")) || btn.querySelector("input[type=file]"))) return btn;   // Indeed-style button box
    for (let n = el, i = 0; n && i < 8; n = n.parentElement, i++) {
      const r = n.getBoundingClientRect ? n.getBoundingClientRect() : {width: 0, height: 0};
      if (n.querySelector && n.querySelector("input[type=file]") && r.width * r.height > 4000) return n;
      if (n.querySelector && UPLOAD_RX.test(clean(n.innerText || "").slice(0, 200)) && r.width * r.height > 20000) return n;
    }
    return el;
  };
  document.addEventListener("dragover", ev => {
    if (!dragSpec || (host && host.contains(ev.target))) return;
    ev.preventDefault(); ev.dataTransfer.dropEffect = "copy";
    const z = zoneAt(ev.target);
    if (z !== dragZone) { if (dragZone) dragZone.style.outline = ""; dragZone = z; z.style.outline = "3px dashed #6b3ff0"; }
  }, true);
  document.addEventListener("drop", ev => {
    if (!dragSpec || (host && host.contains(ev.target))) return;
    ev.preventDefault(); ev.stopPropagation();
    const spec = dragSpec, z = zoneAt(ev.target); dragSpec = null;
    if (dragZone) dragZone.style.outline = ""; dragZone = null;
    placeAt(z, ev.target, spec);
  }, true);
  document.addEventListener("dragend", () => { dragSpec = null; if (dragZone) dragZone.style.outline = ""; dragZone = null; }, true);
  async function placeAt(zone, target, spec) {
    let file; try { file = await fileFor(spec); } catch (e) { return note("⚠️ couldn't load the file", false); }
    const before = clean(document.body?.innerText);
    zone.style.outline = "3px solid #ffd54a";
    let inp = zone.querySelector("input[type=file]");
    if (!inp) for (let n = zone.parentElement, i = 0; n && i < 3 && !inp; n = n.parentElement, i++) inp = n.querySelector("input[type=file]");
    let ok = false;
    if (inp) {
      const dt = new DataTransfer(); dt.items.add(file);
      inp.files = dt.files;
      inp.dispatchEvent(new Event("input", {bubbles: true})); inp.dispatchEvent(new Event("change", {bubbles: true}));
      ok = await taken([file.name], before);
    }
    if (!ok) { dropOn(target, [file]); ok = await taken([file.name], before); }
    if (!ok) {                                     // a "Select files" / "Lebenslauf hochladen" button in that box
      const trig = [...zone.querySelectorAll("button, [role=button], a, label")].find(e => vis(e) &&
        /select|choose|browse|auswählen|durchsuchen|hochladen|upload|attach/i.test(clean(e.innerText))) || (zone.matches("button, [role=button]") ? zone : null);
      if (trig) ok = await viaPicker(file, before, trig);
    }
    zone.style.outline = "";
    note(ok ? `✓ ${file.name} put in — check it on the page` : "This box refused the file — try ⬇ in the panel and pick it from Downloads", ok);
  }
  function note(text, ok) {                        // small message above the tray
    const tray = root && root.getElementById("tray"); if (!tray) return;
    let n = root.getElementById("traynote");
    if (!n) { n = document.createElement("div"); n.id = "traynote"; n.className = "th"; tray.prepend(n); }
    n.textContent = text; n.style.color = ok ? "#1a7f37" : "#b86e00";
    clearTimeout(note._t); note._t = setTimeout(() => n.remove(), 6000);
  }

  // ---------------------------------------------------------------- 🗂 floating file tray: drag a file onto any upload box
  async function showTray() {
    if (PAGE || !root) return;
    const tray = root.getElementById("tray"); if (!tray || tray.dataset.ready) return;
    let k; try { k = await loadKit(); } catch (e) { return; }
    if (!k.files.length) return;
    tray.dataset.ready = "1";
    const main = k.files.filter(f => /CV|Cover letter|one PDF/.test(f.label));
    const docs = k.files.filter(f => !main.includes(f));
    const item = (f, i) => `<div class="fic" draggable="true" data-t="${i}" title="Click to put it into the upload box — or drag it there">
        <span class="ic">${f.label.split(" ")[0]}</span><span class="nm">${f.label.split(" ").slice(1).join(" ").replace(/</g, "&lt;")}</span></div>`;
    tray.innerHTML = `<div class="th">📎 Click to put it in · or drag <button class="tx" id="trayx" title="Hide">✕</button></div>
      ${main.map(f => item(f, k.files.indexOf(f))).join("")}
      ${docs.length ? `<div id="more" style="display:none">${docs.map(f => item(f, k.files.indexOf(f))).join("")}</div>
        <button class="fic more" id="moreb">＋ ${docs.length} more document${docs.length > 1 ? "s" : ""}</button>` : ""}`;
    tray.classList.add("on");
    tray.querySelectorAll("[data-t]").forEach(el => {
      const spec = k.files[el.dataset.t];
      el.ondragstart = ev => dragFile(ev, spec, el.querySelector(".nm"));
      el.onclick = () => putIn(spec, el);
    });
    const mb = root.getElementById("moreb"); if (mb) mb.onclick = () => { root.getElementById("more").style.display = "block"; mb.remove(); };
    root.getElementById("trayx").onclick = () => tray.classList.remove("on");
  }
  // upload buttons that only open the file picker when clicked ("Lebenslauf hochladen" on Indeed)
  const UPLOAD_RX = /(lebenslauf|cv|resume|résumé|anschreiben|cover letter|unterlagen|dokument|document|datei|file|anhang|anlage|attachment)\S*\s.{0,30}(hochladen|upload|auswählen|anhängen|attach)|(hochladen|upload|auswählen|anhängen|attach)\S*\s.{0,30}(lebenslauf|cv|resume|datei|file|dokument|document)/i;
  function uploadTrigger() {
    const c = [...document.querySelectorAll("button, [role=button], label, a")]
      .filter(e => vis(e) && !(host && host.contains(e)) && UPLOAD_RX.test(clean(e.innerText || e.getAttribute("aria-label") || "").slice(0, 160)));
    return c.find(e => /lebenslauf|cv|resume/i.test(e.innerText || "")) || c[0] || null;
  }
  // the page's own picker: arm picker.js, press the page's upload button, put the file into the input it creates
  async function viaPicker(file, before, trigger) {
    const trig = trigger || uploadTrigger(); if (!trig) return false;
    const got = new Promise(res => {
      const on = () => { document.removeEventListener("jobagent-picker", on); res(document.querySelector("[data-jobagent-target]")); };
      document.addEventListener("jobagent-picker", on); setTimeout(() => { document.removeEventListener("jobagent-picker", on); res(null); }, 3500);
    });
    document.dispatchEvent(new CustomEvent("jobagent-arm"));
    trig.click();
    const inp = await got;
    document.dispatchEvent(new CustomEvent("jobagent-disarm"));
    if (!inp) return false;
    inp.removeAttribute("data-jobagent-target");
    const dt = new DataTransfer(); dt.items.add(file);
    inp.files = dt.files;
    inp.dispatchEvent(new Event("input", {bubbles: true})); inp.dispatchEvent(new Event("change", {bubbles: true}));
    return taken([file.name], before);
  }
  // click a tray file: put it into the page's upload box (field → drop → the page's own picker); else say "drag me"
  async function putIn(spec, el) {
    const nm = el.querySelector(".nm") || el.querySelector("span"), old = nm.textContent;
    nm.textContent = "⏳ putting it in…";
    let file; try { file = await fileFor(spec); } catch (e) { nm.textContent = "⚠️ couldn't load"; return; }
    const before = clean(document.body?.innerText);
    const inputs = [...document.querySelectorAll("input[type=file]")].filter(i => !isAutofillBox(i) && vis(dropZone(i)));
    let ok = false;
    if (inputs.length) {
      const target = inputs.find(i => !hasUpload(i)) || inputs[0];   // you clicked it, so a full box is OK as a last resort
      const dt = new DataTransfer(); dt.items.add(file);
      target.files = dt.files;
      target.dispatchEvent(new Event("input", {bubbles: true})); target.dispatchEvent(new Event("change", {bubbles: true}));
      ok = await taken([file.name], before);
      if (!ok) { dropOn(dropZone(target), [file]); ok = await taken([file.name], before); }
    }
    if (!ok) ok = await viaPicker(file, before);
    nm.textContent = ok ? `✓ ${old.replace(/^⠿\s*/, "")} put in — check it on the page`
                        : `${old.replace(/^⠿\s*/, "")}: the site refused — drag it onto the box, or ⬇ download`;
    setTimeout(() => nm.textContent = old, ok ? 3000 : 8000);
  }

  async function showKit(warn) {
    if (!root) return;
    const box = root.getElementById("kit");
    let k;
    try { k = await loadKit(); }
    catch (e) { box.innerHTML = ""; return; }
    if (!k.files.length) { box.innerHTML = ""; return; }
    const tailored = k.files.some(f => f.ids && f.ids.includes("cv"));
    box.innerHTML = `<details class="sec" ${warn ? "open" : ""}><summary>📎 Your files${k.job ? ` · ${k.job.company.replace(/</g, "")}` : ""}<span class="n">${k.files.length}</span></summary>
        <div class="hint" style="margin:6px 0 0">${k.job && k.job.pinned
          ? `📌 Carried over: the CV + letter you made for <b>${String(k.job.company).replace(/</g, "")} — ${String(k.job.title).replace(/</g, "")}</b>. Every tab uses them until you press ↺ (top right) or make a CV for another job.`
          : tailored ? "✅ Includes the CV + cover letter made for this job." : "ℹ️ No CV made for this job yet — these are your general files."}</div>
        ${warn ? `<div class="why" style="margin:6px 0">⚠️ The site didn't take ${warn.map(n => n.replace(/</g, "")).join(", ")} — drag it onto the upload box, or ⬇ and pick it from Downloads.</div>` :
                 `<div class="hint" style="margin:6px 0">Click to put it in, drag it onto the upload box, or ⬇ download.</div>`}
        ${k.files.map((f, i) => `<div class="chip" draggable="true" data-k="${i}" title="Click or drag onto the upload box"><span>⠿ ${f.label.replace(/</g, "&lt;")}</span>
          <button class="btn mini" data-dl="${i}" title="Save to Downloads">⬇</button></div>`).join("")}</details>`;
    box.querySelectorAll("[data-k]").forEach(c => { c.ondragstart = ev => dragFile(ev, k.files[c.dataset.k], c.querySelector("span"));
      c.onclick = ev => { if (!ev.target.closest("[data-dl]")) putIn(k.files[c.dataset.k], c); }; });
    box.querySelectorAll("[data-dl]").forEach(b => b.onclick = async ev => {
      ev.stopPropagation();
      try {
        const file = await fileFor(k.files[b.dataset.dl]);
        const a = document.createElement("a"); a.href = URL.createObjectURL(file); a.download = file.name;
        document.documentElement.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        b.textContent = "✓";
      } catch (e) { b.textContent = "⚠️"; }
    });
  }

  async function fillHere(topUrl) {
    collect();
    if (!fields.length) return {count: 0};
    const res = await api("/api/ext/fill", {url: location.href, alt_url: topUrl, title: document.title,
      text: clean(document.body?.innerText).slice(0, 6000), fields});
    lastJob = res.job;
    let filled = 0; const attached = [], need = [], conflicts = [];
    for (const f of fields) {
      const v = res.values[f.key];
      // ✋ already has something different (typed by you or pre-filled by the site): never changed here — the panel asks
      if (TOP && root && v != null && f.type !== "password") {
        const now = currentValue(f), same = String(now).trim().toLowerCase() === String(v).trim().toLowerCase();
        const has = f.type === "checkbox" ? now === "yes" && v === "no" : !!String(now).trim();
        if (has && !same) { conflicts.push({key: f.key, label: f.label || f.placeholder || "Field", now, mine: v}); continue; }
      }
      if (v != null && await apply(f, v)) { filled++; filledByUs.set(f.key, v); continue; }
      if (f.type === "file" && res.files[f.key] && TOP && root && hasUpload(els.get(f.key))) {
        conflicts.push({key: f.key, label: f.label || "Upload", now: currentValue(f), mine: "your Job Agent file", spec: {...res.files[f.key], combine: !!res.files[f.key].combine}});
        continue;
      }
      if (f.type === "file" && res.files[f.key]) { const n = await attach(f, res.files[f.key]); if (n.length) { attached.push(...n); continue; } }
      const e = els.get(f.key), empty = f.type === "radio" ? !e.some(x => x.checked) : f.type === "checkbox" ? !e.checked : f.type === "file" ? !hasUpload(e) : isEmpty(e);
      if (res.skipped[f.key] === "trap") { if (!empty) need.push({key: f.key, label: f.label || "Hidden field", type: "trap", top: TOP,
        why: "🤖 Bot trap — a person leaves this empty. Something is in it: empty it or the site may flag you as a robot."}); continue; }
      if (empty && (f.required || res.skipped[f.key] || !["checkbox", "file"].includes(f.type))) need.push({key: f.key, label: f.label || f.placeholder || "Field", type: f.type,
        options: f.options, why: res.skipped[f.key] || "", top: TOP});
    }
    // 🧠 the answer agent takes what's left (one AI call for the page); you check what it wrote
    const agent = [];
    const ask = need.filter(n => ["text", "textarea", "select", "radio"].includes(n.type) && !/consent|password|trap/i.test(n.why));
    if (ask.length && !(await agentOff())) {
      if (TOP && root) out(`<div class="res">🧠 Agent is answering ${ask.length} question${ask.length > 1 ? "s" : ""} from your CV…</div>`);
      const ar = await api("/api/ext/agent", {url: location.href, alt_url: topUrl, title: document.title,
        text: clean(document.body?.innerText).slice(0, 6000),
        fields: ask.map(n => { const f = fields.find(x => x.key === n.key) || {};
          return {key: n.key, label: n.label, type: n.type, options: f.options, input: f.input, maxlength: f.maxlength,
                  placeholder: f.placeholder, min: f.min, max: f.max, pattern: f.pattern, help: f.help}; })})
        .catch(e => ({answers: {}, error: e.message}));
      for (const n of ask) {
        const a = (ar.answers || {})[n.key]; if (!a) continue;
        const f = fields.find(x => x.key === n.key);
        if (a.value && f && await apply(f, a.value)) {
          filledByUs.set(f.key, a.value); mark(els.get(f.key));
          agent.push({key: n.key, label: n.label, value: a.value, kind: a.kind, why: a.why});
          need.splice(need.indexOf(n), 1);
        } else if (!a.value) n.why = "🧠 " + (a.why || "not in your CV or saved answers") + " — please answer";
      }
      if (ar.error && TOP && root) agentError = ar.error;
    }
    // 🌐 on a non-English page: the questions left for you (and their choices) also in English
    if (TOP && root && (need.length || agent.length)) {
      const texts = [...new Set([...need.map(n => n.label), ...agent.map(a => a.label), ...need.flatMap(n => (n.options || []).length <= 15 ? n.options || [] : [])].filter(Boolean))];
      const tr = await api("/api/ext/translate", {texts, text: clean(document.body?.innerText).slice(0, 3000)}).catch(() => ({en: {}}));
      const en = tr.en || {};
      need.forEach(n => { if (en[n.label]) n.en = en[n.label]; if (n.options) n.options_en = n.options.map(o => en[o] || ""); });
      agent.forEach(a => { if (en[a.label]) a.en = en[a.label]; });
    }
    return {count: fields.length, filled, attached, need, agent, conflicts, job: res.job, cv: res.cv};
  }
  let agentError = "";
  const agentOff = async () => PAGE ? false : !!(await chrome.storage.local.get(["agentOff"])).agentOff;
  function mark(e) {                               // light yellow glow on what the agent wrote, until you change it
    const el = Array.isArray(e) ? (e.find(x => x.checked) || e[0]).closest("label") || e[0] : e;
    if (!el) return;
    el.style.boxShadow = "0 0 0 3px #ffd54a"; el.dataset.jobagentAi = "1";
    el.addEventListener("input", () => { el.style.boxShadow = ""; }, {once: true});
  }

  // ---------------------------------------------------------------- which job is this page about?
  // job boards show the job you clicked in a side pane (LinkedIn search, Indeed) — read THAT job, not the whole page
  const JOB_SITES = [
    {host: /(^|\.)linkedin\.com$/, title: [".job-details-jobs-unified-top-card__job-title h1", ".job-details-jobs-unified-top-card__job-title",
       ".jobs-unified-top-card__job-title", ".top-card-layout__title"],
     company: [".job-details-jobs-unified-top-card__company-name a", ".job-details-jobs-unified-top-card__company-name",
       ".jobs-unified-top-card__company-name a", ".topcard__org-name-link"],
     location: [".job-details-jobs-unified-top-card__primary-description-container .tvm__text", ".jobs-unified-top-card__bullet"],
     text: ["#job-details", ".jobs-description__content", ".jobs-box__html-content", ".description__text"]},
    {host: /(^|\.)indeed\./, title: ['[data-testid="jobsearch-JobInfoHeader-title"]', "h1.jobsearch-JobInfoHeader-title"],
     company: ['[data-testid="inlineHeader-companyName"]', '[data-company-name="true"]'],
     location: ['[data-testid="inlineHeader-companyLocation"]', '[data-testid="job-location"]'], text: ["#jobDescriptionText"]},
    {host: /(^|\.)stepstone\./, title: ['[data-at="header-job-title"]'], company: ['[data-at="metadata-company-name"]'],
     location: ['[data-at="metadata-location"]'], text: ['[data-at="job-ad-content"]', '[data-at="jobad-content"]']},
    {host: /(^|\.)xing\.com$/, title: ['[data-testid="job-details-title"]'], company: ['[data-testid="job-details-company-info-name"]'],
     location: [], text: ['[data-testid="expandable-content"]']},
  ];
  const firstEl = (sels, inner) => { for (const q of sels) { let e; try { e = document.querySelector(q); } catch (x) { continue; }
    const t = e && clean(inner ? e.innerText : e.textContent); if (t) return {t, e}; } return {t: "", e: null}; };
  const firstText = (sels, inner) => firstEl(sels, inner).t;
  function siteJob() {
    const site = JOB_SITES.find(x => x.host.test(location.hostname)); if (!site) return null;
    const title = firstText(site.title), tx = firstEl(site.text, true), text = tx.t;
    if (!title && !text) return null;
    return {title: title.slice(0, 150), company: firstText(site.company).slice(0, 100), location: firstText(site.location).slice(0, 80),
            text, auto: text.length > 300, source: "site", el: tx.e};
  }
  // 🎓 what you taught it on this site (you corrected the title / company, or the ad was found another way): where
  // this site keeps them — so the next job here is read by itself
  let learnedRules = {};
  if (!PAGE) try { chrome.storage.local.get("siteRules").then(r => { learnedRules = r.siteRules || {}; }).catch(() => {}); } catch (e) {}
  function learnedJob() {
    const r = learnedRules[location.hostname]; if (!r) return null;
    const title = r.title ? firstText([r.title]) : "", tx = r.text ? firstEl([r.text], true) : {t: "", e: null};
    if (!title) return null;
    return {title: title.slice(0, 150), company: (r.company ? firstText([r.company]) : r.companyName || "").slice(0, 100) || guessCompany(title),
            location: "", text: tx.t, auto: tx.t.length > 300, source: "learned", el: tx.e};
  }
  // a CSS path that finds this element again on the next page of the same site (no ids/classes that look generated)
  function pathOf(el) {
    if (!el || el === document.body) return "";
    const ok = c => c && !/\d{3,}|^[a-z0-9]{6,}$|--|__[a-z0-9]{5,}|^(active|selected|open|show|visible|hover|focus)/i.test(c) && c.length < 40;
    const parts = [];
    for (let e = el; e && e !== document.body && parts.length < 5; e = e.parentElement) {
      if (e.id && ok(e.id) && !/\d/.test(e.id)) { parts.unshift("#" + CSS.escape(e.id)); break; }
      const cls = [...e.classList].filter(ok).slice(0, 2).map(c => "." + CSS.escape(c)).join("");
      parts.unshift(e.tagName.toLowerCase() + cls);
      const sel = parts.join(" > ");
      try { if (document.querySelectorAll(sel).length === 1 && document.querySelector(sel) === el) return sel; } catch (x) {}
    }
    const sel = parts.join(" > ");
    try { return document.querySelector(sel) === el ? sel : ""; } catch (x) { return ""; }
  }
  // the element whose own text is exactly this (your corrected title / company)
  function elWithText(t) {
    const want = clean(t).toLowerCase(); if (!want || want.length > 160) return null;
    let best = null;
    for (const e of document.querySelectorAll("h1, h2, h3, h4, a, span, div, p, strong, b, li, td")) {
      if (host && host.contains(e)) continue;
      if (clean(e.textContent).toLowerCase() === want && (!best || best.contains(e))) best = e;
    }
    return best;
  }
  // the smallest page block holding the ad from its first to its last words (to outline what was read)
  function blockWith(first, last) {
    const f = clean(first || "").toLowerCase().slice(0, 60), l = clean(last || "").toLowerCase().slice(-60);
    if (!f) return null;
    let best = null;
    for (const e of document.querySelectorAll("main, article, section, div, td")) {
      if (host && host.contains(e)) continue;
      const t = clean(e.innerText).toLowerCase();
      if (t.includes(f) && (!l || t.includes(l)) && (!best || best.contains(e))) best = e;
    }
    return best;
  }
  async function learnSite(j) {
    if (PAGE || !j) return;
    const rule = {...(learnedRules[location.hostname] || {})};
    const te = elWithText(j.title), ce = j.company ? elWithText(j.company) : null;
    if (te) rule.title = pathOf(te) || rule.title;
    if (ce) rule.company = pathOf(ce) || rule.company; else if (j.company) rule.companyName = j.company;
    if (j.el && j.text && j.text.length > 300) rule.text = pathOf(j.el) || rule.text;
    if (!rule.title) return;
    learnedRules[location.hostname] = rule;
    try { await chrome.storage.local.set({siteRules: learnedRules}); } catch (e) {}
  }
  // the ad's own text when we know nothing better: the page's main area, not menus / job lists / footers
  const mainEl = () => document.querySelector("main, [role=main], article") || document.body;
  const pageText = () => clean(mainEl()?.innerText);
  const visibleText = () => String(mainEl()?.innerText || "").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  const jobTextOf = j => (j.text && j.text.length > 300 ? j.text : pageText()).slice(0, 20000);
  function detectJob() {
    const sj = siteJob(); if (sj && sj.title) return sj;
    const lj = learnedJob(); if (lj && lj.auto) return lj;
    const strip = h => { const d = document.createElement("div"); d.innerHTML = h || ""; return clean(d.textContent); };
    for (const sc of document.querySelectorAll('script[type="application/ld+json"]')) {
      let data; try { data = JSON.parse(sc.textContent); } catch (e) { continue; }
      const all = [].concat(data, data["@graph"] || []).flat();
      const jp = all.find(x => x && (x["@type"] === "JobPosting" || [].concat(x["@type"] || []).includes("JobPosting")));
      if (jp) {
        const org = jp.hiringOrganization || {}, loc = [].concat(jp.jobLocation || [])[0] || {}, addr = loc.address || {};
        const title = clean(jp.title);
        return {title, company: clean(typeof org === "string" ? org : org.name) || guessCompany(title),
                location: clean(addr.addressLocality || addr.addressRegion || ""), text: strip(jp.description), auto: true,
                source: "schema", el: blockWith(strip(jp.description).slice(0, 60), "")};
      }
    }
    if (lj) return lj;
    const h1 = clean(document.querySelector("h1")?.textContent);   // the words as written, not CSS capitals
    return {title: h1.slice(0, 150), company: guessCompany(h1).slice(0, 100), location: "", text: "", auto: false, source: "page", el: null};
  }
  // the company behind a page that doesn't say it in machine-readable form
  const ATS_NAMES = /^(greenhouse|lever|personio|workday|myworkdayjobs|smartrecruiters|softgarden|join|recruitee|ashby|ashbyhq|successfactors|sap successfactors|bamboohr|teamtailor|workable|onlyfy|dvinci|d\.vinci|rexx|umantis|taleo|icims|jobvite|linkedin|indeed|stepstone|xing|glassdoor|karriere|careers?|jobs?)$/i;
  const prettySlug = s => decodeURIComponent(s || "").replace(/[-_]+/g, " ").replace(/\b(gmbh|ag|se|kg|inc|ltd)\b/gi, m => m.toUpperCase() === "GMBH" ? "GmbH" : m.toUpperCase())
    .replace(/\b\w/g, c => c.toUpperCase()).trim();
  function atsCompany() {        // the company's name inside applicant-system addresses
    const h = location.hostname, p = location.pathname.split("/").filter(Boolean);
    let m;
    if ((m = h.match(/^([\w-]+)\.jobs\.personio\.(de|com)$/))) return prettySlug(m[1]);
    if (/(^|\.)greenhouse\.io$/.test(h) && p[0] && p[0] !== "embed") return prettySlug(p[0]);
    if (/^jobs\.(eu\.)?lever\.co$/.test(h) && p[0]) return prettySlug(p[0]);
    if (h === "jobs.ashbyhq.com" && p[0]) return prettySlug(p[0]);
    if (h === "apply.workable.com" && p[0]) return prettySlug(p[0]);
    if (/smartrecruiters\.com$/.test(h) && p[0]) return prettySlug(p[0]);
    if (h === "join.com" && p[0] === "companies" && p[1]) return prettySlug(p[1]);
    if ((m = h.match(/^([\w-]+)\.wd\d+\.myworkdayjobs\.com$/))) return prettySlug(m[1]);
    if ((m = h.match(/^([\w-]+)\.(softgarden\.io|recruitee\.com|bamboohr\.com|teamtailor\.com|onlyfy\.jobs|jobs\.rexx-systems\.com)$/))) return prettySlug(m[1]);
    return "";
  }
  function guessCompany(jobTitle) {
    const meta = n => clean(document.querySelector(`meta[property="${n}"], meta[name="${n}"]`)?.content);
    let c = [meta("og:site_name"), meta("application-name"), meta("apple-mobile-web-app-title")].find(x => x && !ATS_NAMES.test(x) && x.length < 60) || "";
    if (!c) for (const sc of document.querySelectorAll('script[type="application/ld+json"]')) {
      let d; try { d = JSON.parse(sc.textContent); } catch (e) { continue; }
      const org = [].concat(d, d["@graph"] || []).flat().find(x => x && /Organization|Corporation|Brand/.test([].concat(x["@type"] || []).join(" ")));
      if (org && org.name && !ATS_NAMES.test(clean(org.name))) { c = clean(org.name); break; }
    }
    if (!c) c = atsCompany();
    const generic = /^(detail|details|karriere|career|careers|jobs?|stellenangebot\w*|job details?|home|startseite|bewerbung|stellenanzeige)$/i;
    if (!c) {
      const parts = (document.title || "").split(/\s*[|–—·]\s*|\s+-\s+|:\s+/).map(clean).filter(x => x && !generic.test(x) && !ATS_NAMES.test(x) &&
        x.toLowerCase() !== (jobTitle || "").toLowerCase() && x.length < 40);
      c = parts.length ? parts[parts.length - 1] : "";
    }
    if (!c) {                    // "© 2026 Acme GmbH" in the footer
      const foot = clean(document.querySelector("footer")?.innerText || ""), yr = "(?:©|\\(c\\)|copyright)\\s*(?:\\d{4}\\s*[-–]?\\s*\\d{0,4}\\s*)?";
      const m = foot.match(new RegExp(yr + "((?:[A-ZÄÖÜ][\\w&.\\-]*\\s+){0,4}(?:GmbH(?: & Co\\. KG)?|AG|SE|KG|Inc\\.?|Ltd\\.?|e\\.V\\.))", "i"))
             || foot.match(new RegExp(yr + "((?:[A-ZÄÖÜ][\\w&\\-]*)(?:\\s+[A-ZÄÖÜ][\\w&\\-]*){0,2})", ""));
      if (m && !ATS_NAMES.test(m[1].trim())) c = m[1].trim();
    }
    if (!c) {
      const host = location.hostname.replace(/^(www|jobs|careers|karriere|career|stellen|bewerbung)\./, "").split(".");
      const brand = host.length > 1 ? host[host.length - 2] : host[0];
      if (brand && !ATS_NAMES.test(brand)) c = brand.charAt(0).toUpperCase() + brand.slice(1);
    }
    return c || "";
  }
  // 🔎 the job on screen, trying every way in turn: this page → an ad embedded in a frame → the ad you viewed just
  // before (Apply → form) → AI reading the page. Each result says where it came from (the card shows it).
  let frameJobWait = null;
  async function bestJob() {
    const j = detectJob();
    if (j.auto) return j;
    if (!PAGE) {
      const fj = await new Promise(res => { frameJobWait = res; send({type: "job-ask"}).catch(() => {}); setTimeout(() => res(null), 1500); });
      frameJobWait = null;
      if (fj && fj.text) return {...fj, title: fj.title || j.title, company: fj.company || j.company, auto: true, source: "frame", el: null};
      const lr = await send({type: "last-ad"}).catch(() => null), last = lr && lr.ok ? lr.data : null;
      if (last && last.text && last.url !== location.href) {
        let from = ""; try { from = new URL(last.url).hostname.replace(/^www\./, ""); } catch (e) {}
        return {title: last.title || j.title, company: last.company || j.company, location: last.location || "", text: last.text,
                auto: true, source: "carried", from, el: null};
      }
    }
    const vt = visibleText();
    if (vt.length >= 200) {
      const meta = clean(document.querySelector('meta[property="og:site_name"]')?.content);
      const r = await api("/api/ext/read-job", {url: location.href, title: document.title, text: vt.slice(0, 15000), site_name: meta,
                                               h1: clean(document.querySelector("h1")?.textContent)}).catch(() => null);
      if (r && r.is_job_ad) {
        return {title: r.title || j.title, company: r.company || j.company, location: r.location || j.location || "", text: r.text || "",
                auto: !!r.text, source: "ai", confidence: r.confidence, el: r.text ? blockWith(r.first_words, r.last_words) : null};
      }
    }
    return j;
  }
  // every ad this tab shows is remembered for 30 min, so the application form after "Apply" knows its ad
  function rememberAd(j) {
    if (PAGE || !TOP || !j || !j.auto || !j.text || j.source === "carried") return;
    send({type: "seen-ad", job: {title: j.title, company: j.company, location: j.location || "", text: j.text.slice(0, 20000), url: location.href}}).catch(() => {});
  }

  // ---------------------------------------------------------------- learning new answers (you typed them, so they're right)
  // search bars and filters of the site itself (LinkedIn "Describe the job you want", header search, combobox)
  const isSiteSearch = e => !!(e.closest && e.closest('nav, header, [role=search], [role=banner], form[action*="search" i], .search-global-typeahead, .jobs-search-box'))
    || /^(combobox|searchbox)$/i.test(e.getAttribute?.("role") || "") || e.getAttribute?.("aria-autocomplete") === "list";
  function learnItems() {
    const items = [];
    for (const f of fields) {
      if (["password", "file", "checkbox"].includes(f.type)) continue;
      const e = els.get(f.key); if (!e) continue;
      let v = "";
      if (f.type === "radio") { const i = e.findIndex(x => x.checked); v = i >= 0 ? f.options[i] : ""; }
      else if (f.type === "select") v = isEmpty(e) ? "" : clean(e.options[e.selectedIndex].text);
      else v = (e.value || "").trim();
      if (!v || !f.label || filledByUs.get(f.key) === v || isTrapField(f)) continue;   // only what you added or changed
      if (!Array.isArray(e) && isSiteSearch(e)) continue;                              // the site's search bar isn't a form answer
      items.push({label: f.label, value: v, kind: f.type});
    }
    return items;
  }
  async function learn() {
    if (!fields.length) collect();
    const items = learnItems(); if (!items.length) return 0;
    const r = await api("/api/ext/learn", {url: location.href, items}).catch(() => ({saved: 0, items: []}));
    items.forEach(it => { const f = fields.find(x => x.label === it.label); if (f) filledByUs.set(f.key, it.value); });
    return r.saved || 0;
  }
  // when you press the form's own Submit/Apply, keep your new answers for next time (the click itself goes through untouched)
  document.addEventListener("submit", () => { if (fields.length) learn(); }, true);
  document.addEventListener("click", ev => {
    const b = ev.target.closest && ev.target.closest("button, input[type=submit], [role=button]");
    if (b && fields.length && /submit|apply|bewerb|absenden|send|senden|next|weiter|continue/i.test(clean(b.innerText || b.value))) learn();
  }, true);

  // ---------------------------------------------------------------- messages (forms inside iframes fill themselves)
  if (!PAGE) chrome.runtime.onMessage.addListener((msg) => {
    if (msg.type === "fill-frame" && !TOP) {
      if (msg.data.action === "learn") { learn().then(n => send({type: "frame-result", result: {learned: n}})); return; }
      fillHere(msg.data.topUrl).then(r => r.count && send({type: "frame-result", result: r}))
        .catch(e => send({type: "frame-result", result: {error: e.message}}));
    }
    if (TOP && msg.type === "frame-result") panelResult(msg.result);
    if (!TOP && msg.type === "job-ask") {          // an ad embedded in a frame (Personio / Greenhouse / SuccessFactors…)
      const j = detectJob();
      if (j.auto && j.text) send({type: "frame-job", job: {title: j.title, company: j.company, location: j.location || "",
                                                            text: j.text.slice(0, 20000), frameUrl: location.href}}).catch(() => {});
    }
    if (TOP && msg.type === "frame-job" && frameJobWait) frameJobWait(msg.job);
    if (TOP && msg.type === "start-fill") { openPanel(); runFill(); }
    if (TOP && msg.type === "start-tailor") openTailor();
  });

  if (!TOP) return;

  // ---------------------------------------------------------------- the Pip button and panel (top page only, in a shadow root)
  let host, root, total;
  const PIP = `<svg width="30" height="30" viewBox="0 0 120 120"><path d="M10 60 L108 16 L76 106 L58 74 Z" fill="#fff" stroke="#2a1b5e" stroke-width="6" stroke-linejoin="round"/><path d="M58 74 L76 106 L68 80 Z" fill="#c9b8ff" stroke="#2a1b5e" stroke-width="6" stroke-linejoin="round"/><circle cx="50" cy="56" r="8" fill="#fff" stroke="#2a1b5e" stroke-width="3"/><circle cx="52" cy="57" r="4" fill="#2a1b5e"/><circle cx="72" cy="46" r="8" fill="#fff" stroke="#2a1b5e" stroke-width="3"/><circle cx="74" cy="47" r="4" fill="#2a1b5e"/><path d="M56 68 Q64 74 72 62" fill="none" stroke="#2a1b5e" stroke-width="4" stroke-linecap="round"/></svg>`;
  function ui() {
    if (host) return;
    host = document.createElement("div"); host.id = "job-agent-autofill";
    host.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:2147483647;";
    root = host.attachShadow({mode: "open"});
    root.innerHTML = `<style>
      *{box-sizing:border-box;font-family:ui-rounded,"SF Pro Rounded",system-ui,-apple-system,sans-serif}
      :host{--bg:#fff;--soft:#f3effc;--line:#e7e2f3;--text:#1d1730;--muted:#6c6584;--accent:#6b3ff0;--accent-d:#5530d4;--warn:#b46a00;--warn-soft:#fff3dc;--ok:#11a364}
      @media (prefers-color-scheme: dark){:host{--bg:#1c1830;--soft:#252040;--line:#2f2950;--text:#f1eeff;--muted:#a39bbd;--accent:#9d7dff;--accent-d:#7a5af0;--warn:#ffb547;--warn-soft:#33270f;--ok:#34cf8b}}
      .pip{width:56px;height:56px;border-radius:50%;border:0;background:#6b3ff0;box-shadow:0 3px 0 #4f26c9,0 8px 22px rgba(40,10,90,.3);cursor:pointer;display:grid;place-items:center;transition:transform .2s cubic-bezier(.2,.8,.2,1)}
      .pip:hover{transform:translateY(-2px) rotate(-4deg)} .pip:active{transform:translateY(1px)}
      .panel{position:absolute;right:0;bottom:70px;width:344px;max-height:74vh;overflow:auto;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:18px;
        box-shadow:0 18px 50px rgba(30,10,80,.28);padding:14px;display:none;transform-origin:bottom right}
      .panel.open{display:block;animation:up .22s cubic-bezier(.2,.8,.2,1)} @keyframes up{from{opacity:0;transform:translateY(10px) scale(.97)}}
      .hd{display:flex;gap:10px;align-items:flex-start;margin-bottom:12px} .hd b{font-size:15px;font-weight:900} .sub{color:var(--muted);font-size:12px;font-weight:700;line-height:1.35}
      .x{margin-left:auto;border:0;background:none;font-size:16px;cursor:pointer;color:var(--muted);padding:2px 4px;border-radius:8px} .x:hover{background:var(--soft)}
      .btn{border:1px solid var(--line);background:var(--bg);color:var(--text);border-radius:11px;padding:8px 13px;font-weight:800;font-size:13px;cursor:pointer;box-shadow:0 2px 0 var(--line);transition:transform .08s,filter .15s}
      .btn:active{transform:translateY(2px);box-shadow:none} .btn:hover{filter:brightness(.97)}
      .btn.primary{background:var(--accent);border-color:var(--accent-d);color:#fff;box-shadow:0 2px 0 var(--accent-d)} .btn:disabled{opacity:.55;cursor:default}
      .btn.wide{width:100%;padding:11px;font-size:14px} .mini{font-size:12px;padding:5px 10px}
      .row{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0;align-items:center}
      .res{background:var(--soft);border-radius:12px;padding:10px 12px;font-size:13px;font-weight:700;margin:10px 0;line-height:1.55;animation:fade .25s}
      @keyframes fade{from{opacity:0;transform:translateY(4px)}}
      .sec{border-top:1px solid var(--line);padding:9px 0;animation:fade .25s} .sec>summary{cursor:pointer;list-style:none;font-weight:800;font-size:13px;display:flex;gap:6px;align-items:center}
      .sec>summary::-webkit-details-marker{display:none} .sec>summary:before{content:"›";display:inline-block;transition:transform .2s;color:var(--muted)} .sec[open]>summary:before{transform:rotate(90deg)}
      .n{margin-left:auto;background:var(--soft);border-radius:999px;padding:0 8px;font-size:11px;color:var(--muted)}
      .need{padding:8px 0 4px;font-size:13px} .need+.need{border-top:1px dashed var(--line)} .need b{display:block;margin-bottom:4px}
      input,select,textarea{width:100%;border:1px solid var(--line);border-radius:9px;padding:7px 9px;font-size:13px;background:var(--bg);color:var(--text)}
      input:focus,select:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 18%,transparent)}
      .why{color:var(--warn);font-size:12px;font-weight:700} .hint{color:var(--muted);font-size:12px;font-weight:600}
      .foot{color:var(--muted);font-size:11px;margin-top:10px;border-top:1px solid var(--line);padding-top:8px;display:flex;justify-content:space-between;gap:8px}
      .foot a{color:inherit;font-weight:700;text-decoration:none} .err{color:#d33;font-weight:800;font-size:13px;margin:8px 0}
      .chip{display:flex;align-items:center;justify-content:space-between;gap:8px;border:1px dashed color-mix(in srgb,var(--accent) 45%,transparent);border-radius:11px;padding:6px 8px;margin:5px 0;cursor:grab;font-weight:700;font-size:13px;background:var(--soft)}
      .chip:hover{border-style:solid} .chip:active{cursor:grabbing}
      .tray{position:absolute;right:2px;bottom:68px;display:none;flex-direction:column;align-items:flex-end;gap:6px;max-height:60vh;overflow:auto;padding:2px}
      .tray.on{display:flex} .panel.open ~ .tray{display:none} .tray>*{animation:slide .25s cubic-bezier(.2,.8,.2,1) both} .tray>*:nth-child(2){animation-delay:.04s} .tray>*:nth-child(3){animation-delay:.08s} .tray>*:nth-child(n+4){animation-delay:.12s}
      @keyframes slide{from{opacity:0;transform:translateX(14px)}}
      .th{font-size:11px;font-weight:800;color:var(--accent);background:var(--bg);border-radius:9px;padding:3px 8px;box-shadow:0 2px 8px rgba(40,10,90,.16);display:flex;gap:6px;align-items:center}
      .tx{border:0;background:none;cursor:pointer;color:var(--muted);font-size:12px;padding:0}
      .fic{display:flex;align-items:center;gap:7px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:13px;padding:6px 11px;font-weight:800;font-size:13px;
        cursor:grab;box-shadow:0 4px 14px rgba(40,10,90,.16);user-select:none;max-width:250px;transition:transform .15s,border-color .15s}
      .fic:hover{transform:translateX(-3px);border-color:var(--accent)} .fic:active{cursor:grabbing} .fic .ic{font-size:18px} .fic .nm{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .fic.more{cursor:pointer;font-size:12px;color:var(--accent)} #more{display:flex;flex-direction:column;gap:6px;align-items:flex-end}
      .chat{margin:10px 0 2px} .msgs{max-height:240px;overflow:auto;display:flex;flex-direction:column;gap:6px;margin-bottom:8px}
      .msgs:empty{display:none}
      .m{max-width:88%;padding:7px 10px;border-radius:13px;font-size:13px;font-weight:600;line-height:1.45;white-space:pre-wrap;animation:fade .2s}
      .m.you{align-self:flex-end;background:var(--accent);color:#fff;border-bottom-right-radius:4px}
      .m.agent{align-self:flex-start;background:var(--soft);border-bottom-left-radius:4px} .m.agent .did{color:var(--ok);font-size:12px;margin-top:4px}
      .m.agent .chip{margin:6px 0 0;cursor:pointer}
      .dots span{display:inline-block;width:6px;height:6px;margin:0 2px;border-radius:50%;background:var(--muted);animation:dot 1s infinite}
      .dots span:nth-child(2){animation-delay:.15s} .dots span:nth-child(3){animation-delay:.3s} @keyframes dot{50%{opacity:.25;transform:translateY(-2px)}}
      .ask{display:flex;gap:6px;align-items:flex-end} .ask textarea{resize:none;min-height:36px;max-height:110px;line-height:1.35;font-family:inherit}
      .ask .send{padding:8px 12px;flex:none} .sugg{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}
      .sugg button{border:1px solid var(--line);background:var(--bg);color:var(--muted);border-radius:999px;padding:3px 9px;font-size:11.5px;font-weight:700;cursor:pointer}
      .sugg button:hover{color:var(--accent);border-color:var(--accent)}
      @media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
    </style>
    <div class="panel" id="panel">
      <div class="hd">${PIP.replace('width="30" height="30"', 'width="26" height="26"')}<div><b>Job Agent</b> <span class="sub" id="whom" style="font-weight:600"></span><div class="sub" id="who">Fills this form from your Job Agent.</div></div><button class="x" id="reset" title="Start over for the job on screen now (also happens by itself when you open another job)">↺</button><button class="x" id="x" title="Close" style="margin-left:0">✕</button></div>
      <button class="btn primary wide" id="fill">✨ Fill this form</button>
      <div class="row" style="margin-top:7px;flex-wrap:nowrap"><button class="btn" id="tailor" style="flex:1">🎯 CV + letter for this job</button>
        <button class="btn" id="toClaude" style="flex:1" title="Copies everything about you + instructions — paste it into Claude in Chrome to fill the rest">🤖 Copy for Claude</button></div>
      <div class="chat"><div class="msgs" id="msgs"></div>
        <div class="ask"><textarea id="q" rows="1" placeholder="💬 Ask me — “put my LinkedIn in this field”"></textarea><button class="btn primary send" id="send" title="Send (Enter)">➤</button></div>
        <div class="sugg" id="sugg"><button data-s="Fill this field with ">✏️ Fill this field with…</button><button data-s="Write a short motivation letter for this job as a PDF">📝 New document</button><button data-s="Attach my photo">📸 Attach my photo</button><button data-s="Remember that ">💾 Remember…</button></div></div>
      <div id="out"></div><div id="work"></div><div id="newans"></div><div id="prep"></div><div id="kit"></div>
      <div class="foot"><span>Never submits for you</span>${PAGE ? "" : `<a href="#" id="agt">🧠 Agent: <b id="agts">on</b></a>`}</div>
    </div>
    <div class="tray" id="tray"></div>
    <button class="pip" id="pip" title="Job Agent (Alt+Shift+F)">${PIP}</button>`;
    document.documentElement.appendChild(host);
    watchModals();
    root.getElementById("pip").onclick = () => { if (root.getElementById("panel").classList.toggle("open")) onOpen(); };
    root.getElementById("x").onclick = () => root.getElementById("panel").classList.remove("open");
    api("/api/ext/whoami").then(p => { if (p && p.name) root.getElementById("whom").textContent = `· 👤 ${p.name}`; }).catch(() => {});
    root.getElementById("reset").onclick = async () => {        // ↺ also stops carrying the last CV + letter to every tab
      await api("/api/ext/unpin", {}).catch(() => {});
      resetForNewJob(true);
    };
    root.getElementById("fill").onclick = runFill;
    root.getElementById("tailor").onclick = () => openTailor();
    root.getElementById("toClaude").onclick = copyForClaude;
    const q = root.getElementById("q");
    const grow = () => { q.style.height = "auto"; q.style.height = Math.min(q.scrollHeight, 110) + "px"; };
    q.oninput = grow;
    q.onkeydown = ev => { if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); sendChat(); } ev.stopPropagation(); };
    root.getElementById("send").onclick = sendChat;
    root.querySelectorAll("[data-s]").forEach(b => b.onclick = () => { q.value = b.dataset.s; q.focus(); grow();
      if (!/ $/.test(b.dataset.s)) sendChat(); });
    const agt = root.getElementById("agt");
    if (agt) {
      const show = async () => { root.getElementById("agts").textContent = (await agentOff()) ? "off" : "on"; };
      agt.onclick = async ev => { ev.preventDefault(); await chrome.storage.local.set({agentOff: !(await agentOff())}); show(); };
      show();
    }
  }
  const CV_CHOICES = {analyst: "📊 Analyst Master CV", ai: "🤖 AI & ML Master CV", developer: "💻 Developer Master CV", sap: "🧾 SAP Master CV"};
  // LinkedIn / Indeed change the job without loading a new page: follow it (title, company, CV suggestion)
  let lastHref = location.href, lastJobTitle = (siteJob() || {}).title || "";
  // another job on screen (LinkedIn list click, Indeed pane, next ad): forget the previous job's result, header and
  // files — the panel starts over for the new one. ↺ in the header does the same by hand.
  function resetForNewJob(manual) {
    if (!root) return;
    lastJob = null; total = {filled: 0, attached: [], need: [], agent: [], conflicts: []}; notTaken = []; agentError = "";
    filledByUs = new Map();
    for (const id of ["out", "work", "newans"]) { const e = root.getElementById(id); if (e) e.innerHTML = ""; }
    root.getElementById("who").textContent = "Fills this form from your Job Agent.";
    const fb = root.getElementById("fill"); if (fb && !fb.disabled) fb.textContent = "✨ Fill";
    const card = root.getElementById("prep")?.querySelector(":scope > details");
    const making = !!prepTimer;
    if (prepTimer) { clearInterval(prepTimer); prepTimer = null; }   // that CV keeps being made in Job Agent
    if (card && card._refresh && root.getElementById("pTitle") && !making) card._refresh();   // fields follow the new job
    else root.getElementById("prep").innerHTML = "";                 // old "✅ ready" / progress card goes
    if (making) out(`<div class="hint" style="margin:4px 0">⏳ The CV + letter for the previous job is still being made — it'll be in Job Agent → Review.</div>`, true);
    kitCache = null;
    root.getElementById("kit").innerHTML = "";
    if (root.getElementById("panel").classList.contains("open")) onOpen().catch(() => {});
    if (manual) out(`<div class="hint" style="margin:4px 0">↺ Started over for this page — the last CV + letter are no longer carried to other tabs.</div>`);
  }
  if (!PAGE && TOP) setTimeout(() => { try { rememberAd(detectJob()); } catch (e) {} }, 2500);   // for the form after "Apply"
  setInterval(() => {
    if (!TOP) return;
    if (!root) {                                 // panel never opened: still remember the ad you're looking at
      if (location.href !== lastHref) { lastHref = location.href; setTimeout(() => { try { rememberAd(detectJob()); } catch (e) {} }, 1500); }
      return;
    }
    const t = (siteJob() || {}).title || "";
    if (location.href !== lastHref || (t && t !== lastJobTitle)) {
      const sameJob = t && t === lastJobTitle && !jobIdChanged(lastHref, location.href);
      lastHref = location.href; lastJobTitle = t;
      if (!sameJob) { resetForNewJob(false); setTimeout(() => { try { rememberAd(detectJob()); } catch (e) {} }, 1200); }
    }
  }, 900);
  // the same job, just another step of its form (?step=2) shouldn't start over; another job id should
  function jobIdChanged(a, b) {
    const ids = u => { try { const p = new URL(u); return ["currentJobId", "jk", "vjk", "jobId", "job_id", "id"].map(k => p.searchParams.get(k)).filter(Boolean).join(",")
                       + "|" + (p.pathname.match(/\d{6,}/g) || []).join(","); } catch (e) { return ""; } };
    return ids(a) !== ids(b);
  }

  // ---- site pop-ups (LinkedIn Easy Apply, Workday, cookie walls…) lock everything outside them: the panel would show but
  // ignore clicks and typing. So while one is open the panel lives INSIDE it (it counts as part of the pop-up), shown in
  // the browser's top layer so it stays in the corner above everything; it moves back when the pop-up closes.
  const visibleBox = e => { const r = e.getBoundingClientRect(); return r.width > 200 && r.height > 150 && getComputedStyle(e).visibility !== "hidden"; };
  function openModal() {
    const native = [...document.querySelectorAll("dialog[open]")].filter(d => { try { return d.matches(":modal"); } catch (e) { return false; } });
    if (native.length) return native[native.length - 1];
    const aria = [...document.querySelectorAll('[aria-modal="true"], [role="dialog"], [role="alertdialog"]')]
      .filter(e => !host.contains(e) && e !== host && visibleBox(e));
    return aria.length ? aria[aria.length - 1] : null;
  }
  function inTopLayer(on) {
    if (!host.showPopover) return;
    try {
      if (on) {
        if (!host.hasAttribute("popover")) {
          host.setAttribute("popover", "manual");
          host.style.cssText += ";inset:auto;right:18px;bottom:18px;margin:0;padding:0;border:0;background:transparent;overflow:visible;width:auto;height:auto;color:inherit";
        }
        if (host.matches(":popover-open")) host.hidePopover();
        host.showPopover();                                    // re-show: lands above the pop-up that just opened
      } else if (host.hasAttribute("popover")) {
        if (host.matches(":popover-open")) host.hidePopover();
        host.removeAttribute("popover");
      }
    } catch (e) { /* older Chrome: still works inside the pop-up, just without the top layer */ }
  }
  let hostHome = null;
  function placeHost() {
    if (!host) return;
    const m = openModal();
    const target = m || document.documentElement;
    if (host.parentNode !== target || !host.isConnected) {
      target.appendChild(host);                                // a moved node keeps its shadow root and state
      inTopLayer(!!m);
    } else if (m && host.hasAttribute("popover") && !host.matches(":popover-open")) inTopLayer(true);
    hostHome = m;
  }
  function watchModals() {
    let t = null;
    const check = () => { clearTimeout(t); t = setTimeout(placeHost, 120); };
    new MutationObserver(check).observe(document.documentElement, {childList: true, subtree: true, attributes: true,
      attributeFilter: ["open", "aria-modal", "role", "class", "style", "hidden"]});
    document.addEventListener("close", check, true);           // native <dialog> closed
    placeHost();
  }

  // ✨ answers you typed on this page that aren't saved yet — each with a Save button (also saved by themselves on Submit/Next)
  async function showNew() {
    if (!root) return;
    if (!fields.length) collect(); else collect();
    const items = learnItems();
    const box = root.getElementById("newans");
    if (!items.length) { box.innerHTML = ""; return; }
    let r; try { r = await api("/api/ext/learn", {url: location.href, items, dry: true}); } catch (e) { return; }
    const fresh = r.items.filter(x => x.status === "new" || x.status === "changed");
    const known = r.items.filter(x => x.status === "known").length, skip = r.items.filter(x => x.status === "skip");
    if (!fresh.length && !skip.length) { box.innerHTML = known ? `<div class="hint" style="margin:6px 0">✓ Everything you typed here is already saved.</div>` : ""; return; }
    box.innerHTML = `<details class="sec" ${fresh.length ? "open" : ""}><summary>✨ New answers to save<span class="n">${fresh.length}</span></summary>
      ${fresh.map((x, i) => `<div class="need"><b>${x.label.replace(/</g, "&lt;")}</b><div class="row" style="margin:4px 0;align-items:center">
         <span style="flex:1;font-weight:700">${(x.value || "").replace(/</g, "&lt;")}</span><button class="btn mini" data-sv="${i}">💾 Save</button></div>
         <div class="hint" style="margin:0">${x.status === "changed" ? x.why.replace(/</g, "&lt;") + " — saving replaces it" : "fills by itself on your next forms"}</div></div>`).join("")}
      ${fresh.length > 1 ? `<div class="row"><button class="btn primary mini" id="svall">💾 Save all ${fresh.length}</button></div>` : ""}
      ${known ? `<div class="hint">✓ ${known} already saved</div>` : ""}
      ${skip.map(x => `<div class="hint">🔒 ${x.label.replace(/</g, "&lt;").slice(0, 60)} — ${x.why.replace(/</g, "&lt;")}</div>`).join("")}</details>`;
    const save = async list => {
      const res = await api("/api/ext/learn", {url: location.href, items: list.map(x => ({label: x.label, value: x.value, kind: "text"}))}).catch(() => null);
      list.forEach(x => { const f = fields.find(y => y.label === x.label); if (f) filledByUs.set(f.key, x.value); });
      return res;
    };
    box.querySelectorAll("[data-sv]").forEach(b => b.onclick = async () => {
      const x = fresh[b.dataset.sv];
      if (await save([x])) { b.closest(".need").innerHTML = `<b>${x.label.replace(/</g, "&lt;")}</b>✓ Saved — fills by itself next time`;
        out(`<div class="res">💾 Saved “${x.label.replace(/</g, "&lt;").slice(0, 50)}” — it fills by itself on your next forms.</div>`, true); } });
    const all = root.getElementById("svall"); if (all) all.onclick = async () => { if (await save(fresh)) showNew().then(() => {
      box.insertAdjacentHTML("afterbegin", `<div class="res">💾 Saved ${fresh.length} answers for your next applications.</div>`); }); };
  }
  // keep the list current while you type (only while the panel is open)
  document.addEventListener("change", ev => {
    if (!root || !root.getElementById("panel").classList.contains("open") || (host && host.contains(ev.target))) return;
    clearTimeout(showNew._t); showNew._t = setTimeout(showNew, 900);
  }, true);

  const out = (html, append) => { const o = root.getElementById("out"); o.innerHTML = append ? html + o.innerHTML : html; };
  function openPanel() { ui(); root.getElementById("panel").classList.add("open"); onOpen(); }
  // 🤖 everything about you + the questions still open → clipboard, for Claude in Chrome to finish the form
  async function copyForClaude() {
    const b = root.getElementById("toClaude"), was = b.textContent;
    b.disabled = true; b.textContent = "Copying…";
    try {
      const left = (total && total.need || []).map(n => n.label).filter(Boolean);
      const r = await api("/api/ext/claude-brief", {url: location.href, leftovers: left});
      let ok = false;
      try { await navigator.clipboard.writeText(r.text); ok = true; } catch (e) {
        const t = document.createElement("textarea"); t.value = r.text; t.style.cssText = "position:fixed;left:-9999px";
        document.body.appendChild(t); t.select(); ok = document.execCommand("copy"); t.remove();
      }
      out(ok ? `<div class="res">📋 Copied for Claude. Open <b>Claude in Chrome</b> (side panel), paste it and send — Claude fills the rest of this form and stops before Submit.</div>`
             : `<div class="err">Couldn't copy — open 127.0.0.1:8765/claude and copy it there.</div>`, true);
    } catch (e) { out(`<div class="err">⚠️ ${e.message}</div>`, true); }
    b.disabled = false; b.textContent = was;
  }
  // 🎯 the job ad in this tab → Resume Matcher tailors a CV + letter (you check title/company, then press the button)
  function openTailor() {
    ui(); root.getElementById("panel").classList.add("open");
    prepCard("");
    const box = root.getElementById("prep").querySelector(":scope > details");
    if (box) { box.open = true; box.scrollIntoView({block: "nearest"}); }
    const t = root.getElementById("pTitle"); if (t && !t.value.trim()) t.focus();
  }
  // opening the panel on a job ad you found yourself (not one Job Agent knows): offer the CV + letter right away
  async function onOpen() {
    if (!root.getElementById("kit").innerHTML) await showKit(null).catch(() => {});
    else refreshKit();
    if (root.getElementById("prep").childElementCount || (kitCache && kitCache.job && !kitCache.job.pinned) || (lastJob && !lastJob.pinned)) return;
    const j = detectJob(), jobish = /job|stelle|position|karriere|career|vacanc|bewerb|apply|opening/i.test(location.href + " " + document.title);
    if (j.auto || (jobish && j.title)) prepCard("");          // folded unless the page clearly describes one job
  }

  async function runFill() {
    openPanel();
    const b = root.getElementById("fill"); b.disabled = true; b.textContent = "Filling…";
    total = {filled: 0, attached: [], need: [], agent: [], conflicts: []}; notTaken = []; agentError = "";
    root.getElementById("work").innerHTML = "";
    out(`<div class="res">⏳ Filling…</div>`);
    send({type: "frame-fill", data: {topUrl: location.href}});   // forms inside iframes fill themselves
    try { const r = await fillHere(location.href); panelResult(r); }
    catch (e) { out(`<div class="err">⚠️ ${e.message}</div>`); }
    showKit(notTaken.length ? notTaken : null);
    showNew();
    b.disabled = false; b.textContent = "✨ Fill again";
  }
  // ---------------------------------------------------------------- 💬 chat: "fill this field with…", "make a document…"
  let lastFocus = null, chatHist = [], chatBusy = false;
  document.addEventListener("focusin", ev => {          // "this field" = the last form field you clicked (not the panel)
    if (host && host.contains(ev.target)) return;
    if (ev.target && ev.target.matches && ev.target.matches("input, textarea, select")) lastFocus = ev.target;
  }, true);
  const esc = t => String(t ?? "").replace(/[&<>]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;"})[c]);
  function currentValue(f) {
    const e = els.get(f.key); if (!e) return "";
    if (f.type === "radio") { const i = e.findIndex(x => x.checked); return i >= 0 ? f.options[i] : ""; }
    if (f.type === "checkbox") return e.checked ? "yes" : "no";
    if (f.type === "file") return hasUpload(e) ? (e.files && e.files.length ? [...e.files].map(x => x.name).join(", ") : "a file is already there") : "";
    if (f.type === "password") return e.value ? "(filled)" : "";
    if (f.type === "select") return isEmpty(e) ? "" : clean(e.options[e.selectedIndex].text);
    return (e.value || "").slice(0, 300);
  }
  // you asked for it, so this may replace what's there (unlike ✨ Fill, which only fills empty fields)
  async function forceApply(f, v) {
    const e = els.get(f.key); if (!e) return false;
    if (f.type === "radio") { const r = e[f.options.findIndex(o => o === v)]; if (!r) return false; (r.closest("label") || r).click(); if (!r.checked) r.click(); return r.checked; }
    if (f.type === "checkbox") { const want = v === "yes"; if (e.checked !== want) (e.closest("label") || e).click(); return e.checked === want; }
    if (f.type === "select") { const o = [...e.options].find(o => clean(o.text) === v); if (!o) return false;
      e.value = o.value; e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true})); return true; }
    setText(e, v);
    if (f.combo) { await new Promise(r => setTimeout(r, 450));
      const opts = [...document.querySelectorAll("[role=option]")].filter(vis);
      const hit = opts.find(o => clean(o.innerText).toLowerCase() === v.toLowerCase()) || opts.find(o => clean(o.innerText).toLowerCase().includes(v.toLowerCase()));
      if (hit) hit.click(); }
    return true;
  }
  async function attachInto(f, spec) {
    const e = els.get(f.key); if (!e) return false;
    const file = await fileFor(spec), before = clean(document.body?.innerText);
    const dt = new DataTransfer(); dt.items.add(file);
    e.files = dt.files; e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true}));
    if (await taken([file.name], before)) return true;
    dropOn(dropZone(e), [file]); return taken([file.name], before);
  }
  function bubble(role, html) {
    const box = root.getElementById("msgs"), d = document.createElement("div");
    d.className = "m " + role; d.innerHTML = html; box.appendChild(d); box.scrollTop = box.scrollHeight; return d;
  }
  function docChip(spec) {
    const c = document.createElement("div"); c.className = "chip"; c.draggable = true; c.title = "Click to put it in the upload box, drag it, or ⬇ download";
    c.innerHTML = `<span>⠿ ${esc(spec.label)}</span><button class="btn mini" data-dl title="Save to Downloads">⬇</button>`;
    c.ondragstart = ev => dragFile(ev, spec, c.querySelector("span"));
    c.onclick = async ev => {
      if (ev.target.closest("[data-dl]")) { ev.stopPropagation();
        try { const file = await fileFor(spec), a = document.createElement("a"); a.href = URL.createObjectURL(file); a.download = file.name;
          document.documentElement.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 60000); ev.target.textContent = "✓"; }
        catch (e) { ev.target.textContent = "⚠️"; }
        return; }
      putIn(spec, c);
    };
    return c;
  }
  async function sendChat() {
    const q = root.getElementById("q"), msg = q.value.trim();
    if (!msg || chatBusy) { if (!msg) q.focus(); return; }
    chatBusy = true; q.value = ""; q.style.height = "auto"; root.getElementById("sugg").style.display = "none";
    bubble("you", esc(msg));
    const wait = bubble("agent", `<span class="dots"><span></span><span></span><span></span></span>`);
    collect();
    let focused = null;
    for (const [k, e] of els) if (e === lastFocus || (Array.isArray(e) && e.includes(lastFocus))) { focused = k; break; }
    let r;
    try {
      r = await api("/api/ext/chat", {message: msg, url: location.href, alt_url: document.referrer || "", title: document.title,
        text: clean(document.body?.innerText).slice(0, 6000), focused, history: chatHist.slice(-8),
        fields: fields.map(f => ({...f, value: currentValue(f)}))});
    } catch (e) { r = {reply: "⚠️ " + e.message, actions: []}; }
    const did = [];
    for (const a of r.actions || []) {
      const f = fields.find(x => x.key === a.key), name = esc((f && (f.label || f.placeholder)) || "the field").slice(0, 60);
      try {
        if (a.type === "fill" && f && await forceApply(f, a.value)) { filledByUs.set(f.key, a.value); mark(els.get(f.key)); did.push(`✓ Filled “${name}”`); }
        else if (a.type === "attach" && f) did.push(await attachInto(f, a.spec) ? `✓ Attached to “${name}”` : `⚠️ “${name}” didn't take it — drag the file below onto it`);
        else if (a.type === "saved") did.push(`💾 Saved “${esc(a.question).slice(0, 50)}” for your next forms`);
        else if (a.type === "prepare") { prepCard(""); const go = root.getElementById("pGo"), box = go && go.closest("details");
          if (box) box.open = true;
          if (go && root.getElementById("pTitle").value.trim()) { go.click(); did.push("🎯 Making your CV + letter — progress below (3–5 min)"); }
          else did.push("🎯 Type the job title in “Make a CV + letter” below, then press the button"); }
        else if (a.type === "fill" && f) did.push(`⚠️ Couldn't fill “${name}”`);
      } catch (e) { did.push(`⚠️ ${esc(e.message)}`); }
    }
    wait.innerHTML = esc(r.reply || "Done.") + (did.length ? `<div class="did">${did.join("<br>")}</div>` : "");
    if (r.document) wait.appendChild(docChip(r.document));
    root.getElementById("msgs").scrollTop = 1e9;
    chatHist.push({role: "you", text: msg}, {role: "agent", text: (r.reply || "") + (did.length ? " [" + did.join("; ") + "]" : "")});
    chatBusy = false; q.focus();
  }
  let prepTimer = null;
  function prepCard(reason) {
    if (root.getElementById("prep").childElementCount) return;
    const j = detectJob();
    const box = document.createElement("details"); box.className = "sec"; box.open = !!j.auto;
    box.innerHTML = `<summary>🎯 Make a CV + letter for this job</summary>
      <div class="hint" style="margin:6px 0">${reason ? reason + " " : ""}Resume Matcher tailors them (3–5 min), then they're attached here.${j.auto ? " Job details found on the page." : ""}</div>
      <div class="need"><b>Job title</b><input id="pTitle" value="${(j.title || "").replace(/"/g, "&quot;")}"></div>
      <div class="need"><b>Company</b><input id="pCompany" value="${(j.company || "").replace(/"/g, "&quot;")}"></div>
      <div class="need"><b>Master CV</b><select id="pCv"><option value="auto">⚡ Auto — picking…</option>${Object.entries(CV_CHOICES).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select><div class="hint" id="pCvWhy" style="margin-top:3px"></div></div>
      <details class="need" id="pJdBox"><summary><b>Job description</b> <span class="hint" id="pJdInfo"></span></summary>
        <textarea id="pJd" rows="5" placeholder="The ad isn't on this page? Paste it here — or press 🔎 Find it online"></textarea>
        <div class="row" style="margin-top:4px"><button class="btn mini" id="pFind">🔎 Find it online</button></div><div id="pFound"></div></details>
      <div class="row"><button class="btn primary" id="pGo">✨ Make my CV + letter</button></div><div id="pOut"></div>`;
    root.getElementById("prep").replaceChildren(box);
    // the job description: from this page, pasted by you, or found online (you confirm) — the card says which
    const H = t => String(t ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"})[c]);
    const jdBox = root.getElementById("pJdBox"), jdArea = root.getElementById("pJd"), jdInfo = root.getElementById("pJdInfo");
    const pasted = () => { const p = jdArea.value.trim(); return p.length >= 150 ? p.slice(0, 20000) : ""; };
    const jdText = () => pasted() || jobTextOf(detectJob());
    const SRC = {site: "✅ read from the job board's job pane", schema: "✅ the page's own job data", learned: "🎓 read the way you taught it for this site",
                 page: "⚠️ guessed from the page"};
    let jdEl = null, reading = false, readToken = 0, autoSearched = false, found = null;
    const outline = el => {                      // 👁 show on the page what was read
      if (!el || !el.isConnected) return;
      const was = [el.style.outline, el.style.outlineOffset];
      el.scrollIntoView({block: "center", behavior: "smooth"});
      el.style.outline = "3px dashed #6b3ff0"; el.style.outlineOffset = "4px";
      setTimeout(() => { el.style.outline = was[0]; el.style.outlineOffset = was[1]; }, 5000);
    };
    const showJdInfo = () => {
      const jj = detectJob(), words = n => n.split(/\s+/).filter(Boolean).length;
      let label;
      if (reading && !pasted()) label = "🔎 Reading this job…";
      else if (pasted()) label = `${jdArea.dataset.src || "✅ pasted by you"} (${words(pasted())} words)`;
      else if (jj.auto) { label = `${SRC[jj.source] || "✅ found on this page"} (${words(jj.text)} words)`; jdEl = jj.el || jdEl; }
      else { label = "⚠️ no job ad found on this page — paste it or find it online"; jdBox.open = true; jdEl = null; }
      jdInfo.innerHTML = H(label) + (jdEl && jdEl.isConnected && !reading ? ` · <a href="#" id="pShow">👁 show</a>` : "");
      const sh = root.getElementById("pShow"); if (sh) sh.onclick = ev => { ev.preventDefault(); ev.stopPropagation(); outline(jdEl); };
    };
    // when this page alone doesn't say it: an embedded ad, the ad you viewed just before, or AI reading the page —
    // only once you open the card (no AI for pages you're not making a CV for)
    const readNow = async () => {
      const token = ++readToken, j0 = detectJob();
      if (j0.auto) { rememberAd(j0); showJdInfo(); return; }
      reading = true; showJdInfo();
      let r; try { r = await bestJob(); } catch (e) { r = j0; }
      if (token !== readToken || !box.isConnected) return;
      reading = false; found = r;
      for (const [id, v] of [["pTitle", r.title], ["pCompany", r.company]]) {
        const inp = root.getElementById(id); if (inp && !inp.dataset.edited && v && (!inp.value.trim() || r.source === "ai" || r.source === "frame")) inp.value = v;
      }
      if (r.text && ["frame", "carried", "ai"].includes(r.source) && !jdArea.value.trim()) {
        jdArea.value = r.text.slice(0, 20000);
        jdArea.dataset.src = r.source === "ai" ? `🧠 read by AI from this page${r.confidence === "low" ? " (not sure — check it)" : ""}`
          : r.source === "carried" ? `↪ from the ad you just viewed${r.from ? " on " + r.from : ""}` : "🧩 from the job ad embedded in this page";
        jdEl = r.el || null;
        if (r.source !== "carried") rememberAd({...r, auto: true});
      }
      showJdInfo(); suggest();
      const title = root.getElementById("pTitle").value.trim(), company = root.getElementById("pCompany").value.trim();
      if (!pasted() && !detectJob().auto && title && company && !autoSearched) {    // still nothing: look on the web by itself
        autoSearched = true; root.getElementById("pFound").innerHTML = `<div class="hint">Nothing on this page — searching the web for the ad by itself…</div>`;
        root.getElementById("pFind").click();
      }
    };
    jdArea.addEventListener("input", () => { delete jdArea.dataset.src; jdEl = null; showJdInfo(); });
    jdArea.addEventListener("change", () => suggest());
    root.getElementById("pFind").onclick = async () => {
      const fb = root.getElementById("pFind"), out = root.getElementById("pFound");
      const title = root.getElementById("pTitle").value.trim(), company = root.getElementById("pCompany").value.trim();
      if (!title || !company) { out.innerHTML = `<div class="err">Type the job title and company first.</div>`; return; }
      fb.disabled = true; fb.textContent = "🔎 Searching the web… (~20–40 s)"; out.innerHTML = "";
      let r; try { r = await api("/api/ext/find-jd", {title, company, location: detectJob().location || ""}); }
      catch (e) { r = {found: [], message: `Couldn't ask Job Agent: ${e.message}`}; }
      fb.disabled = false; fb.textContent = "🔎 Find it online";
      out.innerHTML = `<div class="hint" style="margin:6px 0">${H(r.message || "")}</div>` + (r.found || []).map((c, i) => {
        let host = ""; try { host = new URL(c.url).hostname.replace(/^www\./, ""); } catch (e) {}
        return `<div class="res" style="margin:6px 0"><b>${H(c.title)}</b> — ${H(c.company)}${c.location ? " · " + H(c.location) : ""}
          <div class="hint"><a href="${H(c.url)}" target="_blank" rel="noopener noreferrer">${H(host)}</a> · ${c.words} words</div>
          <div class="hint" style="max-height:90px;overflow:auto;margin:4px 0">${H(c.preview)}…</div>
          <button class="btn mini" data-use="${i}">✅ Use this ad</button></div>`; }).join("");
      out.querySelectorAll("[data-use]").forEach(b => b.onclick = () => {
        const c = r.found[+b.dataset.use]; let host = ""; try { host = new URL(c.url).hostname.replace(/^www\./, ""); } catch (e) {}
        jdArea.value = c.text; jdArea.dataset.src = `🌐 from ${host || "the web"}`; jdEl = null;
        out.innerHTML = `<div class="hint" style="margin:4px 0">✅ Using the ad from ${H(host)} — check or edit the text above.</div>`;
        showJdInfo(); suggest();
      });
    };
    // which master CV it would use — suggested automatically, yours to change (the choices are there even offline)
    const cvSel = root.getElementById("pCv");
    const suggest = () => api("/api/ext/cv-suggest", {title: root.getElementById("pTitle").value, text: jdText()}).then(sg => {
      const keep = cvSel.value;
      cvSel.innerHTML = `<option value="auto">⚡ Auto — ${sg.label.replace(/</g, "&lt;")}</option>` +
        Object.entries(sg.choices).map(([k, v]) => `<option value="${k}">${v.replace(/</g, "&lt;")}</option>`).join("");
      cvSel.value = [...cvSel.options].some(o => o.value === keep) ? keep : "auto";
      root.getElementById("pCvWhy").textContent = `Suggested because: ${sg.reason}`;
    }).catch(e => {
      cvSel.options[0].textContent = "⚡ Auto (picked when it's made)";
      root.getElementById("pCvWhy").textContent = `Couldn't ask Job Agent: ${e.message || e} — pick one yourself, or reload the page.`;
    });
    box._refresh = () => {                       // you clicked another job in the list (LinkedIn / Indeed side pane)
      if (prepTimer || !root.getElementById("pTitle")) return;   // a CV is being made / was made for the previous one
      const jj = detectJob();
      for (const [id, v] of [["pTitle", jj.title], ["pCompany", jj.company]]) {
        const inp = root.getElementById(id); if (inp && !inp.dataset.edited && v) inp.value = v;
      }
      root.getElementById("pOut").innerHTML = "";
      jdArea.value = ""; delete jdArea.dataset.src; root.getElementById("pFound").innerHTML = ""; jdBox.open = false;
      jdEl = null; autoSearched = false; found = null;
      showJdInfo();
      suggest();
      if (box.open) readNow();
    };
    showJdInfo();
    suggest();
    if (box.open) readNow();
    box.addEventListener("toggle", () => { if (box.open && !found && !reading) readNow(); });
    for (const id of ["pTitle", "pCompany"]) root.getElementById(id).addEventListener("input", e => { e.target.dataset.edited = "1"; });
    root.getElementById("pTitle").addEventListener("change", suggest);
    root.getElementById("pGo").onclick = async () => {
      const b = root.getElementById("pGo");
      for (const [id, what] of [["pTitle", "job title"], ["pCompany", "company"]]) {
        const inp = root.getElementById(id);
        inp.style.borderColor = "";
        if (!inp.value.trim()) {
          inp.style.borderColor = "#d33"; inp.focus();
          root.getElementById("pOut").innerHTML = `<div class="err">Type the ${what} first.</div>`;
          root.getElementById("pOut").scrollIntoView({block: "nearest"}); return;
        }
      }
      b.disabled = true; b.textContent = "Starting…";
      const jj = detectJob(), text = jdText();               // pasted / found ad, else the job on screen NOW
      if (!pasted() && !jj.auto && text.length < 300) {
        root.getElementById("pOut").innerHTML = `<div class="err">No job ad on this page — paste it under Job description, or press 🔎 Find it online.</div>`;
        jdBox.open = true; b.disabled = false; b.textContent = "✨ Make my CV + letter"; return;
      }
      // 🎓 this site needed help (you corrected the title/company, or AI read it) — you confirmed them by pressing Make: remember where it keeps them
      const edited = ["pTitle", "pCompany"].some(id => root.getElementById(id).dataset.edited);
      if (edited || ["ai", "page", "learned"].includes((found || jj).source))
        learnSite({title: root.getElementById("pTitle").value, company: root.getElementById("pCompany").value,
                   text: jdEl ? text : "", el: jdEl}).catch(() => {});
      let r;
      try { r = await api("/api/ext/prepare", {url: location.href, title: root.getElementById("pTitle").value, company: root.getElementById("pCompany").value,
                                              location: jj.location || (found && found.location) || "", text, base_cv: root.getElementById("pCv").value}); }
      catch (e) { root.getElementById("pOut").innerHTML = `<div class="err">⚠️ ${e.message}</div>`; root.getElementById("pOut").scrollIntoView({block: "nearest"}); b.disabled = false; b.textContent = "✨ Make my CV + letter"; return; }
      if (r.error) { root.getElementById("pOut").innerHTML = `<div class="err">⚠️ ${r.error}</div>`; root.getElementById("pOut").scrollIntoView({block: "nearest"}); b.disabled = false; b.textContent = "✨ Make my CV + letter"; return; }
      const started = Date.now();
      const clock = () => { const s = Math.round((Date.now() - started) / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
      b.textContent = `Working… ${clock()}`;
      const tick = setInterval(() => { if (b.isConnected && b.disabled) b.textContent = `Working… ${clock()}`; else clearInterval(tick); }, 1000);
      const poll = async () => {
        const st = await api(`/api/ext/prepare?key=${encodeURIComponent(r.key)}`).catch(() => null);
        if (!st) return;
        const steps = st.steps || [];
        if (st.status === "running") {
          // a clear checklist: what's done, what's happening now — the details are folded underneath
          const done = rx => steps.some(x => rx.test(x));
          const stages = [["Job saved in Job Agent", /^Job:/], ["Read the job ad", /Read the ad|Couldn't read the ad/],
                          ["Match score", /Match score|No match score/], ["Tailoring CV + letter in Resume Matcher (3–5 min)", /Quality check|busy or out of quota/],
                          ["Fact-check", /Quality check|busy or out of quota/]];
          const now = stages.findIndex(([, rx]) => !done(rx));
          root.getElementById("pOut").innerHTML = `<div class="res"><b>⏳ Not ready yet — ${clock()} so far.</b> I'll say ✅ here when the CV + letter are done.
            <div style="margin:6px 0 2px">${stages.map(([label], i) => `<div>${i < now || now < 0 ? "✅" : i === now ? "🔄" : "▫️"} ${label}</div>`).join("")}</div>
            <details><summary class="hint">Details</summary><div class="hint">${steps.map(x => x.replace(/</g, "&lt;")).join("<br>")}</div></details>
            <div class="hint" style="margin-top:4px">📎 “Your files” below are your general files — the new CV + letter are added there when ready.</div></div>`;
          return;
        }
        clearInterval(prepTimer); clearInterval(tick); prepTimer = null;
        root.getElementById("pOut").innerHTML = `<div class="res">${steps.map(x => x.replace(/</g, "&lt;")).join("<br>")}</div>`;
        if (st.status === "error" || st.status === "lost" || st.status === "none") { root.getElementById("pOut").innerHTML += `<div class="err">⚠️ ${(st.error || "Job Agent lost track of it — press Try again.").replace(/</g, "&lt;")}</div>`; b.disabled = false; b.textContent = "Try again"; return; }
        if (st.status === "waiting") {
          box.innerHTML = `<div class="res">⏳ Saved in Job Agent — but Resume Matcher's AI is busy or out of quota right now.
            Job Agent keeps trying by itself every few minutes; the CV + letter appear in <b>Review</b> when they're made
            (then tap ✨ Fill here). You don't need to click again.</div>`;
          return;
        }
        box.innerHTML = `<div class="res">✅ Your CV + cover letter for <b>${root.getElementById("pCompany")?.value || "this job"}</b> are ready${st.quality_ok === false ? " (check them — the fact-check flagged something; see Job Agent → Review)" : ""}.
          ${collect().length ? "Filling the form with them now…" : "Open the application form on this site — I'll attach them there (also saved in Job Agent → Review)."}
          <div class="hint" style="margin-top:4px">Took ${clock()}. They're now in 📎 Your files below.</div></div>`;
        box.open = true; box.scrollIntoView({block: "nearest"});
        loadKit(true).then(() => { if (root.getElementById("kit").innerHTML) showKit(null).catch(() => {}); }).catch(() => {});
        if (fields.length) runFill();
      };
      prepTimer = setInterval(poll, 5000); poll();
    };
  }
  function panelResult(r) {
    if (!r || !root) return;
    if (r.error) { out(`<div class="err">⚠️ ${r.error}</div>`, true); return; }
    if (r.learned != null) return;
    if (!r.count) { if (!total.filled && !total.need.length) { out(`<div class="res">No form here yet — open the application form, then tap ✨ Fill.</div>`); prepCard(""); } return; }
    total.filled += r.filled || 0; total.attached.push(...(r.attached || [])); total.need.push(...(r.need || []));
    total.agent = [...(total.agent || []), ...(r.agent || [])];
    total.conflicts = [...(total.conflicts || []), ...(r.conflicts || [])];
    if (r.job && r.job.pinned) { root.getElementById("who").textContent = `📌 Files for ${r.job.company} — ${r.job.title} (carried over · ↺ to stop)`;
                                 prepCard("Using the CV + letter you made for another job."); }
    else if (r.job) root.getElementById("who").textContent = `${r.job.company} — ${r.job.title}`;
    else { root.getElementById("who").textContent = `Not a saved job — using your profile${r.cv ? " and base CV" : ""}.`;
           prepCard("Your general CV is attached right now."); }
    const need = total.need, e = s => String(s).replace(/</g, "&lt;");
    const parts = [`✅ ${total.filled} filled`, total.attached.length && `📎 ${total.attached.length} attached`,
                   total.agent.length && `🧠 ${total.agent.length} by the agent`, need.length && `✍️ ${need.length} for you`,
                   (total.conflicts || []).length && `✋ ${total.conflicts.length} already filled — overwrite?`].filter(Boolean);
    out(`<div class="res">${parts.join(" · ")}<br>${notTaken.length ? `⚠️ The upload box didn't take ${notTaken.length > 1 ? "the files" : "the file"} — use <b>📎 Your files</b> below.`
        : need.length ? "Answer the rest below — saved for next time." : total.agent.length ? "Check the yellow fields, then press Submit."
        : !total.filled && !total.attached.length && !(total.conflicts || []).length ? "No application form to fill on this page — open the application form (or Easy Apply), then press ✨ Fill."
        : "🎉 Nothing left — check it and press Submit."}</div>`
      + (agentError ? `<div class="why" style="margin:4px 0">⚠️ ${e(agentError)}</div>` : ""));
    const ov = total.conflicts || [];
    root.getElementById("work").innerHTML =
      (ov.length ? `<details class="sec" open id="ovbox"><summary>✋ Already filled — overwrite?<span class="n">${ov.length}</span></summary>
          <div class="hint" style="margin:6px 0">These already had something (from you or the site), so I left them alone. Replace the ticked ones with your Job Agent answers?</div>
          ${ov.map((c, i) => `<label class="need" style="display:flex;gap:8px;align-items:flex-start;cursor:pointer"><input type="checkbox" data-ov="${i}" checked style="width:auto;margin-top:3px">
            <span style="flex:1"><b>${e(c.label)}</b><span class="hint" style="display:block">Now: ${e(String(c.now).slice(0, 120))}</span>
            <span style="display:block;font-weight:700">→ ${e(String(c.mine).slice(0, 160))}</span></span></label>`).join("")}
          <div class="row"><button class="btn primary mini" id="ovyes">Yes, overwrite</button><button class="btn mini" id="ovno">No, keep them</button></div></details>` : "")
      + (need.length ? `<details class="sec" open><summary>✍️ Needs you<span class="n">${need.length}</span></summary>` +
        need.map((n, i) => `<div class="need"><b>${e(n.label)}</b>${n.en ? `<div class="hint" style="margin:-2px 0 3px">🌐 ${e(n.en)}</div>` : ""}${n.why ? `<div class="why">${e(n.why)}</div>` : ""}
          ${n.type === "trap" ? `<button class="btn mini" data-empty="${i}">🧹 Empty it</button>` :
            !n.top || ["file", "password", "checkbox"].includes(n.type) ? `<button class="btn mini" data-show="${i}">👀 Show me</button>` :
            n.type === "select" || n.type === "radio" ? `<div class="row"><select data-in="${i}"><option value="">— choose —</option>${(n.options || []).map((o, k) => /^\s*(-+|please|select|choose|bitte|wählen|auswählen)/i.test(o) ? "" : `<option value="${e(o)}">${e(o)}${n.options_en && n.options_en[k] ? ` — ${e(n.options_en[k])}` : ""}</option>`).join("")}</select><button class="btn mini" data-put="${i}">Put in</button></div>` :
            `<div class="row"><input data-in="${i}" placeholder="Your answer"><button class="btn mini" data-put="${i}">Put in</button></div>`}</div>`).join("") + `</details>` : "")
      + (total.agent.length ? `<details class="sec" ${need.length ? "" : "open"}><summary>🧠 Agent wrote<span class="n">${total.agent.length}</span></summary>
          <div class="hint" style="margin:6px 0">From your CV, profile and past answers — ✍️ written for you, 🤔 best guess: check those. Change anything that isn't right; your edits are learned.</div>
          ${total.agent.map(a => `<div class="need"><b>${e(a.label)}</b>${a.en ? `<div class="hint" style="margin:-2px 0 3px">🌐 ${e(a.en)}</div>` : ""}<div style="font-weight:600;white-space:pre-wrap">${a.kind === "draft" ? "✍️ " : a.kind === "guess" ? "🤔 " : ""}${e(a.value).slice(0, 400)}</div>${a.kind === "guess" && a.why ? `<div class="hint">${e(a.why)}</div>` : ""}</div>`).join("")}</details>` : "");
    const ovyes = root.getElementById("ovyes");
    if (ovyes) {
      ovyes.onclick = async () => {
        ovyes.disabled = true; ovyes.textContent = "Overwriting…";
        let done = 0, kept = 0;
        for (const box of root.querySelectorAll("[data-ov]")) {
          const c = ov[box.dataset.ov], f = fields.find(x => x.key === c.key);
          if (!box.checked || !f) { kept++; continue; }
          try {
            if (c.spec ? await attachInto(f, c.spec) : await forceApply(f, c.mine)) { done++; if (!c.spec) { filledByUs.set(f.key, c.mine); mark(els.get(f.key)); } }
          } catch (err) { /* left as it was */ }
        }
        root.getElementById("ovbox").innerHTML = `<summary>✋ Already filled</summary><div class="res">✓ Overwrote ${done}${kept ? ` · kept ${kept} as they were` : ""}.</div>`;
        total.conflicts = [];
      };
      root.getElementById("ovno").onclick = () => {
        root.getElementById("ovbox").innerHTML = `<summary>✋ Already filled</summary><div class="res">✓ Kept your ${ov.length} existing answer${ov.length > 1 ? "s" : ""} — nothing changed.</div>`;
        total.conflicts = [];
      };
    }
    root.querySelectorAll("[data-show]").forEach(x => x.onclick = () => {
      const n = need[x.dataset.show], e = els.get(n.key); const el = Array.isArray(e) ? e[0] : e;
      if (el) { (el.closest("label") || el).scrollIntoView({behavior: "smooth", block: "center"}); el.style.outline = "3px solid #ff8a00"; setTimeout(() => el.style.outline = "", 4000); }
    });
    root.querySelectorAll("[data-empty]").forEach(x => x.onclick = () => {
      const e = els.get(need[x.dataset.empty].key); if (e && !Array.isArray(e)) setText(e, "");
      x.closest(".need").innerHTML = `<b>${need[x.dataset.empty].label.replace(/</g, "&lt;")}</b>✓ Emptied — leave it like that`;
    });
    root.querySelectorAll("[data-put]").forEach(x => x.onclick = async () => {
      const n = need[x.dataset.put], v = root.querySelector(`[data-in="${x.dataset.put}"]`).value.trim(); if (!v) return;
      const f = fields.find(y => y.key === n.key);
      if (f && await apply(f, v)) {
        await api("/api/ext/learn", {url: location.href, items: [{label: f.label, value: v, kind: f.type}]}).catch(() => {});
        filledByUs.set(f.key, v); x.closest(".need").innerHTML = `<b>${n.label.replace(/</g, "&lt;")}</b>✓ Put in and saved for next time`;
      } else x.textContent = "Couldn't — type it in the form";
    });
  }

  // opened from Job Agent (🧩 Open in Chrome)? Then fill by itself with that job's files — and again on each next step
  const formCount = () => document.querySelectorAll("input:not([type=hidden]):not([type=search]), textarea, select").length;
  const hasAtsFrame = () => [...document.querySelectorAll("iframe")].some(f => /greenhouse|lever|workable|ashby|personio|smartrecruiters|recruitee|join\.com|softgarden|successfactors|myworkday|bamboohr|teamtailor|jobylon|onlyfy|dvinci|rexx|umantis|taleo|icims/i.test(f.src || ""));
  if (!PAGE) api(`/api/ext/expected?url=${encodeURIComponent(location.href)}&alt=${encodeURIComponent(document.referrer || "")}` +
      `&t=${encodeURIComponent((document.title + " " + clean(document.body?.innerText).slice(0, 1500)).slice(0, 1800))}`).then(r => {
    if (!r || !r.job) return;
    ui(); openPanel();
    root.getElementById("who").textContent = `Opened from Job Agent: ${r.job.company} — ${r.job.title}`;
    let lastFill = 0, lastCount = 0, busy = false;
    const tryFill = async () => {
      const n = formCount();
      if (busy || (n < 3 && !hasAtsFrame()) || Date.now() - lastFill < 3000 || Math.abs(n - lastCount) < 3) return;
      busy = true; lastCount = n; lastFill = Date.now();
      await runFill(); busy = false;
    };
    tryFill();
    const mo = new MutationObserver(() => { clearTimeout(mo._t); mo._t = setTimeout(tryFill, 1200); });
    mo.observe(document.documentElement, {childList: true, subtree: true});
    setTimeout(() => mo.disconnect(), 30 * 60 * 1000);
  }).catch(() => {});

  // show the Pip button only on pages that look like forms (or embed one), unless you've hidden it
  window.__jobAgentOpen = () => { openPanel(); };
  if (PAGE) { openPanel(); const j = detectJob(); if (j.auto && collect().length < 3) prepCard(""); }
  (PAGE ? Promise.resolve({}) : chrome.storage.local.get(["hideButton"])).then(({hideButton}) => {
    if (hideButton) return;
    const looksLikeForm = () => document.querySelectorAll("input:not([type=hidden]):not([type=search]), textarea, select").length >= 3 ||
      [...document.querySelectorAll("iframe")].some(f => /greenhouse|lever|workable|ashby|personio|smartrecruiters|recruitee|join\.com|softgarden|successfactors|myworkday|bamboohr|teamtailor|jobylon|onlyfy|dvinci|rexx|umantis|taleo|icims/i.test(f.src || ""));
    const ownApp = (["127.0.0.1", "localhost"].includes(location.hostname) && location.port === "8765") ||
      document.querySelector('meta[name="apple-mobile-web-app-title"][content="Job Agent"]') || document.title === "Fill form";
    if (ownApp) return;   // not on Job Agent's own pages
    const hasUpload = () => [...document.querySelectorAll("input[type=file]")].some(i => !isAutofillBox(i)) || !!uploadTrigger();
    const trayCheck = () => { if (hasUpload()) { ui(); showTray(); return true; } return false; };
    if (!trayCheck()) { const mt = new MutationObserver(() => { clearTimeout(mt._t); mt._t = setTimeout(() => { if (trayCheck()) mt.disconnect(); }, 800); });
      mt.observe(document.documentElement, {childList: true, subtree: true}); setTimeout(() => mt.disconnect(), 10 * 60 * 1000); }
    const check = () => { if (looksLikeForm() || detectJob().auto) { ui(); return true; } return false; };
    if (!check()) { const mo = new MutationObserver(() => { if (check()) mo.disconnect(); }); mo.observe(document.documentElement, {childList: true, subtree: true});
      setTimeout(() => mo.disconnect(), 60000); }
  });
})();
