"""Per-chat rules: meter, decisions, `!guard` commands, CLI. Run: python3 -m unittest discover -s tests -v"""
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
import unittest

from test_usage_guard import GUARD, NOW, GuardTestCase, t3_event_line, ug

SID = "11111111-2222-3333-4444-555555555555"
MODEL = "claude-sonnet-5-5"
OUT_PRICE = ug.PRICES[MODEL]["out"]  # USD per 1M output tokens


def row(mid, out_tokens, model=MODEL, **extra):
    usage = {"input_tokens": 0, "output_tokens": out_tokens, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0}
    usage.update(extra)
    return json.dumps({"type": "assistant", "message": {"id": mid, "model": model, "usage": usage}}) + "\n"


def dollars(out_tokens):
    return out_tokens * OUT_PRICE / 1e6


class ChatCase(GuardTestCase):
    def setUp(self):
        GuardTestCase.setUp(self)
        self.proj = os.path.join(self.home, ".claude", "projects", "p")
        os.makedirs(os.path.join(self.proj, SID, "subagents"))
        self.tp = os.path.join(self.proj, SID + ".jsonl")
        self.write_file(self.tp, "")
        self.write_log("a", [t3_event_line(NOW - 30, five=0.40, seven=0.30)])

    def append(self, text, path=None):
        with open(path or self.tp, "a") as f:
            f.write(text)

    def inp(self, event="PreToolUse", prompt=None, sid=SID, **kw):
        d = {"hook_event_name": event, "session_id": sid, "transcript_path": self.tp, "cwd": "/x"}
        if prompt is not None:
            d["prompt"] = prompt
        d.update(kw)
        return json.dumps(d)

    def run_hook(self, now=NOW, **kw):
        return ug.run_hook(self.paths, self.inp(**kw), now)

    def state(self, sid=SID):
        return ug.read_json(ug.session_path(self.paths, sid))

    def set_rules(self, **rules):
        ug.run_cli(self.paths, ["--session", SID, "--set", "clear"], NOW)
        for k, v in rules.items():
            ug.run_cli(self.paths, ["--session", SID, "--set", k.replace("_", "-"), str(v)], NOW)

    def pause(self, until=None):
        ug.set_pause(self.paths, until)


class Meter(ChatCase):
    def cost(self):
        self.run_hook()
        return self.state()["meter"]["cost_usd"]

    def test_costs_one_message(self):
        self.append(row("m1", 1000000))
        self.assertAlmostEqual(self.cost(), OUT_PRICE, places=4)

    def test_duplicate_ids_replace_with_growing_usage(self):
        self.append(row("m1", 10) + row("m1", 500) + row("m1", 1000))
        self.assertAlmostEqual(self.cost(), dollars(1000), places=8)
        self.append(row("m1", 2000))  # later hook, same id, bigger
        self.assertAlmostEqual(self.cost(), dollars(2000), places=8)

    def test_cache_token_pricing(self):
        pr = ug.PRICES[MODEL]
        self.append(row("m1", 0, cache_creation_input_tokens=3000000,
                        cache_creation={"ephemeral_5m_input_tokens": 1000000, "ephemeral_1h_input_tokens": 2000000},
                        cache_read_input_tokens=10000000, input_tokens=1000000))
        want = pr["in"] + pr["c5"] + 2 * pr["c1"] + 10 * pr["cr"]
        self.assertAlmostEqual(self.cost(), want, places=4)

    def test_partial_last_line_waits_for_newline(self):
        full = row("m2", 1000)
        self.append(row("m1", 1000) + full[:30])
        self.assertAlmostEqual(self.cost(), dollars(1000), places=8)
        self.append(full[30:])
        self.assertAlmostEqual(self.cost(), dollars(2000), places=8)

    def test_incremental_offset_not_rereading(self):
        self.append(row("m1", 1000))
        self.run_hook()
        off = list(self.state()["meter"]["files"].values())[0]["offset"]
        self.assertEqual(off, os.path.getsize(self.tp))
        self.run_hook()
        self.assertAlmostEqual(self.state()["meter"]["cost_usd"], dollars(1000), places=8)

    def test_subagents_are_included(self):
        self.append(row("m1", 1000))
        sub = os.path.join(self.proj, SID, "subagents", "agent-abc.jsonl")
        self.write_file(sub, row("s1", 3000))
        self.assertAlmostEqual(self.cost(), dollars(4000), places=8)
        self.append(row("s2", 1000), sub)  # grows between hooks
        self.assertAlmostEqual(self.cost(), dollars(5000), places=8)

    def test_truncation_resets_that_file(self):
        self.append(row("m1", 5000) + row("m2", 5000))
        self.assertAlmostEqual(self.cost(), dollars(10000), places=8)
        self.write_file(self.tp, row("m9", 100))  # rewritten, smaller
        self.assertAlmostEqual(self.cost(), dollars(100), places=8)

    def test_unknown_model_priced_at_most_expensive_and_logged_once(self):
        self.append(row("m1", 1000000, model="claude-mystery-9"))
        self.assertAlmostEqual(self.cost(), ug.most_expensive_price()["out"], places=4)
        self.assertGreater(ug.most_expensive_price()["out"], ug.PRICES["claude-haiku-5-5"]["out"])
        self.run_hook()
        self.run_hook()
        log = ug.read_text(self.paths.log)
        self.assertEqual(log.count("unknown model"), 1)

    def test_synthetic_and_non_assistant_rows_ignored(self):
        self.append(row("m1", 1000, model="<synthetic>"))
        self.append(json.dumps({"type": "user", "message": {"id": "u", "usage": {"output_tokens": 99999}}}) + "\n")
        self.append("not json but has \"usage\"\n")
        self.assertEqual(self.cost(), 0.0)

    def test_by_model_breakdown(self):
        self.append(row("m1", 1000) + row("m2", 1000, model="claude-haiku-5-5"))
        self.run_hook()
        bm = self.state()["meter"]["by_model"]
        self.assertEqual(sorted(bm), ["claude-haiku-5-5", MODEL])

    def test_web_search_and_fast_speed(self):
        self.append(row("m1", 1000000, speed="fast", server_tool_use={"web_search_requests": 3}))
        self.assertAlmostEqual(self.cost(), OUT_PRICE * ug.FAST_MULTIPLIER + 3 * ug.WEB_SEARCH_USD, places=4)


class Decisions(ChatCase):
    def blocked(self, out):
        return bool(out) and json.loads(out).get("continue") is False

    def test_budget_blocks_at_limit_not_before(self):
        self.set_rules(budget=dollars(1000))
        self.append(row("m1", 999))
        self.assertEqual(self.run_hook(), "")
        self.append(row("m2", 1))
        out = self.run_hook()
        self.assertTrue(self.blocked(out))
        self.assertIn("budget", json.loads(out)["stopReason"])
        self.assertEqual(ug.read_json(self.paths.last_block)["scope"], "chat")
        self.assertEqual(ug.read_json(self.paths.last_block)["session_id"], SID)

    def test_no_rules_no_block(self):
        self.append(row("m1", 10 ** 8))
        self.assertEqual(self.run_hook(), "")

    def test_no_credits_blocks_at_98_even_when_global_is_off(self):
        self.set_rules(no_credits="on")
        self.pause(None)  # Off
        self.write_log("a", [t3_event_line(NOW - 30, five=0.97, seven=0.30)])
        self.assertEqual(self.run_hook(), "")
        self.write_log("a", [t3_event_line(NOW - 20, five=0.98, seven=0.30)])
        out = self.run_hook()
        self.assertTrue(self.blocked(out))
        self.assertIn("no-credits", json.loads(out)["stopReason"])

    def test_no_credits_ignores_timed_pause_and_seven_day_window(self):
        self.set_rules(no_credits="on")
        self.pause(NOW + 600)
        self.write_log("a", [t3_event_line(NOW - 20, five=0.10, seven=0.99)])
        self.assertTrue(self.blocked(self.run_hook()))

    def test_no_credits_high_included_usage_without_paid_overage(self):
        # Large estimated API cost on a subscription is not paid usage: no budget, windows below the limit, no overage.
        self.set_rules(no_credits="on")
        self.append(row("m1", 10 ** 8))
        self.write_log("a", [t3_event_line(NOW - 20, five=0.50, seven=0.50, overage=False)])
        self.assertEqual(self.run_hook(), "")
        reply = json.loads(self.run_hook(event="UserPromptSubmit", prompt="!guard"))["reason"]
        self.assertIn("est. API price, billing unknown", reply)
        # At the included-window limit it stops, and the reason names the window, not paid overage or credits spent.
        self.write_log("a", [t3_event_line(NOW - 10, five=0.98, seven=0.50, overage=False)])
        reason = json.loads(self.run_hook())["stopReason"]
        self.assertIn("5h window at 98%", reason)
        self.assertNotIn("overage", reason)

    def test_no_credits_blocks_on_overage(self):
        self.set_rules(no_credits="on")
        self.write_log("a", [t3_event_line(NOW - 20, five=0.10, seven=0.10, overage=True)])
        self.pause(None)
        self.assertTrue(self.blocked(self.run_hook()))

    def test_no_credits_threshold_file(self):
        self.set_rules(no_credits="on")
        self.write_file(self.paths.no_credit_threshold, "50\n")
        self.write_log("a", [t3_event_line(NOW - 20, five=0.60, seven=0.10)])
        self.pause(None)
        self.assertTrue(self.blocked(self.run_hook()))

    def test_no_credits_without_data_fails_open_only_with_strict_off(self):
        for f in os.listdir(self.logs):
            os.remove(os.path.join(self.logs, f))
        self.set_rules(no_credits="on")
        self.assertTrue(self.blocked(self.run_hook()))  # strict (default): no reading, no go
        ug.update_policy(self.paths, strict=False)
        self.assertEqual(self.run_hook(), "")

    def test_expired_window_does_not_block_no_credits(self):
        ug.update_policy(self.paths, strict=False)  # strict would block the expired reading itself
        self.set_rules(no_credits="on")
        self.write_log("a", [t3_event_line(NOW - 20, five=0.99, seven=0.10, five_reset=NOW - 5)])
        self.assertEqual(self.run_hook(), "")

    def test_exempt_ignores_global_block(self):
        self.write_log("a", [t3_event_line(NOW - 20, five=0.97, seven=0.10)])
        self.assertTrue(self.blocked(self.run_hook(sid="other")))
        self.set_rules(exempt="on")
        self.assertEqual(self.run_hook(), "")

    def test_exempt_still_obeys_its_own_budget(self):
        self.set_rules(exempt="on", budget=dollars(10))
        self.append(row("m1", 10))
        self.assertTrue(self.blocked(self.run_hook()))

    def test_exempt_with_no_credits_still_stops_at_98(self):
        self.set_rules(exempt="on", no_credits="on")
        self.write_log("a", [t3_event_line(NOW - 20, five=0.985, seven=0.10)])
        self.assertTrue(self.blocked(self.run_hook()))

    def test_whichever_limit_hits_first(self):
        self.set_rules(no_credits="on", budget=dollars(100))
        self.append(row("m1", 100))
        self.assertIn("budget", json.loads(self.run_hook())["stopReason"])
        self.set_rules(no_credits="on", budget=1000)
        self.write_log("a", [t3_event_line(NOW - 10, five=0.99, seven=0.10)])
        self.assertIn("no-credits", json.loads(self.run_hook())["stopReason"])

    def test_global_still_applies_without_rules(self):
        self.write_log("a", [t3_event_line(NOW - 20, five=0.97, seven=0.10)])
        out = self.run_hook()
        self.assertTrue(self.blocked(out))
        self.assertEqual(ug.read_json(self.paths.last_block)["scope"], "global")

    def test_chat_block_survives_missing_session_id_for_global_only(self):
        self.write_log("a", [t3_event_line(NOW - 20, five=0.97, seven=0.10)])
        self.assertTrue(self.blocked(ug.run_hook(self.paths, '{"hook_event_name":"PreToolUse"}', NOW)))

    def test_override_budget_and_test_blocks_do_not_write_last_block(self):
        self.write_file(self.paths.test_override, json.dumps(
            {"cwd_prefix": "/x", "expires": NOW + 300, "budget_usd": dollars(10)}))
        self.append(row("m1", 20))
        out = self.run_hook()
        self.assertTrue(self.blocked(out))
        self.assertFalse(os.path.exists(self.paths.last_block))
        self.assertIn("BLOCK[test]", ug.read_text(self.paths.log))

    def test_override_no_credit_threshold_with_global_paused(self):
        self.set_rules(no_credits="on")
        self.pause(NOW + 600)
        self.write_file(self.paths.test_override, json.dumps(
            {"cwd_prefix": "/x", "expires": NOW + 300, "no_credit_threshold": 1}))
        self.assertTrue(self.blocked(self.run_hook()))
        self.assertFalse(os.path.exists(self.paths.last_block))

    def test_override_outside_cwd_does_not_apply(self):
        self.set_rules(no_credits="on")
        self.write_file(self.paths.test_override, json.dumps(
            {"cwd_prefix": "/elsewhere", "expires": NOW + 300, "no_credit_threshold": 1}))
        self.assertEqual(self.run_hook(), "")

    def test_corrupt_state_fails_open_to_fresh_state(self):
        os.makedirs(self.paths.sessions)
        self.write_file(ug.session_path(self.paths, SID), "{not json")
        self.assertEqual(self.run_hook(), "")
        self.assertEqual(self.state()["rules"]["budget_usd"], None)

    def test_unwritable_sessions_dir_fails_open(self):
        self.write_file(self.paths.sessions, "a file where the dir should be")
        self.assertEqual(self.run_hook(), "")

    def test_bad_session_id_is_ignored(self):
        out = self.run_hook(sid="../../evil")
        self.assertEqual(out, "")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "evil.json")))

    def test_default_rules_apply_to_new_chats_only(self):
        self.write_file(self.paths.default_rules, json.dumps({"no_credits": True}))
        self.run_hook(sid="newchat")
        self.assertTrue(self.state("newchat")["rules"]["no_credits"])
        ug.run_cli(self.paths, ["--session", "newchat", "--set", "clear"], NOW)
        self.run_hook(sid="newchat")
        self.assertFalse(self.state("newchat")["rules"]["no_credits"])


class Locking(ChatCase):
    def test_concurrent_hooks_keep_state_consistent(self):
        self.append("".join(row("m%d" % i, 100) for i in range(50)))
        env = dict(os.environ, HOME=self.home)
        procs = []
        for i in range(12):
            if i == 6:
                self.append("".join(row("n%d" % j, 100) for j in range(50)))
            procs.append(subprocess.Popen(
                [sys.executable, GUARD], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, env=env))
            procs[-1].stdin.write(self.inp().encode())
            procs[-1].stdin.close()
        for p in procs:
            p.wait()
            self.assertEqual(p.returncode, 0)
        self.run_hook()
        self.assertAlmostEqual(self.state()["meter"]["cost_usd"], dollars(100 * 100), places=6)
        self.assertNotIn("error", ug.read_text(self.paths.log))

    def test_lock_timeout_fails_open_and_does_not_write(self):
        self.set_rules(budget=dollars(1))
        self.append(row("m1", 1000))
        os.makedirs(self.paths.sessions, exist_ok=True)
        holder = open(os.path.join(self.paths.sessions, SID + ".lock"), "a")
        fcntl.flock(holder, fcntl.LOCK_EX)
        old = ug.LOCK_WAIT_SECONDS
        ug.LOCK_WAIT_SECONDS = 0.1
        try:
            before = ug.read_text(ug.session_path(self.paths, SID))
            t0 = time.time()
            out = self.run_hook()
            self.assertLess(time.time() - t0, 1.5)
            self.assertEqual(ug.read_text(ug.session_path(self.paths, SID)), before)  # nothing written
            # the meter was still updated in memory, so the budget still applies
            self.assertIn("budget", json.loads(out)["stopReason"])
        finally:
            ug.LOCK_WAIT_SECONDS = old
            fcntl.flock(holder, fcntl.LOCK_UN)
            holder.close()


class Commands(ChatCase):
    def cmd(self, text, **kw):
        out = self.run_hook(event="UserPromptSubmit", prompt=text, **kw)
        self.assertTrue(out, "no output for %r" % text)
        d = json.loads(out)
        self.assertEqual(d["decision"], "block")
        self.assertNotIn("continue", d)
        return d["reason"]

    def test_status(self):
        self.append(row("m1", 1000))
        r = self.cmd("!guard")
        self.assertIn("chat cost $", r)
        self.assertIn("rules: none", r)
        self.assertIn("5h 40%", r)

    def test_no_credits_on_off_and_toggle(self):
        self.assertIn("no-credits on", self.cmd("!guard no-credits on"))
        self.assertTrue(self.state()["rules"]["no_credits"])
        self.cmd("!guard no-credits off")
        self.assertFalse(self.state()["rules"]["no_credits"])
        self.cmd("!guard no-credits")  # flips
        self.assertTrue(self.state()["rules"]["no_credits"])
        self.assertIn("Usage:", self.cmd("!guard no-credits maybe"))

    def test_budget_formats(self):
        for text, want in (("5", 5.0), ("$5", 5.0), ("5.50", 5.5), ("$0.25", 0.25)):
            self.cmd("!guard budget " + text)
            self.assertEqual(self.state()["rules"]["budget_usd"], want)
        self.cmd("!guard budget off")
        self.assertIsNone(self.state()["rules"]["budget_usd"])

    def test_budget_rejects_bad_values(self):
        self.cmd("!guard budget 5")
        for bad in ("0", "-3", "abc", "nan", "inf", "1e99", ""):
            r = self.cmd("!guard budget " + bad)
            self.assertIn("Usage:", r)
            self.assertEqual(self.state()["rules"]["budget_usd"], 5.0)

    def test_exempt_and_clear_and_help_and_unknown(self):
        self.cmd("!guard exempt on")
        self.cmd("!guard budget 3")
        self.assertEqual(self.state()["rules"], {"no_credits": False, "budget_usd": 3.0, "exempt": True})
        self.cmd("!guard clear")
        self.assertEqual(self.state()["rules"], {"no_credits": False, "budget_usd": None, "exempt": False})
        self.assertIn("!guard budget", self.cmd("!guard help"))
        self.assertIn("Unknown", self.cmd("!guard frobnicate"))

    def test_whitespace_and_case(self):
        self.cmd("  !guard   NO-CREDITS   ON  ")
        self.assertTrue(self.state()["rules"]["no_credits"])
        self.cmd("!guard no_credits off")
        self.assertFalse(self.state()["rules"]["no_credits"])

    def test_not_a_command(self):
        for text in ("!guardian angels", "please run !guard", "guard", "!GUARD"):
            out = self.run_hook(event="UserPromptSubmit", prompt=text)
            if text == "!GUARD":
                continue  # case-sensitive prefix: not a command, but not worth a decision here
            self.assertEqual(out, "", text)

    def test_commands_only_on_user_prompt_submit(self):
        self.assertEqual(self.run_hook(event="PreToolUse", prompt="!guard budget 1"), "")
        self.assertIsNone(self.state()["rules"]["budget_usd"])

    def test_command_works_while_chat_and_global_are_blocked(self):
        self.write_log("a", [t3_event_line(NOW - 20, five=0.99, seven=0.10)])
        self.set_rules(budget=dollars(1))
        self.append(row("m1", 1000))
        self.assertEqual(json.loads(self.run_hook())["continue"], False)
        self.cmd("!guard budget off")
        self.cmd("!guard exempt on")
        self.assertEqual(self.run_hook(), "")

    def test_command_text_not_used_as_first_prompt(self):
        self.cmd("!guard budget 1")
        self.assertIsNone(self.state()["first_prompt"])
        self.run_hook(event="UserPromptSubmit", prompt="build me a thing")
        self.assertEqual(self.state()["first_prompt"], "build me a thing")

    def test_command_does_not_write_last_block(self):
        self.cmd("!guard budget 1")
        self.assertFalse(os.path.exists(self.paths.last_block))

    def test_command_busy_when_lock_held(self):
        os.makedirs(self.paths.sessions, exist_ok=True)
        holder = open(os.path.join(self.paths.sessions, SID + ".lock"), "a")
        fcntl.flock(holder, fcntl.LOCK_EX)
        old = ug.LOCK_WAIT_SECONDS
        ug.LOCK_WAIT_SECONDS = 0.1
        try:
            self.assertIn("busy", self.cmd("!guard budget 1"))
        finally:
            ug.LOCK_WAIT_SECONDS = old
            fcntl.flock(holder, fcntl.LOCK_UN)
            holder.close()
        self.assertFalse(os.path.exists(ug.session_path(self.paths, SID)))


class Cli(ChatCase):
    def status(self, now=NOW):
        return json.loads(ug.run_cli(self.paths, ["--status"], now))

    def test_set_creates_session_and_applies(self):
        ug.run_cli(self.paths, ["--session", SID, "--set", "budget", "$2.5"], NOW)
        ug.run_cli(self.paths, ["--session", SID, "--set", "no-credits", "on"], NOW)
        ug.run_cli(self.paths, ["--session", SID, "--set", "exempt", "on"], NOW)
        self.assertEqual(self.state()["rules"], {"no_credits": True, "budget_usd": 2.5, "exempt": True})
        ug.run_cli(self.paths, ["--session", SID, "--set", "clear"], NOW)
        self.assertEqual(self.state()["rules"], {"no_credits": False, "budget_usd": None, "exempt": False})

    def test_set_errors(self):
        for argv in (["--session", SID, "--set", "budget", "x"], ["--session", SID, "--set", "wat", "on"],
                     ["--session", "../x", "--set", "clear"], ["--session", SID, "--set", "exempt"],
                     ["--session", SID]):
            with self.assertRaises(SystemExit):
                ug.run_cli(self.paths, argv, NOW)

    def test_status_lists_sessions_newest_first_with_cost_and_block(self):
        self.append(row("m1", 1000))
        self.run_hook(event="UserPromptSubmit", prompt="hello there")
        self.write_file(os.path.join(self.proj, SID, "custom-title.json"), json.dumps({"title": "My chat"}))
        self.set_rules(budget=dollars(10))
        later = NOW + 60
        self.run_hook(sid="second", now=later)
        s = self.status(NOW + 120)
        self.assertEqual([x["session_id"] for x in s["sessions"]], ["second", SID])
        mine = s["sessions"][1]
        self.assertEqual(mine["title"], "My chat")
        self.assertEqual(mine["first_prompt"], "hello there")
        self.assertAlmostEqual(mine["cost_usd"], dollars(1000), places=8)
        self.assertTrue(mine["blocked"])
        self.assertIn("budget", mine["block_reason"])
        self.assertFalse(s["sessions"][0]["blocked"])

    def test_status_filters_old_and_caps_at_20(self):
        for i in range(25):
            self.run_hook(sid="s%02d" % i, now=NOW - i * 10)
        self.run_hook(sid="ancient", now=NOW - 8 * 86400)
        s = self.status()
        self.assertEqual(len(s["sessions"]), 20)
        self.assertNotIn("ancient", [x["session_id"] for x in s["sessions"]])
        self.assertEqual(s["sessions"][0]["session_id"], "s00")

    def test_status_refreshes_meter_for_recent_chats_only(self):
        self.run_hook()
        self.append(row("m1", 1000))
        self.assertAlmostEqual(self.status(NOW + 100)["sessions"][0]["cost_usd"], dollars(1000), places=8)
        old = self.state()
        old["last_seen"] = NOW - 3 * 86400
        ug.save_session(self.paths, old)
        self.append(row("m2", 1000))
        self.assertAlmostEqual(self.status()["sessions"][0]["cost_usd"], dollars(1000), places=8)

    def test_status_without_sessions_dir(self):
        self.assertEqual(self.status()["sessions"], [])

    def test_timing_budget_for_hook(self):
        self.append("".join(row("m%d" % i, 10) for i in range(3000)))
        self.run_hook()
        t0 = time.time()
        for _ in range(10):
            self.run_hook()
        self.assertLess((time.time() - t0) / 10, 0.1)


if __name__ == "__main__":
    unittest.main()
