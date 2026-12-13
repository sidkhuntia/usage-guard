cask "usage-guard" do
  version "0.2.0-alpha.1"
  sha256 "f702ba563e7617105c82aa60af6247e74c61145fc79f330bd70d05473f3c30cc"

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
