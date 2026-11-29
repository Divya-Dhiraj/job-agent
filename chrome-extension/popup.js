const $ = s => document.querySelector(s);
const send = msg => new Promise(res => chrome.runtime.sendMessage(msg, r => res(r || {ok: false, error: chrome.runtime.lastError?.message})));
const api = async (path, body) => { const r = await send({type: "api", path, body}); if (!r.ok) throw new Error(r.error); return r.data; };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

async function refresh() {
  try {
    const r = await api("/api/ext/ping");
    $("#status").innerHTML = `<span class="ok">● Connected</span>`; $("#status").title = r.name ? `Job Agent — ${r.name}` : "Job Agent";
    $("#statusmsg").innerHTML = "";
    $("#pair").hidden = true; $("#main").hidden = false; $("#tabsBox").hidden = false;
    loadAnswers(); loadProfile();
  } catch (e) {
    const notPaired = /pairing code|not connected/i.test(e.message);
    $("#status").innerHTML = `<span class="bad">● ${notPaired ? "Not connected" : "Offline"}</span>`;
    $("#statusmsg").innerHTML = notPaired ? "" : `<div class="card"><span class="bad">Job Agent isn't reachable.</span><div class="muted">${esc(e.message)}</div></div>`;
    $("#pair").hidden = !notPaired; $("#main").hidden = true; $("#tabsBox").hidden = true;
  }
}
async function loadAnswers() {
  const {answers} = await api("/api/ext/answers");
  $("#list").innerHTML = answers.length ? answers.map((x, i) => `<div class="ans"><div><b>${esc(x.q)}</b>${esc(x.a)}</div><button class="btn mini" data-del="${i}" title="Delete">✕</button></div>`).join("")
    : `<p class="muted">Answers you type on forms are saved here automatically.</p>`;
  $("#list").querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
    const x = answers[b.dataset.del]; if (!confirm(`Delete the saved answer for “${x.q}”?`)) return;
    await api("/api/ext/answers", {q: x.q, delete: true}); loadAnswers();
  });
}
$("#saveCode").onclick = async () => { const c = $("#code").value.trim();
  if (!c) { $("#code").classList.add("invalid"); $("#code").focus(); return; }
  $("#code").classList.remove("invalid"); await chrome.storage.local.set({code: c}); refresh(); };
$("#fill").onclick = async () => { await send({type: "fill-tab"}); window.close(); };
$("#tailor").onclick = async () => { await send({type: "tailor-tab"}); window.close(); };   // job ad in this tab → tailored CV + letter
$("#add").onclick = async () => { const q = $("#q").value.trim(), a = $("#a").value.trim();
  $("#q").classList.toggle("invalid", !q); $("#a").classList.toggle("invalid", !a); if (!q || !a) return;
  await api("/api/ext/answers", {q, a}); $("#q").value = ""; $("#a").value = ""; loadAnswers(); };
chrome.storage.local.get(["hideButton"]).then(({hideButton}) => { $("#hide").checked = !!hideButton; });
$("#hide").onchange = e => chrome.storage.local.set({hideButton: e.target.checked});
refresh();

// ---------------------------------------------------------------- tabs: details, attachments
document.querySelectorAll("[data-tab]").forEach(b => b.onclick = () => {
  document.querySelectorAll("[data-tab]").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".tab").forEach(t => t.hidden = t.id !== "t-" + b.dataset.tab);
});
let PROFILE = null;
async function loadProfile() {
  PROFILE = await api("/api/ext/profile");
  drawDetails(); drawRules();
}
function drawDetails() {
  $("#details").innerHTML = PROFILE.details.map((d, i) => {
    const input = d.readonly ? `<input value="${esc(d.value)}" disabled>`
      : d.kind === "bool" ? `<select data-d="${i}"><option value="">—</option><option value="yes" ${d.value === "yes" ? "selected" : ""}>Yes</option><option value="no" ${d.value === "no" ? "selected" : ""}>No</option></select>`
      : d.kind.startsWith("choice:") ? `<select data-d="${i}">${d.kind.slice(7).split(",").map(o => `<option ${d.value === o ? "selected" : ""}>${o}</option>`).join("")}</select>`
      : `<input data-d="${i}" value="${esc(d.value)}" ${d.kind === "int" ? 'inputmode="numeric"' : ""} placeholder="${d.value ? "" : "not set"}">`;
    return `<div class="det"><label>${esc(d.label)}</label>${input}${d.note ? `<div class="note">${esc(d.note)}</div>` : ""}<div class="st" id="st${i}"></div></div>`;
  }).join("");
  $("#details").querySelectorAll("[data-d]").forEach(x => x.onchange = async () => {
    const d = PROFILE.details[x.dataset.d], st = $("#st" + x.dataset.d);
    try { const r = await api("/api/ext/profile", {key: d.key, value: x.value}); PROFILE.details = r.details; st.style.color = "#14a466"; st.textContent = "✓ Saved"; }
    catch (e) { st.style.color = "#c0392b"; st.textContent = e.message; }
  });
}
function drawRules() {
  const docs = PROFILE.docs, rules = PROFILE.attachments;
  $("#rules").innerHTML = rules.map((r, i) => `<div class="rule">
      <input class="lab" data-lab="${i}" value="${esc(r.label)}" placeholder="Field names, e.g. Certificate / Degree">
      ${docs.map(d => `<label class="chk"><input type="checkbox" data-r="${i}" value="${esc(d.id)}" ${r.ids.includes(d.id) ? "checked" : ""}> ${esc(d.label)}</label>`).join("")}
      <label class="chk" title="Only the documents no other upload field on the same form took"><input type="checkbox" data-rest="${i}" ${r.rest ? "checked" : ""}> only what's left (for “additional documents” fields)</label>
      <button class="btn mini" data-delr="${i}" style="margin-top:4px">✕ Remove</button></div>`).join("");
  const save = async () => { const r = await api("/api/ext/attachments", {rules}); PROFILE.attachments = r.attachments; };
  $("#rules").querySelectorAll("[data-lab]").forEach(x => x.onchange = () => { rules[x.dataset.lab].label = x.value; save(); });
  $("#rules").querySelectorAll("[data-r]").forEach(x => x.onchange = () => { const r = rules[x.dataset.r];
    r.ids = x.checked ? [...new Set([...r.ids, x.value])] : r.ids.filter(i => i !== x.value); save(); });
  $("#rules").querySelectorAll("[data-rest]").forEach(x => x.onchange = () => { rules[x.dataset.rest].rest = x.checked; save(); });
  $("#rules").querySelectorAll("[data-delr]").forEach(x => x.onclick = async () => { rules.splice(Number(x.dataset.delr), 1); await save(); drawRules(); });
}
$("#addRule").onclick = () => { PROFILE.attachments.push({label: "", ids: [], rest: false}); drawRules(); $("#rules").querySelector(".rule:last-child input.lab").focus(); };

// ---------------------------------------------------------------- new version ready (the toolbar icon shows ↻)
chrome.storage.session.get("updateReady").then(({updateReady}) => { $("#update").hidden = !updateReady; }).catch(() => {});
$("#updateNow").onclick = async () => { $("#updateNow").disabled = true; $("#updateNow").textContent = "Updating…"; await send({type: "update-now"}); window.close(); };
