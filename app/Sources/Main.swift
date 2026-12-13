import AppKit
import SwiftUI

struct UsageGuardApp: App {
    @StateObject private var model = AppModel()

    var body: some Scene {
        MenuBarExtra {
            PanelView(model: model)
                .onAppear { model.refresh() }
        } label: {
            MenuBarLabel(status: model.status, hasError: model.error != nil)
        }
        .menuBarExtraStyle(.window)
    }
}

struct MenuBarLabel: View {
    let status: GuardStatus?
    let hasError: Bool

    var body: some View {
        if hasError && status == nil {
            Image(systemName: "exclamationmark.shield")
        } else if let s = status {
            HStack(spacing: 3) {
                Image(systemName: s.menuBarSymbol)
                Text(s.menuBarTitle).monospacedDigit()
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(s.accessibilitySummary)
        } else {
            Image(systemName: "shield")
        }
    }
}

@main
enum Entry {
    static func main() {
        let args = CommandLine.arguments
        // --render <out.png> [status.json] [--dark] [--max-height N] [--confirm credits|strict]: draw the panel to a PNG (tests/screenshots).
        if let i = args.firstIndex(of: "--render"), i + 1 < args.count {
            let rest = Array(args[(i + 2)...])
            let fixture = rest.first.flatMap { $0.hasPrefix("--") ? nil : $0 }
            let maxHeight = rest.firstIndex(of: "--max-height").flatMap { j in
                j + 1 < rest.count ? Double(rest[j + 1]) : nil
            }
            let confirm = rest.firstIndex(of: "--confirm").flatMap { j in j + 1 < rest.count ? rest[j + 1] : nil }
            MainActor.assumeIsolated {
                render(to: args[i + 1], fixture: fixture, dark: rest.contains("--dark"), maxHeight: maxHeight,
                       confirm: confirm == "credits" ? .allowCredits : confirm == "strict" ? .disableStrict : nil)
            }
            return
        }
        UsageGuardApp.main()
    }

    /// Hosts the real panel in an off-screen window so menus, switches and the scroll view draw as they do live.
    @MainActor
    static func render(to out: String, fixture: String?, dark: Bool, maxHeight: Double?,
                       confirm: PanelView.RiskyChange?) {
        let model: AppModel
        if let fixture {
            guard let data = FileManager.default.contents(atPath: fixture),
                  let s = try? GuardStatus.decode(data) else {
                FileHandle.standardError.write(Data("Invalid render fixture: \(fixture)\n".utf8))
                exit(1)
            }
            model = AppModel(preview: s)
        } else if let live = try? GuardClient().status() {
            model = AppModel(preview: live)  // live data, rendered synchronously
        } else {
            model = AppModel()
        }
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let panel = PanelView(model: model, maxBodyHeight: maxHeight.map { CGFloat($0) } ?? PanelView.screenBodyHeight,
                              pending: confirm)
        let host = NSHostingView(rootView: panel.background(Color(nsColor: .windowBackgroundColor))
            .environment(\.controlActiveState, .key))  // off-screen windows are never key; draw controls as active
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: PanelView.panelWidth, height: 600),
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
