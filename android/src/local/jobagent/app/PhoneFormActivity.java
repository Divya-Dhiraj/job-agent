package local.jobagent.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * In-app phone browser for job forms:
 * - Waits for async React/GraphQL forms (like Ashby's "Fetching application form") to render.
 * - Fills text, number, select, radio, AND custom React button-pill / ValueSelect fields from the local Vault.
 * - Automatically attaches locally stored tailored CVs, cover letters, certificates & reference letters into
 *   matching <input type="file"> slots via DataTransfer, AND intercepts manual upload taps (onShowFileChooser).
 * - Captures newly typed answers into the local Vault and syncs them back to the Mac.
 */
public class PhoneFormActivity extends Activity {
    public static final String EXTRA_APP_ID = "app_id";
    public static final String EXTRA_URL = "url";
    public static final String EXTRA_HOME_URL = "home_url";
    public static final String EXTRA_COOKIES = "cookies";

    private static final int PICK_SYSTEM_FILES = 19;
    private static final Pattern CV_RX = Pattern.compile("resume|résumé|\\bcv\\b|lebenslauf|curriculum", Pattern.CASE_INSENSITIVE);
    private static final Pattern LETTER_RX = Pattern.compile("cover|anschreiben|motivation|letter|begleitschreiben", Pattern.CASE_INSENSITIVE);
    private static final Pattern REF_RX = Pattern.compile("reference|referenz|arbeitszeugnis|empfehlung|recommend", Pattern.CASE_INSENSITIVE);
    private static final Pattern CERT_RX = Pattern.compile("certificate|zertifikat|bescheinigung|degree|diploma|urkunde|transcript|notenspiegel|abschluss", Pattern.CASE_INSENSITIVE);

    private WebView web;
    private ProgressBar progress;
    private TextView titleView;
    private ValueCallback<Uri[]> fileCallback;
    private int appId;
    private String homeUrl;
    private String homeCookies;
    private final Set<String> autoAttachedSlots = new HashSet<>();

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        appId = getIntent().getIntExtra(EXTRA_APP_ID, 0);
        String startUrl = getIntent().getStringExtra(EXTRA_URL);
        homeUrl = getIntent().getStringExtra(EXTRA_HOME_URL);
        homeCookies = getIntent().getStringExtra(EXTRA_COOKIES);

        JSONObject bundle = Vault.loadBundle(this);
        JSONObject app = appId > 0 ? Vault.getAppById(bundle, appId) : Vault.matchApp(bundle, startUrl);
        if (app != null && appId <= 0) appId = app.optInt("app_id", 0);
        if ((startUrl == null || startUrl.isEmpty()) && app != null) {
            startUrl = app.optString("form_url", "");
        }

        // If local PDFs aren't synced yet, sync this job immediately in the background and re-run fill when ready
        if (Vault.docsForApp(this, appId).isEmpty() && homeUrl != null && !homeUrl.isEmpty()) {
            new Thread(() -> {
                Vault.sync(getApplicationContext(), homeUrl, homeCookies, appId, null);
                runOnUiThread(() -> runAutofillAndAttach(true));
            }).start();
        }

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.parseColor("#F7F3FF"));

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setBackgroundColor(Color.WHITE);
        bar.setPadding(dp(8), dp(8), dp(8), dp(8));

        Button doneBtn = pillButton("‹ Done", false);
        doneBtn.setOnClickListener(v -> finishWithSave());
        bar.addView(doneBtn);

        titleView = new TextView(this);
        titleView.setSingleLine(true);
        titleView.setEllipsize(TextUtils.TruncateAt.END);
        titleView.setTextColor(Color.parseColor("#22173F"));
        titleView.setTypeface(Typeface.DEFAULT_BOLD);
        titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        titleView.setText(app != null ? app.optString("company", "Form") : "Job Form");
        LinearLayout.LayoutParams titleLp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        titleLp.setMargins(dp(6), 0, dp(6), 0);
        bar.addView(titleView, titleLp);

        Button fillBtn = pillButton("✨ Fill", true);
        fillBtn.setOnClickListener(v -> {
            autoAttachedSlots.clear();
            runAutofillAndAttach(false);
        });
        bar.addView(fillBtn);

        Button filesBtn = pillButton("📎", false);
        LinearLayout.LayoutParams sp1 = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp1.setMargins(dp(4), 0, 0, 0);
        filesBtn.setOnClickListener(v -> showManualAttachSheet());
        bar.addView(filesBtn, sp1);

        Button ansBtn = pillButton("📋", false);
        LinearLayout.LayoutParams sp2 = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp2.setMargins(dp(4), 0, dp(4), 0);
        ansBtn.setOnClickListener(v -> showAnswersSheet());
        bar.addView(ansBtn, sp2);

        Button chromeBtn = pillButton("🌐", false);
        chromeBtn.setOnClickListener(v -> openCurrentInChrome());
        bar.addView(chromeBtn);

        root.addView(bar, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        root.addView(progress, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(3)));

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowContentAccess(true);
        s.setAllowFileAccess(false);
        s.setSupportMultipleWindows(false);
        s.setMediaPlaybackRequiresUserGesture(true);
        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(true);
        cm.setAcceptThirdPartyCookies(web, true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                if (u == null) return false;
                String scheme = u.getScheme();
                if ("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme)) {
                    autoAttachedSlots.clear();
                    captureNewInputs(null);
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                } catch (ActivityNotFoundException ignored) {}
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                // Async forms (Ashby, Workday, Greenhouse) render fields via XHR after page load: poll gently
                int[] delays = {500, 1400, 2800, 4800};
                for (int d : delays) {
                    view.postDelayed(() -> runAutofillAndAttach(true), d);
                }
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setProgress(newProgress);
                progress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                boolean multiple = params != null && params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE;
                showLocalDocumentPicker(params, multiple);
                return true;
            }
        });

        root.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        setContentView(root);

        if (state != null) {
            web.restoreState(state);
        } else if (startUrl != null && !startUrl.isEmpty()) {
            web.loadUrl(startUrl);
        } else {
            Toast.makeText(this, "No form URL found for this job.", Toast.LENGTH_SHORT).show();
            finish();
        }
    }

    private Button pillButton(String text, boolean primary) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setMinimumWidth(0);
        b.setMinWidth(0);
        b.setMinimumHeight(0);
        b.setMinHeight(0);
        b.setPadding(dp(9), dp(6), dp(9), dp(6));
        GradientDrawable bg = new GradientDrawable();
        bg.setCornerRadius(dp(10));
        if (primary) {
            bg.setColor(Color.parseColor("#6B3FF0"));
            b.setTextColor(Color.WHITE);
        } else {
            bg.setColor(Color.parseColor("#F2ECFF"));
            bg.setStroke(dp(1), Color.parseColor("#D6CBF5"));
            b.setTextColor(Color.parseColor("#22173F"));
        }
        b.setBackground(bg);
        return b;
    }

    private int dp(int v) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics()));
    }

    // ---------------------------------------------------------------- 1-tap local PDF attachment (onShowFileChooser + manual sheet)

    private void showLocalDocumentPicker(final WebChromeClient.FileChooserParams params, final boolean multiple) {
        final List<Vault.StoredDoc> docs = Vault.docsForApp(this, appId);
        if (docs.isEmpty()) {
            launchSystemPicker(params, multiple);
            return;
        }

        if (!multiple) {
            String[] items = new String[docs.size() + 1];
            for (int i = 0; i < docs.size(); i++) {
                Vault.StoredDoc d = docs.get(i);
                items[i] = d.label + "\n" + d.displayName;
            }
            items[docs.size()] = "📂 Browse other files on phone…";

            new AlertDialog.Builder(this)
                    .setTitle("📎 Attach document")
                    .setItems(items, (dlg, which) -> {
                        if (which == docs.size()) {
                            launchSystemPicker(params, false);
                        } else {
                            Vault.StoredDoc chosen = docs.get(which);
                            deliverFiles(new Uri[]{LocalFileProvider.uriFor(chosen)});
                            Toast.makeText(this, "📎 Attached " + chosen.displayName, Toast.LENGTH_SHORT).show();
                        }
                    })
                    .setNegativeButton("Cancel", (dlg, w) -> deliverFiles(null))
                    .setOnCancelListener(dlg -> deliverFiles(null))
                    .show();
        } else {
            String[] items = new String[docs.size()];
            final boolean[] checked = new boolean[docs.size()];
            for (int i = 0; i < docs.size(); i++) {
                Vault.StoredDoc d = docs.get(i);
                items[i] = d.label + " (" + d.displayName + ")";
                checked[i] = i == 0 && "cv".equals(d.kind);
            }
            new AlertDialog.Builder(this)
                    .setTitle("📎 Attach one or more files")
                    .setMultiChoiceItems(items, checked, (dlg, which, isChecked) -> checked[which] = isChecked)
                    .setPositiveButton("Attach", (dlg, w) -> {
                        List<Uri> uris = new ArrayList<>();
                        for (int i = 0; i < docs.size(); i++) {
                            if (checked[i]) uris.add(LocalFileProvider.uriFor(docs.get(i)));
                        }
                        if (uris.isEmpty()) deliverFiles(null);
                        else {
                            deliverFiles(uris.toArray(new Uri[0]));
                            Toast.makeText(this, "📎 Attached " + uris.size() + " file(s)", Toast.LENGTH_SHORT).show();
                        }
                    })
                    .setNeutralButton("Other files…", (dlg, w) -> launchSystemPicker(params, true))
                    .setNegativeButton("Cancel", (dlg, w) -> deliverFiles(null))
                    .setOnCancelListener(dlg -> deliverFiles(null))
                    .show();
        }
    }

    /** Manual 📎 button in the top bar: inspect upload fields on the page and attach any synced PDF directly. */
    private void showManualAttachSheet() {
        final List<Vault.StoredDoc> docs = Vault.docsForApp(this, appId);
        if (docs.isEmpty()) {
            Toast.makeText(this, "Syncing your PDFs from Mac… try again in a moment.", Toast.LENGTH_SHORT).show();
            if (homeUrl != null && !homeUrl.isEmpty()) {
                new Thread(() -> Vault.sync(getApplicationContext(), homeUrl, homeCookies, appId, null)).start();
            }
            return;
        }
        web.evaluateJavascript(INSPECT_JS, raw -> {
            JSONArray all = parseEvalJsonArray(raw);
            final List<JSONObject> fileSlots = new ArrayList<>();
            if (all != null) {
                for (int i = 0; i < all.length(); i++) {
                    JSONObject f = all.optJSONObject(i);
                    if (f != null && "file".equals(f.optString("kind"))) fileSlots.add(f);
                }
            }
            if (fileSlots.isEmpty()) {
                Toast.makeText(this, "No upload field found on this part of the page — tap the form's Upload button directly.",
                        Toast.LENGTH_LONG).show();
                return;
            }
            String[] slotNames = new String[fileSlots.size()];
            for (int i = 0; i < fileSlots.size(); i++) {
                JSONObject s = fileSlots.get(i);
                String st = s.optString("val", "").isEmpty() ? "empty" : s.optString("val");
                slotNames[i] = s.optString("label", "Upload #" + (i + 1)) + " (" + st + ")";
            }
            new AlertDialog.Builder(this)
                    .setTitle("📎 Which upload field?")
                    .setItems(slotNames, (d1, slotIdx) -> {
                        final JSONObject slot = fileSlots.get(slotIdx);
                        String[] docNames = new String[docs.size()];
                        for (int j = 0; j < docs.size(); j++) {
                            docNames[j] = docs.get(j).label + "\n" + docs.get(j).displayName;
                        }
                        new AlertDialog.Builder(this)
                                .setTitle("Choose file for " + slot.optString("label", "Upload"))
                                .setItems(docNames, (d2, docIdx) -> {
                                    List<Vault.StoredDoc> one = new ArrayList<>();
                                    one.add(docs.get(docIdx));
                                    injectFilesIntoSlot(slot.optString("k"), one, true);
                                })
                                .setNegativeButton("Cancel", null)
                                .show();
                    })
                    .setNegativeButton("Close", null)
                    .show();
        });
    }

    private void launchSystemPicker(WebChromeClient.FileChooserParams params, boolean multiple) {
        Intent i = params != null ? params.createIntent() : new Intent(Intent.ACTION_GET_CONTENT).setType("*/*");
        i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple);
        try {
            startActivityForResult(i, PICK_SYSTEM_FILES);
        } catch (ActivityNotFoundException e) {
            deliverFiles(null);
        }
    }

    private void deliverFiles(Uri[] uris) {
        if (fileCallback != null) {
            ValueCallback<Uri[]> cb = fileCallback;
            fileCallback = null;
            cb.onReceiveValue(uris);
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == PICK_SYSTEM_FILES) {
            Uri[] picked = null;
            if (result == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    picked = new Uri[data.getClipData().getItemCount()];
                    for (int i = 0; i < picked.length; i++) picked[i] = data.getClipData().getItemAt(i).getUri();
                } else if (data.getData() != null) {
                    picked = new Uri[]{data.getData()};
                }
            }
            deliverFiles(picked);
            return;
        }
        super.onActivityResult(request, result, data);
    }

    // ---------------------------------------------------------------- isolated JS form inspection, autofill & auto-attach

    private static final String INSPECT_JS =
            "(() => {" +
            "  const txt = e => (e && e.innerText ? e.innerText : '').replace(/\\s+/g, ' ').trim();" +
            "  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));" +
            "  function labelOf(e) {" +
            "    const byFor = e.id && document.querySelector('label[for=\"' + CSS.escape(e.id) + '\"]');" +
            "    if (byFor && txt(byFor)) return txt(byFor);" +
            "    const lb = e.getAttribute('aria-labelledby');" +
            "    if (lb) { const t = lb.split(' ').map(i => txt(document.getElementById(i))).join(' ').trim(); if (t) return t; }" +
            "    const own = e.closest('label'); if (own && txt(own)) return txt(own);" +
            "    let n = e.parentElement;" +
            "    for (let i = 0; i < 6 && n; i++, n = n.parentElement) {" +
            "      const c = [...n.querySelectorAll('label, legend')].filter(x => !x.contains(e) && txt(x) &&" +
            "        (x.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));" +
            "      if (c.length) return txt(c[c.length - 1]);" +
            "    }" +
            "    return [e.getAttribute('aria-label'), e.placeholder, e.getAttribute('autocomplete'), e.name].filter(Boolean).join(' | ');" +
            "  }" +
            "  const optLabel = r => { const l = r.closest('label') || (r.id && document.querySelector('label[for=\"' + CSS.escape(r.id) + '\"]'));" +
            "    if (l && txt(l)) return txt(l); let n = r; for (let i = 0; i < 3 && n; i++, n = n.parentElement) {" +
            "      const s = n.nextElementSibling; if (s && s.tagName === 'LABEL' && txt(s)) return txt(s); }" +
            "    return r.getAttribute('aria-label') || r.value || ''; };" +
            "  const out = []; let idx = 0;" +
            "  document.querySelectorAll('[data-ja-idx]').forEach(x => x.removeAttribute('data-ja-idx'));" +
            "  for (const e of document.querySelectorAll('input, textarea, select')) {" +
            "    const t = (e.type || '').toLowerCase();" +
            "    if (['hidden','submit','button','reset','image','password','checkbox','radio'].includes(t)) continue;" +
            "    if (t === 'file') {" +
            "      let box = e.parentElement;" +
            "      for (let k = 0; k < 4 && box && !vis(box); k++) box = box.parentElement;" +
            "      if (!vis(e) && !vis(box)) continue;" +
            "      const lbl = labelOf(e) || txt(box).slice(0, 80);" +
            "      if (/autofill from resume|parse resume/i.test(lbl + ' ' + txt(e.parentElement))) continue;" +
            "      const fid = 'f' + (++idx); e.setAttribute('data-ja-idx', fid);" +
            "      const names = [...(e.files || [])].map(f => f.name);" +
            "      const shownPdf = (box && (box.innerText || '').match(/[\\w().-]+\\.(pdf|docx?)/i));" +
            "      out.push({k: fid, kind: 'file', label: lbl, val: names[0] || (shownPdf ? shownPdf[0] : ''), multi: !!e.multiple});" +
            "      continue;" +
            "    }" +
            "    if (!vis(e)) continue;" +
            "    const id = String(++idx); e.setAttribute('data-ja-idx', id);" +
            "    if (e.tagName === 'SELECT') {" +
            "      const cur = e.selectedIndex > 0 && !/^(-+|select|bitte|please|choose|wählen)/i.test(e.options[e.selectedIndex].text) ? e.options[e.selectedIndex].text.trim() : '';" +
            "      out.push({k: id, kind: 'select', label: labelOf(e), val: cur, opts: [...e.options].map(o => o.text.trim())});" +
            "    } else {" +
            "      out.push({k: id, kind: 'text', num: t === 'number', label: labelOf(e), val: (e.value || '').trim()});" +
            "    }" +
            "  }" +
            "  const groups = {};" +
            "  document.querySelectorAll('input[type=radio]').forEach(r => { if (vis(r)) (groups[r.name || ('g' + (++idx))] ||= []).push(r); });" +
            "  for (const radios of Object.values(groups)) {" +
            "    const gid = 'r' + (++idx); radios.forEach((r, i) => r.setAttribute('data-ja-idx', gid + ':' + i));" +
            "    const fs = radios[0].closest('fieldset');" +
            "    let q = fs && fs.querySelector('legend') ? txt(fs.querySelector('legend')) : labelOf(radios[0]);" +
            "    const checkedIdx = radios.findIndex(r => r.checked);" +
            "    out.push({k: gid, kind: 'radio', label: q, val: checkedIdx >= 0 ? optLabel(radios[checkedIdx]) : '', opts: radios.map(optLabel)});" +
            "  }" +
            "  /* Custom React button-pill ValueSelect groups (e.g. Ashby single-select option buttons under a label) */" +
            "  const seenBtns = new Set();" +
            "  for (const lab of document.querySelectorAll('label')) {" +
            "    if (!vis(lab) || lab.querySelector('input,select,textarea')) continue;" +
            "    const q = txt(lab); if (q.length < 3) continue;" +
            "    const box = lab.parentElement; if (!box || box.querySelector('input:not([type=hidden]),select,textarea')) continue;" +
            "    const btns = [...box.querySelectorAll('button')].filter(b => vis(b) && !seenBtns.has(b) &&" +
            "      txt(b).length > 0 && txt(b).length < 90 && !/^(upload|replace|remove|delete|clear|submit|apply|autofill)/i.test(txt(b)));" +
            "    if (btns.length < 2 || btns.length > 8) continue;" +
            "    btns.forEach(b => seenBtns.add(b));" +
            "    const pid = 'p' + (++idx); btns.forEach((b, i) => b.setAttribute('data-ja-idx', pid + ':' + i));" +
            "    const selIdx = btns.findIndex(b => b.getAttribute('aria-pressed') === 'true' || b.getAttribute('aria-checked') === 'true' || /active|selected/i.test(b.className || ''));" +
            "    out.push({k: pid, kind: 'pills', label: q, val: selIdx >= 0 ? txt(btns[selIdx]) : '', opts: btns.map(txt)});" +
            "  }" +
            "  return JSON.stringify(out);" +
            "})()";

    private void runAutofillAndAttach(final boolean quiet) {
        if (web == null) return;
        web.evaluateJavascript(INSPECT_JS, raw -> {
            try {
                JSONArray fields = parseEvalJsonArray(raw);
                if (fields == null || fields.length() == 0) return;
                JSONObject bundle = Vault.loadBundle(this);
                JSONArray learned = Vault.loadLearned(this);
                JSONObject app = appId > 0 ? Vault.getAppById(bundle, appId) : Vault.matchApp(bundle, web.getUrl());

                JSONArray actions = new JSONArray();
                List<JSONObject> fileSlots = new ArrayList<>();

                for (int i = 0; i < fields.length(); i++) {
                    JSONObject f = fields.optJSONObject(i);
                    if (f == null) continue;
                    String kind = f.optString("kind", "text");
                    if ("file".equals(kind)) {
                        fileSlots.add(f);
                        continue;
                    }
                    String cur = f.optString("val", "");
                    if (!cur.isEmpty()) continue;
                    String label = f.optString("label", "");
                    String want = Vault.answerFor(label, bundle, app, learned);
                    if (want == null || want.isEmpty()) continue;

                    JSONObject act = new JSONObject();
                    act.put("k", f.optString("k"));
                    act.put("kind", kind);
                    if ("select".equals(kind) || "radio".equals(kind) || "pills".equals(kind)) {
                        JSONArray optsJson = f.optJSONArray("opts");
                        if (optsJson == null) continue;
                        CharSequence[] opts = new CharSequence[optsJson.length()];
                        for (int j = 0; j < optsJson.length(); j++) opts[j] = optsJson.optString(j, "");
                        int matchIdx = Vault.matchOptionIndex(opts, want);
                        if (matchIdx < 0) continue;
                        act.put("idx", matchIdx);
                    } else {
                        if (f.optBoolean("num", false)) {
                            String digits = want.replaceAll("[^0-9.]", "");
                            if (digits.isEmpty()) continue;
                            want = digits;
                        }
                        act.put("val", want);
                    }
                    actions.put(act);
                }

                final int attachedCount = autoAttachAllSlots(fileSlots);

                if (actions.length() == 0) {
                    if (attachedCount > 0) {
                        Toast.makeText(this, "📎 Attached " + attachedCount + " file(s)", Toast.LENGTH_SHORT).show();
                    } else if (!quiet) {
                        Toast.makeText(this, "All known fields already filled (tap 📋 for answers or 📎 for files).",
                                Toast.LENGTH_SHORT).show();
                    }
                    return;
                }

                String applyJs = "(() => {" +
                        "  const acts = " + actions.toString() + ";" +
                        "  let n = 0;" +
                        "  function setVal(e, v) {" +
                        "    const p = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;" +
                        "    const d = Object.getOwnPropertyDescriptor(p, 'value');" +
                        "    if (d && d.set) d.set.call(e, v); else e.value = v;" +
                        "    ['input','change','blur'].forEach(t => e.dispatchEvent(new Event(t, {bubbles: true})));" +
                        "  }" +
                        "  for (const a of acts) {" +
                        "    if (a.kind === 'radio' || a.kind === 'pills') {" +
                        "      const r = document.querySelector('[data-ja-idx=\"' + a.k + ':' + a.idx + '\"]');" +
                        "      if (r) { r.click(); n++; }" +
                        "      continue;" +
                        "    }" +
                        "    const e = document.querySelector('[data-ja-idx=\"' + a.k + '\"]');" +
                        "    if (!e) continue;" +
                        "    if (a.kind === 'select') {" +
                        "      if (a.idx >= 0 && a.idx < e.options.length) {" +
                        "        e.selectedIndex = a.idx; e.value = e.options[a.idx].value;" +
                        "        ['input','change'].forEach(t => e.dispatchEvent(new Event(t, {bubbles: true}))); n++;" +
                        "      }" +
                        "    } else { setVal(e, a.val); n++; }" +
                        "  }" +
                        "  return n;" +
                        "})()";
                web.evaluateJavascript(applyJs, countRaw -> {
                    int n = 0;
                    try { n = Integer.parseInt(countRaw.replace("\"", "").trim()); } catch (Exception ignored) {}
                    if (n > 0 || attachedCount > 0 || !quiet) {
                        String msg = "✨ Filled " + n + " field" + (n == 1 ? "" : "s")
                                + (attachedCount > 0 ? " · 📎 Attached " + attachedCount + " file(s)" : "");
                        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show();
                    }
                });
            } catch (Exception ignored) {}
        });
    }

    /** Automatically injects locally stored PDFs into matching empty <input type="file"> slots on the page. */
    private int autoAttachAllSlots(List<JSONObject> fileSlots) {
        if (fileSlots == null || fileSlots.isEmpty()) return 0;
        List<Vault.StoredDoc> docs = Vault.docsForApp(this, appId);
        if (docs.isEmpty()) return 0;

        Vault.StoredDoc cv = findByKind(docs, "cv");
        Vault.StoredDoc letter = findByKind(docs, "letter");
        Vault.StoredDoc combined = findByKind(docs, "combined");
        Vault.StoredDoc refBundle = findByKind(docs, "reference_bundle");
        Vault.StoredDoc certBundle = findByKind(docs, "certificate_bundle");

        boolean hasDedicatedLetter = false, hasDedicatedCertOrRef = false;
        for (JSONObject s : fileSlots) {
            String lbl = s.optString("label", "");
            if (LETTER_RX.matcher(lbl).find()) hasDedicatedLetter = true;
            if (REF_RX.matcher(lbl).find() || CERT_RX.matcher(lbl).find()) hasDedicatedCertOrRef = true;
        }

        int attached = 0;
        for (JSONObject slot : fileSlots) {
            if (!slot.optString("val", "").isEmpty()) continue; // already has a file
            String lbl = slot.optString("label", "");
            String slotSig = (web.getUrl() == null ? "" : web.getUrl()) + "#" + lbl;
            if (autoAttachedSlots.contains(slotSig)) continue;

            boolean multi = slot.optBoolean("multi", false);
            List<Vault.StoredDoc> chosen = new ArrayList<>();

            if (CV_RX.matcher(lbl).find()) {
                if (cv != null) chosen.add(cv);
            } else if (LETTER_RX.matcher(lbl).find()) {
                if (letter != null) chosen.add(letter);
            } else if (REF_RX.matcher(lbl).find()) {
                if (multi) {
                    for (Vault.StoredDoc d : docs) if ("reference".equals(d.kind)) chosen.add(d);
                } else if (refBundle != null) {
                    chosen.add(refBundle);
                } else {
                    Vault.StoredDoc singleRef = findByKind(docs, "reference");
                    if (singleRef != null) chosen.add(singleRef);
                }
            } else if (CERT_RX.matcher(lbl).find()) {
                if (multi) {
                    for (Vault.StoredDoc d : docs) {
                        if ("certificate".equals(d.kind) || "transcript".equals(d.kind)) chosen.add(d);
                    }
                } else if (certBundle != null) {
                    chosen.add(certBundle);
                } else {
                    Vault.StoredDoc singleCert = findByKind(docs, "certificate");
                    if (singleCert == null) singleCert = findByKind(docs, "transcript");
                    if (singleCert != null) chosen.add(singleCert);
                }
            } else if (fileSlots.size() == 1 && !hasDedicatedLetter && !hasDedicatedCertOrRef) {
                // Form has just one generic upload box: put the Complete Pack (or CV) there
                if (combined != null) chosen.add(combined);
                else if (cv != null) chosen.add(cv);
            }

            if (!chosen.isEmpty()) {
                autoAttachedSlots.add(slotSig);
                injectFilesIntoSlot(slot.optString("k"), chosen, false);
                attached++;
            }
        }
        return attached;
    }

    private static Vault.StoredDoc findByKind(List<Vault.StoredDoc> docs, String kind) {
        for (Vault.StoredDoc d : docs) {
            if (kind.equals(d.kind)) return d;
        }
        return null;
    }

    private void injectFilesIntoSlot(String slotKey, List<Vault.StoredDoc> docs, final boolean toastResult) {
        try {
            JSONArray filesJson = new JSONArray();
            for (Vault.StoredDoc d : docs) {
                String b64 = Vault.readBase64(d.file);
                if (b64 == null) continue;
                JSONObject fo = new JSONObject();
                fo.put("name", d.displayName);
                fo.put("b64", b64);
                filesJson.put(fo);
            }
            if (filesJson.length() == 0) return;

            String js = "(() => {" +
                    "  const el = document.querySelector('[data-ja-idx=' + " + JSONObject.quote(slotKey) + " + ']');" +
                    "  if (!el || typeof DataTransfer === 'undefined') return false;" +
                    "  const dt = new DataTransfer();" +
                    "  for (const item of " + filesJson.toString() + ") {" +
                    "    const bin = atob(item.b64);" +
                    "    const bytes = new Uint8Array(bin.length);" +
                    "    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);" +
                    "    dt.items.add(new File([bytes], item.name, {type: 'application/pdf', lastModified: Date.now()}));" +
                    "  }" +
                    "  el.files = dt.files;" +
                    "  el.dispatchEvent(new Event('input', {bubbles: true}));" +
                    "  el.dispatchEvent(new Event('change', {bubbles: true}));" +
                    "  return el.files && el.files.length > 0;" +
                    "})()";
            web.evaluateJavascript(js, res -> {
                if (toastResult) {
                    boolean ok = res != null && res.contains("true");
                    Toast.makeText(this, ok ? "📎 Attached " + docs.get(0).displayName
                            : "Tap the page's Upload button directly to attach.", Toast.LENGTH_SHORT).show();
                }
            });
        } catch (Exception ignored) {}
    }

    private void captureNewInputs(final Runnable after) {
        if (web == null) {
            if (after != null) after.run();
            return;
        }
        web.evaluateJavascript(INSPECT_JS, raw -> {
            try {
                JSONArray fields = parseEvalJsonArray(raw);
                if (fields != null) {
                    JSONObject bundle = Vault.loadBundle(this);
                    JSONArray learned = Vault.loadLearned(this);
                    JSONObject app = appId > 0 ? Vault.getAppById(bundle, appId) : Vault.matchApp(bundle, web.getUrl());
                    for (int i = 0; i < fields.length(); i++) {
                        JSONObject f = fields.optJSONObject(i);
                        if (f == null || "file".equals(f.optString("kind"))) continue;
                        String val = f.optString("val", "").trim();
                        String label = f.optString("label", "").split("\\|")[0].trim();
                        String kind = "text".equals(f.optString("kind")) ? "text" : "choice";
                        if (val.isEmpty() || label.isEmpty()) continue;
                        String existing = Vault.answerFor(label, bundle, app, learned);
                        if (!val.equals(existing)) {
                            Vault.rememberLocal(this, label, val, kind, appId);
                        }
                    }
                }
            } catch (Exception ignored) {}
            if (after != null) after.run();
        });
    }

    private void showAnswersSheet() {
        JSONObject bundle = Vault.loadBundle(this);
        JSONObject app = appId > 0 ? Vault.getAppById(bundle, appId) : Vault.matchApp(bundle, web.getUrl());
        final List<String> labels = new ArrayList<>();
        final List<String> values = new ArrayList<>();

        if (app != null) {
            JSONObject ans = app.optJSONObject("answers");
            if (ans != null) {
                Iterator<String> ks = ans.keys();
                while (ks.hasNext()) {
                    String k = ks.next();
                    String v = ans.optString(k, "").trim();
                    if (!v.isEmpty()) {
                        labels.add("📝 " + shorten(k, 44) + "\n" + shorten(v, 70));
                        values.add(v);
                    }
                }
            }
        }
        String[][] common = {
                {"Full name", "full name"}, {"First name", "first name"}, {"Last name", "last name"},
                {"Email", "email"}, {"Phone", "phone"}, {"Location", "city"},
                {"Expected salary", "salary"}, {"Earliest start", "start date"}, {"Notice period", "notice"},
                {"LinkedIn", "linkedin"}, {"GitHub", "github"}, {"Work permit", "work permit"},
                {"Nationality", "nationality"}
        };
        for (String[] pair : common) {
            String v = Vault.answerFor(pair[1], bundle, app, null);
            if (v != null && !v.isEmpty()) {
                labels.add(pair[0] + ": " + shorten(v, 54));
                values.add(v);
            }
        }
        JSONObject saved = bundle.optJSONObject("saved");
        if (saved != null) {
            Iterator<String> ks = saved.keys();
            while (ks.hasNext() && labels.size() < 40) {
                String k = ks.next();
                String v = saved.optString(k, "").trim();
                if (!v.isEmpty()) {
                    labels.add("💡 " + shorten(k, 40) + ": " + shorten(v, 48));
                    values.add(v);
                }
            }
        }

        if (labels.isEmpty()) {
            Toast.makeText(this, "Sync your answers in Job Agent first.", Toast.LENGTH_SHORT).show();
            return;
        }

        new AlertDialog.Builder(this)
                .setTitle("📋 Tap to insert or copy")
                .setItems(labels.toArray(new String[0]), (dlg, which) -> insertOrCopy(values.get(which)))
                .setNegativeButton("Close", null)
                .show();
    }

    private void insertOrCopy(final String text) {
        ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
        if (cm != null) cm.setPrimaryClip(ClipData.newPlainText("Job Agent", text));
        String js = "(() => {" +
                "  const v = " + JSONObject.quote(text) + ";" +
                "  const e = document.activeElement;" +
                "  if (e && (e.tagName === 'INPUT' || e.tagName === 'TEXTAREA') && !['checkbox','radio','file','submit','button','password'].includes((e.type||'').toLowerCase())) {" +
                "    const val = e.type === 'number' ? v.replace(/[^0-9.]/g, '') : v;" +
                "    const p = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;" +
                "    const d = Object.getOwnPropertyDescriptor(p, 'value');" +
                "    if (d && d.set) d.set.call(e, val); else e.value = val;" +
                "    ['input','change','blur'].forEach(t => e.dispatchEvent(new Event(t, {bubbles: true})));" +
                "    return 'inserted';" +
                "  }" +
                "  return 'copied';" +
                "})()";
        web.evaluateJavascript(js, res -> {
            boolean inserted = res != null && res.contains("inserted");
            Toast.makeText(this, inserted ? "✓ Put into focused field (and copied)" : "📋 Copied — paste into any field",
                    Toast.LENGTH_SHORT).show();
        });
    }

    private void openCurrentInChrome() {
        final String u = web.getUrl();
        if (u == null || u.isEmpty()) return;
        captureNewInputs(() -> {
            Uri uri = Uri.parse(u);
            Intent chrome = new Intent(Intent.ACTION_VIEW, uri).setPackage("com.android.chrome");
            try {
                startActivity(chrome);
            } catch (ActivityNotFoundException e) {
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (ActivityNotFoundException ignored) {}
            }
            Toast.makeText(this, "Your tailored PDFs are ready at the top of Chrome's Downloads / Recent picker!",
                    Toast.LENGTH_LONG).show();
        });
    }

    private void finishWithSave() {
        captureNewInputs(() -> {
            if (homeUrl != null && !homeUrl.isEmpty()) {
                final android.content.Context appCtx = getApplicationContext();
                final String url = homeUrl, ck = homeCookies;
                new Thread(() -> Vault.sync(appCtx, url, ck)).start();
            }
            finish();
        });
    }

    private static JSONArray parseEvalJsonArray(String raw) {
        if (raw == null || "null".equals(raw) || raw.isEmpty()) return null;
        try {
            Object tok = new org.json.JSONTokener(raw).nextValue();
            if (tok instanceof String) return new JSONArray((String) tok);
            if (tok instanceof JSONArray) return (JSONArray) tok;
        } catch (Exception ignored) {}
        return null;
    }

    private static String shorten(String s, int max) {
        if (s == null) return "";
        String clean = s.replaceAll("\\s+", " ").trim();
        return clean.length() <= max ? clean : clean.substring(0, max - 1) + "…";
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else finishWithSave();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (web != null) web.saveState(out);
    }
}
