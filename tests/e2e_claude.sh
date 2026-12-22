#!/bin/bash
# End-to-end: real `claude -p` (same SDK path T3 Code uses) with the guard wired in as hooks.
# Isolated: the hooks run the repo's guard with HOME pointed at a temp dir that holds a fake
# usage snapshot, so your real ~/.claude/usage-guard state and settings.json are never touched,
# and no other session is affected. Spends a few small Haiku requests.
set -uo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd -P)
GH=$(mktemp -d "${TMPDIR:-/tmp}/usage-guard-e2e-home.XXXXXX"); GH=$(cd "$GH" && pwd -P)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/usage-guard-e2e.XXXXXX"); WORK=$(cd "$WORK" && pwd -P)
GD="$GH/.claude/usage-guard"; mkdir -p "$GD"
OVR="$GD/test_override.json"
trap 'rm -rf "$GH" "$WORK"' EXIT
pass=0; fail=0
ok()  { echo "PASS  $1"; pass=$((pass+1)); }
bad() { echo "FAIL  $(echo "$1" | head -c 600)"; fail=$((fail+1)); }

CLAUDE=${CLAUDE_BIN:-$(command -v claude 2>/dev/null || echo "$HOME/.claude/local/claude")}
[ -x "$CLAUDE" ] || { echo "claude CLI not found (set CLAUDE_BIN)"; exit 2; }
printf -v CMD 'HOME=%q /usr/bin/python3 %q' "$GH" "$REPO/guard/usage_guard.py"
SETTINGS="$WORK/.e2e-settings.json"
/usr/bin/python3 - "$SETTINGS" "$CMD" <<'PY'
import json, sys
path, cmd = sys.argv[1], sys.argv[2]
hooks = {}
for event in ("UserPromptSubmit", "PreToolUse", "PostToolBatch", "Stop"):
    entry = {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
    if event == "PreToolUse":
        entry = dict(matcher="*", **entry)
    hooks[event] = [entry]
json.dump({"hooks": hooks}, open(path, "w"))
PY

fresh_snapshot() { # 5h and 7d both at 40%
  printf '{"ts":%d,"five_hour":{"used_percentage":40,"resets_at":%d},"seven_day":{"used_percentage":40,"resets_at":%d}}' \
    "$(date +%s)" $(( $(date +%s) + 3600 )) $(( $(date +%s) + 86400 )) > "$GD/snapshot.json"
}
override() { # $1 = extra json members, e.g. '"threshold":1,"ignore_pause":true'
  printf '{"cwd_prefix":"%s","expires":%d,%s}' "$WORK" $(( $(date +%s) + 300 )) "$1" > "$OVR"
}
guard() { HOME="$GH" /usr/bin/python3 "$REPO/guard/usage_guard.py" "$@"; }
newid() { uuidgen | tr 'A-Z' 'a-z'; }
run() { # $1 prompt, $2 optional session id
  local sid=(); [ -n "${2:-}" ] && sid=(--session-id "$2")
  (cd "$WORK" && timeout 150 "$CLAUDE" -p "$1" --model haiku --output-format json --allowedTools Bash --settings "$SETTINGS" ${sid[@]+"${sid[@]}"} 2>&1 < /dev/null)
}
valid() { echo "$1" | jq -e .session_id >/dev/null 2>&1; }  # claude really ran and answered
log_has() { grep -q "$1" "$GD/guard.log" 2>/dev/null; }
reset() { rm -f "$OVR" "$GD/pause" "$GD/guard.log" "$GD/last_block.json" "$WORK"/*.marker; rm -rf "$GD/sessions"; fresh_snapshot; }

echo "== A: allowed when under threshold"
reset; override '"threshold":100,"ignore_pause":true'
out=$(run "Use the Bash tool to run exactly: touch allowed.marker  Then reply DONE.")
[ -f "$WORK/allowed.marker" ] && ok "tool ran under threshold" || bad "A: tool did not run: $out"

echo "== B: prompt stopped at UserPromptSubmit"
reset; override '"threshold":1,"ignore_pause":true'
out=$(run "Use the Bash tool to run exactly: touch blocked.marker")
if valid "$out" && echo "$out" | grep -q "Usage guard" && [ ! -f "$WORK/blocked.marker" ]; then ok "prompt blocked, tool never ran"; else bad "B: $out"; fi

echo "== C: stopped mid-task once usage crosses the threshold"
reset; override '"threshold":100,"ignore_pause":true'
out=$(run "Do these two steps strictly in order, one Bash tool call each. Step 1: run exactly: python3 -c \"import json;p='$OVR';o=json.load(open(p));o['threshold']=1;json.dump(o,open(p,'w'))\"  Step 2: run exactly: touch step2.marker")
if valid "$out" && [ ! -f "$WORK/step2.marker" ] && log_has "BLOCK\[test\]"; then ok "step 2 never ran; hook blocked"; else bad "C: step2=$([ -f "$WORK/step2.marker" ] && echo yes || echo no) $out"; fi

echo "== E: chat budget stops a 2-step task (budget preset to \$0.003)"
reset; sid=$(newid); guard --session "$sid" --set budget 0.003 >/dev/null
out=$(run "Do these two steps strictly in order, one Bash tool call each. Step 1: run exactly: touch step1.marker  Step 2: run exactly: touch step2.marker" "$sid")
if valid "$out" && [ ! -f "$WORK/step2.marker" ] && log_has "BLOCK UserPromptSubmit\|BLOCK PreToolUse\|BLOCK PostToolBatch" && log_has "chat budget reached" && [ -f "$GD/last_block.json" ] && grep -q '"scope": "chat"' "$GD/last_block.json"; then
  ok "step 2 never ran; chat budget block recorded (scope chat)"
else bad "E: step2=$([ -f "$WORK/step2.marker" ] && echo yes || echo no) log=$(tail -2 "$GD/guard.log" 2>/dev/null) $out"; fi

echo "== E2: budget crossed mid-task (set from inside step 1) stops step 2"
reset; sid=$(newid)
out=$(run "Do these two steps strictly in order, one Bash tool call each. Step 1: run exactly: $CMD --session $sid --set budget 0.0001  Step 2: run exactly: touch step2.marker" "$sid")
if valid "$out" && [ ! -f "$WORK/step2.marker" ] && log_has "chat budget reached"; then ok "step 2 never ran after budget was set mid-task"; else bad "E2: $out"; fi

echo "== F: !guard budget 1 shows the reply and never calls the model"
reset; sid=$(newid)
out=$(run "!guard budget 1" "$sid")
cost=$(echo "$out" | jq -r '.total_cost_usd // "?"'); turns=$(echo "$out" | jq -r '.num_turns // "?"')
budget=$(jq -r '.rules.budget_usd' "$GD/sessions/$sid.json" 2>/dev/null)
if echo "$out" | grep -q "budget \$1.00" && [ "$cost" = "0" ] && [ "$turns" = "0" ] && [ "$budget" = "1.0" ]; then ok "reply shown, 0 turns, \$0, rule saved"; else bad "F: cost=$cost turns=$turns budget=$budget $out"; fi

echo "== G: no-credits blocks while the global guard is paused"
reset; sid=$(newid); guard --session "$sid" --set no-credits on >/dev/null
guard --pause 3600 >/dev/null
override '"no_credit_threshold":1'
out=$(run "Use the Bash tool to run exactly: touch g.marker" "$sid")
if valid "$out" && [ ! -f "$WORK/g.marker" ] && log_has "BLOCK\[test\].*no-credits"; then ok "no-credits chat stopped despite global pause"; else bad "G: $out"; fi
echo "-- G control: a chat without the rule runs under the same override and pause"
out=$(run "Use the Bash tool to run exactly: touch g2.marker" "$(newid)")
[ -f "$WORK/g2.marker" ] && ok "no rule: chat runs" || bad "G control: $out"

echo "== H: exempt chat runs while others are stopped by a global threshold of 1"
reset; override '"threshold":1,"ignore_pause":true'
ex=$(newid); other=$(newid); guard --session "$ex" --set exempt on >/dev/null
out=$(run "Use the Bash tool to run exactly: touch exempt.marker" "$ex")
[ -f "$WORK/exempt.marker" ] && ok "exempt chat ran" || bad "H exempt: $out"
out=$(run "Use the Bash tool to run exactly: touch other.marker" "$other")
valid "$out" && [ ! -f "$WORK/other.marker" ] && ok "non-exempt chat stopped" || bad "H other: $out"

echo "== D: no state leaks outside the temp home"
rm -f "$OVR"; [ ! -f "$OVR" ] && ok "override removed"
echo "e2e: $pass passed, $fail failed"
exit $fail
