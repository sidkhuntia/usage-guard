"""Connect the installed app to this user's Claude Code settings with one atomic edit."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parent
CLAUDE = Path.home() / ".claude"
STATE = CLAUDE / "usage-guard"
SETTINGS = CLAUDE / "settings.json"
ORIGINAL = STATE / "statusline-original.json"
EVENTS = ("UserPromptSubmit", "PreToolUse", "PostToolBatch", "Stop")
spec = importlib.util.spec_from_file_location("config", ROOT / "statusline-config.py")
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)


def command(script):
    return shlex.join([str(ROOT / "run-python"), str(ROOT / script)])


def owned(cmd, script):
    try:
        args = shlex.split(cmd)
    except (TypeError, ValueError):
        return False
    if len(args) != 2:
        return False
    legacy = CLAUDE / ("hooks" if script == "usage-guard.py" else "usage-guard") / script
    return (args == ["/usr/bin/python3", str(legacy)] or
            (args[1].endswith("/Usage Guard.app/Contents/Resources/" + script)
             and args[0] == str(Path(args[1]).with_name("run-python"))))


def configure(action):
    settings = config.load_settings(SETTINGS)
    hooks = settings.get("hooks", {})
    current = settings.get("statusLine")
    wrapped = isinstance(current, dict) and owned(current.get("command", ""), "statusline-snapshot.py")
    if action == "status":
        ok = wrapped and current["command"] == command("statusline-snapshot.py") and all(
            any(h.get("command") == command("usage-guard.py") for entry in hooks.get(event, [])
                for h in entry.get("hooks", [])) for event in EVENTS)
        return 0 if ok else 1
    if action not in ("install", "uninstall"):
        raise ValueError("expected install, status or uninstall")
    installing = action == "install"
    if installing and ROOT.parent.parent.parent not in (Path("/Applications"), (Path.home() / "Applications").resolve()):
        raise ValueError("Move Usage Guard.app to Applications first.")
    if installing and ROOT.parent.parent.name != "Usage Guard.app":
        raise ValueError("Keep the app named Usage Guard.app.")
    before = json.dumps(settings, sort_keys=True)
    for event in EVENTS:
        kept = []
        for entry in hooks.get(event, []):
            group = entry.get("hooks", [])
            rest = [h for h in group if not owned(h.get("command", ""), "usage-guard.py")]
            if rest or not group:
                kept.append(dict(entry, hooks=rest) if group else entry)
        if installing:
            entry = {"hooks": [{"type": "command", "command": command("usage-guard.py"), "timeout": 10}]}
            if event == "PreToolUse":
                entry["matcher"] = "*"
            kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if hooks:
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)
    if installing:
        if not wrapped:
            config.write_atomic(ORIGINAL, {"version": 1, "had_statusline": "statusLine" in settings,
                                           "statusLine": current})
        settings["statusLine"] = dict(current or {}, type="command", command=command("statusline-snapshot.py"))
    elif wrapped:
        saved = json.loads(ORIGINAL.read_text())
        if saved["had_statusline"]:
            settings["statusLine"] = saved["statusLine"]
        else:
            settings.pop("statusLine")
    if before != json.dumps(settings, sort_keys=True):
        if SETTINGS.exists():
            shutil.copy2(SETTINGS, SETTINGS.with_name("settings.json.bak-usage-guard-" + str(time.time_ns())))
        config.write_atomic(SETTINGS, settings)
    if not installing:
        if wrapped:
            ORIGINAL.unlink(missing_ok=True)
        (Path.home() / "Library/LaunchAgents/com.local.usage-guard.plist").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(configure(sys.argv[1]))
    except Exception as error:
        print("Cannot update Claude Code settings:", error, file=sys.stderr)
        sys.exit(2)
