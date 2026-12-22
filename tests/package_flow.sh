#!/bin/bash
# Test the actual ZIP in a disposable home without opening or terminating any apps.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd build && shasum -a 256 -c SHA256SUMS)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export HOME="$work/test home"
mkdir -p "$HOME/Applications" "$HOME/.claude"
ditto -x -k build/Usage-Guard-macOS.zip "$HOME/Applications"
app="$HOME/Applications/Usage Guard.app"
res="$app/Contents/Resources"
runner="$res/run-python"
setup() { "$runner" "$res/setup.py" "$@"; }
# A custom status line and another hook must survive setup and removal.
echo '{"statusLine":{"type":"command","command":"printf original","padding":1},"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"true"}]}]}}' > "$HOME/.claude/settings.json"
cp "$HOME/.claude/settings.json" "$work/original.json"
if setup status; then exit 1; fi
setup install
setup install
setup status
"$app/Contents/MacOS/UsageGuard" --render "$work/panel.png" tests/fixtures/room.json
test -s "$work/panel.png"
codesign --verify --deep --strict "$app"
archs=$(lipo -archs "$app/Contents/MacOS/UsageGuard")
[[ " $archs " == *" arm64 "* && " $archs " == *" x86_64 "* ]]
"$runner" - <<'PY'
import json, os, subprocess, time
from pathlib import Path
home = Path.home()
settings = json.loads((home / ".claude/settings.json").read_text())
assert not (home / ".t3").exists()
def invoke(cmd, payload):
    return subprocess.check_output(["/bin/bash", "-c", cmd], input=json.dumps(payload), text=True)
now = int(time.time())
def reading(pct):
    assert invoke(settings["statusLine"]["command"], {"rate_limits": {
        "five_hour": {"used_percentage":pct, "resets_at":now+1800},
        "seven_day": {"used_percentage":30, "resets_at":now+86400}}}) == "original"
hook = settings["hooks"]["UserPromptSubmit"]
assert len(hook) == 1
cmd = hook[0]["hooks"][0]["command"]
assert "/usr/bin/python" not in str(settings)
assert "run-python" in cmd
payload = {"hook_event_name":"UserPromptSubmit","session_id":"package-test","prompt":"hello"}
reading(20)
assert not invoke(cmd, payload).strip()
reading(92)
assert "Wrap up now" in invoke(cmd, payload)
reading(100)
stop = json.loads(invoke(cmd, payload))
assert stop["continue"] is False
assert "run-python" in stop["stopReason"]
PY
setup uninstall
"$runner" - "$work/original.json" "$HOME/.claude/settings.json" <<'PYTHON'
import json, sys
assert json.load(open(sys.argv[1])) == json.load(open(sys.argv[2]))
PYTHON
# Fresh settings, followed by migration from the previous release.
rm "$HOME/.claude/settings.json"
setup install
setup status
if [ "$(grep -c "usage-guard.py" "$HOME/.claude/settings.json")" -ne 4 ]; then exit 1; fi
setup uninstall
cat > "$HOME/.claude/settings.json" <<JSON
{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":"/usr/bin/python3 '$HOME/.claude/hooks/usage-guard.py'","type":"command"}]}]},"statusLine":{"type":"command","command":"/usr/bin/python3 '$HOME/.claude/usage-guard/statusline-snapshot.py'"}}
JSON
echo '{"had_statusline":true,"statusLine":{"type":"command","command":"printf legacy"}}' > "$HOME/.claude/usage-guard/statusline-original.json"
setup install
setup status
! grep -q '/usr/bin/python3' "$HOME/.claude/settings.json" || exit 1
setup uninstall
grep -q 'printf legacy' "$HOME/.claude/settings.json"
codesign --verify --deep --strict "$app"
echo "Packaged terminal-only workflow passed"
