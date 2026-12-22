import Foundation

/// The two plan windows the guard watches.
enum LimitWindow: String, CaseIterable, Identifiable {
    case fiveHour = "five_hour", sevenDay = "seven_day"
    var id: String { rawValue }
    var title: String { self == .fiveHour ? "5-hour" : "Weekly" }
    var inSentence: String { self == .fiveHour ? "5-hour" : "weekly" }
}

/// What a chat does when a limit is close. One choice in the app; two rules in the guard.
enum ChatChoice: String, CaseIterable, Identifiable {
    case wrapUp, keepGoing, noCredits
    var id: String { rawValue }
    var title: String {
        switch self {
        case .wrapUp: return "Wrap up"
        case .keepGoing: return "Keep going"
        case .noCredits: return "No credits"
        }
    }
}

/// CLI argument lists for the guard script, kept pure so tests can check them.
enum GuardCommand {
    static func wrapUp(_ window: LimitWindow, _ percent: Int) -> [String] {
        [window == .fiveHour ? "--wrap-five-hour" : "--wrap-seven-day", String(percent)]
    }
    static func credits(allowed: Bool) -> [String] { ["--credits", allowed ? "allow" : "block"] }
    static func strict(_ on: Bool) -> [String] { ["--strict", on ? "on" : "off"] }
    static func usageApi(_ on: Bool) -> [String] { ["--usage-api", on ? "on" : "off"] }
    static func settleAfter(_ seconds: Int) -> [String] { ["--settle-after", String(seconds)] }
    static func settle(_ sessionId: String) -> [String] { ["--session", sessionId, "--settle"] }
    static func unsettle(_ sessionId: String) -> [String] { ["--session", sessionId, "--unsettle"] }
    static func budget(_ sessionId: String, _ usd: Double?) -> [String] {
        ["--session", sessionId, "--set", "budget", usd.map { String(format: "%g", $0) } ?? "off"]
    }
    /// Two calls: the guard keeps the choices as separate rules.
    static func choice(_ sessionId: String, _ choice: ChatChoice) -> [[String]] {
        [["--session", sessionId, "--set", "exempt", choice == .keepGoing ? "on" : "off"],
         ["--session", sessionId, "--set", "no_credits", choice == .noCredits ? "on" : "off"]]
    }
}

/// Mirrors `usage_guard.py --status`. Pure data + formatting, no UI.
struct GuardStatus: Codable, Equatable {
    struct Window: Codable, Equatable {
        let name: String
        let usedPct: Double
        let threshold: Double   // early hard stop; 100 means none
        let resetsAt: Double?
        let expired: Bool
    }

    /// One chat the guard has seen, with its own rules. T3 helper chats are folded into it.
    struct Chat: Codable, Equatable, Identifiable {
        struct Rules: Codable, Equatable {
            var noCredits: Bool
            var budgetUsd: Double?
            var exempt: Bool
        }
        enum Phase: String, Codable { case working, wrapping, wrapped, stopped, idle }

        let sessionId: String
        let title: String?
        let firstPrompt: String?
        let cwd: String?
        let costUsd: Double
        let helpersCostUsd: Double
        let helpersWorking: Int
        let rules: Rules
        let phase: Phase
        let lastSeen: Double
        let lastPrompt: Double?
        let blocked: Bool
        var id: String { sessionId }

        /// Title, else the first prompt, else the project folder, else a short id.
        var displayName: String {
            if let t = title, !t.isEmpty { return t }
            if let p = firstPrompt, !p.isEmpty { return p }
            return folder ?? String(sessionId.prefix(8))
        }

        var folder: String? {
            guard let c = cwd, !c.isEmpty else { return nil }
            return c == NSHomeDirectory() ? "home folder" : (c as NSString).lastPathComponent
        }

        var choice: ChatChoice { rules.noCredits ? .noCredits : rules.exempt ? .keepGoing : .wrapUp }
        var isBusy: Bool { phase == .working || phase == .wrapping }
        var budgetReached: Bool { rules.budgetUsd.map { costUsd >= $0 } ?? false }
    }

    let version: Int
    let now: Double
    let wrapUpFiveHour: Double
    let wrapUpSevenDay: Double
    let settleAfter: Double        // seconds idle before a chat settles itself; 0 = never
    let creditsAllowed: Bool
    let strict: Bool               // CLI-only: stop when usage can't be read
    let usageApi: Bool
    let usageApiError: String?
    let dataIssue: String?         // why usage can't be read, else nil
    let protectionBlocking: Bool   // the stop is about credits (or strict), so a pause won't lift it
    let paused: Bool
    let pausedUntil: Double?
    let dataTs: Double?
    let windows: [Window]
    let usingOverage: Bool
    let blocking: Bool
    let resumeAt: Double?
    let sessions: [Chat]
    let settled: [Chat]

    static let minimumVersion = 5

    enum DecodeError: LocalizedError {
        case oldGuard
        var errorDescription: String? {
            "The installed guard is older than this app. Reinstall Usage Guard, or run scripts/install.sh."
        }
    }

    static func decode(_ data: Data) throws -> GuardStatus {
        struct Version: Decodable { let version: Int }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard try decoder.decode(Version.self, from: data).version >= minimumVersion else { throw DecodeError.oldGuard }
        return try decoder.decode(GuardStatus.self, from: data)
    }
}

/// The one thing the panel has to say right now.
enum Situation: Equatable {
    case disconnected   // hooks missing: nothing is being watched
    case strictStop     // strict mode is on and usage can't be read
    case stopped        // a limit is used up (or an early stop was reached)
    case onCredits      // past a limit with paid credits allowed
    case unreadable
    case paused
    case nearLimit
    case room
}

struct Headline: Equatable { let title: String; let detail: String }

struct RowStatus: Equatable {
    enum Tone { case normal, warning, critical }
    let text: String
    var tone: Tone = .normal
}

/// The single extra button a chat row may show, only while it is useful.
enum RowAction: Equatable { case keepGoing, raiseBudget(Double) }

struct Note: Equatable { let id: String; let title: String; let body: String }

extension GuardStatus {
    func reading(for window: LimitWindow) -> Window? {
        windows.first { $0.name == window.rawValue && !$0.expired }
    }

    func wrapUpLevel(for window: LimitWindow) -> Double { window == .fiveHour ? wrapUpFiveHour : wrapUpSevenDay }

    private func windows(where test: (Window) -> Bool) -> [LimitWindow] {
        LimitWindow.allCases.filter { reading(for: $0).map(test) ?? false }
    }

    var usedUp: [LimitWindow] { windows { $0.usedPct >= 100 } }
    private var pastEarlyStop: [LimitWindow] { windows { $0.threshold < 100 && $0.usedPct >= $0.threshold } }
    var nearLimit: [LimitWindow] {
        LimitWindow.allCases.filter { w in reading(for: w).map { $0.usedPct >= wrapUpLevel(for: w) } ?? false }
    }
    var wrappingChats: [Chat] { sessions.filter { $0.phase == .wrapping } }

    /// Newest message first. Tool activity doesn't reorder rows, so they stay put under the pointer.
    var orderedChats: [Chat] { sessions.sorted { ($0.lastPrompt ?? 0, $0.id) > ($1.lastPrompt ?? 0, $1.id) } }

    func situation(connected: Bool) -> Situation {
        if !connected { return .disconnected }
        if blocking { return usedUp.isEmpty && !usingOverage && pastEarlyStop.isEmpty ? .strictStop : .stopped }
        if creditsAllowed && (usingOverage || !usedUp.isEmpty) { return .onCredits }
        if dataIssue != nil { return .unreadable }
        if paused { return .paused }
        return nearLimit.isEmpty ? .room : .nearLimit
    }

    private func names(_ ws: [LimitWindow]) -> String {
        ws.map(\.inSentence).joined(separator: " and ") + (ws.count > 1 ? " limits are" : " limit is")
    }

    func headline(connected: Bool, notifies: Bool) -> Headline {
        switch situation(connected: connected) {
        case .disconnected:
            return Headline(title: "Not connected to Claude Code",
                            detail: "Your limits aren’t being watched. Connect, then restart Claude Code.")
        case .strictStop:
            return Headline(title: "Stopped until usage can be read",
                            detail: "Strict mode is on, so Claude waits for a reading.")
        case .stopped:
            let title = resumeAt.map { "Stopped until \(Fmt.clock($0, now: now))" } ?? "Stopped before paid credits"
            let why: String
            if !usedUp.isEmpty { why = "The \(names(usedUp)) used up." }
            else if usingOverage { why = "Claude reported paid usage, and paid credits are off." }
            else { why = "The \(names(pastEarlyStop)) past your early stop." }
            return Headline(title: title, detail: notifies && resumeAt != nil
                            ? why + " You’ll get a notification when Claude can continue." : why)
        case .onCredits:
            let until = usedUp.compactMap { reading(for: $0)?.resetsAt }.max()
            return Headline(title: "Using paid credits",
                            detail: "New work can be charged" + (until.map { " until \(Fmt.clock($0, now: now))." } ?? "."))
        case .unreadable:
            guard let ts = dataTs, ts > 0 else {
                return Headline(title: "No usage reading yet",
                                detail: "Send Claude a message and your limits will show here.")
            }
            return Headline(title: "Can’t read your usage",
                            detail: "Claude keeps working, but may not stop at the limit. Last reading was at \(Fmt.clock(ts, now: now)).")
        case .paused:
            return Headline(title: pausedUntil.map { "Wrap-up paused until \(Fmt.clock($0, now: now))" } ?? "Wrap-up paused",
                            detail: creditsAllowed ? "Claude can continue into paid credits."
                                : "Claude still stops at 100%, before paid credits.")
        case .nearLimit:
            let n = wrappingChats.count
            if n > 0 {
                return Headline(title: "Wrapping up \(n) chat\(n == 1 ? "" : "s")",
                                detail: "Claude was asked to finish the current step and save its work.")
            }
            return Headline(title: "Close to the \(nearLimit.map(\.inSentence).joined(separator: " and ")) limit",
                            detail: "Claude is asked to wrap up at its next step.")
        case .room:
            // The weekly limit moves slowly, so it is only news when it is nearly there.
            let next: LimitWindow = headroom(.sevenDay) < min(10, headroom(.fiveHour)) ? .sevenDay : .fiveHour
            return Headline(title: "Plenty of room",
                            detail: "Claude starts wrapping up at \(Fmt.percent(wrapUpLevel(for: next)))"
                                + (next == .sevenDay ? " of the weekly limit." : "."))
        }
    }

    private func headroom(_ w: LimitWindow) -> Double { wrapUpLevel(for: w) - (reading(for: w)?.usedPct ?? 0) }

    // MARK: chat rows

    private var limitIsClose: Bool { !nearLimit.isEmpty }

    func rowStatus(_ chat: Chat) -> RowStatus {
        if chat.budgetReached, let b = chat.rules.budgetUsd {
            return RowStatus(text: "Stopped at its \(Fmt.budget(b)) budget", tone: .critical)
        }
        if chat.blocked { return RowStatus(text: "Stopped before paid credits", tone: .critical) }
        switch chat.phase {
        case .stopped:
            return blocking ? RowStatus(text: "Stopped mid-task", tone: .critical)
                : RowStatus(text: "Stopped mid-task, ready to continue")
        case .wrapped:
            return RowStatus(text: limitIsClose ? "Wrapped up before the limit" : "Wrapped up, ready to continue")
        case .wrapping:
            return RowStatus(text: "Wrapping up", tone: .warning)
        case .working where limitIsClose && chat.choice == .keepGoing:
            return RowStatus(text: creditsAllowed ? "Working past the limit" : "Working until 100%")
        case .working, .idle:
            var parts = [chat.folder, chat.isBusy ? "working" : Fmt.idle(now - chat.lastSeen)].compactMap { $0 }
            if chat.helpersWorking > 0 { parts.append("\(chat.helpersWorking) helper\(chat.helpersWorking == 1 ? "" : "s")") }
            if let b = chat.rules.budgetUsd { parts.append("\(Fmt.money(chat.costUsd)) of \(Fmt.budget(b))") }
            return RowStatus(text: parts.joined(separator: ", "))
        }
    }

    func rowAction(_ chat: Chat) -> RowAction? {
        if chat.budgetReached, let b = chat.rules.budgetUsd {
            var next = b * 2
            while next <= chat.costUsd { next *= 2 }  // one press must be enough to continue
            return .raiseBudget(next)
        }
        return chat.phase == .wrapping && chat.choice != .noCredits ? .keepGoing : nil
    }

    /// "No credits" only means something once credits are allowed (or when the chat already has it).
    func choices(for chat: Chat) -> [ChatChoice] {
        creditsAllowed || chat.choice == .noCredits ? ChatChoice.allCases : [.wrapUp, .keepGoing]
    }

    func explain(_ choice: ChatChoice) -> String {
        switch choice {
        case .wrapUp:
            return "Finishes the current step and saves its work at \(Fmt.percent(wrapUpFiveHour)) of the 5-hour limit"
                + " or \(Fmt.percent(wrapUpSevenDay)) of the weekly one."
        case .keepGoing:
            return creditsAllowed ? "Skips the wrap-up. Can continue into paid credits."
                : "Skips the wrap-up and works until 100%. It may stop mid-task."
        case .noCredits:
            return "Wraps up, then stops at 98%, even when paid credits are on."
        }
    }

    func costNote(_ chat: Chat) -> String {
        "About \(Fmt.money(chat.costUsd)) so far at API prices"
            + (chat.helpersCostUsd >= 0.01 ? ", plus \(Fmt.money(chat.helpersCostUsd)) in helpers the budget doesn’t count" : "")
            + ". This isn’t your bill."
    }

    // MARK: menu bar

    func menuBar(connected: Bool) -> (symbol: String, title: String) {
        let peak = LimitWindow.allCases.compactMap { reading(for: $0)?.usedPct }.max().map(Fmt.percent) ?? ""
        switch situation(connected: connected) {
        case .disconnected: return ("exclamationmark.triangle", "Off")
        case .strictStop: return ("hand.raised.fill", "")
        case .stopped: return ("hand.raised.fill", resumeAt.map { Fmt.clock($0, now: now) } ?? "")
        case .onCredits: return ("creditcard", "Credits")
        case .unreadable: return ("exclamationmark.triangle", "")
        case .paused: return ("pause.circle", peak)
        case .nearLimit: return ("gauge.with.dots.needle.67percent", peak)
        case .room: return ("gauge.with.dots.needle.33percent", peak)
        }
    }

    // MARK: notifications

    /// What changed between two polls that is worth interrupting for. Ids let the caller send each once.
    static func notes(from old: GuardStatus, to new: GuardStatus) -> [Note] {
        var notes: [Note] = []
        func count(_ n: Int, _ one: String, _ many: String) -> String { n == 1 ? "1 chat \(one)" : "\(n) chats \(many)" }
        // Sources disagree on reset times by seconds, so ids use the nearest ten minutes.
        func stamp(_ t: Double?) -> Int { Int(((t ?? 0) / 600).rounded()) }

        let was = old.situation(connected: true), now = new.situation(connected: true)
        if now == .stopped && was != .stopped {
            let wrapped = new.sessions.filter { $0.phase == .wrapped }.count
            let cut = new.sessions.filter { $0.phase == .stopped }.count
            let body = [new.headline(connected: true, notifies: false).detail,
                        wrapped > 0 ? count(wrapped, "wrapped up first.", "wrapped up first.") : nil,
                        cut > 0 ? count(cut, "was cut off mid-task.", "were cut off mid-task.") : nil]
            notes.append(Note(id: "stop-\(stamp(new.resumeAt))",
                              title: new.resumeAt.map { "Claude stopped until \(Fmt.clock($0, now: new.now))" }
                                ?? "Claude stopped before paid credits",
                              body: body.compactMap { $0 }.joined(separator: " ")))
        }
        if was == .stopped && now != .stopped, let resume = old.resumeAt, new.now >= resume {
            let ready = new.sessions.filter { $0.phase == .wrapped || $0.phase == .stopped }.count
            notes.append(Note(id: "reset-\(stamp(resume))", title: "Claude can continue",
                              body: "Your limit has reset." + (ready > 0
                                ? " " + count(ready, "is ready to pick up.", "are ready to pick up.") : "")))
        }
        if old.wrappingChats.isEmpty && !new.wrappingChats.isEmpty, let w = new.nearLimit.first, let r = new.reading(for: w) {
            notes.append(Note(id: "wrap-\(w.rawValue)-\(stamp(r.resetsAt))",
                              title: "\(w.title) limit at \(Fmt.percent(r.usedPct))",
                              body: count(new.wrappingChats.count, "is", "are")
                                + " wrapping up. Open Usage Guard to keep one going."))
        }
        let before = Dictionary((old.sessions + old.settled).map { ($0.id, $0.blocked) }, uniquingKeysWith: { a, _ in a })
        for chat in new.sessions + new.settled where chat.blocked && before[chat.id] != true {
            notes.append(Note(id: "chat-\(chat.id)-\(chat.rules.budgetUsd ?? 0)", title: chat.displayName,
                              body: new.rowStatus(chat).text + "."))
        }
        return notes
    }
}

enum Fmt {
    /// "$0.07", "$3.42", "$12.80"
    static func money(_ usd: Double) -> String { String(format: "$%.2f", usd) }

    /// "$5" for whole amounts, "$7.50" otherwise.
    static func budget(_ usd: Double) -> String {
        usd == usd.rounded() ? String(format: "$%.0f", usd) : money(usd)
    }

    /// Rounds down, so 99.6% never reads as a used-up limit.
    static func percent(_ value: Double) -> String { "\(Int(value))%" }

    /// Preset menu values, plus the current one when it isn't a preset.
    static func choices<T: Comparable>(_ presets: [T], current: T) -> [T] {
        presets.contains(current) ? presets : (presets + [current]).sorted()
    }

    /// "1 hour", "12 hours", "1 day", "90 minutes"
    static func duration(_ seconds: Int) -> String {
        func unit(_ n: Int, _ name: String) -> String { "\(n) \(name)\(n == 1 ? "" : "s")" }
        if seconds == 0 { return "Never" }
        if seconds % 86400 == 0 { return unit(seconds / 86400, "day") }
        if seconds % 3600 == 0 { return unit(seconds / 3600, "hour") }
        return unit(max(1, seconds / 60), "minute")
    }

    /// "just now", "idle 8m", "idle 2h", "idle 3d"
    static func idle(_ seconds: Double) -> String {
        let s = Int(seconds)
        if s < 60 { return "just now" }
        if s < 3600 { return "idle \(s / 60)m" }
        return s < 86400 ? "idle \(s / 3600)h" : "idle \(s / 86400)d"
    }

    /// "05:10" within the next or last 20 hours, "Tue 05:10" further away.
    static func clock(_ ts: Double, now: Double) -> String {
        format(ts, abs(ts - now) < 20 * 3600 ? "HH:mm" : "EEE HH:mm")
    }

    /// Short enough for the limit rows: "05:10" or "Tue".
    static func reset(_ ts: Double, now: Double) -> String {
        format(ts, abs(ts - now) < 20 * 3600 ? "HH:mm" : "EEE")
    }

    private static func format(_ ts: Double, _ pattern: String) -> String {
        let f = DateFormatter()
        f.dateFormat = pattern
        return f.string(from: Date(timeIntervalSince1970: ts))
    }
}
