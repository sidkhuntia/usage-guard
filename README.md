# Usage Guard

A local macOS menu bar app for Claude Code subscription users. Choose when to stop work in the shared five-hour and weekly windows, and decide separately whether to allow paid credits. The hook checks before prompts, before tools and after tool batches.

**Pre-release.** One Claude subscription per macOS user is supported. The default profile is a local label. It does not authenticate or distinguish subscriptions. Use the same account in T3 Code and the terminal. Account switching, ChatGPT and credits-only accounts are outside this release.

## Install on macOS

Requires macOS 14 or later and Claude Code. The universal app includes Python for Apple silicon and Intel. T3 Code, Xcode and a separate Python installation are optional for the packaged app.

1. Download **Usage-Guard-macOS.zip** from [Releases](https://github.com/sidkhuntia/usage-guard/releases). Extract it.
2. Drag **Usage Guard.app** to Applications. Keep its name unchanged.
3. Open the app and choose **Connect Claude Code**. Restart Claude Code.

This alpha is ad-hoc signed. Apple has not notarized it, so macOS may block the download. The source build below is an alternative. Older releases with an Install.command launcher use a different installer.

**Upgrading** — quit Usage Guard and replace the app in the same location. Reopen it. The hooks run from the app bundle and update along with it. When migrating from the script installer, use Connect Claude Code to replace existing registrations. If you have a second copy, remove its login item and quit it before launching the new one.

**Removing** — choose the gear menu → Disconnect Claude Code before deleting the app. This restores the previous status line and removes the three hooks. Restart Claude Code. Local history and settings backups remain on disk.

## Homebrew

The cask lives in this repository. For private testing, use a GitHub account with access, SSH access for Git and an authenticated GitHub CLI. Review the [cask](Casks/usage-guard.rb) before trusting it. The first two commands add the tap and trust only this cask. The download step puts the authenticated release in Homebrew’s cache for checksum verification.

```bash
brew tap sidkhuntia/usage-guard git@github.com:sidkhuntia/usage-guard.git
brew trust --cask sidkhuntia/usage-guard/usage-guard
cask=sidkhuntia/usage-guard/usage-guard
archive="$(brew --cache --cask "$cask")"
mkdir -p "$(dirname "$archive")"
gh release download v0.3.0-alpha.1 -R sidkhuntia/usage-guard -p Usage-Guard-macOS.zip -O "$archive"
brew install --cask "$cask"
```

Open Usage Guard to connect Claude Code. Use `brew uninstall --cask sidkhuntia/usage-guard/usage-guard` to remove it. Once the repository and release are public, the cache step can be skipped and the tap can use HTTPS.

## Build from source

With Xcode and the macOS command line tools installed, run `scripts/package.sh`. This downloads checksum-pinned standalone Python archives and Sparkle, then produces `build/Usage-Guard-macOS.zip`. Extract and install as above. The older `scripts/install.sh` and `scripts/uninstall.sh` pair is for development with Apple Python and a local Swift build. Avoid mixing installation methods.

## Verify protection

1. Open the shield in the menu bar. Confirm that the installed hooks are detected.
2. Check both percentages, their reset times and the age of the latest reading. The guard uses Claude Code status line snapshots and T3 provider events.
3. Set an early stop for each window. The default is 95% for both. Whichever limit is reached first stops new work at the next hook. Each window resets independently.
4. Leave paid credits blocked unless you explicitly want to permit overage. Use `!guard` in a chat to inspect its rules.

### Waiting for usage data

Strict protection defaults to on. A first launch, an idle session or a reset can leave the guard waiting for fresh data. Claude Code may supply usage fields only after an API response.

**Check usage with Anthropic** (on by default) fills that gap. When local readings are missing, stale or more than five minutes old, the guard asks Anthropic's usage endpoint for the current five-hour and weekly percentages. It uses the sign-in Claude Code already keeps in the Keychain. The check is metadata only and spends no allowance. It never refreshes or stores the token, runs at most once a minute and backs off after failures. The endpoint is undocumented and may change, so the guard treats it as one more source; the panel shows the last error. Turn it off in Protection or with `--usage-api off`.

If no source has data, check the account and remaining allowance in Claude. Restart the client and check the status line. Readings older than 15 minutes are stale. For missing, stale or reset data, use `!guard refresh` in the affected chat to review the risk. If you accept possible charges, enter `!guard refresh confirm`, then send exactly `Reply OK` within 60 seconds. Only this one prompt can pass the data check. Tool calls and other chats stay protected. A different prompt cancels the permission. The guard refuses this exception for known stops, reader errors and chats with No credits enabled.

Check both readings before starting an unattended task. The refresh can consume allowance or credits and cannot guarantee a new reading. Turning off Strict mode relaxes the data check across all chats until you turn it back on.

### Controls and precedence

| Control | Effect |
|---|---|
| Strict protection | Stops work when required usage data is unavailable or unreliable. |
| Paid credits blocked | Stops at an exhausted active window or when the provider reports overage. Reaching 100% alone does not prove a charge. |
| Paid credits allowed | Permits overage subject to the other rules. This can incur charges without a dollar ceiling. |
| Five-hour and weekly stops | Independently stop at or above each selected percentage. |
| Pause or chat exemption | Skips the early percentage stops. Strict protection, credit blocking and chat-specific restrictions still apply. |
| No credits for a chat | Adds a 98% stop for either window and blocks reported overage, even if paid credits are allowed globally. |
| Estimated chat budget | Optionally stops at a token-based API price estimate, including subscription work and subagents. |
| Wind-down notice | Within 10 points of a chat's five-hour stop, or 5 points of its weekly stop, Claude is asked to finish the current step, save its work and leave a note. Every prompt repeats it; tool runs hear it once per window. |
| Settle | Hides a finished chat from the panel until it gets a new message. Its rules and estimated cost are kept. **Settle idle** hides every chat idle for over an hour that its own rules aren't stopping. |

**Upgrading from an earlier build** — a legacy shared percentage supplies the initial thresholds. An indefinite pause or an exempt chat no longer grants permission to use paid credits. Review your choices after installation.

### Understanding costs

A chat with $30 of estimated API usage can consume $0 of paid credits if the subscription covers it. The estimate is useful for limiting work. It cannot establish a charge. The guard reports the billed amount as unknown. Neither reaching a threshold nor observing an overage flag establishes how many dollars a chat spent. No paid-dollar budget is offered.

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
    "$resources/run-python" "$guard" --five-hour 85
    "$resources/run-python" "$guard" --seven-day 95
    "$resources/run-python" "$guard" --threshold 90   # set both together
    "$resources/run-python" "$guard" --credits block
    "$resources/run-python" "$guard" --strict on
    "$resources/run-python" "$guard" --usage-api off
    "$resources/run-python" "$guard" --session SESSION_ID --settle
    "$resources/run-python" "$guard" --settle-idle 3600
    "$resources/run-python" "$guard" --pause 1800
    "$resources/run-python" "$guard" --pause reset
    "$resources/run-python" "$guard" --resume
    "$resources/run-python" "$guard" --session SESSION_ID --set no-credits on

## Limits and local data

The guard cannot interrupt an in-flight request or guarantee a spending ceiling. Concurrent agents can overshoot. Client hook failures, timeouts, changes to T3's internal log format or delayed provider readings can affect enforcement. Use provider-side spending restrictions when available.

The guard reads local provider logs and chat transcripts. Its state in `~/.claude/usage-guard/` can include session IDs, prompts, titles, working directories, timestamps and cost estimates. Review logs and status output before sharing. Local history and backups remain on disk.

## Development

- `scripts/test.sh` runs offline Python tests, an isolated installed workflow, Swift model tests, a build and fixture renders.
- `python3 tests/mutation_test.py` deliberately changes guard logic in temporary copies to check test coverage.
- `tests/e2e_claude.sh` makes real Claude requests and can consume allowance or credits. Its simulated readings do not measure actual billing.

See the [release plan](RELEASE.md) for validation gates and future integrations.


## Releases and updates

The gear menu opens [Releases](https://github.com/sidkhuntia/usage-guard/releases) for private alpha builds. Automatic updates require a signed Sparkle feed. See [Distribution](DISTRIBUTION.md) for packaging, Homebrew, testing and signing.

## License

[MIT](LICENSE). Python and Sparkle retain their own licenses. The distributed app includes notices in Contents/Resources.
