package local.jobagent.app;

import android.database.Cursor;
import android.database.MatrixCursor;
import android.os.CancellationSignal;
import android.os.ParcelFileDescriptor;
import android.provider.DocumentsContract.Document;
import android.provider.DocumentsContract.Root;
import android.provider.DocumentsProvider;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileNotFoundException;
import java.util.List;
import java.util.Locale;

/**
 * Exposes synced tailored CVs, cover letters, combined packs, and certificates directly inside
 * Android's native system file picker (used by Chrome's "Upload file" button).
 */
public class JobDocumentsProvider extends DocumentsProvider {
    public static final String AUTHORITY = "local.jobagent.app.documents";

    private static final String[] DEFAULT_ROOT_PROJECTION = new String[]{
            Root.COLUMN_ROOT_ID,
            Root.COLUMN_FLAGS,
            Root.COLUMN_ICON,
            Root.COLUMN_TITLE,
            Root.COLUMN_SUMMARY,
            Root.COLUMN_DOCUMENT_ID
    };

    private static final String[] DEFAULT_DOCUMENT_PROJECTION = new String[]{
            Document.COLUMN_DOCUMENT_ID,
            Document.COLUMN_MIME_TYPE,
            Document.COLUMN_DISPLAY_NAME,
            Document.COLUMN_LAST_MODIFIED,
            Document.COLUMN_FLAGS,
            Document.COLUMN_SIZE,
            Document.COLUMN_SUMMARY
    };

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Cursor queryRoots(String[] projection) {
        MatrixCursor result = new MatrixCursor(projection != null ? projection : DEFAULT_ROOT_PROJECTION);
        JSONObject st = Vault.status(getContext());
        int files = st.optInt("files", 0);
        String summary = files > 0 ? files + " PDFs synced on phone" : "Open Job Agent once to sync your CVs";
        MatrixCursor.RowBuilder row = result.newRow();
        row.add(Root.COLUMN_ROOT_ID, "jobagent");
        row.add(Root.COLUMN_FLAGS, Root.FLAG_LOCAL_ONLY | Root.FLAG_SUPPORTS_SEARCH);
        row.add(Root.COLUMN_ICON, R.mipmap.ic_launcher);
        row.add(Root.COLUMN_TITLE, "Job Agent");
        row.add(Root.COLUMN_SUMMARY, summary);
        row.add(Root.COLUMN_DOCUMENT_ID, "root");
        return result;
    }

    @Override
    public Cursor queryDocument(String documentId, String[] projection) throws FileNotFoundException {
        MatrixCursor result = new MatrixCursor(projection != null ? projection : DEFAULT_DOCUMENT_PROJECTION);
        if ("root".equals(documentId)) {
            addFolderRow(result, "root", "Job Agent", "Tailored CVs, letters & certificates");
            return result;
        }
        if ("docs".equals(documentId)) {
            addFolderRow(result, "docs", "Certificates & Reference Letters", "Synced from your Documents library");
            return result;
        }
        if (documentId != null && documentId.startsWith("app:")) {
            int appId = parseAppId(documentId.substring(4));
            JSONObject app = Vault.getAppById(Vault.loadBundle(getContext()), appId);
            if (app == null) throw new FileNotFoundException("Unknown job folder");
            addFolderRow(result, documentId, app.optString("company", "Job") + " — " + app.optString("title", ""),
                    "Tailored CV & application files");
            return result;
        }
        if (documentId != null && documentId.startsWith("file:")) {
            // Format: file:<displayName>|<relPath>
            FileSpec spec = parseFileDocId(documentId);
            File f = spec == null ? null : Vault.resolveSafeFile(getContext(), spec.relPath);
            if (f == null) throw new FileNotFoundException("File not found");
            addFileRow(result, documentId, spec.displayName, spec.summary, f);
            return result;
        }
        throw new FileNotFoundException("Unknown document: " + documentId);
    }

    @Override
    public Cursor queryChildDocuments(String parentDocumentId, String[] projection, String sortOrder)
            throws FileNotFoundException {
        MatrixCursor result = new MatrixCursor(projection != null ? projection : DEFAULT_DOCUMENT_PROJECTION);
        JSONObject bundle = Vault.loadBundle(getContext());

        if ("root".equals(parentDocumentId)) {
            JSONArray apps = bundle.optJSONArray("apps");
            if (apps != null) {
                for (int i = 0; i < apps.length(); i++) {
                    JSONObject a = apps.optJSONObject(i);
                    if (a == null) continue;
                    int appId = a.optInt("app_id", 0);
                    List<Vault.StoredDoc> docs = Vault.docsForApp(getContext(), appId);
                    boolean hasOwn = false;
                    for (Vault.StoredDoc d : docs) {
                        if (d.id.startsWith("app:")) { hasOwn = true; break; }
                    }
                    if (hasOwn) {
                        addFolderRow(result, "app:" + appId,
                                a.optString("company", "Company") + " — " + a.optString("title", "Role"),
                                "Tap for tailored CV & letter");
                    }
                }
            }
            List<Vault.StoredDoc> lib = Vault.libraryDocs(getContext(), bundle);
            if (!lib.isEmpty()) {
                addFolderRow(result, "docs", "Certificates & Reference Letters", lib.size() + " document(s)");
            }
            return result;
        }

        if ("docs".equals(parentDocumentId)) {
            for (Vault.StoredDoc d : Vault.libraryDocs(getContext(), bundle)) {
                String docId = makeFileDocId(d.displayName, d.label, d.relPath);
                addFileRow(result, docId, d.displayName, d.label, d.file);
            }
            return result;
        }

        if (parentDocumentId != null && parentDocumentId.startsWith("app:")) {
            int appId = parseAppId(parentDocumentId.substring(4));
            for (Vault.StoredDoc d : Vault.docsForApp(getContext(), appId)) {
                String docId = makeFileDocId(d.displayName, d.label, d.relPath);
                addFileRow(result, docId, d.displayName, d.label, d.file);
            }
            return result;
        }
        return result;
    }

    @Override
    public Cursor querySearchDocuments(String rootId, String query, String[] projection) {
        MatrixCursor result = new MatrixCursor(projection != null ? projection : DEFAULT_DOCUMENT_PROJECTION);
        String q = query == null ? "" : query.toLowerCase(Locale.ROOT).trim();
        JSONObject bundle = Vault.loadBundle(getContext());
        JSONArray apps = bundle.optJSONArray("apps");
        if (apps != null) {
            for (int i = 0; i < apps.length(); i++) {
                JSONObject a = apps.optJSONObject(i);
                if (a == null) continue;
                int appId = a.optInt("app_id", 0);
                String prefix = a.optString("company", "") + " " + a.optString("title", "");
                for (Vault.StoredDoc d : Vault.docsForApp(getContext(), appId)) {
                    if (!d.id.startsWith("app:")) continue;
                    String hay = (prefix + " " + d.displayName + " " + d.label).toLowerCase(Locale.ROOT);
                    if (q.isEmpty() || hay.contains(q)) {
                        String summary = a.optString("company", "") + " · " + d.label;
                        addFileRow(result, makeFileDocId(d.displayName, summary, d.relPath), d.displayName, summary, d.file);
                    }
                }
            }
        }
        for (Vault.StoredDoc d : Vault.libraryDocs(getContext(), bundle)) {
            String hay = (d.displayName + " " + d.label).toLowerCase(Locale.ROOT);
            if (q.isEmpty() || hay.contains(q)) {
                addFileRow(result, makeFileDocId(d.displayName, d.label, d.relPath), d.displayName, d.label, d.file);
            }
        }
        return result;
    }

    @Override
    public ParcelFileDescriptor openDocument(String documentId, String mode, CancellationSignal signal)
            throws FileNotFoundException {
        FileSpec spec = parseFileDocId(documentId);
        File file = spec == null ? null : Vault.resolveSafeFile(getContext(), spec.relPath);
        if (file == null) throw new FileNotFoundException("No such file");
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    private static void addFolderRow(MatrixCursor c, String id, String name, String summary) {
        MatrixCursor.RowBuilder row = c.newRow();
        row.add(Document.COLUMN_DOCUMENT_ID, id);
        row.add(Document.COLUMN_MIME_TYPE, Document.MIME_TYPE_DIR);
        row.add(Document.COLUMN_DISPLAY_NAME, name);
        row.add(Document.COLUMN_LAST_MODIFIED, System.currentTimeMillis());
        row.add(Document.COLUMN_FLAGS, 0);
        row.add(Document.COLUMN_SIZE, null);
        row.add(Document.COLUMN_SUMMARY, summary);
    }

    private static void addFileRow(MatrixCursor c, String id, String displayName, String summary, File f) {
        MatrixCursor.RowBuilder row = c.newRow();
        row.add(Document.COLUMN_DOCUMENT_ID, id);
        row.add(Document.COLUMN_MIME_TYPE, "application/pdf");
        row.add(Document.COLUMN_DISPLAY_NAME, displayName);
        row.add(Document.COLUMN_LAST_MODIFIED, f.lastModified());
        row.add(Document.COLUMN_FLAGS, 0);
        row.add(Document.COLUMN_SIZE, f.length());
        row.add(Document.COLUMN_SUMMARY, summary);
    }

    private static int parseAppId(String s) {
        try { return Integer.parseInt(s.trim()); } catch (Exception e) { return -1; }
    }

    private static final class FileSpec {
        final String displayName;
        final String summary;
        final String relPath;
        FileSpec(String displayName, String summary, String relPath) {
            this.displayName = displayName;
            this.summary = summary;
            this.relPath = relPath;
        }
    }

    private static String makeFileDocId(String displayName, String summary, String relPath) {
        String safeDisp = (displayName == null ? "document.pdf" : displayName).replace("|", "_");
        String safeSum = (summary == null ? "" : summary).replace("|", " ");
        return "file:" + safeDisp + "|" + safeSum + "|" + relPath;
    }

    private static FileSpec parseFileDocId(String docId) {
        if (docId == null || !docId.startsWith("file:")) return null;
        String rest = docId.substring(5);
        int p1 = rest.indexOf('|');
        int p2 = p1 < 0 ? -1 : rest.indexOf('|', p1 + 1);
        if (p1 < 0 || p2 < 0) return null;
        return new FileSpec(rest.substring(0, p1), rest.substring(p1 + 1, p2), rest.substring(p2 + 1));
    }
}
