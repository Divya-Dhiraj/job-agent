package local.jobagent.app;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * Job Agent for Android: a full-screen window onto your own Job Agent, which runs on your computer and is reached
 * privately through Tailscale. The address is built in (your own build) or asked for on first start (shared build),
 * and can be changed from the "can't reach" page. Syncs a local on-device Vault (answers + tailored PDFs + Downloads/JobAgent mirror)
 * that powers Chrome AutofillService, Android's system file picker, and the in-app PhoneFormActivity.
 */
public class MainActivity extends Activity {
    private static final int PICK_FILES = 7;
    private static final int REQ_AUTOFILL = 18;
    private WebView web;
    private ValueCallback<Uri[]> fileCallback;
    private String home;
    private String host;
    private final Object syncLock = new Object();
    private boolean syncing = false;
    private final List<Runnable> syncWaiters = new ArrayList<>();

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        String baked = getString(R.string.app_url);
        home = prefs().getString("server_url", baked == null ? "" : baked);
        host = home.isEmpty() ? null : Uri.parse(home).getHost();
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.pageBg));
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setSupportMultipleWindows(false);
        s.setMediaPlaybackRequiresUserGesture(true);
        s.setUserAgentString(s.getUserAgentString() + " JobAgentAndroid/3");
        CookieManager.getInstance().setAcceptCookie(true);
        web.addJavascriptInterface(new Bridge(), "JobAgentApp");
        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        if (state != null && !home.isEmpty()) web.restoreState(state);
        else web.loadUrl(home.isEmpty() ? SETUP : home);
    }

    private static final String SETUP = "file:///android_asset/setup.html";

    private SharedPreferences prefs() {
        return getSharedPreferences("jobagent", MODE_PRIVATE);
    }

    /** "https://name.tailnet.ts.net" (with or without https:// and a path) → its home page; null if it isn't one. */
    static String normalise(String raw) {
        if (raw == null) return null;
        String u = raw.trim();
        if (u.isEmpty()) return null;
        if (!u.contains("://")) u = "https://" + u;
        Uri p = Uri.parse(u);
        if (!"https".equals(p.getScheme()) || p.getHost() == null || !p.getHost().contains(".")) return null;
        String port = p.getPort() > 0 ? ":" + p.getPort() : "";
        return "https://" + p.getHost() + port + "/#home";
    }

    private boolean ours(Uri u) {
        return u != null && "https".equals(u.getScheme()) && host != null && host.equalsIgnoreCase(u.getHost());
    }

    private boolean isFile(Uri u) {
        String p = u.getPath() == null ? "" : u.getPath();
        return p.startsWith("/api/file") || p.startsWith("/download/")
                || (p.startsWith("/api/docs/") && p.endsWith("/file"))
                || p.startsWith("/api/agent/doc/")      // PDFs the 💬 assistant writes
                || p.startsWith("/api/photo")           // your application photo
                || p.startsWith("/api/cv-format/preview");
    }

    private void openOutside(Uri u) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, u).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (ActivityNotFoundException ignored) {}
    }

    private String homeCookies() {
        try {
            return CookieManager.getInstance().getCookie(home);
        } catch (Exception e) {
            return null;
        }
    }

    /** Runs a background sync; if `priorityAppId > 0`, fires `onPriorityReadyUi` as soon as that job's PDFs are ready. */
    private void triggerBackgroundSync(final int priorityAppId, final Runnable onPriorityReadyUi) {
        final String cookies = homeCookies();
        if (priorityAppId > 0) {
            // Dedicated fast-path sync for the specific job the user just tapped so they never wait on other jobs
            new Thread(() -> {
                final JSONObject st = Vault.sync(getApplicationContext(), home, cookies, priorityAppId, () -> {
                    if (onPriorityReadyUi != null) runOnUiThread(onPriorityReadyUi);
                });
                runOnUiThread(() -> notifyWebVault(st));
            }).start();
            return;
        }
        synchronized (syncLock) {
            if (onPriorityReadyUi != null) syncWaiters.add(onPriorityReadyUi);
            if (syncing) return;
            syncing = true;
        }
        new Thread(() -> {
            final JSONObject st = Vault.sync(getApplicationContext(), home, cookies);
            final List<Runnable> waiters;
            synchronized (syncLock) {
                syncing = false;
                waiters = new ArrayList<>(syncWaiters);
                syncWaiters.clear();
            }
            runOnUiThread(() -> {
                notifyWebVault(st);
                for (Runnable r : waiters) r.run();
            });
        }).start();
    }

    private void notifyWebVault(JSONObject st) {
        if (web == null || st == null) return;
        String js = "window.dispatchEvent(new CustomEvent('jobagent-vault', {detail: " + st.toString() + "}))";
        web.evaluateJavascript(js, null);
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
            Uri u = req.getUrl();
            if (ours(u) && !isFile(u)) return false;
            if ("about".equals(u.getScheme()) || "data".equals(u.getScheme())) return false;
            openOutside(u);
            return true;
        }

        @Override
        public void onPageStarted(WebView view, String url, Bitmap favicon) {
            super.onPageStarted(view, url, favicon);
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            super.onPageFinished(view, url);
            if (url != null && ours(Uri.parse(url))) {
                triggerBackgroundSync(0, null);
            }
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
            if (req.isForMainFrame()) view.loadUrl("file:///android_asset/offline.html");
        }
    }

    private class Chrome extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (fileCallback != null) fileCallback.onReceiveValue(null);
            fileCallback = callback;
            Intent i = params.createIntent();
            i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
            try {
                startActivityForResult(i, PICK_FILES);
            } catch (ActivityNotFoundException e) {
                fileCallback = null;
                return false;
            }
            return true;
        }
    }

    private class Bridge {
        @JavascriptInterface
        public void retry() {
            runOnUiThread(() -> web.loadUrl(home.isEmpty() ? SETUP : home));
        }

        /** setup.html: your Job Agent's address (https://…ts.net from `jobagent remote setup`). */
        @JavascriptInterface
        public boolean setServer(String raw) {
            final String url = normalise(raw);
            if (url == null) return false;
            prefs().edit().putString("server_url", url).apply();
            runOnUiThread(() -> {
                home = url;
                host = Uri.parse(url).getHost();
                web.clearHistory();
                web.loadUrl(home);
            });
            return true;
        }

        @JavascriptInterface
        public String currentServer() {
            return home.isEmpty() ? "" : home.replace("/#home", "");
        }

        @JavascriptInterface
        public void changeServer() {
            runOnUiThread(() -> web.loadUrl(SETUP));
        }

        @JavascriptInterface
        public String vaultStatus() {
            return Vault.status(getApplicationContext()).toString();
        }

        @JavascriptInterface
        public void syncNow() {
            triggerBackgroundSync(0, null);
        }

        @JavascriptInterface
        public void openAutofillSettings() {
            runOnUiThread(() -> {
                try {
                    Intent i = new Intent(Settings.ACTION_REQUEST_SET_AUTOFILL_SERVICE,
                            Uri.parse("package:" + getPackageName()));
                    startActivityForResult(i, REQ_AUTOFILL);
                } catch (Exception e) {
                    try {
                        startActivity(new Intent(Settings.ACTION_SETTINGS));
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void openPhoneForm(final int appId, final String url) {
            final String cookies = homeCookies();
            triggerBackgroundSync(appId, () -> {
                Intent i = new Intent(MainActivity.this, PhoneFormActivity.class)
                        .putExtra(PhoneFormActivity.EXTRA_APP_ID, appId)
                        .putExtra(PhoneFormActivity.EXTRA_URL, url)
                        .putExtra(PhoneFormActivity.EXTRA_HOME_URL, home)
                        .putExtra(PhoneFormActivity.EXTRA_COOKIES, cookies);
                startActivity(i);
            });
        }

        @JavascriptInterface
        public void openInChrome(final int appId, final String url) {
            triggerBackgroundSync(appId, () -> {
                if (url == null || url.isEmpty()) return;
                Toast.makeText(MainActivity.this,
                        "PDFs saved to Downloads/JobAgent — pick them at the top of Chrome's file picker!",
                        Toast.LENGTH_LONG).show();
                Uri uri = Uri.parse(url);
                Intent chrome = new Intent(Intent.ACTION_VIEW, uri).setPackage("com.android.chrome");
                try {
                    startActivity(chrome);
                } catch (ActivityNotFoundException e) {
                    openOutside(uri);
                }
            });
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == REQ_AUTOFILL) {
            notifyWebVault(Vault.status(getApplicationContext()));
            return;
        }
        if (request == PICK_FILES && fileCallback != null) {
            Uri[] picked = null;
            if (result == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    picked = new Uri[data.getClipData().getItemCount()];
                    for (int i = 0; i < picked.length; i++) picked[i] = data.getClipData().getItemAt(i).getUri();
                } else if (data.getData() != null) {
                    picked = new Uri[]{data.getData()};
                }
            }
            fileCallback.onReceiveValue(picked);
            fileCallback = null;
            return;
        }
        super.onActivityResult(request, result, data);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        notifyWebVault(Vault.status(getApplicationContext()));
    }

    @Override
    protected void onPause() {
        web.onPause();
        super.onPause();
    }
}
