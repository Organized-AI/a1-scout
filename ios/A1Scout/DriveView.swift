import SwiftUI

func size(_ bytes: Double?) -> String {
    guard let bytes, bytes >= 0 else { return "—" }
    if bytes >= 1e9 { return String(format: "%.1f GB", bytes / 1e9) }
    return String(format: "%.0f MB", bytes / 1e6)
}

func duration(_ seconds: Double) -> String {
    if seconds < 90 { return String(format: "%.0f sec", seconds) }
    if seconds < 5400 { return String(format: "%.0f min", seconds / 60) }
    return String(format: "%.1f hr", seconds / 3600)
}

struct DriveView: View {
    let monitor: Monitor
    @Binding var tab: Int
    @State private var command: Command?
    @State private var licenses = false

    var body: some View {
        let a = monitor.activity
        let now = monitor.now
        let run = a.run(now)
        let drive = monitor.drive
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Circle().fill(monitor.problem != nil ? Color.orange : status(drive)).frame(width: 10, height: 10)
                Text(monitor.problem == nil ? drive.rawValue : "Last known state").eyebrow()
                Spacer()
                Image(systemName: "externaldrive.fill").foregroundStyle(Color.gold)
            }
            if monitor.problem == nil { Text(drive.message).foregroundStyle(.secondary).font(.subheadline) }
            if let run {
                RunMeter(run: run, asOf: date(a.live(now) ? run.updatedAt : a.presence?.at))
                if let hint = run.blocked?.hint { Text(hint).foregroundStyle(.orange) }
            } else if let last = date(a.activity?.finishedAt) {
                Text("Last run finished \(last, style: .relative) ago").font(.callout)
                if let summary = a.activity?.summary { Text(summary).font(.footnote).foregroundStyle(.secondary) }
            }
            if drive == .idle || drive == .busy, let free = a.presence?.freeBytes {
                Divider()
                Label("\(size(free)) available", systemImage: "internaldrive").font(.callout.monospacedDigit())
            }
            if drive == .offline, let at = date(a.presence?.at) {
                Text("Last heartbeat \(at, style: .relative) ago").font(.footnote)
            }
            ForEach(Array((a.machines ?? []).enumerated()), id: \.offset) { _, mac in
                HStack {
                    Image(systemName: "desktopcomputer")
                    Text(mac.label.components(separatedBy: " · ").first ?? mac.label)
                    Spacer()
                    Text(!mac.fresh ? "Offline" : mac.present ? "Mounted" : mac.attached ? "Ejected" : "No drive")
                        .foregroundStyle(.secondary)
                }.font(.subheadline)
            }
        }.card()
        .overlay(alignment: .top) { Capsule().fill(Color.sun).frame(width: 68, height: 4) }
        if monitor.pending {
            HStack { ProgressView(); Text("Waiting for the Mac to respond…").font(.callout) }.card()
        } else {
            if !drive.commands.isEmpty {
                HStack {
                    ForEach(drive.commands) { action in
                        Button { command = action } label: {
                            Label(action.title, systemImage: action == .run ? "play.fill" : action == .mount ? "externaldrive.badge.plus" : "eject.fill")
                        }.buttonStyle(ActionButton(primary: action != .eject)).disabled(!monitor.canSend)
                    }
                }
                .confirmationDialog(command?.title ?? "Drive request", isPresented: Binding(
                    get: { command != nil }, set: { if !$0 { command = nil } }
                ), titleVisibility: .visible, presenting: command) { action in
                    Button(action.title) { Task { await monitor.perform(action) } }
                    Button("Cancel", role: .cancel) {}
                } message: { action in Text(monitor.demo == nil ? action.detail : "This only changes the demo.") }
            }
            if let note = a.failure(now) { Text(note).font(.callout).foregroundStyle(.orange) }
        }
        HStack(spacing: 12) {
            tile("New picks", monitor.count, "square.stack.3d.up.fill") { tab = 1 }
            tile("Licenses", a.blocked.count, "key.fill") { licenses = true }
        }
        .navigationDestination(isPresented: $licenses) {
            List(a.blocked, id: \.self) { repo in
                VStack(alignment: .leading, spacing: 8) {
                    Text(repo).font(.headline)
                    if let url = Pick(repo: repo, kind: a.next?.first { $0.repo == repo }?.kind).url {
                        Link("Review on Hugging Face ↗", destination: url)
                    }
                }
            }.navigationTitle("Needs a license")
            .overlay { if a.blocked.isEmpty { ContentUnavailableView("All clear", systemImage: "checkmark.seal", description: Text("No license requests are blocking the queue.")) } }
        }
        if let run {
            QueueCard(title: "This run", items: run.complete + run.waiting, completed: run.complete.count)
        }
        QueueCard(title: "Next plug-in", items: (a.next ?? []).filter { $0.when == "next plug-in" })
        QueueCard(title: "Later", items: (a.next ?? []).filter { $0.when == "later" })
        if (a.next ?? []).isEmpty && run == nil {
            Label("No downloads queued", systemImage: "tray").foregroundStyle(.secondary).card()
        }
    }

    func status(_ drive: Drive) -> Color {
        switch drive {
        case .idle: .green
        case .busy: .gold
        case .ejected, .interrupted: .orange
        default: .secondary
        }
    }

    func tile(_ label: String, _ count: Int?, _ icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(count.map(String.init) ?? "—").font(.title.bold().monospacedDigit())
                    Spacer()
                    Image(systemName: icon).foregroundStyle(Color.gold)
                }
                HStack {
                    Text(label).font(.subheadline.weight(.medium))
                    Spacer()
                    Image(systemName: "chevron.right").font(.caption).foregroundStyle(.secondary)
                }
            }.card()
        }.buttonStyle(.plain)
    }
}

struct RunMeter: View {
    let run: Run
    let asOf: Date?
    @Environment(\.dynamicTypeSize) private var type
    var body: some View {
        let speed = run.speed(asOf: asOf)
        let layout = type.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: 20)) : AnyLayout(HStackLayout(spacing: 16))
        layout {
            ZStack {
                Circle().stroke(.secondary.opacity(0.15), lineWidth: 11)
                Circle().trim(from: 0, to: run.fraction).stroke(Color.sun, style: StrokeStyle(lineWidth: 11, lineCap: .round))
                    .rotationEffect(.degrees(-90)).animation(.easeOut(duration: 0.45), value: run.fraction)
                VStack(spacing: 3) {
                    Text(run.fraction, format: .percent.precision(.fractionLength(0))).font(.title.bold().monospacedDigit())
                    Text(run.total > 0 ? "of run" : "Preparing").font(.caption).foregroundStyle(.secondary)
                }.minimumScaleFactor(0.5).padding(8)
            }.frame(width: 116, height: 116).accessibilityElement(children: .combine)
            VStack(alignment: .leading, spacing: 9) {
                metric("Downloaded", "\(size(run.downloaded)) / \(size(run.total))")
                metric("Avg speed", speed.map { size($0) + "/s" } ?? "Estimating")
                metric("Time left", speed.map { duration((run.total - run.downloaded) / $0) } ?? "Estimating")
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
        if let item = run.current {
            VStack(alignment: .leading, spacing: 8) {
                Text(run.phase ?? "Downloading").eyebrow().foregroundStyle(.secondary)
                HStack {
                    Text(item.name).font(.headline).lineLimit(2)
                    Spacer()
                    Text(item.fraction, format: .percent.precision(.fractionLength(0))).monospacedDigit()
                }
                ProgressView(value: item.fraction).tint(.gold)
                Text("\(size(item.doneBytes)) of \(size(item.totalBytes))").font(.caption.monospaced()).foregroundStyle(.secondary)
            }
        }
    }
    func metric(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(value).font(.subheadline.bold().monospacedDigit()).minimumScaleFactor(0.8)
        }
    }
}

struct QueueCard: View {
    let title: String
    let items: [Item]
    var completed = 0
    var body: some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Text(title).eyebrow()
                    Spacer()
                    Text("\(items.count) items").font(.caption.monospaced()).foregroundStyle(.secondary)
                }
                ForEach(Array(items.enumerated()), id: \.offset) { index, item in
                    Divider()
                    HStack {
                        Image(systemName: index < completed ? "checkmark.circle.fill" : "arrow.down.circle")
                            .foregroundStyle(index < completed ? Color.green : .secondary)
                        Text(item.name).font(.subheadline.weight(.medium)).lineLimit(2)
                        Spacer()
                        Text(size(item.bytes)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }.accessibilityElement(children: .combine)
                }
            }.card()
        }
    }
}
