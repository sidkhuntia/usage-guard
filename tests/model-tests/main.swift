// Model tests: compiled with app/Sources/Model.swift by scripts/test.sh (top-level code needs main.swift).
// Fixtures are real guard output; regenerate them with tests/make_fixtures.py.
import Foundation

var failures = 0
func check(_ ok: Bool, _ what: @autoclosure () -> String, line: Int = #line) {
    if !ok { failures += 1; print("FAIL line \(line): \(what())") }
}
func equal<T: Equatable>(_ got: T, _ want: T, line: Int = #line) { check(got == want, "got \(got), want \(want)", line: line) }

typealias Status = GuardStatus
func load(_ path: String) -> [String: Any] {
    try! JSONSerialization.jsonObject(with: FileManager.default.contents(atPath: path)!) as! [String: Any]
}
func fixture(_ name: String, _ changes: [String: Any] = [:], chat: (id: String, changes: [String: Any])? = nil) -> Status {
    var json = load("tests/fixtures/\(name).json").merging(changes) { $1 }
    if let chat {
        json["sessions"] = (json["sessions"] as! [[String: Any]]).map {
            $0["session_id"] as? String == chat.id ? $0.merging(chat.changes) { $1 } : $0
        }
    }
    return try! Status.decode(JSONSerialization.data(withJSONObject: json))
}
extension Status {
    func chat(_ id: String) -> Chat { (sessions + settled).first { $0.id == id }! }
    var title: String { headline(connected: true, notifies: true).title }
    var detail: String { headline(connected: true, notifies: true).detail }
    func at(_ t: Double?) -> String { Fmt.clock(t!, now: now) }
}

// A live `--status` from the guard under test, passed on the command line.
if CommandLine.arguments.count > 1 {
    do { _ = try Status.decode(FileManager.default.contents(atPath: CommandLine.arguments[1])!) }
    catch { check(false, "real status decode: \(error)") }
}
do {
    _ = try Status.decode(Data("{\"version\":4,\"now\":1}".utf8))
    check(false, "an older guard must be refused")
} catch { check(error.localizedDescription.contains("older"), "old guard message: \(error)") }

let room = fixture("room"), wrapping = fixture("wrapping"), stopped = fixture("stopped"), ready = fixture("ready")
let credits = fixture("credits"), paused = fixture("paused"), blind = fixture("unreadable"), first = fixture("first-run")
let strict = fixture("strict"), early = fixture("early-stop"), weekly = fixture("weekly"), near = fixture("credits-near")

// One situation at a time, most serious first.
equal([room, wrapping, stopped, ready, credits, paused, blind, first, strict, early, weekly].map { $0.situation(connected: true) },
      [.room, .nearLimit, .stopped, .room, .onCredits, .paused, .unreadable, .unreadable, .strictStop, .stopped, .stopped])
check([room, stopped, blind].allSatisfy { $0.situation(connected: false) == .disconnected }, "missing hooks beat everything")

// Headlines.
equal(room.title, "Plenty of room")
equal(room.detail, "Claude starts wrapping up at 90%.")
equal(fixture("room", ["wrap_up_seven_day": 35]).detail, "Claude starts wrapping up at 35% of the weekly limit.")
equal(wrapping.title, "Wrapping up 2 chats")
equal(stopped.title, "Stopped until \(stopped.at(stopped.resumeAt))")
equal(stopped.detail, "The 5-hour limit is used up. You’ll get a notification when Claude can continue.")
equal(stopped.headline(connected: true, notifies: false).detail, "The 5-hour limit is used up.")
equal(weekly.headline(connected: true, notifies: false).detail, "The weekly limit is used up.")
equal(early.headline(connected: true, notifies: false).detail, "The 5-hour limit is past your early stop.")
check(credits.title == "Using paid credits" && credits.detail.contains("can be charged until"), credits.detail)
equal(paused.title, "Wrap-up paused until \(paused.at(paused.pausedUntil))")
equal(paused.detail, "Claude still stops at 100%, before paid credits.")
check(blind.detail.contains("may not stop at the limit") && blind.detail.contains(blind.at(blind.dataTs)), blind.detail)
equal(first.title, "No usage reading yet")
equal(near.title, "Close to the 5-hour limit")

// Rows say what the chat is doing; one extra button at most.
equal(room.orderedChats.map(\.id), ["chat-a", "chat-c", "chat-b", "chat-d", "chat-e", "chat-f"])
equal(room.rowStatus(room.chat("chat-a")).text, "chat-a, working, 1 helper")
equal(room.rowStatus(room.chat("chat-b")), RowStatus(text: "Stopped at its $5 budget", tone: .critical))
equal(room.rowStatus(room.chat("chat-c")).text, "chat-c, working, $4.30 of $20")
equal(room.rowStatus(room.chat("chat-d")).text, "chat-d, idle 25m")
equal(wrapping.rowStatus(wrapping.chat("chat-a")), RowStatus(text: "Wrapping up", tone: .warning))
equal(stopped.rowStatus(stopped.chat("chat-a")).text, "Wrapped up before the limit")
equal(stopped.rowStatus(stopped.chat("chat-c")), RowStatus(text: "Stopped mid-task", tone: .critical))
equal(ready.rowStatus(ready.chat("chat-a")).text, "Wrapped up, ready to continue")
equal(ready.rowStatus(ready.chat("chat-c")), RowStatus(text: "Stopped mid-task, ready to continue"))
let going = fixture("wrapping", chat: ("chat-a", ["phase": "working", "rules": ["exempt": true, "no_credits": false]]))
equal(going.rowStatus(going.chat("chat-a")).text, "Working until 100%")
equal(room.orderedChats.map(room.rowAction), [nil, nil, .raiseBudget(10), nil, nil, nil])
equal(wrapping.rowAction(wrapping.chat("chat-a")), .keepGoing)
let spent = fixture("room", chat: ("chat-b", ["cost_usd": 23.0]))
equal(spent.rowAction(spent.chat("chat-b")), .raiseBudget(40))

// Chat choices.
equal(room.choices(for: room.chat("chat-a")), [.wrapUp, .keepGoing])
equal(near.choices(for: near.chat("chat-c")), [.wrapUp, .keepGoing, .noCredits])
equal(near.chat("chat-a").choice, .noCredits)
equal(going.chat("chat-a").choice, .keepGoing)
check(room.explain(.wrapUp).contains("90%") && room.explain(.keepGoing).contains("until 100%")
      && near.explain(.keepGoing).contains("paid credits"), "choice text")
equal(room.costNote(room.chat("chat-b")), "About $5.02 so far at API prices. This isn’t your bill.")
let helped = fixture("room", chat: ("chat-a", ["helpers_cost_usd": 2.3]))
check(helped.costNote(helped.chat("chat-a")).contains("plus $2.30 in helpers"), helped.costNote(helped.chat("chat-a")))

// Names.
let names = [["title": "T", "first_prompt": "p"], ["title": NSNull(), "first_prompt": "p"],
             ["title": NSNull(), "first_prompt": NSNull(), "cwd": "/w/proj"], ["title": NSNull(), "first_prompt": NSNull(), "cwd": NSNull()]]
equal(names.map { fixture("room", chat: ("chat-a", $0)).chat("chat-a").displayName }, ["T", "p", "proj", "chat-a"])

// Menu bar.
equal(room.menuBar(connected: true).title, "31%")
equal(stopped.menuBar(connected: true).title, stopped.at(stopped.resumeAt))
equal(blind.menuBar(connected: true).title, "")
equal(room.menuBar(connected: false).title, "Off")

// Notifications: once per change, never for a standing state.
func notes(_ a: Status, _ b: Status) -> [Note] { Status.notes(from: a, to: b) }
check([room, wrapping, stopped, ready, credits, blind].allSatisfy { notes($0, $0).isEmpty }, "nothing changed, nothing sent")
let wrapNote = notes(room, wrapping)
equal(wrapNote.map(\.title), ["5-hour limit at 92%"])
equal(wrapNote.first?.body, "2 chats are wrapping up. Open Usage Guard to keep one going.")
let stopNote = notes(wrapping, stopped)
equal(stopNote.map(\.title), ["Claude stopped until \(stopped.at(stopped.resumeAt))"])
equal(stopNote.first?.body, "The 5-hour limit is used up. 1 chat wrapped up first. 1 chat was cut off mid-task.")
let later = fixture("ready", ["now": stopped.resumeAt! + 5])
equal(notes(stopped, later).map(\.body), ["Your limit has reset. 2 chats are ready to pick up."])
equal(notes(stopped, ready), [])  // lifted early by the user, not by a reset
let unblocked = fixture("room", chat: ("chat-b", ["blocked": false, "cost_usd": 4.0]))
equal(notes(unblocked, room).map { "\($0.title): \($0.body)" }, ["Compare usage tracking apps: Stopped at its $5 budget."])
equal(notes(wrapping, stopped).first?.id, notes(wrapping, fixture("stopped", ["resume_at": stopped.resumeAt! + 1])).first?.id)

// Commands.
equal(GuardCommand.wrapUp(.fiveHour, 85), ["--wrap-five-hour", "85"])
equal(GuardCommand.wrapUp(.sevenDay, 95), ["--wrap-seven-day", "95"])
equal(GuardCommand.credits(allowed: false), ["--credits", "block"])
equal(GuardCommand.settleAfter(3600), ["--settle-after", "3600"])
equal(GuardCommand.unsettle("c1"), ["--session", "c1", "--unsettle"])
equal(GuardCommand.budget("c1", 7.5), ["--session", "c1", "--set", "budget", "7.5"])
equal(GuardCommand.budget("c1", nil), ["--session", "c1", "--set", "budget", "off"])
equal(GuardCommand.choice("c1", .keepGoing), [["--session", "c1", "--set", "exempt", "on"], ["--session", "c1", "--set", "no_credits", "off"]])

// Formatting.
equal([Fmt.percent(99.6), Fmt.percent(100), Fmt.budget(5), Fmt.budget(7.5), Fmt.money(0.07)], ["99%", "100%", "$5", "$7.50", "$0.07"])
equal([0, 3600, 43200, 86400, 5400].map(Fmt.duration), ["Never", "1 hour", "12 hours", "1 day", "90 minutes"])
equal([5, 480, 7300, 200000].map { Fmt.idle($0) }, ["just now", "idle 8m", "idle 2h", "idle 2d"])
equal(Fmt.choices([80, 90], current: 90), [80, 90])
equal(Fmt.choices([80, 90], current: 85), [80, 85, 90])
check(Fmt.clock(5 * 86400, now: 0).count > Fmt.clock(3600, now: 0).count, "far times name the day")

print(failures == 0 ? "Swift model tests: all passed" : "Swift model tests: \(failures) failed")
exit(failures == 0 ? 0 : 1)
