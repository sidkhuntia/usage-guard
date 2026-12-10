# Usage Guard

Stops Claude Code (terminal or T3 Code) before it starts spending paid usage credits, plus a menu bar app to see and control it.

## How it works
- `guard/usage_guard.py` is installed as `~/.claude/hooks/usage-guard.py` and runs on `UserPromptSubmit`, `PreToolUse` and `PostToolBatch`.
- It reads your plan usage from the freshest source: T3 Code's provider logs (the SDK's `rate_limit_event`) or the statusline snapshot (terminal sessions).
- When the 5h or 7d window reaches the threshold (default 95%), or overage is already in use, it returns `{"continue": false}` and Claude stops. It resumes on its own after the window resets.
- Fails open: if the guard itself breaks, Claude keeps working and the error goes to `~/.claude/usage-guard/guard.log`.

## Per-chat rules
Each chat (one Claude Code `session_id`; a T3 thread keeps one id across turns) can have its own rules on top of the global guard. A chat stops at whichever limit it hits first.
- **No credits**: the chat runs only while both the 5h and 7d windows are below 98% (file `no_credit_threshold` to change it) and overage isn't in use. It ignores a global pause or Off, including an open-ended one.
- **Budget $X**: the chat stops when its estimated cost, subagents included, reaches X. Cost is metered from the transcripts (`~/.claude/projects/<proj>/<sid>.jsonl` and `<sid>/subagents/*.jsonl`), deduplicated by message id, using a price table fitted to Claude Code's own `costUSD`. Unknown models are priced at the most expensive known model.
- **Exempt**: the chat ignores the global guard (threshold, pause state and overage stop). Its own no-credits and budget rules still apply.

Set them from inside the chat (the prompt is intercepted by the hook and never reaches the model; `claude -p` echoes the original prompt after the reply):

    !guard                          status: chat cost, rules, 5h/7d usage
    !guard no-credits [on|off]
    !guard budget <5 | $5 | 5.50 | off>
    !guard exempt [on|off]
    !guard clear
    !guard help

or in the app's Chats section, or from the CLI: `--session <sid> --set no_credits on|off | budget N|off | exempt on|off | clear`.

Notes:
- Rules belong to one `session_id`. **A forked or resumed-as-new chat gets a new id and starts without rules.** Put `{"no_credits": true}` in `~/.claude/usage-guard/default_rules.json` (also `budget_usd`, `exempt`) to give every new chat defaults.
- `!guard` commands work even while the chat is blocked, so you can raise the budget or turn a rule off.
- State is in `~/.claude/usage-guard/sessions/<sid>.json`, locked with `flock` because parallel tool calls run hooks concurrently.
- The meter is an estimate. Fast mode (`speed: "fast"`) and web search prices are assumptions, and 5m cache writes are assumed at 1.25x input (current Claude Code writes 1h).

## Menu bar app
Shows both windows, a Chats section (title, cost, last active, No credits and Exempt toggles, budget menu), the threshold, the data source and when the hook last ran. Also lets you change the threshold, pause the guard (30m / 1h / 3h / until the window resets) or resume it, toggle open at login, and open the log. It notifies you when the guard stops Claude.

## Commands
    scripts/install.sh      # install hook + settings + app (idempotent, makes backups)
    scripts/test.sh         # offline: Python tests (system + default python), Swift model tests, app build, panel renders
    tests/e2e_claude.sh     # real `claude -p` runs with the repo's guard as hooks, in a temp HOME (a few small Haiku requests)
    python3 tests/mutation_test.py   # breaks each key condition in a temp copy; the unit tests must fail
    scripts/uninstall.sh

CLI: `python3 ~/.claude/hooks/usage-guard.py --status | --pause 3600 | --pause reset | --resume | --threshold 90 | --session <sid> --set budget 5`

## Limits
- Best effort: a request already in flight can't be stopped, and parallel subagents can overshoot slightly. The hard backstop is a $0 member spend limit set by your Team admin.
- Depends on T3 Code's internal log format, which could change.
