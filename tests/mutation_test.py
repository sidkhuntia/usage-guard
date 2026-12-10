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
]


def main():
    survived = []
    for name, old, new in MUTATIONS:
        tmp = tempfile.mkdtemp(prefix="ug-mut-")
        try:
            shutil.copytree(os.path.join(ROOT, "guard"), os.path.join(tmp, "guard"))
            shutil.copytree(HERE, os.path.join(tmp, "tests"), ignore=shutil.ignore_patterns("fixtures", "__pycache__"))
            path = os.path.join(tmp, "guard", "usage_guard.py")
            src = open(path).read()
            if src.count(old) != 1:
                print("BAD MUTATION (pattern found %d times): %s" % (src.count(old), name))
                survived.append(name)
                continue
            open(path, "w").write(src.replace(old, new))
            r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", os.path.join(tmp, "tests")],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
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
