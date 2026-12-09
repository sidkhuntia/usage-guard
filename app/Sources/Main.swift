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
        } else {
            Image(systemName: "shield")
        }
    }
}

@main
enum Entry {
    static func main() {
        let args = CommandLine.arguments
        // --render <out.png> [status.json]: draw the panel to a PNG (used by tests/screenshots).
        if let i = args.firstIndex(of: "--render"), i + 1 < args.count {
            MainActor.assumeIsolated { render(to: args[i + 1], fixture: i + 2 < args.count ? args[i + 2] : nil) }
            return
        }
        UsageGuardApp.main()
    }

    @MainActor
    static func render(to out: String, fixture: String?) {
        let model: AppModel
        if let fixture, let data = FileManager.default.contents(atPath: fixture),
           let s = try? GuardStatus.decode(data) {
            model = AppModel(preview: s)
        } else if let live = try? GuardClient().status() {
            model = AppModel(preview: live)  // live data, rendered synchronously
        } else {
            model = AppModel()
        }
        _ = NSApplication.shared
        let view = PanelView(model: model).background(Color(nsColor: .windowBackgroundColor))
        let renderer = ImageRenderer(content: view)
        renderer.scale = 2
        guard let image = renderer.nsImage, let tiff = image.tiffRepresentation,
              let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else {
            FileHandle.standardError.write("render failed\n".data(using: .utf8)!)
            exit(1)
        }
        try? png.write(to: URL(fileURLWithPath: out))
        print("wrote \(out)")
    }
}
