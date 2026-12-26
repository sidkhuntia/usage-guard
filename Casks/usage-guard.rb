cask "usage-guard" do
  version "0.4.0-alpha.1"
  sha256 "8e78f97d85157ff7f9a38318b2635798938a19464cfd2f178fc53abe8142b49f"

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

  caveats <<~EOS
    Open Usage Guard once to connect Claude Code, then restart Claude Code.
    This preview is not notarized. If macOS blocks it, open System Settings,
    choose Privacy & Security, then Open Anyway.
  EOS
end
