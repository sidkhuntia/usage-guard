"""Wind-down notices before a stop, and settling finished chats."""
import json
import unittest

from test_chat_rules import SID, ChatCase, dollars, row
from test_usage_guard import NOW, t3_event_line, ug


class WindDown(ChatCase):
    def usage(self, five, seven=0.30):
        self.write_log("b", [t3_event_line(NOW - 10, five=five, seven=seven)])

    def out(self, **kw):
        text = self.run_hook(**kw)
        return json.loads(text) if text else None

    def test_below_band_is_silent(self):
        self.usage(0.84)  # stop 95, band starts at 85
        self.assertIsNone(self.out(event="UserPromptSubmit", prompt="go"))

    def test_prompt_gets_context_every_time_and_system_message_once(self):
        self.usage(0.88)
        first = self.out(event="UserPromptSubmit", prompt="go")
        ctx = first["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
        self.assertIn("5h window is at 88% and this chat stops at 95%", ctx["additionalContext"])
        self.assertIn("Wind down", ctx["additionalContext"])
        self.assertIn("5h at 88%", first["systemMessage"])
        second = self.out(event="UserPromptSubmit", prompt="more")
        self.assertIn("Wind down", second["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("systemMessage", second)

    def test_tool_batches_hear_it_once_per_window(self):
        self.usage(0.90)
        first = self.out(event="PostToolBatch")
        self.assertEqual(first["hookSpecificOutput"]["hookEventName"], "PostToolBatch")
        self.assertIsNone(self.out(event="PostToolBatch"))
        self.assertIsNone(self.out(event="PreToolUse"))  # never on PreToolUse

    def test_new_window_rearms(self):
        self.usage(0.90)
        self.out(event="PostToolBatch")
        self.write_log("c", [t3_event_line(NOW - 5, five=0.90, five_reset=NOW + 7200)])
        self.assertIsNotNone(self.out(event="PostToolBatch"))

    def test_blocked_hook_gets_the_stop_not_a_notice(self):
        self.usage(0.96)
        self.assertFalse(self.out(event="UserPromptSubmit", prompt="go")["continue"])

    def test_paused_uses_the_credit_stop_instead(self):
        self.pause(NOW + 3600)
        self.usage(0.89)
        self.assertIsNone(self.out(event="UserPromptSubmit", prompt="go"))  # 89 < 100 - 10
        self.usage(0.93)
        ctx = self.out(event="UserPromptSubmit", prompt="go")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("stops at 100%", ctx)

    def test_paused_with_credits_allowed_has_no_stop(self):
        self.pause(NOW + 3600)
        ug.update_policy(self.paths, credits_allowed=True)
        self.usage(0.99)
        self.assertIsNone(self.out(event="UserPromptSubmit", prompt="go"))

    def test_no_credits_chat_rule_counts(self):
        self.set_rules(exempt="on", no_credits="on")
        self.usage(0.89)
        ctx = self.out(event="UserPromptSubmit", prompt="go")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("stops at 98%", ctx)

    def test_seven_day_band_is_narrower(self):
        self.usage(0.40, seven=0.89)
        self.assertIsNone(self.out(event="UserPromptSubmit", prompt="go"))
        self.usage(0.40, seven=0.91)
        self.assertIn("7d window", self.out(event="UserPromptSubmit", prompt="go")
                      ["hookSpecificOutput"]["additionalContext"])

    def test_guard_command_gets_no_notice(self):
        self.usage(0.90)
        self.assertEqual(self.out(event="UserPromptSubmit", prompt="!guard")["decision"], "block")


class Settle(ChatCase):
    def status(self, now=NOW):
        return json.loads(ug.run_cli(self.paths, ["--status"], now))

    def ids(self, now=NOW):
        return [c["session_id"] for c in self.status(now)["sessions"]]

    def test_settle_hides_until_next_activity_and_keeps_cost_and_rules(self):
        self.append(row("m1", 1000))
        self.run_hook(event="UserPromptSubmit", prompt="hi")
        self.set_rules(budget=5)
        ug.run_cli(self.paths, ["--session", SID, "--settle"], NOW + 10)
        self.assertEqual(self.ids(NOW + 20), [])
        self.run_hook(now=NOW + 15)  # within 30s of the last save: still persisted
        chat = self.status(NOW + 20)["sessions"][0]
        self.assertEqual(chat["session_id"], SID)
        self.assertAlmostEqual(chat["cost_usd"], dollars(1000), places=8)
        self.assertEqual(chat["rules"]["budget_usd"], 5.0)

    def test_settle_unknown_chat_errors(self):
        for argv in (["--session", "nope", "--settle"], ["--session", "../x", "--settle"]):
            with self.assertRaises(SystemExit):
                ug.run_cli(self.paths, argv, NOW)

    def test_settled_chats_free_slots_in_the_list(self):
        for i in range(22):
            self.run_hook(sid="s%02d" % i, now=NOW - i * 10)
        ug.run_cli(self.paths, ["--session", "s00", "--settle"], NOW)
        ids = self.ids()
        self.assertEqual(len(ids), 20)
        self.assertNotIn("s00", ids)
        self.assertIn("s20", ids)

    def test_settle_idle_skips_recent_and_stopped_chats(self):
        self.append(row("m1", 1000))
        self.run_hook(now=NOW - 7200)
        self.set_rules(budget=dollars(10))  # SID is stopped by its own budget
        self.run_hook(sid="idle", now=NOW - 7200)
        self.run_hook(sid="recent", now=NOW - 60)
        s = json.loads(ug.run_cli(self.paths, ["--settle-idle"], NOW))
        self.assertEqual(sorted(c["session_id"] for c in s["sessions"]), sorted([SID, "recent"]))
        s = json.loads(ug.run_cli(self.paths, ["--settle-idle", "30"], NOW))
        self.assertEqual([c["session_id"] for c in s["sessions"]], [SID])

    def test_settle_idle_bad_argument(self):
        for arg in ("x", "-5", "nan"):
            with self.assertRaises(SystemExit):
                ug.run_cli(self.paths, ["--settle-idle", arg], NOW)


if __name__ == "__main__":
    unittest.main()
