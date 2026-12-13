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
ditto -c -k --keepParent --norsrc "$app" "$stage/Usage-Guard-macOS.zip"
mv "$stage/Usage-Guard-macOS.zip" build/
(cd build && shasum -a 256 Usage-Guard-macOS.zip > SHA256SUMS)
echo "Created build/Usage-Guard-macOS.zip and build/SHA256SUMS"
