#!/bin/bash
# Remove the hooks, statusline wrapper, app and login item. Leaves ~/.claude/usage-guard (logs) in place.
set -euo pipefail
cd "$(dirname "$0")/.."
SETTINGS="$HOME/.claude/settings.json"
UG="$HOME/.claude/usage-guard"
if [ -f "$SETTINGS" ]; then
  cp "$SETTINGS" "$SETTINGS.bak-usage-guard-uninstall-$(date +%Y%m%d%H%M%S)"
  /usr/bin/python3 - "$SETTINGS" <<'PY'
import json, os, sys, tempfile
path = sys.argv[1]; s = json.load(open(path)); hooks = s.get("hooks", {})
for event in list(hooks):
    hooks[event] = [e for e in hooks[event] if "usage-guard.py" not in json.dumps(e)]
    if not hooks[event]: del hooks[event]
real = os.path.realpath(path)  # atomic write; keep a symlinked settings.json a symlink
fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(real))
with os.fdopen(fd, "w") as f: json.dump(s, f, indent=2); f.write("\n")
os.chmod(tmp, os.stat(real).st_mode & 0o7777)
os.replace(tmp, real)
PY
  # Restore the user's original statusLine before deleting the wrapper it points at.
  /usr/bin/python3 scripts/statusline-config.py uninstall "$SETTINGS" "$UG/statusline-original.json"
fi
rm -f "$UG/statusline-snapshot.py" "$UG/statusline-seen.json"
pkill -x UsageGuard 2>/dev/null || true
rm -rf "$HOME/Applications/Usage Guard.app" "$HOME/Library/LaunchAgents/com.local.usage-guard.plist"
rm -f "$HOME/.claude/hooks/usage-guard.py"
echo "uninstalled"
