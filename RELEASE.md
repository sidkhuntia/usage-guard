# Subscription-first release plan

Usage Guard should let people use their included Claude Code allowance confidently and decide when a chat may cross into paid usage. Its first audience is Mac users running long tasks, parallel chats or subagents. The most useful moment is before the next request, when the user can still choose to stop, wait for a reset or grant an exception.

## Accounting contract

| Evidence | What the app can say | What counts toward a paid-credit cap |
|---|---|---|
| Tokens worth $30 at API prices, entirely covered by the plan | $30 estimated API cost | $0 |
| Five-hour or weekly allowance exhausted | Continued work could use credits | No charge inferred |
| Overage reported without a billed amount | Paid usage reported, amount unknown | Unknown |
| Provider confirms a $2 incremental charge for this chat | $2 paid usage | $2 once, including after restart |

The last row is a future capability. Neither transcript prices nor a percentage crossing can split a request between included and paid usage. An account-wide balance change also cannot identify which concurrent chat spent it. Never present unavailable billing as zero. Require attributable provider records, deduplication and reconciliation after delayed updates before offering paid dollar caps. Keep the existing estimated-cost budget optional and separate.

## Policy

Finishing cleanly comes first. Each window has a wrap-up level (90% five-hour, 95% weekly) where Claude is asked to finish and save its work. The hard stop is at 100%, before paid credits, and only an explicit choice lifts it. Hard stops below 100% and strict mode (stop when usage can't be read) remain available from the command line but are off by default: in daily use they stopped work that was nowhere near a limit. A pause or a chat set to keep going skips the wrap-up only. A per-chat rule can tighten these controls.

## Adding accounts and vendors

The initial profile key is (`claude`, `default`). It identifies local preferences only. Before enabling a second account, bind every reading, rule, chat, pause and notification to a verified provider and account identifier. Do not use the newest reading across profiles. If a client does not expose enough information to identify a profile, require an explicit connection and show its scope.

Keep the provider name and account label visible. Add a profile selector only when multiple profiles are supported. Switching the panel should change the settings being viewed. Each hook must independently resolve the account that issued the request. Verify concurrent use, migration, sign-out and account switching before exposing this UI.

For ChatGPT, implement an adapter for a supported client and check its actual quota windows, available billing evidence and enforcement points. Avoid assuming that Claude's window lengths, events or pause behavior apply. Disable unavailable controls with a clear explanation. Defer credits-only accounts until a missing subscription reading can be distinguished from missing telemetry.

## Release gates

1. Verify terminal snapshot collection and custom status lines during fresh installs, upgrades and removal on clean Macs with and without T3. Check hook execution with the real client.
2. Replay partial, stale, malformed and out-of-order events, including account switches. Verify both windows across resets and interruptions. Test concurrent chats, resumed sessions, forks and subagents. Confirm no duplicate billing entries before enabling any paid cap.
3. Benchmark hook latency and memory on long transcripts, large log directories and parallel tool calls. Record p50, p95, p99 and timeouts by hardware and client version. Each installation runs locally, so compatibility and per-machine overhead are the main scaling questions.
4. Provide redacted diagnostics and prepare signed, notarized binaries for broad distribution.
5. Pilot with a small opt-in group, then expand to 100 users. Track successful setup, missing readings, unexpected charges, false stops and recovery after reset. Investigate every unexpected charge before expanding. Collect feedback without uploading transcripts.

A hook can stop future work only at supported checkpoints. In-flight requests and concurrent workers can cross a limit. Avoid promising a guaranteed spending ceiling.
