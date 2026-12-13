#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
app="$1"
res="$app/Contents/Resources"
mkdir -p "$res/runtime" "$app/Contents/Frameworks"
ditto build/deps/sparkle/Sparkle.framework "$app/Contents/Frameworks/Sparkle.framework"
cp build/deps/sparkle/LICENSE "$res/Sparkle-LICENSE"
cp LICENSE "$res/"
ditto third-party/python "$res/Python-Licenses"
for arch in aarch64 x86_64; do
  dir="$res/runtime/$arch"
  mkdir -p "$dir"
  tar -xzf "build/deps/python-$arch.tar.gz" --strip-components 1 -C "$dir" python/bin/python3.13 python/lib
  rm -rf "$dir/lib/python3.13/"{ensurepip,site-packages,idlelib,tkinter,turtledemo}
  find "$dir" -name '*.a' -delete
done
cp guard/usage_guard.py "$res/usage-guard.py"
cp scripts/{setup.py,statusline-snapshot.py,statusline-config.py,run-python} "$res/"
chmod +x "$res/run-python"
