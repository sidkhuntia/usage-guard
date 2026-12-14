"""Usage API source: parsing, fetch scheduling and fallback. No network or Keychain is touched."""
import json
import os
import unittest

from test_usage_guard import NOW, GuardTestCase, iso, t3_event_line, ug

BODY = {
    "five_hour": {"utilization": 42.0, "utilization_precise": 41.6, "resets_at": "2026-12-14T14:59:59.993891+00:00"},
    "seven_day": {"utilization": 13.0, "resets_at": "2026-12-15T13:59:59Z"},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False},
}


class Parse(unittest.TestCase):
    def test_iso_offsets(self):
        base = ug.iso_any_to_epoch("2026-12-14T14:59:59Z")
        self.assertEqual(ug.iso_any_to_epoch("2026-12-14T14:59:59.993891+00:00"), base)
        self.assertEqual(ug.iso_any_to_epoch("2026-12-14T20:29:59+05:30"), base)
        self.assertEqual(ug.iso_any_to_epoch("2026-12-14T09:59:59-0500"), base)
        with self.assertRaises(ValueError):
            ug.iso_any_to_epoch("yesterday")

    def test_windows_prefer_precise_and_parse_reset(self):
        r = ug.parse_usage_api(BODY, NOW)
        self.assertEqual(r["ts"], NOW)
        self.assertEqual(r["five_hour"]["used_percentage"], 41.6)
        self.assertEqual(r["five_hour"]["resets_at"], ug.iso_any_to_epoch("2026-12-14T14:59:59Z"))
        self.assertEqual(r["seven_day"]["used_percentage"], 13.0)
        self.assertNotIn("seven_day_opus", r)

    def test_idle_window_without_reset_is_zero_until_a_full_window(self):
        r = ug.parse_usage_api({"five_hour": {"utilization": 0, "resets_at": None},
                                "seven_day": {"utilization": 5, "resets_at": None}}, NOW)
        self.assertEqual(r["five_hour"], {"used_percentage": 0.0, "resets_at": NOW + 5 * 3600})
        self.assertIsNone(r["seven_day"]["resets_at"])  # usage without a reset stays unreliable

    def test_unexpected_body_is_an_error(self):
        for body in ({}, [], {"error": "x"}, None):
            with self.assertRaises(ug.UsageApiError):
                ug.parse_usage_api(body, NOW)


class Token(GuardTestCase):
    def write_creds(self, creds):
        os.makedirs(os.path.dirname(self.paths.credentials), exist_ok=True)
        self.write_file(self.paths.credentials, json.dumps(creds))

    def test_reads_credentials_file(self):
        self.write_creds({"claudeAiOauth": {"accessToken": "tok", "expiresAt": (NOW + 3600) * 1000}})
        self.assertEqual(ug.read_oauth_token(self.paths, NOW), "tok")

    def test_expired_or_missing_token(self):
        with self.assertRaises(ug.UsageApiError):
            ug.read_oauth_token(self.paths, NOW)  # temp home: no file and no Keychain
        self.write_creds({"claudeAiOauth": {"accessToken": "tok", "expiresAt": (NOW - 1) * 1000}})
        with self.assertRaises(ug.UsageApiError):
            ug.read_oauth_token(self.paths, NOW)

    def test_temp_home_is_not_login_home(self):
        self.assertFalse(ug.is_login_home(self.paths))


class Refresh(GuardTestCase):
    def setUp(self):
        GuardTestCase.setUp(self)
        self.calls = 0
        self.body = BODY

    def fetch(self):
        self.calls += 1
        if isinstance(self.body, Exception):
            raise self.body
        return self.body

    def refresh(self, now=NOW):
        return ug.refresh_usage_api(self.paths, now, fetch=self.fetch)

    def test_success_writes_reading_and_rate_limits(self):
        self.assertTrue(self.refresh())
        self.assertEqual(ug.read_usage_api(self.paths)["windows"]["five_hour"][0], 41.6)
        self.assertFalse(self.refresh(NOW + 30))
        self.assertEqual(self.calls, 1)
        self.assertTrue(self.refresh(NOW + ug.USAGE_API_RETRY_SECONDS))

    def test_failures_back_off_and_log_once(self):
        self.body = ug.UsageApiError("usage API returned HTTP 429")
        self.assertFalse(self.refresh())
        self.assertFalse(self.refresh(NOW + 61))       # 2nd attempt allowed after 60s
        self.assertFalse(self.refresh(NOW + 61 + 100))  # now waiting 240s
        self.assertEqual(self.calls, 2)
        self.assertEqual(ug.usage_api_state(self.paths)["failures"], 2)
        with open(self.paths.log) as f:
            self.assertEqual(f.read().count("HTTP 429"), 1)
        self.body = BODY
        self.assertTrue(self.refresh(NOW + 61 + ug.USAGE_API_BACKOFF_MAX))
        self.assertIsNone(ug.usage_api_state(self.paths)["error"])

    def test_crashing_fetch_never_raises(self):
        self.body = RuntimeError("boom")
        self.assertFalse(self.refresh())

    def test_backoff_caps(self):
        self.assertEqual(ug.usage_api_wait({"failures": 99}), ug.USAGE_API_BACKOFF_MAX)
        self.assertEqual(ug.usage_api_wait({}), ug.USAGE_API_RETRY_SECONDS)


class Evaluate(GuardTestCase):
    """evaluate() fetches only when the local readings aren't good enough."""

    def setUp(self):
        GuardTestCase.setUp(self)
        self.calls = 0
        self.orig = ug.fetch_usage_api
        self.orig_token = ug.read_oauth_token
        ug.read_oauth_token = lambda paths, now: "tok"
        ug.fetch_usage_api = self.fake

    def tearDown(self):
        ug.fetch_usage_api = self.orig
        ug.read_oauth_token = self.orig_token
        GuardTestCase.tearDown(self)

    def fake(self, token):
        self.calls += 1
        return {"five_hour": {"utilization": 20, "resets_at": iso(NOW + 3600)},
                "seven_day": {"utilization": 30, "resets_at": iso(NOW + 86400)}}

    def test_no_local_data_is_filled_by_the_api(self):
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual(self.calls, 1)
        self.assertEqual(s["source"], "usage_api")
        self.assertIsNone(s["data_issue"])
        self.assertFalse(s["blocking"])
        self.assertTrue(s["usage_api"])
        self.assertIsNone(s["usage_api_error"])

    def test_fresh_local_reading_skips_the_api(self):
        self.write_log("a", [t3_event_line(NOW - 30)])
        self.assertEqual(ug.evaluate(self.paths, NOW)["source"], "t3")
        self.assertEqual(self.calls, 0)

    def test_older_local_reading_is_refreshed(self):
        self.write_log("a", [t3_event_line(NOW - ug.USAGE_API_FRESH_SECONDS - 1)])
        self.assertEqual(ug.evaluate(self.paths, NOW)["source"], "usage_api")
        self.assertEqual(self.calls, 1)

    def test_fetch_by_another_hook_is_picked_up(self):
        ug.write_json_atomic(self.paths.usage_api, {
            "ts": NOW - 5, "five_hour": {"used_percentage": 7, "resets_at": NOW + 3600},
            "seven_day": {"used_percentage": 8, "resets_at": NOW + 86400}})
        ug.write_json_atomic(self.paths.usage_api_state, {"last_attempt": NOW - 5, "failures": 0, "error": None})
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual((s["source"], self.calls), ("usage_api", 0))
        self.assertIsNone(s["data_issue"])

    def test_turned_off(self):
        ug.update_policy(self.paths, usage_api=False)
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual(self.calls, 0)
        self.assertIn("no usage reading", s["data_issue"])
        self.assertFalse(s["usage_api"])

    def test_cli_flag(self):
        s = json.loads(ug.run_cli(self.paths, ["--usage-api", "off"], NOW))
        self.assertFalse(s["usage_api"])
        with self.assertRaises(SystemExit):
            ug.run_cli(self.paths, ["--usage-api", "maybe"], NOW)

    def test_error_is_reported(self):
        def fail(token):
            raise ug.UsageApiError("usage API returned HTTP 401")
        ug.fetch_usage_api = fail
        s = ug.evaluate(self.paths, NOW)
        self.assertEqual(s["usage_api_error"], "usage API returned HTTP 401")
        self.assertTrue(s["blocking"])  # strict still stops without data


if __name__ == "__main__":
    unittest.main()
