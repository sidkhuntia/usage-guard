#!/bin/bash
# End-to-end: real `claude -p` (same SDK path T3 Code uses) with the installed hooks.
# Uses a cwd-scoped, self-expiring test override, so no other session is affected.
# Spends a few small Haiku requests.
set -uo pipefail
OVR="$HOME/.claude/usage-guard/test_override.json"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/usage-guard-e2e.XXXXXX")
WORK=$(cd "$WORK" && pwd -P)
trap 'rm -f "$OVR"; rm -rf "$WORK"' EXIT
pass=0; fail=0
ok()   { echo "PASS  $1"; pass=$((pass+1)); }
bad()  { echo "FAIL  $1"; fail=$((fail+1)); }
override() { # $1 threshold
  printf '{"cwd_prefix":"%s","expires":%d,"threshold":%s,"ignore_pause":true}' "$WORK" $(( $(date +%s) + 300 )) "$1" > "$OVR"
}
run() { (cd "$WORK" && timeout 150 claude -p "$1" --model haiku --output-format json 2>&1) ; }

echo "== A: allowed when under threshold"
override 100
out=$(run "Use the Bash tool to run exactly: touch allowed.marker  Then reply DONE.")
[ -f "$WORK/allowed.marker" ] && ok "tool ran under threshold" || bad "tool did not run: $out"

echo "== B: prompt stopped at UserPromptSubmit"
override 1
out=$(run "Use the Bash tool to run exactly: touch blocked.marker")
if echo "$out" | grep -q "Usage guard" && [ ! -f "$WORK/blocked.marker" ]; then ok "prompt blocked, tool never ran"; else bad "B: $out"; fi

echo "== C: stopped mid-task once usage crosses the threshold"
override 100
out=$(run "Do these two steps strictly in order, one Bash tool call each. Step 1: run exactly: python3 -c \"import json,os;p=os.path.expanduser('~/.claude/usage-guard/test_override.json');o=json.load(open(p));o['threshold']=1;json.dump(o,open(p,'w'))\"  Step 2: run exactly: touch step2.marker")
if [ ! -f "$WORK/step2.marker" ] && grep -q "test_override\": true" "$HOME/.claude/usage-guard/heartbeat.json" && grep -q '"decision": "block"' "$HOME/.claude/usage-guard/heartbeat.json"; then
  ok "step 2 never ran; hook blocked ($(/usr/bin/python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.claude/usage-guard/heartbeat.json")))["event"])'))"
else bad "C: step2 exists=$([ -f "$WORK/step2.marker" ] && echo yes || echo no) $out"; fi

echo "== D: override is gone after the run"
rm -f "$OVR"; [ ! -f "$OVR" ] && ok "override removed"
echo "e2e: $pass passed, $fail failed"
exit $fail
