#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/deps
cd build/deps
fetch() {
  local file=$1 url=$2 digest=$3
  if [[ ! -f "$file" ]]; then
    curl --fail --location --retry 3 --silent --show-error "$url" -o "$file.part"
    mv "$file.part" "$file"
  fi
  echo "$digest  $file" | shasum -a 256 -c -
}
for arch in aarch64 x86_64; do
  digest=20f92cc152f5aa46ea47acace237833feb7c1b2a538e7845cca186aa69f99041
  if [[ $arch == x86_64 ]]; then digest=55b6910ea46be6277d7076bae8a837f941907af146cba5327076a6d3e22d63ae; fi
  fetch "python-$arch.tar.gz" "https://github.com/astral-sh/python-build-standalone/releases/download/20261211/cpython-3.13.18%2B20261211-$arch-apple-darwin-install_only_stripped.tar.gz" "$digest"
done
fetch sparkle.tar.xz https://github.com/sparkle-project/Sparkle/releases/download/2.10.1/Sparkle-2.10.1.tar.xz 1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27
rm -rf sparkle
mkdir sparkle
tar -xf sparkle.tar.xz -C sparkle
