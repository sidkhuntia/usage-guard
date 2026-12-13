#!/bin/bash
# Sign an immutable stable release using Sparkle's local keychain identity.
set -euo pipefail
cd "$(dirname "$0")/.."
tag=${1:?Pass a stable release tag such as v0.2.0}
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
ditto -x -k build/Usage-Guard-macOS.zip "$stage"
plist="$stage/Usage Guard.app/Contents/Info.plist"
[[ "v$(plutil -extract CFBundleShortVersionString raw "$plist")" == "$tag" ]]
public=$(plutil -extract SUPublicEDKey raw "$plist")
[[ -n "$public" && "$public" == "$(build/deps/sparkle/bin/generate_keys -p)" ]] || {
  echo 'Signing identity does not match the key in this build.' >&2
  exit 1
}
mkdir "$stage/feed"
cp build/Usage-Guard-macOS.zip "$stage/feed/"
build/deps/sparkle/bin/generate_appcast --download-url-prefix "https://github.com/sidkhuntia/usage-guard/releases/download/$tag/" "$stage/feed"
grep -q 'sparkle:edSignature=' "$stage/feed/appcast.xml"
cp "$stage/feed/appcast.xml" build/
