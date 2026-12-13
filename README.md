# Usage Guard

A local macOS menu bar app for Claude Code subscription users. Choose when to stop work in the shared five-hour and weekly windows, and decide separately whether to allow paid credits. The hook checks before prompts, before tools and after tool batches.

**Pre-release.** One Claude subscription per macOS user is supported. The default profile is a local label. It does not authenticate or distinguish subscriptions. Use the same account in T3 Code and the terminal. Account switching, ChatGPT and credits-only accounts are outside this release.

## Install on macOS

1. Open [GitHub Releases](https://github.com/sidkhuntia/usage-guard/releases) and download **Usage-Guard-macOS.zip** under Assets. Choose the packaged ZIP instead of GitHub’s source archive.
2. Extract the ZIP and double-click **Install.command** inside the folder. Keep the folder together. The installer backs up existing Claude Code settings and opens the menu bar app.
3. Restart Claude Code. Open the shield in the menu bar to check protection.

The ZIP includes a universal app for Apple silicon and Intel Macs running macOS 14 or later. It needs Claude Code and Apple’s `/usr/bin/python3` (3.9+). If Python is missing, run `xcode-select --install` in Terminal first. No Git checkout or Swift compilation is needed. This preview is ad-hoc signed and has not been notarized. macOS may block opening downloaded files. Use the source build below if you prefer to build locally.

To update, run the new release’s **Install.command**. To remove the app and restore your previous status line, double-click **Uninstall.command** in the extracted folder. No administrator password is needed.

**T3 Code is optional.** The terminal status line supplies usage data on its own. T3 Code sessions can also use local provider logs. The freshest reading wins, so use the same Claude account in both clients.

## Build from source and verify

Requires macOS 14 or later, Claude Code, Python 3 and Swift build tools. From the repository root, run `scripts/install.sh`. It builds and opens the app, installs the hook, and configures the terminal status line. Restart existing Claude Code sessions so they load the new settings.

1. Open the shield in the menu bar. Confirm that the installed hooks are detected.
2. Check both percentages, their reset times and the age of the latest reading. The guard uses Claude Code status line snapshots and T3 provider events.
3. Set an early stop for each window. The default is 95% for both. Whichever limit is reached first stops new work at the next hook. Each window resets independently.
4. Leave paid credits blocked unless you explicitly want to permit overage. Use `!guard` in a chat to inspect its rules.

### Waiting for usage data

Strict protection defaults to on. A first launch, an idle session or a reset can leave the guard waiting for fresh data. Claude Code may supply usage fields only after an API response. Refreshing the panel rereads local data and cannot force a provider update.

Check the account and remaining allowance in Claude. Restart the client and check the status line. Readings older than 15 minutes are stale. For missing, stale or reset data, use `!guard refresh` in the affected chat to review the risk. If you accept possible charges, enter `!guard refresh confirm`, then send exactly `Reply OK` within 60 seconds. Only this one prompt can pass the data check. Tool calls and other chats stay protected. A different prompt cancels the permission. The guard refuses this exception for known stops, reader errors and chats with No credits enabled.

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

    guard="$HOME/.claude/hooks/usage-guard.py"
    /usr/bin/python3 "$guard" --status
    /usr/bin/python3 "$guard" --five-hour 85
    /usr/bin/python3 "$guard" --seven-day 95
    /usr/bin/python3 "$guard" --threshold 90   # set both together
    /usr/bin/python3 "$guard" --credits block
    /usr/bin/python3 "$guard" --strict on
    /usr/bin/python3 "$guard" --pause 1800
    /usr/bin/python3 "$guard" --pause reset
    /usr/bin/python3 "$guard" --resume
    /usr/bin/python3 "$guard" --session SESSION_ID --set no-credits on

## Limits and local data

The guard cannot interrupt an in-flight request or guarantee a spending ceiling. Concurrent agents can overshoot. Client hook failures, timeouts, changes to T3's internal log format or delayed provider readings can affect enforcement. Use provider-side spending restrictions when available.

The guard reads local provider logs and chat transcripts. Its state in `~/.claude/usage-guard/` can include session IDs, prompts, titles, working directories, timestamps and cost estimates. Review logs and status output before sharing. Run `scripts/uninstall.sh` to remove the integration. Local history and backups remain on disk.

## Development

- `scripts/test.sh` runs offline Python tests, an isolated installed workflow, Swift model tests, a build and fixture renders.
- `python3 tests/mutation_test.py` deliberately changes guard logic in temporary copies to check test coverage.
- `tests/e2e_claude.sh` makes real Claude requests and can consume allowance or credits. Its simulated readings do not measure actual billing.

See the [release plan](RELEASE.md) for validation gates and future integrations.


## Packaging a release

Run `scripts/package.sh` followed by `tests/package_flow.sh`. The second command verifies the checksum, unpacks the ZIP into a temporary folder, installs twice, checks terminal-only enforcement and uninstalls. The app and process launch commands are stubbed during this test.

The macOS prerelease workflow builds downloadable artifacts on manual dispatch. Pushing a version tag beginning with `v` also publishes a GitHub prerelease after the tests pass. Keep the bundle version in `scripts/build-app.sh` aligned with the release.
