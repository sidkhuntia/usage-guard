import Foundation

/// Mirrors `usage_guard.py --status` (version 2). Pure data + formatting, no UI.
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

    enum CodingKeys: String, CodingKey {
        case version, now, threshold, paused, source, windows, blocking, reasons, heartbeat
        case pausedUntil = "paused_until"
        case dataTs = "data_ts"
        case usingOverage = "using_overage"
        case wouldBlock = "would_block"
        case resumeAt = "resume_at"
        case lastBlock = "last_block"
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
