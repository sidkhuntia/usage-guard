# Usage Guard

Stops Claude Code (terminal or T3 Code) before it starts spending paid usage credits, plus a menu bar app to see and control it.

## How it works
- `guard/usage_guard.py` is installed as `~/.claude/hooks/usage-guard.py` and runs on `UserPromptSubmit`, `PreToolUse` and `PostToolBatch`.
- It reads your plan usage from the freshest source: T3 Code's provider logs (the SDK's `rate_limit_event`) or the statusline snapshot (terminal sessions).
- When the 5h or 7d window reaches the threshold (default 95%), or overage is already in use, it returns `{"continue": false}` and Claude stops. It resumes on its own after the window resets.
- Fails open: if the guard itself breaks, Claude keeps working and the error goes to `~/.claude/usage-guard/guard.log`.

## Menu bar app
Shows both windows, the threshold, the data source and when the hook last ran. Also lets you change the threshold, pause the guard (30m / 1h / 3h / until the window resets) or resume it, toggle open at login, and open the log. It notifies you when the guard stops Claude.

## Commands
    scripts/install.sh      # install hook + settings + app (idempotent, makes backups)
    scripts/test.sh         # offline: Python tests (system + default python), Swift model tests, app build, panel renders
    tests/e2e_claude.sh     # real `claude -p` runs against the installed hooks (a few small Haiku requests)
    scripts/uninstall.sh

CLI: `python3 ~/.claude/hooks/usage-guard.py --status | --pause 3600 | --pause reset | --resume | --threshold 90`

## Limits
- Best effort: a request already in flight can't be stopped, and parallel subagents can overshoot slightly. The hard backstop is a $0 member spend limit set by your Team admin.
- Depends on T3 Code's internal log format, which could change.
