// Job Agent for iPhone: a full-screen window onto your own Job Agent, which runs on your Mac and is reached
// privately through Tailscale. Nothing is stored in the app; other sites and PDFs open in a Safari sheet.
import SafariServices
import UIKit
import WebKit

final class WebController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private var web: WKWebView!
    private let home: URL = {
        let s = Bundle.main.object(forInfoDictionaryKey: "JobAgentURL") as? String ?? "https://localhost"
        return URL(string: s)!
    }()

    override func loadView() {
        let cfg = WKWebViewConfiguration()
        cfg.applicationNameForUserAgent = "JobAgentIOS/1"
        cfg.allowsInlineMediaPlayback = true
        cfg.userContentController.add(self, name: "jobagent")      // the offline page's "Try again"
        cfg.websiteDataStore = .default()
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true             // swipe from the left edge = back
        web.scrollView.contentInsetAdjustmentBehavior = .never     // the page handles the notch/home bar itself
        let pageBg = UIColor { t in t.userInterfaceStyle == .dark
            ? UIColor(red: 0.078, green: 0.063, blue: 0.133, alpha: 1) : UIColor(red: 0.969, green: 0.953, blue: 1, alpha: 1) }
        web.isOpaque = false
        web.backgroundColor = pageBg                                 // same as the page: no coloured band when pulling
        web.scrollView.backgroundColor = pageBg
        let refresh = UIRefreshControl()
        refresh.tintColor = UIColor(red: 0.42, green: 0.25, blue: 0.94, alpha: 1)
        refresh.addTarget(self, action: #selector(pulled(_:)), for: .valueChanged)
        web.scrollView.refreshControl = refresh                     // pull down to refresh
        view = web
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        web.load(URLRequest(url: home))
    }

    @objc private func pulled(_ r: UIRefreshControl) {
        if web.url?.scheme == "about" || web.url == nil { web.load(URLRequest(url: home)) } else { web.reload() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { r.endRefreshing() }
    }

    private func ours(_ u: URL) -> Bool { u.scheme == "https" && u.host?.lowercased() == home.host?.lowercased() }

    private func isFile(_ u: URL) -> Bool {   // PDFs (CV, letter, documents) and the Android download
        let p = u.path
        return p.hasPrefix("/api/file") || (p.hasPrefix("/api/docs/") && p.hasSuffix("/file")) || p.hasPrefix("/download/")
    }

    private func openSheet(_ u: URL) {
        guard u.scheme == "https" || u.scheme == "http" else {        // tel:, mailto:, tg: … → the right app
            UIApplication.shared.open(u)
            return
        }
        let s = SFSafariViewController(url: u)
        s.preferredControlTintColor = UIColor(red: 0.42, green: 0.25, blue: 0.94, alpha: 1)
        present(s, animated: true)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = action.request.url else { return decisionHandler(.cancel) }
        if u.scheme == "about" || u.scheme == "blob" || u.scheme == "data" { return decisionHandler(.allow) }
        if ours(u) && !isFile(u) { return decisionHandler(.allow) }
        if action.targetFrame?.isMainFrame == false && ours(u) { return decisionHandler(.allow) }   // iframes
        openSheet(u)
        decisionHandler(.cancel)
    }

    // target=_blank (the pre-filled form page): open it right here
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let u = action.request.url {
            if ours(u) && !isFile(u) { webView.load(URLRequest(url: u)) } else { openSheet(u) }
        }
        return nil
    }

    // the page's alert() / confirm() (e.g. "Close the form without submitting?")
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler() })
        present(a, animated: true)
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in completionHandler(false) })
        a.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler(true) })
        present(a, animated: true)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showOffline(error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled { showOffline(error) }
    }

    private func showOffline(_ error: Error) {
        if (error as NSError).code == NSURLErrorCancelled { return }
        guard let p = Bundle.main.url(forResource: "offline", withExtension: "html"),
              let html = try? String(contentsOf: p, encoding: .utf8) else { return }
        web.loadHTMLString(html, baseURL: nil)
    }

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "jobagent" { web.load(URLRequest(url: home)) }
    }

    override var preferredStatusBarStyle: UIStatusBarStyle { .default }
}

final class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        window = UIWindow(frame: UIScreen.main.bounds)
        window?.rootViewController = WebController()
        window?.makeKeyAndVisible()
        return true
    }
}

UIApplicationMain(CommandLine.argc, CommandLine.unsafeArgv, nil, NSStringFromClass(AppDelegate.self))
