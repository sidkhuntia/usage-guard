import Foundation

/// The two plan windows the guard watches. Each has its own stop level.
enum LimitWindow: String, CaseIterable, Identifiable {
    case fiveHour = "five_hour", sevenDay = "seven_day"
    var id: String { rawValue }
    var title: String { self == .fiveHour ? "5-hour window" : "7-day window" }
    var shortTitle: String { self == .fiveHour ? "5-hour" : "7-day" }
}

/// CLI argument lists for the guard script, kept pure so tests can check them.
enum GuardCommand {
    /// `legacy` guards only know one shared `--threshold`.
    static func threshold(_ window: LimitWindow, _ value: Int, legacy: Bool) -> [String] {
        if legacy { return ["--threshold", String(value)] }
        return [window == .fiveHour ? "--five-hour" : "--seven-day", String(value)]
    }
    static func credits(allowed: Bool) -> [String] { ["--credits", allowed ? "allow" : "block"] }
    static func strict(_ on: Bool) -> [String] { ["--strict", on ? "on" : "off"] }
    static func usageApi(_ on: Bool) -> [String] { ["--usage-api", on ? "on" : "off"] }
    static func settle(_ sessionId: String) -> [String] { ["--session", sessionId, "--settle"] }
    static func settleIdle(seconds: Int = GuardStatus.settleIdleSeconds) -> [String] { ["--settle-idle", String(seconds)] }
}

/// Mirrors `usage_guard.py --status`. Pure data + formatting, no UI.
/// Older guards omit the protection fields; `legacyContract` marks those payloads.
/// (Re-encoding a legacy status writes the defaults, so it then reads as a current one.)
struct GuardStatus: Codable, Equatable {
    struct Window: Codable, Equatable, Identifiable {
        let name: String
        let label: String
        let usedPct: Double
        let resetsAt: Double?
        let expired: Bool
        var id: String { name }

        enum CodingKeys: String, CodingKey {
            case name, label, expired
            case usedPct = "used_pct"
            case resetsAt = "resets_at"
        }
    }

    struct Heartbeat: Codable, Equatable {
        let ts: Double
        let event: String?
        let decision: String?
        let sessionId: String?
        let scope: String?   // "chat" or "global" for a block
        let title: String?   // chat title for a chat block

        enum CodingKeys: String, CodingKey {
            case ts, event, decision, scope, title
            case sessionId = "session_id"
        }
    }

    /// One chat (Claude Code session) the guard has seen, with its own rules.
    struct Chat: Codable, Equatable, Identifiable {
        struct Rules: Codable, Equatable {
            var noCredits: Bool
            var budgetUsd: Double?
            var exempt: Bool

            enum CodingKeys: String, CodingKey {
                case exempt
                case noCredits = "no_credits"
                case budgetUsd = "budget_usd"
            }
        }

        let sessionId: String
        let title: String?
        let firstPrompt: String?
        let cwd: String?
        let costUsd: Double
        let rules: Rules
        let lastSeen: Double?
        let blocked: Bool
        let blockReason: String?
        var id: String { sessionId }

        enum CodingKeys: String, CodingKey {
            case title, cwd, rules, blocked
            case sessionId = "session_id"
            case firstPrompt = "first_prompt"
            case costUsd = "cost_usd"
            case lastSeen = "last_seen"
            case blockReason = "block_reason"
        }

        /// Title, else the first prompt, else the project folder, else a short id.
        var displayName: String {
            if let t = title, !t.isEmpty { return t }
            if let p = firstPrompt, !p.isEmpty { return p }
            if let c = cwd, !c.isEmpty { return (c as NSString).lastPathComponent }
            return String(sessionId.prefix(8))
        }

        var hasRules: Bool { rules.noCredits || rules.exempt || rules.budgetUsd != nil }
    }

    struct DataGuidance: Equatable {
        let headline: String
        let steps: [String]
    }

    let version: Int
    let now: Double
    let threshold: Double          // legacy single stop level
    let fiveHourThreshold: Double
    let sevenDayThreshold: Double
    let creditsAllowed: Bool       // false = paid credits blocked (default)
    let strict: Bool               // true = stop when usage can't be verified (default)
    let usageApi: Bool?            // nil = older guard without the Anthropic usage check
    let usageApiError: String?     // why the last usage check failed, else nil
    let dataIssue: String?         // human text when usage can't be read, else nil
    let protectionBlocking: Bool   // the current stop comes from strict or credit protection
    let paidUsd: Double?           // null = the amount actually charged is unknown
    let provider: String
    let accountId: String
    let legacyContract: Bool
    let paused: Bool
    let pausedUntil: Double?
    let source: String?
    let dataTs: Double?
    let windows: [Window]
    let usingOverage: Bool
    let wouldBlock: Bool
    let blocking: Bool
    let reasons: [String]
    let resumeAt: Double?
    let heartbeat: Heartbeat?
    let lastBlock: Heartbeat?
    let sessions: [Chat]

    enum CodingKeys: String, CodingKey {
        case version, now, threshold, paused, source, windows, blocking, reasons, heartbeat, sessions
        case strict, provider
        case usageApi = "usage_api"
        case usageApiError = "usage_api_error"
        case fiveHourThreshold = "five_hour_threshold"
        case sevenDayThreshold = "seven_day_threshold"
        case creditsAllowed = "credits_allowed"
        case dataIssue = "data_issue"
        case protectionBlocking = "protection_blocking"
        case paidUsd = "paid_usd"
        case accountId = "account_id"
        case pausedUntil = "paused_until"
        case dataTs = "data_ts"
        case usingOverage = "using_overage"
        case wouldBlock = "would_block"
        case resumeAt = "resume_at"
        case lastBlock = "last_block"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = try c.decode(Int.self, forKey: .version)
        now = try c.decode(Double.self, forKey: .now)
        let legacyThreshold = try c.decodeIfPresent(Double.self, forKey: .threshold)
        let five = try c.decodeIfPresent(Double.self, forKey: .fiveHourThreshold)
        let seven = try c.decodeIfPresent(Double.self, forKey: .sevenDayThreshold)
        fiveHourThreshold = five ?? legacyThreshold ?? seven ?? 95
        sevenDayThreshold = seven ?? legacyThreshold ?? five ?? 95
        threshold = legacyThreshold ?? min(fiveHourThreshold, sevenDayThreshold)
        let credits = try c.decodeIfPresent(Bool.self, forKey: .creditsAllowed)
        let strictField = try c.decodeIfPresent(Bool.self, forKey: .strict)
        creditsAllowed = credits ?? false
        strict = strictField ?? true
        usageApi = try c.decodeIfPresent(Bool.self, forKey: .usageApi)
        usageApiError = try c.decodeIfPresent(String.self, forKey: .usageApiError)
        legacyContract = five == nil || seven == nil || credits == nil || strictField == nil
        dataIssue = try c.decodeIfPresent(String.self, forKey: .dataIssue)
        paidUsd = try c.decodeIfPresent(Double.self, forKey: .paidUsd)
        provider = try c.decodeIfPresent(String.self, forKey: .provider) ?? "claude"
        accountId = try c.decodeIfPresent(String.self, forKey: .accountId) ?? "default"
        paused = try c.decode(Bool.self, forKey: .paused)
        pausedUntil = try c.decodeIfPresent(Double.self, forKey: .pausedUntil)
        source = try c.decodeIfPresent(String.self, forKey: .source)
        dataTs = try c.decodeIfPresent(Double.self, forKey: .dataTs)
        windows = try c.decode([Window].self, forKey: .windows)
        usingOverage = try c.decode(Bool.self, forKey: .usingOverage)
        wouldBlock = try c.decode(Bool.self, forKey: .wouldBlock)
        blocking = try c.decode(Bool.self, forKey: .blocking)
        let pausedUntilValue = try c.decodeIfPresent(Double.self, forKey: .pausedUntil)
        // Legacy guards only stopped a timed pause for credits, so that is the protection stop.
        protectionBlocking = try c.decodeIfPresent(Bool.self, forKey: .protectionBlocking)
            ?? (blocking && paused && pausedUntilValue != nil)
        reasons = try c.decode([String].self, forKey: .reasons)
        resumeAt = try c.decodeIfPresent(Double.self, forKey: .resumeAt)
        heartbeat = try c.decodeIfPresent(Heartbeat.self, forKey: .heartbeat)
        lastBlock = try c.decodeIfPresent(Heartbeat.self, forKey: .lastBlock)
        sessions = try c.decodeIfPresent([Chat].self, forKey: .sessions) ?? []  // older guard: no chats
    }

    static func decode(_ data: Data) throws -> GuardStatus {
        try JSONDecoder().decode(GuardStatus.self, from: data)
    }
}

enum GuardState: Equatable {
    case noData, ok, warning, blocking, paused, pausedIndefinitely
}

extension GuardStatus {
    /// Highest live (non-expired) window usage, 0–100.
    var peakPct: Double? {
        windows.filter { !$0.expired }.map(\.usedPct).max()
    }

    /// Below this many points under a stop level the UI turns amber.
    static let warningMargin = 15.0

    /// Stop level for a window by its guard name. Unknown windows use the legacy level.
    func threshold(forName name: String) -> Double {
        switch name {
        case LimitWindow.fiveHour.rawValue: return fiveHourThreshold
        case LimitWindow.sevenDay.rawValue: return sevenDayThreshold
        default: return threshold
        }
    }

    func threshold(for window: LimitWindow) -> Double { threshold(forName: window.rawValue) }

    /// The reading for a window, if the guard has one (it may be expired).
    func reading(for window: LimitWindow) -> Window? { windows.first { $0.name == window.rawValue } }

    var hasLiveReading: Bool { windows.contains { !$0.expired } }

    var state: GuardState {
        if blocking { return .blocking }
        if paused { return pausedUntil == nil ? .pausedIndefinitely : .paused }
        guard hasLiveReading else { return .noData }
        let near = windows.contains { !$0.expired && $0.usedPct >= threshold(forName: $0.name) - Self.warningMargin }
        return near ? .warning : .ok
    }

    /// Early stops are the per-window stop levels. Pause, Off and Exempt lift only these.
    /// A stop with `protectionBlocking` comes from credit or strict protection and ignores them.
    var isProtectionStop: Bool { blocking && protectionBlocking }

    var stateTitle: String {
        switch state {
        case .ok: return "Armed"
        case .warning: return "Near limit"
        case .blocking: return protectionBlocking ? "Protection stop" : "Stopping Claude"
        case .paused: return "Early stops paused"
        case .pausedIndefinitely: return "Early stops off"
        case .noData: return "No data"
        }
    }

    var sourceLabel: String {
        switch source {
        case "t3": return "T3 Code"
        case "statusline": return "Claude Code terminal"
        case "usage_api": return "Anthropic usage check"
        default: return "no data yet"
        }
    }

    var providerLabel: String { provider.lowercased() == "claude" ? "Claude" : provider.capitalized }
    var accountLabel: String { accountId == "default" ? "Default account" : accountId }
    /// "Claude · Default account"
    var contextLabel: String { providerLabel + " · " + accountLabel }

    /// Text shown next to the menu bar icon.
    var menuBarTitle: String {
        switch state {
        case .paused, .pausedIndefinitely: return "Paused"
        case .noData: return "–"
        default: return peakPct.map { "\(Int($0.rounded()))%" } ?? "–"
        }
    }

    /// Spoken summary for the menu bar item.
    var accessibilitySummary: String {
        let usage = LimitWindow.allCases.compactMap { w -> String? in
            guard let r = reading(for: w), !r.expired else { return nil }
            return "\(w.shortTitle) \(Int(r.usedPct.rounded())) percent"
        }
        return "Usage Guard, " + stateTitle.lowercased() + (usage.isEmpty ? "" : ", " + usage.joined(separator: ", "))
    }

    /// Chats stopped by their own rules right now.
    var blockedChats: [Chat] { sessions.filter(\.blocked) }

    /// Idle time after which "Settle idle" hides a chat. Matches the guard's default.
    static let settleIdleSeconds = 3600

    /// Chats "Settle idle" would hide: idle for an hour and not stopped by their own rules.
    var idleChats: [Chat] {
        sessions.filter { !$0.blocked && ($0.lastSeen.map { now - $0 >= Double(Self.settleIdleSeconds) } ?? false) }
    }

    /// What the guard still enforces while early stops are paused or off.
    var protectionSummary: String {
        if legacyContract {
            return pausedUntil == nil ? "Claude can run into paid credits." : "Still stops Claude before paid credits are used."
        }
        switch (creditsAllowed, strict) {
        case (false, true): return "Credit and strict protection still apply."
        case (false, false): return "Credit protection still applies; strict mode is off."
        case (true, true): return "Paid credits are allowed, so Claude can spend them. Strict mode still applies."
        case (true, false): return "Paid credits are allowed and strict mode is off, so nothing stops Claude from spending them."
        }
    }

    var pauseMessage: String {
        let head = pausedUntil.map { "Early stops paused until \(Fmt.clock($0))." } ?? "Early stops are off."
        return head + " " + protectionSummary
    }

    /// "Resumes in 2h14m (14:20)." only when the resume time is still ahead.
    private var resumeSentence: String? {
        guard let r = resumeAt, r > now else { return nil }
        return "Resumes in \(Fmt.span(r - now)) (\(Fmt.clock(r)))."
    }

    /// Banner text while Claude is stopped.
    var blockingMessage: String {
        if protectionBlocking {
            let why = reasons.first ?? dataIssue ?? "credit or strict protection"
            let tail = [resumeSentence, "Pause and Off don't lift this."].compactMap { $0 }.joined(separator: " ")
            return "Protection stopped Claude: \(why). \(tail)"
        }
        let over = windows.filter { !$0.expired && $0.usedPct >= threshold(forName: $0.name) }
            .map { "\($0.label) window at \(Int($0.usedPct.rounded()))%" }
        let why = over.isEmpty ? (reasons.first ?? "usage limit reached") : over.joined(separator: " and ")
        return "Claude is stopped: \(why)." + (resumeSentence.map { " " + $0 } ?? "")
    }

    /// Why there is no usable reading and how to get one; nil when readings are fine.
    var dataGuidance: DataGuidance? {
        guard dataIssue != nil || !hasLiveReading else { return nil }
        let firstUse = source == nil && dataTs == nil
        let raw = dataIssue ?? (windows.isEmpty ? "No usage reading yet" : "Waiting for a new reading")
        let headline = raw.prefix(1).uppercased() + raw.dropFirst()
        var steps: [String] = []
        if firstUse {
            steps.append("First use: Claude may need one response to report usage.")
        } else if !windows.isEmpty && !hasLiveReading {
            steps.append("The last window has reset, so the old reading no longer counts.")
        }
        if let e = usageApiError, usageApi == true {
            steps.append("Anthropic usage check failed: \(e).")
        }
        if strict && !legacyContract {
            steps.append("Check your allowance. Type !guard refresh in the chat for a one-prompt update with possible charges. Strict mode stays on.")
        } else {
            steps.append("Check your allowance before sending a short prompt in T3 Code or Claude Code.")
        }
        if !strict {
            steps.append("Strict mode is off. Missing usage may go unchecked. Turn it back on after the prompt.")
        }
        steps.append("Stop levels are saved while you wait.")
        return DataGuidance(headline: headline, steps: steps)
    }

    /// Title for the notification about the latest block.
    var blockNotificationTitle: String {
        if lastBlock?.scope == "chat" { return "Usage Guard stopped a chat" }
        return protectionBlocking && blocking ? "Usage Guard protection stopped Claude" : "Usage Guard stopped Claude"
    }

    /// Body text for the notification about the latest block, naming the chat for chat blocks.
    var blockNotificationBody: String {
        if let b = lastBlock, b.scope == "chat" {
            let chat = sessions.first { $0.sessionId == b.sessionId }
            let name = chat?.displayName ?? b.title ?? "A chat"
            return "\(name): \(chat?.blockReason ?? "chat rule reached")."
        }
        guard blocking else { return "Claude was stopped earlier and can run again." }
        let reason = reasons.first ?? (protectionBlocking ? "Credit or strict protection" : "Plan usage reached the stop level")
        let resume = resumeSentence.map { " " + $0 } ?? ""
        let lock = protectionBlocking ? " Pause and Off don't lift this." : ""
        return reason + "." + resume + lock
    }

    var menuBarSymbol: String {
        switch state {
        case .ok: return "gauge.with.dots.needle.33percent"
        case .warning: return "gauge.with.dots.needle.67percent"
        case .blocking: return "hand.raised.fill"
        case .paused, .pausedIndefinitely: return "pause.circle"
        case .noData: return "gauge.with.dots.needle.0percent"
        }
    }
}

enum Fmt {
    /// "$0.07", "$3.42", "$12.80"
    static func money(_ usd: Double) -> String { String(format: "$%.2f", usd) }

    /// "$5" for whole amounts, "$7.50" otherwise.
    static func budget(_ usd: Double) -> String {
        usd == usd.rounded() ? String(format: "$%.0f", usd) : money(usd)
    }

    /// "95%"
    static func percent(_ value: Double) -> String { "\(Int(value.rounded()))%" }

    /// Stop-level menu choices, plus the current value when it isn't one of them.
    static func thresholdChoices(current: Double) -> [Int] {
        let base = [80, 85, 90, 95, 98]
        let cur = Int(current.rounded())
        return base.contains(cur) ? base : (base + [cur]).sorted()
    }

    /// Budget menu choices, in dollars.
    static let budgetChoices: [Double] = [1, 2, 5, 10, 20]

    /// "now", "45m", "2h14m", "3d4h"
    static func span(_ seconds: Double) -> String {
        let s = Int(seconds)
        if s <= 0 { return "now" }
        let d = s / 86400, h = s % 86400 / 3600, m = s % 3600 / 60
        if d > 0 { return "\(d)d\(h)h" }
        if h > 0 { return String(format: "%dh%02dm", h, m) }
        return "\(max(m, 1))m"
    }

    /// "just now", "3m ago", "2h05m ago"
    static func ago(_ ts: Double, now: Double) -> String {
        let s = now - ts
        return s < 60 ? "just now" : "\(span(s)) ago"
    }

    static func clock(_ ts: Double) -> String {
        let f = DateFormatter()
        f.dateFormat = Calendar.current.isDateInToday(Date(timeIntervalSince1970: ts)) ? "HH:mm" : "EEE HH:mm"
        return f.string(from: Date(timeIntervalSince1970: ts))
    }
}
