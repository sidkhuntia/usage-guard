"""Poor man's mutation test: break one key condition at a time in a temp copy of the guard
and require the unit tests to fail. Run: python3 tests/mutation_test.py"""
import os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MUTATIONS = [
    ("budget uses > instead of >=", 'if budget is not None and cost >= budget:', 'if budget is not None and cost > budget:'),
    ("budget check removed", 'if budget is not None and cost >= budget:', 'if False:'),
    ("no-credits uses > instead of >=", 'if not w["expired"] and w["used_pct"] >= limit:\n                return "no-credits', 'if not w["expired"] and w["used_pct"] > limit:\n                return "no-credits'),
    ("no-credits ignores overage", 'if status["using_overage"]:\n            return "no-credits', 'if False:\n            return "no-credits'),
    ("no-credits default 98 -> 95", 'DEFAULT_NO_CREDIT_THRESHOLD = 98.0', 'DEFAULT_NO_CREDIT_THRESHOLD = 95.0'),
    ("no-credits counts expired windows", 'if not w["expired"] and w["used_pct"] >= limit:\n                return "no-credits', 'if w["used_pct"] >= limit:\n                return "no-credits'),
    ("exempt ignored", 'exempt = bool(st and st["rules"]["exempt"])', 'exempt = False'),
    ("exempt also skips chat rules", 'chat_reason = chat_block_reason(paths, st, status, override) if st else None', 'chat_reason = chat_block_reason(paths, st, status, override) if st and not exempt else None'),
    ("chat rules skipped when global paused", 'elif chat_reason:', 'elif chat_reason and not status["paused"]:'),
    ("meter adds instead of replacing", 'entry["msgs"][mid] = [cost, model, known]', 'entry["msgs"][mid] = [cost + (entry["msgs"].get(mid) or [0])[0], model, known]'),
    ("partial line consumed", 'end = data.rfind(b"\\n")', 'end = len(data)'),
    ("truncation not handled", 'if entry["offset"] > size:', 'if False:'),
    ("subagents not metered", 'files += sorted(glob.glob(', 'files += [] and sorted(glob.glob('),
    ("unknown model priced at zero", 'return most_expensive_price(), False', 'return {"in": 0, "out": 0, "c5": 0, "c1": 0, "cr": 0}, False'),
    ("command needs a model call (prompt not erased)", 'return json.dumps({"decision": "block", "reason": reply})', 'return ""'),
    ("test blocks write last_block", 'if not override:  # test blocks', 'if True:  # test blocks'),
    ("lock never taken", 'fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n                    held = True', 'held = True'),
    ("bad session id accepted", 'return isinstance(sid, str) and bool(SESSION_ID_RE.match(sid))', 'return isinstance(sid, str) and bool(sid)'),
    ("commands honoured on any event", 'prompt = hook_input.get("prompt") if hook_input.get("hook_event_name") == "UserPromptSubmit" else None', 'prompt = hook_input.get("prompt")'),
    # policy engine: independent stops, credits, strict data protection
    ("strict defaults off", '"strict": stored.get("strict") is not False,', '"strict": stored.get("strict") is True,'),
    ("credits default to allow", '"credits_allowed": stored.get("credits_allowed") is True,', '"credits_allowed": stored.get("credits_allowed") is not False,'),
    ("legacy threshold ignored when migrating", '"five_hour_threshold": valid_percent(stored.get("five_hour_threshold")) or legacy,', '"five_hour_threshold": valid_percent(stored.get("five_hour_threshold")) or DEFAULT_THRESHOLD,'),
    ("5h and 7d limits swapped", 'if name.startswith("five_hour"):\n        return five_limit', 'if name.startswith("five_hour"):\n        return seven_limit'),
    ("unknown window uses the looser limit", 'return min(five_limit, seven_limit)  # a window we don\'t know', 'return max(five_limit, seven_limit)  # a window we don\'t know'),
    ("--threshold sets only 5h", 'if flag != "--five-hour":\n                changes["seven_day"] = value', 'if flag == "--seven-day":\n                changes["seven_day"] = value'),
    ("strict data stop ignored", 'data_stop = bool(issues) and strict', 'data_stop = False'),
    ("pause lifts strict and credit stop", 'protection_blocking = data_stop or credit_stop', 'protection_blocking = (data_stop or credit_stop) and not paused'),
    ("early stop survives pause", 'blocking": protection_blocking or (early_hit and not paused)', 'blocking": protection_blocking or early_hit'),
    ("exempt lifts protection stop", 'elif status["protection_blocking"]:', 'elif status["protection_blocking"] and not exempt:'),
    ("exhausted window not a credit stop", 'if not credits_allowed and (using_overage or exhausted):', 'if not credits_allowed and using_overage:'),
    ("credits allow ignored", 'if not credits_allowed and (using_overage or exhausted):', 'if (using_overage or exhausted):'),
    ("rounded percentage decides exhaustion", 'if pct >= 100.0:  # raw value', 'if round(pct, 1) >= 100.0:  # raw value'),
    ("no-credits yields to global credits allow", 'if rules.get("no_credits"):', 'if rules.get("no_credits") and not status["credits_allowed"]:'),
    ("stale limit 15 -> 30 minutes", 'STALE_SECONDS = 15 * 60', 'STALE_SECONDS = 30 * 60'),
    ("stale boundary >= instead of >", 'elif now - reading["ts"] > STALE_SECONDS:', 'elif now - reading["ts"] >= STALE_SECONDS:'),
    ("partial reading not flagged", 'issues.append("%s window missing from the reading" % label)', 'pass'),
    ("missing reset time not flagged", 'issues.append("%s reset time missing" % label)', 'pass'),
    ("expired reading not flagged", 'elif resets_at <= now:', 'elif False:'),
    ("negative usage accepted", 'if pct is None or pct < 0:', 'if pct is None:'),
    ("future-dated reading accepted", 'usable = [r for r in readings if r["ts"] <= now + FUTURE_SKEW_SECONDS]', 'usable = readings'),
    ("reader exception swallowed", 'problems.append("could not read usage from the %s (%s)" % (label, type(e).__name__))', 'pass'),
    ("evaluation failure re-raised", 'return _evaluate(paths, now, override, "guard error (%s)" % type(e).__name__)', 'raise'),
    ("internal hook error fails open", 'out = fail_closed_output(paths, e)', 'out = ""'),
    ("unreadable policy is not strict on crash", 'except Exception:\n        strict = True\n', 'except Exception:\n        strict = False\n'),
    ("paid usd reported as zero", '"paid_usd": None,  # billing', '"paid_usd": 0.0,  # billing'),
    ("session paid usd reported as zero", '"paid_usd": None, "rules": st["rules"],', '"paid_usd": 0.0, "rules": st["rules"],'),
    ("namespace dropped from policy path", 'self.account_dir = os.path.join(self.dir, "providers", PROVIDER, "accounts", ACCOUNT_ID)', 'self.account_dir = self.dir'),
]


def main():
    survived = []
    for name, old, new in [("baseline", None, None)] + MUTATIONS:
        tmp = tempfile.mkdtemp(prefix="ug-mut-")
        try:
            shutil.copytree(os.path.join(ROOT, "guard"), os.path.join(tmp, "guard"))
            shutil.copytree(HERE, os.path.join(tmp, "tests"), ignore=shutil.ignore_patterns("fixtures", "__pycache__", "test_install.py"))
            path = os.path.join(tmp, "guard", "usage_guard.py")
            src = open(path).read()
            if old is not None and src.count(old) != 1:
                print("BAD MUTATION (pattern found %d times): %s" % (src.count(old), name))
                survived.append(name)
                continue
            if old is not None:
                open(path, "w").write(src.replace(old, new))
            r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", os.path.join(tmp, "tests")],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
            if old is None:
                if r.returncode:
                    print(r.stdout.decode(errors="replace"))
                    return 1
                continue
            killed = r.returncode != 0
            print("%-8s %s" % ("killed" if killed else "SURVIVED", name))
            if not killed:
                survived.append(name)
        finally:
            shutil.rmtree(tmp)
    print("\n%d mutations, %d survived" % (len(MUTATIONS), len(survived)))
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
