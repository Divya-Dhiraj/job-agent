(() => {
  const B = "__BASE__", T = "__TOKEN__";
  if (window.__jaFill) { window.__jaFill.remove(); }
  const norm = s => String(s || "").toLowerCase().replace(/[^a-z0-9äöüß]+/g, " ").trim();
  const words = s => new Set(norm(s).split(" ").filter(w => w.length > 2));
  const sim = (a, b) => { const A = words(a), Bw = words(b); if (!A.size || !Bw.size) return 0;
    let n = 0; A.forEach(w => { if (Bw.has(w)) n++; }); return n / Math.max(A.size, Bw.size); };
  const txt = e => (e && e.innerText ? e.innerText : "").replace(/\s+/g, " ").trim();
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  function labelOf(e) {
    const byFor = e.id && document.querySelector(`label[for="${CSS.escape(e.id)}"]`);
    if (byFor && txt(byFor)) return txt(byFor);
    const lb = e.getAttribute("aria-labelledby");
    if (lb) { const t = lb.split(" ").map(i => txt(document.getElementById(i))).join(" ").trim(); if (t) return t; }
    const own = e.closest("label"); if (own && txt(own)) return txt(own);
    let n = e.parentElement;
    for (let i = 0; i < 5 && n; i++, n = n.parentElement) {
      const c = [...n.querySelectorAll("label, legend")].filter(x => !x.contains(e) && txt(x) &&
        (x.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
      if (c.length) return txt(c[c.length - 1]);
    }
    return e.getAttribute("aria-label") || e.placeholder || e.name || "";
  }
  const clean = l => l.replace(/\s*\*\s*:?\s*$/, "").replace(/:\s*$/, "").trim();
  function setVal(e, v) {
    const proto = e.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(e, v);
    ["input", "change", "blur"].forEach(t => e.dispatchEvent(new Event(t, {bubbles: true})));
  }
  function pickOption(sel, v) {
    const o = [...sel.options].find(o => norm(o.text) === norm(v)) ||
              [...sel.options].find(o => norm(v) && norm(o.text).includes(norm(v))) ||
              [...sel.options].find(o => sim(o.text, v) >= 0.6);
    if (!o) return false;
    sel.value = o.value; sel.dispatchEvent(new Event("input", {bubbles: true})); sel.dispatchEvent(new Event("change", {bubbles: true}));
    return true;
  }
  function answerFor(label, d) {
    const L = clean(label), n = norm(L);
    for (const [q, a] of Object.entries(d.saved)) if (norm(q) === n) return a;
    for (const [rx, v] of d.fields) { try { if (new RegExp(rx, "i").test(L)) return v; } catch (e) {} }
    let best = null, bs = 0;
    for (const [q, a] of Object.entries(d.saved)) { const s = sim(q, L); if (s > bs) { bs = s; best = a; } }
    return bs >= 0.85 ? best : null;
  }
  function suggestionsFor(label, d, options) {
    const L = clean(label);
    const known = Object.entries(d.saved).map(([q, a]) => [sim(q, L), a]).filter(x => x[0] >= 0.5)
      .sort((a, b) => b[0] - a[0]).map(x => x[1]);
    for (const [rx, v] of d.fields) { try { if (new RegExp(rx, "i").test(L)) known.unshift(v); } catch (e) {} }
    let out = options && options.length ? options.slice().sort((a, b) =>
      Math.max(0, ...known.map(k => sim(k, b))) - Math.max(0, ...known.map(k => sim(k, a)))) : known;
    return [...new Set(out)].slice(0, 4);
  }
  function questionOf(radios) {
    const rg = radios[0].closest("[aria-labelledby]");
    if (rg) { const t = rg.getAttribute("aria-labelledby").split(" ").map(i => txt(document.getElementById(i))).join(" ").trim(); if (t) return t; }
    const fs = radios[0].closest("fieldset"); if (fs && fs.querySelector("legend")) return txt(fs.querySelector("legend"));
    let box = radios[0].parentElement; while (box && !radios.every(r => box.contains(r))) box = box.parentElement;
    for (let n = box; n && n !== document.body; n = n.parentElement) {
      const c = [...n.querySelectorAll("legend, label, p, span, div, h3, h4")].filter(x => !x.querySelector("input") &&
        txt(x).length > 3 && (x.compareDocumentPosition(radios[0]) & Node.DOCUMENT_POSITION_FOLLOWING));
      if (c.length) return txt(c[c.length - 1]);
    }
    return radios[0].name || "";
  }
  const optLabel = r => { const l = r.closest("label") || (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`));
    if (l) return txt(l); let n = r; for (let i = 0; i < 3 && n; i++, n = n.parentElement) {
      const s = n.nextElementSibling; if (s && s.tagName === "LABEL") return txt(s); }
    return r.getAttribute("aria-label") || r.value; };
  const required = e => e.required || e.getAttribute("aria-required") === "true" || /\*\s*:?\s*$/.test(labelOf(e));

  function fill(d) {
    let filled = 0; const todo = [];
    for (const e of document.querySelectorAll("input, textarea, select")) {
      const t = (e.type || "").toLowerCase();
      if (["hidden", "submit", "button", "reset", "image", "file", "password", "checkbox", "radio"].includes(t) || !vis(e)) continue;
      const label = labelOf(e);
      if (e.tagName === "SELECT") {
        if (e.selectedIndex > 0 && !/select|bitte|please|wählen/i.test(e.options[e.selectedIndex].text)) continue;
        const v = answerFor(label, d);
        if (v && pickOption(e, v)) { filled++; continue; }
        if (required(e)) todo.push({label, el: e, kind: "choice", options: [...e.options].map(o => o.text.trim())
          .filter(o => o && !/^(-+|select|bitte|please|choose|wählen)/i.test(o))});
        continue;
      }
      if (e.value) continue;
      const v = answerFor(label, d);
      if (v) { setVal(e, v); filled++; } else if (required(e)) todo.push({label, el: e, kind: "text"});
    }
    const groups = {};
    document.querySelectorAll("input[type=radio]").forEach(r => { if (vis(r)) (groups[r.name || Math.random()] ||= []).push(r); });
    for (const radios of Object.values(groups)) {
      if (radios.some(r => r.checked)) continue;
      const q = questionOf(radios), opts = radios.map(optLabel), v = answerFor(q, d);
      const i = v ? opts.findIndex(o => norm(o) === norm(v) || norm(o).startsWith(norm(v)) || sim(o, v) >= 0.6) : -1;
      if (i >= 0) { radios[i].click(); filled++; }
      else todo.push({label: q, radios, kind: "choice", options: opts});
    }
    return {filled, todo};
  }

  function panel(d, res) {
    const host = document.createElement("div"); window.__jaFill = host;
    host.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:2147483647";
    const root = host.attachShadow({mode: "open"}); document.body.appendChild(host);
    const h = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    const job = d.job ? `${h(d.job.title)} @ ${h(d.job.company)}` : "general answers";
    root.innerHTML = `<style>
      .p{font:14px/1.4 -apple-system,Roboto,sans-serif;background:#fff;color:#16181d;border-top:1px solid #ddd;box-shadow:0 -4px 16px #0002;
         max-height:55vh;overflow:auto;padding:10px 14px calc(10px + env(safe-area-inset-bottom))}
      .r{display:flex;gap:8px;align-items:center} .r b{flex:1} .m{color:#5f6672;font-size:12px}
      .c{display:inline-block;border:1px solid #ccd;background:#eef1f6;border-radius:16px;padding:6px 10px;margin:4px 4px 0 0;font:inherit;max-width:100%;
         overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:inherit;text-decoration:none}
      .c.a{border-color:#2b5ce6;font-weight:600} .q{margin-top:8px;padding-top:8px;border-top:1px solid #eee}
      button{cursor:pointer} .x{border:0;background:none;font-size:20px}</style>
      <div class="p"><div class="r"><b>✅ ${res.filled} filled · ${job}</b><button class="x" id="x">✕</button></div>
      ${d.apps && d.apps.length > 1 ? `<div class="m">Other job? <select id="app">${d.apps.map(a => `<option value="${a.id}" ${d.job && a.id === d.job.app_id ? "selected" : ""}>${h(a.company)} – ${h(a.title).slice(0, 40)}</option>`).join("")}</select></div>` : ""}
      ${d.files && (d.files.cv || d.files.letter) ? `<div class="m" style="margin-top:6px">Upload fields: tap the field, choose the file from Downloads.
        ${d.files.cv ? `<a class="c" href="${d.files.cv}" target="_blank">📄 Download CV</a>` : ""}${d.files.letter ? `<a class="c" href="${d.files.letter}" target="_blank">✉️ Download letter</a>` : ""}</div>` : ""}
      <div id="todo"></div>
      ${Object.keys(d.copy || {}).length ? `<div class="q"><div class="m">Answers for this job (tap to copy)</div>${Object.entries(d.copy).map(([q, a], i) =>
        `<button class="c" data-cp="${i}" title="${h(q)}">📋 ${h(q).slice(0, 38)}</button>`).join("")}</div>` : ""}</div>`;
    const todoEl = root.getElementById("todo");
    const render = () => {
      const left = res.todo.filter(t => t.el ? !t.el.value || (t.el.tagName === "SELECT" && t.el.selectedIndex <= 0) : !t.radios.some(r => r.checked));
      todoEl.innerHTML = left.length ? `<div class="q"><b>${left.length} still empty</b>` + left.map((t, i) => `<div class="q"><div>${h(clean(t.label))}</div>` +
        suggestionsFor(t.label, d, t.options).map((v, j) => `<button class="c ${j ? "" : "a"}" data-t="${res.todo.indexOf(t)}" data-v="${h(v)}">${h(v)}</button>`).join("") +
        `<button class="c" data-go="${res.todo.indexOf(t)}">✏️ Go to field</button></div>`).join("") + "</div>" : `<div class="q m">Nothing required left that I can see. Check the page and press its Submit yourself.</div>`;
      todoEl.querySelectorAll("[data-v]").forEach(b => b.onclick = () => { const t = res.todo[b.dataset.t], v = b.dataset.v;
        if (t.el && t.el.tagName === "SELECT") pickOption(t.el, v); else if (t.el) setVal(t.el, v);
        else { const i = t.options.findIndex(o => o === v); if (i >= 0) t.radios[i].click(); }
        try { fetch(`${B}/api/fill/remember?t=${T}&q=${encodeURIComponent(clean(t.label))}&a=${encodeURIComponent(v)}`, {mode: "no-cors"}); } catch (e) {}
        render(); });
      todoEl.querySelectorAll("[data-go]").forEach(b => b.onclick = () => { const t = res.todo[b.dataset.go]; const el = t.el || t.radios[0];
        host.style.display = "none"; el.scrollIntoView({block: "center"}); el.focus(); setTimeout(() => host.style.display = "", 6000); });
    };
    render();
    root.getElementById("x").onclick = () => host.remove();
    const sel = root.getElementById("app");
    if (sel) sel.onchange = () => { host.remove(); load(`&app=${sel.value}`); };
    const copies = Object.values(d.copy || {});
    root.querySelectorAll("[data-cp]").forEach(b => b.onclick = () => { navigator.clipboard.writeText(copies[b.dataset.cp]).then(
      () => { b.textContent = "✓ Copied"; }, () => prompt("Copy this:", copies[b.dataset.cp])); });
  }

  function run(d) { if (d && d.error) return alert("Job Agent: " + d.error); panel(d, fill(d)); }
  function load(extra = "") {
    fetch(`${B}/api/fill/pack?t=${T}&u=${encodeURIComponent(location.href)}${extra}`).then(r => r.json()).then(run).catch(() => {
      // this site blocks the request: get the answers through a small window from your Mac instead
      const b = document.createElement("button");
      b.textContent = "Job Agent: tap to load your answers";
      b.style.cssText = "position:fixed;bottom:16px;left:16px;right:16px;z-index:2147483647;padding:14px;font-size:16px;border-radius:12px;border:0;background:#2b5ce6;color:#fff";
      document.body.appendChild(b);
      b.onclick = () => {
        addEventListener("message", e => { if (e.origin === B && e.data && e.data.jobagent) { b.remove(); run(e.data.pack); } }, {once: true});
        window.open(`${B}/fill/bridge?t=${T}&u=${encodeURIComponent(location.href)}${extra}`, "jobagentfill");
      };
    });
  }
  load();
})();
