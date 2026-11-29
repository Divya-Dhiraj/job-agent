// Job Agent — tiny helper that runs inside the page itself (MAIN world).
// Many upload boxes (Indeed, …) have no file field until you click them: they create one and "click" it to open
// the computer file picker. When you choose a file in the Job Agent tray, the extension arms this helper for a few
// seconds; the next file picker the page tries to open is caught and your file is put in instead — no dialog.
// When not armed it does nothing at all.
(() => {
  if (window.__jobAgentPicker) return;
  window.__jobAgentPicker = true;
  let armedUntil = 0;
  document.addEventListener("jobagent-arm", () => { armedUntil = Date.now() + 4000; });
  document.addEventListener("jobagent-disarm", () => { armedUntil = 0; });
  const isFile = el => el instanceof HTMLInputElement && (el.type || "").toLowerCase() === "file";
  const take = el => {
    if (Date.now() > armedUntil) return false;
    armedUntil = 0;
    if (!el.isConnected) { el.style.display = "none"; (document.body || document.documentElement).appendChild(el); }
    el.setAttribute("data-jobagent-target", "1");
    document.dispatchEvent(new CustomEvent("jobagent-picker"));
    return true;
  };
  const dispatch = EventTarget.prototype.dispatchEvent;
  EventTarget.prototype.dispatchEvent = function (ev) {
    if (ev && ev.type === "click" && isFile(this) && take(this)) return true;
    return dispatch.call(this, ev);
  };
  for (const [proto, name] of [[HTMLElement.prototype, "click"], [HTMLInputElement.prototype, "click"], [HTMLInputElement.prototype, "showPicker"]]) {
    const orig = Object.getOwnPropertyDescriptor(proto, name)?.value;
    if (typeof orig !== "function") continue;
    Object.defineProperty(proto, name, {configurable: true, writable: true,
      value: function (...a) { if (isFile(this) && take(this)) return; return orig.apply(this, a); }});
  }
})();
