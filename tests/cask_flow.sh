#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1
work=$(mktemp -d)
export XDG_CONFIG_HOME="$work/config" HOMEBREW_CACHE="$work/cache"
tap="usage-guard-test/local-$$"
trap 'rm -rf "$work"' EXIT
cp -R Casks "$work/"
git -C "$work" init -q
git -C "$work" add Casks
git -C "$work" -c user.name=Test -c user.email=test@example.invalid commit -qm 'Test local cask'
brew tap "$tap" "file://$work"
trap 'brew untap "$tap"; rm -rf "$work"' EXIT
brew trust --cask "$tap/usage-guard"
brew info --cask "$tap/usage-guard"
archive=$(brew --cache --cask "$tap/usage-guard")
mkdir -p "$(dirname "$archive")"
cp build/Usage-Guard-macOS.zip "$archive"
trap 'rm -f "$archive"; brew untap "$tap"; rm -rf "$work"' EXIT
brew fetch --cask "$tap/usage-guard"
