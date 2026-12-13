#!/usr/bin/python3
"""Claude Code statusLine command: records plan usage for Usage Guard.

Claude Code runs this on every status line refresh and feeds it session JSON on
stdin. We save rate_limits.five_hour / seven_day (used_percentage, resets_at) to
~/.claude/usage-guard/snapshot.json, then run the user's original statusLine
command (kept in statusline-original.json by install) with the same stdin and
pass its output through, so the visible status line is unchanged.

Rules:
- Usage comes only from rate_limits. Nothing is inferred from cost.
- Missing, malformed or expired data never writes anything and never raises.
- The status line re-runs on idle ticks with the same cached numbers. Rewriting
  `ts` then would make an old reading look fresh, so `ts` only moves when this
  session made an API call since we last wrote (session_id + the monotone
  cost.total_api_duration_ms counter, used purely as an activity signal), or,
  when the input has no such counter, when the numbers actually differ.
"""
import fcntl
import json
import math
import os
import subprocess
import sys
import tempfile
import time

WINDOWS = ("five_hour", "seven_day")
MAX_SESSIONS = 50
ORIGINAL_TIMEOUT = 8


def usage_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "usage-guard")


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return v


def extract_windows(data, now):
    """-> {name: {used_percentage, resets_at}} for valid, unexpired windows only."""
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    if not isinstance(limits, dict):
        return {}
    out = {}
    for name in WINDOWS:
        w = limits.get(name)
        if not isinstance(w, dict):
            continue
        pct = _num(w.get("used_percentage"))
        if pct is None or pct < 0:
            continue
        resets = _num(w.get("resets_at"))
        if resets is not None and resets <= now:
            continue  # window already rolled over: the cached percentage is stale
        out[name] = {"used_percentage": pct, "resets_at": resets}
    return out


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def atomic_write_json(path, obj):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def activity(data):
    """(session_id, api_ms) or None when the input has no usable activity counter."""
    if not isinstance(data, dict):
        return None
    sid = data.get("session_id")
    cost = data.get("cost")
    api_ms = _num(cost.get("total_api_duration_ms")) if isinstance(cost, dict) else None
    if not isinstance(sid, str) or not sid or api_ms is None:
        return None
    return sid, api_ms


def record(data, now=None):
    now = time.time() if now is None else now
    windows = extract_windows(data, now)
    if not windows:
        return False
    udir = usage_dir()
    os.makedirs(udir, exist_ok=True)
    # Serialize the read/modify/write across terminals. Never hold this lock
    # while running the user's status line.
    with open(os.path.join(udir, "statusline.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return save_reading(udir, windows, activity(data), now)


def save_reading(udir, windows, act, now):
    snap_path = os.path.join(udir, "snapshot.json")
    seen_path = os.path.join(udir, "statusline-seen.json")
    seen = read_json(seen_path)
    seen = seen if isinstance(seen, dict) else {}
    snap = read_json(snap_path)
    late = False
    if isinstance(snap, dict) and ("ts" in snap):
        previous_ts = _num(snap.get("ts"))
        late = previous_ts is not None and now < previous_ts <= time.time()
        if act is not None:
            previous = _num(seen.get(act[0]))
            if previous is not None and previous >= act[1]:
                return False  # idle re-run of this session: cached numbers, no new API response
        elif all(snap.get(n) == windows.get(n) for n in WINDOWS):
            return False  # nothing new, so leave ts alone
    if not late:
        atomic_write_json(snap_path, dict(ts=now, **windows))
    if act is not None:
        seen.pop(act[0], None)
        seen[act[0]] = act[1]
        while len(seen) > MAX_SESSIONS:
            seen.pop(next(iter(seen)))
        try:
            atomic_write_json(seen_path, seen)
        except OSError:
            pass
    return not late


def run_original(raw):
    state = read_json(os.path.join(usage_dir(), "statusline-original.json"))
    orig = state.get("statusLine") if isinstance(state, dict) else None
    cmd = orig.get("command") if isinstance(orig, dict) else None
    if not isinstance(cmd, str) or not cmd.strip() or "statusline-snapshot.py" in cmd:
        return 0  # fresh install (nothing to wrap), or refuse to call ourselves
    try:
        p = subprocess.run(cmd, shell=True, input=raw, stdout=subprocess.PIPE,
                           timeout=ORIGINAL_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return 0
    sys.stdout.buffer.write(p.stdout)
    sys.stdout.buffer.flush()
    return p.returncode


def main():
    try:
        raw = sys.stdin.buffer.read()
    except OSError:
        raw = b""
    try:
        record(json.loads(raw.decode("utf-8", "replace")))
    except Exception:
        pass  # never break the status line over a bad or missing reading
    try:
        return run_original(raw)
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
