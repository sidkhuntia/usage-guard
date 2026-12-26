# Usage Guard

Run Claude Code hard on your subscription without work dying halfway or surprise charges. This macOS menu bar app watches the five-hour and weekly limits, asks Claude to finish cleanly when one is close, and stops it before paid credits. You choose per chat what happens.

**Pre-release.** One Claude subscription per macOS user is supported. The default profile is a local label. It does not authenticate or distinguish subscriptions. Use the same account in T3 Code and the terminal. Account switching, ChatGPT and credits-only accounts are outside this release.

Website: [usage-guard.sidkhuntia.in](https://usage-guard.sidkhuntia.in)

## Install on macOS

Requires macOS 14 or later and Claude Code. The universal app includes Python for Apple silicon and Intel.

```bash
curl -fsSL https://raw.githubusercontent.com/sidkhuntia/usage-guard/main/scripts/get.sh | bash
```

It downloads the newest release, checks its checksum, installs the app, connects Claude Code and opens it. Restart Claude Code afterwards. Run the same line to upgrade.

This alpha is ad-hoc signed and Apple has not notarized it. A download made with `curl` is not quarantined, so macOS does not check it before it runs. [Read the script](scripts/get.sh) first if you want to know what it does.

### Homebrew

```bash
brew install --cask sidkhuntia/tap/usage-guard
```

Homebrew keeps the quarantine flag, so macOS blocks the first launch: open System Settings, choose Privacy & Security, then **Open Anyway**. Open Usage Guard to connect Claude Code, then restart Claude Code. `brew uninstall --cask sidkhuntia/tap/usage-guard` removes it.

### By hand

1. Download **Usage-Guard-macOS.zip** from [Releases](https://github.com/sidkhuntia/usage-guard/releases). Extract it.
2. Drag **Usage Guard.app** to Applications. Keep its name unchanged.
3. Open the app and choose **Connect Claude Code**. Restart Claude Code.

**Upgrading by hand** — quit Usage Guard and replace the app in the same location. Reopen it. The hooks run from the app bundle and update along with it. When migrating from the script installer, use Connect Claude Code to replace existing registrations. If you have a second copy, remove its login item and quit it before launching the new one.

**Removing** — choose the gear, then Disconnect, before deleting the app. This restores the previous status line and removes the four hooks. Restart Claude Code. Local history and settings backups remain on disk.

## Build from source

With Xcode and the macOS command line tools installed, run `scripts/package.sh`. This downloads checksum-pinned standalone Python archives and Sparkle, then produces `build/Usage-Guard-macOS.zip`. Extract and install as above. The older `scripts/install.sh` and `scripts/uninstall.sh` pair is for development with Apple Python and a local Swift build. Avoid mixing installation methods.

## How it works

1. **Below the wrap-up level** (90% of the five-hour limit, 95% of the weekly one) nothing happens.
2. **From that level** Claude is asked to finish the current step, save its work and leave a note of what remains. Every new message repeats it; a running task hears it once per window. You get one notification.
3. **At 100%** Claude is stopped before it uses paid credits, unless you allow them. The menu bar shows when it can continue, and you are notified when the limit resets.

### The panel

- **Chats** lists only what is still in play. Click the circle to settle a finished chat. It comes back when you send it a message, and limits still apply to it meanwhile.
- **Idle chats settle themselves** after an hour. Change that in Settings. A chat that was cut short by a limit waits until an hour after the reset (five hours at most), and one stopped by its own budget waits for you.
- **Helper chats** started by another T3 Code thread, or by running `claude` inside a working chat, are folded into the chat that started them.
- **Click a chat's name** for its options: *Wrap up* (default), *Keep going* to 100%, or *No credits* once paid credits are allowed. *Keep going* also takes back a request Claude has already received. Helpers follow this choice.
- **Budget** stops one chat at an estimated API-price cost. A chat that reaches it offers to raise it. Helpers are not counted.
- **Pause** skips wrap-up requests for an hour or until the reset. Claude still stops at 100%.

### When usage can't be read

Claude keeps working and the panel says so, because stopping on missing data stopped people who were nowhere near a limit. A charge could slip through while the data is missing. A limit that was last seen used up still stops Claude until its reset. To stop on missing data instead, turn on strict mode with `--strict on`.

**Check usage with Anthropic** (on by default) fills gaps. When local readings are missing, stale or more than five minutes old, the guard asks Anthropic's usage endpoint for the current percentages with the sign-in Claude Code already keeps in the Keychain. It spends no allowance, never refreshes or stores the token, runs at most once a minute and backs off after failures. The endpoint is undocumented and may change. Turn it off in Settings.

In strict mode, `!guard refresh` in a stopped chat explains how to let a single `Reply OK` prompt through to get a new reading. That prompt can consume allowance or credits.

**Upgrading from 0.3 or earlier** — percentages you chose become wrap-up levels instead of hard stops. Strict mode returns to its new default, off. Paid credits keep their setting. Claude Code needs one more hook, so choose Connect when the app asks, then restart Claude Code.

### Understanding costs

A chat with $30 of estimated API usage can consume $0 of paid credits if the subscription covers it. The estimate is useful for limiting work. It cannot establish a charge. Seeing an overage flag does not establish how many dollars a chat spent. No paid-dollar budget is offered.

## Commands

Run these locally in a Claude Code chat. The hook intercepts them even while ordinary prompts are blocked.

    !guard
    !guard no-credits on
    !guard budget 5
    !guard budget off
    !guard exempt on
    !guard clear
    !guard help

Rules follow the Claude Code session ID. Forking or resuming under a new ID starts with defaults. Set defaults in `~/.claude/usage-guard/default_rules.json`, for example `{"no_credits": true}`.

The installed CLI also works without the menu bar app.

    resources="/Applications/Usage Guard.app/Contents/Resources"
    guard="$resources/usage-guard.py"
    "$resources/run-python" "$guard" --status
    "$resources/run-python" "$guard" --wrap-five-hour 85
    "$resources/run-python" "$guard" --wrap-seven-day 95
    "$resources/run-python" "$guard" --five-hour 95      # optional hard stop before 100%
    "$resources/run-python" "$guard" --credits block
    "$resources/run-python" "$guard" --strict on
    "$resources/run-python" "$guard" --usage-api off
    "$resources/run-python" "$guard" --session SESSION_ID --settle
    "$resources/run-python" "$guard" --session SESSION_ID --unsettle
    "$resources/run-python" "$guard" --settle-after 43200   # 0 = never
    "$resources/run-python" "$guard" --pause 1800
    "$resources/run-python" "$guard" --pause reset
    "$resources/run-python" "$guard" --resume
    "$resources/run-python" "$guard" --session SESSION_ID --set no-credits on

## Limits and local data

The guard cannot interrupt an in-flight request or guarantee a spending ceiling. Concurrent agents can overshoot. Client hook failures, timeouts, changes to T3's internal log format or delayed provider readings can affect enforcement. Use provider-side spending restrictions when available.

The guard reads local provider logs and chat transcripts. Its state in `~/.claude/usage-guard/` can include session IDs, prompts, titles, working directories, timestamps and cost estimates. Review logs and status output before sharing. Local history and backups remain on disk.

## Development

- `scripts/test.sh` runs offline Python tests, an isolated installed workflow, Swift model tests, a build and fixture renders side by side. `tests/make_fixtures.py` regenerates the fixtures from the real guard.
- `python3 tests/mutation_test.py` deliberately changes guard logic in temporary copies to check test coverage.
- `tests/e2e_claude.sh` makes real Claude requests and can consume allowance or credits. Its simulated readings do not measure actual billing.

See the [release plan](RELEASE.md) for validation gates and future integrations.


## Website

The site is static HTML in `site/public`. Deploy it with `wrangler deploy` from `site/`. Its panel images come from the app's `--render` flag and the fixtures.

## Releases and updates

**Check for updates** in Settings opens [Releases](https://github.com/sidkhuntia/usage-guard/releases) for alpha builds. Automatic updates require a signed Sparkle feed. See [Distribution](DISTRIBUTION.md) for packaging, Homebrew, testing and signing.

## License

[MIT](LICENSE). Python and Sparkle retain their own licenses. The distributed app includes notices in Contents/Resources.
