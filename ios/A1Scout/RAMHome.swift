import SwiftUI
import Charts

func dollars(_ value: Double) -> String {
    value.formatted(.currency(code: "USD").precision(.fractionLength(0)))
}

struct ListingSeed {
    let link: URL
    var title: String?
    var price: Double?
}

struct RAMHome: View {
    private enum Section { case market, messages, negotiations }
    var standalone = false
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    @State private var store = RAMStore()
    @State private var facebook = MarketplaceSession()
    @State private var section = Section.market
    private var offers: Bool { section == .negotiations }
    @State private var seed: ListingSeed?
    @State private var showNew = false
    @State private var waitingForLogin = false
    @State private var selected: String?
    @State private var left: Date?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Picker("RAM Scout", selection: $section) {
                        Text("Market").tag(Section.market)
                        Text("Messages").tag(Section.messages)
                        Text("Negotiations").tag(Section.negotiations)
                    }.pickerStyle(.segmented)
                    if section == .messages {
                        MarketplaceMessages(start: start)
                    } else if offers {
                        if store.unlocked {
                            NegotiationList(store: store, selected: $selected, start: start)
                                .sheet(isPresented: $showNew) {
                                    NewNegotiation(store: store, seed: seed) { id in
                                        showNew = false
                                        selected = id
                                    }
                                }
                        } else {
                            OwnerLogin(store: store)
                        }
                    } else {
                        MarketPanel(store: store, start: start)
                    }
                }.frame(maxWidth: 650).padding(16).frame(maxWidth: .infinity)
            }
            .background(Color.canvas.ignoresSafeArea())
            .navigationTitle("RAM Scout").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if standalone { ToolbarItem(placement: .topBarLeading) { Button("Done") { dismiss() } } }
                ToolbarItem(placement: .topBarTrailing) {
                    if store.unlocked {
                        Button("Lock", systemImage: "lock.fill") { lock() }
                    } else if section == .market {
                        Button("Refresh", systemImage: "arrow.clockwise") { Task { await store.refresh() } }
                            .disabled(store.loading)
                    }
                }
            }
            .navigationDestination(item: $selected) { id in
                if store.unlocked { NegotiationDetail(store: store, id: id) }
            }
            .refreshable {
                if offers { await store.unlock() } else if section == .market { await store.refresh() }
            }
        }
        .environment(facebook)
        .tint(.gold)
        .task { if store.feed == nil { await store.refresh() } }
        .onChange(of: store.unlocked) { _, value in
            if !value { facebook.lock(); selected = nil; showNew = false; waitingForLogin = false }
            else if waitingForLogin { waitingForLogin = false; resumeListing() }
        }
        .onChange(of: offers) { _, value in
            if !value { seed = nil; waitingForLogin = false }
            store.issue = nil
        }
        .onChange(of: phase) { _, value in
            if value == .background { left = Date() }
            if value == .active {
                if let left, Date().timeIntervalSince(left) > 300 {
                    lock()
                    Task { await store.refresh() }
                }
                left = nil
            }
        }
        .privacySensitive()
        .overlay {
            if phase != .active && section != .market { Color.canvas.ignoresSafeArea() }
        }
    }
    func lock() {
        selected = nil
        showNew = false
        seed = nil
        if !store.unlocked { facebook.lock() }
        store.lock()
    }
    func start(_ listing: ListingSeed?) {
        seed = listing
        section = .negotiations
        if store.unlocked { resumeListing() } else { waitingForLogin = true }
    }
    func resumeListing() {
        if let listing = seed?.link, let existing = store.threads.first(where: { !$0.closed && $0.listing == listing }) {
            selected = existing.id
        } else {
            showNew = true
        }
    }
}

struct MarketPanel: View {
    let store: RAMStore
    let start: (ListingSeed?) -> Void
    @State private var search = ""
    @State private var facebookOnly = false
    @State private var selected: Deal?
    @State private var compare = false

    var body: some View {
        Button { compare = true } label: {
            HStack {
                Label("Check a Mac price", systemImage: "chart.xyaxis.line")
                Spacer()
                Image(systemName: "chevron.right").font(.caption)
            }.padding(.horizontal, 16)
        }.buttonStyle(ActionButton(primary: false))
            .sheet(isPresented: $compare) { PriceLookup() }
        MarketplaceButton("Marketplace inbox", url: MarketLink.inbox) { start(ListingSeed(link: $0)) }
        if let error = store.marketError {
            Label(error, systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
        }
        if let feed = store.feed {
            let ranked = feed.deals.ranked
            let visible = ranked.indices.filter { i in
                let row = ranked[i]
                return (!facebookOnly || row.isFacebook) &&
                    (search.isEmpty || [row.title, row.family ?? "", row.source, row.specs].joined(separator: " ").localizedCaseInsensitiveContains(search))
            }
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("Best deals").font(.title2.bold())
                    Spacer()
                    if let at = date(feed.generatedAt) { Text(at, style: .relative).font(.caption); Text("ago").font(.caption) }
                }
                if feed.stale(at: Date()) { Label("Ranking may be out of date", systemImage: "clock.badge.exclamationmark").foregroundStyle(.orange) }
                Divider()
                HStack {
                    Text("Marketplace").eyebrow()
                    Spacer()
                    Text("\(ranked.filter(\.isFacebook).count) ranked").font(.caption.monospacedDigit())
                }
                if feed.overBudget || feed.facebook?.status != "ok" || !recent(feed.facebook?.observedAt, at: Date(), seconds: 86400) {
                    Label(feed.overBudget ? "Search budget reached" : "No fresh Marketplace search", systemImage: "exclamationmark.triangle.fill")
                        .font(.subheadline.bold()).foregroundStyle(Color.gold)
                }
                if let spend = feed.meta?.apify, let used = spend.used, let limit = spend.limit {
                    let name = limit == spend.cap ? "Apify account cap" : "RAM Scout budget"
                    Text("\(used.formatted(.currency(code: "USD"))) used · \(name) \(limit.formatted(.currency(code: "USD")))")
                        .font(.footnote.monospacedDigit()).foregroundStyle(.secondary)
                }
                if let observed = date(feed.facebook?.observedAt) {
                    Text("Last observed \(observed.formatted(date: .abbreviated, time: .shortened)). Verify availability with the seller.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Button { start(nil) } label: { Label("Use a Marketplace link", systemImage: "link") }
                    .buttonStyle(ActionButton())
            }.card()
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField("Mac, chip, RAM or source", text: $search).autocorrectionDisabled()
                if !search.isEmpty {
                    Button("Clear", systemImage: "xmark.circle.fill") { search = "" }.labelStyle(.iconOnly)
                }
            }.card()
            Toggle("Facebook Marketplace only", isOn: $facebookOnly).font(.subheadline).padding(.horizontal, 4)
            if visible.isEmpty {
                ContentUnavailableView("No matching deals", systemImage: "storefront", description: Text("Try another search or paste a Marketplace item link above."))
            }
            LazyVStack(spacing: 12) {
                ForEach(visible, id: \.self) { i in
                    Button { selected = ranked[i] } label: { DealSummary(deal: ranked[i]) }.buttonStyle(.plain)
                }
            }
            .sheet(isPresented: Binding(get: { selected != nil }, set: { if !$0 { selected = nil } })) {
                if let selectedDeal = selected {
                    DealDetail(deal: selectedDeal) { deal in
                        selected = nil
                        if let link = deal.link { start(ListingSeed(link: link, title: deal.title, price: deal.price)) }
                    }
                }
            }
        } else if store.loading {
            ProgressView("Loading prices…").frame(maxWidth: .infinity)
        } else {
            Button("Retry") { Task { await store.refresh() } }
            Button("Use a Marketplace link") { start(nil) }
        }
    }
}

struct DealSummary: View {
    let deal: Deal
    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Text(deal.isFacebook ? "Marketplace" : deal.source).eyebrow().foregroundStyle(Color.gold)
                Spacer()
                if deal.sourceStale == true { Text("Cached").font(.caption).foregroundStyle(.orange) }
                Text(deal.status ?? "Unknown").font(.caption).foregroundStyle(.secondary)
            }
            Text(deal.title).font(.headline).multilineTextAlignment(.leading)
            if !deal.specs.isEmpty { Text(deal.specs).foregroundStyle(.secondary).font(.caption) }
            HStack {
                if let price = deal.price { Text(dollars(price)).font(.title2.bold().monospacedDigit()) }
                Spacer()
                if let difference = deal.vsMarket, abs(difference) >= 0.005 {
                    Text(abs(difference).formatted(.percent.precision(.fractionLength(0))) + (difference < 0 ? " below median" : " above median"))
                        .font(.subheadline.weight(.medium)).foregroundStyle(difference < 0 ? Color.green : Color.secondary)
                }
            }
        }.card()
    }
}

struct DealDetail: View {
    let deal: Deal
    let start: (Deal) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var series: [MarketHistory.Point]?
    @State private var failed = false
    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    DealSummary(deal: deal)
                    if let at = date(deal.statusCheckedAt ?? deal.observedAt) {
                        Text("Checked \(at.formatted())").font(.footnote).foregroundStyle(.secondary)
                    }
                    if let market = deal.market, let median = market.median {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Refurbished asking prices").eyebrow()
                            Text("\(dollars(median)) median").font(.title2.bold())
                            if let low = market.low, let high = market.high {
                                Text("\(dollars(low)) – \(dollars(high)) · \(market.offers ?? 0) offers").font(.subheadline)
                            }
                            if let match = market.match { Text("Match · \(match)").font(.caption).foregroundStyle(.secondary) }
                            if let series, series.count >= 2 {
                                PriceChart(series: series)
                            } else if failed || series != nil {
                                Text(failed ? "Price history unavailable." : "Not enough matching history for a trend.").font(.caption)
                            } else { ProgressView() }
                        }.card()
                    }
                    ForEach(deal.flags ?? [], id: \.self) { flag in
                        Label(flag, systemImage: "info.circle").font(.callout)
                    }
                    if let link = deal.link {
                        if deal.isFacebook || MarketLink.allowsWebPage(link) {
                            MarketplaceButton("View listing", url: link)
                        } else {
                            Link(destination: link) { Label("Open listing", systemImage: "arrow.up.right.square") }.buttonStyle(ActionButton(primary: false))
                        }
                        if deal.isFacebook && deal.available {
                            Button("Negotiate") { start(deal) }.buttonStyle(ActionButton())
                        }
                    }
                }.padding()
            }.background(Color.canvas).navigationTitle("Deal details").navigationBarTitleDisplayMode(.inline)
                .toolbar { Button("Done") { dismiss() } }
        }.task {
            guard let chip = deal.chip, let key = deal.market?.groupKey else { series = []; return }
            do { series = try await RAMService.history(chip: chip).series(for: key) }
            catch { failed = true }
        }
    }
}
