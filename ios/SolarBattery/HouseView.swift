import SwiftUI
import WebKit

/// The animated house drawing, shared with the web app (Resources/house.html, made by ios/scripts/make_house.py).
/// It is decorative: the numbers around it carry the information for VoiceOver.
struct HouseView: UIViewRepresentable {
    var pv: Double
    var load: Double
    var batt: Double
    var grid: Double

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.suppressesIncrementalRendering = true
        let web = WKWebView(frame: .zero, configuration: config)
        web.isOpaque = false
        web.backgroundColor = .clear
        web.scrollView.backgroundColor = .clear
        web.scrollView.isScrollEnabled = false
        web.scrollView.contentInsetAdjustmentBehavior = .never
        web.isUserInteractionEnabled = false
        web.accessibilityElementsHidden = true
        web.navigationDelegate = context.coordinator
        if let url = Bundle.main.url(forResource: "house", withExtension: "html") {
            web.loadFileURL(url, allowingReadAccessTo: url.deletingLastPathComponent())
        }
        return web
    }

    func updateUIView(_ web: WKWebView, context: Context) {
        context.coordinator.apply(web, js: String(format: "update(%.0f,%.0f,%.0f,%.0f)", pv, load, batt, grid))
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        private var loaded = false
        private var pending: String?

        func apply(_ web: WKWebView, js: String) {
            if loaded { web.evaluateJavaScript(js) } else { pending = js }
        }

        func webView(_ web: WKWebView, didFinish navigation: WKNavigation!) {
            loaded = true
            if let js = pending { web.evaluateJavaScript(js) }
        }
    }
}
