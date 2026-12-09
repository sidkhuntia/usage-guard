"""Regenerate tests/fixtures/*.json from the real guard logic (keeps the Swift side on the true contract)."""
import json, os, shutil, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "guard"))
import usage_guard as ug
from test_usage_guard import t3_event_line

NOW = time.time()
CASES = {
    "ok":        dict(five=0.42, seven=0.31),
    "warning":   dict(five=0.86, seven=0.57),
    "blocking":  dict(five=0.96, seven=0.58, block=True),
    "paused":    dict(five=0.97, seven=0.58, pause=NOW + 2700),
    "off":       dict(five=0.97, seven=0.58, pause="forever"),
    "nodata":    dict(),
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
    if c.get("pause") == "forever": ug.set_pause(p, None)
    elif c.get("pause"): ug.set_pause(p, c["pause"])
    with open(os.path.join(HERE, "fixtures", name + ".json"), "w") as f:
        f.write(json.dumps(ug.evaluate(p, NOW), indent=1))
    shutil.rmtree(home)
print("fixtures:", ", ".join(CASES))
