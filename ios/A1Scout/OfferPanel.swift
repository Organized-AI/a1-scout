import SwiftUI
import UniformTypeIdentifiers

struct OfferContext {
    let thread: Negotiation
    let median: Double?
    @Binding var draft: String
    @Binding var kind: String?
    @Binding var suggestion: Suggestion?
    let suggest: () async -> Suggestion?
    let selected: () -> Void
}

struct DraftChoices: View {
    let context: OfferContext
    @State private var working = false
    @State private var failed = false

    var body: some View {
        Button {
            working = true
            Task {
                let result = await context.suggest()
                failed = result == nil
                context.suggestion = result
                working = false
            }
        } label: {
            Label(working ? "Checking…" : "Suggest next move", systemImage: "sparkles")
        }.buttonStyle(ActionButton(primary: false)).disabled(working)
        if failed { Text("Couldn’t get a suggestion. Check your negotiation and try again.").font(.footnote).foregroundStyle(.orange) }
        if let suggestion = context.suggestion {
            if let reason = suggestion.move.reason { Text(reason).font(.callout) }
            ForEach(Array(suggestion.drafts.enumerated()), id: \.offset) { _, option in
                if context.thread.permits(option.kind) {
                    Button {
                        context.draft = option.text
                        context.kind = option.kind
                        context.selected()
                    } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(option.source == "ai" ? "Use AI draft" : "Use suggested draft").font(.subheadline.bold())
                            Text(option.text).font(.callout).foregroundStyle(.primary).multilineTextAlignment(.leading)
                        }
                    }
                }
            }
        }
    }
}

struct OfferPanel: View {
    let context: OfferContext
    @State private var expanded = false
    @State private var copied = false

    var body: some View {
        let thread = context.thread
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Button {
                    expanded.toggle()
                } label: {
                    HStack {
                        Image(systemName: expanded ? "chevron.down" : "chevron.up")
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Offer assistant").font(.subheadline.bold())
                            Text(thread.name).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                        }
                        Spacer()
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityValue(expanded ? "Expanded" : "Collapsed")
                Button(copied ? "Copy again" : "Copy offer") {
                    UIPasteboard.general.setItems([[UTType.utf8PlainText.identifier: context.draft]],
                        options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(300)])
                    copied = true
                }.buttonStyle(.borderedProminent).tint(Color.sun).foregroundStyle(Color.black)
                    .disabled(!thread.canCopy(context.draft, kind: context.kind))
            }
            if expanded {
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        TextField("Your offer", text: context.$draft, axis: .vertical)
                            .lineLimit(2...6).padding(10).background(Color.canvas, in: RoundedRectangle(cornerRadius: 12))
                        if context.draft.utf16.count > 2000 { Text("Maximum 2,000 characters.").foregroundStyle(.orange) }
                        if let ask = thread.ask { LabeledContent("Seller", value: dollars(ask)) }
                        if let offer = thread.offer { LabeledContent("Last offer", value: dollars(offer)) }
                        if let median = context.median { LabeledContent("Refurbished median", value: dollars(median)) }
                        if let cap = thread.ladder?.walkAway { LabeledContent("Private ceiling", value: dollars(Double(cap))) }
                        DraftChoices(context: context)
                    }.font(.subheadline)
                }.frame(maxHeight: 252).scrollDismissesKeyboard(.interactively)
            } else if !context.draft.isEmpty {
                Text(context.draft).font(.callout).lineLimit(2)
            }
            if copied {
                Text("Paste in the correct chat and tap Send on Facebook.").font(.caption)
            }
        }
        .padding(12).background(Color.panel)
        .onChange(of: context.draft) { _, _ in copied = false }
    }
}
