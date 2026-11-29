package local.jobagent.app;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * Non-exported internal ContentProvider used by PhoneFormActivity's onShowFileChooser so WebView
 * receives clean PDF filenames (e.g. "Divya_CV.pdf") and exact file sizes on 1-tap attachment.
 */
public class LocalFileProvider extends ContentProvider {
    public static final String AUTHORITY = "local.jobagent.app.localfiles";

    public static Uri uriFor(Vault.StoredDoc doc) {
        return new Uri.Builder()
                .scheme("content")
                .authority(AUTHORITY)
                .appendPath("vault")
                .appendQueryParameter("rel", doc.relPath)
                .appendQueryParameter("name", doc.displayName)
                .build();
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) {
        File file = Vault.resolveSafeFile(getContext(), uri.getQueryParameter("rel"));
        if (file == null) return null;
        String name = uri.getQueryParameter("name");
        if (name == null || name.isEmpty()) name = file.getName();
        String[] cols = projection != null ? projection : new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
        MatrixCursor c = new MatrixCursor(cols, 1);
        Object[] row = new Object[cols.length];
        for (int i = 0; i < cols.length; i++) {
            if (OpenableColumns.DISPLAY_NAME.equals(cols[i])) row[i] = name;
            else if (OpenableColumns.SIZE.equals(cols[i])) row[i] = file.length();
            else row[i] = null;
        }
        c.addRow(row);
        return c;
    }

    @Override
    public String getType(Uri uri) {
        return "application/pdf";
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        File file = Vault.resolveSafeFile(getContext(), uri.getQueryParameter("rel"));
        if (file == null) throw new FileNotFoundException("Missing local vault file");
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) { return null; }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) { return 0; }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) { return 0; }
}
