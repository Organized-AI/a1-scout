import Foundation
import UserNotifications

func checkRAM() throws {
    let url = "https://www.facebook.com/marketplace/item/123456789/"
    precondition(MarketLink.listing("https://m.facebook.com/marketplace/item/123456789?ref=search")?.absoluteString == url)
    precondition(MarketLink.listing("https://facebook.com.example/marketplace/item/123456789/") == nil)
    precondition(MarketLink.listing("https://www.facebook.com/share/123456789/") == nil)
    precondition(MarketLink.conversation(url) == nil)
    precondition(MarketLink.conversation("https://www.facebook.com/messages/t/987654321/?tracking=id")?.absoluteString == "https://www.messenger.com/t/987654321/")
    precondition(MarketLink.conversation("https://messenger.com/t/123456789/other") == nil)

    for page in [MarketLink.inbox, MarketLink.messages, MarketLink.browse, URL(string: url)!] {
        precondition(MarketLink.webDestination(page) == page)
    }
    let chat = URL(string: "https://www.messenger.com/t/987654321/?tracking=id")
    precondition(MarketLink.webDestination(chat)?.absoluteString == "https://www.facebook.com/messages/t/987654321/")
    for blocked in ["fb-messenger://thread/123456789", "fb://marketplace", "itms-apps://apps.apple.com/",
                    "https://facebook.com.example.com/", "https://www.facebook.com@other.example/",
                    "https://name@facebook.com/", "https://www.facebook.com:8080/",
                    "https://www.messenger.com/login", "http://facebook.com/", "javascript:void(0)"] {
        precondition(MarketLink.webDestination(URL(string: blocked)) == nil)
    }

    let limits = Limits(opening: 950, counter1: 1000, final: 1100, walkAway: 1150)
    precondition(!Limits(opening: 950, counter1: 900, final: 1100, walkAway: 1150).valid)
    precondition(ListingInput(url, title: "Mac", asking: 800, ladder: limits) == nil)
    let input = ListingInput(url, title: "Mac", asking: 1300, ladder: limits)!
    let encoded = try RAMService.encode(input)
    let body = try JSONSerialization.jsonObject(with: encoded) as! [String:Any]
    precondition((body["ladder"] as? [String:Int])?["walk_away"] == 1150)
    let message = try RAMService.encode(MessageInput(status: "sent", messageId: "draft-id"))
    let fields = try JSONDecoder().decode([String:String].self, from: message)
    precondition(fields == ["status": "sent", "message_id": "draft-id"])
    precondition((try? RAMService.path("../deals")) == nil)

    let thread: Negotiation = try RAMService.decode(Data(#"""
    {"negotiation_id":"neg_0123456789abcdef01234567","url":"https://www.facebook.com/marketplace/item/123456789/",
     "mode":"message","status":"open","ask":1200,"offer":950,
     "ladder":{"opening":950,"counter1":1000,"final":1100,"walk_away":1150},
     "thread":[{"side":"seller","status":"received","text":"1200","amount":1200}],
     "checklist":{"accept_open":false,"items":[{"label":"AppleCare","ok":false}]}}
    """#.utf8))
    let safe = try RAMService.path(thread.id)
    precondition(safe == thread.id && thread.listing?.absoluteString == url)
    precondition(thread.permits("counter") && !thread.permits("accept"))
    precondition(thread.ladder?.walkAway == 1150 && thread.thread.first?.amount == 1200)
    precondition(thread.canCopy("Can we meet tomorrow?", kind: "counter"))
    precondition(!thread.canCopy("Agreed", kind: "accept"))
    precondition(!thread.canCopy("  \n ", kind: nil))
    precondition(!thread.canCopy(String(repeating: "a", count: 2001), kind: nil))
    let now = Date(timeIntervalSince1970: 1_800_000_000)
    let first = try FollowUp.request(thread.id, at: now.addingTimeInterval(3600), now: now)
    let later = try FollowUp.request(thread.id, at: now.addingTimeInterval(7200), now: now)
    precondition(first.identifier == later.identifier)
    precondition(first.trigger?.repeats == false)
    precondition(!first.content.body.contains(thread.id) && !first.content.body.contains("1200"))
    precondition((try? FollowUp.request(thread.id, at: now, now: now)) == nil)
    precondition((try? FollowUp.identifier("other")) == nil)
    let history: MarketHistory = try RAMService.decode(Data(#"""
    {"days_of_data":[
      {"observed_day":"2026-12-22","group_key":"one","median":1200},
      {"observed_day":"2026-12-23","group_key":"two","median":1800},
      {"observed_day":"2026-12-23","group_key":"one","median":1250},
      {"observed_day":"2026-12-24","group_key":"one","median":null}]}
    """#.utf8))
    precondition(history.latest.map(\.median) == [1250, 1800])
    precondition(history.series(for: "one").map(\.median) == [1200,1250])

    let feed: MarketFeed = try RAMService.decode(Data(#"""
    {"generated_at":"2026-12-23T12:00:00Z","deals":{"ranked":[
       {"title":"Mac","source":"fbm","url":"https://www.facebook.com/marketplace/item/123456789/","status":"sold","price":1200}]},
     "pull":{"sources":{"fbm":{"status":"not_run","observed_at":"2026-12-16T12:00:00Z"}}},
     "meta":{"apify":{"budget":6,"used":6.01}}}
    """#.utf8))
    precondition(feed.overBudget && feed.facebook?.status == "not_run")
    for (used, cap, limit, blocked) in [(6.0136, 5, 5.0, true), (9.99, 15, 10.0, false), (10, 15, 10.0, true)] {
        let sample: MarketFeed = try RAMService.decode(Data("""
        {"deals":{"ranked":[]},"meta":{"apify":{"budget":10,"cap":\(cap),"used":\(used)}}}
        """.utf8))
        precondition(sample.meta?.apify?.limit == limit && sample.overBudget == blocked)
    }
    precondition(feed.stale(at: date("2026-12-24T12:00:00Z")!))
    precondition(!feed.deals.ranked[0].available && feed.deals.ranked[0].isFacebook)
    print("RAM Scout checks passed")
}
