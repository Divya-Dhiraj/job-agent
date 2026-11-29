// Job Agent Autofill — talks to your Job Agent on this computer (http://127.0.0.1:8765) with your pairing code.
const APP = "http://127.0.0.1:8765";

async function code() { return (await chrome.storage.local.get("code")).code || ""; }

async function call(path, body) {
  const opt = {headers: {"X-Ext-Token": await code()}};
  if (body !== undefined) { opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(APP + path, opt); }
  catch (e) { throw new Error("Job Agent isn't running on this computer — open it from the Desktop shortcut."); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || data.detail || `Job Agent said ${r.status}`);
  return data;
}

async function file(ids, app, combine) {   // one PDF (or one combined PDF) as base64 for the page
  const q = new URLSearchParams({ids: ids.join(","), combine: combine ? "1" : "0"});
  if (app) q.set("app", app);
  const r = await fetch(`${APP}/api/ext/file?${q}`, {headers: {"X-Ext-Token": await code()}});
  if (!r.ok) throw new Error(`couldn't get the document (${r.status})`);
  const name = r.headers.get("X-Filename") || "document.pdf";
  const buf = new Uint8Array(await r.arrayBuffer());
  let bin = ""; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  return {name, b64: btoa(bin)};
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    if (msg.type === "api") return call(msg.path, msg.body);
    if (msg.type === "file") return file(msg.ids, msg.app, msg.combine);
    if (msg.type === "update-now") { setTimeout(() => chrome.runtime.reload(), 150); return {ok: true}; }   // you clicked Update
    if (msg.type === "tailor-tab") {   // from the popup: open the page's "Make CV + letter for this job" card
      const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
      await chrome.tabs.sendMessage(tab.id, {type: "start-tailor"}, {frameId: 0});
      return {ok: true};
    }
    if (msg.type === "fill-tab") {   // from the popup: ask the page's top frame to open its panel and fill
      const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
      await chrome.tabs.sendMessage(tab.id, {type: "start-fill"}, {frameId: 0});
      return {ok: true};
    }
    if (msg.type === "frame-fill" && sender.tab) {   // top frame → every frame of the tab (forms inside iframes)
      chrome.tabs.sendMessage(sender.tab.id, {type: "fill-frame", data: msg.data});
      return {ok: true};
    }
    if (msg.type === "job-ask" && sender.tab) {        // top frame → every frame: "is there a job ad in you?"
      chrome.tabs.sendMessage(sender.tab.id, {type: "job-ask"});
      return {ok: true};
    }
    if (msg.type === "frame-job" && sender.tab) {      // a frame's job ad → the top frame
      chrome.tabs.sendMessage(sender.tab.id, {type: "frame-job", job: msg.job}, {frameId: 0});
      return {ok: true};
    }
    if (msg.type === "seen-ad" && sender.tab) {        // the ad this tab showed (for the form after "Apply"), 30 min
      await chrome.storage.session.set({["ad:" + sender.tab.id]: {...msg.job, at: Date.now()}});
      return {ok: true};
    }
    if (msg.type === "last-ad" && sender.tab) {
      const k = "ad:" + sender.tab.id, ad = (await chrome.storage.session.get(k))[k];
      return ad && Date.now() - ad.at < 30 * 60 * 1000 ? ad : null;
    }
    if (msg.type === "frame-result" && sender.tab) {   // a frame's result → the top frame's panel
      chrome.tabs.sendMessage(sender.tab.id, {type: "frame-result", result: msg.result}, {frameId: 0});
      return {ok: true};
    }
    return {error: "unknown message"};
  })().then(r => reply({ok: true, data: r}), e => reply({ok: false, error: e.message}));
  return true;
});

chrome.tabs.onRemoved.addListener(id => chrome.storage.session.remove("ad:" + id));

chrome.commands.onCommand.addListener(async cmd => {
  if (cmd !== "fill-form") return;
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (tab) chrome.tabs.sendMessage(tab.id, {type: "start-fill"}, {frameId: 0});
});

// ---------------------------------------------------------------- new version ready? (never reloads by itself)
// Chrome switches a "Load unpacked" extension OFF if it reloads while Developer mode is off — so instead of reloading
// silently, the toolbar icon gets a ↻ badge and the popup offers "Update now" (with the Developer-mode reminder).
async function checkUpdate() {
  try {
    const r = await fetch(`${APP}/api/ext/version`, {headers: {"X-Ext-Token": await code()}});
    if (!r.ok) return;
    const v = (await r.json()).version;
    // session storage is emptied whenever the extension (re)loads: the first version seen = the code now running
    const {bootVersion} = await chrome.storage.session.get("bootVersion");
    if (!bootVersion) return chrome.storage.session.set({bootVersion: v, updateReady: false});
    const ready = !!v && v !== bootVersion;
    await chrome.storage.session.set({updateReady: ready});
    await chrome.action.setBadgeText({text: ready ? "↻" : ""});
    if (ready) await chrome.action.setBadgeBackgroundColor({color: "#6b3ff0"});
  } catch (e) { /* Job Agent not running: try again later */ }
}
chrome.alarms.create("update-check", {periodInMinutes: 1});
chrome.alarms.onAlarm.addListener(a => { if (a.name === "update-check") checkUpdate(); });
chrome.runtime.onStartup.addListener(checkUpdate);
chrome.runtime.onInstalled.addListener(checkUpdate);
checkUpdate();
