import SwiftUI
import UniformTypeIdentifiers
import WebKit

// Facebook cookies live only for the current RAM Scout session.
@MainActor @Observable final class MarketplaceSession {
    private(set) var data = WKWebsiteDataStore.nonPersistent()
    func end() { data = .nonPersistent() }
}

struct MarketplaceButton: View {
    let title: String
    let url: URL
    let draft: String?
    let listing: URL?
    let useListing: ((URL) -> Void)?
    @State private var selected: URL?
    @State private var showing = false
    @Environment(MarketplaceSession.self) private var session

    init(_ title: String, url: URL, draft: String? = nil, listing: URL? = nil, useListing: ((URL) -> Void)? = nil) {
        self.useListing = useListing
        self.title = title
        self.url = url
        self.draft = draft
        self.listing = listing ?? MarketLink.listing(url.absoluteString)
    }

    var body: some View {
        Button { showing = true } label: {
            Label(title, systemImage: "bubble.left.and.bubble.right")
        }.buttonStyle(ActionButton(primary: draft != nil))
        .sheet(isPresented: $showing, onDismiss: {
            if let selected { useListing?(selected) }
            selected = nil
        }) {
            MarketplaceBrowser(url: url, draft: draft, listing: listing, data: session.data,
                               canSelect: useListing != nil, selected: $selected)
                .presentationDetents([.large])
        }
        .onChange(of: session.data) { _, _ in selected = nil; showing = false }
    }
}

private struct MarketplaceBrowser: View {
    let url: URL
    let draft: String?
    let listing: URL?
    let data: WKWebsiteDataStore
    let canSelect: Bool
    @Binding var selected: URL?
    @Environment(MarketplaceSession.self) private var session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    @State private var page = FacebookPage()
    @State private var copied = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let issue = page.issue {
                    Label(issue, systemImage: "exclamationmark.triangle")
                        .font(.footnote).padding(10).frame(maxWidth: .infinity).background(.orange.opacity(0.12))
                }
                if page.loading { ProgressView().progressViewStyle(.linear) }
                FacebookView(page: page, url: url, data: data)
                if canSelect {
                    Button("Use current listing for negotiation") {
                        guard let item = MarketLink.listing(page.web?.url?.absoluteString ?? "") else {
                            page.issue = "Open a Marketplace item in Browse first, then choose it here."
                            return
                        }
                        selected = item
                        dismiss()
                    }.font(.subheadline.bold()).padding(12)
                }
                if let draft {
                    Divider()
                    HStack {
                        Text(draft).font(.callout).lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
                        Button(copied ? "Copy again" : "Copy offer") {
                            UIPasteboard.general.setItems([[UTType.utf8PlainText.identifier: draft]],
                                options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(300)])
                            copied = true
                        }.buttonStyle(.borderedProminent)
                    }.padding(12)
                    if copied {
                        Text("Paste in the correct chat and tap Send on Facebook.")
                            .font(.caption).padding(.bottom, 8)
                    }
                }
            }
            .navigationTitle(page.host ?? "Facebook").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Menu {
                        Button("Browse Marketplace", systemImage: "storefront") { page.load(MarketLink.browse) }
                        Button("All messages", systemImage: "bubble.left.and.bubble.right") { page.load(MarketLink.messages) }
                        Button("End Facebook session", systemImage: "rectangle.portrait.and.arrow.right", role: .destructive) {
                            session.end()
                            dismiss()
                        }
                    } label: { Label("Facebook options", systemImage: "ellipsis.circle") }
                }
                ToolbarItemGroup(placement: .bottomBar) {
                    Button("Back", systemImage: "chevron.left") { page.web?.goBack() }.disabled(!page.canGoBack)
                    Spacer()
                    if let listing {
                        Button("Listing") { page.load(listing) }
                        Spacer()
                    } else {
                        Button("Browse") { page.load(MarketLink.browse) }
                        Spacer()
                    }
                    Button("Inbox") { page.load(MarketLink.inbox) }
                    Spacer()
                    Button("Refresh", systemImage: "arrow.clockwise") { page.load(page.web?.url ?? url) }
                }
            }
        }
        .privacySensitive()
        .overlay { if phase != .active { Color.canvas.ignoresSafeArea() } }
    }
}

@MainActor @Observable private final class FacebookPage: NSObject, WKNavigationDelegate {
    @ObservationIgnored weak var web: WKWebView?
    var loading = false
    var canGoBack = false
    var host: String?
    var issue: String?

    func load(_ url: URL) {
        guard MarketLink.allowsWebPage(url) else { return }
        web?.load(URLRequest(url: url))
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        let url = action.request.url
        if action.targetFrame?.isMainFrame == false {
            return url?.scheme == "https" || url?.absoluteString == "about:blank" ? .allow : .cancel
        }
        guard !action.shouldPerformDownload, let destination = MarketLink.webDestination(url) else {
            issue = "External link blocked. Try Inbox or All messages. Some chats require the Facebook or Messenger app."
            return .cancel
        }
        // Load tapped links ourselves to keep Universal Links and new windows in this view.
        if action.targetFrame == nil || action.navigationType == .linkActivated || destination != url {
            if action.request.httpMethod == "GET" { load(destination) }
            return .cancel
        }
        return .allow
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse) async -> WKNavigationResponsePolicy {
        guard response.isForMainFrame else { return .allow }
        guard MarketLink.allowsWebPage(response.response.url), response.canShowMIMEType else {
            issue = "This page can’t be shown here. Try the Marketplace inbox."
            loading = false
            return .cancel
        }
        return .allow
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        issue = nil
        loading = true
    }
    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        host = webView.url?.host
        canGoBack = webView.canGoBack
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loading = false
        canGoBack = webView.canGoBack
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        failed(error)
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failed(error)
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { failed(nil) }
    private func failed(_ error: Error?) {
        if let error, (error as NSError).code == NSURLErrorCancelled { return }
        loading = false
        if issue == nil { issue = "Facebook couldn’t load here. Check your connection or try Inbox." }
    }
}

private struct FacebookView: UIViewRepresentable {
    let page: FacebookPage
    let url: URL
    let data: WKWebsiteDataStore

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = data
        config.defaultWebpagePreferences.preferredContentMode = .desktop
        let web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = page
        web.allowsLinkPreview = false
        web.allowsBackForwardNavigationGestures = true
        page.web = web
        page.load(url)
        return web
    }
    func updateUIView(_ view: WKWebView, context: Context) {}
    static func dismantleUIView(_ view: WKWebView, coordinator: ()) {
        view.stopLoading()
        view.navigationDelegate = nil
    }
}
