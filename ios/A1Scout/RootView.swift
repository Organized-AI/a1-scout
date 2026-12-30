import SwiftUI

extension Color {
    static let sun = Color(red: 0.985, green: 0.88, blue: 0.30)
    static let canvas = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(white: 0.043, alpha: 1) : UIColor(red: 0.98, green: 0.976, blue: 0.952, alpha: 1) })
    static let panel = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(red: 0.085, green: 0.085, blue: 0.076, alpha: 1) : .white })
    static let gold = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(red: 0.985, green: 0.88, blue: 0.30, alpha: 1) : UIColor(red: 0.48, green: 0.36, blue: 0.005, alpha: 1) })
}

extension View {
    func card() -> some View {
        padding(18).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.panel, in: RoundedRectangle(cornerRadius: 22))
            .overlay(RoundedRectangle(cornerRadius: 22).stroke(.primary.opacity(0.09)))
    }
    func eyebrow() -> some View {
        font(.system(.caption, design: .monospaced, weight: .semibold)).tracking(1).textCase(.uppercase)
    }
}

struct ActionButton: ButtonStyle {
    var primary = true
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(.headline).frame(maxWidth: .infinity, minHeight: 52)
            .foregroundStyle(primary ? Color.black : Color.primary)
            .background(primary ? Color.sun : Color.primary.opacity(0.07), in: RoundedRectangle(cornerRadius: 16))
            .opacity(enabled ? (configuration.isPressed ? 0.68 : 1) : 0.5)
    }
}

struct RootView: View {
    let monitor: Monitor
    @State private var tab = 0
    @State private var settings = false
    @Environment(\.scenePhase) private var phase

    var body: some View {
        Group {
            if monitor.connected {
                TabView(selection: $tab) {
                    page("A1 Scout") { DriveView(monitor: monitor, tab: $tab) }
                        .tabItem { Label("Drive", systemImage: "externaldrive.fill") }.tag(0)
                    page("Picks") { PicksView(monitor: monitor) }
                        .tabItem { Label("Picks", systemImage: "square.stack.3d.up.fill") }.tag(1)
                    page("Bench") { BenchView(monitor: monitor) }
                        .tabItem { Label("Bench", systemImage: "chart.bar.fill") }.tag(2)
                    if monitor.demo == nil {
                        RAMHome().tabItem { Label("RAM Scout", systemImage: "memorychip") }.tag(3)
                    }
                }
                .task(id: phase) {
                    guard phase == .active, monitor.demo == nil else { return }
                    var first = true
                    while !Task.isCancelled {
                        await monitor.refresh(full: first)
                        first = false
                        do { try await Task.sleep(for: .seconds(monitor.interval)) } catch { break }
                    }
                }
            } else {
                SignIn(monitor: monitor)
            }
        }
        .tint(.gold)
        .task { await monitor.restore() }
        .sheet(isPresented: $settings) {
            NavigationStack {
                Form {
                    if let demo = monitor.demo {
                        Section("Demo drive") {
                            ForEach(Drive.allCases, id: \.self) { mode in
                                Button {
                                    monitor.preview(mode)
                                    settings = false
                                    tab = 0
                                } label: {
                                    HStack { Text(mode.rawValue); Spacer(); if mode == demo { Image(systemName: "checkmark") } }
                                }
                            }
                        }
                    } else {
                        Section("Connected to") {
                            Text("a1-scout.jordan-691.workers.dev").font(.callout.monospaced())
                            Text("Your Scout token is stored in this device’s Keychain.").foregroundStyle(.secondary)
                        }
                    }
                    Button(monitor.demo == nil ? "Sign out" : "Leave demo", role: .destructive) {
                        monitor.disconnect()
                        settings = false
                        tab = 0
                    }.disabled(monitor.sending)
                }
                .navigationTitle("Settings")
                .toolbar { Button("Done") { settings = false } }
            }.presentationDetents([.medium, .large])
        }
    }

    func page<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 12) {
                        Image("Mark").resizable().frame(width: 42, height: 42).clipShape(RoundedRectangle(cornerRadius: 12)).accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(title).font(.title2.bold())
                            if monitor.demo != nil {
                                Text("Demo · Sample data").font(.caption.monospaced()).foregroundStyle(Color.gold)
                            } else if let updated = monitor.updated {
                                Text("Updated \(updated, style: .time)").font(.caption.monospaced()).foregroundStyle(.secondary)
                            }
                        }
                        Spacer()
                        if monitor.demo == nil {
                            Button { Task { await monitor.refresh() } } label: {
                                if monitor.loading { ProgressView() } else { Image(systemName: "arrow.clockwise") }
                            }.frame(width: 44, height: 44).disabled(monitor.loading).accessibilityLabel("Refresh")
                        }
                        Button { settings = true } label: { Image(systemName: "gearshape").frame(width: 44, height: 44) }
                            .accessibilityLabel("Settings")
                    }.foregroundStyle(.primary)
                    if let problem = monitor.problem {
                        VStack(alignment: .leading, spacing: 10) {
                            Label(problem, systemImage: "exclamationmark.triangle").font(.callout)
                            Button(monitor.expired ? "Sign out" : "Retry") {
                                if monitor.expired { monitor.disconnect() } else { Task { await monitor.refresh() } }
                            }
                        }.card()
                    } else if monitor.detailsProblem {
                        Text("Some lists couldn’t refresh. Pull down to retry.").font(.footnote).foregroundStyle(.secondary)
                    }
                    content()
                }
                .frame(maxWidth: 650).padding(16).frame(maxWidth: .infinity)
            }
            .background(Color.canvas.ignoresSafeArea())
            .refreshable { await monitor.refresh() }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar(.hidden, for: .navigationBar)
        }
    }
}

struct SignIn: View {
    let monitor: Monitor
    @State private var token = ""
    @State private var showMarket = false
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack {
                    Image("Mark").resizable().frame(width: 44, height: 44).clipShape(RoundedRectangle(cornerRadius: 13))
                    Text("A1 Scout").font(.title2.bold())
                }
                VStack(alignment: .leading, spacing: 8) {
                    Image(systemName: "externaldrive.fill").font(.system(size: 56)).foregroundStyle(Color.sun)
                        .padding(.bottom, 26)
                    Text("Your A1 drive").font(.largeTitle.bold())
                    Text("Follow downloads, check your queue and control your drive from your phone.")
                        .foregroundStyle(.white.opacity(0.73))
                }.frame(maxWidth: .infinity, alignment: .leading).padding(24)
                    .background(Color(white: 0.09), in: RoundedRectangle(cornerRadius: 24)).foregroundStyle(.white)
                VStack(alignment: .leading, spacing: 10) {
                    Text("Scout token").eyebrow()
                    SecureField("Paste SCOUT_TOKEN", text: $token).textInputAutocapitalization(.never)
                        .autocorrectionDisabled().privacySensitive().card()
                    Text("Use SCOUT_TOKEN from ~/.nvme-stash/scout.env on your Mac. It stays in this device’s Keychain.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                if let problem = monitor.problem { Text(problem).foregroundStyle(.red).font(.callout) }
                Button {
                    let value = token.trimmingCharacters(in: .whitespacesAndNewlines)
                    Task { await monitor.connect(value); token = "" }
                } label: {
                    if monitor.loading { ProgressView().tint(.black) } else { Label("Connect to A1", systemImage: "arrow.right") }
                }.buttonStyle(ActionButton()).disabled(token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || monitor.loading)
                Button { showMarket = true } label: {
                    Label("Browse RAM Scout", systemImage: "memorychip")
                }.buttonStyle(ActionButton(primary: false)).disabled(monitor.loading)
                    .sheet(isPresented: $showMarket) { RAMHome(standalone: true) }
                Button("Explore with sample data") { monitor.preview(.busy) }
                    .frame(maxWidth: .infinity, minHeight: 44).disabled(monitor.loading)
            }.frame(maxWidth: 540).padding(22).frame(maxWidth: .infinity)
        }.background(Color.canvas.ignoresSafeArea())
    }
}
