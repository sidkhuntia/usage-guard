"""Wrap-up requests, turn tracking, settling chats and folding T3 helpers into the chat that started them."""
import json
import os
import unittest
from unittest import mock

from test_chat_rules import SID, ChatCase, dollars, row
from test_usage_guard import NOW, t3_event_line, ug

HOUR = 3600
THREAD = "db2fe6d8-3bac-4df6-971a-063ba03c8cfb"
CHILD_THREAD = "28e2bb8d-a413-4893-932c-4aabc5495140"
AGENT_PROMPT = '[T3 Code: the agent in T3 thread "%s" sent this message, not the user.]\n\nReview the installer.'


class DefaultsCase(ChatCase):
    policy = None  # what a new user gets

    def usage(self, five, seven=0.30, now=NOW, **kw):
        self.write_log("b", [t3_event_line(now - 5, five=five, seven=seven, **kw)])

    def out(self, **kw):
        text = self.run_hook(**kw)
        return json.loads(text) if text else None

    def prompt(self, text="go", **kw):
        return self.out(event="UserPromptSubmit", prompt=text, **kw)

    def context(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def cli(self, *argv, now=NOW):
        return json.loads(ug.run_cli(self.paths, list(argv), now))

    def chat(self, now=NOW, sid=SID):
        return next(c for c in self.cli("--status", now=now)["sessions"] if c["session_id"] == sid)

    def ids(self, now=NOW, key="sessions"):
        return [c["session_id"] for c in self.cli("--status", now=now)[key]]


class WrapUp(DefaultsCase):
    def test_silent_below_the_level(self):
        self.usage(0.89, seven=0.94)
        self.assertIsNone(self.prompt())

    def test_prompt_asks_every_time_and_tells_the_user_once(self):
        self.usage(0.90)
        first = self.prompt()
        self.assertEqual(first["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("5h window is at 90% and this chat stops at 100%", self.context(first))
        self.assertIn("Wrap up now", self.context(first))
        self.assertIn("5h at 90%", first["systemMessage"])
        second = self.prompt("more")
        self.assertIn("Wrap up now", self.context(second))
        self.assertNotIn("systemMessage", second)

    def test_tool_batches_hear_it_once_per_window(self):
        self.usage(0.92)
        self.assertEqual(self.out(event="PostToolBatch")["hookSpecificOutput"]["hookEventName"], "PostToolBatch")
        self.assertIsNone(self.out(event="PostToolBatch"))
        self.assertIsNone(self.out(event="PreToolUse"))
        self.usage(0.92, five_reset=NOW + 7200)
        self.assertIsNotNone(self.out(event="PostToolBatch"))  # a new window asks again

    def test_nothing_stops_between_wrap_up_and_100(self):
        self.usage(0.994, seven=0.99)
        self.assertNotIn("continue", self.prompt())
        self.assertIsNone(self.out(event="PreToolUse"))
        self.usage(1.0)
        self.assertFalse(self.prompt()["continue"])

    def test_weekly_has_its_own_level(self):
        self.usage(0.40, seven=0.95)
        self.assertIn("7d window", self.context(self.prompt()))
        self.cli("--wrap-seven-day", "97")
        self.assertIsNone(self.prompt(sid="other"))

    def test_early_hard_stop_is_announced_before_it_hits(self):
        self.cli("--five-hour", "80")
        self.usage(0.74)
        self.assertIsNone(self.prompt())
        self.usage(0.75)
        self.assertIn("this chat stops at 80%", self.context(self.prompt()))

    def test_no_credits_chat_stops_at_98(self):
        self.cli("--credits", "allow")
        self.set_rules(no_credits="on")
        self.usage(0.91)
        self.assertIn("stops at 98%", self.context(self.prompt()))
        self.usage(0.98)
        self.assertFalse(self.prompt()["continue"])

    def test_credits_allowed_still_wraps_up_but_never_stops(self):
        self.cli("--credits", "allow")
        self.usage(0.95)
        self.assertIn("paid credits start at 100%", self.context(self.prompt()))
        self.usage(1.0, overage=True)
        self.assertNotIn("continue", self.prompt("more") or {})

    def test_exempt_and_pause_skip_it_but_100_still_stops(self):
        self.usage(0.95)
        self.set_rules(exempt="on")
        self.assertIsNone(self.prompt())
        ug.set_pause(self.paths, NOW + 600)
        self.assertIsNone(self.prompt(sid="other"))
        self.usage(1.0)
        self.assertFalse(self.prompt()["continue"])
        self.assertFalse(self.prompt(sid="other")["continue"])

    def test_keep_going_takes_the_request_back_once(self):
        self.usage(0.92)
        self.prompt()
        self.set_rules(exempt="on")
        self.assertIn("no longer applies", self.context(self.out(event="PostToolBatch")))
        self.assertIsNone(self.out(event="PostToolBatch"))
        self.set_rules()
        self.assertIn("Wrap up now", self.context(self.out(event="PostToolBatch")))  # asked again

    def test_a_reset_takes_the_request_back(self):
        self.usage(0.92)
        self.prompt()
        later = NOW + HOUR + 60
        self.usage(0.02, now=later, five_reset=later + 5 * HOUR)
        self.assertIn("no longer applies", self.context(self.prompt("continue", now=later)))
        self.assertIsNone(self.prompt("more", now=later))

    def test_losing_the_reading_does_not_take_it_back(self):
        self.usage(0.92)
        self.prompt()
        os.remove(os.path.join(self.logs, "events.a.log"))
        os.remove(os.path.join(self.logs, "events.b.log"))
        self.assertIsNone(self.prompt("more"))

    def test_guard_command_gets_no_notice(self):
        self.usage(0.95)
        self.assertEqual(self.prompt("!guard")["decision"], "block")


class Turns(DefaultsCase):
    def test_working_then_idle(self):
        self.usage(0.2)
        self.prompt()
        self.assertEqual(self.chat()["phase"], "working")
        self.assertEqual(self.run_hook(event="Stop"), "")
        self.assertEqual(self.chat()["phase"], "idle")

    def test_an_interrupted_turn_stops_counting_as_working(self):
        self.usage(0.2)
        self.prompt()
        self.assertEqual(self.chat(NOW + 600)["phase"], "working")
        self.assertEqual(self.chat(NOW + 601)["phase"], "idle")

    def test_wrapping_then_wrapped(self):
        self.usage(0.92)
        self.prompt()
        self.assertEqual(self.chat()["phase"], "wrapping")
        self.run_hook(event="PreToolUse")
        self.assertEqual(self.chat()["phase"], "wrapping")
        self.run_hook(event="Stop")
        self.assertEqual(self.chat()["phase"], "wrapped")
        self.usage(1.0)
        self.prompt()  # blocked: no work started, so the last turn's outcome stands
        self.assertEqual(self.chat()["phase"], "wrapped")

    def test_keep_going_shows_as_working_at_once(self):
        self.usage(0.92)
        self.prompt()
        self.set_rules(exempt="on")
        self.assertEqual(self.chat()["phase"], "working")
        self.out(event="PostToolBatch")
        self.run_hook(event="Stop")
        self.assertEqual(self.chat()["phase"], "idle")

    def test_cut_off_mid_task(self):
        self.usage(0.2)
        self.prompt()
        self.usage(1.0)
        self.assertFalse(self.out(event="PreToolUse")["continue"])
        self.run_hook(event="Stop")
        self.assertEqual(self.chat()["phase"], "stopped")
        later = NOW + HOUR + 60
        self.usage(0.02, now=later, five_reset=later + HOUR)
        self.prompt(now=later)
        self.assertEqual(self.chat(later)["phase"], "working")

    def test_stop_hook_never_blocks_or_checks_usage(self):
        self.cli("--strict", "on")
        with mock.patch.object(ug, "evaluate", side_effect=AssertionError("must not run")):
            self.assertEqual(self.run_hook(event="Stop"), "")
        with mock.patch.object(ug, "record_stop", side_effect=RuntimeError("disk")):
            self.assertEqual(self.run_hook(event="Stop"), "")
        self.assertIn("disk", ug.read_text(self.paths.log))

    def test_stop_meters_the_last_message(self):
        self.prompt()
        self.append(row("m1", 1000))
        self.run_hook(event="Stop")
        self.assertAlmostEqual(self.state()["meter"]["cost_usd"], dollars(1000), places=8)


class Settle(DefaultsCase):
    def test_only_a_new_message_brings_it_back(self):
        self.append(row("m1", 1000))
        self.prompt()
        self.set_rules(budget=5)
        s = self.cli("--session", SID, "--settle")
        self.assertEqual((s["sessions"], [c["session_id"] for c in s["settled"]]), ([], [SID]))
        for event in ("PreToolUse", "PostToolBatch", "Stop"):
            self.run_hook(event=event)
        self.prompt("<task-notification>done</task-notification>")
        self.prompt(AGENT_PROMPT % THREAD)
        self.assertEqual(self.ids(), [])
        self.prompt("one more thing")
        chat = self.chat()
        self.assertAlmostEqual(chat["cost_usd"], dollars(1000), places=8)
        self.assertEqual(chat["rules"]["budget_usd"], 5.0)
        self.assertEqual(self.ids(key="settled"), [])

    def test_a_settled_chat_is_still_guarded(self):
        self.usage(0.2)
        self.prompt()
        self.cli("--session", SID, "--settle")
        self.usage(1.0)
        self.assertFalse(self.out(event="PreToolUse")["continue"])

    def test_unsettle(self):
        self.prompt()
        self.cli("--session", SID, "--settle")
        self.assertEqual([c["session_id"] for c in self.cli("--session", SID, "--unsettle")["sessions"]], [SID])

    def test_unknown_chat_errors(self):
        for sid in ("nope", "../x"):
            for verb in ("--settle", "--unsettle"):
                with self.assertRaises(SystemExit):
                    ug.run_cli(self.paths, ["--session", sid, verb], NOW)

    def test_settles_itself_after_an_hour(self):
        self.prompt()
        self.run_hook(event="Stop")
        self.assertEqual(self.ids(NOW + HOUR - 1), [SID])
        self.assertEqual(self.ids(NOW + HOUR), [])
        self.assertEqual(self.ids(NOW + HOUR, key="settled"), [SID])
        self.cli("--session", SID, "--unsettle", now=NOW + HOUR)  # restarts the clock
        self.assertEqual(self.ids(NOW + 2 * HOUR - 1), [SID])
        self.assertEqual(self.ids(NOW + 2 * HOUR), [])

    def test_the_delay_is_a_setting(self):
        self.prompt()
        self.assertEqual(self.cli("--settle-after", "0")["settle_after"], 0)
        self.assertEqual(self.ids(NOW + 48 * HOUR), [SID])
        self.cli("--settle-after", "43200")
        self.assertEqual(self.ids(NOW + 11 * HOUR), [SID])
        self.assertEqual(self.ids(NOW + 12 * HOUR), [])
        for bad in ("-1", "x", "nan"):
            with self.assertRaises(SystemExit):
                ug.run_cli(self.paths, ["--settle-after", bad], NOW)

    def test_a_chat_waiting_for_the_reset_stays_until_an_hour_after_it(self):
        reset = NOW + 3 * HOUR
        for sid, cut_off in ((SID, True), ("wrapped", False)):
            self.usage(0.92, five_reset=reset)
            self.prompt(sid=sid)
            if cut_off:
                self.usage(1.0, five_reset=reset)
                self.run_hook(sid=sid, event="PreToolUse")
            else:
                self.run_hook(sid=sid, event="Stop")
        self.assertEqual(sorted(self.ids(reset + HOUR - 1)), [SID, "wrapped"])
        self.assertEqual(self.ids(reset + HOUR), [])

    def test_a_weekly_stop_does_not_hold_chats_for_days(self):
        self.usage(0.2, seven=1.0, seven_reset=NOW + 4 * 24 * HOUR)
        self.run_hook(event="PreToolUse")
        self.assertEqual(self.ids(NOW + 6 * HOUR - 1), [SID])
        self.assertEqual(self.ids(NOW + 6 * HOUR), [])

    def test_a_chat_stopped_by_its_budget_waits_for_the_user(self):
        self.append(row("m1", 1000))
        self.prompt()
        self.set_rules(budget=dollars(10))
        self.assertEqual(self.ids(NOW + 5 * HOUR), [SID])
        self.cli("--session", SID, "--settle")
        self.assertEqual(self.ids(), [])

    def test_settled_chats_free_slots_in_the_list(self):
        for i in range(22):
            self.run_hook(sid="s%02d" % i, now=NOW - i * 10)
        self.cli("--session", "s00", "--settle")
        ids = self.ids()
        self.assertEqual(len(ids), 20)
        self.assertNotIn("s00", ids)
        self.assertIn("s20", ids)


class Helpers(DefaultsCase):
    def hook_in(self, thread, now=NOW, **kw):
        return ug.run_hook(self.paths, self.inp(**kw), now, thread)

    def start(self):
        self.usage(0.2)
        self.hook_in(THREAD, event="UserPromptSubmit", prompt="ship it")
        self.hook_in(CHILD_THREAD, sid="kid", event="UserPromptSubmit", prompt=AGENT_PROMPT % THREAD)

    def test_helper_folds_into_its_parent(self):
        self.start()
        self.hook_in(THREAD, event="Stop")
        status = self.cli("--status")
        self.assertEqual([c["session_id"] for c in status["sessions"]], [SID])
        chat = status["sessions"][0]
        self.assertEqual((chat["helpers_working"], chat["phase"]), (1, "working"))
        self.hook_in(CHILD_THREAD, sid="kid", event="Stop")
        self.assertEqual((self.chat()["helpers_working"], self.chat()["phase"]), (0, "idle"))

    def test_helper_of_a_helper_folds_into_the_top_chat(self):
        self.start()
        self.hook_in("third-thread", sid="grandkid", event="UserPromptSubmit", prompt=AGENT_PROMPT % CHILD_THREAD)
        self.assertEqual(self.ids(), [SID])
        self.assertEqual(self.chat()["helpers_working"], 2)

    def test_a_helper_keeps_its_parent_listed_and_settles_with_it(self):
        self.start()
        self.hook_in(CHILD_THREAD, sid="kid", now=NOW + 2 * HOUR)
        self.assertEqual(self.ids(NOW + 2 * HOUR), [SID])
        self.cli("--session", SID, "--settle", now=NOW + 2 * HOUR)
        self.assertEqual(self.ids(NOW + 2 * HOUR), [])

    def test_helper_with_an_unknown_parent_is_its_own_chat_with_a_readable_name(self):
        self.hook_in(CHILD_THREAD, sid="kid", event="UserPromptSubmit", prompt=AGENT_PROMPT % THREAD)
        self.assertEqual(self.chat(sid="kid")["first_prompt"], "Review the installer.")

    def test_helper_follows_keep_going_and_no_credits_but_not_the_budget(self):
        self.start()
        self.set_rules(exempt="on", budget=dollars(1))
        self.usage(0.95)
        self.assertEqual(self.hook_in(CHILD_THREAD, sid="kid", event="PostToolBatch"), "")
        kid = ug.load_session(self.paths, "kid", NOW)
        rules = ug.effective_rules(self.paths, kid)
        self.assertEqual((rules["exempt"], rules["no_credits"], rules["budget_usd"]), (True, False, None))
        self.set_rules(no_credits="on")
        self.usage(0.98)
        out = json.loads(self.hook_in(CHILD_THREAD, sid="kid"))
        self.assertIn("no-credits", out["stopReason"])

    def test_threads_that_point_at_each_other_do_not_hang(self):
        self.usage(0.2)
        self.hook_in(THREAD, event="UserPromptSubmit", prompt=AGENT_PROMPT % CHILD_THREAD)
        self.hook_in(CHILD_THREAD, sid="kid", event="UserPromptSubmit", prompt=AGENT_PROMPT % THREAD)
        self.assertEqual(sorted(self.ids()), [SID, "kid"])
        self.assertEqual(self.run_hook(sid="kid"), "")

    def test_a_claude_run_inside_a_working_chat_is_its_helper(self):
        self.usage(0.2)
        self.hook_in(THREAD, event="UserPromptSubmit", prompt="ship it")
        self.hook_in(THREAD, sid="nested", event="UserPromptSubmit", prompt="summarise this")
        self.assertEqual((self.ids(), self.chat()["helpers_working"]), ([SID], 1))
        self.hook_in(THREAD, event="Stop")
        self.hook_in(THREAD, sid="nested", event="Stop")
        self.hook_in(THREAD, sid="forked", event="UserPromptSubmit", prompt="start over")  # takes the thread over
        self.assertEqual("forked" in self.ids(), True)

    def test_a_bad_thread_id_is_ignored(self):
        self.hook_in("../../evil", event="UserPromptSubmit", prompt="hi")
        self.assertNotIn("t3_thread", self.state())
        self.assertFalse(os.path.exists(self.paths.threads))

    def test_a_message_quoting_the_agent_line_later_is_not_a_helper(self):
        self.prompt("why does it say " + AGENT_PROMPT % THREAD)
        self.assertNotIn("parent_thread", self.state())


if __name__ == "__main__":
    unittest.main()
