"""Regenerate tests/fixtures/*.json by driving the real guard, so the Swift side is tested on true output."""
import json, os, shutil, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "guard"))
import usage_guard as ug
from test_usage_guard import t3_event_line

NOW = time.time()
RESET = NOW + 6300
A, B, C, D, E, F = ("chat-%s" % c for c in "abcdef")
TITLES = {A: "Refactor billing and move invoices to the new ledger", B: "Compare usage tracking apps",
          C: "Fix the flaky login test in CI", D: "Project kickoff requirements", E: "Install script for Mac",
          F: "Portfolio copy edits"}


class Mac(object):
    def __init__(self):
        self.home = tempfile.mkdtemp()
        self.paths = ug.Paths(self.home)
        self.logs = os.path.dirname(self.paths.t3_glob)
        os.makedirs(self.logs)
        self.cli("--usage-api", "off")

    def usage(self, five, seven=0.31, age=30, overage=False):
        with open(os.path.join(self.logs, "events.x.log"), "w") as f:
            f.write(t3_event_line(NOW - age, five=five, seven=seven, five_reset=RESET,
                                  seven_reset=NOW + 5 * 86400, overage=overage) + "\n")

    def hook(self, sid, event="UserPromptSubmit", age=0, prompt="go", thread=None):
        ug.run_hook(self.paths, json.dumps({"hook_event_name": event, "session_id": sid, "prompt": prompt,
                                            "cwd": "/Users/me/work/" + sid}), NOW - age, thread)

    def cli(self, *args):
        return json.loads(ug.run_cli(self.paths, list(args), NOW))

    def dress(self, costs):
        """Titles and costs come from transcripts, which these chats don't have."""
        for sid in TITLES:
            if os.path.exists(ug.session_path(self.paths, sid)):
                st = ug.load_session(self.paths, sid, NOW)
                st["title"] = TITLES[sid]
                st["meter"]["cost_usd"] = costs.get(sid, 0.4)
                ug.save_session(self.paths, st)

    def chats(self):
        self.usage(0.23, age=3000)
        for sid, age in ((F, 3000), (E, 2700), (D, 1500), (B, 480)):
            self.hook(sid, age=age)
            self.hook(sid, "Stop", age=age)
        self.hook(C, age=40)
        self.hook(A, age=20, thread="thread-of-a")
        self.hook("helper", age=10, thread="thread-of-helper",
                  prompt='[T3 Code: the agent in T3 thread "thread-of-a" sent this message, not the user.]\n\nReview')
        self.cli("--session", B, "--set", "budget", "5")
        self.cli("--session", C, "--set", "budget", "20")
        self.dress({A: 7.1, B: 5.02, C: 4.3, D: 3.6})


def room(m): m.chats(); m.usage(0.23)
def settled(m): room(m); m.cli("--session", D, "--settle"); m.cli("--session", F, "--settle")
def wrapping(m): m.chats(); m.usage(0.92); m.hook(A, "PostToolBatch"); m.hook(C, "PostToolBatch")
def stopped(m):
    wrapping(m); m.hook("helper", "Stop"); m.hook(A, "Stop"); m.usage(1.0); m.hook(C, "PreToolUse")
def ready(m):  # after the reset
    global RESET
    stopped(m); old, RESET = RESET, NOW + 5 * 3600; m.usage(0.01); RESET = old
def credits(m): m.chats(); m.cli("--credits", "allow"); m.usage(1.0, overage=True)
def credits_near(m): m.chats(); m.cli("--credits", "allow"); m.cli("--session", A, "--set", "no_credits", "on"); m.usage(0.93)
def paused(m): room(m); m.cli("--pause", "3600")
def unreadable(m): m.chats(); m.usage(0.23, age=3000)
def first_run(m): pass
def strict(m): m.cli("--strict", "on")
def early_stop(m): m.chats(); m.cli("--five-hour", "80"); m.usage(0.81)
def weekly(m): m.chats(); m.usage(0.4, seven=1.0)


if __name__ == "__main__":
    out = os.path.join(HERE, "fixtures")
    os.makedirs(out, exist_ok=True)
    for case in (room, settled, wrapping, stopped, ready, credits, credits_near, paused, unreadable, first_run,
                 strict, early_stop, weekly):
        mac = Mac()
        case(mac)
        with open(os.path.join(out, case.__name__.replace("_", "-") + ".json"), "w") as f:
            f.write(json.dumps(mac.cli("--status"), indent=1, sort_keys=True) + "\n")
        shutil.rmtree(mac.home)
    print("fixtures:", ", ".join(sorted(os.listdir(out))))
