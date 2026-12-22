"""Offline, isolated test of scripts/install.sh and uninstall.sh.

Runs copies of the scripts against a fake HOME (with a space in its path) with
stubbed build/app/process commands, so real settings and processes are never touched.
"""
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ug-install-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        self.home = os.path.join(self.tmp, "fake home")
        self.bin = os.path.join(self.tmp, "bin")
        self.calls = os.path.join(self.tmp, "calls.log")
        for d in ("scripts", "guard"):
            os.makedirs(os.path.join(self.repo, d))
        os.makedirs(self.home)
        os.makedirs(self.bin)
        for f in ("scripts/install.sh", "scripts/uninstall.sh", "guard/usage_guard.py",
                  "scripts/statusline-snapshot.py", "scripts/statusline-config.py"):
            shutil.copy(os.path.join(ROOT, f), os.path.join(self.repo, f))
        # stub build: produce a fake app bundle instead of running swiftc
        self._write(os.path.join(self.repo, "scripts/build-app.sh"),
                    '#!/bin/bash\nmkdir -p "build/Usage Guard.app/Contents"\n')
        for name in ("pkill", "open"):
            self._write(os.path.join(self.bin, name),
                        '#!/bin/bash\necho "%s $@" >> %s\n' % (name, shlex.quote(self.calls)))
        self.env = dict(os.environ, HOME=self.home, PATH=self.bin + os.pathsep + os.environ["PATH"])
        self.settings = os.path.join(self.home, ".claude", "settings.json")

    @staticmethod
    def _write(path, text):
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)

    def run_script(self, name):
        r = subprocess.run(["/bin/bash", os.path.join(self.repo, "scripts", name)],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def load(self):
        with open(self.settings) as f:
            return json.load(f)

    def guard_entries(self, s):
        return [e for ev in s.get("hooks", {}).values() for e in ev if "usage-guard.py" in json.dumps(e)]


class InstallTest(Base):
    def test_fresh_home_install_twice_then_uninstall(self):
        self.run_script("install.sh")  # no settings.json yet
        hook = os.path.join(self.home, ".claude", "hooks", "usage-guard.py")
        self.assertTrue(os.access(hook, os.X_OK))
        s = self.load()
        self.assertEqual(sorted(s["hooks"]), ["PostToolBatch", "PreToolUse", "Stop", "UserPromptSubmit"])
        cmd = s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(cmd), ["/usr/bin/python3", hook])  # path with space stays one arg
        self.assertTrue(os.path.isdir(os.path.join(self.home, "Applications", "Usage Guard.app")))
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.settings)) if ".bak-" in f], [])

        self.run_script("install.sh")  # idempotent
        s = self.load()
        self.assertEqual(len(self.guard_entries(s)), 4)
        self.assertEqual(sorted(s["hooks"]), ["PostToolBatch", "PreToolUse", "Stop", "UserPromptSubmit"])

        self.run_script("uninstall.sh")
        self.assertEqual(self.guard_entries(self.load()), [])
        self.assertFalse(os.path.exists(hook))
        self.assertFalse(os.path.exists(os.path.join(self.home, "Applications", "Usage Guard.app")))
        with open(self.calls) as f:
            self.assertIn("pkill -x UsageGuard", f.read())

    def test_existing_settings_preserved(self):
        os.makedirs(os.path.dirname(self.settings))
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
        orig = {"theme": "dark", "hooks": {"PreToolUse": [other]}}
        with open(self.settings, "w") as f:
            json.dump(orig, f)
        self.run_script("install.sh")
        self.run_script("install.sh")
        s = self.load()
        self.assertEqual(s["theme"], "dark")
        self.assertEqual(s["hooks"]["PreToolUse"][0], other)
        self.assertEqual(len(self.guard_entries(s)), 4)
        baks = [f for f in os.listdir(os.path.dirname(self.settings)) if f.startswith("settings.json.bak-")]
        self.assertTrue(baks)
        self.run_script("uninstall.sh")
        s = self.load()
        self.assertEqual(s["theme"], "dark")
        self.assertEqual(s["hooks"], {"PreToolUse": [other]})


class StatuslineTest(Base):
    """statusLine wrapper: settings merge/restore plus the snapshot writer itself."""

    def setUp(self):
        super().setUp()
        self.ug = os.path.join(self.home, ".claude", "usage-guard")
        self.snap = os.path.join(self.ug, "snapshot.json")
        self.wrapper = os.path.join(self.ug, "statusline-snapshot.py")
        self.stdin_log = os.path.join(self.tmp, "stdin.log")

    def put_settings(self, obj):
        os.makedirs(os.path.dirname(self.settings), exist_ok=True)
        with open(self.settings, "w") as f:
            json.dump(obj, f)

    def custom_script(self, exit_code=0):
        path = os.path.join(self.home, "my status line.sh")
        self._write(path, '#!/bin/bash\nprintf \'out[%%s]:\' "$1"\ncat | tee %s\nexit %d\n'
                    % (shlex.quote(self.stdin_log), exit_code))
        return path

    def feed(self, payload, raw=False):
        data = payload if raw else json.dumps(payload)
        return subprocess.run(["/usr/bin/python3", self.wrapper], input=data, env=self.env,
                              capture_output=True, text=True, timeout=30)

    def read_snap(self):
        with open(self.snap) as f:
            return json.load(f)

    @staticmethod
    def payload(five=12.5, week=40, session="s1", api_ms=1000, reset5=None, reset7=None):
        now = time.time()
        limits = {}
        if five is not None:
            limits["five_hour"] = {"used_percentage": five, "resets_at": reset5 or int(now) + 3600}
        if week is not None:
            limits["seven_day"] = {"used_percentage": week, "resets_at": reset7 or int(now) + 86400}
        p = {"session_id": session, "cost": {"total_cost_usd": 99.0, "total_api_duration_ms": api_ms}}
        if limits:
            p["rate_limits"] = limits
        return p

    # ---- settings merge / restore

    def test_fresh_install_adds_wrapper_and_uninstall_removes_it(self):
        self.run_script("install.sh")
        sl = self.load()["statusLine"]
        self.assertEqual(sl["type"], "command")
        self.assertEqual(shlex.split(sl["command"]), ["/usr/bin/python3", self.wrapper])
        self.assertTrue(os.access(self.wrapper, os.X_OK))
        self.run_script("install.sh")
        self.assertEqual(self.load()["statusLine"], sl)
        self.run_script("uninstall.sh")
        self.assertNotIn("statusLine", self.load())
        self.assertFalse(os.path.exists(self.wrapper))
        self.assertFalse(os.path.exists(os.path.join(self.ug, "statusline-original.json")))
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.settings)) if f.startswith(".tmp-")], [])

    def test_existing_statusline_preserved_wrapped_and_restored(self):
        script = self.custom_script()
        orig = {"type": "command", "command": shlex.quote(script) + " extra", "padding": 2,
                "refreshInterval": 5}
        self.put_settings({"theme": "dark", "statusLine": orig})
        self.run_script("install.sh")
        self.run_script("install.sh")  # must not wrap the wrapper
        sl = self.load()["statusLine"]
        self.assertEqual((sl["padding"], sl["refreshInterval"]), (2, 5))
        self.assertEqual(shlex.split(sl["command"]), ["/usr/bin/python3", self.wrapper])
        # the wrapped command still sees the same stdin/args and its output passes through
        payload = json.dumps(self.payload())
        r = self.feed(payload, raw=True)
        self.assertEqual(r.stdout, "out[extra]:" + payload)
        with open(self.stdin_log) as f:
            self.assertEqual(f.read(), payload)
        self.assertEqual(self.read_snap()["five_hour"]["used_percentage"], 12.5)
        self.run_script("uninstall.sh")
        s = self.load()
        self.assertEqual(s["statusLine"], orig)
        self.assertEqual(s["theme"], "dark")

    def test_wrapped_exit_code_passes_through_and_bad_input_still_runs_it(self):
        script = self.custom_script(exit_code=3)
        self.put_settings({"statusLine": {"type": "command", "command": shlex.quote(script)}})
        self.run_script("install.sh")
        r = self.feed("not json", raw=True)
        self.assertEqual((r.returncode, r.stdout), (3, "out[]:not json"))
        self.assertFalse(os.path.exists(self.snap))

    def test_statusline_changed_after_install_is_not_clobbered_by_uninstall(self):
        self.run_script("install.sh")
        mine = {"type": "command", "command": "echo mine"}
        s = self.load()
        s["statusLine"] = mine
        self.put_settings(s)
        self.run_script("uninstall.sh")
        self.assertEqual(self.load()["statusLine"], mine)

    def test_symlinked_settings_stay_symlinks(self):
        real = os.path.join(self.tmp, "dotfiles-settings.json")
        with open(real, "w") as f:
            json.dump({"theme": "dark"}, f)
        os.makedirs(os.path.dirname(self.settings))
        os.symlink(real, self.settings)
        self.run_script("install.sh")
        self.assertTrue(os.path.islink(self.settings))
        with open(real) as f:
            self.assertIn("statusLine", json.load(f))
        self.run_script("uninstall.sh")
        self.assertTrue(os.path.islink(self.settings))

    # ---- snapshot writer

    def test_writes_snapshot_in_guard_format(self):
        self.run_script("install.sh")
        before = time.time()
        r = self.feed(self.payload(five=12.5, week=40))
        self.assertEqual((r.returncode, r.stdout), (0, ""))  # fresh install: nothing to print
        snap = self.read_snap()
        self.assertGreaterEqual(snap["ts"], before)
        self.assertEqual(sorted(snap), ["five_hour", "seven_day", "ts"])
        self.assertEqual(snap["five_hour"]["used_percentage"], 12.5)
        self.assertEqual(snap["seven_day"]["used_percentage"], 40)
        self.assertIsInstance(snap["five_hour"]["resets_at"], int)
        self.assertEqual([f for f in os.listdir(self.ug) if f.startswith(".tmp-")], [])

    def test_missing_or_invalid_data_writes_nothing(self):
        self.run_script("install.sh")
        now = time.time()
        for p in ({}, {"cost": {"total_cost_usd": 50}}, {"rate_limits": None},
                  {"rate_limits": {"five_hour": {"used_percentage": "x"}}},
                  {"rate_limits": {"five_hour": {"used_percentage": True}}},
                  {"rate_limits": {"five_hour": {"used_percentage": -1}}},
                  {"rate_limits": {"five_hour": {"resets_at": now + 99}}},
                  {"rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": 1}}},  # expired
                  [1, 2]):
            self.assertEqual(self.feed(p).returncode, 0)
        for raw in ("", "{", "null"):
            self.assertEqual(self.feed(raw, raw=True).returncode, 0)
        self.assertFalse(os.path.exists(self.snap))

    def test_partial_window_drops_the_other_one(self):
        self.run_script("install.sh")
        self.feed(self.payload(five=10, week=20, api_ms=1))
        self.feed(self.payload(five=11, week=None, api_ms=2))  # weekly missing now
        snap = self.read_snap()
        self.assertEqual(snap["five_hour"]["used_percentage"], 11)
        self.assertNotIn("seven_day", snap)  # never carry an older reading under a new ts

    def test_idle_repeats_do_not_refresh_ts_but_new_api_activity_does(self):
        self.run_script("install.sh")
        self.feed(self.payload(api_ms=1000))
        ts1 = self.read_snap()["ts"]
        for _ in range(3):
            self.feed(self.payload(api_ms=1000))  # same cached numbers, no new API call
        self.assertEqual(self.read_snap()["ts"], ts1)
        # another session re-running with older numbers must not overwrite the newer reading
        self.feed(self.payload(five=5, session="idle-other", api_ms=7))
        self.feed(self.payload(five=5, session="idle-other", api_ms=7))
        self.assertEqual(self.read_snap()["five_hour"]["used_percentage"], 5)  # first sighting counts
        self.feed(self.payload(five=12.5, api_ms=2000))  # s1 made an API call, same percent
        snap = self.read_snap()
        self.assertGreater(snap["ts"], ts1)
        self.assertEqual(snap["five_hour"]["used_percentage"], 12.5)
        ts2 = snap["ts"]
        self.feed(self.payload(five=5, session="idle-other", api_ms=7))  # idle: ignored
        self.assertEqual(self.read_snap()["ts"], ts2)

    def test_concurrent_terminals_keep_activity_and_ignore_late_callbacks(self):
        from concurrent.futures import ThreadPoolExecutor
        self.run_script("install.sh")
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(self.feed, [self.payload(five=90, session=str(i)) for i in range(6)]))
        self.assertTrue(all(r.returncode == 0 for r in results))
        with open(os.path.join(self.ug, "statusline-seen.json")) as f:
            self.assertEqual(json.load(f), {str(i): 1000 for i in range(6)})
        self.feed(self.payload(five=98, session="current", api_ms=2000))
        current = self.read_snap()
        self.feed(self.payload(five=1, session="current", api_ms=1000))
        self.assertEqual(self.read_snap(), current)
        self.assertEqual(current["five_hour"]["used_percentage"], 98)

    def test_without_activity_counter_only_changed_numbers_write(self):
        self.run_script("install.sh")
        p = self.payload()
        del p["session_id"], p["cost"]
        self.feed(p)
        ts1 = self.read_snap()["ts"]
        self.feed(p)
        self.assertEqual(self.read_snap()["ts"], ts1)
        p["rate_limits"]["five_hour"]["used_percentage"] = 13
        self.feed(p)
        snap = self.read_snap()
        self.assertGreater(snap["ts"], ts1)
        self.assertEqual(snap["five_hour"]["used_percentage"], 13)

    def test_cost_is_never_used_as_usage(self):
        self.run_script("install.sh")
        p = {"session_id": "s", "cost": {"total_cost_usd": 80.0, "total_api_duration_ms": 5}}
        self.feed(p)
        self.assertFalse(os.path.exists(self.snap))

    def test_guard_reads_what_the_wrapper_wrote(self):
        self.run_script("install.sh")
        self.feed(self.payload(five=42, week=7))
        r = subprocess.run(["/usr/bin/python3", os.path.join(self.repo, "guard", "usage_guard.py"),
                            "--status"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        status = json.loads(r.stdout)
        used = {w["name"]: w["used_pct"] for w in status["windows"]}
        self.assertEqual(used, {"five_hour": 42.0, "seven_day": 7.0})



if __name__ == "__main__":
    unittest.main()
