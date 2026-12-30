import SwiftUI
import Charts

struct PriceChart: View {
    let series: [MarketHistory.Point]
    var body: some View {
        Chart(series, id: \.observedDay) { point in
            if let day = point.day, let price = point.median {
                LineMark(x: .value("Day", day), y: .value("Median USD", price)).foregroundStyle(Color.gold)
                PointMark(x: .value("Day", day), y: .value("Median USD", price)).foregroundStyle(Color.gold)
            }
        }.chartYScale(domain: .automatic(includesZero: false)).frame(height: 160)
            .environment(\.timeZone, TimeZone(secondsFromGMT: 0)!)
        Text("Daily median · last 30 days").font(.caption).foregroundStyle(.secondary)
    }
}

struct PriceLookup: View {
    @Environment(\.dismiss) private var dismiss
    @State private var chip = "M4"
    @State private var family = ""
    @State private var memory = 0
    @State private var quote = ""
    @State private var history: MarketHistory?
    @State private var failed = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("Compare a seller’s price with recent refurbished asking prices. These are not confirmed sales.")
                        .font(.callout).foregroundStyle(.secondary)
                    Picker("Chip", selection: $chip) {
                        ForEach(["M1", "M2", "M3", "M4", "M5"], id: \.self) { Text($0) }
                    }.pickerStyle(.segmented)
                    if let history {
                        let groups = history.latest
                        let matching = groups.filter { (family.isEmpty || $0.family == family) && (memory == 0 || $0.memoryGb == memory) }
                        VStack(spacing: 10) {
                            Picker("Family", selection: $family) {
                                Text("All Macs").tag("")
                                ForEach(Set(groups.compactMap(\.family)).sorted(), id: \.self) { Text($0) }
                            }.pickerStyle(.menu)
                            Picker("Memory", selection: $memory) {
                                Text("Any memory").tag(0)
                                ForEach(Set(groups.compactMap(\.memoryGb)).sorted(), id: \.self) { Text("\($0) GB").tag($0) }
                            }.pickerStyle(.menu)
                            Divider()
                            LabeledContent("Seller price") {
                                TextField("USD", text: $quote).keyboardType(.numberPad).multilineTextAlignment(.trailing)
                            }
                        }.card()
                        if matching.isEmpty {
                            ContentUnavailableView("No matching configurations", systemImage: "memorychip", description: Text("Try another chip or memory size."))
                        }
                        ForEach(matching, id: \.groupKey) { group in
                            row(group, history)
                        }
                    } else if failed {
                        Button("Retry price lookup") { Task { await load() } }
                    } else { ProgressView("Reading market history…") }
                }.padding()
            }.background(Color.canvas)
                .navigationTitle("Check a Mac price").navigationBarTitleDisplayMode(.inline)
                .toolbar { Button("Done") { dismiss() } }
                .scrollDismissesKeyboard(.interactively)
        }.task(id: chip) { await load() }
    }

    func row(_ point: MarketHistory.Point, _ history: MarketHistory) -> some View {
        let median = point.median ?? 0
        let series = history.series(for: point.groupKey)
        return VStack(alignment: .leading, spacing: 10) {
            Text([point.family, point.chip, point.variant, point.memoryGb.map { "\($0) GB" }]
                .compactMap { $0 }.joined(separator: " · ")).font(.headline)
            Text([point.cpu.map { "\($0) CPU" }, point.gpu.map { "\($0) GPU" }, point.observedDay]
                .compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
            LabeledContent("Median", value: dollars(median)).font(.title3.bold())
            if let low = point.low, let high = point.high {
                Text("\(dollars(low)) – \(dollars(high)) · \(point.offers ?? 0) offers").font(.subheadline)
            }
            if let value = Int(quote), (1..<1_000_000).contains(value) {
                let gap = Double(value) - median
                Text(abs(gap) < 0.5 ? "At median" : dollars(abs(gap)) + (gap < 0 ? " below median" : " above median"))
                    .font(.headline).foregroundStyle(Color.gold)
            }
            if series.count >= 2 {
                DisclosureGroup("Price history") { PriceChart(series: series) }
            }
        }.card()
    }

    func load() async {
        history = nil
        failed = false
        family = ""
        memory = 0
        let request = chip
        do {
            let result = try await RAMService.history(chip: request)
            if !Task.isCancelled && chip == request { history = result }
        } catch { if !Task.isCancelled && chip == request { failed = true } }
    }
}
