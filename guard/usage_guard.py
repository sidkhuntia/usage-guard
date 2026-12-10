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
  --session SID --set no_credits on|off | budget N|off | exempt on|off | clear
                           per-chat rules (see below)

Per-chat rules, stored in ~/.claude/usage-guard/sessions/<session_id>.json and set from
inside a chat with `!guard ...` (see HELP_TEXT) or from the app:
  no_credits  stop the chat while either window is at or above no_credit_threshold
              (default 98) or overage is in use, even when the global guard is paused/Off
  budget_usd  stop the chat once its estimated cost (subagents included) reaches it
  exempt      the chat ignores the global guard (its own rules still apply)
Rules belong to one session_id: a forked chat is a new session and starts without them.

State lives in ~/.claude/usage-guard/: threshold, pause (or legacy `disable`),
guard.log, heartbeat.json, last_block.json, snapshot.json.
The hook fails open: any internal error allows the action and is logged.
Compatible with the macOS system Python (3.9).
"""
import calendar
import contextlib
import glob
import json
import os
import re
import sys
import time

try:
    import fcntl
except ImportError:  # not on Windows; the guard is macOS-only, but fail open
    fcntl = None

VERSION = 3
DEFAULT_THRESHOLD = 95.0
DEFAULT_NO_CREDIT_THRESHOLD = 98.0
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
SESSION_LIST_DAYS = 7
SESSION_LIST_MAX = 20
SESSION_REFRESH_SECONDS = 24 * 3600
LOCK_WAIT_SECONDS = 2.0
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
        self.no_credit_threshold = os.path.join(self.dir, "no_credit_threshold")
        self.default_rules = os.path.join(self.dir, "default_rules.json")
        self.sessions = os.path.join(self.dir, "sessions")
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


def read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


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


# ---------------------------------------------------------------- prices and cost

# USD per million tokens, fitted by least squares from Claude Code's own
# `modelUsage[model].costUSD` samples (costBasis "list"; 18 real `claude -p` runs, residuals < 0.01%).
# Fields: input, output, cache write 5m, cache write 1h, cache read.
# 1h writes and reads were observed directly; 5m writes never appeared in the samples
# (current Claude Code writes 1h), so 5m is the assumed 1.25x input. Cache-read ratios differ
# by model (haiku 0.1x input, sonnet/opus 0.05x), so all five are stored.
PRICES = {
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "c5": 0.125, "c1": 0.20, "cr": 0.01},
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00, "c5": 2.50, "c1": 4.00, "cr": 0.10},
    "claude-opus-5-5": {"in": 4.00, "out": 20.00, "c5": 5.00, "c1": 8.00, "cr": 0.20},
}
FAST_MULTIPLIER = 2.0          # usage.speed == "fast"; assumed, not fitted (no fast samples yet)
WEB_SEARCH_USD = 0.01          # per request; assumed
SKIP_MODELS = ("<synthetic>",)


def most_expensive_price():
    return max(PRICES.values(), key=lambda p: p["in"] + p["out"])


def price_for(model):
    """Return (price dict, known). Longest matching prefix; unknown -> most expensive known model."""
    best = None
    for prefix in PRICES:
        if model.startswith(prefix) and (best is None or len(prefix) > len(best)):
            best = prefix
    if best:
        return PRICES[best], True
    return most_expensive_price(), False


def usage_cost(model, usage):
    """Estimated USD for one assistant message's usage block. Returns (cost, known_model)."""
    price, known = price_for(model)

    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
    cc = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else None
    if cc:
        c5, c1 = num(cc.get("ephemeral_5m_input_tokens")), num(cc.get("ephemeral_1h_input_tokens"))
    else:  # no breakdown: treat all as the cheaper 5m write, then correct below if there is a total
        c5, c1 = num(usage.get("cache_creation_input_tokens")), 0.0
    total = num(usage.get("cache_creation_input_tokens"))
    if cc and total > c5 + c1:
        c5 += total - c5 - c1
    tokens_usd = (num(usage.get("input_tokens")) * price["in"] + c5 * price["c5"] + c1 * price["c1"]
                  + num(usage.get("cache_read_input_tokens")) * price["cr"]
                  + num(usage.get("output_tokens")) * price["out"]) / 1e6
    if usage.get("speed") == "fast":
        tokens_usd *= FAST_MULTIPLIER
    stu = usage.get("server_tool_use")
    searches = num(stu.get("web_search_requests")) if isinstance(stu, dict) else 0.0
    return tokens_usd + searches * WEB_SEARCH_USD, known


# ---------------------------------------------------------------- per-chat state

def valid_session_id(sid):
    return isinstance(sid, str) and bool(SESSION_ID_RE.match(sid))


def session_path(paths, sid):
    return os.path.join(paths.sessions, sid + ".json")


def new_rules():
    return {"no_credits": False, "budget_usd": None, "exempt": False}


def default_rules(paths):
    rules = new_rules()
    d = read_json(paths.default_rules)
    if isinstance(d, dict):
        rules["no_credits"] = bool(d.get("no_credits"))
        rules["exempt"] = bool(d.get("exempt"))
        b = d.get("budget_usd")
        if isinstance(b, (int, float)) and not isinstance(b, bool) and b > 0:
            rules["budget_usd"] = float(b)
    return rules


def new_session(paths, sid, now):
    return {"session_id": sid, "title": None, "first_prompt": None, "cwd": None,
            "transcript_path": None, "first_seen": now, "last_seen": now,
            "rules": default_rules(paths),
            "meter": {"files": {}, "cost_usd": 0.0, "by_model": {}, "unknown_models": []}}


def load_session(paths, sid, now):
    st = read_json(session_path(paths, sid))
    if not isinstance(st, dict) or not isinstance(st.get("rules"), dict) \
            or not isinstance(st.get("meter"), dict) or not isinstance(st["meter"].get("files"), dict):
        return new_session(paths, sid, now)
    rules = new_rules()
    rules.update({k: st["rules"][k] for k in rules if k in st["rules"]})
    st["rules"] = rules
    st["meter"].setdefault("cost_usd", 0.0)
    st["meter"].setdefault("by_model", {})
    st["meter"].setdefault("unknown_models", [])
    return st


def save_session(paths, st):
    try:
        os.makedirs(paths.sessions, exist_ok=True)
        write_json_atomic(session_path(paths, st["session_id"]), st)
    except OSError:
        pass


@contextlib.contextmanager
def session_lock(paths, sid):
    """Exclusive per-chat lock (parallel tool calls run hooks concurrently).
    Yields True when held, False after LOCK_WAIT_SECONDS (callers then skip writes)."""
    f = None
    held = False
    try:
        if fcntl is not None:
            os.makedirs(paths.sessions, exist_ok=True)
            f = open(os.path.join(paths.sessions, sid + ".lock"), "a")
            deadline = time.time() + LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = True
                    break
                except (IOError, OSError):
                    if time.time() >= deadline:
                        break
                    time.sleep(0.01)
    except OSError:
        pass
    try:
        yield held
    finally:
        if f is not None:
            try:
                if held:
                    fcntl.flock(f, fcntl.LOCK_UN)
                f.close()
            except OSError:
                pass


def transcript_files(transcript_path):
    """Main transcript plus its subagent transcripts."""
    files = [transcript_path]
    if transcript_path.endswith(".jsonl"):
        files += sorted(glob.glob(os.path.join(transcript_path[:-6], "subagents", "agent-*.jsonl")))
    return files


def meter_file(entry, path, models_cost):
    """Advance one transcript's meter. entry = {"offset": n, "msgs": {id: [cost, model]}}."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    if entry["offset"] > size:  # truncated or rewritten: start over for this file
        entry["offset"], entry["msgs"] = 0, {}
    if entry["offset"] == size:
        return
    try:
        with open(path, "rb") as f:
            f.seek(entry["offset"])
            data = f.read()
    except OSError:
        return
    end = data.rfind(b"\n")
    if end < 0:  # only a partial line so far
        return
    entry["offset"] += end + 1
    for line in data[:end].split(b"\n"):
        if b'"usage"' not in line:
            continue
        try:
            obj = json.loads(line.decode("utf-8"))
            msg = obj["message"]
            usage, mid, model = msg["usage"], msg["id"], msg.get("model") or ""
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if obj.get("type") != "assistant" or not isinstance(usage, dict) or not mid \
                or model in SKIP_MODELS:
            continue
        cost, known = models_cost(model, usage)
        entry["msgs"][mid] = [cost, model, known]  # replace, never add: ids repeat per content block


def update_meter(paths, st, now):
    """Bring st's meter up to date from its transcript(s). Returns True when anything changed."""
    tp = st.get("transcript_path")
    if not tp:
        return False
    before = json.dumps(st["meter"], sort_keys=True)
    meter = st["meter"]
    live = transcript_files(tp)
    for path in live:
        entry = meter["files"].setdefault(path, {"offset": 0, "msgs": {}})
        meter_file(entry, path, usage_cost)
    total, by_model, unknown = 0.0, {}, set(meter.get("unknown_models") or [])
    for entry in meter["files"].values():
        for cost, model, known in entry["msgs"].values():
            total += cost
            by_model[model] = by_model.get(model, 0.0) + cost
            if not known:
                unknown.add(model)
    new_unknown = sorted(unknown - set(meter.get("unknown_models") or []))
    if new_unknown:
        log(paths, "unknown model(s) %s priced at the most expensive known model" % ", ".join(new_unknown))
    meter["cost_usd"] = round(total, 6)
    meter["by_model"] = dict((k, round(v, 6)) for k, v in by_model.items())
    meter["unknown_models"] = sorted(unknown)
    return before != json.dumps(meter, sort_keys=True)


def fill_identity(st, hook_input, now):
    st["last_seen"] = now
    for key in ("cwd", "transcript_path"):
        if hook_input.get(key) and isinstance(hook_input[key], str):
            st[key] = hook_input[key]
    prompt = hook_input.get("prompt")
    if not st.get("first_prompt") and isinstance(prompt, str) and prompt.strip() \
            and not is_guard_command(prompt):
        st["first_prompt"] = " ".join(prompt.split())[:80]
    read_title(st)


def read_title(st):
    tp = st.get("transcript_path")
    if not tp or not tp.endswith(".jsonl"):
        return
    t = read_json(os.path.join(tp[:-6], "custom-title.json"))
    title = t if isinstance(t, str) else (t.get("title") or t.get("customTitle")) if isinstance(t, dict) else None
    if isinstance(title, str) and title.strip():
        st["title"] = title.strip()[:80]


# ---------------------------------------------------------------- chat decision

def get_no_credit_threshold(paths):
    try:
        with open(paths.no_credit_threshold) as f:
            value = float(f.read().strip())
    except (OSError, ValueError):
        return DEFAULT_NO_CREDIT_THRESHOLD
    return value if 1.0 <= value <= 100.0 else DEFAULT_NO_CREDIT_THRESHOLD


def chat_block_reason(paths, st, status, override=None):
    """Why this chat's own rules stop it right now, or None. Independent of pause/Off/exempt."""
    rules = st["rules"]
    limit = get_no_credit_threshold(paths)
    budget = rules.get("budget_usd")
    if override:
        limit = float(override.get("no_credit_threshold", limit))
        ob = override.get("budget_usd")
        if ob is not None and (budget is None or float(ob) < budget):
            budget = float(ob)
    cost = st["meter"]["cost_usd"]
    if budget is not None and cost >= budget:
        return "chat budget reached: $%.2f spent of $%.2f" % (cost, budget)
    if rules.get("no_credits"):
        for w in status["windows"]:
            if not w["expired"] and w["used_pct"] >= limit:
                return "no-credits: %s window at %.0f%% (limit %.0f%%)" % (w["label"], w["used_pct"], limit)
        if status["using_overage"]:
            return "no-credits: already using overage / usage credits"
    return None


# ---------------------------------------------------------------- !guard commands

HELP_TEXT = ("Usage guard commands for this chat:\n"
             "  !guard                      status\n"
             "  !guard no-credits [on|off]  stop at 98% of the 5h/7d windows, even when the guard is paused/Off\n"
             "  !guard budget <5|$5|5.50|off>  stop when this chat's estimated cost reaches the amount\n"
             "  !guard exempt [on|off]      ignore the global guard (chat rules still apply)\n"
             "  !guard clear                remove this chat's rules\n"
             "  !guard help                 this text\n"
             "Rules belong to this session id; a forked chat starts without them.")


def is_guard_command(prompt):
    p = prompt.strip()
    return p == "!guard" or (p.startswith("!guard") and p[6:7].isspace())


def parse_toggle(args, current):
    """[] -> flip; on/off/true/false/yes/no/1/0 -> value; else None."""
    if not args:
        return not current
    v = args[0].lower()
    if v in ("on", "true", "yes", "1"):
        return True
    if v in ("off", "false", "no", "0"):
        return False
    return None


def parse_budget(text):
    t = text.strip().lstrip("$").lower()
    if t in ("off", "none", "clear"):
        return "off"
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v == v and 0 < v < 1e6 else None  # rejects nan, <=0, absurd


def describe_rules(rules):
    parts = []
    if rules["no_credits"]:
        parts.append("no-credits")
    if rules["budget_usd"] is not None:
        parts.append("budget $%.2f" % rules["budget_usd"])
    if rules["exempt"]:
        parts.append("exempt")
    return ", ".join(parts) if parts else "none"


def status_line(st, status):
    cost = st["meter"]["cost_usd"]
    wins = " ".join("%s %.0f%%" % (w["label"], w["used_pct"]) for w in status["windows"] if not w["expired"])
    return "chat cost $%.2f | rules: %s | %s" % (cost, describe_rules(st["rules"]), wins or "no usage data")


def apply_rule_change(rules, key, value):
    """Shared by `!guard` and the CLI. key: no_credits|budget|exempt|clear. Raises ValueError."""
    if key == "clear":
        rules.update(new_rules())
    elif key == "no_credits":
        rules["no_credits"] = bool(value)
    elif key == "exempt":
        rules["exempt"] = bool(value)
    elif key == "budget":
        if value == "off" or value is None:
            rules["budget_usd"] = None
        else:
            b = parse_budget(str(value))
            if b is None or b == "off":
                raise ValueError("budget must be a positive number or off")
            rules["budget_usd"] = b
    else:
        raise ValueError("unknown rule: %s" % key)


def handle_command(prompt, st, status):
    """Run `!guard ...` against st (mutating its rules). Returns the reply text."""
    words = prompt.strip().split()[1:]
    cmd = words[0].lower().replace("_", "-") if words else "status"
    args = words[1:]
    try:
        if cmd in ("status", "show"):
            return "Usage guard: " + status_line(st, status)
        if cmd == "help":
            return HELP_TEXT
        if cmd == "clear":
            apply_rule_change(st["rules"], "clear", None)
            return "Usage guard: this chat's rules cleared."
        if cmd in ("no-credits", "nocredits", "no-credit"):
            v = parse_toggle(args, st["rules"]["no_credits"])
            if v is None:
                return "Usage: !guard no-credits [on|off]"
            apply_rule_change(st["rules"], "no_credits", v)
            return "Usage guard: no-credits %s. %s" % ("on" if v else "off", status_line(st, status))
        if cmd == "exempt":
            v = parse_toggle(args, st["rules"]["exempt"])
            if v is None:
                return "Usage: !guard exempt [on|off]"
            apply_rule_change(st["rules"], "exempt", v)
            return "Usage guard: exempt %s. %s" % ("on" if v else "off", status_line(st, status))
        if cmd == "budget":
            if len(args) != 1 or parse_budget(args[0]) is None:
                return "Usage: !guard budget <5|$5|5.50|off>"
            apply_rule_change(st["rules"], "budget", args[0])
            return "Usage guard: budget %s. %s" % (
                "off" if st["rules"]["budget_usd"] is None else "$%.2f" % st["rules"]["budget_usd"],
                status_line(st, status))
    except ValueError as e:
        return "Usage guard: %s" % e
    return "Unknown !guard command '%s'. Try !guard help." % cmd


# ---------------------------------------------------------------- entry points

def chat_block_message(reason):
    return ("Usage guard: stopping this chat, %s. Change it with `!guard` in this chat "
            "(e.g. `!guard budget off`) or in the Usage Guard app." % reason)


def chat_step(paths, hook_input, status, now):
    """Per-chat part of the hook. Returns (state or None, command reply or None)."""
    sid = hook_input.get("session_id")
    if not valid_session_id(sid):
        return None, None
    prompt = hook_input.get("prompt") if hook_input.get("hook_event_name") == "UserPromptSubmit" else None
    command = isinstance(prompt, str) and is_guard_command(prompt)
    with session_lock(paths, sid) as held:
        st = load_session(paths, sid, now)
        prev_seen = st["last_seen"]
        fresh = not os.path.exists(session_path(paths, sid))
        before = json.dumps(dict(st, last_seen=0), sort_keys=True)
        fill_identity(st, hook_input, now)
        update_meter(paths, st, now)
        reply = None
        if command:
            if held:
                reply = handle_command(prompt, st, status)
            else:
                reply = "Usage guard: busy, try again in a moment."
        changed = fresh or now - prev_seen >= 30 \
            or before != json.dumps(dict(st, last_seen=0), sort_keys=True)
        if held and changed:
            save_session(paths, st)
    return st, reply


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
    st, reply = None, None
    try:
        st, reply = chat_step(paths, hook_input, status, now)
    except Exception as e:  # chat rules fail open; the global guard still applies
        log(paths, "chat error: %r" % (e,))
    exempt = bool(st and st["rules"]["exempt"])
    chat_reason = chat_block_reason(paths, st, status, override) if st else None
    if reply is not None:
        decision, scope = "command", "chat"
    elif chat_reason:
        decision, scope = "block", "chat"
    elif status["blocking"] and not exempt:
        decision, scope = "block", "global"
    elif status["would_block"] and not exempt:
        decision, scope = "allow-paused", "global"
    else:
        decision, scope = "allow", None
    beat = {"ts": now, "event": hook_input.get("hook_event_name"),
            "session_id": hook_input.get("session_id"), "cwd": hook_input.get("cwd"),
            "decision": decision, "scope": scope, "source": status["source"],
            "test_override": bool(override)}
    try:
        _ensure_dir(paths)
        write_json_atomic(paths.heartbeat, beat)
    except OSError:
        pass
    if reply is not None:  # the prompt is erased: it never reaches the model
        return json.dumps({"decision": "block", "reason": reply})
    if decision != "block":
        return ""
    reasons = [chat_reason] if scope == "chat" else status["reasons"]
    message = chat_block_message(chat_reason) if scope == "chat" else block_message(status)
    if not override:  # test blocks must not show up as real stops in the app
        try:
            write_json_atomic(paths.last_block, dict(beat, reasons=reasons,
                                                     title=(st or {}).get("title") if scope == "chat" else None))
        except OSError:
            pass
    log(paths, "%s %s %s" % ("BLOCK[test]" if override else "BLOCK", beat["event"], message))
    return json.dumps({"continue": False, "stopReason": message})


def session_summary(paths, st, status):
    reason = chat_block_reason(paths, st, status)
    return {"session_id": st["session_id"], "title": st.get("title"), "first_prompt": st.get("first_prompt"),
            "cwd": st.get("cwd"), "cost_usd": st["meter"]["cost_usd"], "rules": st["rules"],
            "first_seen": st.get("first_seen"), "last_seen": st.get("last_seen"),
            "blocked": bool(reason), "block_reason": reason}


def list_sessions(paths, status, now):
    found = []
    for path in glob.glob(os.path.join(paths.sessions, "*.json")):
        sid = os.path.basename(path)[:-5]
        st = read_json(path)
        if not valid_session_id(sid) or not isinstance(st, dict) or not isinstance(st.get("last_seen"), (int, float)):
            continue
        if st["last_seen"] >= now - SESSION_LIST_DAYS * 86400:
            found.append((st["last_seen"], sid))
    found.sort(reverse=True)
    out = []
    for last_seen, sid in found[:SESSION_LIST_MAX]:
        try:
            with session_lock(paths, sid) as held:
                st = load_session(paths, sid, now)
                if last_seen >= now - SESSION_REFRESH_SECONDS:
                    read_title(st)
                    if update_meter(paths, st, now) and held:
                        save_session(paths, st)
                out.append(session_summary(paths, st, status))
        except Exception as e:
            log(paths, "list error %s: %r" % (sid, e))
    return out


def full_status(paths, now):
    status = evaluate(paths, now)
    status["sessions"] = list_sessions(paths, status, now)
    return status


def run_cli(paths, argv, now=None):
    now = time.time() if now is None else now
    cmd = argv[0]
    if cmd == "--status":
        return json.dumps(full_status(paths, now))
    if cmd == "--session":
        if len(argv) < 3 or argv[2] != "--set" or not valid_session_id(argv[1]):
            raise SystemExit("usage: --session SID --set no_credits on|off | budget N|off | exempt on|off | clear")
        sid, key, rest = argv[1], (argv[3] if len(argv) > 3 else ""), argv[4:]
        key = key.replace("-", "_")
        try:
            if key == "clear":
                value = None
            elif key in ("no_credits", "exempt"):
                value = parse_toggle(rest, False) if rest else None
                if value is None:
                    raise ValueError("%s needs on|off" % key)
            elif key == "budget":
                if len(rest) != 1:
                    raise ValueError("budget needs a number or off")
                value = rest[0]
            else:
                raise ValueError("unknown rule: %s" % key)
            with session_lock(paths, sid):
                st = load_session(paths, sid, now)
                apply_rule_change(st["rules"], key, value)
                save_session(paths, st)
        except ValueError as e:
            raise SystemExit(str(e))
        log(paths, "SESSION %s set %s %s" % (sid, key, " ".join(rest)))
        return json.dumps(full_status(paths, now))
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
