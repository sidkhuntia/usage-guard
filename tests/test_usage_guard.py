"""Tests for guard/usage_guard.py. Run: python3 -m unittest discover -s tests -v"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "..", "guard", "usage_guard.py")
sys.path.insert(0, os.path.join(HERE, "..", "guard"))
import usage_guard as ug  # noqa: E402

NOW = 1796700000.0  # fixed clock for deterministic tests


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(epoch))


def t3_event_line(ts, five=0.10, seven=0.10, five_reset=NOW + 3600, seven_reset=NOW + 86400,
                  overage=False, status="allowed"):
    """Both windows are present by default (strict mode blocks partial readings);
    pass five=None / seven=None to leave one out."""
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resetsAt": five_reset, "status": status}
    if seven is not None:
        windows["seven_day"] = {"utilization": seven, "resetsAt": seven_reset, "status": "allowed"}
    payload = {"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "isUsingOverage": overage, "overageStatus": "allowed",
        "unifiedWindows": windows}, "written_at": iso(ts)}
    return "[%s] NTIVE: %s" % (iso(ts), json.dumps({
        "provider": "claudeAgent", "kind": "protocol",
        "event": {"direction": "incoming", "stage": "decoded", "payload": payload}},
        separators=(",", ":")))


def assistant_line(ts, text):
    payload = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    return "[%s] NTIVE: %s" % (iso(ts), json.dumps({"event": {"payload": payload}}, separators=(",", ":")))


class GuardTestCase(unittest.TestCase):
    # Most tests pin down strict mode and early hard stops, which are opt-in; None keeps the defaults.
    policy = dict(five_hour_threshold=95, seven_day_threshold=95, strict=True, settle_after=0)

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="usage-guard-test-")
        self.paths = ug.Paths(self.home)
        self.logs = os.path.join(self.home, ".t3", "userdata", "logs", "provider")
        os.makedirs(self.logs)
        os.makedirs(self.paths.dir)
        if self.policy:
            ug.update_policy(self.paths, **self.policy)

    def tearDown(self):
        shutil.rmtree(self.home)

    def write_log(self, name, lines, mtime=None):
        path = os.path.join(self.logs, "events.%s.log" % name)
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def write_snapshot(self, ts, five=None, seven=None, five_reset=NOW + 3600):
        snap = {"ts": ts, "five_hour": None, "seven_day": None, "cost": 1.0}
        if five is not None:
            snap["five_hour"] = {"used_percentage": five, "resets_at": five_reset}
        if seven is not None:
            snap["seven_day"] = {"used_percentage": seven, "resets_at": NOW + 86400}
        with open(self.paths.snapshot, "w") as f:
            json.dump(snap, f)

    def write_file(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def hook(self, stdin='{"hook_event_name":"PreToolUse","session_id":"s1","cwd":"/x"}', now=NOW):
        return ug.run_hook(self.paths, stdin, now)


class ReadT3(GuardTestCase):
    def test_reads_utilization_as_percent(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.72, seven=0.56)])
        r = ug.read_t3(self.paths)
        self.assertEqual(r["source"], "t3")
        self.assertAlmostEqual(r["windows"]["five_hour"][0], 72.0)
        self.assertAlmostEqual(r["windows"]["seven_day"][0], 56.0)

    def test_newest_event_in_file_wins(self):
        self.write_log("a", [t3_event_line(NOW - 300, five=0.10), t3_event_line(NOW - 60, five=0.90)])
        self.assertAlmostEqual(ug.read_t3(self.paths)["windows"]["five_hour"][0], 90.0)

    def test_newest_event_across_files_wins_regardless_of_mtime_order(self):
        self.write_log("old-content", [t3_event_line(NOW - 600, five=0.20)], mtime=NOW)
        self.write_log("new-content", [t3_event_line(NOW - 30, five=0.80)], mtime=NOW - 1000)
        self.assertAlmostEqual(ug.read_t3(self.paths)["windows"]["five_hour"][0], 80.0)

    def test_ignores_assistant_text_that_mentions_the_event(self):
        # The model talking about rate_limit_event must not be mistaken for one.
        trap = 'saw "payload":{"type":"rate_limit_event","rate_limit_info":{} in the log'
        self.write_log("a", [t3_event_line(NOW - 300, five=0.30), assistant_line(NOW - 10, trap)])
        self.assertAlmostEqual(ug.read_t3(self.paths)["windows"]["five_hour"][0], 30.0)

    def test_skips_corrupt_line_and_uses_previous_event(self):
        good = t3_event_line(NOW - 300, five=0.40)
        corrupt = t3_event_line(NOW - 10, five=0.99)[:-40]
        self.write_log("a", [good, corrupt])
        self.assertAlmostEqual(ug.read_t3(self.paths)["windows"]["five_hour"][0], 40.0)

    def test_partial_first_line_from_tail_seek(self):
        filler = assistant_line(NOW - 400, "x" * 5000)
        self.write_log("a", [t3_event_line(NOW - 500, five=0.11), filler, t3_event_line(NOW - 5, five=0.55)])
        old = ug.TAIL_BYTES
        ug.TAIL_BYTES = 3000  # seek lands mid-file, inside the filler line
        try:
            self.assertAlmostEqual(ug.read_t3(self.paths)["windows"]["five_hour"][0], 55.0)
        finally:
            ug.TAIL_BYTES = old

    def test_overage_flag(self):
        self.write_log("a", [t3_event_line(NOW, five=1.0, overage=True, status="rejected")])
        self.assertTrue(ug.read_t3(self.paths)["using_overage"])

    def test_no_logs(self):
        self.assertIsNone(ug.read_t3(self.paths))


class Evaluate(GuardTestCase):
    def test_below_threshold_allows(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.94, seven=0.5)])
        s = ug.evaluate(self.paths, NOW)
        self.assertFalse(s["blocking"])
        self.assertEqual(s["source"], "t3")
        self.assertEqual([w["label"] for w in s["windows"]], ["5h", "7d"])

    def test_at_threshold_blocks(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.95)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertIn("5h window at 95%", s["reasons"][0])
        self.assertEqual(s["resume_at"], NOW + 3600)

    def test_seven_day_window_blocks_too(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.10, seven=0.97)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertIn("7d", s["reasons"][0])

    def test_expired_window_is_ignored(self):
        # strict off isolates the window logic; strict on blocks an expired reading (test_policy.py)
        ug.update_policy(self.paths, strict=False)
        self.write_log("a", [t3_event_line(NOW - 7200, five=0.99, five_reset=NOW - 10)])
        s = ug.evaluate(self.paths, NOW)
        self.assertFalse(s["blocking"])
        self.assertTrue(s["windows"][0]["expired"])

    def test_window_resetting_exactly_now_is_expired(self):
        ug.update_policy(self.paths, strict=False)
        self.write_log("a", [t3_event_line(NOW - 7200, five=0.99, five_reset=NOW)])
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])

    def test_overage_blocks_even_below_threshold(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.50, overage=True)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertIn("overage", s["reasons"][0])

    def test_custom_threshold(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.81)])
        ug.update_policy(self.paths, five_hour_threshold=80)
        self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"])

    def test_invalid_legacy_threshold_is_ignored(self):
        for bad in ("abc", "0", "150", ""):
            self.write_file(self.paths.threshold, bad)
            self.assertIsNone(ug.legacy_threshold(self.paths), bad)

    def test_fresher_snapshot_beats_t3(self):
        self.write_log("a", [t3_event_line(NOW - 600, five=0.20)])
        self.write_snapshot(NOW - 5, five=96.0)
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual(s["source"], "statusline")
        self.assertTrue(s["blocking"])

    def test_fresher_t3_beats_snapshot(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.20)])
        self.write_snapshot(NOW - 600, five=96.0)
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual(s["source"], "t3")
        self.assertFalse(s["blocking"])

    def test_snapshot_without_rate_limits_is_ignored(self):
        self.write_snapshot(NOW)
        self.assertIsNone(ug.read_snapshot(self.paths))

    def test_no_data_allows_only_with_strict_off(self):
        ug.update_policy(self.paths, strict=False)
        s = ug.evaluate(self.paths, NOW)
        self.assertFalse(s["blocking"])
        self.assertIsNone(s["source"])
        self.assertIsNotNone(s["data_issue"])  # still reported, just not enforced


class Pause(GuardTestCase):
    def setUp(self):
        GuardTestCase.setUp(self)
        self.write_log("a", [t3_event_line(NOW - 60, five=0.97)])

    def test_timed_pause_allows_then_expires(self):
        ug.set_pause(self.paths, NOW + 600)
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["paused"] and s["would_block"])
        self.assertFalse(s["blocking"])
        self.assertEqual(self.hook(), "")
        # After the pause ends it blocks again and the stale file is removed.
        self.assertNotEqual(self.hook(now=NOW + 601), "")
        self.assertFalse(os.path.exists(self.paths.pause))

    def test_timed_pause_still_stops_paid_credits(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, overage=True, status="rejected")])
        ug.set_pause(self.paths, NOW + 600)
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertIn("timed pause", s["reasons"][0])

    def test_timed_pause_stops_full_window_without_overage_flag(self):
        ug.set_pause(self.paths, NOW + 600)
        for kw in ({"five": 1.0}, {"seven": 1.0}, {"five": 1.2}):
            self.write_log("a", [t3_event_line(NOW - 5, **kw)])
            s = ug.evaluate(self.paths, NOW)
            self.assertFalse(s["using_overage"])
            self.assertTrue(s["blocking"], kw)
            self.assertIn("timed pause", s["reasons"][0])

    def test_snapshot_exhaustion_does_not_claim_a_charge(self):
        ug.set_pause(self.paths, NOW + 600)
        self.write_snapshot(NOW, five=100, seven=10)
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertFalse(s["using_overage"])
        self.assertIn("5h limit used up", s["reasons"][0])

    def test_timed_pause_ignores_expired_full_window(self):
        ug.update_policy(self.paths, strict=False)  # strict would block the expired reading itself
        ug.set_pause(self.paths, NOW + 600)
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, five_reset=NOW - 1)])
        s = ug.evaluate(self.paths, NOW)
        self.assertFalse(s["blocking"])

    def test_timed_pause_allows_just_below_full_window(self):
        # 99.96% rounds to 100.0 in the report but is not exhausted: raw value decides.
        ug.set_pause(self.paths, NOW + 600)
        self.write_log("a", [t3_event_line(NOW - 5, five=0.9996, seven=0.995)])
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual(s["windows"][0]["used_pct"], 100.0)
        self.assertTrue(s["would_block"])
        self.assertFalse(s["blocking"])

    def test_off_allows_full_window_only_when_credits_are_allowed(self):
        ug.set_pause(self.paths, None)
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, seven=1.0)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"] and s["protection_blocking"])  # credits default to block
        self.assertIn("Off doesn't allow paid credits", s["reasons"][0])
        ug.update_policy(self.paths, credits_allowed=True)
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])

    def test_open_ended_pause_allows_paid_credits_only_when_credits_are_allowed(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, overage=True, status="rejected")])
        ug.set_pause(self.paths, None)
        self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"])
        ug.update_policy(self.paths, credits_allowed=True)
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])

    def test_legacy_disable_file_is_an_open_ended_pause(self):
        self.write_file(self.paths.legacy_disable, "")
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["paused"])
        self.assertIsNone(s["paused_until"])
        self.assertFalse(s["blocking"])

    def test_resume_clears_both_pause_files(self):
        self.write_file(self.paths.legacy_disable, "")
        ug.set_pause(self.paths, None)
        ug.run_cli(self.paths, ["--resume"], NOW)
        self.assertFalse(os.path.exists(self.paths.pause))
        self.assertFalse(os.path.exists(self.paths.legacy_disable))
        self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"])

    def test_pause_until_reset(self):
        s = json.loads(ug.run_cli(self.paths, ["--pause", "reset"], NOW))
        self.assertEqual(s["paused_until"], NOW + 3600)

    def test_pause_seconds_and_forever(self):
        s = json.loads(ug.run_cli(self.paths, ["--pause", "1800"], NOW))
        self.assertEqual(s["paused_until"], NOW + 1800)
        s = json.loads(ug.run_cli(self.paths, ["--pause", "forever"], NOW))
        self.assertTrue(s["paused"])
        self.assertIsNone(s["paused_until"])

    def test_set_pause_replaces_legacy_disable(self):
        self.write_file(self.paths.legacy_disable, "")
        ug.set_pause(self.paths, NOW + 60)
        self.assertFalse(os.path.exists(self.paths.legacy_disable))


class Hook(GuardTestCase):
    def test_block_output_shape_and_side_effects(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.99)])
        out = json.loads(self.hook())
        self.assertEqual(set(out), {"continue", "stopReason"})
        self.assertIs(out["continue"], False)
        self.assertIn("Usage guard", out["stopReason"])
        beat = ug.read_json(self.paths.heartbeat)
        self.assertEqual((beat["decision"], beat["event"], beat["session_id"]), ("block", "PreToolUse", "s1"))
        self.assertEqual(ug.read_json(self.paths.last_block)["ts"], NOW)
        with open(self.paths.log) as f:
            self.assertIn("BLOCK PreToolUse", f.read())

    def test_allow_writes_heartbeat_only(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.10)])
        self.assertEqual(self.hook(), "")
        self.assertEqual(ug.read_json(self.paths.heartbeat)["decision"], "allow")
        self.assertIsNone(ug.read_json(self.paths.last_block))

    def test_garbage_stdin_is_tolerated(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.99)])
        for stdin in ("", "not json", "[1,2]"):
            self.assertNotEqual(self.hook(stdin), "", repr(stdin))


class TestOverride(GuardTestCase):
    def setUp(self):
        GuardTestCase.setUp(self)
        self.write_log("a", [t3_event_line(NOW - 60, five=0.20)])
        ug.set_pause(self.paths, None)

    def override(self, **kw):
        o = dict(cwd_prefix="/proj", expires=NOW + 60, threshold=1, ignore_pause=True)
        o.update(kw)
        with open(self.paths.test_override, "w") as f:
            json.dump(o, f)

    def hook_in(self, cwd, session="s1", now=NOW):
        return self.hook(json.dumps({"hook_event_name": "PreToolUse", "cwd": cwd, "session_id": session}), now)

    def test_blocks_only_matching_cwd(self):
        self.override()
        self.assertNotEqual(self.hook_in("/proj"), "")
        self.assertNotEqual(self.hook_in("/proj/sub"), "")
        self.assertEqual(self.hook_in("/project-other"), "")
        self.assertEqual(self.hook_in("/elsewhere"), "")

    def test_excluded_session_is_untouched(self):
        self.override(exclude_session="me")
        self.assertEqual(self.hook_in("/proj", session="me"), "")
        self.assertNotEqual(self.hook_in("/proj", session="child"), "")

    def test_test_blocks_are_not_recorded_as_real_stops(self):
        self.override()
        self.hook_in("/proj")
        self.assertIsNone(ug.read_json(self.paths.last_block))
        with open(self.paths.log) as f:
            self.assertIn("BLOCK[test]", f.read())

    def test_expires_and_is_deleted(self):
        self.override()
        self.assertEqual(self.hook_in("/proj", now=NOW + 61), "")
        self.assertFalse(os.path.exists(self.paths.test_override))


class Subprocess(GuardTestCase):
    """Run the real script the way Claude Code does, under both interpreters."""

    def run_script(self, python, args=(), stdin="{}"):
        env = dict(os.environ, HOME=self.home)
        return subprocess.run([python, GUARD] + list(args), input=stdin, env=env,
                              capture_output=True, text=True, timeout=30)

    def interpreters(self):
        found = []
        for p in ("/usr/bin/python3", sys.executable):
            if os.path.exists(p) and p not in found:
                found.append(p)
        return found

    def test_hook_blocks_and_allows_on_every_interpreter(self):
        for python in self.interpreters():
            with self.subTest(python=python):
                self.write_log("a", [t3_event_line(time.time() - 60, five=0.99, five_reset=time.time() + 3600,
                                                   seven_reset=time.time() + 86400)])
                r = self.run_script(python)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(json.loads(r.stdout)["continue"], False)
                self.write_log("a", [t3_event_line(time.time() - 60, five=0.10, five_reset=time.time() + 3600,
                                                   seven_reset=time.time() + 86400)])
                r = self.run_script(python)
                self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_cli_status_is_json(self):
        r = self.run_script(self.interpreters()[0], ["--status"])
        s = json.loads(r.stdout)
        self.assertEqual(s["version"], ug.VERSION)
        self.assertIn("windows", s)

    def test_unwritable_guard_dir_still_blocks(self):
        # Heartbeat/log writes fail, but the decision must still be made.
        shutil.rmtree(self.paths.dir)
        self.write_file(self.paths.dir, "not a dir")
        self.write_log("a", [t3_event_line(time.time() - 60, five=1.0, five_reset=time.time() + 3600)])
        r = self.run_script(self.interpreters()[0])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIs(json.loads(r.stdout)["continue"], False)


class InternalError(GuardTestCase):
    """An internal error fails closed in strict mode and open without it (the default)."""

    def crash(self):
        import io
        from unittest import mock

        def boom(*a, **k):
            raise RuntimeError("kaboom")

        out = io.StringIO()
        with mock.patch.object(ug, "run_hook", boom), \
                mock.patch.object(ug, "Paths", lambda: self.paths), \
                mock.patch("sys.stdin", io.StringIO("{}")), mock.patch("sys.stdout", out):
            self.assertEqual(ug.main([]), 0)
        with open(self.paths.log) as f:
            self.assertIn("kaboom", f.read())
        return out.getvalue()

    def test_strict_internal_error_blocks_and_logs(self):
        out = json.loads(self.crash())
        self.assertIs(out["continue"], False)
        self.assertIn("--strict off", out["stopReason"])

    def test_strict_off_internal_error_allows_and_logs(self):
        ug.update_policy(self.paths, strict=False)
        self.assertEqual(self.crash(), "")

    def test_corrupt_policy_file_gets_the_default(self):
        self.write_file(self.paths.policy, "{not json")
        self.assertEqual(self.crash(), "")


class Performance(GuardTestCase):
    def test_large_logs_stay_fast(self):
        filler = assistant_line(NOW - 1000, "y" * 2000)
        lines = [filler] * 30000  # ~60 MB per file
        for i in range(8):
            self.write_log("big%d" % i, lines + [t3_event_line(NOW - i, five=0.5)])
        start = time.time()
        r = ug.read_t3(self.paths)
        elapsed = time.time() - start
        self.assertAlmostEqual(r["windows"]["five_hour"][0], 50.0)
        self.assertLess(elapsed, 1.0, "read_t3 took %.2fs" % elapsed)


@unittest.skipUnless(glob.glob(os.path.expanduser("~/.t3/userdata/logs/provider/events.*")), "no T3 logs")
class RealT3Logs(unittest.TestCase):
    """Read-only smoke test against this machine's real T3 Code logs."""

    def test_real_logs_parse(self):
        r = ug.read_t3(ug.Paths())
        self.assertIsNotNone(r, "no rate_limit_event found in real T3 logs")
        self.assertIn("five_hour", r["windows"])
        self.assertTrue(0 <= r["windows"]["five_hour"][0] <= 100)
        self.assertLess(time.time() - r["ts"], 7 * 86400)


if __name__ == "__main__":
    unittest.main()
