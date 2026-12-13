#!/bin/bash
# Fast, offline test suite: Python guard + Swift model + app build + panel renders.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "== Python guard (system python 3.9 and default python3)"
/usr/bin/python3 -m unittest discover -s tests
python3 -m unittest discover -s tests
echo "== Installed subscription workflow (isolated)"
python3 tests/offline_flow.py
echo "== Swift model"
mkdir -p build
swiftc -swift-version 5 -o build/model-tests app/Sources/Model.swift tests/model-tests/main.swift
test_home=$(mktemp -d)
trap 'rm -rf "$test_home"' EXIT
HOME="$test_home" python3 guard/usage_guard.py --status > "$test_home/status.json"
./build/model-tests "$test_home/status.json"
echo "== App build"
scripts/build-app.sh
echo "== Panel renders"
for f in tests/fixtures/*.json; do
  "build/Usage Guard.app/Contents/MacOS/UsageGuard" --render "build/render-$(basename "$f" .json).png" "$f"
done
