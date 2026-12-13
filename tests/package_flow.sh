#!/bin/bash
# Test the actual ZIP in a disposable home without opening or terminating any apps.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd build && shasum -a 256 -c SHA256SUMS)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
ditto -x -k build/Usage-Guard-macOS.zip "$work"
export HOME="$work/test home"
mkdir -p "$HOME" "$work/bin"
for cmd in open pkill; do
  printf '#!/bin/bash\nexit 0\n' > "$work/bin/$cmd"
  chmod +x "$work/bin/$cmd"
done
export PATH="$work/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$work/Usage Guard"
./Install.command
./Install.command
app="$HOME/Applications/Usage Guard.app"
codesign --verify --strict "$app"
archs=$(lipo -archs "$app/Contents/MacOS/UsageGuard")
[[ " $archs " == *" arm64 "* && " $archs " == *" x86_64 "* ]]
/usr/bin/python3 - <<'PY'
import json, os, subprocess, time
from pathlib import Path
home = Path.home()
settings = json.loads((home / ".claude/settings.json").read_text())
assert not (home / ".t3").exists()
def invoke(cmd, payload):
    return subprocess.check_output(["/bin/bash", "-c", cmd], input=json.dumps(payload), text=True)
now = int(time.time())
def reading(pct):
    invoke(settings["statusLine"]["command"], {"rate_limits": {
        "five_hour": {"used_percentage":pct, "resets_at":now+1800},
        "seven_day": {"used_percentage":30, "resets_at":now+86400}}})
hook = settings["hooks"]["UserPromptSubmit"]
assert len(hook) == 1
cmd = hook[0]["hooks"][0]["command"]
payload = {"hook_event_name":"UserPromptSubmit","session_id":"package-test","prompt":"hello"}
reading(20)
assert not invoke(cmd, payload).strip()
reading(95)
assert json.loads(invoke(cmd, payload))["continue"] is False
PY
./Uninstall.command
test ! -e "$app"
test ! -e "$HOME/.claude/hooks/usage-guard.py"
echo "Packaged terminal-only workflow passed"
