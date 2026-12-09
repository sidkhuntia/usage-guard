#!/usr/bin/env python3
"""Usage guard: stop Claude Code before it spends paid usage credits.

Hook mode (no arguments): installed on UserPromptSubmit, PreToolUse and
PostToolBatch. Reads the freshest 5h / 7d plan usage and, at or above the
threshold or once overage is in use, prints {"continue": false, ...}.

Usage sources, freshest wins:
  t3          T3 Code provider logs: the SDK's `rate_limit_event`.
  statusline  ~/.claude/usage-guard/snapshot.json, written by the statusline.

CLI (used by the menu bar app):
  --status                 print the current state as JSON
  --pause SECONDS|reset    pause blocking for SECONDS, or until the blocking window resets
  --pause forever          pause with no end (shown as a warning)
  --resume                 remove any pause
  --threshold PERCENT      set the threshold

State lives in ~/.claude/usage-guard/: threshold, pause (or legacy `disable`),
guard.log, heartbeat.json, last_block.json, snapshot.json.
The hook fails open: any internal error allows the action and is logged.
Compatible with the macOS system Python (3.9).
"""
import calendar
import glob
import json
import os
import sys
import time

VERSION = 2
DEFAULT_THRESHOLD = 95.0
TAIL_BYTES = 4 * 1024 * 1024
MAX_LOG_FILES = 6
EVENT_MARK = b'"payload":{"type":"rate_limit_event"'
LABELS = {"five_hour": "5h", "seven_day": "7d"}


class Paths(object):
    def __init__(self, home=None):
        home = home or os.path.expanduser("~")
        self.home = home
        self.dir = os.path.join(home, ".claude", "usage-guard")
        self.snapshot = os.path.join(self.dir, "snapshot.json")
        self.threshold = os.path.join(self.dir, "threshold")
        self.pause = os.path.join(self.dir, "pause")
        self.legacy_disable = os.path.join(self.dir, "disable")
        self.log = os.path.join(self.dir, "guard.log")
        self.heartbeat = os.path.join(self.dir, "heartbeat.json")
        self.last_block = os.path.join(self.dir, "last_block.json")
        self.test_override = os.path.join(self.dir, "test_override.json")
        self.t3_glob = os.path.join(home, ".t3", "userdata", "logs", "provider", "events.*")


# ---------------------------------------------------------------- file helpers

def _ensure_dir(paths):
    if not os.path.isdir(paths.dir):
        os.makedirs(paths.dir)


def write_json_atomic(path, obj):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def log(paths, msg):
    try:
        _ensure_dir(paths)
        with open(paths.log, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def iso_to_epoch(s):
    return float(calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")))


# ---------------------------------------------------------------- usage sources

def read_t3(paths):
    """Newest rate_limit_event across the most recently written T3 logs."""
    try:
        files = sorted(glob.glob(paths.t3_glob), key=os.path.getmtime, reverse=True)[:MAX_LOG_FILES]
    except OSError:
        files = []
    best = None
    for path in files:
        try:
            with open(path, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - TAIL_BYTES))
                data = f.read()
        except OSError:
            continue
        for line in reversed(data.split(b"\n")):
            if EVENT_MARK not in line:
                continue
            try:
                obj = json.loads(line[line.index(b": {") + 2:].decode("utf-8"))
                payload = obj["event"]["payload"]  # EVENT_MARK already pins its type
                ts = iso_to_epoch(payload["written_at"])
                info = payload["rate_limit_info"]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if best is None or ts > best["ts"]:
                windows = {}
                for name, w in (info.get("unifiedWindows") or {}).items():
                    if isinstance(w, dict) and w.get("utilization") is not None:
                        windows[name] = (float(w["utilization"]) * 100.0, w.get("resetsAt"))
                best = {
                    "source": "t3",
                    "ts": ts,
                    "windows": windows,
                    "using_overage": bool(info.get("isUsingOverage") or info.get("overageInUse")),
                }
            break  # this file's newest event is all we need from it
    return best


def read_snapshot(paths):
    snap = read_json(paths.snapshot)
    if not isinstance(snap, dict):
        return None
    windows = {}
    for name in ("five_hour", "seven_day"):
        w = snap.get(name)
        if isinstance(w, dict) and w.get("used_percentage") is not None:
            try:
                windows[name] = (float(w["used_percentage"]), w.get("resets_at"))
            except (TypeError, ValueError):
                continue
    try:
        ts = float(snap.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if not windows:
        return None
    return {"source": "statusline", "ts": ts, "windows": windows, "using_overage": False}


# ---------------------------------------------------------------- settings

def get_threshold(paths):
    try:
        with open(paths.threshold) as f:
            value = float(f.read().strip())
    except (OSError, ValueError):
        return DEFAULT_THRESHOLD
    if not (1.0 <= value <= 100.0):
        return DEFAULT_THRESHOLD
    return value


def set_threshold(paths, value):
    value = float(value)
    if not (1.0 <= value <= 100.0):
        raise ValueError("threshold must be between 1 and 100")
    _ensure_dir(paths)
    with open(paths.threshold, "w") as f:
        f.write("%g\n" % value)


def get_pause(paths, now):
    """Return (paused, until). until is None for an open-ended pause."""
    for path in (paths.pause, paths.legacy_disable):
        try:
            with open(path) as f:
                raw = f.read().strip()
        except OSError:
            continue
        if not raw:
            return True, None
        try:
            until = float(raw)
        except ValueError:
            return True, None
        if until > now:
            return True, until
        try:  # expired: clean it up so it can't linger
            os.remove(path)
        except OSError:
            pass
    return False, None


def set_pause(paths, until):
    _ensure_dir(paths)
    with open(paths.pause, "w") as f:
        f.write("" if until is None else "%d\n" % until)
    if os.path.exists(paths.legacy_disable):
        os.remove(paths.legacy_disable)


def clear_pause(paths):
    for path in (paths.pause, paths.legacy_disable):
        if os.path.exists(path):
            os.remove(path)


# ---------------------------------------------------------------- evaluation

def fmt_span(seconds):
    seconds = int(seconds)
    if seconds <= 0:
        return "now"
    d, h, m = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    if d:
        return "%dd%dh" % (d, h)
    if h:
        return "%dh%02dm" % (h, m)
    return "%dm" % max(m, 1)


def evaluate(paths, now=None, override=None):
    now = time.time() if now is None else now
    readings = [r for r in (read_t3(paths), read_snapshot(paths)) if r]
    reading = max(readings, key=lambda r: r["ts"]) if readings else None
    limit = get_threshold(paths)
    paused, paused_until = get_pause(paths, now)
    if override:
        limit = float(override.get("threshold", limit))
        if override.get("ignore_pause"):
            paused, paused_until = False, None

    windows, reasons = [], []
    using_overage = bool(reading and reading["using_overage"])
    if reading:
        for name in sorted(reading["windows"]):
            pct, resets_at = reading["windows"][name]
            resets_at = float(resets_at) if resets_at is not None else None
            expired = resets_at is not None and resets_at <= now
            label = LABELS.get(name, name)
            windows.append({"name": name, "label": label, "used_pct": round(pct, 1),
                            "resets_at": resets_at, "expired": expired})
            if not expired and pct >= limit:
                reasons.append("%s window at %.0f%% (resets in %s)" % (
                    label, pct, fmt_span(resets_at - now) if resets_at else "?"))
        if using_overage and not reasons:
            reasons.append("already using overage / usage credits")

    would_block = bool(reasons)
    # A timed pause lifts the threshold margin, never the stop on paid credits.
    # Only an open-ended pause (Off) lets credits be spent.
    if paused and paused_until is not None and using_overage:
        blocking = True
        reasons = ["already using overage / usage credits (a timed pause doesn't allow paid credits)"]
    else:
        blocking = would_block and not paused
    blocking_resets = [w["resets_at"] for w in windows
                       if not w["expired"] and w["used_pct"] >= limit and w["resets_at"]]
    return {
        "version": VERSION,
        "now": now,
        "threshold": limit,
        "paused": paused,
        "paused_until": paused_until,
        "source": reading["source"] if reading else None,
        "data_ts": reading["ts"] if reading else None,
        "windows": windows,
        "using_overage": using_overage,
        "would_block": would_block,
        "blocking": blocking,
        "reasons": reasons,
        "resume_at": max(blocking_resets) if blocking_resets else None,
        "heartbeat": read_json(paths.heartbeat),
        "last_block": read_json(paths.last_block),
    }


def block_message(status):
    return ("Usage guard: stopping to avoid spending usage credits. " + "; ".join(status["reasons"])
            + ". Threshold %.0f%%. Resumes automatically after the window resets. "
              "To override, use the Usage Guard menu bar app (Pause), or run: "
              "python3 ~/.claude/hooks/usage-guard.py --pause 3600" % status["threshold"])


# ---------------------------------------------------------------- test override

def active_override(paths, hook_input, now):
    """End-to-end tests only: a short-lived override scoped to sessions under one directory.

    test_override.json = {"cwd_prefix": dir, "expires": epoch, "threshold": n,
                          "ignore_pause": bool, "exclude_session": id}
    It can't leak: it needs a matching cwd, expires on its own, and is deleted once expired.
    """
    o = read_json(paths.test_override)
    if not isinstance(o, dict):
        return None
    if float(o.get("expires") or 0) <= now:
        try:
            os.remove(paths.test_override)
        except OSError:
            pass
        return None
    cwd = hook_input.get("cwd") or ""
    prefix = o.get("cwd_prefix") or ""
    if not prefix or not (cwd == prefix or cwd.startswith(prefix.rstrip("/") + "/")):
        return None
    if o.get("exclude_session") and o["exclude_session"] == hook_input.get("session_id"):
        return None
    return o


# ---------------------------------------------------------------- entry points

def run_hook(paths, stdin_text, now=None):
    """Return the hook's stdout text ('' to allow)."""
    now = time.time() if now is None else now
    try:
        hook_input = json.loads(stdin_text) if stdin_text.strip() else {}
        if not isinstance(hook_input, dict):
            hook_input = {}
    except ValueError:
        hook_input = {}
    override = active_override(paths, hook_input, now)
    status = evaluate(paths, now, override)
    decision = "block" if status["blocking"] else ("allow-paused" if status["would_block"] else "allow")
    beat = {"ts": now, "event": hook_input.get("hook_event_name"),
            "session_id": hook_input.get("session_id"), "cwd": hook_input.get("cwd"),
            "decision": decision, "source": status["source"], "test_override": bool(override)}
    try:
        _ensure_dir(paths)
        write_json_atomic(paths.heartbeat, beat)
    except OSError:
        pass
    if not status["blocking"]:
        return ""
    message = block_message(status)
    if not override:  # test blocks must not show up as real stops in the app
        try:
            write_json_atomic(paths.last_block, dict(beat, reasons=status["reasons"]))
        except OSError:
            pass
    log(paths, "%s %s %s" % ("BLOCK[test]" if override else "BLOCK", beat["event"], message))
    return json.dumps({"continue": False, "stopReason": message})


def run_cli(paths, argv, now=None):
    now = time.time() if now is None else now
    cmd = argv[0]
    if cmd == "--status":
        return json.dumps(evaluate(paths, now))
    if cmd == "--resume":
        clear_pause(paths)
        log(paths, "RESUME")
        return json.dumps(evaluate(paths, now))
    if cmd == "--pause":
        arg = argv[1] if len(argv) > 1 else "3600"
        if arg == "forever":
            until = None
        elif arg == "reset":
            status = evaluate(paths, now)
            resets = [w["resets_at"] for w in status["windows"] if w["resets_at"] and not w["expired"]]
            target = status["resume_at"] or (min(resets) if resets else None)
            until = target if target else now + 3600
        else:
            until = now + float(arg)
        set_pause(paths, until)
        log(paths, "PAUSE until %s" % ("forever" if until is None else time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(until))))
        return json.dumps(evaluate(paths, now))
    if cmd == "--threshold":
        set_threshold(paths, argv[1])
        log(paths, "THRESHOLD %s" % argv[1])
        return json.dumps(evaluate(paths, now))
    raise SystemExit("unknown command: %s" % cmd)


def main(argv):
    paths = Paths()
    if argv:
        print(run_cli(paths, argv))
        return 0
    try:
        out = run_hook(paths, sys.stdin.read())
    except Exception as e:  # fail open
        log(paths, "error: %r" % (e,))
        return 0
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
