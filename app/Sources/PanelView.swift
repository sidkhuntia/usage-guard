import SwiftUI

/// Menu bar panel: pinned header and footer, a body that scrolls once it would outgrow the screen.
struct PanelView: View {
    @ObservedObject var model: AppModel
    /// Tallest the scrolling body may grow; the screen sets it in the app, `--render` overrides it.
    var maxBodyHeight: CGFloat

    @State private var bodyHeight: CGFloat = 0
    @State private var pending: RiskyChange?

    /// `pending` only preselects a confirmation, for screenshots.
    init(model: AppModel, maxBodyHeight: CGFloat = PanelView.screenBodyHeight, pending: RiskyChange? = nil) {
        self.model = model
        self.maxBodyHeight = maxBodyHeight
        _pending = State(initialValue: pending)
    }

    /// A change that lowers protection and needs an explicit confirmation first.
    enum RiskyChange { case allowCredits, disableStrict }

    static let panelWidth: CGFloat = 360

    static var screenBodyHeight: CGFloat {
        let screen = NSScreen.main?.visibleFrame.height ?? 800
        return max(280, min(720, screen - 170))  // leaves room for the menu bar, header and footer
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header.padding(.horizontal, 14).padding(.vertical, 10)
            Divider()
            scrollingBody
            Divider()
            bottomBar.padding(.horizontal, 14).padding(.vertical, 8)
        }
        .frame(width: Self.panelWidth)
    }

    private var scrollingBody: some View {
        ScrollView(.vertical) {
            content
                .padding(14)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(GeometryReader { Color.clear.preference(key: BodyHeightKey.self, value: $0.size.height) })
        }
        .scrollBounceBehavior(.basedOnSize)
        .onPreferenceChange(BodyHeightKey.self) { bodyHeight = $0 }
        .frame(height: bodyHeight > 0 ? min(bodyHeight, maxBodyHeight) : min(420, maxBodyHeight))
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let error = model.error { banner(error, color: .red, symbol: "exclamationmark.triangle.fill") }
            if let s = model.status {
                stateBanner(s)
                if let g = s.dataGuidance { dataCard(g) }
                limits(s)
                Divider()
                protection(s)
                Divider()
                earlyStops(s)
                if !s.sessions.isEmpty {
                    Divider()
                    chatsSection(s)
                }
                Divider()
                footer(s)
            } else if model.error == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
    }

    // MARK: header / footer

    private var header: some View {
        HStack(spacing: 8) {
            Image(systemName: "shield.lefthalf.filled").foregroundStyle(.tint).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 0) {
                Text("Usage Guard").font(.headline)
                if let s = model.status {
                    Text(s.contextLabel).font(.callout).foregroundStyle(.secondary)
                }
            }
            Spacer()
            if let s = model.status { StatePill(status: s) }
        }
        .accessibilityElement(children: .combine)
    }

    private var bottomBar: some View {
        HStack {
            Toggle("Open at login", isOn: Binding(get: { model.loginEnabled }, set: { model.setLogin($0) }))
                .toggleStyle(.checkbox).font(.callout)
            Spacer()
            Menu {
                if Integration.bundled {
                    Button("Connect or repair Claude Code…") { Integration.prompt(); model.refresh() }
                    Button("Disconnect Claude Code…") { Integration.prompt(remove: true) }
                    Divider()
                }
                Button("Check for Updates…") { Updates.shared.check() }
                Button("Open Log") { model.openLog() }
            } label: { Image(systemName: "gearshape") }
            .fixedSize().accessibilityLabel("Settings")
            Button("Quit") { NSApp.terminate(nil) }
        }
        .controlSize(.small)
    }

    // MARK: banners

    @ViewBuilder
    private func stateBanner(_ s: GuardStatus) -> some View {
        switch s.state {
        case .blocking:
            if s.dataIssue == nil || !s.strict || s.reasons.count > 1 {
                banner(s.blockingMessage, color: .red, symbol: "hand.raised.fill")
            }
        case .pausedIndefinitely:
            banner(s.pauseMessage, color: s.creditsAllowed || s.legacyContract ? .orange : .secondary,
                   symbol: "exclamationmark.triangle.fill")
        case .paused:
            banner(s.pauseMessage, color: s.wouldBlock || s.creditsAllowed ? .orange : .secondary,
                   symbol: "pause.circle.fill")
        default:
            EmptyView()
        }
        let missing = ["UserPromptSubmit", "PreToolUse", "PostToolBatch"].filter { !model.hookEvents.contains($0) }
        if !missing.isEmpty {
            banner("Hooks missing in settings.json: \(missing.joined(separator: ", ")). Open Settings to connect Claude Code.",
                   color: .red, symbol: "wrench.and.screwdriver.fill")
        }
        if s.legacyContract {
            banner("This guard is older than the app. Both windows share one stop level, and credit and strict "
                   + "controls are unavailable until you run scripts/install.sh.",
                   color: .secondary, symbol: "info.circle.fill")
        }
    }

    private func dataCard(_ g: GuardStatus.DataGuidance) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(g.headline, systemImage: "questionmark.circle.fill")
                .font(.callout.weight(.semibold)).foregroundStyle(.orange)
            ForEach(Array(g.steps.enumerated()), id: \.offset) { _, step in
                Text(step).font(.callout).foregroundStyle(.primary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .combine)
    }

    // MARK: limits

    private func limits(_ s: GuardStatus) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(LimitWindow.allCases) { w in
                WindowRow(title: w.title, limit: w, reading: s.reading(for: w), threshold: s.threshold(for: w),
                          now: s.now) { model.setThreshold(w, $0) }
            }
            ForEach(s.windows.filter { r in !LimitWindow.allCases.contains { $0.rawValue == r.name } }) { r in
                WindowRow(title: r.label, limit: nil, reading: r, threshold: s.threshold(forName: r.name), now: s.now) { _ in }
            }
        }
    }

    // MARK: protection

    private func protection(_ s: GuardStatus) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Protection").font(.callout.weight(.semibold))
            protectionRow(
                title: "Block paid credits",
                detail: s.legacyContract ? "Needs a newer guard."
                    : s.creditsAllowed ? "Allowed: Claude can keep going on paid credits."
                    : "Stops Claude when a window is used up.",
                warn: s.creditsAllowed && !s.legacyContract,
                isOn: !s.creditsAllowed, enabled: !s.legacyContract
            ) { block in
                if block { model.setCreditsAllowed(false); pending = nil } else { pending = .allowCredits }
            }
            protectionRow(
                title: "Strict mode",
                detail: s.legacyContract ? "Needs a newer guard."
                    : s.strict ? "Stops Claude if usage can’t be verified."
                    : "Off: Claude runs on even without usage data.",
                warn: !s.strict && !s.legacyContract,
                isOn: s.strict, enabled: !s.legacyContract
            ) { on in
                if on { model.setStrict(true); pending = nil } else { pending = .disableStrict }
            }
            if let p = pending, !s.legacyContract { confirmCard(p) }
            if let on = s.usageApi {
                protectionRow(
                    title: "Check usage with Anthropic",
                    detail: !on ? "Off: only the terminal status line and T3 Code report usage."
                        : s.usageApiError.map { "Last check failed: \($0)." }
                        ?? "Uses your Claude Code sign-in when local usage is stale.",
                    warn: on && s.usageApiError != nil,
                    isOn: on, enabled: true
                ) { model.setUsageApi($0) }
            }
            HStack(alignment: .firstTextBaseline) {
                Text("Paid credits spent").font(.callout)
                Spacer()
                Text(s.paidUsd.map(Fmt.money) ?? "Unknown")
                    .font(.callout.monospacedDigit().weight(.semibold))
            }
            .accessibilityElement(children: .combine)
            .help("What you were actually charged. The guard can't see your bill unless the provider reports it.")
            if s.paidUsd == nil {
                Text("Chat estimates include subscription usage. Claude doesn’t report the amount billed here.")
                    .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func protectionRow(title: String, detail: String, warn: Bool, isOn: Bool, enabled: Bool,
                               set: @escaping (Bool) -> Void) -> some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.callout.weight(.medium))
                Text(detail).font(.callout).foregroundStyle(warn ? Color.orange : Color.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            if enabled {  // an older guard can't report or change these, so show no switch at all
                Toggle(title, isOn: Binding(get: { isOn }, set: set))
                    .labelsHidden().toggleStyle(.switch).controlSize(.small)
            }
        }
        .accessibilityElement(children: .contain)
    }

    private func confirmCard(_ p: RiskyChange) -> some View {
        let (title, body, action): (String, String, String) = {
            switch p {
            case .allowCredits:
                return ("Allow paid credits?",
                        "Once a window is used up Claude can keep going on paid usage credits, and you may be charged. "
                        + "Pause and Off never change this.",
                        "Allow credits")
            case .disableStrict:
                return ("Turn off strict mode?",
                        "If usage data is missing, stale or unreadable (first use, a log problem, a guard error) Claude keeps "
                        + "running unchecked and could spend credits before the guard notices.",
                        "Turn off strict")
            }
        }()
        return VStack(alignment: .leading, spacing: 8) {
            Label(title, systemImage: "exclamationmark.triangle.fill")
                .font(.callout.weight(.semibold)).foregroundStyle(.red)
            Text(body).font(.callout).fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("Keep protection") { pending = nil }.keyboardShortcut(.defaultAction)
                Button(action, role: .destructive) {
                    switch p {
                    case .allowCredits: model.setCreditsAllowed(true)
                    case .disableStrict: model.setStrict(false)
                    }
                    pending = nil
                }
            }
            .controlSize(.small)
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.red.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .contain)
    }

    // MARK: early stops

    private func earlyStops(_ s: GuardStatus) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("Early stops").font(.callout.weight(.semibold))
                Spacer()
                if s.paused {
                    Button { model.resume() } label: { Label("Resume", systemImage: "play.fill") }
                        .buttonStyle(.borderedProminent).controlSize(.small)
                } else {
                    Menu {
                        Button("30 minutes") { model.pause(seconds: 1800) }
                        Button("1 hour") { model.pause(seconds: 3600) }
                        Button("3 hours") { model.pause(seconds: 10800) }
                        Divider()
                        Button("Until the window resets") { model.pauseUntilReset() }
                    } label: { Label("Pause", systemImage: "pause.fill") }
                        .fixedSize().controlSize(.small)
                        .accessibilityLabel("Pause early stops")
                }
                Button { model.refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .controlSize(.small).help("Refresh now").accessibilityLabel("Refresh now")
            }
            Text("Pause, Off and Exempt skip the percentage limits. Credit and strict settings still apply.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: chats

    private func chatsSection(_ s: GuardStatus) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Chats").font(.callout.weight(.semibold))
                Spacer()
                let idle = s.idleChats.count
                if idle > 0 {
                    Button("Settle idle (\(idle))") { model.settleIdle() }
                        .buttonStyle(.borderless).controlSize(.small)
                        .help("Hide chats idle for over an hour. A chat comes back when it gets a new message.")
                }
            }
            Text("Est. API prices, one chat each. Settled chats return on their next message.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 8) {
                ForEach(s.sessions) { chat in
                    ChatRow(chat: chat, now: s.now, model: model)
                    if chat.id != s.sessions.last?.id { Divider() }
                }
            }
        }
    }

    // MARK: footer info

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

    // MARK: pieces

    private func banner(_ text: String, color: Color, symbol: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: symbol).foregroundStyle(color).accessibilityHidden(true)
            Text(text).font(.callout).fixedSize(horizontal: false, vertical: true)
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .combine)
    }

    private func infoLine(_ symbol: String, _ text: String) -> some View {
        Label(text, systemImage: symbol).font(.caption).foregroundStyle(.secondary)
    }
}

private struct BodyHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

struct StatePill: View {
    let status: GuardStatus

    var body: some View {
        let color: Color = {
            switch status.state {
            case .ok: return .green
            case .warning, .pausedIndefinitely: return .orange
            case .blocking: return .red
            case .paused, .noData: return .secondary
            }
        }()
        Text(status.stateTitle).font(.callout.weight(.semibold))
            .padding(.horizontal, 8).padding(.vertical, 2)
            .background(color.opacity(0.18), in: Capsule())
            .foregroundStyle(color)
            .accessibilityLabel("Status: \(status.stateTitle)")
    }
}

/// One plan window: reading, its own stop-level menu, and a bar with the stop level marked.
/// Always shown for the 5h and 7d windows so the stop level stays editable without a reading.
struct WindowRow: View {
    let title: String
    let limit: LimitWindow?   // nil for a window the app has no menu for
    let reading: GuardStatus.Window?
    let threshold: Double
    let now: Double
    let onSelect: (Int) -> Void

    private var live: GuardStatus.Window? { reading.flatMap { $0.expired ? nil : $0 } }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(title).font(.callout.weight(.medium))
                    Text(valueText).font(.callout.monospacedDigit().weight(.semibold)).foregroundStyle(color)
                }
                .accessibilityElement(children: .combine)
                Spacer(minLength: 4)
                if limit != nil { stopMenu }
            }
            if reading != nil {
                bar.accessibilityHidden(true)
                Text(caption).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var valueText: String {
        if let live { return "\(Int(live.usedPct.rounded()))%" }
        return reading == nil ? "No reading" : "Reset"
    }

    private var caption: String {
        if let live { return live.resetsAt.map { "Resets in \(Fmt.span($0 - now)) · \(Fmt.clock($0))" } ?? "" }
        return "Waiting for updated usage after reset."
    }

    private var stopMenu: some View {
        let current = Int(threshold.rounded())
        return Menu {
            Picker("Stop at", selection: Binding(get: { current }, set: onSelect)) {
                ForEach(Fmt.thresholdChoices(current: threshold), id: \.self) { Text("\($0)%").tag($0) }
            }
            .pickerStyle(.inline).labelsHidden()
            Divider()
            Menu("All percentages") {
                ForEach(0..<10, id: \.self) { group in
                    Menu("\(group * 10 + 1)–\(group * 10 + 10)%") {
                        ForEach(1...10, id: \.self) { offset in
                            let value = group * 10 + offset
                            Button("\(value)%") { onSelect(value) }
                        }
                    }
                }
            }
        } label: {
            Text("Stop at \(current)%").font(.callout.monospacedDigit())
        }
        .fixedSize()
        .help("Stop Claude when the \(title.lowercased()) reaches this level")
        .accessibilityLabel("\(title) stop level")
        .accessibilityValue("\(current) percent")
    }

    private var bar: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.secondary.opacity(0.18))
                Capsule().fill(color)
                    .frame(width: geo.size.width * min(live?.usedPct ?? 0, 100) / 100)
                Rectangle().fill(Color.primary.opacity(0.6))
                    .frame(width: 2, height: 12)
                    .offset(x: geo.size.width * threshold / 100 - 1)
            }
        }
        .frame(height: 8)
    }

    private var color: Color {
        guard let live else { return .secondary }
        if live.usedPct >= threshold { return .red }
        if live.usedPct >= threshold - GuardStatus.warningMargin { return .orange }
        return .green
    }
}

struct ChatRow: View {
    let chat: GuardStatus.Chat
    let now: Double
    @ObservedObject var model: AppModel
    @State private var customBudget = ""
    @State private var askingCustom = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                if chat.blocked {
                    Image(systemName: "hand.raised.fill").foregroundStyle(.red).accessibilityLabel("Stopped")
                }
                Text(chat.displayName).font(.callout.weight(.medium)).lineLimit(1).truncationMode(.tail)
                Spacer(minLength: 6)
                Text("Est. " + Fmt.money(chat.costUsd)).font(.callout.monospacedDigit().weight(.semibold))
                    .help("Estimated API-price cost from token counts. Not what you paid; actual charges are unknown.")
                    .accessibilityLabel("Estimated API cost \(Fmt.money(chat.costUsd))")
            }
            HStack(alignment: .firstTextBaseline) {
                Text(detail).font(.callout).foregroundStyle(chat.blocked ? Color.red : Color.secondary)
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 6)
                Button("Settle") { model.settle(chat) }
                    .buttonStyle(.borderless).controlSize(.small).font(.callout)
                    .help("Hide this chat until it gets a new message. Its rules and cost are kept.")
                    .accessibilityLabel("Settle \(chat.displayName)")
            }
            HStack(spacing: 8) {
                chip("No credits", on: chat.rules.noCredits) { model.setNoCredits(chat, !chat.rules.noCredits) }
                    .help("Stop this chat at 98% of either window, even when early stops are paused or off")
                chip("Exempt", on: chat.rules.exempt) { model.setExempt(chat, !chat.rules.exempt) }
                    .help("This chat skips the early stops; its own rules and credit protection still apply")
                Spacer(minLength: 4)
                budgetMenu
            }
        }
        .accessibilityElement(children: .contain)
    }

    private var detail: String {
        if chat.blocked, let why = chat.blockReason { return why }
        return chat.lastSeen.map { "Active \(Fmt.ago($0, now: now))" } ?? "Not seen yet"
    }

    private func chip(_ text: String, on: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(text).font(.callout.weight(on ? .semibold : .regular))
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(on ? Color.accentColor : Color.secondary.opacity(0.15),
                            in: RoundedRectangle(cornerRadius: 6))
                .foregroundStyle(on ? Color.white : Color.primary)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private var budgetMenu: some View {
        Menu {
            ForEach(Fmt.budgetChoices, id: \.self) { usd in
                Button(Fmt.budget(usd)) { model.setBudget(chat, usd: usd) }
            }
            Button("Custom…") { askingCustom = true }
            Divider()
            Button("Off") { model.setBudget(chat, usd: nil) }
        } label: {
            Text(chat.rules.budgetUsd.map { "Est. budget " + Fmt.budget($0) } ?? "Est. budget off").font(.callout)
        }
        .fixedSize()
        .help("Optional limit on estimated API-price cost. Not your bill; actual charges are unknown.")
        .accessibilityLabel("Estimated API budget for this chat")
        .accessibilityValue(chat.rules.budgetUsd.map { Fmt.money($0) } ?? "off")
        .alert("Estimated API budget for this chat (USD)", isPresented: $askingCustom) {
            TextField("e.g. 7.50", text: $customBudget)
            Button("Set") {
                if let v = Double(customBudget.trimmingCharacters(in: CharacterSet(charactersIn: "$ "))), v > 0 {
                    model.setBudget(chat, usd: v)
                }
                customBudget = ""
            }
            Button("Cancel", role: .cancel) { customBudget = "" }
        } message: {
            Text("This limits the estimated API price of the chat's tokens. It isn't what you pay.")
        }
    }
}
