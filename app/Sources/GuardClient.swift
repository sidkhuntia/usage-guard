import Foundation

/// Talks to the installed guard script. All guard logic lives in Python;
/// the app only displays `--status` and calls the CLI verbs.
struct GuardClient: Sendable {
    var python = Integration.bundled ? Integration.runner.path : "/usr/bin/python3"
    var script = Integration.bundled ? Integration.resources.appendingPathComponent("usage-guard.py").path : NSHomeDirectory() + "/.claude/hooks/usage-guard.py"
    var settingsPath = NSHomeDirectory() + "/.claude/settings.json"
    var guardDir = NSHomeDirectory() + "/.claude/usage-guard"

    enum ClientError: LocalizedError {
        case notInstalled(String)
        case failed(String)
        var errorDescription: String? {
            switch self {
            case .notInstalled(let p): return "Guard script not found at \(p). Run scripts/install.sh."
            case .failed(let msg): return msg
            }
        }
    }

    func run(_ args: [String]) throws -> GuardStatus {
        guard FileManager.default.fileExists(atPath: script) else { throw ClientError.notInstalled(script) }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = [script] + args
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        try p.run()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        let errData = err.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0 else {
            throw ClientError.failed(String(decoding: errData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines))
        }
        return try GuardStatus.decode(data)
    }

    func status() throws -> GuardStatus { try run(["--status"]) }
    func pause(seconds: Int) throws -> GuardStatus { try run(["--pause", String(seconds)]) }
    func pauseUntilReset() throws -> GuardStatus { try run(["--pause", "reset"]) }
    func resume() throws -> GuardStatus { try run(["--resume"]) }

    /// rule: "no-credits" | "exempt" with value "on"/"off", or "budget" with a dollar amount / "off".
    func setChatRule(_ sessionId: String, _ rule: String, _ value: String) throws -> GuardStatus {
        try run(["--session", sessionId, "--set", rule, value])
    }

    /// Which of the three guard hooks are registered in ~/.claude/settings.json.
    func installedHookEvents() -> [String] {
        guard let data = FileManager.default.contents(atPath: settingsPath),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let hooks = json["hooks"] as? [String: Any] else { return [] }
        return ["UserPromptSubmit", "PreToolUse", "PostToolBatch"].filter { event in
            guard let entries = hooks[event],
                  let blob = try? JSONSerialization.data(withJSONObject: entries) else { return false }
            return String(decoding: blob, as: UTF8.self).contains("usage-guard.py")
        }
    }
}

/// Starts the app at login with a per-user LaunchAgent.
enum LoginItem {
    static let label = "com.local.usage-guard"
    static var plistPath: String { NSHomeDirectory() + "/Library/LaunchAgents/\(label).plist" }

    static var isEnabled: Bool { FileManager.default.fileExists(atPath: plistPath) }

    static func setEnabled(_ enabled: Bool) throws {
        if !enabled {
            try? FileManager.default.removeItem(atPath: plistPath)
            return
        }
        let exe = Bundle.main.executablePath ?? CommandLine.arguments[0]
        let plist: [String: Any] = [
            "Label": label,
            "ProgramArguments": [exe],
            "RunAtLoad": true,
            "ProcessType": "Interactive",
        ]
        let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
        try FileManager.default.createDirectory(atPath: (plistPath as NSString).deletingLastPathComponent,
                                                withIntermediateDirectories: true)
        try data.write(to: URL(fileURLWithPath: plistPath))
    }
}
