"""Regenerate tests/fixtures/*.json from the real guard logic (keeps the Swift side on the true contract)."""
import json, os, shutil, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "guard"))
import usage_guard as ug
from test_usage_guard import t3_event_line

NOW = time.time()

NEW_FIELDS = ("five_hour_threshold", "seven_day_threshold", "credits_allowed", "strict",
              "data_issue", "protection_blocking", "paid_usd", "provider", "account_id",
              "usage_api", "usage_api_error")


def with_protection_contract(st, over):
    """Fill the protection fields the app expects, without overwriting what the guard already emits.

    The guard reports them itself once it supports --five-hour/--seven-day/--credits/--strict; until then
    they are derived from the legacy status so the fixtures always carry the full contract.
    `over` forces scenario values (credits allowed, strict off, a missing-data stop...).
    """
    timed_pause = bool(st["paused"] and st["paused_until"] is not None)
    live = [w for w in st["windows"] if not w["expired"]]
    defaults = {
        "five_hour_threshold": st["threshold"],
        "seven_day_threshold": st["threshold"],
        "credits_allowed": False,
        "strict": True,
        "data_issue": None if live else "No usage reading yet",
        "protection_blocking": bool(st["blocking"] and timed_pause),
        "paid_usd": None,
        "provider": "claude",
        "account_id": "default",
    }
    for k, v in defaults.items():
        st.setdefault(k, v)
    st.update(over)
    return st


CASES = {
    "ok":        dict(five=0.42, seven=0.31),
    "warning":   dict(five=0.86, seven=0.57),
    "blocking":  dict(five=0.96, seven=0.58, block=True),
    "paused":    dict(five=0.97, seven=0.58, pause=NOW + 2700),
    "off":       dict(five=0.97, seven=0.58, pause="forever"),
    "nodata":    dict(),
    # Per-window stop levels, set even when there is no reading yet.
    "split-thresholds": dict(five=0.88, seven=0.41, over=dict(five_hour_threshold=90.0, seven_day_threshold=98.0)),
    "nodata-thresholds": dict(over=dict(five_hour_threshold=85.0, seven_day_threshold=98.0)),
    # Credit and strict controls.
    "credits-allowed": dict(five=0.62, seven=0.41, over=dict(credits_allowed=True, strict=False)),
    "strict-off":      dict(five=0.62, seven=0.41, over=dict(strict=False)),
    # Stops that Pause / Off / Exempt must not lift.
    "protection-credits": dict(five=1.0, seven=0.58, pause=NOW + 2700),
    "protection-strict":  dict(over=dict(
        blocking=True, would_block=True, protection_blocking=True,
        reasons=["usage can't be verified (strict mode)"],
        data_issue="No usage reading yet: the guard has nothing to verify")),
    "off-credits-allowed": dict(five=0.97, seven=0.58, pause="forever", over=dict(credits_allowed=True)),
    "paid-known": dict(five=0.42, seven=0.31, over=dict(paid_usd=4.2)),
    # A guard from before the protection fields: they are removed again after generation.
    "legacy":    dict(five=0.62, seven=0.41, legacy=True),
    "chats":     dict(five=0.62, seven=0.41, chats=[
        # (sid, title, first_prompt, cost, rules, age_s)
        ("c1", "Refactor billing", None, 3.42, dict(budget_usd=5.0), 30),
        ("c2", None, "fix the flaky login test in CI", 0.0, dict(no_credits=True), 900),
        ("c3", "Nightly data job", None, 12.8, dict(budget_usd=10.0, exempt=True), 7200),
        ("c4", "Scratch", None, 0.07, dict(), 86400 * 2),
    ]),
    # Enough chats that the panel has to scroll.
    "many-chats": dict(five=0.62, seven=0.41, chats=[
        ("m%d" % i, "Chat number %d with a fairly long working title" % i, None, 0.5 * i,
         dict(budget_usd=5.0) if i % 3 == 0 else dict(), 600 * i) for i in range(1, 10)]),
    "chats-blocked": dict(five=0.99, seven=0.41, block=True, chats=[
        ("c1", "Refactor billing", None, 5.31, dict(budget_usd=5.0), 30),
        ("c2", "Weekly report", None, 1.1, dict(no_credits=True), 400),
    ]),
}
for name, c in CASES.items():
    home = tempfile.mkdtemp()
    p = ug.Paths(home)
    logs = os.path.dirname(p.t3_glob); os.makedirs(logs); os.makedirs(p.dir)
    if "five" in c:
        with open(os.path.join(logs, "events.x.log"), "w") as f:
            f.write(t3_event_line(NOW - 95, five=c["five"], seven=c["seven"],
                                  five_reset=NOW + 6300, seven_reset=NOW + 190000) + "\n")
    ug.run_hook(p, '{"hook_event_name":"PreToolUse"}', NOW - 20)
    for sid, title, first, cost, rules, age in c.get("chats", []):
        st = ug.new_session(p, sid, NOW - age - 600)
        st.update(title=title, first_prompt=first, cwd="/Users/me/work/" + sid, last_seen=NOW - age)
        st["rules"].update(rules)
        st["meter"]["cost_usd"] = cost
        ug.save_session(p, st)
    if c.get("pause") == "forever": ug.set_pause(p, None)
    elif c.get("pause"): ug.set_pause(p, c["pause"])
    with open(os.path.join(HERE, "fixtures", name + ".json"), "w") as f:
        st = with_protection_contract(ug.full_status(p, NOW), c.get("over", {}))
        if c.get("legacy"):
            for k in NEW_FIELDS: st.pop(k, None)
        f.write(json.dumps(st, indent=1))
    shutil.rmtree(home)
print("fixtures:", ", ".join(CASES))
