#!/usr/bin/env python3
"""Usage guard: stop Claude Code before it spends paid usage credits.

Hook mode (no arguments): installed on UserPromptSubmit, PreToolUse and
PostToolBatch. Reads the freshest 5h / 7d plan usage and, at or above a window's
stop percentage, once a window is exhausted or overage is in use, or (strict mode)
when the reading is missing/partial/stale/invalid, prints {"continue": false, ...}.

Usage sources, freshest wins:
  t3          T3 Code provider logs: the SDK's `rate_limit_event`.
  statusline  ~/.claude/usage-guard/snapshot.json, written by the statusline.
  usage_api   ~/.claude/usage-guard/usage_api.json, fetched from Anthropic's OAuth usage endpoint
              with Claude Code's own sign-in when the local readings are missing, stale or older than
              USAGE_API_FRESH_SECONDS. It reads the token, never refreshes or stores it. `--usage-api off`
              turns it off.

Wind-down: while a window is within WIND_DOWN_MARGIN points of the level that will stop a chat,
UserPromptSubmit (every prompt) and PostToolBatch (once per window per chat) add context asking
Claude to wrap up before the stop.

Settled chats: `--session SID --settle` or `--settle-idle [SECONDS]` hide chats from --status until
their next hook event. Rules and estimated cost are kept.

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
  --usage-api on|off       fetch usage from Anthropic when local readings are stale (default on)
                           (policy flags can be combined in one call)
  --session SID --set no_credits on|off | budget N|off | exempt on|off | clear
                           per-chat rules (see below)
  --session SID --settle   hide a chat from --status until it is active again
  --settle-idle [SECONDS]  settle every chat idle for SECONDS (default 3600) that isn't stopped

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
import subprocess
import sys
import time
import urllib.error
import urllib.request

try:
    import pwd
except ImportError:
    pwd = None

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
USAGE_API_URL = "https://api.anthropic.com/api/oauth/usage"
USAGE_API_BETA = "oauth-2025-04-20"
USAGE_API_FRESH_SECONDS = 5 * 60   # fetch when the freshest reading is older than this
USAGE_API_RETRY_SECONDS = 60       # minimum gap between fetch attempts
USAGE_API_BACKOFF_MAX = 15 * 60    # failures back off exponentially up to this
USAGE_API_TIMEOUT = 4.0
KEYCHAIN_SERVICE = "Claude Code-credentials"
# Points below a chat's stop level where Claude is asked to wind down. The 7-day window moves
# slowly, so its band is narrower to avoid nagging for days.
WIND_DOWN_MARGIN = {"five_hour": 10.0, "seven_day": 5.0}
SETTLE_IDLE_SECONDS = 3600


class Paths(object):
    def __init__(self, home=None):
        home = home or os.path.expanduser("~")
        self.home = home
        self.dir = os.path.join(home, ".claude", "usage-guard")
        self.snapshot = os.path.join(self.dir, "snapshot.json")
        self.usage_api = os.path.join(self.dir, "usage_api.json")
        self.usage_api_state = os.path.join(self.dir, "usage_api_state.json")
        self.usage_api_lock = os.path.join(self.dir, "usage_api.lock")
        self.credentials = os.path.join(home, ".claude", ".credentials.json")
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
    """The statusline snapshot, None when there is none."""
    return read_cached(paths.snapshot, "statusline", "statusline snapshot")


def read_usage_api(paths):
    """The last reading fetched from Anthropic's usage endpoint, None when there is none."""
    return read_cached(paths.usage_api, "usage_api", "usage API reading")


def read_cached(path, source, label):
    """A cached {ts, five_hour: {used_percentage, resets_at}, ...} reading. A file that exists but
    is unreadable comes back as an invalid reading (ts 0, so any valid reading outranks it)."""
    if not os.path.exists(path):
        return None
    snap = read_json(path)
    if not isinstance(snap, dict):
        return {"source": source, "ts": 0.0, "windows": {}, "using_overage": False,
                "invalid": [(None, "%s is unreadable" % label)]}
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
        invalid.append((None, "%s has an invalid timestamp" % label))
    if not windows and not invalid:
        return None
    return {"source": source, "ts": ts, "windows": windows, "using_overage": False,
            "invalid": invalid}


def load_reading(paths, now):
    """(freshest usable reading or None, [problems with reading the sources]). Never raises."""
    readings, problems = [], []
    for label, reader in (("T3 logs", read_t3), ("statusline snapshot", read_snapshot),
                          ("usage API reading", read_usage_api)):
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


# ---------------------------------------------------------------- usage API

class UsageApiError(Exception):
    pass


def iso_any_to_epoch(s):
    """Epoch seconds from an ISO 8601 time with optional fraction and Z / ±HH:MM offset."""
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?$", s.strip())
    if not m:
        raise ValueError("bad time: %r" % s)
    epoch = float(calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")))
    tz = m.group(2)
    if tz and tz != "Z":
        digits = tz[1:].replace(":", "")
        offset = int(digits[:2]) * 3600 + int(digits[2:]) * 60
        epoch -= offset if tz[0] == "+" else -offset
    return epoch


def is_login_home(paths):
    """True when paths.home is the account's real home, so its login Keychain belongs to it.
    Tests and installs under a temporary HOME never touch the Keychain."""
    if pwd is None:
        return False
    try:
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir) == os.path.realpath(paths.home)
    except (KeyError, OSError):
        return False


def read_oauth_token(paths, now):
    """Claude Code's access token: ~/.claude/.credentials.json, else the macOS Keychain item Claude
    Code writes. Never refreshed here, since rotating it could sign Claude Code out."""
    creds = read_json(paths.credentials)
    if not isinstance(creds, dict) and sys.platform == "darwin" and is_login_home(paths):
        try:
            out = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            raise UsageApiError("could not read the Claude Code sign-in from the Keychain")
        if out.returncode == 0:
            try:
                creds = json.loads(out.stdout)
            except ValueError:
                creds = None
    oauth = creds.get("claudeAiOauth") if isinstance(creds, dict) else None
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    if not isinstance(token, str) or not token:
        raise UsageApiError("no Claude Code sign-in found")
    expires = finite_number(oauth.get("expiresAt"))
    if expires and expires / 1000.0 <= now + 60:
        raise UsageApiError("Claude Code sign-in has expired; Claude Code renews it on its next request")
    return token


def parse_usage_api(body, now):
    """The usage endpoint's JSON -> a cached reading like snapshot.json."""
    if not isinstance(body, dict) or not any(k in body for k in REQUIRED_WINDOWS):
        raise UsageApiError("unexpected usage API response")
    out = {"ts": now}
    for name in REQUIRED_WINDOWS:
        w = body.get(name)
        if not isinstance(w, dict):
            continue
        pct = finite_number(w.get("utilization_precise"))
        if pct is None:
            pct = finite_number(w.get("utilization"))
        if pct is None:
            continue
        resets = None
        if isinstance(w.get("resets_at"), str):
            try:
                resets = iso_any_to_epoch(w["resets_at"])
            except ValueError:
                resets = None
        elif pct == 0:
            # No window running yet: the next one starts with the next request, so it can't reset sooner.
            resets = now + (5 * 3600 if name == "five_hour" else 7 * 86400)
        out[name] = {"used_percentage": pct, "resets_at": resets}
    return out


def fetch_usage_api(token):
    req = urllib.request.Request(USAGE_API_URL, headers={
        "Authorization": "Bearer " + token, "anthropic-beta": USAGE_API_BETA,
        "Accept": "application/json", "User-Agent": "usage-guard"})
    try:
        with urllib.request.urlopen(req, timeout=USAGE_API_TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise UsageApiError("usage API returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UsageApiError("usage API unreachable (%s)" % type(e).__name__)


def usage_api_wait(state):
    """Seconds to leave between attempts, doubling with each consecutive failure."""
    failures = state.get("failures") if isinstance(state.get("failures"), int) else 0
    return min(USAGE_API_BACKOFF_MAX, USAGE_API_RETRY_SECONDS * 2 ** min(failures, 10))


def usage_api_state(paths):
    st = read_json(paths.usage_api_state)
    return st if isinstance(st, dict) else {}


def refresh_usage_api(paths, now, fetch=None):
    """Fetch a fresh reading into usage_api.json, at most once per retry gap across all hooks
    and the app. Returns True when a new reading was written. Never raises."""
    fetch = fetch or (lambda: fetch_usage_api(read_oauth_token(paths, now)))
    try:
        _ensure_dir(paths)
        with file_lock(paths.usage_api_lock, USAGE_API_TIMEOUT + 1) as held:
            if not held:
                return False
            state = usage_api_state(paths)  # re-read under the lock: another hook may have just fetched
            last = finite_number(state.get("last_attempt")) or 0.0
            if 0 <= now - last < usage_api_wait(state):
                return False
            try:
                reading = parse_usage_api(fetch(), now)
            except UsageApiError as e:
                failures = (state.get("failures") if isinstance(state.get("failures"), int) else 0) + 1
                if state.get("error") != str(e):
                    log(paths, "usage API: %s" % e)
                write_json_atomic(paths.usage_api_state, {"last_attempt": now, "failures": failures, "error": str(e)})
                return False
            write_json_atomic(paths.usage_api, reading)
            write_json_atomic(paths.usage_api_state, {"last_attempt": now, "failures": 0, "error": None})
            if state.get("error"):
                log(paths, "usage API: working again")
            return True
    except Exception as e:  # never let the optional source break the guard
        log(paths, "usage API error: %r" % (e,))
        return False


def wants_usage_api(reading, problems, now):
    return bool(reading is None or reading_issues(reading, problems, now)
                or now - reading["ts"] > USAGE_API_FRESH_SECONDS)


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
        "usage_api": stored.get("usage_api") is not False,
    }


def save_policy(paths, policy):
    os.makedirs(paths.account_dir, exist_ok=True)
    out = {"version": 1, "provider": PROVIDER, "account_id": ACCOUNT_ID}
    out.update((k, policy[k]) for k in ("five_hour_threshold", "seven_day_threshold",
                                        "credits_allowed", "strict", "usage_api"))
    write_json_atomic(paths.policy, out)


def update_policy(paths, five_hour=None, seven_day=None, credits_allowed=None, strict=None, usage_api=None):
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
    if usage_api is not None:
        policy["usage_api"] = bool(usage_api)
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
        if policy["usage_api"] and not override and wants_usage_api(reading, problems, now):
            refresh_usage_api(paths, now)
            reading, problems = load_reading(paths, now)  # also picks up a concurrent hook's fetch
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
        "usage_api": policy["usage_api"],
        "usage_api_error": usage_api_state(paths).get("error") if policy["usage_api"] else None,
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


def session_lock(paths, sid):
    """Exclusive per-chat lock (parallel tool calls run hooks concurrently).
    Yields True when held, False after LOCK_WAIT_SECONDS (callers then skip writes)."""
    try:
        os.makedirs(paths.sessions, exist_ok=True)
    except OSError:
        pass
    return file_lock(os.path.join(paths.sessions, sid + ".lock"), LOCK_WAIT_SECONDS)


@contextlib.contextmanager
def file_lock(path, wait):
    """Exclusive lock on `path`. Yields True when held, False after `wait` seconds."""
    f = None
    held = False
    try:
        if fcntl is not None:
            f = open(path, "a")
            deadline = time.time() + wait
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
    st.pop("settled_at", None)  # any activity brings a settled chat back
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


def chat_stop_level(paths, st, status, name):
    """Lowest usage % of window `name` at which this chat will be stopped, or None if nothing will."""
    levels = []
    if not status["paused"] and not st["rules"]["exempt"]:
        levels.append(window_limit(name, status["five_hour_threshold"], status["seven_day_threshold"]))
    if st["rules"]["no_credits"]:
        levels.append(get_no_credit_threshold(paths))
    if not status["credits_allowed"]:
        levels.append(100.0)
    return min(levels) if levels else None


def wind_down_windows(paths, st, status):
    """Live windows within their wind-down margin of this chat's stop level, as (window, stop)."""
    near = []
    for w in status["windows"]:
        margin = WIND_DOWN_MARGIN.get(w["name"])
        if margin is None or w["expired"]:
            continue
        stop = chat_stop_level(paths, st, status, w["name"])
        if stop is not None and stop - margin <= w["used_pct"] < stop:
            near.append((w, stop))
    return near


def wind_down_text(near, now):
    parts = []
    for w, stop in near:
        reset = " (resets in %s)" % fmt_span(w["resets_at"] - now) if w["resets_at"] else ""
        parts.append("the %s window is at %.0f%% and this chat stops at %.0f%%%s" % (
            w["label"], w["used_pct"], stop, reset))
    return ("Usage guard: %s. Wind down before the stop: finish the current step, don't start large new "
            "work, save or commit what's done, and leave a short note of what remains." % "; ".join(parts))


def wind_down_notice(paths, st, status, event, now):
    """Context to add for this hook event, or None. Marks windows so tool batches mention each
    window once per chat; every user prompt repeats it."""
    if event not in ("UserPromptSubmit", "PostToolBatch"):
        return None
    near = wind_down_windows(paths, st, status)
    if not near:
        return None
    marks = st.get("wind_down") if isinstance(st.get("wind_down"), dict) else {}
    new = [(w, stop) for w, stop in near if marks.get(w["name"]) != (w["resets_at"] or 0)]
    for w, _ in new:
        marks[w["name"]] = w["resets_at"] or 0
    st["wind_down"] = marks
    if event == "PostToolBatch" and not new:
        return None
    system = None
    if new:
        system = "Usage guard: %s. Claude was asked to wind down." % ", ".join(
            "%s at %.0f%% (stop %.0f%%)" % (w["label"], w["used_pct"], stop) for w, stop in new)
    return {"context": wind_down_text(near, now), "system": system}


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
    """Per-chat part of the hook. Returns state, command reply, whether a refresh was consumed
    and any wind-down notice."""
    sid = hook_input.get("session_id")
    if not valid_session_id(sid):
        return None, None, False, None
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
        notice = None
        if command:
            if held:
                reply = handle_command(prompt, st, status)
            else:
                reply = "Usage guard: busy, try again in a moment."
        elif not refresh:
            notice = wind_down_notice(paths, st, status, hook_input.get("hook_event_name"), now)
        changed = fresh or now - prev_seen >= 30 \
            or before != json.dumps(dict(st, last_seen=0), sort_keys=True)
        if held and changed:
            if refresh or "refresh_until" in st:
                # Consumption must be durable before permitting the prompt.
                write_json_atomic(session_path(paths, sid), st)
            else:
                save_session(paths, st)
    return st, reply, refresh, notice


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
    st, reply, refresh, notice = None, None, False, None
    try:
        st, reply, refresh, notice = chat_step(paths, hook_input, status, now)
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
    if decision in ("allow", "allow-paused") and notice:
        out = {"hookSpecificOutput": {"hookEventName": hook_input.get("hook_event_name"),
                                      "additionalContext": notice["context"]}}
        if notice["system"]:
            out["systemMessage"] = notice["system"]
        return json.dumps(out)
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
        if st.get("settled_at"):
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


def settle_session(paths, sid, now):
    """Hide a chat from --status until its next hook event. Returns False if the guard never saw it."""
    with session_lock(paths, sid):
        if not os.path.exists(session_path(paths, sid)):
            return False
        st = load_session(paths, sid, now)
        st["settled_at"] = now
        save_session(paths, st)
    return True


def settle_idle(paths, now, idle_seconds=SETTLE_IDLE_SECONDS):
    """Settle every listed chat idle for idle_seconds that its own rules aren't stopping. Returns the count."""
    status = evaluate(paths, now)
    settled = 0
    for chat in list_sessions(paths, status, now):
        if chat["blocked"] or (chat["last_seen"] or now) > now - idle_seconds:
            continue
        if settle_session(paths, chat["session_id"], now):
            settled += 1
    return settled


def full_status(paths, now):
    status = evaluate(paths, now)
    status["sessions"] = list_sessions(paths, status, now)
    return status


POLICY_FLAGS = ("--five-hour", "--seven-day", "--threshold", "--credits", "--strict", "--usage-api")
POLICY_USAGE = ("usage: [--five-hour N] [--seven-day N] [--threshold N] "
                "[--credits allow|block] [--strict on|off] [--usage-api on|off]")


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
        elif flag in ("--strict", "--usage-api"):
            on = parse_toggle([value], False)
            if on is None:
                raise ValueError("%s needs on or off" % flag)
            changes[flag[2:].replace("-", "_")] = on
        else:
            raise ValueError(POLICY_USAGE)
    return changes


def run_cli(paths, argv, now=None):
    now = time.time() if now is None else now
    cmd = argv[0]
    if cmd == "--status":
        return json.dumps(full_status(paths, now))
    if cmd == "--settle-idle":
        try:
            idle = float(argv[1]) if len(argv) > 1 else SETTLE_IDLE_SECONDS
        except ValueError:
            raise SystemExit("usage: --settle-idle [SECONDS]")
        if not idle >= 0:
            raise SystemExit("usage: --settle-idle [SECONDS]")
        log(paths, "SETTLE idle>%ds: %d chat(s)" % (idle, settle_idle(paths, now, idle)))
        return json.dumps(full_status(paths, now))
    if cmd == "--session" and len(argv) == 3 and argv[2] == "--settle":
        if not valid_session_id(argv[1]) or not settle_session(paths, argv[1], now):
            raise SystemExit("unknown chat: %s" % argv[1])
        log(paths, "SETTLE %s" % argv[1])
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
