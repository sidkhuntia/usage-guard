"""Policy engine: independent 5h/7d stops, credits allow|block, strict data protection, and the
status contract. Run: python3 -m unittest discover -s tests -v

Decision table these tests pin down:
  early percentage stop  (a window >= its own limit)   lifted by pause / Off / exempt
  credit stop            (active window >= 100% or reported overage, credits blocked)
                                                        lifted ONLY by `--credits allow`
  strict data stop       (missing/partial/stale/invalid/expired reading, or a guard error)
                                                        one explicit refresh prompt or `--strict off`
"""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from test_chat_rules import SID, ChatCase, dollars, row
from test_usage_guard import GUARD, NOW, GuardTestCase, t3_event_line, ug

STATUS_KEYS = {"five_hour_threshold", "seven_day_threshold", "credits_allowed", "strict", "data_issue",
               "protection_blocking", "paid_usd", "provider", "account_id"}


DEFAULTS = {"wrap_up_five_hour": 90.0, "wrap_up_seven_day": 95.0,
            "five_hour_threshold": 100.0, "seven_day_threshold": 100.0,
            "credits_allowed": False, "strict": False, "usage_api": True, "settle_after": 3600}


class PolicyStore(GuardTestCase):
    policy = None

    def stored(self, text):
        os.makedirs(self.paths.account_dir, exist_ok=True)
        self.write_file(self.paths.policy, text if isinstance(text, str) else json.dumps(text))
        return ug.load_policy(self.paths)

    def test_defaults(self):
        self.assertEqual(ug.load_policy(self.paths), DEFAULTS)

    def test_lives_under_provider_and_account_namespace(self):
        ug.update_policy(self.paths, five_hour_threshold=80)
        want = os.path.join(self.paths.dir, "providers", "claude", "accounts", "default", "policy.json")
        self.assertEqual(self.paths.policy, want)
        stored = ug.read_json(want)
        self.assertEqual((stored["version"], stored["provider"], stored["account_id"]), (2, "claude", "default"))
        self.assertEqual(stored["five_hour_threshold"], 80.0)

    def test_version_1_levels_become_wrap_up_levels(self):
        old = {"version": 1, "five_hour_threshold": 85.0, "seven_day_threshold": 95.0,
               "credits_allowed": True, "strict": True, "usage_api": False}
        want = dict(DEFAULTS, wrap_up_five_hour=85.0, credits_allowed=True, usage_api=False)
        self.assertEqual(self.stored(old), want)
        ug.update_policy(self.paths, settle_after=60)  # the first change writes version 2
        self.assertEqual(ug.load_policy(self.paths), dict(want, settle_after=60))
        self.assertEqual(self.stored(dict(old, five_hour_threshold=95.0))["wrap_up_five_hour"], 90.0)

    def test_legacy_threshold_file_seeds_both_wrap_up_levels(self):
        self.write_file(self.paths.threshold, "88\n")
        p = ug.load_policy(self.paths)
        self.assertEqual((p["wrap_up_five_hour"], p["wrap_up_seven_day"]), (88.0, 88.0))
        self.assertFalse(os.path.exists(self.paths.policy))  # reading never writes
        ug.update_policy(self.paths, wrap_up_five_hour=70)
        os.remove(self.paths.threshold)  # no longer needed
        p = ug.load_policy(self.paths)
        self.assertEqual((p["wrap_up_five_hour"], p["wrap_up_seven_day"]), (70.0, 88.0))

    def test_corrupt_or_hand_edited_policy_never_allows_credits(self):
        for text in ("{not json", "[]", "null",
                     {"version": 2, "strict": "off", "credits_allowed": "true", "five_hour_threshold": "abc",
                      "wrap_up_five_hour": 0, "settle_after": -5},
                     {"version": 2, "strict": 1, "credits_allowed": 1, "seven_day_threshold": 500,
                      "settle_after": "soon"}):
            self.assertEqual(self.stored(text), DEFAULTS, text)

    def test_each_field_falls_back_on_its_own(self):
        p = self.stored({"version": 2, "five_hour_threshold": 80, "wrap_up_seven_day": "x", "strict": True})
        self.assertEqual(p, dict(DEFAULTS, five_hour_threshold=80.0, strict=True))

    def test_invalid_update_writes_nothing(self):
        for bad in (0, 101, "abc", float("nan"), float("inf"), True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ug.update_policy(self.paths, wrap_up_five_hour=60, seven_day_threshold=bad)
        with self.assertRaises(ValueError):
            ug.update_policy(self.paths, nonsense=1)
        self.assertFalse(os.path.exists(self.paths.policy))


class PolicyCli(GuardTestCase):
    def cli(self, *argv):
        return json.loads(ug.run_cli(self.paths, list(argv), NOW))

    def test_five_hour_and_seven_day_are_independent(self):
        s = self.cli("--five-hour", "80")
        self.assertEqual((s["five_hour_threshold"], s["seven_day_threshold"]), (80.0, 95.0))
        s = self.cli("--seven-day", "60")
        self.assertEqual((s["five_hour_threshold"], s["seven_day_threshold"]), (80.0, 60.0))
        self.assertEqual(s["threshold"], 60.0)  # legacy field: the stricter of the two

    def test_legacy_threshold_sets_both(self):
        self.cli("--five-hour", "80")
        s = self.cli("--threshold", "70")
        self.assertEqual((s["five_hour_threshold"], s["seven_day_threshold"]), (70.0, 70.0))

    def test_flags_combine_and_later_wins(self):
        s = self.cli("--threshold", "70", "--five-hour", "85", "--credits", "allow", "--strict", "off")
        self.assertEqual((s["five_hour_threshold"], s["seven_day_threshold"]), (85.0, 70.0))
        self.assertTrue(s["credits_allowed"])
        self.assertFalse(s["strict"])
        s = self.cli("--credits", "block", "--strict", "on")
        self.assertFalse(s["credits_allowed"])
        self.assertTrue(s["strict"])

    def test_bad_values_are_rejected_and_change_nothing(self):
        self.cli("--five-hour", "80")
        before = ug.read_text(self.paths.policy)
        for argv in (["--five-hour", "0"], ["--seven-day", "101"], ["--threshold", "abc"],
                     ["--credits", "maybe"], ["--strict", "maybe"], ["--strict"],
                     ["--five-hour", "70", "--seven-day", "nope"],
                     ["--credits", "allow", "--strict", "perhaps"]):
            with self.assertRaises(SystemExit, msg=argv):
                ug.run_cli(self.paths, argv, NOW)
            self.assertEqual(ug.read_text(self.paths.policy), before, argv)

    def test_strict_off_repairs_a_corrupt_policy_file(self):
        self.write_file(self.paths.policy, "{not json")
        s = self.cli("--strict", "off")
        self.assertFalse(s["strict"])
        self.assertEqual(s["wrap_up_five_hour"], 90.0)
        self.assertFalse(s["credits_allowed"])


class WithoutStrict(GuardTestCase):
    """The defaults: unreadable usage is reported, never a stop. A used-up limit still is one."""
    policy = None

    def test_missing_data_does_not_stop(self):
        s = ug.evaluate(self.paths, NOW)
        self.assertIn("no usage reading", s["data_issue"])
        self.assertFalse(s["blocking"] or s["would_block"])
        self.assertEqual(self.hook(), "")

    def test_an_old_reading_of_a_full_window_still_stops(self):
        self.write_log("a", [t3_event_line(NOW - 1800, five=1.0)])
        s = ug.evaluate(self.paths, NOW)
        self.assertIn("stale", s["data_issue"])
        self.assertTrue(s["protection_blocking"])
        out = json.loads(self.hook())["stopReason"]
        self.assertIn("5h limit used up", out)
        self.assertIn("Resumes automatically in 1h00m", out)
        self.assertNotIn("Pause", out)

    def test_an_early_stop_of_100_is_no_early_stop(self):
        ug.update_policy(self.paths, credits_allowed=True)
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, overage=True)])
        self.assertFalse(ug.evaluate(self.paths, NOW)["would_block"])
        self.assertEqual(self.hook(), "")


class StatusContract(GuardTestCase):
    def test_contract_fields_and_types(self):
        self.write_log("a", [t3_event_line(NOW - 60, five=0.40, seven=0.30)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(STATUS_KEYS <= set(s), STATUS_KEYS - set(s))
        self.assertEqual((s["provider"], s["account_id"]), ("claude", "default"))
        self.assertEqual((s["five_hour_threshold"], s["seven_day_threshold"]), (95.0, 95.0))
        self.assertIs(s["credits_allowed"], False)
        self.assertIs(s["strict"], True)
        self.assertIsNone(s["data_issue"])
        self.assertIs(s["protection_blocking"], False)
        self.assertIsNone(s["paid_usd"])
        self.assertIs(s["blocking"], False)
        self.assertEqual([w["threshold"] for w in s["windows"]], [95.0, 95.0])
        json.dumps(s)  # serialisable

    def test_cli_status_carries_the_contract(self):
        s = json.loads(ug.run_cli(self.paths, ["--status"], NOW))
        self.assertTrue(STATUS_KEYS <= set(s))
        self.assertEqual(s["sessions"], [])

    def test_paid_usd_is_unknown_not_zero_even_with_overage_and_estimated_cost(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, overage=True, status="rejected")])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["using_overage"])
        self.assertIsNone(s["paid_usd"])
        self.assertNotEqual(s["paid_usd"], 0)

    def test_data_issue_is_reported_but_only_strict_enforces_it(self):
        s = ug.evaluate(self.paths, NOW)  # no data at all
        self.assertIn("no usage reading", s["data_issue"])
        self.assertTrue(s["protection_blocking"] and s["blocking"])
        ug.update_policy(self.paths, strict=False)
        s = ug.evaluate(self.paths, NOW)
        self.assertIn("no usage reading", s["data_issue"])
        self.assertFalse(s["protection_blocking"] or s["blocking"])

    def test_protection_blocking_is_set_for_credit_stop_not_for_early_stop(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.96)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertFalse(s["protection_blocking"])  # an early stop is not protection
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0)])
        self.assertTrue(ug.evaluate(self.paths, NOW)["protection_blocking"])


class IndependentThresholds(GuardTestCase):
    def test_each_window_uses_its_own_limit(self):
        ug.update_policy(self.paths, five_hour_threshold=90, seven_day_threshold=98)
        self.write_log("a", [t3_event_line(NOW - 5, five=0.91, seven=0.97)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertEqual(len(s["reasons"]), 1)
        self.assertIn("5h window at 91%", s["reasons"][0])
        self.write_log("a", [t3_event_line(NOW - 5, five=0.89, seven=0.97)])
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])  # 7d limit is 98
        self.write_log("a", [t3_event_line(NOW - 5, five=0.89, seven=0.98)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertIn("7d window at 98%", s["reasons"][0])

    def test_seven_day_only_limit_does_not_stop_five_hour(self):
        ug.update_policy(self.paths, seven_day_threshold=50)
        self.write_log("a", [t3_event_line(NOW - 5, five=0.90, seven=0.40)])
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])
        self.write_log("a", [t3_event_line(NOW - 5, five=0.10, seven=0.50)])
        self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"])

    def test_five_hour_reset_cannot_clear_an_active_weekly_stop(self):
        # 5h window reset, 7d still at 96%: the weekly stop stands.
        ug.update_policy(self.paths, strict=False)
        self.write_log("a", [t3_event_line(NOW - 5, five=0.99, seven=0.96, five_reset=NOW - 1)])
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertTrue(s["windows"][0]["expired"])
        self.assertIn("7d window at 96%", s["reasons"][0])

    def test_resume_at_is_the_reset_of_the_window_that_blocks(self):
        ug.update_policy(self.paths, five_hour_threshold=90, seven_day_threshold=98)
        self.write_log("a", [t3_event_line(NOW - 5, five=0.50, seven=0.99)])
        self.assertEqual(ug.evaluate(self.paths, NOW)["resume_at"], NOW + 86400)

    def test_override_threshold_applies_to_both(self):
        ug.update_policy(self.paths, five_hour_threshold=99, seven_day_threshold=99)
        self.write_log("a", [t3_event_line(NOW - 5, five=0.30, seven=0.30)])
        s = ug.evaluate(self.paths, NOW, {"threshold": 20})
        self.assertEqual(len(s["reasons"]), 2)

    def test_unknown_window_uses_the_stricter_limit(self):
        ug.update_policy(self.paths, five_hour_threshold=60, seven_day_threshold=90)
        self.assertEqual(ug.window_limit("seven_day_opus", 60.0, 90.0), 90.0)
        self.assertEqual(ug.window_limit("five_hour", 60.0, 90.0), 60.0)
        self.assertEqual(ug.window_limit("monthly", 60.0, 90.0), 60.0)


class StrictData(GuardTestCase):
    """Every unreliable reading stops, says why, and is let through only by `--strict off`."""

    def assertStrictStop(self, fragment, now=NOW):
        s = ug.evaluate(self.paths, now)
        self.assertTrue(s["blocking"] and s["protection_blocking"], s["data_issue"])
        self.assertIn(fragment, s["data_issue"])
        self.assertIn(fragment, s["reasons"][0])
        out = json.loads(self.hook(now=now))
        self.assertIs(out["continue"], False)
        self.assertIn(fragment, out["stopReason"])
        self.assertIn("--strict off", out["stopReason"])
        ug.update_policy(self.paths, strict=False)
        try:
            s = ug.evaluate(self.paths, now)
            self.assertFalse(s["blocking"])
            self.assertIn(fragment, s["data_issue"])  # still reported
            self.assertEqual(self.hook(now=now), "")
        finally:
            ug.update_policy(self.paths, strict=True)

    def test_missing(self):
        self.assertStrictStop("no usage reading")

    def test_partial_t3_missing_either_window(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=None)])
        self.assertStrictStop("7d window missing")
        self.write_log("a", [t3_event_line(NOW - 5, five=None, seven=0.2)])
        self.assertStrictStop("5h window missing")

    def test_partial_snapshot(self):
        self.write_snapshot(NOW - 5, five=20)
        self.assertStrictStop("7d window missing")

    def test_window_without_reset_time_is_partial(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2, seven_reset=None)])
        self.assertStrictStop("7d reset time missing")

    def test_stale_boundary_is_fifteen_minutes(self):
        self.write_log("a", [t3_event_line(NOW - 900, five=0.2, seven=0.2)])
        s = ug.evaluate(self.paths, NOW)
        self.assertIsNone(s["data_issue"])  # exactly 15 min is still fresh
        self.assertFalse(s["blocking"])
        self.write_log("a", [t3_event_line(NOW - 901, five=0.2, seven=0.2)])
        self.assertStrictStop("stale")

    def test_stale_snapshot(self):
        self.write_snapshot(NOW - 3600, five=20, seven=20)
        self.assertStrictStop("stale")

    def test_invalid_values(self):
        for bad in ("abc", -0.5, float("nan"), float("inf"), True, [1], {"a": 1}):
            self.write_log("a", [t3_event_line(NOW - 5, five=bad, seven=0.2)])
            self.assertStrictStop("5h usage value is invalid")

    def test_invalid_reset_time(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2, seven_reset="soon")])
        self.assertStrictStop("7d reset time is invalid")

    def test_invalid_window_entry(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2).replace(
            '"seven_day":{"utilization":0.2,"resetsAt":%s,"status":"allowed"}' % (NOW + 86400),
            '"seven_day":"oops"')])
        self.assertStrictStop("7d window entry is invalid")

    def test_invalid_newest_event_is_not_masked_by_an_older_good_one(self):
        self.write_log("a", [t3_event_line(NOW - 120, five=0.2, seven=0.2),
                             t3_event_line(NOW - 5, five="garbage", seven=0.2)])
        self.assertStrictStop("5h usage value is invalid")

    def test_invalid_snapshot_values_and_timestamp(self):
        self.write_file(self.paths.snapshot, json.dumps({
            "ts": NOW - 5, "five_hour": {"used_percentage": "lots", "resets_at": NOW + 60},
            "seven_day": {"used_percentage": 10, "resets_at": NOW + 600}}))
        self.assertStrictStop("5h usage value is invalid")
        self.write_file(self.paths.snapshot, json.dumps({
            "ts": "yesterday", "five_hour": {"used_percentage": 1, "resets_at": NOW + 60},
            "seven_day": {"used_percentage": 10, "resets_at": NOW + 600}}))
        self.assertStrictStop("invalid timestamp")

    def test_corrupt_snapshot_alone_is_invalid_but_never_masks_good_data(self):
        self.write_file(self.paths.snapshot, "{not json")
        self.assertStrictStop("unreadable")
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2)])
        s = ug.evaluate(self.paths, NOW)
        self.assertIsNone(s["data_issue"])
        self.assertEqual(s["source"], "t3")

    def test_expired_reading(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2, five_reset=NOW - 1)])
        self.assertStrictStop("5h reading expired")
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2, seven_reset=NOW)])
        self.assertStrictStop("7d reading expired")

    def test_future_dated_reading_is_invalid_and_does_not_shadow_a_real_one(self):
        self.write_snapshot(NOW + 7200, five=1, seven=1)
        self.assertStrictStop("future")
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2)])
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual((s["source"], s["data_issue"]), ("t3", None))

    def test_reader_exception(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2)])
        with mock.patch.object(ug, "read_t3", side_effect=RuntimeError("disk on fire")):
            self.assertStrictStop("could not read usage from the T3 logs")
        self.assertIn("disk on fire", ug.read_text(self.paths.log))

    def test_reader_exception_blocks_even_when_the_other_source_looks_fine(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2)])
        with mock.patch.object(ug, "read_snapshot", side_effect=ValueError("boom")):
            self.assertStrictStop("statusline snapshot")

    def test_evaluation_failure_blocks_and_status_still_renders(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2)])
        with mock.patch.object(ug, "load_reading", side_effect=RuntimeError("kaboom")):
            self.assertStrictStop("guard error (RuntimeError)")
            ug.update_policy(self.paths, strict=True)
            s = json.loads(ug.run_cli(self.paths, ["--status"], NOW))  # the app can still show it
            self.assertTrue(STATUS_KEYS <= set(s))
            self.assertIn("guard error", s["data_issue"])

    def test_reliable_reading_is_not_blocked(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=0.2, seven=0.2)])
        s = ug.evaluate(self.paths, NOW)
        self.assertIsNone(s["data_issue"])
        self.assertFalse(s["blocking"])
        self.assertEqual(self.hook(), "")

    def test_block_is_recorded_for_the_app(self):
        self.hook()
        lb = ug.read_json(self.paths.last_block)
        self.assertEqual(lb["scope"], "global")
        self.assertIn("usage data unreliable", lb["reasons"][0])
        self.assertEqual(ug.read_json(self.paths.heartbeat)["decision"], "block")


class BypassRules(GuardTestCase):
    """Pause / Off / exempt relax the early percentages only."""

    def good(self, **kw):
        kw.setdefault("five", 0.20)
        self.write_log("a", [t3_event_line(NOW - 5, **kw)])

    def test_pause_and_off_lift_early_stop_but_not_strict(self):
        for until in (NOW + 600, None):
            ug.set_pause(self.paths, until)
            self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"], until)  # no data, strict
            self.assertNotEqual(self.hook(), "", until)
            self.good(five=0.97)  # data fine, early stop only
            s = ug.evaluate(self.paths, NOW)
            self.assertFalse(s["blocking"], until)
            self.assertTrue(s["would_block"])
            self.assertEqual(self.hook(), "")
            os.remove(self.logs + "/events.a.log")

    def test_pause_and_off_lift_early_stop_but_not_the_credit_stop(self):
        self.good(five=1.0, seven=0.5)
        for until in (NOW + 600, None):
            ug.set_pause(self.paths, until)
            s = ug.evaluate(self.paths, NOW)
            self.assertTrue(s["blocking"] and s["protection_blocking"], until)
            self.assertIn("5h limit used up", s["reasons"][0])
            self.assertNotEqual(self.hook(), "")
        self.good(five=0.5, seven=0.5, overage=True)
        for until in (NOW + 600, None):
            ug.set_pause(self.paths, until)
            s = ug.evaluate(self.paths, NOW)
            self.assertTrue(s["protection_blocking"], until)
            self.assertIn("overage", s["reasons"][0])

    def test_reported_overage_below_every_threshold_stops_when_credits_are_blocked(self):
        self.good(five=0.10, seven=0.10, overage=True)
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["protection_blocking"])
        self.assertIn("overage", s["reasons"][0])

    def test_expired_full_window_is_not_active(self):
        ug.update_policy(self.paths, strict=False)
        self.good(five=1.0, seven=0.1, five_reset=NOW - 1)
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])

    def test_allow_credits_lifts_credit_stop_but_still_respects_early_thresholds(self):
        ug.update_policy(self.paths, credits_allowed=True)
        self.good(five=0.50, overage=True)  # overage below every limit: allowed
        self.assertFalse(ug.evaluate(self.paths, NOW)["blocking"])
        self.good(five=0.96)  # past the early limit: stopped
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertFalse(s["protection_blocking"])
        self.good(five=1.0, overage=True)  # exhausted and spending: still stopped by the early limit
        s = ug.evaluate(self.paths, NOW)
        self.assertTrue(s["blocking"])
        self.assertFalse(s["protection_blocking"])
        self.assertIn("5h window at 100%", s["reasons"][0])

    def test_allow_credits_plus_pause_or_off_lets_it_run(self):
        ug.update_policy(self.paths, credits_allowed=True)
        self.good(five=1.0, overage=True, status="rejected")
        for until in (NOW + 600, None):
            ug.set_pause(self.paths, until)
            s = ug.evaluate(self.paths, NOW)
            self.assertFalse(s["blocking"], until)
            self.assertTrue(s["would_block"])
            self.assertEqual(self.hook(), "")

    def test_allow_credits_does_not_lift_strict(self):
        ug.update_policy(self.paths, credits_allowed=True)
        ug.set_pause(self.paths, None)
        self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"])  # no data

    def test_strict_off_does_not_allow_credits(self):
        ug.update_policy(self.paths, strict=False)
        ug.set_pause(self.paths, None)
        self.good(five=1.0)
        self.assertTrue(ug.evaluate(self.paths, NOW)["blocking"])

    def test_timed_pause_message_names_what_it_does_not_allow(self):
        ug.set_pause(self.paths, NOW + 600)
        self.good(five=0.5, overage=True)
        self.assertIn("a timed pause doesn't allow paid credits", ug.evaluate(self.paths, NOW)["reasons"][0])

    def test_block_message_tells_how_to_recover(self):
        out = json.loads(self.hook())
        self.assertIn("--strict off", out["stopReason"])
        self.good(five=1.0)
        out = json.loads(self.hook())
        self.assertIn("--credits allow", out["stopReason"])


class ChatBypass(ChatCase):
    def blocked(self, out):
        return bool(out) and json.loads(out).get("continue") is False

    def drop_data(self):
        for f in os.listdir(self.logs):
            os.remove(os.path.join(self.logs, f))

    def test_exempt_chat_still_stops_on_strict(self):
        self.set_rules(exempt="on")
        self.drop_data()
        out = self.run_hook()
        self.assertTrue(self.blocked(out))
        self.assertIn("usage data unreliable", json.loads(out)["stopReason"])
        self.assertEqual(ug.read_json(self.paths.last_block)["scope"], "global")

    def test_exempt_chat_still_stops_on_credit_stop_and_overage(self):
        self.set_rules(exempt="on")
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, seven=0.1)])
        self.assertTrue(self.blocked(self.run_hook()))
        self.write_log("a", [t3_event_line(NOW - 4, five=0.2, seven=0.1, overage=True)])
        self.assertTrue(self.blocked(self.run_hook()))

    def test_exempt_chat_bypasses_early_percentages_only(self):
        self.set_rules(exempt="on")
        self.write_log("a", [t3_event_line(NOW - 5, five=0.97, seven=0.99)])
        self.assertEqual(self.run_hook(), "")
        self.assertTrue(self.blocked(self.run_hook(sid="other")))

    def test_exempt_chat_runs_past_100_percent_once_credits_are_allowed(self):
        self.set_rules(exempt="on")
        ug.update_policy(self.paths, credits_allowed=True)
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, seven=0.1, overage=True)])
        self.assertEqual(self.run_hook(), "")
        self.assertTrue(self.blocked(self.run_hook(sid="other")))  # a non-exempt chat still honours the early limit

    def test_no_credits_chat_is_stricter_than_global_credits_allow(self):
        ug.update_policy(self.paths, credits_allowed=True)
        ug.set_pause(self.paths, None)
        self.set_rules(no_credits="on")
        self.write_log("a", [t3_event_line(NOW - 5, five=0.97, seven=0.1)])
        self.assertEqual(self.run_hook(), "")  # below its 98% limit, global early limit lifted by Off
        self.write_log("a", [t3_event_line(NOW - 4, five=0.98, seven=0.1)])
        out = self.run_hook()
        self.assertTrue(self.blocked(out))
        self.assertIn("no-credits", json.loads(out)["stopReason"])
        self.write_log("a", [t3_event_line(NOW - 3, five=0.2, seven=0.1, overage=True)])
        self.assertTrue(self.blocked(self.run_hook()))
        self.assertEqual(self.run_hook(sid="other"), "")  # a chat without the rule may spend

    def test_budget_message_stays_an_estimate_and_paid_usd_stays_unknown(self):
        self.set_rules(budget=dollars(10))
        self.append(row("m1", 20))
        out = json.loads(self.run_hook())
        self.assertIn("est. $", out["stopReason"])
        s = json.loads(ug.run_cli(self.paths, ["--status"], NOW))
        self.assertIsNone(s["paid_usd"])
        self.assertAlmostEqual(s["sessions"][0]["cost_usd"], dollars(20), places=8)
        self.assertIsNone(s["sessions"][0]["paid_usd"])


class GuardCommandsStillWork(ChatCase):
    """Recovery paths must survive the very conditions they recover from."""

    def cmd(self, text):
        out = self.run_hook(event="UserPromptSubmit", prompt=text)
        d = json.loads(out)
        self.assertEqual(d["decision"], "block")
        self.assertNotIn("continue", d)
        return d["reason"]

    def test_refresh_is_explicit_single_use_and_scoped(self):
        for f in os.listdir(self.logs):
            os.remove(os.path.join(self.logs, f))
        def prompt(**kwargs):
            return self.run_hook(event="UserPromptSubmit", prompt="Reply OK", **kwargs)
        self.assertIn("paid credits", self.cmd("!guard refresh"))
        self.assertTrue(prompt())
        self.assertIn("60 seconds", self.cmd("!guard refresh confirm"))
        self.assertTrue(prompt(sid="other"))
        self.assertTrue(self.run_hook(event="PreToolUse"))
        self.assertEqual(prompt(), "")
        self.assertTrue(prompt())
        self.cmd("!guard refresh confirm")
        self.assertTrue(prompt(now=NOW + 61))
        self.cmd("!guard refresh confirm")
        self.assertTrue(self.run_hook(event="UserPromptSubmit", prompt="run tools"))
        self.assertTrue(prompt())
        self.cmd("!guard refresh confirm")
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, seven=0.1)])
        self.assertTrue(prompt())
        self.assertIn("no refresh available", self.cmd("!guard refresh confirm"))

    def test_refresh_respects_chat_rules_and_storage_failure(self):
        for f in os.listdir(self.logs):
            os.remove(os.path.join(self.logs, f))
        self.cmd("!guard no-credits on")
        self.assertIn("no refresh available", self.cmd("!guard refresh confirm"))
        self.cmd("!guard clear")
        self.cmd("!guard refresh confirm")
        with mock.patch.object(ug, "write_json_atomic", side_effect=OSError("disk full")):
            result = self.run_hook(event="UserPromptSubmit", prompt="Reply OK")
            self.assertIs(json.loads(result)["continue"], False)

    def test_guard_commands_work_while_strict_is_stopping_everything(self):
        for f in os.listdir(self.logs):
            os.remove(os.path.join(self.logs, f))
        self.assertIs(json.loads(self.run_hook())["continue"], False)
        reply = self.cmd("!guard")
        self.assertIn("usage data: no usage reading", reply)
        self.assertIn("strict: stopping", reply)
        self.assertIn("budget $3.00", self.cmd("!guard budget 3"))
        self.assertIn("exempt on", self.cmd("!guard exempt on"))
        self.assertIs(json.loads(self.run_hook())["continue"], False)  # exempt does not lift strict

    def test_guard_commands_work_during_a_reader_exception(self):
        with mock.patch.object(ug, "read_t3", side_effect=RuntimeError("x")):
            self.assertIs(json.loads(self.run_hook())["continue"], False)
            self.assertIn("no-credits on", self.cmd("!guard no-credits on"))
        self.assertTrue(self.state()["rules"]["no_credits"])

    def test_guard_commands_work_during_a_credit_stop(self):
        self.write_log("a", [t3_event_line(NOW - 5, five=1.0, seven=0.1)])
        self.assertIs(json.loads(self.run_hook())["continue"], False)
        self.assertIn("rules:", self.cmd("!guard"))
        self.assertIn("exempt on", self.cmd("!guard exempt on"))

    def test_strict_off_restores_normal_operation_without_data(self):
        for f in os.listdir(self.logs):
            os.remove(os.path.join(self.logs, f))
        self.assertIs(json.loads(self.run_hook())["continue"], False)
        ug.run_cli(self.paths, ["--strict", "off"], NOW)
        self.assertEqual(self.run_hook(), "")


class FailClosedOutput(GuardTestCase):
    def test_strict_stops_after_an_internal_error(self):
        out = json.loads(ug.fail_closed_output(self.paths, RuntimeError("x")))
        self.assertIs(out["continue"], False)
        self.assertIn("--strict off", out["stopReason"])

    def test_unreadable_policy_counts_as_the_default(self):
        with mock.patch.object(ug, "load_policy", side_effect=OSError("denied")):
            self.assertEqual(ug.fail_closed_output(self.paths, RuntimeError("x")), "")

    def test_strict_off_allows_after_an_internal_error(self):
        ug.update_policy(self.paths, strict=False)
        self.assertEqual(ug.fail_closed_output(self.paths, RuntimeError("x")), "")


class RecoverySubprocess(GuardTestCase):
    """The real script, the way the app and a terminal drive it."""

    def run_script(self, python, args=(), stdin="{}"):
        env = dict(os.environ, HOME=self.home)
        return subprocess.run([python, GUARD] + list(args), input=stdin, env=env,
                              capture_output=True, text=True, timeout=30)

    def test_strict_off_recovers_and_strict_on_re_arms(self):
        pythons = [p for p in ("/usr/bin/python3", sys.executable) if os.path.exists(p)]
        for python in pythons:
            with self.subTest(python=python):
                self.run_script(python, ["--strict", "on"])
                r = self.run_script(python)  # no usage data at all
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(json.loads(r.stdout)["continue"], False)
                r = self.run_script(python, ["--strict", "off"])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(json.loads(r.stdout)["strict"], False)
                self.assertEqual(self.run_script(python).stdout, "")
                self.run_script(python, ["--strict", "on"])
                self.assertNotEqual(self.run_script(python).stdout, "")

    def test_cli_rejects_bad_policy_with_a_message(self):
        before = ug.read_text(self.paths.policy)
        r = self.run_script(sys.executable, ["--credits", "maybe"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--credits needs allow or block", r.stderr)
        self.assertEqual(ug.read_text(self.paths.policy), before)

    def test_crash_in_the_hook_blocks_under_strict_and_allows_without(self):
        # a policy-independent crash: stdin that is not text the script can even decode
        pythons = [p for p in ("/usr/bin/python3", sys.executable) if os.path.exists(p)]
        env = dict(os.environ, HOME=self.home)
        for python in pythons:
            r = subprocess.run([python, GUARD], input=b"\xff\xfe\x00bad", env=env,
                               capture_output=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIs(json.loads(r.stdout.decode())["continue"], False)
            ug.update_policy(self.paths, strict=False)
            r = subprocess.run([python, GUARD], input=b"\xff\xfe\x00bad", env=env,
                               capture_output=True, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (0, b""))
            ug.update_policy(self.paths, strict=True)


if __name__ == "__main__":
    unittest.main()
