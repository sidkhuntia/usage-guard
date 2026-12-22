import SwiftUI

/// Menu bar panel: what's happening, the two limits, and the chats still in play.
struct PanelView: View {
    enum Screen { case main, settings, settled }
    static let width: CGFloat = 344

    @ObservedObject var model: AppModel
    @State private var screen: Screen
    @State private var expanded: String?
    @State private var confirmCredits: Bool

    /// The extra arguments only preselect a state, for screenshots.
    init(model: AppModel, screen: Screen = .main, expanded: String? = nil, confirmCredits: Bool = false) {
        self.model = model
        _screen = State(initialValue: screen)
        _expanded = State(initialValue: expanded)
        _confirmCredits = State(initialValue: confirmCredits)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let status = model.status {
                switch screen {
                case .main: MainScreen(model: model, status: status, screen: $screen, expanded: $expanded)
                case .settings: SettingsScreen(model: model, status: status, screen: $screen, confirmCredits: $confirmCredits)
                case .settled: SettledScreen(model: model, status: status, screen: $screen)
                }
            } else {
                loading
            }
        }
        .font(.system(size: 13))
        .frame(width: Self.width)
        .onExitCommand { screen = .main }
    }

    @ViewBuilder private var loading: some View {
        if let error = model.error {
            VStack(alignment: .leading, spacing: 10) {
                HeadlineView(headline: Headline(title: "Usage Guard can’t run", detail: error))
                HStack {
                    Button("Try again") { model.refresh() }
                    Button("Quit") { NSApp.terminate(nil) }
                }
            }
            .padding(16)
        } else {
            ProgressView().controlSize(.small).frame(maxWidth: .infinity).padding(28)
        }
    }
}

private struct HeadlineView: View {
    let headline: Headline
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(headline.title).font(.system(size: 17, weight: .semibold))
            Text(headline.detail).foregroundStyle(.secondary)
        }
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

// MARK: - Main

private struct MainScreen: View {
    @ObservedObject var model: AppModel
    let status: GuardStatus
    @Binding var screen: PanelView.Screen
    @Binding var expanded: String?

    private var situation: Situation { status.situation(connected: model.connected) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 11) {
                HeadlineView(headline: status.headline(connected: model.connected, notifies: model.notifies))
                    .help(situation == .unreadable ? [status.dataIssue, status.usageApiError].compactMap { $0 }.joined(separator: ". ") : "")
                situationButton
            }
            if let error = model.error {
                Label(error, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if situation != .disconnected { limits }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        if situation != .disconnected {
            Divider()
            chatList
        }
        Divider()
        footer
    }

    @ViewBuilder private var situationButton: some View {
        switch situation {
        case .disconnected:
            if Integration.bundled {
                Button("Connect Claude Code") { model.connect() }.buttonStyle(.borderedProminent)
            } else {
                Text("Run scripts/install.sh to connect.").foregroundStyle(.secondary)
            }
        case .strictStop: Button("Turn off strict mode") { model.turnOffStrict() }
        case .unreadable: Button("Check again") { model.refresh() }
        default: EmptyView()
        }
    }

    private var limits: some View {
        VStack(spacing: 9) {
            ForEach(LimitWindow.allCases) { window in
                LimitRow(window: window, reading: status.reading(for: window), wrapUp: status.wrapUpLevel(for: window),
                         stale: situation == .unreadable, now: status.now)
            }
        }
    }

    @ViewBuilder private var chatList: some View {
        if model.chats.isEmpty {
            Text("No active chats. A chat appears here when you message Claude.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16).padding(.vertical, 20)
        } else {
            // Four and a half rows, so a longer list visibly continues.
            FittedScroll(maxHeight: expanded == nil ? 240 : 360) {
                VStack(spacing: 0) {
                    ForEach(model.chats) { chat in
                        ChatRow(chat: chat, status: status, model: model, expanded: $expanded)
                    }
                }
                .padding(.vertical, 6)
            }
        }
    }

    private var footer: some View {
        HStack(spacing: 4) {
            if let chat = model.justSettled {
                Text("Settled. Returns if you message it.").padding(.leading, 6)
                Spacer(minLength: 4)
                Button("Undo") { model.unsettle(chat) }.fontWeight(.semibold)
            } else {
                if situation != .disconnected && !status.settled.isEmpty {
                    Button("\(status.settled.count) settled") { screen = .settled }
                }
                Spacer(minLength: 4)
                pauseControl
            }
            Button { screen = .settings } label: { Image(systemName: "gearshape").frame(width: 18) }
                .help("Settings").accessibilityLabel("Settings")
        }
        .buttonStyle(QuietButton())
        .padding(.horizontal, 10).padding(.vertical, 7)
    }

    @ViewBuilder private var pauseControl: some View {
        if status.paused {
            Button("Resume") { model.resume() }.fontWeight(.semibold)
        } else if situation != .disconnected && situation != .strictStop && !status.protectionBlocking {
            Menu("Pause") {
                Button("Pause wrap-up for 1 hour") { model.pause(seconds: 3600) }
                Button("Pause until the 5-hour reset") { model.pauseUntilReset() }
            }
            .menuStyle(.button).menuIndicator(.hidden).fixedSize()
        }
    }
}

/// "5-hour ▇▇▇▇░░░░▨ 23% until 05:10". The hatched end is where Claude wraps up.
private struct LimitRow: View {
    let window: LimitWindow
    let reading: GuardStatus.Window?
    let wrapUp: Double
    let stale: Bool
    let now: Double

    private var color: Color {
        guard let reading, !stale else { return .secondary.opacity(0.5) }
        return reading.usedPct >= 100 ? .red : reading.usedPct >= wrapUp ? .orange : .primary.opacity(0.82)
    }

    var body: some View {
        HStack(spacing: 10) {
            Text(window.title).frame(width: 48, alignment: .leading)
            bar
            HStack(spacing: 4) {
                Text(reading.map { Fmt.percent($0.usedPct) } ?? "–").fontWeight(.semibold)
                if let resets = reading?.resetsAt {
                    Text("until \(Fmt.reset(resets, now: now))").foregroundStyle(.secondary)
                }
            }
            .monospacedDigit().lineLimit(1)
            .frame(minWidth: 98, alignment: .trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(window.title) limit")
        .accessibilityValue(reading.map { "\(Fmt.percent($0.usedPct)) used\(stale ? ", old reading" : ""), wraps up at \(Fmt.percent(wrapUp))" }
                            ?? "no reading")
    }

    private var bar: some View {
        Canvas { context, size in
            context.fill(Path(CGRect(origin: .zero, size: size)), with: .color(.primary.opacity(0.12)))
            let zone = CGRect(x: size.width * wrapUp / 100, y: 0, width: size.width * (1 - wrapUp / 100), height: size.height)
            context.drawLayer { layer in
                layer.clip(to: Path(zone))
                var lines = Path()
                for x in stride(from: zone.minX - size.height, to: zone.maxX + size.height, by: 4) {
                    lines.move(to: CGPoint(x: x, y: size.height))
                    lines.addLine(to: CGPoint(x: x + size.height * 0.6, y: 0))
                }
                layer.stroke(lines, with: .color(.primary.opacity(0.4)), lineWidth: 1.2)
            }
            let used = min(reading?.usedPct ?? 0, 100) / 100
            context.fill(Path(CGRect(x: 0, y: 0, width: size.width * used, height: size.height)), with: .color(color))
        }
        .frame(height: 8)
        .clipShape(Capsule())
        .help("The marked end is where Claude is asked to wrap up")
    }
}

// MARK: - Chats

private struct ChatRow: View {
    let chat: GuardStatus.Chat
    let status: GuardStatus
    @ObservedObject var model: AppModel
    @Binding var expanded: String?
    @State private var settling = false
    @State private var hovering = false
    @State private var customBudget: String?
    @FocusState private var budgetFocused: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var isExpanded: Bool { expanded == chat.id }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 0) {
                tick
                name
                if let action = status.rowAction(chat) { button(for: action).padding(.leading, 6) }
            }
            .padding(.leading, 6).padding(.trailing, 16)
            .frame(minHeight: 52)
            if isExpanded { details.padding(.leading, 46).padding(.trailing, 16).padding(.bottom, 12) }
        }
        .opacity(settling ? 0.45 : 1)
        .accessibilityElement(children: .contain)
    }

    private var tick: some View {
        Button(action: settle) {
            Image(systemName: settling ? "checkmark.circle.fill" : hovering ? "checkmark.circle" : "circle")
                .font(.system(size: 17)).foregroundStyle(settling || hovering ? .primary : .secondary)
                .frame(width: 34, height: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .help("Settle this chat. It comes back when you message it.")
        .accessibilityLabel("Settle \(chat.displayName)")
    }

    private func settle() {
        guard !settling else { return }
        guard !reduceMotion else { return model.settle(chat) }
        withAnimation(.easeOut(duration: 0.14)) { settling = true }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) {
            withAnimation(.easeInOut(duration: 0.2)) { model.settle(chat) }
        }
    }

    private var name: some View {
        let row = status.rowStatus(chat)
        return Button {
            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.16)) { expanded = isExpanded ? nil : chat.id }
        } label: {
            VStack(alignment: .leading, spacing: 1) {
                Text(chat.displayName).font(.system(size: 14, weight: .medium)).lineLimit(1)
                Text(row.text).lineLimit(1)
                    .foregroundStyle(row.tone == .critical ? .red : row.tone == .warning ? .orange : .secondary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(QuietButton())
        .help(chat.displayName)
        .accessibilityHint(isExpanded ? "Hides this chat’s options" : "Shows this chat’s options")
    }

    @ViewBuilder private func button(for action: RowAction) -> some View {
        switch action {
        case .keepGoing: Button("Keep going") { model.setChoice(chat, .keepGoing) }.fixedSize()
        case .raiseBudget(let usd): Button("Raise to \(Fmt.budget(usd))") { model.setBudget(chat, usd: usd) }.fixedSize()
        }
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 8) {
            Picker("Near a limit", selection: Binding(get: { chat.choice }, set: { model.setChoice(chat, $0) })) {
                ForEach(status.choices(for: chat)) { Text($0.title).tag($0) }
            }
            .pickerStyle(.segmented).labelsHidden()
            Text(status.explain(chat.choice)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            HStack {
                Text("Budget")
                Spacer()
                if let text = customBudget { customField(text) } else { budgetPicker }
            }
            .frame(minHeight: 26)
            Text(status.costNote(chat)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    private static let none = 0.0, custom = -1.0

    private var budgetPicker: some View {
        let current = chat.rules.budgetUsd ?? Self.none
        return Picker("Budget", selection: Binding(get: { current }, set: { value in
            if value == Self.custom { customBudget = ""; budgetFocused = true }
            else { model.setBudget(chat, usd: value == Self.none ? nil : value) }
        })) {
            ForEach(Fmt.choices([Self.none, 5, 10, 20, 50], current: current), id: \.self) {
                Text($0 == Self.none ? "None" : Fmt.budget($0)).tag($0)
            }
            Divider()
            Text("Other…").tag(Self.custom)
        }
        .labelsHidden().fixedSize()
    }

    private func customField(_ text: String) -> some View {
        let amount = Double(text.trimmingCharacters(in: CharacterSet(charactersIn: "$ "))).flatMap { $0 > 0 && $0 < 1e6 ? $0 : nil }
        return HStack(spacing: 6) {
            TextField("$", text: Binding(get: { text }, set: { customBudget = $0 }))
                .frame(width: 64).focused($budgetFocused).textFieldStyle(.roundedBorder)
                .accessibilityLabel("Budget in dollars")
                .onSubmit { if let amount { model.setBudget(chat, usd: amount); customBudget = nil } }
            Button("Set") { model.setBudget(chat, usd: amount); customBudget = nil }.disabled(amount == nil)
            Button("Cancel") { customBudget = nil }
        }
    }
}

// MARK: - Settled

private struct SettledScreen: View {
    @ObservedObject var model: AppModel
    let status: GuardStatus
    @Binding var screen: PanelView.Screen

    var body: some View {
        BackHeader(title: "Settled chats", screen: $screen)
        Divider()
        if status.settled.isEmpty {
            Text("Nothing settled in the last week.").foregroundStyle(.secondary)
                .padding(.horizontal, 16).padding(.vertical, 20)
        } else {
            FittedScroll(maxHeight: 292) {
                VStack(spacing: 0) {
                    ForEach(status.settled) { chat in
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 1) {
                                Text(chat.displayName).font(.system(size: 14, weight: .medium)).lineLimit(1)
                                Text([chat.folder, Fmt.idle(status.now - chat.lastSeen)].compactMap { $0 }.joined(separator: ", "))
                                    .foregroundStyle(.secondary).lineLimit(1)
                            }
                            .help(chat.displayName)
                            Spacer(minLength: 4)
                            Button("Bring back") { model.unsettle(chat) }.fixedSize()
                                .accessibilityLabel("Bring back \(chat.displayName)")
                        }
                        .padding(.horizontal, 16).frame(minHeight: 52)
                    }
                }
                .padding(.vertical, 6)
            }
        }
        Divider()
        Text("A chat returns by itself when you message it. Limits still apply to it.")
            .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 16).padding(.vertical, 11)
    }
}

// MARK: - Settings

private struct SettingsScreen: View {
    @ObservedObject var model: AppModel
    let status: GuardStatus
    @Binding var screen: PanelView.Screen
    @Binding var confirmCredits: Bool

    var body: some View {
        BackHeader(title: "Settings", screen: $screen)
        Divider()
        VStack(alignment: .leading, spacing: 18) {
            section("Near a limit") {
                ForEach(LimitWindow.allCases) { window in
                    let level = Int(status.wrapUpLevel(for: window))
                    row("Wrap up at, \(window.inSentence)") {
                        menu("Wrap up at, \(window.inSentence)", Fmt.choices([80, 85, 90, 95], current: level), level,
                             { "\($0)%" }) { model.setWrapUp(window, $0) }
                    }
                }
                row("Use paid credits after 100%", status.creditsAllowed ? "On. You can be charged." : "Off. Claude stops at 100%.") {
                    toggle("Use paid credits after 100%", status.creditsAllowed) {
                        if $0 { confirmCredits = true } else { confirmCredits = false; model.setCreditsAllowed(false) }
                    }
                }
                if confirmCredits && !status.creditsAllowed {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Claude can spend money once a limit is used up. You can still turn credits off for single chats.")
                            .fixedSize(horizontal: false, vertical: true)
                        HStack {
                            Button("Keep off") { confirmCredits = false }.keyboardShortcut(.defaultAction)
                            Button("Allow paid credits") { confirmCredits = false; model.setCreditsAllowed(true) }
                        }
                    }
                }
            }
            section("Chats") {
                row("Settle idle chats after") {
                    menu("Settle idle chats after", settleChoices, Int(status.settleAfter), Fmt.duration) { model.setSettleAfter($0) }
                }
            }
            section("App") {
                row("Open at login") { toggle("Open at login", model.loginEnabled) { model.setLogin($0) } }
                row("Check usage with Anthropic", status.usageApi ? (status.usageApiError.map { "Last check failed: \($0)." }
                        ?? "Uses your Claude Code sign-in.") : "Off. Readings may go missing.") {
                    toggle("Check usage with Anthropic", status.usageApi) { model.setUsageApi($0) }
                }
                row("Claude Code", model.needsRepair ? "Needs an update" : model.connected ? "Connected" : "Not connected") {
                    if Integration.bundled {
                        if !model.connected || model.needsRepair { Button(model.needsRepair ? "Update" : "Connect") { model.connect() } }
                        if model.connected { Button("Disconnect") { model.disconnect() } }
                    }
                }
            }
        }
        .padding(16)
        Divider()
        HStack(spacing: 4) {
            Button("Check for updates") { Updates.shared.check() }
            Button("Open log") { model.openLog() }
            Spacer()
            Button("Quit") { NSApp.terminate(nil) }
        }
        .buttonStyle(QuietButton())
        .padding(.horizontal, 10).padding(.vertical, 7)
    }

    /// Presets in order of length, with Never last.
    private var settleChoices: [Int] {
        Fmt.choices([3600, 12 * 3600, 86400], current: max(Int(status.settleAfter), 0)).filter { $0 > 0 } + [0]
    }

    private func section<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Text(title).fontWeight(.semibold).accessibilityAddTraits(.isHeader)
            content()
        }
    }

    private func row<Control: View>(_ title: String, _ detail: String? = nil, @ViewBuilder _ control: () -> Control) -> some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                if let detail { Text(detail).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
            }
            Spacer(minLength: 8)
            control()
        }
        .frame(minHeight: 24)
    }

    private func toggle(_ label: String, _ isOn: Bool, set: @escaping (Bool) -> Void) -> some View {
        Toggle(label, isOn: Binding(get: { isOn }, set: set)).labelsHidden().toggleStyle(.switch).controlSize(.small)
    }

    private func menu(_ label: String, _ values: [Int], _ current: Int, _ text: @escaping (Int) -> String,
                      set: @escaping (Int) -> Void) -> some View {
        Picker(label, selection: Binding(get: { current }, set: set)) {
            ForEach(values, id: \.self) { Text(text($0)).tag($0) }
        }
        .labelsHidden().fixedSize()
    }
}

// MARK: - Pieces

private struct BackHeader: View {
    let title: String
    @Binding var screen: PanelView.Screen
    var body: some View {
        HStack(spacing: 4) {
            Button { screen = .main } label: { Image(systemName: "chevron.left").fontWeight(.semibold).frame(width: 14) }
                .buttonStyle(QuietButton()).accessibilityLabel("Back")
            Text(title).fontWeight(.semibold).accessibilityAddTraits(.isHeader)
        }
        .padding(.horizontal, 10).padding(.vertical, 7)
    }
}

/// Text or icon button that only shows a background under the pointer.
private struct QuietButton: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { Label(configuration: configuration) }

    private struct Label: View {
        let configuration: Configuration
        @State private var hovering = false
        var body: some View {
            configuration.label
                .padding(.horizontal, 6).padding(.vertical, 5)
                .background(Color.primary.opacity(configuration.isPressed ? 0.14 : hovering ? 0.07 : 0),
                            in: RoundedRectangle(cornerRadius: 6))
                .contentShape(Rectangle())
                .onHover { hovering = $0 }
        }
    }
}

/// Scrolls only once its content is taller than `maxHeight`; otherwise it is exactly as tall as the content.
private struct FittedScroll<Content: View>: View {
    let maxHeight: CGFloat
    @ViewBuilder let content: Content
    @State private var height: CGFloat = 0

    var body: some View {
        ScrollView(.vertical) {
            content.background(GeometryReader { Color.clear.preference(key: HeightKey.self, value: $0.size.height) })
        }
        .scrollBounceBehavior(.basedOnSize)
        .scrollIndicators(.never)  // a permanent scroller would push the rows out of line
        .onPreferenceChange(HeightKey.self) { height = $0 }
        .frame(height: height > 0 ? min(height, maxHeight) : maxHeight)
    }
}

private struct HeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}
