import SwiftUI

struct PanelView: View {
    @ObservedObject var model: AppModel
    static let thresholds = [80, 85, 90, 95, 98]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if let error = model.error { banner(error, color: .red, symbol: "exclamationmark.triangle.fill") }
            if let s = model.status {
                stateBanner(s)
                ForEach(s.windows) { WindowRow(window: $0, threshold: s.threshold, now: s.now) }
                if s.windows.isEmpty {
                    Text("No usage reading yet. Send one message in T3 Code or Claude Code.")
                        .font(.callout).foregroundStyle(.secondary)
                }
                Divider()
                controls(s)
                Divider()
                footer(s)
            } else if model.error == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
            Divider()
            bottomBar
        }
        .padding(14)
        .frame(width: 320)
    }

    // MARK: sections

    private var header: some View {
        HStack {
            Image(systemName: "shield.lefthalf.filled").foregroundStyle(.tint)
            Text("Usage Guard").font(.headline)
            Spacer()
            if let s = model.status { StatePill(state: s.state) }
        }
    }

    @ViewBuilder
    private func stateBanner(_ s: GuardStatus) -> some View {
        switch s.state {
        case .blocking:
            banner(blockingText(s), color: .red, symbol: "hand.raised.fill")
        case .pausedIndefinitely:
            banner("Guard is OFF with no end time. Claude can run into paid credits.",
                   color: .orange, symbol: "exclamationmark.triangle.fill")
        case .paused:
            banner("Paused until \(Fmt.clock(s.pausedUntil ?? s.now)). Still stops Claude before paid credits are used.",
                   color: s.wouldBlock ? .orange : .secondary, symbol: "pause.circle.fill")
        default:
            EmptyView()
        }
        let missing = ["UserPromptSubmit", "PreToolUse", "PostToolBatch"].filter { !model.hookEvents.contains($0) }
        if !missing.isEmpty {
            banner("Hooks missing in settings.json: \(missing.joined(separator: ", ")). Run scripts/install.sh.",
                   color: .red, symbol: "wrench.and.screwdriver.fill")
        }
    }

    private func controls(_ s: GuardStatus) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Text("Stop at").font(.callout).fixedSize()
                Spacer(minLength: 4)
                ForEach(thresholdChoices(s), id: \.self) { value in
                    let selected = value == Int(s.threshold.rounded())
                    Button { model.setThreshold(value) } label: {
                        Text("\(value)%").font(.caption.monospacedDigit().weight(selected ? .bold : .regular))
                            .padding(.horizontal, 7).padding(.vertical, 4)
                            .background(selected ? Color.accentColor : Color.secondary.opacity(0.15),
                                        in: RoundedRectangle(cornerRadius: 6))
                            .foregroundStyle(selected ? Color.white : Color.primary)
                    }
                    .buttonStyle(.plain)
                    .help("Stop Claude when a window reaches \(value)%")
                }
            }
            HStack {
                if s.paused {
                    Button { model.resume() } label: { Label("Resume guard", systemImage: "play.fill") }
                        .buttonStyle(.borderedProminent)
                } else {
                    Menu {
                        Button("30 minutes") { model.pause(seconds: 1800) }
                        Button("1 hour") { model.pause(seconds: 3600) }
                        Button("3 hours") { model.pause(seconds: 10800) }
                        Divider()
                        Button("Until the window resets") { model.pauseUntilReset() }
                    } label: { Label("Pause guard", systemImage: "pause.fill") }
                        .fixedSize()
                }
                Spacer()
                Button { model.refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .help("Refresh now")
            }
        }
    }

    private func footer(_ s: GuardStatus) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            infoLine("dot.radiowaves.left.and.right", "Data: \(s.sourceLabel)"
                     + (s.dataTs.map { " · \(Fmt.ago($0, now: s.now))" } ?? ""))
            if let hb = s.heartbeat {
                infoLine("bolt.heart", "Hook ran \(Fmt.ago(hb.ts, now: s.now)) · \(hb.event ?? "?") · \(hb.decision ?? "?")")
            } else {
                infoLine("bolt.heart", "Hook hasn't run yet")
            }
            if let b = s.lastBlock {
                infoLine("hand.raised", "Last stop: \(Fmt.clock(b.ts)) (\(Fmt.ago(b.ts, now: s.now)))")
            }
        }
    }

    private var bottomBar: some View {
        HStack {
            Toggle("Open at login", isOn: Binding(get: { model.loginEnabled }, set: { model.setLogin($0) }))
                .toggleStyle(.checkbox).font(.callout)
            Spacer()
            Button("Log") { model.openLog() }
            Button("Quit") { NSApp.terminate(nil) }
        }
        .controlSize(.small)
    }

    // MARK: pieces

    private func thresholdChoices(_ s: GuardStatus) -> [Int] {
        let current = Int(s.threshold.rounded())
        return Self.thresholds.contains(current) ? Self.thresholds : (Self.thresholds + [current]).sorted()
    }

    private func blockingText(_ s: GuardStatus) -> String {
        let over = s.windows.filter { !$0.expired && $0.usedPct >= s.threshold }
            .map { "\($0.label) window at \(Int($0.usedPct.rounded()))%" }
        let why = over.isEmpty ? (s.reasons.first ?? "usage limit reached") : over.joined(separator: " and ")
        let when = s.resumeAt.map { " Resumes in \(Fmt.span($0 - s.now)) (\(Fmt.clock($0)))." } ?? ""
        return "Claude is stopped: \(why).\(when)"
    }

    private func banner(_ text: String, color: Color, symbol: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: symbol).foregroundStyle(color)
            Text(text).font(.callout).fixedSize(horizontal: false, vertical: true)
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
    }

    private func infoLine(_ symbol: String, _ text: String) -> some View {
        Label(text, systemImage: symbol).font(.caption).foregroundStyle(.secondary)
    }
}

struct StatePill: View {
    let state: GuardState
    var body: some View {
        let (text, color): (String, Color) = {
            switch state {
            case .ok: return ("Armed", .green)
            case .warning: return ("Near limit", .orange)
            case .blocking: return ("Stopping Claude", .red)
            case .paused: return ("Paused", .secondary)
            case .pausedIndefinitely: return ("Off", .orange)
            case .noData: return ("No data", .secondary)
            }
        }()
        Text(text).font(.caption.weight(.semibold))
            .padding(.horizontal, 8).padding(.vertical, 3)
            .background(color.opacity(0.18), in: Capsule())
            .foregroundStyle(color)
    }
}

struct WindowRow: View {
    let window: GuardStatus.Window
    let threshold: Double
    let now: Double

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(window.label == "5h" ? "5-hour window" : window.label == "7d" ? "7-day window" : window.label)
                    .font(.callout.weight(.medium))
                Spacer()
                Text(window.expired ? "reset" : "\(Int(window.usedPct.rounded()))%")
                    .font(.callout.monospacedDigit().weight(.semibold))
                    .foregroundStyle(color)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.secondary.opacity(0.18))
                    Capsule().fill(color)
                        .frame(width: geo.size.width * min(window.expired ? 0 : window.usedPct, 100) / 100)
                    Rectangle().fill(Color.primary.opacity(0.6))
                        .frame(width: 2, height: 12)
                        .offset(x: geo.size.width * threshold / 100 - 1)
                }
            }
            .frame(height: 8)
            Text(window.expired ? "Window has reset; waiting for a new reading"
                 : (window.resetsAt.map { "Resets in \(Fmt.span($0 - now)) · \(Fmt.clock($0))" } ?? ""))
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private var color: Color {
        if window.expired { return .secondary }
        if window.usedPct >= threshold { return .red }
        if window.usedPct >= threshold - GuardStatus.warningMargin { return .orange }
        return .green
    }
}
