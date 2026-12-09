#!/bin/bash
# Remove the hooks, app and login item. Leaves ~/.claude/usage-guard (logs) in place.
set -euo pipefail
SETTINGS="$HOME/.claude/settings.json"
cp "$SETTINGS" "$SETTINGS.bak-usage-guard-uninstall-$(date +%Y%m%d%H%M%S)"
/usr/bin/python3 - "$SETTINGS" <<'PY'
import json, sys
path = sys.argv[1]; s = json.load(open(path)); hooks = s.get("hooks", {})
for event in list(hooks):
    hooks[event] = [e for e in hooks[event] if "usage-guard.py" not in json.dumps(e)]
    if not hooks[event]: del hooks[event]
with open(path, "w") as f: json.dump(s, f, indent=2); f.write("\n")
PY
pkill -x UsageGuard 2>/dev/null || true
rm -rf "$HOME/Applications/Usage Guard.app" "$HOME/Library/LaunchAgents/com.local.usage-guard.plist"
rm -f "$HOME/.claude/hooks/usage-guard.py"
echo "uninstalled (statusline snapshot line left in statusline-command.sh; harmless)"
