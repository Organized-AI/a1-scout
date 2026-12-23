import SwiftUI

struct PicksView: View {
    let monitor: Monitor
    @State private var query = ""
    var body: some View {
        if let picks = monitor.picks {
            let matches = picks.filter { query.isEmpty || $0.repo.localizedCaseInsensitiveContains(query) }
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField("Find a repository", text: $query).autocorrectionDisabled().textInputAutocapitalization(.never)
                if !query.isEmpty {
                    Button { query = "" } label: { Image(systemName: "xmark.circle.fill") }.accessibilityLabel("Clear search")
                }
            }.card()
            Text("New picks · \(matches.count)").eyebrow().foregroundStyle(.secondary)
            if matches.isEmpty { ContentUnavailableView(query.isEmpty ? "No new picks" : "No matches", systemImage: "tray") }
            LazyVStack(spacing: 12) {
                ForEach(Array(matches.enumerated()), id: \.offset) { _, pick in
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text(pick.kind ?? "Repository").eyebrow().foregroundStyle(Color.gold)
                            Spacer()
                            Text(size(pick.sizeBytes)).font(.caption.monospaced())
                        }
                        Text(pick.repo).font(.headline).textSelection(.enabled)
                        if let summary = pick.summary, !summary.isEmpty { Text(summary).font(.callout).foregroundStyle(.secondary) }
                        if let license = pick.license { Label(license, systemImage: "doc.text").font(.caption) }
                        if let url = pick.url { Link(pick.kind == "code" ? "Open GitHub ↗" : "Open Hugging Face ↗", destination: url).font(.subheadline.bold()).padding(.vertical, 6) }
                    }.card()
                }
            }
            if (monitor.count ?? 0) > picks.count {
                Text("Showing the top \(picks.count) of \(monitor.count ?? 0) picks.").font(.footnote)
            }
        } else if monitor.loading { ProgressView() }
    }
}

struct BenchView: View {
    let monitor: Monitor
    var body: some View {
        if let scores = monitor.scores {
            let groups = Dictionary(grouping: scores, by: \.suite)
            if groups.isEmpty { ContentUnavailableView("No completed benchmarks", systemImage: "chart.bar") }
            ForEach(groups.keys.sorted(), id: \.self) { suite in
                let rows = groups[suite] ?? []
                if let best = rows.first {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(suite).eyebrow().foregroundStyle(.secondary)
                        scoreRow(best)
                        if rows.count > 1 {
                            Divider()
                            DisclosureGroup("All results (\(rows.count))") {
                                ForEach(Array(rows.dropFirst().enumerated()), id: \.offset) { _, row in
                                    scoreRow(row).padding(.vertical, 8)
                                }
                            }.font(.subheadline)
                        }
                    }.card()
                }
            }
        } else if monitor.loading { ProgressView() }
    }

    func scoreRow(_ row: Score) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Text(row.model.components(separatedBy: "/").last ?? row.model).font(.headline)
                Spacer()
                Text(row.score ?? 0, format: .percent.precision(.fractionLength(0))).font(.title3.bold().monospacedDigit())
            }
            ProgressView(value: min(1, max(0, row.score ?? 0))).tint(.gold)
            HStack {
                Text(row.machine ?? "")
                Spacer()
                if let rate = row.tokS { Text(String(format: "%.1f tok/s", rate)) }
            }.font(.caption.monospaced()).foregroundStyle(.secondary)
        }
    }
}
