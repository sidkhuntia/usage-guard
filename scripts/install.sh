#!/bin/bash
# Install the guard hook + menu bar app. Idempotent; backs up what it replaces.
set -euo pipefail
cd "$(dirname "$0")/.."
HOOK="$HOME/.claude/hooks/usage-guard.py"
SETTINGS="$HOME/.claude/settings.json"
STAMP=$(date +%Y%m%d%H%M%S)

mkdir -p "$HOME/.claude/hooks" "$HOME/.claude/usage-guard"
[ -f "$HOOK" ] && ! cmp -s guard/usage_guard.py "$HOOK" && cp "$HOOK" "$HOOK.bak-$STAMP"
install -m 755 guard/usage_guard.py "$HOOK"
echo "hook script -> $HOOK"

cp "$SETTINGS" "$SETTINGS.bak-usage-guard-$STAMP"
/usr/bin/python3 - "$SETTINGS" "$HOOK" <<'PY'
import json, sys
path, hook = sys.argv[1], sys.argv[2]
s = json.load(open(path))
cmd = "/usr/bin/python3 " + hook
hooks = s.setdefault("hooks", {})
for event in ("UserPromptSubmit", "PreToolUse", "PostToolBatch"):
    # drop any older usage-guard entry, keep everything else untouched
    kept = [e for e in hooks.get(event, []) if "usage-guard.py" not in json.dumps(e)]
    entry = {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
    if event != "UserPromptSubmit":
        entry = dict(matcher="*", **entry)
    hooks[event] = kept + [entry]
with open(path, "w") as f:
    json.dump(s, f, indent=2); f.write("\n")
print("hooks -> " + path)
PY

scripts/build-app.sh >/dev/null
mkdir -p "$HOME/Applications"
pkill -x UsageGuard 2>/dev/null || true
rm -rf "$HOME/Applications/Usage Guard.app"
cp -R "build/Usage Guard.app" "$HOME/Applications/"
open "$HOME/Applications/Usage Guard.app"
echo "app -> ~/Applications/Usage Guard.app (running)"
