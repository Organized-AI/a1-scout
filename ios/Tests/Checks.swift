import Foundation

// Runs against the app sources with the macOS Swift toolchain. No account, network, or Keychain writes.
@main struct Checks {
    @MainActor static func main() async throws {
        let stamp = "2026-12-23T13:05:00.100Z"
        let now = date(stamp)!
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let payload = #"""
        {"presence":{"machine":"desktop","present":true,"busy":false,"at":"2026-12-23T13:05:00.100Z"},
         "activity":{"state":"running","updated_at":"2026-12-23T13:05:00.100Z","dl_started_at":"2026-12-23T13:04:00.100Z",
           "current":{"repo":"a/b","done_bytes":100,"total_bytes":200},"done":[{"repo":"a/d","bytes":200}],
           "queue":[{"repo":"a/c","bytes":200,"when":"now"},{"repo":"a/e","bytes":500,"when":"later"}]},
         "next":[{"repo":"a/z","when":"needs license"}],"licenses":{"a/z":{"access":"blocked"}}}
        """#
        var a = try decoder.decode(Activity.self, from: Data(payload.utf8))
        precondition(a.drive(now) == .busy && a.drive(now).commands.isEmpty)
        let run = a.run(now)!
        precondition(run.total == 600 && run.downloaded == 300 && run.fraction == 0.5)
        precondition(run.speed(asOf: now) == 5 && run.speed(asOf: now.addingTimeInterval(-45)) == nil)
        precondition(a.blocked == ["a/z"])
        precondition(a.drive(now.addingTimeInterval(90)) == .idle)
        precondition(a.drive(now.addingTimeInterval(240)) == .offline)
        a.presence?.present = false
        precondition(a.drive(now) == .interrupted)
        a.activity = nil
        precondition(a.drive(now) == .absent)
        a.presence?.attached = true
        precondition(a.drive(now) == .ejected)
        a.presence?.present = true
        a.presence?.busy = true
        a.presence?.logrun = run
        precondition(a.run(now)?.fraction == 0.5)
        a.driveRequest = Ticket(state: "pending", at: stamp, action: "mount")
        precondition(a.pending(now) && !a.pending(now.addingTimeInterval(600)))
        a.driveRequest = Ticket(state: "failed", ackedAt: stamp)
        precondition(a.failure(now) != nil)
        precondition(Pick(repo: "../bad").url == nil)
        precondition(Pick(repo: "a/b", kind: "code").url?.host() == "github.com")
        precondition(Pick(repo: "a/b", kind: "dataset").url?.path == "/datasets/a/b")
        let rows = [Score(suite: "s", model: "b", score: 0.8, tokS: 10),
                    Score(suite: "s", model: "c", score: 1, error: "failed"),
                    Score(suite: "s", model: "a", score: 0.8, tokS: 20)]
        precondition(Score.ranked(rows).map(\.model) == ["a", "b"])
        for command in [Command.run, .eject, .mount] {
            let request = Service.request(path: "test", command: command)
            let body = try JSONDecoder().decode([String:String].self, from: request.httpBody!)
            precondition(request.httpMethod == "POST" && body == (command == .run ? [:] : ["action": command.rawValue]))
        }
        let monitor = Monitor()
        monitor.preview(.idle)
        await monitor.perform(.eject)
        precondition(monitor.drive == .ejected)
        await monitor.perform(.run)
        precondition(monitor.drive == .ejected)
        await monitor.perform(.mount)
        precondition(monitor.drive == .idle)
        await monitor.perform(.run)
        precondition(monitor.drive == .busy && monitor.interval == 8)
        await monitor.perform(.eject)
        precondition(monitor.drive == .busy)
        monitor.disconnect()
        precondition(!monitor.connected && monitor.picks == nil)
        try checkRAM()
        print("A1 Scout checks passed")
    }
}
