cask "usage-guard" do
  version "0.3.0-alpha.1"
  sha256 "dcdf5c14478311327a51222354bc6aa4867b746f0c2d97cb070da7c4396a95b4"

  url "https://github.com/sidkhuntia/usage-guard/releases/download/v#{version}/Usage-Guard-macOS.zip"
  name "Usage Guard"
  desc "Menu bar controls for Claude Code subscription limits"
  homepage "https://github.com/sidkhuntia/usage-guard"

  depends_on macos: :sonoma

  app "Usage Guard.app"

  uninstall quit:   "com.local.usage-guard",
            script: {
              executable: "#{appdir}/Usage Guard.app/Contents/Resources/run-python",
              args:       ["#{appdir}/Usage Guard.app/Contents/Resources/setup.py", "uninstall"],
              sudo:       false,
            }

  caveats "Open Usage Guard once to connect Claude Code, then restart Claude Code."
end
