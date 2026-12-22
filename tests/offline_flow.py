"""Exercise installed shell commands in a disposable home, without a Claude account."""
import json
import os
import subprocess
import time
import unittest

import test_install


class InstalledFlow(unittest.TestCase):
    def test_subscription_lifecycle(self):
        install = test_install.InstallTest()
        install.setUp()
        self.addCleanup(install.doCleanups)
        install.run_script("install.sh")
        settings = install.load()
        hooks = settings["hooks"]
        sid = "offline-chat"

        def invoke(command, payload=None):
            result = subprocess.run(
                ["/bin/bash", "-c", command], env=install.env, cwd=install.home,
                input=json.dumps(payload), text=True, capture_output=True, timeout=10, check=True)
            return result.stdout.strip()

        def hook(event="UserPromptSubmit", prompt="continue"):
            return invoke(hooks[event][0]["hooks"][0]["command"],
                          dict(hook_event_name=event, session_id=sid, prompt=prompt))

        def cli(*args):
            return json.loads(subprocess.check_output(
                ["/usr/bin/python3", install.home + "/.claude/hooks/usage-guard.py", *args],
                env=install.env, text=True, timeout=10))

        def update(five, week):
            now = int(time.time())
            invoke(settings["statusLine"]["command"], {
                "session_id": sid, "cost": {"total_cost_usd": 470.50},
                "rate_limits": {
                    "five_hour": {"used_percentage": five, "resets_at": now + 3600},
                    "seven_day": {"used_percentage": week, "resets_at": now + 86400}}})

        def stopped(event="UserPromptSubmit"):
            reply = hook(event)
            self.assertTrue(reply, f"{event} was allowed unexpectedly")
            self.assertIs(json.loads(reply)["continue"], False)

        def allowed():
            reply = hook()  # may carry advice for Claude, never a stop
            self.assertNotIn("continue", json.loads(reply) if reply else {})

        self.assertEqual(hook(), "")  # no usage data yet: reported, not a stop
        self.assertEqual(json.loads(hook(prompt="!guard"))["decision"], "block")
        initial = cli("--status")
        self.assertIn("no usage reading", initial["data_issue"])
        self.assertFalse(initial["strict"] or initial["credits_allowed"])
        update(91, 20)
        self.assertIn("Wrap up now", hook())
        self.assertEqual(hook("Stop"), "")
        self.assertEqual(cli("--status")["sessions"][0]["phase"], "wrapped")
        update(100, 20)
        stopped()
        os.remove(install.home + "/.claude/usage-guard/snapshot.json")
        cli("--strict", "on")
        stopped()
        self.assertEqual((initial["provider"], initial["account_id"]), ("claude", "default"))
        cli("--strict", "off")
        self.assertEqual(hook(), "")
        cli("--strict", "on")
        stopped()
        cli("--five-hour", "85")
        cli("--seven-day", "90")
        update(84, 89)
        notice = json.loads(hook())  # just under both early stops: allowed, with a wrap-up request
        self.assertNotIn("continue", notice)
        self.assertIn("Wrap up now", notice["hookSpecificOutput"]["additionalContext"])
        status = cli("--status")
        self.assertIsNone(status["paid_usd"])
        self.assertEqual((status["five_hour_threshold"], status["seven_day_threshold"]), (85, 90))
        update(85, 89)
        stopped("PreToolUse")
        update(1, 90)
        stopped("PostToolBatch")
        paused = cli("--pause", "3600")
        self.assertIn(sid, [chat["session_id"] for chat in paused["sessions"]])
        allowed()
        update(1, 100)
        stopped()
        cli("--session", sid, "--set", "exempt", "on")
        stopped()
        cli("--credits", "allow")
        allowed()
        cli("--session", sid, "--set", "no-credits", "on")
        stopped()
        cli("--session", sid, "--set", "clear")
        cli("--resume")
        stopped()
        update(2, 1)
        allowed()
        self.assertNotIn(sid, [c["session_id"] for c in cli("--session", sid, "--settle")["sessions"]])
        hook()
        self.assertIn(sid, [c["session_id"] for c in cli("--status")["sessions"]])
        install.run_script("uninstall.sh")


if __name__ == "__main__":
    unittest.main()
