#!/bin/bash
# Build "Usage Guard.app" into ./build (ad-hoc signed, menu-bar only).
set -euo pipefail
cd "$(dirname "$0")/.."
APP="build/Usage Guard.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -parse-as-library -swift-version 5 -target arm64-apple-macos14.0 \
  -o "$APP/Contents/MacOS/UsageGuard" app/Sources/*.swift
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.local.usage-guard</string>
  <key>CFBundleName</key><string>Usage Guard</string>
  <key>CFBundleDisplayName</key><string>Usage Guard</string>
  <key>CFBundleExecutable</key><string>UsageGuard</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
codesign --force --sign - "$APP" >/dev/null
echo "built $APP"
