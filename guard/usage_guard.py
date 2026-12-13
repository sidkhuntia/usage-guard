#!/usr/bin/env python3
"""Usage guard: stop Claude Code before it spends paid usage credits.

Hook mode (no arguments): installed on UserPromptSubmit, PreToolUse and
PostToolBatch. Reads the freshest 5h / 7d plan usage and, at or above a window's
stop percentage, once a window is exhausted or overage is in use, or (strict mode)
when the reading is missing/partial/stale/invalid, prints {"continue": false, ...}.

Usage sources, freshest wins:
  t3          T3 Code provider logs: the SDK's `rate_limit_event`.
  statusline  ~/.claude/usage-guard/snapshot.json, written by the statusline.

CLI (used by the menu bar app):
  --status                 print the current state as JSON
  --pause SECONDS|reset    pause blocking for SECONDS, or until the blocking window resets
  --pause forever          pause with no end (shown as a warning)
  --resume                 remove any pause
  --five-hour PERCENT      stop percentage for the 5h window (default 95)
  --seven-day PERCENT      stop percentage for the 7d window (default 95)
  --threshold PERCENT      legacy: set both stop percentages
  --credits allow|block    may Claude spend paid credits? (default block)
  --strict on|off          block when usage data is missing/partial/stale/invalid/expired
                           or the guard hits an internal error (default on)
                           (policy flags can be combined in one call)
  --session SID --set no_credits on|off | budget N|off | exempt on|off | clear
                           per-chat rules (see below)

Per-chat rules, stored in ~/.claude/usage-guard/sessions/<session_id>.json and set from
inside a chat with `!guard ...` (see HELP_TEXT) or from the app:
  no_credits  stop the chat while either window is at or above no_credit_threshold
              (default 98) or overage is in use, even when the global guard is paused/Off
  budget_usd  stop the chat once its estimated API-price cost (subagents included) reaches it;
              an estimate from token counts, not your bill (subscription usage is not charged per token)
  exempt      skip early percentage stops only (protection and chat rules still apply)
Rules belong to one session_id: a forked chat is a new session and starts without them.

Policy (what to stop on) lives in
~/.claude/usage-guard/providers/claude/accounts/default/policy.json. Without that file the
legacy ~/.claude/usage-guard/threshold seeds both percentages; credits default to block and
strict to on. Pause / Off / exempt relax the early percentages ONLY. They never lift a
strict data stop or the credit stop (an active window at >=100% or reported overage while
credits are blocked). Per-chat no-credits is stricter than a global `--credits allow`.
Other state in ~/.claude/usage-guard/: pause (or legacy `disable`), guard.log, heartbeat.json,
last_block.json, snapshot.json.
Strict (default): any internal error or unreliable reading stops the action and is logged;
`--strict off` and `!guard` still work. With strict off the hook fails open.
Compatible with the macOS system Python (3.9).
"""
import calendar
import contextlib
import glob
import json
import os
import re
import shlex
import sys
import time

try:
    import fcntl
except ImportError:  # not on Windows; the guard is macOS-only, but fail open
    fcntl = None

VERSION = 4
DEFAULT_THRESHOLD = 95.0
PROVIDER = "claude"
ACCOUNT_ID = "default"
STALE_SECONDS = 15 * 60       # strict: a reading older than this is stale
FUTURE_SKEW_SECONDS = 300     # a reading dated further ahead than this is invalid
REQUIRED_WINDOWS = ("five_hour", "seven_day")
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
        self.threshold = os.path.join(self.dir, "threshold")  # legacy: seeds the policy when it has none
        self.account_dir = os.path.join(self.dir, "providers", PROVIDER, "accounts", ACCOUNT_ID)
        self.policy = os.path.join(self.account_dir, "policy.json")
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

def finite_number(v):
    """A finite, non-bool number from a number or numeric string, else None."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def parse_window(name, used, scale, resets, invalid):
    """(percent, resets_at or None) for one window, or None if unusable.
    Problems are appended to `invalid` as (window name, message)."""
    label = LABELS.get(name, name)
    pct = finite_number(used)
    if pct is None or pct < 0:
        invalid.append((name, "%s usage value is invalid" % label))
        return None
    reset_at = None
    if resets is not None:
        reset_at = finite_number(resets)
        if reset_at is None:
            invalid.append((name, "%s reset time is invalid" % label))
    return pct * scale, reset_at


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
                if not isinstance(info, dict):
                    raise TypeError("rate_limit_info is not an object")
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if best is None or ts > best["ts"]:
                windows, invalid = {}, []
                unified = info.get("unifiedWindows")
                for name, w in (unified.items() if isinstance(unified, dict) else ()):
                    if not isinstance(w, dict):
                        if name in REQUIRED_WINDOWS:
                            invalid.append((name, "%s window entry is invalid" % LABELS[name]))
                        continue
                    if w.get("utilization") is None:
                        continue
                    parsed = parse_window(name, w["utilization"], 100.0, w.get("resetsAt"), invalid)
                    if parsed:
                        windows[name] = parsed
                best = {
                    "source": "t3",
                    "ts": ts,
                    "windows": windows,
                    "invalid": invalid,
                    "using_overage": bool(info.get("isUsingOverage") or info.get("overageInUse")),
                }
            break  # this file's newest event is all we need from it
    return best


def read_snapshot(paths):
    """The statusline snapshot, None when there is none. A snapshot that exists but is
    unreadable comes back as an invalid reading (ts 0, so any valid reading outranks it)."""
    if not os.path.exists(paths.snapshot):
        return None
    snap = read_json(paths.snapshot)
    if not isinstance(snap, dict):
        return {"source": "statusline", "ts": 0.0, "windows": {}, "using_overage": False,
                "invalid": [(None, "statusline snapshot is unreadable")]}
    windows, invalid = {}, []
    for name in REQUIRED_WINDOWS:
        w = snap.get(name)
        if w is None:
            continue
        if not isinstance(w, dict):
            invalid.append((name, "%s window entry is invalid" % LABELS[name]))
            continue
        if w.get("used_percentage") is None:
            continue
        parsed = parse_window(name, w["used_percentage"], 1.0, w.get("resets_at"), invalid)
        if parsed:
            windows[name] = parsed
    ts = finite_number(snap.get("ts") or 0)
    if ts is None:
        ts = 0.0
        invalid.append((None, "statusline snapshot has an invalid timestamp"))
    if not windows and not invalid:
        return None
    return {"source": "statusline", "ts": ts, "windows": windows, "using_overage": False,
            "invalid": invalid}


def load_reading(paths, now):
    """(freshest usable reading or None, [problems with reading the sources]). Never raises."""
    readings, problems = [], []
    for label, reader in (("T3 logs", read_t3), ("statusline snapshot", read_snapshot)):
        try:
            r = reader(paths)
        except Exception as e:  # a crashing reader must not look like "all clear"
            log(paths, "reading %s failed: %r" % (label, e))
            problems.append("could not read usage from the %s (%s)" % (label, type(e).__name__))
            continue
        if r:
            readings.append(r)
    usable = [r for r in readings if r["ts"] <= now + FUTURE_SKEW_SECONDS]
    if readings and not usable:
        problems.append("usage reading is dated in the future")
    return (max(usable, key=lambda r: r["ts"]) if usable else None), problems


def reading_issues(reading, problems, now):
    """Human-readable reasons the data can't be trusted (empty = reliable)."""
    issues = list(problems)
    if reading is None:
        if not issues:
            issues.append("no usage reading available")
        return issues
    invalid = reading.get("invalid") or []
    bad = set(n for n, _ in invalid if n)
    issues += [msg for _, msg in invalid]
    if not reading["ts"]:
        issues.append("usage reading has no timestamp")
    elif now - reading["ts"] > STALE_SECONDS:
        issues.append("usage reading is stale (updated %s ago)" % fmt_span(now - reading["ts"]))
    for name in REQUIRED_WINDOWS:
        label = LABELS[name]
        if name in bad:
            continue
        if name not in reading["windows"]:
            issues.append("%s window missing from the reading" % label)
            continue
        resets_at = reading["windows"][name][1]
        if resets_at is None:
            issues.append("%s reset time missing" % label)
        elif resets_at <= now:
            issues.append("%s reading expired (window reset %s ago)" % (label, fmt_span(now - resets_at)))
    return issues


# ---------------------------------------------------------------- settings

def valid_percent(value):
    """A stop percentage in [1, 100] as float, else None."""
    v = finite_number(value)
    return v if v is not None and 1.0 <= v <= 100.0 else None


def get_threshold(paths):
    """Legacy global threshold file; seeds the policy percentages when there is no policy."""
    try:
        with open(paths.threshold) as f:
            value = float(f.read().strip())
    except (OSError, ValueError):
        return DEFAULT_THRESHOLD
    return valid_percent(value) or DEFAULT_THRESHOLD


def load_policy(paths):
    """Effective policy. Each field falls back on its own, always toward the protective side:
    percentages -> legacy threshold file -> 95, credits -> block, strict -> on.
    A missing, corrupt or hand-edited file can never switch protection off."""
    stored = read_json(paths.policy)
    if not isinstance(stored, dict):
        stored = {}
    legacy = get_threshold(paths)
    return {
        "five_hour_threshold": valid_percent(stored.get("five_hour_threshold")) or legacy,
        "seven_day_threshold": valid_percent(stored.get("seven_day_threshold")) or legacy,
        "credits_allowed": stored.get("credits_allowed") is True,
        "strict": stored.get("strict") is not False,
    }


def save_policy(paths, policy):
    os.makedirs(paths.account_dir, exist_ok=True)
    out = {"version": 1, "provider": PROVIDER, "account_id": ACCOUNT_ID}
    out.update((k, policy[k]) for k in ("five_hour_threshold", "seven_day_threshold",
                                        "credits_allowed", "strict"))
    write_json_atomic(paths.policy, out)


def update_policy(paths, five_hour=None, seven_day=None, credits_allowed=None, strict=None):
    """Validate every given field, then write them all (or none). Raises ValueError."""
    policy = load_policy(paths)
    for key, value in (("five_hour_threshold", five_hour), ("seven_day_threshold", seven_day)):
        if value is not None:
            v = valid_percent(value)
            if v is None:
                raise ValueError("threshold must be a number between 1 and 100")
            policy[key] = v
    if credits_allowed is not None:
        policy["credits_allowed"] = bool(credits_allowed)
    if strict is not None:
        policy["strict"] = bool(strict)
    save_policy(paths, policy)
    return policy


def set_threshold(paths, value):
    """Legacy: one percentage for both windows."""
    update_policy(paths, five_hour=value, seven_day=value)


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


def window_limit(name, five_limit, seven_limit):
    if name.startswith("five_hour"):
        return five_limit
    if name.startswith("seven_day"):
        return seven_limit
    return min(five_limit, seven_limit)  # a window we don't know: the stricter of the two


def evaluate(paths, now=None, override=None):
    """The guard's whole decision. Never raises: if the evaluation itself breaks, the status says
    so (data_issue) and strict mode treats that like any other unreliable reading."""
    now = time.time() if now is None else now
    try:
        return _evaluate(paths, now, override, None)
    except Exception as e:
        log(paths, "evaluate error: %r" % (e,))
        return _evaluate(paths, now, override, "guard error (%s)" % type(e).__name__)


def _evaluate(paths, now, override, failure):
    policy = load_policy(paths)
    five_limit, seven_limit = policy["five_hour_threshold"], policy["seven_day_threshold"]
    credits_allowed, strict = policy["credits_allowed"], policy["strict"]
    paused, paused_until = get_pause(paths, now)
    if override:
        if "threshold" in override:
            five_limit = seven_limit = float(override["threshold"])
        five_limit = float(override.get("five_hour_threshold", five_limit))
        seven_limit = float(override.get("seven_day_threshold", seven_limit))
        credits_allowed = bool(override.get("credits_allowed", credits_allowed))
        strict = bool(override.get("strict", strict))
        if override.get("ignore_pause"):
            paused, paused_until = False, None

    if failure:
        reading, problems = None, [failure]
    else:
        reading, problems = load_reading(paths, now)
    issues = reading_issues(reading, problems, now)
    data_issue = "; ".join(issues) if issues else None
    data_stop = bool(issues) and strict

    windows, early, exhausted, early_resets, exhausted_resets = [], [], [], [], []
    using_overage = bool(reading and reading["using_overage"])
    if reading:
        for name in sorted(reading["windows"]):
            pct, resets_at = reading["windows"][name]
            expired = resets_at is not None and resets_at <= now
            label = LABELS.get(name, name)
            limit = window_limit(name, five_limit, seven_limit)
            windows.append({"name": name, "label": label, "used_pct": round(pct, 1),
                            "threshold": limit, "resets_at": resets_at, "expired": expired})
            if expired:
                continue
            if pct >= limit:
                early.append("%s window at %.0f%% (resets in %s)" % (
                    label, pct, fmt_span(resets_at - now) if resets_at else "?"))
                if resets_at:
                    early_resets.append(resets_at)
            if pct >= 100.0:  # raw value decides, not the rounded report
                exhausted.append(label)
                if resets_at:
                    exhausted_resets.append(resets_at)

    # What no pause, Off or exempt lifts: unreliable data (strict) and the stop on paid credits.
    protection = []
    if data_stop:
        protection.append("usage data unreliable: %s" % data_issue)
    credit_stop = False
    if not credits_allowed and (using_overage or exhausted):
        credit_stop = True
        reason = "already using overage / usage credits" if using_overage else "plan window exhausted"
        if paused:
            reason += " (a timed pause doesn't allow paid credits)" if paused_until is not None \
                else " (Off doesn't allow paid credits)"
        protection.append(reason)
    protection_blocking = data_stop or credit_stop
    early_hit = bool(early)
    blocking_resets = early_resets + (exhausted_resets if credit_stop else [])
    return {
        "version": VERSION,
        "now": now,
        "provider": PROVIDER,
        "account_id": ACCOUNT_ID,
        "threshold": min(five_limit, seven_limit),  # legacy single value
        "five_hour_threshold": five_limit,
        "seven_day_threshold": seven_limit,
        "credits_allowed": credits_allowed,
        "strict": strict,
        "paused": paused,
        "paused_until": paused_until,
        "source": reading["source"] if reading else None,
        "data_ts": reading["ts"] if reading else None,
        "data_issue": data_issue,
        # Permit only a deliberate bootstrap prompt, never a known stop or reader error.
        "refresh_available": bool(data_stop and not problems and not early and not using_overage
                                  and not (reading and reading.get("invalid"))),
        "windows": windows,
        "using_overage": using_overage,
        "paid_usd": None,  # billing is not observable: unknown, never zero
        "would_block": early_hit or protection_blocking,
        "protection_blocking": protection_blocking,
        "blocking": protection_blocking or (early_hit and not paused),
        "reasons": protection + early,
        "resume_at": max(blocking_resets) if blocking_resets else None,
        "heartbeat": read_json(paths.heartbeat),
        "last_block": read_json(paths.last_block),
    }


def cli_command():
    runner = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run-python")
    if os.path.isfile(runner):
        return shlex.join([runner, os.path.abspath(__file__)])
    return "python3 ~/.claude/hooks/usage-guard.py"


def block_message(status):
    parts = ["Usage guard: stopping to avoid spending usage credits. " + "; ".join(status["reasons"]) + ". "]
    parts.append("Stops at 5h %.0f%% / 7d %.0f%%. " % (status["five_hour_threshold"], status["seven_day_threshold"]))
    if status["resume_at"]:
        parts.append("Resumes automatically after the window resets. ")
    cmd = cli_command()
    if status["strict"] and status["data_issue"]:
        if status.get("refresh_available"):
            parts.append("For a single refresh prompt with possible charges, enter !guard refresh. ")
        parts.append("Strict mode stops when usage can't be verified; to continue anyway: %s --strict off. " % cmd)
    if not status["credits_allowed"] and (status["using_overage"] or any(
            w["used_pct"] >= 100.0 and not w["expired"] for w in status["windows"])):
        parts.append("To allow paid credits: %s --credits allow. " % cmd)
    parts.append("To skip the early stop, use the Usage Guard menu bar app (Pause), or run: %s --pause 3600" % cmd)
    return "".join(parts)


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
    expires = finite_number(o.get("expires") or 0)
    if expires is None or expires <= now:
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
        return "chat budget reached: est. $%.2f / $%.2f" % (cost, budget)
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
             "  !guard budget <5|$5|5.50|off>  stop when this chat's est. API cost (not your bill) reaches the amount\n"
             "  !guard exempt [on|off]      skip early stops only (protection and chat rules still apply)\n"
             "  !guard refresh              explain one-prompt recovery and possible charges\n"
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
    line = "chat cost $%.2f (est. API price, billing unknown) | rules: %s | %s" % (
        cost, describe_rules(st["rules"]), wins or "no usage data")
    if status.get("data_issue"):
        line += " | usage data: %s%s" % (status["data_issue"], " (strict: stopping)" if status.get("strict") else "")
    return line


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
        if cmd == "refresh":
            if args != ["confirm"]:
                return ("Usage guard: a refresh prompt can use paid credits. Check your allowance first. "
                        "If you accept that risk, enter !guard refresh confirm, then send exactly: Reply OK")
            if not status.get("refresh_available") or st["rules"]["no_credits"]:
                return "Usage guard: no refresh available. Check the current limits and data source."
            st["refresh_until"] = status["now"] + 60
            return "Usage guard: send exactly ‘Reply OK’ within 60 seconds in this chat. Charges are possible."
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
    """Per-chat part of the hook. Returns state, command reply and whether a refresh was consumed."""
    sid = hook_input.get("session_id")
    if not valid_session_id(sid):
        return None, None, False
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
        refresh = False
        if held and isinstance(prompt, str) and "refresh_until" in st:
            until = st.pop("refresh_until")
            refresh = (prompt.strip() == "Reply OK" and now < until <= now + 60
                       and status.get("refresh_available") and not st["rules"]["no_credits"])
        if command:
            if held:
                reply = handle_command(prompt, st, status)
            else:
                reply = "Usage guard: busy, try again in a moment."
        changed = fresh or now - prev_seen >= 30 \
            or before != json.dumps(dict(st, last_seen=0), sort_keys=True)
        if held and changed:
            if refresh or "refresh_until" in st:
                # Consumption must be durable before permitting the prompt.
                write_json_atomic(session_path(paths, sid), st)
            else:
                save_session(paths, st)
    return st, reply, refresh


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
    st, reply, refresh = None, None, False
    try:
        st, reply, refresh = chat_step(paths, hook_input, status, now)
    except Exception as e:
        log(paths, "chat error: %r" % (e,))
        if status["strict"]:
            return fail_closed_output(paths, e)
    exempt = bool(st and st["rules"]["exempt"])
    chat_reason = chat_block_reason(paths, st, status, override) if st else None
    if reply is not None:
        decision, scope = "command", "chat"
    elif chat_reason:
        decision, scope = "block", "chat"
    elif refresh:
        decision, scope = "allow-refresh", "chat"
    elif status["protection_blocking"]:  # strict data stop / credit stop: pause, Off and exempt don't lift it
        decision, scope = "block", "global"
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
            "cwd": st.get("cwd"), "cost_usd": st["meter"]["cost_usd"],  # estimated at API prices, not billed
            "paid_usd": None, "rules": st["rules"],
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


POLICY_FLAGS = ("--five-hour", "--seven-day", "--threshold", "--credits", "--strict")
POLICY_USAGE = ("usage: [--five-hour N] [--seven-day N] [--threshold N] "
                "[--credits allow|block] [--strict on|off]")


def parse_policy_args(argv):
    """Policy flags -> update_policy kwargs. Later flags win; raises ValueError on any bad one."""
    changes = {}
    if len(argv) % 2:
        raise ValueError(POLICY_USAGE)
    for flag, value in zip(argv[0::2], argv[1::2]):
        if flag in ("--five-hour", "--seven-day", "--threshold"):
            if valid_percent(value) is None:
                raise ValueError("%s needs a number between 1 and 100" % flag)
            if flag != "--seven-day":
                changes["five_hour"] = value
            if flag != "--five-hour":
                changes["seven_day"] = value
        elif flag == "--credits":
            if value not in ("allow", "block"):
                raise ValueError("--credits needs allow or block")
            changes["credits_allowed"] = value == "allow"
        elif flag == "--strict":
            on = parse_toggle([value], False)
            if on is None:
                raise ValueError("--strict needs on or off")
            changes["strict"] = on
        else:
            raise ValueError(POLICY_USAGE)
    return changes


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
        return json.dumps(full_status(paths, now))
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
        return json.dumps(full_status(paths, now))
    if cmd in POLICY_FLAGS:
        try:
            update_policy(paths, **parse_policy_args(argv))
        except ValueError as e:
            raise SystemExit(str(e))
        log(paths, "POLICY %s" % " ".join(argv))
        return json.dumps(full_status(paths, now))
    raise SystemExit("unknown command: %s" % cmd)


def fail_closed_output(paths, error):
    """Hook output after an unexpected internal error. Strict unless the policy says otherwise;
    an unreadable policy counts as strict."""
    try:
        strict = load_policy(paths)["strict"]
    except Exception:
        strict = True
    if not strict:
        return ""
    return json.dumps({"continue": False, "stopReason": (
        "Usage guard: internal error (%s), so usage can't be verified and strict mode stops. "
        "To continue anyway: %s --strict off" % (type(error).__name__, cli_command()))})


def main(argv):
    paths = Paths()
    if argv:
        print(run_cli(paths, argv))
        return 0
    try:
        out = run_hook(paths, sys.stdin.read())
    except Exception as e:  # strict (the default) fails closed; `--strict off` fails open
        log(paths, "error: %r" % (e,))
        out = fail_closed_output(paths, e)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
