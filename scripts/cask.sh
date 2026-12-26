#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
version=${1:?Pass a version such as 0.2.0-alpha.1}
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[a-z]+\.[0-9]+)?$ ]] || exit 1
digest=$(shasum -a 256 build/Usage-Guard-macOS.zip | cut -d ' ' -f1)
mkdir -p Casks
cat > Casks/usage-guard.rb <<RUBY
cask "usage-guard" do
  version "$version"
  sha256 "$digest"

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
RUBY
