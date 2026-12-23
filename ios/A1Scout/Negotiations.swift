import SwiftUI
import UniformTypeIdentifiers

struct OwnerLogin: View {
    let store: RAMStore
    @State private var key = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Image(systemName: "lock.shield.fill").font(.largeTitle).foregroundStyle(Color.gold)
            Text("Private negotiations").font(.title2.bold())
            Text("Use your RAM Scout owner key or sync passphrase. This is separate from your A1 token.").font(.callout)
            SecureField("Owner key or passphrase", text: $key).textInputAutocapitalization(.never)
                .autocorrectionDisabled().privacySensitive().padding().background(Color.canvas, in: RoundedRectangle(cornerRadius: 12))
            if let issue = store.issue { Text(issue).font(.callout).foregroundStyle(.orange) }
            Button(store.working ? "Checking…" : "Unlock negotiations") {
                let value = key.trimmingCharacters(in: .whitespacesAndNewlines)
                key = ""
                Task { await store.unlock(value) }
            }.buttonStyle(ActionButton()).disabled(key.isEmpty || store.working)
            Text("Your key stays in memory. Lock when finished. After five minutes away, you’ll need to unlock again.")
                .font(.footnote).foregroundStyle(.secondary)
        }.card()
        Label("Write offers here and send them yourself in Messenger. Paste seller replies to keep the thread up to date.", systemImage: "bubble.left.and.bubble.right")
            .font(.callout).foregroundStyle(.secondary)
    }
}

struct NegotiationList: View {
    let store: RAMStore
    @Binding var selected: String?
    let new: () -> Void
    var body: some View {
        Button(action: new) { Label("Add Marketplace listing", systemImage: "plus") }.buttonStyle(ActionButton())
        if let issue = store.issue { Text(issue).foregroundStyle(.orange) }
        if store.threads.isEmpty {
            ContentUnavailableView("No conversations yet", systemImage: "bubble.left.and.bubble.right",
                                   description: Text("Start with a Facebook Marketplace item link and your price limits."))
        }
        ForEach(store.threads) { thread in
            Button { selected = thread.id } label: {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text(thread.status).eyebrow().foregroundStyle(thread.closed ? Color.secondary : Color.gold)
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption)
                    }
                    Text(thread.name).font(.headline).multilineTextAlignment(.leading)
                    HStack {
                        if let ask = thread.ask { Text("Seller \(dollars(ask))") }
                        Spacer()
                        if let offer = thread.offer { Text("You \(dollars(offer))") }
                    }.font(.subheadline.monospacedDigit())
                }.card()
            }.buttonStyle(.plain)
        }
    }
}

struct NewNegotiation: View {
    let store: RAMStore
    let seed: Deal?
    let opened: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var link = ""
    @State private var title = ""
    @State private var asking = ""
    @State private var opening = ""
    @State private var counter = ""
    @State private var final = ""
    @State private var ceiling = ""

    var input: ListingInput? {
        guard let ask = Int(asking), let first = Int(opening), let next = Int(counter),
              let last = Int(final), let max = Int(ceiling) else { return nil }
        return ListingInput(link, title: title, asking: ask,
                            ladder: Limits(opening: first, counter1: next, final: last, walkAway: max))
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Facebook Marketplace item URL", text: $link)
                        .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                    TextField("Listing title", text: $title)
                    price("Asking price", $asking)
                } header: { Text("Listing") } footer: {
                    if MarketLink.listing(link) == nil {
                        Text("Paste the full https://www.facebook.com/marketplace/item/… link. Shared short links won’t work.")
                    } else {
                        Text("Confirm the seller’s current price before making an offer.")
                    }
                }
                Section {
                    price("Opening offer", $opening)
                    price("First counter", $counter)
                    price("Final offer", $final)
                    price("Walk away above", $ceiling)
                } header: { Text("Private limits · USD") } footer: {
                    Text("Use increasing or equal whole dollars. Open at or below asking. An existing negotiation keeps its limits.")
                }
                if let issue = store.issue { Text(issue).foregroundStyle(.orange) }
                Button(store.working ? "Opening…" : "Open negotiation") {
                    guard let input else { return }
                    Task { if let id = await store.start(input) { opened(id) } }
                }.disabled(input == nil || store.working)
                Text("Saved to your private RAM Scout workspace. No message is sent.").font(.footnote).foregroundStyle(.secondary)
            }.navigationTitle("New negotiation").navigationBarTitleDisplayMode(.inline)
                .toolbar { Button("Cancel") { dismiss() }.disabled(store.working) }
        }
        .interactiveDismissDisabled(store.working)
        .onAppear {
            store.issue = nil
            link = seed?.link?.absoluteString ?? ""
            title = seed?.title ?? ""
            if let price = seed?.price { asking = String(format: "%.0f", price) }
        }
    }

    func price(_ label: String, _ value: Binding<String>) -> some View {
        LabeledContent(label) {
            TextField("$0", text: value).keyboardType(.numberPad).multilineTextAlignment(.trailing)
                .frame(maxWidth: 110).accessibilityLabel(label)
        }
    }
}

struct NegotiationDetail: View {
    let store: RAMStore
    let id: String
    @State private var suggestion: Suggestion?
    @State private var draft = ""
    @State private var kind: String?
    @State private var savedDraft: Negotiation.Line?
    @State private var reply = ""
    @State private var amount = ""
    @State private var threadURL = ""
    @State private var confirmSent = false
    @State private var copied = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        ScrollView {
            if let thread = store.threads.first(where: { $0.id == id }) {
                VStack(alignment: .leading, spacing: 16) {
                    overview(thread)
                    if !thread.closed {
                        if let issue = store.issue { Text(issue).foregroundStyle(.orange) }
                        composer(thread)
                        incoming
                    }
                    Text("Recorded messages").eyebrow().foregroundStyle(.secondary)
                    ForEach(Array(thread.thread.enumerated().reversed()), id: \.offset) { _, line in
                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                Text(line.side == "seller" ? "Seller" : line.side == "me" ? "You" : "Activity").eyebrow()
                                Text(line.status).font(.caption)
                                Spacer()
                                if let at = date(line.at) { Text(at, style: .date).font(.caption) }
                            }.foregroundStyle(.secondary)
                            if let body = line.text, !body.isEmpty { Text(body).textSelection(.enabled) }
                            if let value = line.amount { Text(dollars(value)).monospacedDigit().bold() }
                            if line.status == "draft", thread.permits(line.kind), let text = line.text {
                                Button("Use saved draft") {
                                    savedDraft = line
                                    draft = text
                                    kind = line.kind
                                }
                            }
                        }.card()
                    }
                }.padding(16).frame(maxWidth: 650)
                .confirmationDialog("Did you send this exact message in Messenger?", isPresented: $confirmSent, titleVisibility: .visible) {
                    Button("Yes, record as sent") {
                        let record = savedDraft
                        let input = record?.text == draft && record?.messageId != nil
                            ? MessageInput(status: "sent", messageId: record?.messageId)
                            : MessageInput(direction: "out", body: draft, status: "sent", kind: kind)
                        Task {
                            if await store.record(id, input: input) != nil {
                                draft = ""; kind = nil; savedDraft = nil; suggestion = nil
                            }
                        }
                    }
                    Button("Cancel", role: .cancel) {}
                } message: { Text("This updates RAM Scout only.") }
            } else { ContentUnavailableView("Conversation unavailable", systemImage: "lock") }
        }
        .background(Color.canvas)
        .navigationTitle("Negotiation").navigationBarTitleDisplayMode(.inline)
        .scrollDismissesKeyboard(.interactively)
        .refreshable { await store.unlock() }
        .toolbar { Button("Lock", systemImage: "lock.fill") { store.lock() }.disabled(store.working) }
        .overlay(alignment: .top) {
            if store.working { ProgressView().padding(12).background(.regularMaterial, in: Capsule()) }
        }
        .onChange(of: draft) { _, _ in copied = false }
    }

    func overview(_ thread: Negotiation) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(thread.status).eyebrow().foregroundStyle(Color.gold)
            Text(thread.name).font(.headline)
            if let ask = thread.ask { LabeledContent("Seller", value: dollars(ask)) }
            if let offer = thread.offer { LabeledContent("My offer", value: dollars(offer)) }
            if let limits = thread.ladder {
                DisclosureGroup("Private limits") {
                    LabeledContent("Opening", value: dollars(Double(limits.opening)))
                    LabeledContent("Counter", value: dollars(Double(limits.counter1)))
                    LabeledContent("Final", value: dollars(Double(limits.final)))
                    LabeledContent("Walk away", value: dollars(Double(limits.walkAway)))
                }.font(.subheadline)
            }
            if let checks = thread.checklist {
                DisclosureGroup("Device checks · \(checks.items.filter(\.ok).count)/\(checks.items.count)") {
                    ForEach(checks.items, id: \.label) { check in
                        Label(check.label, systemImage: check.ok ? "checkmark.circle.fill" : "circle")
                            .font(.callout).frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 4)
                    }
                }
            }
            if let url = thread.listing { Link("Check listing on Facebook ↗", destination: url) }
        }.card()
    }

    func composer(_ thread: Negotiation) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Button {
                Task { suggestion = await store.suggest(id) }
            } label: { Label("Suggest next move", systemImage: "sparkles") }.buttonStyle(ActionButton(primary: false))
            if let suggestion {
                if let reason = suggestion.move.reason { Text(reason).font(.callout) }
                ForEach(Array(suggestion.drafts.enumerated()), id: \.offset) { _, option in
                    if thread.permits(option.kind) {
                        Button {
                            draft = option.text
                            kind = option.kind
                            savedDraft = nil
                        } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(option.source == "ai" ? "Use AI draft" : "Use suggested draft").font(.subheadline.bold())
                                Text(option.text).font(.callout).foregroundStyle(.primary).multilineTextAlignment(.leading)
                            }
                        }
                    }
                }
            }
            Text("Your message").eyebrow()
            TextField("Write or edit your offer", text: $draft, axis: .vertical)
                .lineLimit(3...10).padding(12).background(Color.canvas, in: RoundedRectangle(cornerRadius: 12))
            TextField("Messenger thread URL (optional)", text: $threadURL)
                .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled().font(.callout)
            let chat = MarketLink.conversation(threadURL)
            if !threadURL.isEmpty && chat == nil {
                Text("Use a numeric messenger.com/t/… or facebook.com/messages/t/… link.").font(.footnote).foregroundStyle(.orange)
            }
            let invalid = draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || draft.utf16.count > 2000 || !thread.permits(kind)
            Button {
                guard let destination = chat ?? thread.listing else { return }
                UIPasteboard.general.setItems([[UTType.utf8PlainText.identifier: draft]],
                    options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(300)])
                copied = true
                openURL(destination)
            } label: {
                Label(chat == nil ? "Copy & open Facebook" : "Copy & open Messenger", systemImage: "doc.on.doc")
            }.buttonStyle(ActionButton()).disabled(invalid || (!threadURL.isEmpty && chat == nil))
            Text(copied ? "Copied. Paste and send in Messenger, then return here to record it." :
                 "Verify the seller, listing and price before sending. Only your draft is copied.").font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if draft.utf16.count > 2000 {
                Text("Shorten your message to 2,000 characters.").font(.footnote).foregroundStyle(.orange)
            }
            Button("Mark sent") { confirmSent = true }.buttonStyle(ActionButton(primary: false)).disabled(invalid)
        }.card().disabled(store.working)
    }

    var incoming: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Seller reply").eyebrow()
            TextField("Paste the seller’s reply", text: $reply, axis: .vertical).lineLimit(2...8)
                .padding(12).background(Color.canvas, in: RoundedRectangle(cornerRadius: 12))
            TextField("Counter in USD (optional)", text: $amount).keyboardType(.numberPad)
            Text("RAM Scout saves the reply privately and can infer a price from the text. Enter the counter to override it.")
                .font(.footnote).foregroundStyle(.secondary)
            Button("Log reply & suggest") {
                let input = MessageInput(direction: "in", body: reply, amount: Int(amount))
                Task {
                    if let result = await store.record(id, input: input) {
                        suggestion = result.suggestion
                        reply = ""; amount = ""
                    }
                }
            }.buttonStyle(ActionButton(primary: false))
                .disabled(reply.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || reply.utf16.count > 2000 ||
                          (!amount.isEmpty && !(1..<1_000_000).contains(Int(amount) ?? 0)))
        }.card().disabled(store.working)
    }
}
