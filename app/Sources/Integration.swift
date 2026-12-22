import AppKit
#if canImport(Sparkle)
import Sparkle
#endif

enum Integration {
    static let resources = Bundle.main.resourceURL!
    static let runner = resources.appendingPathComponent("run-python")
    static let bundled = FileManager.default.isExecutableFile(atPath: runner.path)

    static func configure(_ action: String) throws -> Bool {
        let p = Process()
        p.executableURL = runner
        p.arguments = [resources.appendingPathComponent("setup.py").path, action]
        let errors = Pipe()
        p.standardError = errors
        try p.run()
        let data = errors.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        if action == "status" && p.terminationStatus == 1 { return false }
        guard p.terminationStatus == 0 else {
            throw GuardClient.ClientError.failed(String(decoding: data, as: UTF8.self))
        }
        return true
    }

    @MainActor static func prompt(remove: Bool = false) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        let path = Bundle.main.bundleURL.path
        if !remove && !["/Applications/Usage Guard.app", NSHomeDirectory() + "/Applications/Usage Guard.app"].contains(path) {
            alert.messageText = "Move Usage Guard to Applications"
            alert.informativeText = "Drag Usage Guard.app into Applications and reopen it there. Claude Code needs a stable path to the app."
            alert.runModal()
            return
        }
        alert.messageText = remove ? "Disconnect Claude Code?" : "Connect Claude Code"
        alert.informativeText = remove
            ? "This removes Usage Guard hooks and restores your previous status line. Your local history and limits stay on this Mac."
            : "Usage Guard reads local usage data and chat transcripts. It backs up Claude settings, adds four hooks and wraps your status line. Claude is asked to wrap up at 90% of the 5-hour limit or 95% of the weekly one, and stops before paid credits."
        alert.addButton(withTitle: remove ? "Disconnect" : "Connect")
        alert.addButton(withTitle: "Cancel").keyEquivalent = "\u{1b}"
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        do {
            _ = try configure(remove ? "uninstall" : "install")
            if remove { try LoginItem.setEnabled(false) }
            let done = NSAlert()
            done.messageText = remove ? "Claude Code disconnected" : "Claude Code connected"
            done.informativeText = remove ? "Restart Claude Code. You can now remove the app." : "Restart Claude Code, then open Usage Guard in the menu bar to see your limits."
            done.runModal()
            if remove { NSApp.terminate(nil) }
        } catch {
            NSAlert(error: error).runModal()
        }
    }
}

@MainActor
final class Updates {
    static let shared = Updates()
    #if canImport(Sparkle)
    private var controller: SPUStandardUpdaterController?
    #endif
    func start() {
        #if canImport(Sparkle)
        if Bundle.main.object(forInfoDictionaryKey: "SUPublicEDKey") != nil {
            controller = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: nil, userDriverDelegate: nil)
        }
        #endif
    }
    func check() {
        #if canImport(Sparkle)
        if let controller { controller.checkForUpdates(nil); return }
        #endif
        NSWorkspace.shared.open(URL(string: "https://github.com/sidkhuntia/usage-guard/releases")!)
    }
}
