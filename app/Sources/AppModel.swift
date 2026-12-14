import AppKit
import Foundation
import UserNotifications

@MainActor
final class AppModel: ObservableObject {
    @Published private(set) var status: GuardStatus?
    @Published private(set) var error: String?
    @Published private(set) var hookEvents: [String] = []
    @Published var loginEnabled = LoginItem.isEnabled

    let client: GuardClient
    private var timer: Timer?
    private var lastNotifiedBlock: Double?
    private var notificationsReady = false

    init(client: GuardClient = GuardClient(), preview: GuardStatus? = nil) {
        self.client = client
        if let preview {
            status = preview
            hookEvents = ["UserPromptSubmit", "PreToolUse", "PostToolBatch"]
            return
        }
        lastNotifiedBlock = (try? client.status())?.lastBlock?.ts  // don't notify for blocks from before launch
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
        DispatchQueue.main.async {
            Updates.shared.start()
            if Integration.bundled && (try? Integration.configure("status")) != true {
                Integration.prompt()
                self.refresh()
            }
            self.requestNotifications()
        }
    }

    func refresh() { apply { try $0.status() } }
    func pause(seconds: Int) { apply { try $0.pause(seconds: seconds) } }
    func pauseUntilReset() { apply { try $0.pauseUntilReset() } }
    func resume() { apply { try $0.resume() } }
    func setThreshold(_ window: LimitWindow, _ value: Int) {
        let args = GuardCommand.threshold(window, value, legacy: status?.legacyContract ?? false)
        apply { try $0.run(args) }
    }
    /// Callers confirm the risk with the user before passing `true`.
    func setCreditsAllowed(_ allowed: Bool) {
        let args = GuardCommand.credits(allowed: allowed)
        apply { try $0.run(args) }
    }
    /// Callers confirm the risk with the user before passing `false`.
    func setStrict(_ on: Bool) {
        let args = GuardCommand.strict(on)
        apply { try $0.run(args) }
    }
    func setUsageApi(_ on: Bool) {
        let args = GuardCommand.usageApi(on)
        apply { try $0.run(args) }
    }
    /// Hides a chat until its next message. Its rules and estimated cost are kept.
    func settle(_ chat: GuardStatus.Chat) {
        let args = GuardCommand.settle(chat.sessionId)
        apply { try $0.run(args) }
    }
    func settleIdle() { apply { try $0.run(GuardCommand.settleIdle()) } }
    func setNoCredits(_ chat: GuardStatus.Chat, _ on: Bool) { setRule(chat, "no-credits", on ? "on" : "off") }
    func setExempt(_ chat: GuardStatus.Chat, _ on: Bool) { setRule(chat, "exempt", on ? "on" : "off") }
    func setBudget(_ chat: GuardStatus.Chat, usd: Double?) {
        setRule(chat, "budget", usd.map { String(format: "%g", $0) } ?? "off")
    }
    private func setRule(_ chat: GuardStatus.Chat, _ rule: String, _ value: String) {
        let sid = chat.sessionId
        apply { try $0.setChatRule(sid, rule, value) }
    }

    func setLogin(_ enabled: Bool) {
        do {
            try LoginItem.setEnabled(enabled)
        } catch {
            self.error = "Open at login: \(error.localizedDescription)"
        }
        loginEnabled = LoginItem.isEnabled
    }

    func openLog() {
        NSWorkspace.shared.open(URL(fileURLWithPath: client.guardDir + "/guard.log"))
    }

    func openFolder() {
        NSWorkspace.shared.open(URL(fileURLWithPath: client.guardDir))
    }

    // Respect click order and prevent an earlier refresh from undoing a newer choice.
    private var pendingOperation: Task<Void, Never>?

    private func apply(_ op: @escaping @Sendable (GuardClient) throws -> GuardStatus) {
        let client = self.client
        let previous = pendingOperation
        pendingOperation = Task.detached {
            await previous?.value
            let events = client.installedHookEvents()
            let result = Result { try op(client) }
            await MainActor.run {
                self.hookEvents = events
                switch result {
                case .success(let new):
                    self.status = new
                    self.error = nil
                    self.notifyIfNewBlock(new)
                case .failure(let err):
                    self.error = err.localizedDescription
                }
            }
        }
    }

    // MARK: notifications

    private func requestNotifications() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { granted, _ in
            Task { @MainActor in self.notificationsReady = granted }
        }
    }

    private func notifyIfNewBlock(_ s: GuardStatus) {
        guard let block = s.lastBlock, block.ts != lastNotifiedBlock else { return }
        lastNotifiedBlock = block.ts
        guard notificationsReady else { return }
        let content = UNMutableNotificationContent()
        content.title = s.blockNotificationTitle
        content.body = s.blockNotificationBody
        content.sound = .default
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: "block-\(block.ts)", content: content, trigger: nil))
    }
}
