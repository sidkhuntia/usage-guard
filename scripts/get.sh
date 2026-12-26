#!/bin/bash
# One-line installer: download the newest release, check it, install it and connect Claude Code.
# Running it again upgrades in place. Everything sits in main() so a cut-off download runs nothing.
set -euo pipefail

repo=sidkhuntia/usage-guard
zip=Usage-Guard-macOS.zip
work=""

die() { echo "Usage Guard: $*" >&2; exit 1; }

# The GitHub CLI reaches private releases; plain curl is enough for public ones.
download() {
  local tag
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    # Includes prereleases, which "latest release" links leave out.
    tag=$(gh release list --repo "$repo" --exclude-drafts --limit 1 --json tagName --jq '.[0].tagName')
    [[ -n "$tag" ]] || die "no release found."
    echo "Downloading $tag"
    gh release download "$tag" --repo "$repo" --pattern "$zip" --pattern SHA256SUMS --dir "$work"
  else
    curl -fsSL -o "$work/releases.json" "https://api.github.com/repos/$repo/releases?per_page=1" \
      || die "cannot read releases. For a private repository, install the GitHub CLI and run: gh auth login"
    tag=$(plutil -extract 0.tag_name raw -o - "$work/releases.json") || die "no release found."
    echo "Downloading $tag"
    for file in "$zip" SHA256SUMS; do
      curl -fL --progress-bar -o "$work/$file" "https://github.com/$repo/releases/download/$tag/$file"
    done
  fi
}

main() {
  [[ "$(uname -s)" == Darwin ]] || die "this app is for macOS."
  local os
  os=$(sw_vers -productVersion)
  [[ "${os%%.*}" -ge 14 ]] || die "macOS 14 or later is required (this is $os)."

  # Upgrade wherever the app already is: the Claude Code hooks point at that path.
  local dir="${USAGE_GUARD_APP_DIR:-}"
  if [[ -z "$dir" ]]; then
    if [[ -d "/Applications/Usage Guard.app" ]]; then dir=/Applications
    elif [[ -d "$HOME/Applications/Usage Guard.app" ]]; then dir="$HOME/Applications"
    elif [[ -w /Applications ]]; then dir=/Applications
    else dir="$HOME/Applications"
    fi
  fi
  local app="$dir/Usage Guard.app"

  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  download
  (cd "$work" && shasum -a 256 -c SHA256SUMS >/dev/null) || die "checksum mismatch. Nothing was installed."
  ditto -x -k "$work/$zip" "$work/unpacked"
  local new="$work/unpacked/Usage Guard.app"
  codesign --verify --deep --strict "$new" || die "the app's signature is broken. Nothing was installed."

  mkdir -p "$dir"
  pkill -f "$app/Contents/MacOS/UsageGuard" 2>/dev/null || true
  if [[ -d "$app" ]]; then mv "$app" "$work/previous.app"; fi
  if ! mv "$new" "$app"; then
    if [[ -d "$work/previous.app" ]]; then mv "$work/previous.app" "$app"; fi
    die "could not write to $dir."
  fi
  echo "Installed $app"

  local resources="$app/Contents/Resources"
  if "$resources/run-python" "$resources/setup.py" status; then
    echo "Claude Code is already connected."
  else
    "$resources/run-python" "$resources/setup.py" install
    echo "Connected Claude Code (four hooks and the status line; your settings were backed up)."
    echo "Restart Claude Code to finish."
  fi
  if [[ -z "${USAGE_GUARD_NO_OPEN:-}" ]]; then open "$app"; fi
}

main "$@"
