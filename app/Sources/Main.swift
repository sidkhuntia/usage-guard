import AppKit
import SwiftUI

struct UsageGuardApp: App {
    @StateObject private var model = AppModel()

    var body: some Scene {
        MenuBarExtra {
            PanelView(model: model)
                .onAppear { model.refresh() }
        } label: {
            MenuBarLabel(model: model)
        }
        .menuBarExtraStyle(.window)
    }
}

struct MenuBarLabel: View {
    @ObservedObject var model: AppModel

    var body: some View {
        if let status = model.status {
            let item = status.menuBar(connected: model.connected)
            HStack(spacing: 3) {
                Image(systemName: item.symbol)
                if !item.title.isEmpty { Text(item.title).monospacedDigit() }
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Usage Guard, " + status.headline(connected: model.connected, notifies: false).title
                                + (item.title.isEmpty ? "" : ", \(item.title)"))
        } else {
            Image(systemName: model.error == nil ? "gauge.with.dots.needle.0percent" : "exclamationmark.triangle")
        }
    }
}

@main
enum Entry {
    static func main() {
        let args = CommandLine.arguments
        // --render <out.png> [status.json] [--dark] [--disconnected] [--screen settings|settled]
        // [--expand SESSION] [--confirm-credits]: draw the panel to a PNG (tests/screenshots).
        if let i = args.firstIndex(of: "--render"), i + 1 < args.count {
            MainActor.assumeIsolated { render(to: args[i + 1], options: Array(args[(i + 2)...])) }
            return
        }
        UsageGuardApp.main()
    }

    /// Hosts the real panel in an off-screen window so menus, switches and the scroll view draw as they do live.
    @MainActor
    static func render(to out: String, options: [String]) {
        func value(_ flag: String) -> String? {
            options.firstIndex(of: flag).flatMap { $0 + 1 < options.count ? options[$0 + 1] : nil }
        }
        let dark = options.contains("--dark")
        let status: GuardStatus
        do {
            if let fixture = options.first, !fixture.hasPrefix("--") {
                status = try GuardStatus.decode(Data(contentsOf: URL(fileURLWithPath: fixture)))
            } else {
                status = try GuardClient().run(["--status"])
            }
        } catch {
            FileHandle.standardError.write(Data("Cannot render: \(error.localizedDescription)\n".utf8))
            exit(1)
        }
        let model = AppModel(preview: status, connected: !options.contains("--disconnected"))
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let screen: PanelView.Screen = ["settings": .settings, "settled": .settled][value("--screen") ?? ""] ?? .main
        let panel = PanelView(model: model, screen: screen, expanded: value("--expand"),
                              confirmCredits: options.contains("--confirm-credits"))
        let host = NSHostingView(rootView: panel.background(Color(nsColor: .windowBackgroundColor))
            .environment(\.controlActiveState, .key))  // off-screen windows are never key; draw controls as active
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: PanelView.width, height: 600),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        window.contentView = host
        // Layout runs in passes: the scroll body reports its height, then the panel resizes to fit.
        for _ in 0..<4 {
            host.layoutSubtreeIfNeeded()
            window.setContentSize(host.fittingSize)
            RunLoop.current.run(until: Date().addingTimeInterval(0.15))
        }
        host.layoutSubtreeIfNeeded()
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else {
            FileHandle.standardError.write("render failed\n".data(using: .utf8)!)
            exit(1)
        }
        host.cacheDisplay(in: host.bounds, to: rep)
        guard let png = rep.representation(using: .png, properties: [:]) else {
            FileHandle.standardError.write("render failed\n".data(using: .utf8)!)
            exit(1)
        }
        do { try png.write(to: URL(fileURLWithPath: out)) }
        catch {
            FileHandle.standardError.write(Data("Cannot write render: \(error)\n".utf8))
            exit(1)
        }
        print("wrote \(out) (\(Int(host.bounds.width))x\(Int(host.bounds.height)) pt)")
    }
}
