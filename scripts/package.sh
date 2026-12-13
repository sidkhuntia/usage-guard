#!/bin/bash
# Build a self-contained distribution folder. Never archive the developer's build directory.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/build-app.sh --universal
app="build/Usage Guard.app"
archs=$(lipo -archs "$app/Contents/MacOS/UsageGuard")
[[ " $archs " == *" arm64 "* && " $archs " == *" x86_64 "* ]]
codesign --verify --strict "$app"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
root="$stage/Usage Guard"
mkdir -p "$root"/{guard,scripts,build}
ditto "$app" "$root/build/Usage Guard.app"
cp guard/usage_guard.py "$root/guard/"
cp scripts/{install.sh,uninstall.sh,statusline-config.py,statusline-snapshot.py} "$root/scripts/"
cp README.md RELEASE.md "$root/"
for action in Install Uninstall; do
  launcher="$root/$action.command"
  cat > "$launcher" <<'LAUNCH'
#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(basename "$0")" == Install.command ]]; then
  echo "Installing Usage Guard for your macOS user. Claude Code settings will be backed up."
  /bin/bash scripts/install.sh --prebuilt
  echo "Restart Claude Code, then open the shield in the menu bar."
else
  /bin/bash scripts/uninstall.sh
fi
LAUNCH
  chmod 755 "$launcher"
done
ditto -c -k --keepParent --norsrc "$root" "$stage/Usage-Guard-macOS.zip"
mv "$stage/Usage-Guard-macOS.zip" build/
(cd build && shasum -a 256 Usage-Guard-macOS.zip > SHA256SUMS)
echo "Created build/Usage-Guard-macOS.zip and build/SHA256SUMS"
