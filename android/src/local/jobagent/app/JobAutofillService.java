package local.jobagent.app;

import android.app.PendingIntent;
import android.app.assist.AssistStructure;
import android.app.slice.Slice;
import android.app.slice.SliceSpec;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.service.autofill.AutofillService;
import android.service.autofill.Dataset;
import android.service.autofill.FillCallback;
import android.service.autofill.FillContext;
import android.service.autofill.FillRequest;
import android.service.autofill.FillResponse;
import android.service.autofill.InlinePresentation;
import android.service.autofill.SaveCallback;
import android.service.autofill.SaveInfo;
import android.service.autofill.SaveRequest;
import android.text.InputType;
import android.util.Pair;
import android.view.View;
import android.view.ViewStructure;
import android.view.autofill.AutofillId;
import android.view.autofill.AutofillValue;
import android.view.inputmethod.InlineSuggestionsRequest;
import android.widget.RemoteViews;
import android.widget.inline.InlinePresentationSpec;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * Android system-wide AutofillService for Chrome & mobile browsers:
 * - Supports BOTH Android 11+ keyboard inline chips (Gboard / Samsung Keyboard) and dropdown menus.
 * - Disables Android's strict prefix filter (ANY_TEXT) so suggestions never vanish while typing.
 * - Guarantees suggestions on EVERY focused non-password input (even UUID-named custom React/Ashby fields),
 *   smartly ordered by field inputType (Number -> Salary, Phone -> Phone, Email -> Email) while filling all
 *   other matched fields on the page in the same tap.
 */
@SuppressWarnings("deprecation")
public class JobAutofillService extends AutofillService {
    private static final Pattern ANY_TEXT = Pattern.compile(".*", Pattern.DOTALL);
    private static final Pattern NOISE_LABEL = Pattern.compile(
            "^(required|optional|\\*|pflichtfeld|upload file|autofill from resume|drag and drop.*)$",
            Pattern.CASE_INSENSITIVE);
    private static final String INLINE_V1 = "androidx.autofill.inline.ui.version:v1";

    private static final class FieldNode {
        final AutofillId id;
        final int type;
        final int inputType;
        final CharSequence[] options;
        final String label;
        final String currentText;
        final boolean focused;

        FieldNode(AutofillId id, int type, int inputType, CharSequence[] options,
                  String label, String currentText, boolean focused) {
            this.id = id;
            this.type = type;
            this.inputType = inputType;
            this.options = options;
            this.label = label;
            this.currentText = currentText;
            this.focused = focused;
        }
    }

    private static final class PageScan {
        String webDomain = "";
        String urlBar = "";
        final List<String> recentLabels = new ArrayList<>();
        final List<FieldNode> fields = new ArrayList<>();

        void pushLabel(String txt) {
            if (txt == null) return;
            String c = txt.replaceAll("\\s+", " ").trim();
            if (c.length() < 2 || c.length() > 130 || NOISE_LABEL.matcher(c).matches()) return;
            // Ignore helper sentences if we already saw a crisp field title right before them
            if (!recentLabels.isEmpty() && c.toLowerCase(Locale.ROOT).startsWith("please enter ")) return;
            recentLabels.add(c);
            if (recentLabels.size() > 2) recentLabels.remove(0);
        }

        String consumeLabels() {
            if (recentLabels.isEmpty()) return "";
            // Most recent clean label first, earlier heading second
            StringBuilder sb = new StringBuilder();
            for (int i = recentLabels.size() - 1; i >= 0; i--) {
                if (sb.length() > 0) sb.append(" | ");
                sb.append(recentLabels.get(i));
            }
            recentLabels.clear();
            return sb.toString();
        }

        String bestUrl() {
            if (!urlBar.isEmpty() && (urlBar.contains("/") || urlBar.contains("."))) {
                return urlBar.startsWith("http") ? urlBar : "https://" + urlBar;
            }
            return webDomain.isEmpty() ? "" : "https://" + webDomain;
        }
    }

    @Override
    public void onFillRequest(FillRequest request, CancellationSignal cancellationSignal, FillCallback callback) {
        try {
            List<FillContext> contexts = request.getFillContexts();
            if (contexts == null || contexts.isEmpty()) {
                callback.onSuccess(null);
                return;
            }
            AssistStructure structure = contexts.get(contexts.size() - 1).getStructure();
            String pkg = structure.getActivityComponent() != null ? structure.getActivityComponent().getPackageName() : "";
            if (getPackageName().equals(pkg)) {
                callback.onSuccess(null);
                return;
            }

            PageScan scan = new PageScan();
            for (int i = 0; i < structure.getWindowNodeCount(); i++) {
                walk(structure.getWindowNodeAt(i).getRootViewNode(), scan);
            }
            if (scan.fields.isEmpty()) {
                callback.onSuccess(null);
                return;
            }

            JSONObject bundle = Vault.loadBundle(this);
            JSONArray learned = Vault.loadLearned(this);
            String pageUrl = scan.bestUrl();
            List<JSONObject> domainApps = Vault.appsForDomain(bundle, pageUrl);
            JSONObject primaryApp = domainApps.isEmpty() ? null : domainApps.get(0);

            FieldNode focused = null;
            for (FieldNode f : scan.fields) {
                if (f.focused) { focused = f; break; }
            }
            if (focused == null) focused = scan.fields.get(0);

            List<InlinePresentationSpec> inlineSpecs = null;
            int maxInline = 0;
            if (Build.VERSION.SDK_INT >= 30) {
                InlineSuggestionsRequest isr = request.getInlineSuggestionsRequest();
                if (isr != null) {
                    inlineSpecs = isr.getInlinePresentationSpecs();
                    maxInline = isr.getMaxSuggestionCount();
                }
            }

            FillResponse.Builder resp = new FillResponse.Builder();
            int datasetsAdded = 0;

            // Precompute all confidently matched fields across the whole page
            List<Pair<FieldNode, AutofillValue>> pageMatches = computeMatches(scan.fields, bundle, primaryApp, learned);
            AutofillValue focusedMatch = null;
            for (Pair<FieldNode, AutofillValue> m : pageMatches) {
                if (m.first == focused) { focusedMatch = m.second; break; }
            }

            // 1. If the focused field itself matched, offer the 1-tap full-page fill first!
            if (focusedMatch != null) {
                String company = primaryApp != null ? primaryApp.optString("company", "") : "";
                String title = !company.isEmpty() ? "✨ Fill " + company : "✨ Fill all (" + pageMatches.size() + ")";
                String preview = previewValue(focused, focusedMatch);
                String sub = pageMatches.size() + " fields · " + shorten(preview, 34);
                InlinePresentation inline = makeInline(inlineSpecs, datasetsAdded, maxInline, title, preview);
                Dataset ds = buildDataset(pageMatches, title, sub, inline);
                if (ds != null) {
                    resp.addDataset(ds);
                    datasetsAdded++;
                }
            }

            // 2. Always offer smartly ranked individual values for `focused` (AND include other pageMatches so
            //    picking ANY item on an unlabeled/UUID field fills both this field AND the rest of the form!)
            if (focused.type == View.AUTOFILL_TYPE_TEXT && !Vault.isSensitiveOrConsent(focused.label)) {
                Map<String, String> quickChoices = buildRankedChoices(focused, bundle, primaryApp, learned);
                for (Map.Entry<String, String> entry : quickChoices.entrySet()) {
                    if (datasetsAdded >= 10) break;
                    String val = entry.getValue();
                    if (val == null || val.isEmpty()) continue;
                    if (focusedMatch != null && focusedMatch.isText()
                            && val.equals(String.valueOf(focusedMatch.getTextValue()))) {
                        continue; // already covered by dataset #1
                    }
                    String chipTitle = entry.getKey();
                    String chipSub = shorten(val, 46) + (!pageMatches.isEmpty() && focusedMatch == null
                            ? "  (+ " + pageMatches.size() + " other fields)" : "");
                    InlinePresentation inline = makeInline(inlineSpecs, datasetsAdded, maxInline, chipTitle, shorten(val, 24));

                    List<Pair<FieldNode, AutofillValue>> items = new ArrayList<>();
                    items.add(new Pair<>(focused, AutofillValue.forText(val)));
                    if (focusedMatch == null) {
                        for (Pair<FieldNode, AutofillValue> pm : pageMatches) {
                            if (pm.first != focused) items.add(pm);
                        }
                    }
                    Dataset ds = buildDataset(items, chipTitle, chipSub, inline);
                    if (ds != null) {
                        resp.addDataset(ds);
                        datasetsAdded++;
                    }
                }
            } else if (focused.type == View.AUTOFILL_TYPE_LIST && focusedMatch == null && focused.options != null) {
                // Unmatched <select>: try matching against saved custom answers or offer saved choices
                JSONObject saved = bundle.optJSONObject("saved");
                if (saved != null) {
                    Iterator<String> ks = saved.keys();
                    while (ks.hasNext() && datasetsAdded < 6) {
                        String k = ks.next();
                        String v = saved.optString(k, "");
                        int idx = Vault.matchOptionIndex(focused.options, v);
                        if (idx >= 0) {
                            String optTxt = String.valueOf(focused.options[idx]);
                            InlinePresentation inline = makeInline(inlineSpecs, datasetsAdded, maxInline, "✨ " + optTxt, k);
                            List<Pair<FieldNode, AutofillValue>> items = new ArrayList<>();
                            items.add(new Pair<>(focused, AutofillValue.forList(idx)));
                            for (Pair<FieldNode, AutofillValue> pm : pageMatches) {
                                if (pm.first != focused) items.add(pm);
                            }
                            Dataset ds = buildDataset(items, "✨ " + optTxt, "Saved: " + shorten(k, 36), inline);
                            if (ds != null) { resp.addDataset(ds); datasetsAdded++; }
                        }
                    }
                }
            }

            // 3. Alternative job packs if multiple active applications share this ATS domain
            for (int i = 1; i < Math.min(3, domainApps.size()); i++) {
                JSONObject altApp = domainApps.get(i);
                List<Pair<FieldNode, AutofillValue>> altMatches = computeMatches(scan.fields, bundle, altApp, learned);
                boolean hasFocused = false;
                for (Pair<FieldNode, AutofillValue> m : altMatches) if (m.first == focused) hasFocused = true;
                if (hasFocused) {
                    String t = "🏢 " + altApp.optString("company", "Other job");
                    String s = shorten(altApp.optString("title", ""), 42);
                    InlinePresentation inline = makeInline(inlineSpecs, datasetsAdded, maxInline, t, s);
                    Dataset ds = buildDataset(altMatches, t, s, inline);
                    if (ds != null) { resp.addDataset(ds); datasetsAdded++; }
                }
            }

            // 4. SaveInfo to learn newly typed answers
            List<AutofillId> saveIds = new ArrayList<>();
            for (FieldNode f : scan.fields) {
                if (f.type == View.AUTOFILL_TYPE_TEXT && saveIds.size() < 20) saveIds.add(f.id);
            }
            if (datasetsAdded > 0 && !saveIds.isEmpty()) {
                resp.setSaveInfo(new SaveInfo.Builder(SaveInfo.SAVE_DATA_TYPE_GENERIC, saveIds.toArray(new AutofillId[0]))
                        .setFlags(SaveInfo.FLAG_SAVE_ON_ALL_VIEWS_INVISIBLE)
                        .build());
            }

            callback.onSuccess(datasetsAdded > 0 ? resp.build() : null);
        } catch (Exception e) {
            callback.onSuccess(null);
        }
    }

    private List<Pair<FieldNode, AutofillValue>> computeMatches(List<FieldNode> fields, JSONObject bundle,
                                                                JSONObject app, JSONArray learned) {
        List<Pair<FieldNode, AutofillValue>> matched = new ArrayList<>();
        for (FieldNode f : fields) {
            if (f.label.isEmpty()) continue;
            String val = Vault.answerFor(f.label, bundle, app, learned);
            if (val == null || val.isEmpty()) continue;
            if (f.type == View.AUTOFILL_TYPE_TEXT) {
                if ((f.inputType & InputType.TYPE_MASK_CLASS) == InputType.TYPE_CLASS_NUMBER) {
                    String digits = val.replaceAll("[^0-9.]", "");
                    if (!digits.isEmpty()) val = digits;
                }
                matched.add(new Pair<>(f, AutofillValue.forText(val)));
            } else if (f.type == View.AUTOFILL_TYPE_LIST) {
                int idx = Vault.matchOptionIndex(f.options, val);
                if (idx >= 0) matched.add(new Pair<>(f, AutofillValue.forList(idx)));
            }
        }
        return matched;
    }

    private Map<String, String> buildRankedChoices(FieldNode focused, JSONObject bundle, JSONObject app, JSONArray learned) {
        Map<String, String> out = new LinkedHashMap<>();
        int cls = focused.inputType & InputType.TYPE_MASK_CLASS;
        int var = focused.inputType & InputType.TYPE_MASK_VARIATION;

        // Prioritize by HTML/Android inputType when Chrome hid the label!
        if (cls == InputType.TYPE_CLASS_NUMBER) {
            putChoice(out, "💰 Salary", digitsOnly(Vault.answerFor("salary", bundle, app, learned)));
            JSONObject saved = bundle.optJSONObject("saved");
            if (saved != null) {
                Iterator<String> ks = saved.keys();
                while (ks.hasNext()) {
                    String k = ks.next();
                    String d = digitsOnly(saved.optString(k, ""));
                    if (!d.isEmpty()) putChoice(out, "💰 " + shorten(k, 26), d);
                }
            }
            return out;
        }
        if (cls == InputType.TYPE_CLASS_PHONE) {
            putChoice(out, "📞 Phone", Vault.answerFor("phone", bundle, app, learned));
        }
        if (var == InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS || var == InputType.TYPE_TEXT_VARIATION_WEB_EMAIL_ADDRESS) {
            putChoice(out, "✉️ Email", Vault.answerFor("email", bundle, app, learned));
        }
        if (var == InputType.TYPE_TEXT_VARIATION_URI) {
            putChoice(out, "🔗 LinkedIn", Vault.answerFor("linkedin", bundle, app, learned));
            putChoice(out, "💻 GitHub", Vault.answerFor("github", bundle, app, learned));
            putChoice(out, "🌐 Website", Vault.answerFor("website", bundle, app, learned));
        }

        // Job-specific drafted answers
        if (app != null) {
            JSONObject ans = app.optJSONObject("answers");
            if (ans != null) {
                Iterator<String> ks = ans.keys();
                while (ks.hasNext()) {
                    String k = ks.next();
                    putChoice(out, "📋 " + shorten(k, 28), ans.optString(k, "").trim());
                }
            }
        }

        // Core profile fields so EVERY text input in Chrome always offers your details
        putChoice(out, "👤 Full name", Vault.answerFor("full name", bundle, app, learned));
        putChoice(out, "✉️ Email", Vault.answerFor("email", bundle, app, learned));
        putChoice(out, "📞 Phone", Vault.answerFor("phone", bundle, app, learned));
        putChoice(out, "📍 Location", Vault.answerFor("city", bundle, app, learned));
        putChoice(out, "💰 Salary", Vault.answerFor("salary", bundle, app, learned));
        putChoice(out, "📅 Start / Notice", Vault.answerFor("start date", bundle, app, learned));
        putChoice(out, "🔗 LinkedIn", Vault.answerFor("linkedin", bundle, app, learned));
        putChoice(out, "💻 GitHub", Vault.answerFor("github", bundle, app, learned));
        putChoice(out, "🪪 Work permit", Vault.answerFor("work permit", bundle, app, learned));
        putChoice(out, "👤 First name", Vault.answerFor("first name", bundle, app, learned));
        putChoice(out, "👤 Last name", Vault.answerFor("last name", bundle, app, learned));

        JSONObject saved = bundle.optJSONObject("saved");
        if (saved != null) {
            Iterator<String> ks = saved.keys();
            while (ks.hasNext() && out.size() < 14) {
                String k = ks.next();
                putChoice(out, "💡 " + shorten(k, 26), saved.optString(k, "").trim());
            }
        }
        return out;
    }

    private static void putChoice(Map<String, String> map, String label, String val) {
        if (val != null && !val.trim().isEmpty() && !map.containsValue(val.trim())) {
            map.put(label, val.trim());
        }
    }

    private static String digitsOnly(String s) {
        return s == null ? "" : s.replaceAll("[^0-9]", "");
    }

    private Dataset buildDataset(List<Pair<FieldNode, AutofillValue>> items, String title, String subtitle,
                                 InlinePresentation inline) {
        if (items == null || items.isEmpty()) return null;
        RemoteViews view = makeView(title, subtitle);
        Dataset.Builder ds = new Dataset.Builder(view);
        for (Pair<FieldNode, AutofillValue> item : items) {
            if (item.first.type == View.AUTOFILL_TYPE_LIST) {
                // List fields don't take regex text filters
                if (Build.VERSION.SDK_INT >= 30 && inline != null) {
                    ds.setValue(item.first.id, item.second, view, inline);
                } else {
                    ds.setValue(item.first.id, item.second, view);
                }
            } else {
                // ANY_TEXT disables Android's default prefix filter so suggestions stay visible!
                if (Build.VERSION.SDK_INT >= 30 && inline != null) {
                    ds.setValue(item.first.id, item.second, ANY_TEXT, view, inline);
                } else {
                    ds.setValue(item.first.id, item.second, ANY_TEXT, view);
                }
            }
        }
        return ds.build();
    }

    private InlinePresentation makeInline(List<InlinePresentationSpec> specs, int index, int maxCount,
                                          String title, String subtitle) {
        if (Build.VERSION.SDK_INT < 30 || specs == null || specs.isEmpty() || index >= maxCount) return null;
        try {
            InlinePresentationSpec spec = specs.get(Math.min(index, specs.size() - 1));
            Bundle style = spec.getStyle();
            if (style == null || !style.containsKey(INLINE_V1)) return null;

            Slice.Builder sb = new Slice.Builder(Uri.parse("inline.slice"), new SliceSpec(INLINE_V1, 1));
            sb.addText(title, null, Collections.singletonList("inline_title"));
            if (subtitle != null && !subtitle.isEmpty()) {
                sb.addText(subtitle, null, Collections.singletonList("inline_subtitle"));
            }
            int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0);
            PendingIntent attr = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), flags);
            Slice attrSlice = new Slice.Builder(sb).addHints(Collections.singletonList("inline_attribution")).build();
            sb.addAction(attr, attrSlice, null);
            return new InlinePresentation(sb.build(), spec, false);
        } catch (Exception e) {
            return null;
        }
    }

    private static String previewValue(FieldNode f, AutofillValue av) {
        if (av.isText() && av.getTextValue() != null) return av.getTextValue().toString();
        if (av.isList() && f.options != null) {
            int idx = av.getListValue();
            if (idx >= 0 && idx < f.options.length && f.options[idx] != null) return f.options[idx].toString();
        }
        return "ready";
    }

    @Override
    public void onSaveRequest(SaveRequest request, SaveCallback callback) {
        try {
            List<FillContext> contexts = request.getFillContexts();
            if (contexts != null && !contexts.isEmpty()) {
                AssistStructure structure = contexts.get(contexts.size() - 1).getStructure();
                PageScan scan = new PageScan();
                for (int i = 0; i < structure.getWindowNodeCount(); i++) {
                    walk(structure.getWindowNodeAt(i).getRootViewNode(), scan);
                }
                JSONObject bundle = Vault.loadBundle(this);
                JSONObject app = Vault.matchApp(bundle, scan.bestUrl());
                int appId = app != null ? app.optInt("app_id", 0) : 0;
                for (FieldNode f : scan.fields) {
                    if (f.type != View.AUTOFILL_TYPE_TEXT || f.currentText.isEmpty()) continue;
                    String primaryLabel = f.label.split("\\|")[0].trim();
                    if (!primaryLabel.isEmpty() && !Vault.isSensitiveOrConsent(primaryLabel)) {
                        Vault.rememberLocal(this, primaryLabel, f.currentText, "text", appId);
                    }
                }
            }
        } catch (Exception ignored) {}
        callback.onSuccess();
    }

    private void walk(AssistStructure.ViewNode node, PageScan scan) {
        if (node == null) return;
        String dom = node.getWebDomain();
        if (dom != null && !dom.isEmpty() && scan.webDomain.isEmpty()) {
            scan.webDomain = dom;
        }
        String idEntry = node.getIdEntry();
        if (idEntry != null && scan.urlBar.isEmpty()) {
            String low = idEntry.toLowerCase(Locale.ROOT);
            if (low.contains("url_bar") || low.contains("location_bar") || low.contains("mozac_browser_toolbar_url")) {
                CharSequence t = node.getText();
                if (t != null && t.length() > 3) scan.urlBar = t.toString().trim();
            }
        }

        int afType = node.getAutofillType();
        AutofillId afId = node.getAutofillId();
        boolean visible = node.getVisibility() == View.VISIBLE;

        // Capture <label> containers directly (even when split into child spans like <span>Phone</span><span>*</span>)
        ViewStructure.HtmlInfo html = node.getHtmlInfo();
        if (visible && html != null && ("label".equalsIgnoreCase(html.getTag()) || "legend".equalsIgnoreCase(html.getTag()))) {
            String labelText = collectText(node);
            if (!labelText.isEmpty()) {
                scan.pushLabel(labelText);
                return;
            }
        }

        if (visible && afId != null && (afType == View.AUTOFILL_TYPE_TEXT || afType == View.AUTOFILL_TYPE_LIST)) {
            if (!isPasswordOrExcludedNode(node)) {
                String nearby = scan.consumeLabels();
                String label = buildFieldLabel(node, nearby);
                if (!Vault.isSensitiveOrConsent(label)) {
                    String cur = "";
                    AutofillValue av = node.getAutofillValue();
                    if (av != null && av.isText() && av.getTextValue() != null) {
                        cur = av.getTextValue().toString().trim();
                    } else if (node.getText() != null) {
                        cur = node.getText().toString().trim();
                    }
                    // Keep even unlabeled inputs so focused fallback suggestions ALWAYS appear!
                    scan.fields.add(new FieldNode(afId, afType, node.getInputType(),
                            node.getAutofillOptions(), label, cur, node.isFocused()));
                }
            }
        } else if (visible && node.getChildCount() == 0 && node.getText() != null) {
            scan.pushLabel(node.getText().toString());
        }

        int count = node.getChildCount();
        for (int i = 0; i < count; i++) {
            walk(node.getChildAt(i), scan);
        }
    }

    private static String collectText(AssistStructure.ViewNode node) {
        if (node == null) return "";
        StringBuilder sb = new StringBuilder();
        if (node.getText() != null && node.getText().length() > 0) {
            sb.append(node.getText()).append(" ");
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            String sub = collectText(node.getChildAt(i));
            if (!sub.isEmpty()) sb.append(sub).append(" ");
        }
        return sb.toString().replaceAll("\\s+", " ").trim();
    }

    private static boolean isPasswordOrExcludedNode(AssistStructure.ViewNode node) {
        int it = node.getInputType();
        int variation = it & InputType.TYPE_MASK_VARIATION;
        if (variation == InputType.TYPE_TEXT_VARIATION_PASSWORD
                || variation == InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD
                || variation == InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                || variation == InputType.TYPE_NUMBER_VARIATION_PASSWORD) {
            return true;
        }
        String[] hints = node.getAutofillHints();
        if (hints != null) {
            for (String h : hints) {
                if (h != null && h.toLowerCase(Locale.ROOT).contains("password")) return true;
            }
        }
        ViewStructure.HtmlInfo html = node.getHtmlInfo();
        if (html != null && html.getAttributes() != null) {
            for (Pair<String, String> attr : html.getAttributes()) {
                if (attr == null || attr.first == null || attr.second == null) continue;
                String k = attr.first.toLowerCase(Locale.ROOT);
                String v = attr.second.toLowerCase(Locale.ROOT);
                if (("type".equals(k) || "autocomplete".equals(k)) && v.contains("password")) return true;
                if ("type".equals(k) && ("hidden".equals(v) || "file".equals(v) || "checkbox".equals(v)
                        || "submit".equals(v) || "button".equals(v))) return true;
            }
        }
        return false;
    }

    private static String buildFieldLabel(AssistStructure.ViewNode node, String nearbyLabel) {
        List<String> parts = new ArrayList<>();
        ViewStructure.HtmlInfo html = node.getHtmlInfo();
        String aria = null, placeholder = null, name = null, id = null, auto = null, labelAttr = null;
        if (html != null && html.getAttributes() != null) {
            for (Pair<String, String> a : html.getAttributes()) {
                if (a == null || a.first == null || a.second == null || a.second.trim().isEmpty()) continue;
                String k = a.first.toLowerCase(Locale.ROOT);
                String v = a.second.trim();
                if ("label".equals(k)) labelAttr = v;
                else if ("aria-label".equals(k)) aria = v;
                else if ("placeholder".equals(k)) placeholder = v;
                else if ("autocomplete".equals(k)) auto = Vault.hintAlias(v);
                else if ("name".equals(k)) name = Vault.hintAlias(v);
                else if ("id".equals(k)) id = Vault.hintAlias(v);
            }
        }
        if (labelAttr != null) parts.add(labelAttr);
        if (aria != null) parts.add(aria);
        if (nearbyLabel != null && !nearbyLabel.isEmpty()) parts.add(nearbyLabel);
        if (node.getHint() != null && !node.getHint().trim().isEmpty()) parts.add(node.getHint().trim());
        if (node.getContentDescription() != null && node.getContentDescription().length() > 0) {
            parts.add(node.getContentDescription().toString().trim());
        }
        if (placeholder != null) parts.add(placeholder);
        if (auto != null && !"off".equalsIgnoreCase(auto) && !"on".equalsIgnoreCase(auto)) parts.add(auto);
        String[] hints = node.getAutofillHints();
        if (hints != null) {
            for (String h : hints) {
                String alias = Vault.hintAlias(h);
                if (!alias.isEmpty()) parts.add(alias);
            }
        }
        if (name != null) parts.add(name);
        if (id != null && id.length() < 50) parts.add(id);
        if (node.getIdEntry() != null && !node.getIdEntry().contains("url_bar")) {
            parts.add(Vault.hintAlias(node.getIdEntry()));
        }

        StringBuilder sb = new StringBuilder();
        for (String p : parts) {
            if (p == null || p.isEmpty()) continue;
            if (sb.length() > 0) sb.append(" | ");
            sb.append(p);
        }
        return sb.toString();
    }

    private RemoteViews makeView(String title, String subtitle) {
        RemoteViews rv = new RemoteViews(getPackageName(), R.layout.autofill_item);
        rv.setTextViewText(android.R.id.text1, title);
        rv.setTextViewText(android.R.id.text2, subtitle);
        return rv;
    }

    private static String shorten(String s, int max) {
        if (s == null) return "";
        String clean = s.replaceAll("\\s+", " ").trim();
        return clean.length() <= max ? clean : clean.substring(0, max - 1) + "…";
    }
}
