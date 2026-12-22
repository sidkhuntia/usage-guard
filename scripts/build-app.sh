#!/bin/bash
# Build "Usage Guard.app" into ./build (ad-hoc signed, menu-bar only).
set -euo pipefail
cd "$(dirname "$0")/.."
APP="build/Usage Guard.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
if [[ "${1:-}" == --universal ]]; then
  scripts/dependencies.sh
  scripts/bundle-runtime.sh "$APP"
  pids=()
  for arch in arm64 x86_64; do
    swiftc -F build/deps/sparkle -framework Sparkle -Xlinker -rpath -Xlinker @executable_path/../Frameworks -O -parse-as-library -swift-version 5 -target "$arch-apple-macos14.0" \
      -o "build/UsageGuard-$arch" app/Sources/*.swift &
    pids+=($!)
  done
  for pid in "${pids[@]}"; do wait "$pid"; done
  lipo -create build/UsageGuard-{arm64,x86_64} -output "$APP/Contents/MacOS/UsageGuard"
else
swiftc -O -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macos14.0" \
  -o "$APP/Contents/MacOS/UsageGuard" app/Sources/*.swift
fi
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.local.usage-guard</string>
  <key>CFBundleName</key><string>Usage Guard</string>
  <key>CFBundleDisplayName</key><string>Usage Guard</string>
  <key>CFBundleExecutable</key><string>UsageGuard</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.4.0</string>
  <key>CFBundleVersion</key><string>4</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
if [[ -n "${SPARKLE_PUBLIC_KEY:-}" && "${1:-}" == --universal ]]; then
  plutil -insert SUPublicEDKey -string "$SPARKLE_PUBLIC_KEY" "$APP/Contents/Info.plist"
  plutil -insert SUFeedURL -string "https://github.com/sidkhuntia/usage-guard/releases/latest/download/appcast.xml" "$APP/Contents/Info.plist"
fi
codesign --force --sign - "$APP" >/dev/null
echo "built $APP"
