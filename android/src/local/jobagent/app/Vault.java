package local.jobagent.app;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import android.view.autofill.AutofillManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Private on-device vault for Job Agent on Android:
 * - Caches personal form answers, remembered screening Q&A, and per-job drafted answers in internal storage.
 * - Pre-downloads tailored CVs, cover letters, combined packs, and library certificates onto the phone.
 * - Mirrors active job PDFs into Downloads/JobAgent/ (via MediaStore on Android 10+) so Chrome's Recent/Downloads
 *   picker shows them immediately at the top.
 * - Remembers new inputs typed on the phone and syncs them back to the Mac over Tailscale.
 */
public final class Vault {
    private static final Object LOCK = new Object();
    private static final Pattern SKIP_LABEL = Pattern.compile(
            "password|passwort|kennwort|privacy|datenschutz|consent|einwillig|gdpr|dsgvo|terms and conditions",
            Pattern.CASE_INSENSITIVE);

    private Vault() {}

    public static final class StoredDoc {
        public final String id;          // e.g. "app:2:cv" or "doc:abc123"
        public final String kind;        // "cv", "letter", "combined", "certificate", "reference", "reference_bundle", ...
        public final String label;       // e.g. "📄 Tailored CV"
        public final String displayName; // clean filename shown to websites, e.g. "Divya_CV.pdf"
        public final String relPath;     // path relative to filesRoot(ctx)
        public final File file;

        public StoredDoc(String id, String kind, String label, String displayName, String relPath, File file) {
            this.id = id;
            this.kind = kind == null ? "other" : kind;
            this.label = label;
            this.displayName = displayName;
            this.relPath = relPath;
            this.file = file;
        }
    }

    public static File vaultRoot(Context ctx) {
        File d = new File(ctx.getFilesDir(), "vault");
        if (!d.exists()) d.mkdirs();
        return d;
    }

    public static File filesRoot(Context ctx) {
        File d = new File(vaultRoot(ctx), "files");
        if (!d.exists()) d.mkdirs();
        return d;
    }

    public static File resolveSafeFile(Context ctx, String relPath) {
        if (relPath == null || relPath.isEmpty()) return null;
        try {
            File root = filesRoot(ctx).getCanonicalFile();
            File target = new File(root, relPath).getCanonicalFile();
            String rootPath = root.getPath();
            if (!target.getPath().startsWith(rootPath + File.separator)) return null;
            return target.isFile() ? target : null;
        } catch (Exception e) {
            return null;
        }
    }

    public static String readBase64(File f) {
        if (f == null || !f.isFile() || f.length() > 12 * 1024 * 1024) return null;
        try (InputStream in = new FileInputStream(f)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream((int) f.length());
            byte[] buf = new byte[16384];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
        } catch (Exception e) {
            return null;
        }
    }

    private static String safeName(String s) {
        if (s == null || s.isEmpty()) return "document.pdf";
        String clean = s.replaceAll("[^A-Za-z0-9._-]+", "_");
        if (!clean.toLowerCase(Locale.ROOT).endsWith(".pdf")) clean += ".pdf";
        return clean.length() > 96 ? clean.substring(clean.length() - 96) : clean;
    }

    private static String readText(File f) {
        if (f == null || !f.isFile()) return null;
        try (InputStream in = new FileInputStream(f)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            return null;
        }
    }

    private static void writeTextAtomic(File f, String content) throws Exception {
        File parent = f.getParentFile();
        if (parent != null && !parent.exists()) parent.mkdirs();
        File tmp = new File(parent, f.getName() + ".tmp");
        try (OutputStream out = new FileOutputStream(tmp)) {
            out.write(content.getBytes(StandardCharsets.UTF_8));
        }
        if (!tmp.renameTo(f)) {
            try (OutputStream out = new FileOutputStream(f)) {
                out.write(content.getBytes(StandardCharsets.UTF_8));
            }
            tmp.delete();
        }
    }

    public static JSONObject loadBundle(Context ctx) {
        synchronized (LOCK) {
            String raw = readText(new File(vaultRoot(ctx), "bundle.json"));
            if (raw == null || raw.isEmpty()) return new JSONObject();
            try {
                return new JSONObject(raw);
            } catch (Exception e) {
                return new JSONObject();
            }
        }
    }

    private static void saveBundle(Context ctx, JSONObject bundle) {
        synchronized (LOCK) {
            try {
                writeTextAtomic(new File(vaultRoot(ctx), "bundle.json"), bundle.toString());
            } catch (Exception ignored) {}
        }
    }

    public static JSONArray loadLearned(Context ctx) {
        synchronized (LOCK) {
            String raw = readText(new File(vaultRoot(ctx), "learned.json"));
            if (raw == null || raw.isEmpty()) return new JSONArray();
            try {
                return new JSONArray(raw);
            } catch (Exception e) {
                return new JSONArray();
            }
        }
    }

    public static void rememberLocal(Context ctx, String label, String value, String kind, int appId) {
        if (label == null || value == null) return;
        String cleanLabel = cleanLabel(label);
        String cleanVal = value.trim();
        if (cleanLabel.isEmpty() || cleanVal.isEmpty() || cleanVal.length() > 4000) return;
        if ("password".equalsIgnoreCase(kind) || "checkbox".equalsIgnoreCase(kind) || "consent".equalsIgnoreCase(kind)) return;
        if (SKIP_LABEL.matcher(cleanLabel).find()) return;
        synchronized (LOCK) {
            try {
                JSONArray arr = loadLearned(ctx);
                JSONArray next = new JSONArray();
                String normKey = norm(cleanLabel);
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject it = arr.optJSONObject(i);
                    if (it == null) continue;
                    if (normKey.equals(norm(it.optString("label"))) && it.optInt("app_id", 0) == appId) {
                        continue;
                    }
                    next.put(it);
                }
                JSONObject entry = new JSONObject();
                entry.put("label", cleanLabel);
                entry.put("value", cleanVal);
                entry.put("kind", kind == null ? "text" : kind);
                if (appId > 0) entry.put("app_id", appId);
                entry.put("synced", false);
                next.put(entry);
                writeTextAtomic(new File(vaultRoot(ctx), "learned.json"), next.toString());
            } catch (Exception ignored) {}
        }
    }

    public static JSONObject status(Context ctx) {
        JSONObject out = new JSONObject();
        try {
            JSONObject b = loadBundle(ctx);
            JSONArray apps = b.optJSONArray("apps");
            JSONArray docs = b.optJSONArray("docs");
            int localFiles = countPdfFiles(filesRoot(ctx));
            boolean afEnabled = false;
            try {
                AutofillManager afm = ctx.getSystemService(AutofillManager.class);
                afEnabled = afm != null && afm.hasEnabledAutofillServices();
            } catch (Exception ignored) {}
            out.put("syncedAt", b.optLong("syncedAt", 0));
            out.put("apps", apps == null ? 0 : apps.length());
            out.put("docs", docs == null ? 0 : docs.length());
            out.put("files", localFiles);
            out.put("learned", loadLearned(ctx).length());
            out.put("autofillEnabled", afEnabled);
        } catch (Exception ignored) {}
        return out;
    }

    private static int countPdfFiles(File dir) {
        if (dir == null || !dir.isDirectory()) return 0;
        int count = 0;
        File[] children = dir.listFiles();
        if (children == null) return 0;
        for (File c : children) {
            if (c.isDirectory()) count += countPdfFiles(c);
            else if (c.getName().endsWith(".pdf")) count++;
        }
        return count;
    }

    private static String originOf(String homeUrl) {
        Uri u = Uri.parse(homeUrl);
        String scheme = u.getScheme() == null ? "https" : u.getScheme();
        String authority = u.getEncodedAuthority();
        return scheme + "://" + authority;
    }

    public static JSONObject sync(Context ctx, String homeUrl, String cookies) {
        return sync(ctx, homeUrl, cookies, 0, null);
    }

    /**
     * Syncs answers + PDFs from the Mac over Tailscale.
     * Writes text answers immediately (<100ms), downloads `priorityAppId` + library docs first and fires
     * `onPriorityReady` as soon as they are ready, then finishes remaining background job PDFs.
     */
    public static JSONObject sync(Context ctx, String homeUrl, String cookies, int priorityAppId, Runnable onPriorityReady) {
        JSONObject res = new JSONObject();
        boolean firedPriority = false;
        try {
            String base = originOf(homeUrl);
            pushLearned(ctx, base, cookies);

            String raw = httpGetString(base + "/api/mobile/sync", cookies);
            JSONObject bundle = new JSONObject(raw);
            Set<String> keepRelPaths = new HashSet<>();
            File fRoot = filesRoot(ctx);

            // Pre-populate localRel for any files already on disk from an earlier sync so bundle.json is usable at once
            JSONArray docs = bundle.optJSONArray("docs");
            if (docs != null) {
                for (int i = 0; i < docs.length(); i++) {
                    JSONObject d = docs.optJSONObject(i);
                    if (d == null) continue;
                    String rel = "docs/" + safeToken(d.optString("id")) + "_" + safeName(d.optString("filename", "doc.pdf"));
                    if (new File(fRoot, rel).isFile()) d.put("localRel", rel);
                }
            }
            JSONArray apps = bundle.optJSONArray("apps");
            if (apps != null) {
                for (int i = 0; i < apps.length(); i++) {
                    JSONObject a = apps.optJSONObject(i);
                    if (a == null) continue;
                    int aid = a.optInt("app_id", 0);
                    JSONArray files = a.optJSONArray("files");
                    if (files == null || aid <= 0) continue;
                    for (int j = 0; j < files.length(); j++) {
                        JSONObject f = files.optJSONObject(j);
                        if (f == null) continue;
                        String rel = "app_" + aid + "/" + safeToken(f.optString("kind", "cv")) + "_"
                                + safeName(f.optString("filename", "file.pdf"));
                        if (new File(fRoot, rel).isFile()) f.put("localRel", rel);
                    }
                }
            }
            bundle.put("syncedAt", System.currentTimeMillis());
            saveBundle(ctx, bundle); // text answers are now live on disk immediately!

            // 1. Sync library documents (certificates, reference letters, combined bundles)
            if (docs != null) {
                for (int i = 0; i < docs.length(); i++) {
                    JSONObject d = docs.optJSONObject(i);
                    if (d == null) continue;
                    String id = d.optString("id");
                    String fname = safeName(d.optString("filename", "document.pdf"));
                    String rel = "docs/" + safeToken(id) + "_" + fname;
                    File localFile = new File(fRoot, rel);
                    String stamp = d.optLong("mtime", 0) + ":" + d.optLong("size", 0);
                    SyncFileResult dl = ensureDownloaded(base + d.optString("url"), cookies, localFile, stamp);
                    if (dl.ok) {
                        d.put("localRel", rel);
                        keepRelPaths.add(rel);
                        if (dl.changed) mirrorToDownloads(ctx, "Certificates", fname, localFile);
                    }
                }
            }

            // 2. Sync priorityAppId first if requested
            if (apps != null && priorityAppId > 0) {
                for (int i = 0; i < apps.length(); i++) {
                    JSONObject a = apps.optJSONObject(i);
                    if (a != null && a.optInt("app_id", 0) == priorityAppId) {
                        syncAppFiles(ctx, base, cookies, fRoot, a, keepRelPaths);
                        break;
                    }
                }
                bundle.put("syncedAt", System.currentTimeMillis());
                saveBundle(ctx, bundle);
                if (onPriorityReady != null) {
                    firedPriority = true;
                    onPriorityReady.run();
                }
            }

            // 3. Sync remaining apps (approved ones are already ordered first by the Mac)
            if (apps != null) {
                for (int i = 0; i < apps.length(); i++) {
                    JSONObject a = apps.optJSONObject(i);
                    if (a == null || a.optInt("app_id", 0) == priorityAppId) continue;
                    syncAppFiles(ctx, base, cookies, fRoot, a, keepRelPaths);
                }
            }

            pruneOldFiles(fRoot, "", keepRelPaths);
            bundle.put("syncedAt", System.currentTimeMillis());
            saveBundle(ctx, bundle);
            if (!firedPriority && onPriorityReady != null) {
                firedPriority = true;
                onPriorityReady.run();
            }
            JSONObject st = status(ctx);
            st.put("ok", true);
            return st;
        } catch (Exception e) {
            if (!firedPriority && onPriorityReady != null) onPriorityReady.run();
            try {
                res.put("ok", false);
                res.put("error", e.getMessage() == null ? "sync failed" : e.getMessage());
            } catch (Exception ignored) {}
            return res;
        }
    }

    private static void syncAppFiles(Context ctx, String base, String cookies, File fRoot,
                                     JSONObject a, Set<String> keepRelPaths) throws Exception {
        int appId = a.optInt("app_id", 0);
        String status = a.optString("status", "");
        String companyFolder = safeFolder(a.optString("company", "Job_" + appId));
        JSONArray files = a.optJSONArray("files");
        if (files == null || appId <= 0) return;
        for (int j = 0; j < files.length(); j++) {
            JSONObject f = files.optJSONObject(j);
            if (f == null) continue;
            String kind = safeToken(f.optString("kind", "cv"));
            String fname = safeName(f.optString("filename", kind + ".pdf"));
            String rel = "app_" + appId + "/" + kind + "_" + fname;
            File localFile = new File(fRoot, rel);
            String stamp = f.optLong("mtime", 0) + ":" + f.optLong("size", 0);
            SyncFileResult dl = ensureDownloaded(base + f.optString("url"), cookies, localFile, stamp);
            if (dl.ok) {
                f.put("localRel", rel);
                keepRelPaths.add(rel);
                if ("approved".equals(status) || "awaiting_approval".equals(status)) {
                    // Mirror into Downloads/JobAgent/<Company>/ so Chrome's Recent/Downloads picker shows it first
                    mirrorToDownloads(ctx, companyFolder, fname, localFile);
                }
            }
        }
    }

    /**
     * Mirrors a synced PDF into Android's public Downloads/JobAgent/<subFolder>/ via MediaStore (API 29+, zero
     * storage permissions needed) so Chrome's native "Upload file" picker displays it right in Recent & Downloads.
     */
    private static void mirrorToDownloads(Context ctx, String subFolder, String displayName, File src) {
        if (Build.VERSION.SDK_INT < 29 || src == null || !src.isFile() || src.length() == 0) return;
        File exportedStamp = new File(src.getParentFile(), src.getName() + ".dl");
        String wantStamp = src.length() + ":" + src.lastModified();
        if (wantStamp.equals(readText(exportedStamp))) return;

        try {
            ContentResolver cr = ctx.getContentResolver();
            String relPath = Environment.DIRECTORY_DOWNLOADS + "/JobAgent/" + subFolder + "/";
            Uri collection = MediaStore.Downloads.EXTERNAL_CONTENT_URI;

            // Remove our earlier copy with the same name so we don't create "(1)" duplicates
            try (Cursor cur = cr.query(collection, new String[]{MediaStore.MediaColumns._ID},
                    MediaStore.MediaColumns.DISPLAY_NAME + "=? AND " + MediaStore.MediaColumns.RELATIVE_PATH + "=?",
                    new String[]{displayName, relPath}, null)) {
                if (cur != null) {
                    while (cur.moveToNext()) {
                        long id = cur.getLong(0);
                        cr.delete(Uri.withAppendedPath(collection, String.valueOf(id)), null, null);
                    }
                }
            } catch (Exception ignored) {}

            ContentValues cv = new ContentValues();
            cv.put(MediaStore.MediaColumns.DISPLAY_NAME, displayName);
            cv.put(MediaStore.MediaColumns.MIME_TYPE, "application/pdf");
            cv.put(MediaStore.MediaColumns.RELATIVE_PATH, relPath);
            cv.put(MediaStore.MediaColumns.IS_PENDING, 1);
            Uri item = cr.insert(collection, cv);
            if (item == null) return;
            try (InputStream in = new FileInputStream(src); OutputStream out = cr.openOutputStream(item)) {
                if (out == null) return;
                byte[] buf = new byte[16384];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            ContentValues done = new ContentValues();
            done.put(MediaStore.MediaColumns.IS_PENDING, 0);
            cr.update(item, done, null, null);
            writeTextAtomic(exportedStamp, wantStamp);
        } catch (Exception ignored) {}
    }

    private static String safeFolder(String s) {
        String c = (s == null ? "Job" : s).replaceAll("[^A-Za-z0-9._ -]+", "").trim().replaceAll("\\s+", "_");
        return c.isEmpty() ? "Job" : (c.length() > 48 ? c.substring(0, 48) : c);
    }

    private static void pushLearned(Context ctx, String base, String cookies) {
        JSONArray learned = loadLearned(ctx);
        JSONArray unsynced = new JSONArray();
        for (int i = 0; i < learned.length(); i++) {
            JSONObject it = learned.optJSONObject(i);
            if (it != null && !it.optBoolean("synced", false)) unsynced.put(it);
        }
        if (unsynced.length() == 0) return;
        try {
            JSONObject body = new JSONObject();
            body.put("items", unsynced);
            HttpURLConnection conn = (HttpURLConnection) new URL(base + "/api/mobile/remember").openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(12000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("X-JobAgent", "1");
            conn.setRequestProperty("Origin", base);
            if (cookies != null && !cookies.isEmpty()) conn.setRequestProperty("Cookie", cookies);
            byte[] payload = body.toString().getBytes(StandardCharsets.UTF_8);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(payload);
            }
            int code = conn.getResponseCode();
            conn.disconnect();
            if (code >= 200 && code < 300) {
                synchronized (LOCK) {
                    JSONArray cur = loadLearned(ctx);
                    for (int i = 0; i < cur.length(); i++) {
                        JSONObject it = cur.optJSONObject(i);
                        if (it != null) it.put("synced", true);
                    }
                    writeTextAtomic(new File(vaultRoot(ctx), "learned.json"), cur.toString());
                }
            }
        } catch (Exception ignored) {}
    }

    private static String safeToken(String s) {
        return s == null ? "x" : s.replaceAll("[^A-Za-z0-9_-]+", "");
    }

    private static String httpGetString(String url, String cookies) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(20000);
        if (cookies != null && !cookies.isEmpty()) conn.setRequestProperty("Cookie", cookies);
        try {
            int code = conn.getResponseCode();
            if (code != 200) throw new Exception("HTTP " + code);
            try (InputStream in = conn.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                return new String(out.toByteArray(), StandardCharsets.UTF_8);
            }
        } finally {
            conn.disconnect();
        }
    }

    private static final class SyncFileResult {
        final boolean ok;
        final boolean changed;
        SyncFileResult(boolean ok, boolean changed) { this.ok = ok; this.changed = changed; }
    }

    private static SyncFileResult ensureDownloaded(String url, String cookies, File dest, String stamp) {
        File meta = new File(dest.getParentFile(), dest.getName() + ".meta");
        if (dest.isFile() && dest.length() > 0 && stamp.equals(readText(meta))) {
            return new SyncFileResult(true, false);
        }
        File parent = dest.getParentFile();
        if (parent != null && !parent.exists()) parent.mkdirs();
        File tmp = new File(parent, dest.getName() + ".tmp");
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(30000);
            if (cookies != null && !cookies.isEmpty()) conn.setRequestProperty("Cookie", cookies);
            if (conn.getResponseCode() != 200) return new SyncFileResult(dest.isFile() && dest.length() > 0, false);
            try (InputStream in = conn.getInputStream(); OutputStream out = new FileOutputStream(tmp)) {
                byte[] buf = new byte[16384];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            if (tmp.length() == 0) {
                tmp.delete();
                return new SyncFileResult(dest.isFile() && dest.length() > 0, false);
            }
            if (!tmp.renameTo(dest)) {
                try (InputStream in = new FileInputStream(tmp); OutputStream out = new FileOutputStream(dest)) {
                    byte[] buf = new byte[16384];
                    int n;
                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                }
                tmp.delete();
            }
            writeTextAtomic(meta, stamp);
            return new SyncFileResult(true, true);
        } catch (Exception e) {
            tmp.delete();
            return new SyncFileResult(dest.isFile() && dest.length() > 0, false);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static void pruneOldFiles(File dir, String prefix, Set<String> keep) {
        File[] list = dir.listFiles();
        if (list == null) return;
        for (File f : list) {
            String rel = prefix.isEmpty() ? f.getName() : prefix + "/" + f.getName();
            if (f.isDirectory()) {
                pruneOldFiles(f, rel, keep);
                File[] rem = f.listFiles();
                if (rem == null || rem.length == 0) f.delete();
            } else if (f.getName().endsWith(".meta")) {
                String baseRel = rel.substring(0, rel.length() - 5);
                if (!keep.contains(baseRel)) f.delete();
            } else if (f.getName().endsWith(".dl")) {
                String baseRel = rel.substring(0, rel.length() - 3);
                if (!keep.contains(baseRel)) f.delete();
            } else if (!keep.contains(rel)) {
                f.delete();
            }
        }
    }

    /** Documents available on-device for a specific job (or general library docs if appId <= 0). */
    public static List<StoredDoc> docsForApp(Context ctx, int appId) {
        List<StoredDoc> out = new ArrayList<>();
        JSONObject bundle = loadBundle(ctx);
        JSONArray apps = bundle.optJSONArray("apps");
        if (apps != null && appId > 0) {
            for (int i = 0; i < apps.length(); i++) {
                JSONObject a = apps.optJSONObject(i);
                if (a == null || a.optInt("app_id", 0) != appId) continue;
                JSONArray files = a.optJSONArray("files");
                if (files != null) {
                    for (int j = 0; j < files.length(); j++) {
                        JSONObject f = files.optJSONObject(j);
                        if (f == null) continue;
                        String rel = f.optString("localRel", "");
                        File file = resolveSafeFile(ctx, rel);
                        if (file != null) {
                            String kind = f.optString("kind", "other");
                            String fname = f.optString("filename", file.getName());
                            String label = f.optString("label", fname);
                            out.add(new StoredDoc("app:" + appId + ":" + kind, kind, label, fname, rel, file));
                        }
                    }
                }
                break;
            }
        }
        out.addAll(libraryDocs(ctx, bundle));
        return out;
    }

    public static List<StoredDoc> libraryDocs(Context ctx, JSONObject bundle) {
        List<StoredDoc> out = new ArrayList<>();
        JSONArray docs = (bundle != null ? bundle : loadBundle(ctx)).optJSONArray("docs");
        if (docs == null) return out;
        for (int i = 0; i < docs.length(); i++) {
            JSONObject d = docs.optJSONObject(i);
            if (d == null) continue;
            String rel = d.optString("localRel", "");
            File file = resolveSafeFile(ctx, rel);
            if (file != null) {
                String fname = d.optString("filename", file.getName());
                String type = d.optString("type", "other");
                String icon = type.startsWith("certificate") ? "🎓 " : type.startsWith("reference") ? "📝 "
                        : type.startsWith("transcript") ? "📄 " : "📎 ";
                out.add(new StoredDoc("doc:" + d.optString("id", String.valueOf(i)), type,
                        icon + d.optString("label", fname), fname, rel, file));
            }
        }
        return out;
    }

    // ---------------------------------------------------------------- URL & field matching

    public static String norm(String s) {
        if (s == null) return "";
        return s.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9äöüß]+", " ").trim();
    }

    public static String cleanLabel(String s) {
        if (s == null) return "";
        return s.replaceAll("(?i)\\(\\s*(required|optional|pflichtfeld|optionales feld)\\s*\\)", "")
                .replaceAll("\\s*\\*\\s*:?\\s*$", "")
                .replaceAll(":\\s*$", "")
                .replaceAll("\\s+", " ")
                .trim();
    }

    public static double similarity(String a, String b) {
        Set<String> wa = words(a), wb = words(b);
        if (wa.isEmpty() || wb.isEmpty()) return 0.0;
        int common = 0;
        for (String w : wa) if (wb.contains(w)) common++;
        return (double) common / Math.max(wa.size(), wb.size());
    }

    private static Set<String> words(String s) {
        Set<String> out = new HashSet<>();
        for (String w : norm(s).split(" ")) {
            if (w.length() > 2) out.add(w);
        }
        return out;
    }

    private static String hostOf(String u) {
        if (u == null || u.isEmpty()) return "";
        try {
            Uri uri = u.contains("://") ? Uri.parse(u) : Uri.parse("https://" + u);
            String h = uri.getHost();
            if (h == null) return "";
            h = h.toLowerCase(Locale.ROOT);
            return h.startsWith("www.") ? h.substring(4) : h;
        } catch (Exception e) {
            return "";
        }
    }

    private static String pathOf(String u) {
        if (u == null || !u.contains("/")) return "";
        try {
            Uri uri = u.contains("://") ? Uri.parse(u) : Uri.parse("https://" + u);
            String p = uri.getPath();
            if (p == null) return "";
            while (p.endsWith("/") && p.length() > 1) p = p.substring(0, p.length() - 1);
            return p.toLowerCase(Locale.ROOT);
        } catch (Exception e) {
            return "";
        }
    }

    public static JSONObject getAppById(JSONObject bundle, int appId) {
        JSONArray apps = bundle == null ? null : bundle.optJSONArray("apps");
        if (apps == null || appId <= 0) return null;
        for (int i = 0; i < apps.length(); i++) {
            JSONObject a = apps.optJSONObject(i);
            if (a != null && a.optInt("app_id", 0) == appId) return a;
        }
        return null;
    }

    public static JSONObject matchApp(JSONObject bundle, String pageUrlOrDomain) {
        List<JSONObject> matches = appsForDomain(bundle, pageUrlOrDomain);
        return matches.isEmpty() ? null : matches.get(0);
    }

    public static List<JSONObject> appsForDomain(JSONObject bundle, String pageUrlOrDomain) {
        List<JSONObject> ranked = new ArrayList<>();
        List<Integer> scores = new ArrayList<>();
        String targetHost = hostOf(pageUrlOrDomain);
        String targetPath = pathOf(pageUrlOrDomain);
        JSONArray apps = bundle == null ? null : bundle.optJSONArray("apps");
        if (apps == null || targetHost.isEmpty()) return ranked;

        for (int i = 0; i < apps.length(); i++) {
            JSONObject a = apps.optJSONObject(i);
            if (a == null) continue;
            JSONArray urls = a.optJSONArray("urls");
            int best = 0;
            if (urls != null) {
                for (int j = 0; j < urls.length(); j++) {
                    String u = urls.optString(j, "");
                    if (!targetHost.equals(hostOf(u))) continue;
                    int sc = 10 + commonPrefixSegments(targetPath, pathOf(u));
                    if (sc > best) best = sc;
                }
            }
            String slug = norm(a.optString("company", "")).replace(" ", "");
            if (best > 0 && !slug.isEmpty() && targetPath.replace("-", "").contains(slug)) {
                best += 25;
            }
            if (best > 0) {
                int pos = 0;
                while (pos < scores.size() && scores.get(pos) >= best) pos++;
                ranked.add(pos, a);
                scores.add(pos, best);
            }
        }
        return ranked;
    }

    private static int commonPrefixSegments(String p1, String p2) {
        if (p1.isEmpty() || p2.isEmpty()) return 0;
        String[] a = p1.split("/"), b = p2.split("/");
        int n = Math.min(a.length, b.length), score = 0;
        for (int i = 0; i < n; i++) {
            if (a[i].equals(b[i])) score += a[i].length() + 1;
            else break;
        }
        return score;
    }

    public static String hintAlias(String rawHint) {
        if (rawHint == null) return "";
        String h = rawHint.toLowerCase(Locale.ROOT).trim();
        if (h.contains("given-name") || h.equals("firstname") || h.contains("_firstname")) return "first name";
        if (h.contains("family-name") || h.equals("lastname") || h.contains("surname") || h.contains("_lastname")) return "last name";
        if (h.equals("name") || h.contains("full-name") || h.contains("_systemfield_name")) return "full name";
        if (h.contains("email") || h.contains("_systemfield_email")) return "email";
        if (h.contains("tel") || h.contains("phone")) return "phone";
        if (h.contains("postal-code") || h.contains("zip")) return "postal code";
        if (h.contains("street-address") || h.contains("address-line1")) return "street address";
        if (h.contains("address-level2")) return "city";
        if (h.equals("country") || h.contains("country-name")) return "country";
        return rawHint;
    }

    public static boolean isSensitiveOrConsent(String label) {
        return label != null && SKIP_LABEL.matcher(label).find();
    }

    public static String answerFor(String rawLabel, JSONObject bundle, JSONObject app, JSONArray learned) {
        if (rawLabel == null || bundle == null) return null;
        String cleaned = cleanLabel(rawLabel);
        if (cleaned.isEmpty() || isSensitiveOrConsent(cleaned)) return null;

        String[] parts = cleaned.split("\\|");
        List<String> candidates = new ArrayList<>();
        for (String p : parts) {
            String cp = cleanLabel(p);
            // Ignore bare UUIDs so random field names don't pollute matching
            if (cp.matches("(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")) continue;
            if (!cp.isEmpty() && !isSensitiveOrConsent(cp)) candidates.add(cp);
        }
        if (candidates.isEmpty()) return null;

        int appId = app != null ? app.optInt("app_id", 0) : 0;

        if (learned != null) {
            for (String cand : candidates) {
                String n = norm(cand);
                if (n.isEmpty()) continue;
                for (int i = learned.length() - 1; i >= 0; i--) {
                    JSONObject it = learned.optJSONObject(i);
                    if (it == null) continue;
                    int itApp = it.optInt("app_id", 0);
                    if (itApp > 0 && itApp != appId) continue;
                    if (n.equals(norm(it.optString("label")))) return it.optString("value", null);
                }
            }
        }

        JSONObject roleAnswers = app != null ? app.optJSONObject("answers") : null;
        if (roleAnswers != null) {
            for (String cand : candidates) {
                String v = exactJsonMatch(roleAnswers, cand);
                if (v != null) return v;
            }
        }

        JSONObject saved = bundle.optJSONObject("saved");
        if (saved != null) {
            for (String cand : candidates) {
                String v = exactJsonMatch(saved, cand);
                if (v != null) return v;
            }
        }

        JSONArray fields = bundle.optJSONArray("fields");
        if (fields != null) {
            // Test each candidate in order (primary title BEFORE helper/placeholder) so "Full name" beats "first name"
            for (String cand : candidates) {
                for (int i = 0; i < fields.length(); i++) {
                    JSONArray pair = fields.optJSONArray(i);
                    if (pair == null || pair.length() < 2) continue;
                    String rx = pair.optString(0, "");
                    String val = pair.optString(1, "");
                    if (rx.isEmpty() || val.isEmpty()) continue;
                    try {
                        if (Pattern.compile(rx, Pattern.CASE_INSENSITIVE).matcher(cand).find()) {
                            return val;
                        }
                    } catch (Exception ignored) {}
                }
            }
        }

        for (String cand : candidates) {
            if (roleAnswers != null) {
                String v = fuzzyJsonMatch(roleAnswers, cand, 0.80);
                if (v != null) return v;
            }
            if (learned != null) {
                String best = null;
                double bs = 0;
                for (int i = 0; i < learned.length(); i++) {
                    JSONObject it = learned.optJSONObject(i);
                    if (it == null) continue;
                    int itApp = it.optInt("app_id", 0);
                    if (itApp > 0 && itApp != appId) continue;
                    double s = similarity(it.optString("label"), cand);
                    if (s > bs) { bs = s; best = it.optString("value", null); }
                }
                if (bs >= 0.85 && best != null) return best;
            }
            if (saved != null) {
                String v = fuzzyJsonMatch(saved, cand, 0.85);
                if (v != null) return v;
            }
        }
        return null;
    }

    private static String exactJsonMatch(JSONObject obj, String cand) {
        String target = norm(cand);
        if (target.isEmpty()) return null;
        Iterator<String> keys = obj.keys();
        while (keys.hasNext()) {
            String k = keys.next();
            if (target.equals(norm(k))) {
                String v = obj.optString(k, "");
                if (!v.isEmpty()) return v;
            }
        }
        return null;
    }

    private static String fuzzyJsonMatch(JSONObject obj, String cand, double minScore) {
        String best = null;
        double bestScore = 0;
        Iterator<String> keys = obj.keys();
        while (keys.hasNext()) {
            String k = keys.next();
            double s = similarity(k, cand);
            if (s > bestScore) {
                bestScore = s;
                best = obj.optString(k, null);
            }
        }
        return bestScore >= minScore && best != null && !best.isEmpty() ? best : null;
    }

    public static int matchOptionIndex(CharSequence[] options, String want) {
        if (options == null || want == null || want.isEmpty()) return -1;
        String nw = norm(want);
        if (nw.isEmpty()) return -1;
        for (int i = 0; i < options.length; i++) {
            if (options[i] != null && nw.equals(norm(options[i].toString()))) return i;
        }
        for (int i = 0; i < options.length; i++) {
            if (options[i] == null) continue;
            String no = norm(options[i].toString());
            if (!no.isEmpty() && (no.contains(nw) || nw.contains(no))) return i;
        }
        int bestIdx = -1;
        double bestSim = 0;
        for (int i = 0; i < options.length; i++) {
            if (options[i] == null) continue;
            double s = similarity(options[i].toString(), want);
            if (s > bestSim) { bestSim = s; bestIdx = i; }
        }
        return bestSim >= 0.55 ? bestIdx : -1;
    }
}
