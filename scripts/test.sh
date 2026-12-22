#!/bin/bash
# Offline test suite. The parts don't depend on each other, so they run side by side.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

swift_model() {
  swiftc -swift-version 5 -o build/model-tests app/Sources/Model.swift tests/model-tests/main.swift || return 1
  mkdir -p "$work/home"
  HOME="$work/home" python3 guard/usage_guard.py --status > "$work/status.json" || return 1
  ./build/model-tests "$work/status.json"
}
app_and_renders() {
  scripts/build-app.sh || return 1
  local app="build/Usage Guard.app/Contents/MacOS/UsageGuard" f name
  rm -f build/render-*.png
  for f in tests/fixtures/*.json; do
    name=$(basename "$f" .json)
    "$app" --render "build/render-$name.png" "$f" || return 1
  done
  "$app" --render build/render-expanded.png tests/fixtures/room.json --expand chat-c --dark || return 1
  "$app" --render build/render-settings.png tests/fixtures/room.json --screen settings --confirm-credits || return 1
  "$app" --render build/render-settled-list.png tests/fixtures/settled.json --screen settled --dark || return 1
  "$app" --render build/render-disconnected.png tests/fixtures/room.json --disconnected
}

names=("Python guard (system python 3.9)" "Python guard (python3)" "Installed workflow (isolated)" "Swift model" "App build and panel renders")
/usr/bin/python3 -m unittest discover -s tests > "$work/0" 2>&1 & pids=($!)
python3 -m unittest discover -s tests > "$work/1" 2>&1 & pids+=($!)
python3 tests/offline_flow.py > "$work/2" 2>&1 & pids+=($!)
swift_model > "$work/3" 2>&1 & pids+=($!)
app_and_renders > "$work/4" 2>&1 & pids+=($!)

failed=0
for i in "${!pids[@]}"; do
  if wait "${pids[$i]}"; then echo "ok    ${names[$i]}"
  else echo "FAIL  ${names[$i]}"; cat "$work/$i"; failed=1; fi
done
exit $failed
