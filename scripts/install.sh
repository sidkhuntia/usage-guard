#!/bin/bash
# Install the guard hook + menu bar app. Idempotent; backs up what it replaces.
set -euo pipefail
cd "$(dirname "$0")/.."
HOOK="$HOME/.claude/hooks/usage-guard.py"
SETTINGS="$HOME/.claude/settings.json"
STAMP=$(date +%Y%m%d%H%M%S)

# Validate prerequisites before changing Claude settings.
if ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  echo "Usage Guard requires Apple Python 3.9+. Install the Command Line Tools with xcode-select --install." >&2
  exit 1
fi
if [[ "${1:-}" == --prebuilt ]]; then
  app="build/Usage Guard.app"
  test -x "$app/Contents/MacOS/UsageGuard"
  codesign --verify --strict "$app"
else
  scripts/build-app.sh >/dev/null
fi

mkdir -p "$HOME/.claude/hooks" "$HOME/.claude/usage-guard"
[ -f "$HOOK" ] && ! cmp -s guard/usage_guard.py "$HOOK" && cp "$HOOK" "$HOOK.bak-$STAMP"
install -m 755 guard/usage_guard.py "$HOOK"
echo "hook script -> $HOOK"

if [ -f "$SETTINGS" ]; then
  cp "$SETTINGS" "$SETTINGS.bak-usage-guard-$STAMP"
else
  echo '{}' > "$SETTINGS"   # fresh HOME: nothing to back up
fi
/usr/bin/python3 - "$SETTINGS" "$HOOK" <<'PY'
import json, os, shlex, sys, tempfile
path, hook = sys.argv[1], sys.argv[2]
s = json.load(open(path))
cmd = "/usr/bin/python3 " + shlex.quote(hook)  # HOME may contain spaces
hooks = s.setdefault("hooks", {})
for event in ("UserPromptSubmit", "PreToolUse", "PostToolBatch", "Stop"):
    # drop any older usage-guard entry, keep everything else untouched
    kept = [e for e in hooks.get(event, []) if "usage-guard.py" not in json.dumps(e)]
    entry = {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
    if event == "PreToolUse":
        entry = dict(matcher="*", **entry)
    hooks[event] = kept + [entry]
real = os.path.realpath(path)  # atomic write; keep a symlinked settings.json a symlink
fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(real))
with os.fdopen(fd, "w") as f:
    json.dump(s, f, indent=2); f.write("\n")
os.chmod(tmp, os.stat(real).st_mode & 0o7777)
os.replace(tmp, real)
print("hooks -> " + path)
PY

# Terminal sessions: record rate_limits from the status line. Wraps any existing
# statusLine command (saved for uninstall) and passes its output through.
SL="$HOME/.claude/usage-guard/statusline-snapshot.py"
install -m 755 scripts/statusline-snapshot.py "$SL.new" && mv -f "$SL.new" "$SL"
/usr/bin/python3 scripts/statusline-config.py install "$SETTINGS" "$SL" \
  "$HOME/.claude/usage-guard/statusline-original.json"

mkdir -p "$HOME/Applications"
pkill -x UsageGuard 2>/dev/null || true
rm -rf "$HOME/Applications/Usage Guard.app"
cp -R "build/Usage Guard.app" "$HOME/Applications/"
open "$HOME/Applications/Usage Guard.app"
echo "app -> ~/Applications/Usage Guard.app (running)"
