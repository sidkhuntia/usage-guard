import Foundation

/// Mirrors `usage_guard.py --status` (version 3). Pure data + formatting, no UI.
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

    let version: Int
    let now: Double
    let threshold: Double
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
        threshold = try c.decode(Double.self, forKey: .threshold)
        paused = try c.decode(Bool.self, forKey: .paused)
        pausedUntil = try c.decodeIfPresent(Double.self, forKey: .pausedUntil)
        source = try c.decodeIfPresent(String.self, forKey: .source)
        dataTs = try c.decodeIfPresent(Double.self, forKey: .dataTs)
        windows = try c.decode([Window].self, forKey: .windows)
        usingOverage = try c.decode(Bool.self, forKey: .usingOverage)
        wouldBlock = try c.decode(Bool.self, forKey: .wouldBlock)
        blocking = try c.decode(Bool.self, forKey: .blocking)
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

    /// Below this many points under the threshold the UI turns amber.
    static let warningMargin = 15.0

    var state: GuardState {
        if blocking { return .blocking }
        if paused { return pausedUntil == nil ? .pausedIndefinitely : .paused }
        guard let peak = peakPct else { return .noData }
        return peak >= threshold - Self.warningMargin ? .warning : .ok
    }

    var sourceLabel: String {
        switch source {
        case "t3": return "T3 Code"
        case "statusline": return "Claude Code terminal"
        default: return "no data yet"
        }
    }

    /// Text shown next to the menu bar icon.
    var menuBarTitle: String {
        switch state {
        case .paused, .pausedIndefinitely: return "Paused"
        case .noData: return "–"
        default: return peakPct.map { "\(Int($0.rounded()))%" } ?? "–"
        }
    }

    /// Chats stopped by their own rules right now.
    var blockedChats: [Chat] { sessions.filter(\.blocked) }

    /// Body text for the notification about the latest block, naming the chat for chat blocks.
    var blockNotificationBody: String {
        let resume = resumeAt.map { ". Resumes in \(Fmt.span($0 - now))." } ?? "."
        if let b = lastBlock, b.scope == "chat" {
            let chat = sessions.first { $0.sessionId == b.sessionId }
            let name = chat?.displayName ?? b.title ?? "A chat"
            return "\(name): \(chat?.blockReason ?? "chat rule reached")."
        }
        return (reasons.first ?? "Plan usage reached the threshold") + resume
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
