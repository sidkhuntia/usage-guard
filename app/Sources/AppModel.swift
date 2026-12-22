import AppKit
import Foundation
import UserNotifications

@MainActor
final class AppModel: ObservableObject {
    @Published private(set) var status: GuardStatus?
    @Published private(set) var error: String?
    @Published private(set) var hookEvents: [String] = []
    @Published private(set) var notifies = false
    /// The chat settled last, while Undo is offered.
    @Published private(set) var justSettled: GuardStatus.Chat?
    @Published var loginEnabled = LoginItem.isEnabled
    /// Settled here but not yet confirmed by the guard, so a slow refresh can't flash the row back.
    @Published private var leaving: Set<String> = []

    let client: GuardClient
    private var timer: Timer?
    private var sentNotes: Set<String> = []
    private var undoExpiry: Task<Void, Never>?

    init(client: GuardClient = GuardClient(), preview: GuardStatus? = nil, connected: Bool = true) {
        self.client = client
        if let preview {
            status = preview
            hookEvents = connected ? GuardClient.allHooks : []
            notifies = true
            return
        }
        hookEvents = client.installedHookEvents()
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
        DispatchQueue.main.async {
            Updates.shared.start()
            if Integration.bundled && (try? Integration.configure("status")) != true { self.connect() }
            self.requestNotifications()
        }
    }

    var connected: Bool { GuardClient.protectingHooks.allSatisfy(hookEvents.contains) }
    var needsRepair: Bool { connected && hookEvents.count < GuardClient.allHooks.count }
    var chats: [GuardStatus.Chat] { (status?.orderedChats ?? []).filter { !leaving.contains($0.id) } }

    // MARK: actions

    func refresh() { apply { try $0.run(["--status"]) } }
    func pause(seconds: Int) { run(["--pause", String(seconds)]) }
    func pauseUntilReset() { run(["--pause", "reset"]) }
    func resume() { run(["--resume"]) }
    func setWrapUp(_ window: LimitWindow, _ percent: Int) { run(GuardCommand.wrapUp(window, percent)) }
    /// Callers confirm the risk with the user before passing `true`.
    func setCreditsAllowed(_ allowed: Bool) { run(GuardCommand.credits(allowed: allowed)) }
    func turnOffStrict() { run(GuardCommand.strict(false)) }
    func setUsageApi(_ on: Bool) { run(GuardCommand.usageApi(on)) }
    func setSettleAfter(_ seconds: Int) { run(GuardCommand.settleAfter(seconds)) }
    func setBudget(_ chat: GuardStatus.Chat, usd: Double?) { run(GuardCommand.budget(chat.id, usd)) }
    func setChoice(_ chat: GuardStatus.Chat, _ choice: ChatChoice) {
        let calls = GuardCommand.choice(chat.id, choice)
        apply { client in
            _ = try client.run(calls[0])
            return try client.run(calls[1])
        }
    }

    /// Hides a chat until its next message. Its rules and estimated cost are kept.
    func settle(_ chat: GuardStatus.Chat) {
        leaving.insert(chat.id)
        justSettled = chat
        undoExpiry?.cancel()
        undoExpiry = Task { [weak self] in
            try? await Task.sleep(for: .seconds(6))
            if !Task.isCancelled { self?.justSettled = nil }
        }
        let args = GuardCommand.settle(chat.id)
        apply(then: { self.leaving.remove(chat.id) }) { try $0.run(args) }
    }

    func unsettle(_ chat: GuardStatus.Chat) {
        justSettled = nil
        run(GuardCommand.unsettle(chat.id))
    }

    func connect() { Integration.prompt(); refresh() }
    func disconnect() { Integration.prompt(remove: true); refresh() }

    func setLogin(_ enabled: Bool) {
        do {
            try LoginItem.setEnabled(enabled)
        } catch {
            self.error = "Open at login: \(error.localizedDescription)"
        }
        loginEnabled = LoginItem.isEnabled
    }

    func openLog() { NSWorkspace.shared.open(URL(fileURLWithPath: client.guardDir + "/guard.log")) }

    // Respect click order and prevent an earlier refresh from undoing a newer choice.
    private var pendingOperation: Task<Void, Never>?

    private func run(_ args: [String]) { apply { try $0.run(args) } }

    private func apply(then finish: (@MainActor () -> Void)? = nil,
                       _ op: @escaping @Sendable (GuardClient) throws -> GuardStatus) {
        let client = self.client
        let previous = pendingOperation
        pendingOperation = Task.detached {
            await previous?.value
            let events = client.installedHookEvents()
            let result = Result { try op(client) }
            await MainActor.run {
                let wasConnected = self.connected
                self.hookEvents = events
                switch result {
                case .success(let new):
                    if let old = self.status { self.send(GuardStatus.notes(from: old, to: new)) }
                    self.status = new
                    self.error = nil
                case .failure(let err):
                    self.error = err.localizedDescription
                }
                if wasConnected && !self.connected {
                    self.send([Note(id: "disconnected-\(Date().timeIntervalSince1970)", title: "Usage Guard isn’t connected",
                                    body: "Your limits aren’t being watched. Open Usage Guard to reconnect Claude Code.")])
                }
                finish?()
            }
        }
    }

    // MARK: notifications

    private func requestNotifications() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { granted, _ in
            Task { @MainActor in self.notifies = granted }
        }
    }

    private func send(_ notes: [Note]) {
        guard notifies else { return }
        for note in notes where sentNotes.insert(note.id).inserted {
            let content = UNMutableNotificationContent()
            content.title = note.title
            content.body = note.body
            content.sound = .default
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: note.id, content: content, trigger: nil))
        }
    }
}
