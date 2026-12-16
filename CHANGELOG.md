# Changelog

All notable changes to BTC-Bot will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]



### Changed
- Release and testing guidance now matches the version 5 platform: production releases are cut from the current version 5 line, and automated tests measure each change against that line by default. The old version 3 line remains only as a rollback point.

## [v5.0.6] - 2026-12-16

### Fixed
- Windows installer builds in CI no longer risk the freshly built program being stopped by Windows Defender moments after it starts during verification, which made a healthy build look crashed. The build guide now also explains the SmartScreen prompt Windows shows on first launch of an unsigned download.

## [v5.0.5] - 2026-12-16

### Fixed
- The app version shown in the header, health checks, and update notices now always names the app release, even when a Rust or frontend tag sits on the same commit. Deployment checks that prove which release is checked out use the same release-only matching, so a Rust tag can no longer stand in for the app release.

## [rust-0.9.87] - 2026-12-16

### Fixed
- The Rust backend reports the app release version the same way the Python backend does, ignoring Rust and frontend tags that share a commit.

## [v5.0.4] - 2026-12-16

### Fixed
- The header no longer clips your account name and Sign Out control off-screen on laptop-width windows, and the title and version stay on one line instead of wrapping. Secondary header items (season, BTC/ETH prices) now appear only on wide screens, matching the navigation labels. Account value chart event labels no longer pile up illegibly when trades and deposits cluster together.

## [v5.0.3] - 2026-12-16

### Fixed
- Syncing a linked bot works across accounts again: the sync dialog now finds linked counterparts on other accounts (for example a Paper Trading bot linked to a main-account bot), shows the config preview, and enables Push Config. Before, it incorrectly reported "No linked siblings yet" for cross-account pairs. Out-of-sync tooltips also summarize configuration differences readably instead of showing "[object Object]".

## [v5.0.2] - 2026-12-16

### Fixed
- Two-sided (bidirectional) bot budget checks read balances correctly on live exchange connections again, instead of failing on an unsupported balance call.
- DCA budget previews and the soft-ceiling display now match the engine's own numbers: the preview uses the backend's coefficient, and an unknown ceiling falls back to the backend value instead of showing a misleading number.
- The positions page marks the dollar total as partial instead of silently understating it when a position has no price yet.
- Backup and restore now authenticate when the database password contains special characters such as `@`, `:` or `/`.
- An explicitly empty safety-order count is treated as zero (multiplier 1.0) in both backends instead of raising an error.

## [v5.0.1] - 2026-12-15

### Fixed
- Transfer sync no longer matches or rewrites another account's row: dedup is scoped to `(account_id, external_id)` (migration 118), so each account syncs its own ledger row when two accounts overlap on the same Coinbase transaction.

## [v5.0.0] - 2026-12-14

### Changed
- The web app and trading service now ship together on version 5. Existing trading settings are preserved.
- Improved linked-account cleanup, goal synchronization and handling of timestamps on manual transfers.
- Failed wallet balance and reference price reads no longer replace a successful cached portfolio.

- Added a read-only MCP server (a separate program in `mcp_server/`) that lets an AI assistant such as Claude Desktop or Claude Code look at your accounts, positions, bots, reports and settings. It can only read: it refuses every other kind of request, hides anything that looks like a key or password, and caches answers briefly so it adds no extra load. It is not connected to anything yet; changing settings through it and scoped API keys come in later phases.
- The portfolio of a wallet (DeFi) account now loads quickly: each wallet's result is cached for 45 seconds, and after that the last good result is shown at once while one refresh runs in the background (only one at a time, and a failed refresh keeps the last good value). Tokens that have no price are remembered for 10 minutes instead of being asked about on every page view. Before, every page view and refresh re-read the whole wallet, which took 10 to 38 seconds. The server now also logs how long each stage takes.
- The host's container health check now reports a failure, instead of staying silent, when the trading stack will not start after the container is restarted.
- Restored archive and parity tooling after a trading model move.
- Updated Windows installer verification and reduced concurrent compiler memory demand.

## [rust-0.9.86] - 2026-12-14

### Changed
- Creating and deleting manual transfers, and ending your other sessions, are now served by the Rust backend, with the same results as before. Each now checks the same permission as the Python backend before doing anything else (transfers need order-writing rights, session changes need preference-writing rights), and the transfer delete and session end only ever touch your own rows.

### Fixed
- A manual transfer with a time zone in its date (an offset, a trailing Z or a Unix timestamp) used to fail with a server error; it is now stored as UTC. Both backends behave the same way.
- Ending sessions with the same session id listed twice no longer counts it twice.

## [rust-0.9.85] - 2026-12-14

### Changed
- Linking a bot to another of your accounts is now served by the Rust backend, with the same results as before. The new linked bot belongs to the target account's owner, starts stopped with no reserved balances, never gets the source's wallet key or webhook secret, and it asks you to confirm before touching a live account. The whole link happens in one step, so a failure leaves nothing behind.

## [rust-0.9.84] - 2026-12-14

Includes rust-0.9.83 (the panic-sell progress pin below), which was never activated on its own.

### Fixed
- A page asset that was missing at one instant (a release swap, or an open tab asking for an old file) used to be marked cacheable for a year, so Cloudflare kept answering "not found" for it after the file existed, and lazy-loaded parts of the app such as the market sentiment cards failed to load. Not-found answers no longer carry a cache header, and page assets are cached for five minutes at most.
- The check for held products Coinbase no longer lists now spaces out its requests and retries once when Coinbase asks it to slow down. Right after a restart it used to send a burst of about fourteen requests, hit Coinbase's shared rate limit and come back incomplete.
- The live check after each deploy waits and compares once more for the few routes that call Coinbase, so one moment of Coinbase rate limiting no longer fails a release and no longer triggers repeated Coinbase calls.

## [rust-0.9.83] - 2026-12-13

### Fixed
- The progress checks for a panic sell and for a portfolio-to-base conversion are now answered by the Python backend, which is the one that starts those tasks. They had been routed to the Rust backend, which has no record of them, so the progress window could have reported "Task not found" while the sells were running. A test now keeps them on Python until Rust starts those tasks itself.

## [rust-0.9.82] - 2026-12-13

Includes everything in rust-0.9.81, which was never activated on its own.

### Fixed
- Slow account pages no longer turn into errors. The Rust backend used to give up on a request it hands to the Python backend after 30 seconds, even though the app waits 45 and the web server allows 300. One account's portfolio can take over 30 seconds to load, and it came back as a "502" error. The limit is now 60 seconds.
- Release tooling: the live check run after each deploy now uses a login token that lasts 30 minutes instead of 5, and the deploy script waits up to 60 seconds for the new backend to start instead of 10. Both were reporting false failures on a slow start.

## [frontend-v5.0.0-rc.7] - 2026-12-13

### Fixed
- The bot editor now saves a Budget Percentage with two decimals, such as the 33.33 the Bot Budget Rebalancer sets. The browser used to refuse the save because the field only accepted one decimal.

## [rust-0.9.81] - 2026-12-13

### Changed
- Syncing a bot, report goal or report schedule to its linked copies is now served by the Rust backend, with the same results as before. It only touches your own rows on accounts you can write to, still asks you to confirm before changing a live account, and a bot sync never starts or pauses a bot.

### Fixed
- Syncing a goal's expense items now recalculates each linked copy's target from its final items. It used to read the totals from before the sync's own additions and removals, so the target could be stale. Both backends behave the same way.
- Syncing a goal's items no longer overwrites the target of a linked balance or profit goal, which is not derived from items.

## [rust-0.9.80] - 2026-12-13

### Changed
- Unlinking a bot, report goal or report schedule from its linked group is now served by the Rust backend, with the same results as before.

### Fixed
- Unlinking only ever detaches rows that belong to the same owner. A lone leftover row owned by someone else is no longer detached, and rows of another owner no longer count as part of your group. Both backends behave the same way.
- Linked-setting comparisons treat an on switch and the number 1 as the same value, like the Python backend.

## [rust-0.9.79] - 2026-12-13

### Changed
- The linked-sync previews for bots, report goals and report schedules are now served by the Rust backend, showing exactly the same differences as before and only for rows you own or can read.

## [rust-0.9.78] - 2026-12-13

### Fixed
- Editing a deal's safety orders now only suggests a new budget and waits for Apply, matching the Python backend. Rust used to resize the budget silently.
- Budget and settings edits are tied to the deal's own account.
- Provider health and linked bot status are served by the Rust backend with the correct account scoping. The voice list matches the current Python list.

### Added
- Linked goal and schedule status in Rust report responses (report routing stays pinned to Python).
- Rate-limit cooldown is now applied before the next candle request, and a bounded chart-history reader is ready for later wiring.

### Security
- Updated Rust TLS and token libraries (jsonwebtoken 10); removed the old rustls 0.21 path.

## [frontend-v5.0.0-rc.6] - 2026-12-13

### Fixed
- The home-screen app now retries a shortened landscape layout even when iOS initially reports portrait dimensions. This runs at most once during startup.

## [frontend-v5.0.0-rc.5] - 2026-12-13

### Changed
- The iPhone home-screen app requests a fresh layout when landscape launches short of the screen height. Tap the version under the app name to compare launch and current dimensions in About. Measurements stay on the device.

## [frontend-v5.0.0-rc.4] - 2026-12-12

### Fixed
- On a landscape phone, the header no longer reserves the same space above the app and on both sides of the screen at launch.

## [frontend-v5.0.0-rc.3] - 2026-12-12

### Fixed
- Tall dialogs scroll from the first control to the last on short screens. Charts fit the available height after rotation.
- The home-screen app extends the header behind the iPhone status bar and keeps controls inside safe areas.
- Copy Goal keeps its actions within reach in landscape and stacks its choices on narrow phones.

### Changed
- Updated frontend routing, redirect handling and build dependencies.

## [frontend-v5.0.0-rc.2] - 2026-12-12

### Fixed
- ATR and Stochastic now draw immediately when added or restored. You no longer need to switch candle types to see them.

## [frontend-v5.0.0-rc.1] - 2026-12-12

### Added
- Charts now shows the latest market candle’s open, close, percentage move, start time and range. The marker places the close between the low and high, even in Heikin-Ashi mode.

### Changed
- Charts keeps the last matching candle visible with a warning if a refresh fails. Hidden tabs skip polls, slow requests no longer overlap, and repeated errors slow down refreshes.
- Chart views share simultaneous requests for identical public candles. Date and time displays reuse formatters.

### Fixed
- RSI includes the latest price move and the stochastic signal starts at the first complete window.
- Charts detects volume and price-range revisions even when the close stays the same. Responses for the wrong pair are rejected.

## [v3.70.22] - 2026-12-12

### Fixed
- Dashboard deposit note is now scoped to the selected account: the recent-summary endpoint accepts an optional account id (validated against accounts you can access) instead of always summing every account.
- Toggling a bot on/off refreshes the dashboard list immediately instead of waiting up to 30s for the next poll.
- An unreadable saved projection basis falls back to 7d instead of being sent verbatim.

### Security
- Same fix as above: cross-account transfer totals no longer leak into another account's dashboard note.

## [v3.70.21] - 2026-12-12

### Fixed
- Chart sub-panels fully detach on removal: deleting an indicator from a deal chart or toggling one off in the chart modal unsubscribes it first, so later pans never reach a removed panel.
- Deep history pages past exchange holes: short or empty candle windows no longer stop the walk early, and small requests pull right-sized windows instead of full 300-candle ones.
- Report AI fails fast on a last-attempt rate limit: no 65-second sleep with no attempts left; the result is a provider error carrying the 429 detail. Negated figures (like "-75%") now repair without leaving a stray minus sign in front of the corrected value.

### Security
- Linked sync previews (bots, goals, schedules) no longer name siblings on accounts you cannot read: ungranted siblings contribute neither their row nor identifying metadata, while granted ones still show.

## [v3.70.20] - 2026-12-12

### Fixed
- Deal-card chart cleanup: the cross-panel sync wiring moved into a shared `useSyncedTimeScales` hook covered by unit tests, bringing the component back under the file-size cap with no behavior change (all 30 chart tests green).

## [v3.70.19] - 2026-12-11

### Fixed
- Charts can pan back through 1000 candles again: the backend now stitches server-side 300-candle windows (Coinbase rejects wider windows), guarded by tests that fail against single-request fetching, and the frontend requests 1000 again.

## [v3.70.18] - 2026-12-11

### Fixed
- Revert the 1000-candle chart history: Coinbase rejects any single request window over ~300 candles with a 400, which broke every chart data load. Charts are back on 300 while deeper history is reworked as server-side stitching.

## [v3.70.17] - 2026-12-11

### Fixed
- Sub-panels now open aligned with the main chart instead of the library default window, and charts load 1000 candles instead of 300 so panning back actually reveals more history instead of hitting the edge of loaded data.

## [v3.70.16] - 2026-12-11

### Fixed
- Deal-card and trading-modal charts no longer yank a manual pan back on every data refresh: the first load still frames everything, live data follows only while you haven't moved the viewport, and the indicator sub-panels pan and zoom in sync with the main chart so events stay vertically aligned.

## [v3.70.15] - 2026-12-11

### Fixed
- AI insights can show numbers again. Two faults combined: the server substituted figure tokens before validating, so it flagged its own exact figures and no figure-containing summary could ever pass; and raw-but-correct figures (e.g. the true +$7.02 profit) failed instead of being repaired. Token-cited prose now validates, exact-match raw figures are rewritten as the token and noted in the logs, while invented numbers, unknown tokens, and echo mismatches still fail closed with the cause named.

## [v3.70.14] - 2026-12-11

### Fixed
- When the AI cites a figure token that doesn't exist (e.g. `[UPNL_TOTAL]`), validation now suggests the closest real token (e.g. `[UPNL_ABS]`) so the automatic retry can comply instead of failing three times on the same invented name — the exact failure seen on the paper weekly report.

## [v3.70.13] - 2026-12-11

### Fixed
- Sync-preview deltas now name both account ends on every field line (e.g. `ai_provider — Paper Trading: gemini, Coinbase (Primary): groq`) in the goal, schedule, and bot sync dialogs — the same labeled format the link-badge hover already used — so a bare `gemini → groq` line can never read as the direction of change.

## [v3.70.12] - 2026-12-11

### Fixed
- When AI insights fail their own accuracy check, the retry now tells the model exactly which numbers were wrong instead of blindly rolling again — fewer dead "AI checked its own math and failed" reports.
- A rate-limited insight run waits about a minute for the free-tier quota to refill and tries once more, instead of failing the whole report on a busy minute.

## [v3.70.11] - 2026-12-11

### Fixed
- Groq asks for at most 900 output tokens per call: its free tier rejects any request above the 1000/min ceiling outright, and our summaries fit comfortably underneath.

## [v3.70.10] - 2026-12-11

### Fixed
- Groq reports now use `qwen/qwen3.8-27b`, which actually follows the copy-the-token instruction (verified live), instead of `gpt-oss-120b`, which freelanced raw figures in 9 straight validated rolls.
- Drift-monitor tests establish their own keyless precondition instead of depending on ambient machine state (a dev `.env` with real keys broke them when pytest ran from `backend/`).

## [v3.70.9] - 2026-12-11

### Fixed
- Figure tokens now use the familiar `[TOKEN]` bracket convention the model actually copies, instead of guillemets it ignored. Prose may cite figures only as tokens; failed validations name the offending snippet.

## [v3.70.8] - 2026-12-11

### Fixed
- FACTS examples are now token-only too: the last place raw figures could leak into the prompt (and get mimicked into prose) now shows copy-ready «TOKEN» sentences instead.

## [v3.70.7] - 2026-12-11

### Fixed
- AI insights quote figures again — but only as «TOKEN» placeholders the server fills with exact values, so prose stays lively and every number stays traceable. Raw freelanced figures still fail validation.

## [v3.70.6] - 2026-12-10

### Fixed
- AI summaries no longer freelance numbers in prose: prose tiers must contain zero figures (the validated figures block carries every number), so misattribution has nowhere to hide. Failed validations now log the full text plus the offending snippet.

## [v3.70.5] - 2026-12-10

### Fixed
- Linked-badge hover diffs now name both ends (`ai_provider — Paper Trading: gemini, Coinbase (Primary): groq`) instead of a bare arrow that read as the direction of change. Sync dialogs keep their existing push-direction format.

## [v3.70.4] - 2026-12-10

### Fixed
- Gemini retired `gemini-2.0-flash` (404 on every call); now uses `gemini-3.8-flash` per Google's own replacement notice, in the shared model-ID registry and the client default.

## [v3.70.3] - 2026-12-10

### Fixed
- AI summaries now speak in tokens: the model emits placeholders like «WIN_RATE» and the server fills exact figures before checking, so misattribution is structurally impossible instead of merely validated. Any freelanced $ or % fails closed.

## [v3.70.2] - 2026-12-10

### Fixed
- AI summaries get pre-written FACTS sentences to copy instead of selecting numbers from a data swamp, plus an explicit guard that config values (price deviation, budgets) are settings, not results. Failed summaries now log at warning so the next bad roll is diagnosable.

## [v3.70.1] - 2026-12-10

### Fixed
- AI summaries no longer die on one bad roll: each provider is retried up to 3 times on validation failures (hard errors like dead keys still fail through immediately), and the prompt now requires key figures echoed verbatim.
- Honest errors: validation failures say the AI failed its own math check; provider errors name the provider and cause.
- A selected AI provider stays put — no silent rollover. New opt-in fallback toggle per schedule tries the rest only if you enable it.

## [v3.70.0] - 2026-12-10

### Added
- Daily AI-provider drift monitor: a scheduler job checks each provider's free list-models endpoint for our configured model IDs and rolls up recent AI failure classes, so dead models and dead keys surface as status dots (with reason tooltips) in Settings → AI Providers instead of blanking report insights. State changes log one trader line; providers with no key show "unconfigured".
- Report insights are numeric-cross-checked before storage: any cited figure that doesn't recompute from the report data fails the summary closed instead of landing on your report.

## [v3.69.9] - 2026-12-10

### Fixed
- Groq retired `llama-3.3-70b-versatile` and report insights via Groq were 404ing. Now calls `openai/gpt-oss-120b` (Groq's official replacement, free tier). If your Groq key is a free one, insights flow again at zero spend.

## [v3.69.8] - 2026-12-10

### Fixed
- Saving "Edit deal" changes that affect the budget math now prompts with the recommended resized budget (old → new) for that deal, applied only if you approve. Nothing is written silently anymore; keeping the current budget is one click. Bot saves still never touch existing deals.

## [v3.69.7] - 2026-12-10

### Fixed
- Paid down three long-standing health gates: split the oversized bot, reports, and trading-model modules into focused subpackages, and moved the shared bot-access helper down into services so the layering rule holds. No routes, models, or behavior changed — all 37 bot/report routes verified identical.
- Fixed the price line losing its amber Buy→BE segment while "on fire": the fee-coverage stretch now stays rendered underneath the flames.
- Follow-on fixes the splits required: carved the new reports router package out of the trader's deployment ownership, and brought the parity schema dump current with the link-group columns.

## [v3.69.6] - 2026-12-10

### Fixed
- Removed three dead article voices (Davis, Nancy, Tony) Microsoft pulled from the endpoint — selecting them could only fail.

### Added
- Article player now shows which engine rendered the audio: a Cloud / On-device badge on the player and mini-player.
- Six on-device Kokoro voices (Heart, Bella, Sarah, Fenrir, Michael, Puck) are now selectable in the voice picker under a new On-device group — pick one to play fully local, with no cloud round trip.

## [v3.69.5] - 2026-12-10

### Fixed
- News and Videos filters are now self-healing: saved selections from before the cascade fix get scrubbed on load (unknown categories dropped, everything else kept), and any leftover sources whose category isn't selected are quietly dropped once fresh data arrives. No more stuck states, no console commands needed.
- Added a "Reset filters" button next to the category pills (articles and videos) that restores all defaults in one click and clears the saved state so it sticks.

## [v3.69.4] - 2026-12-10

### Fixed
- Deselecting a News category now also deselects its sources (same for Videos channels): the selection can no longer hold sources from a removed category, which kept filtering by a category you took away. Clearing all categories still means "all" and keeps your source picks.

## [v3.69.3] - 2026-12-10

### Fixed
- News sources (and Videos channels) now narrow to the selected categories — with CryptoCurrency selected you only see crypto outlets, greyed when they have no articles under the current filter. Clearing the categories (or selecting all) restores the full list. This also fixes the Videos tab showing no channels at all when the selection was cleared.

## [v3.69.2] - 2026-12-09

### Fixed
- The new absolute grace control actually works in production now: `PATCH /api/positions/{id}/settings` was being served by Rust, whose handler predates the feature and silently drops the new field — every trim attempt 400d with "No settings provided". The route is pinned to Python until the Rust port catches up (same mechanism as the v3.67.1/v3.67.2 link-field pins).

## [v3.69.1] - 2026-12-09

### Fixed
- Clearing the grace-orders field and hitting Save no longer fails with "No settings provided to update". The Save-gating and the submit used different values around the input's blur-reset; both now read one normalized value, and clearing the field consistently means "set to 0".

## [v3.69.0] - 2026-12-09

### Added
- Edit deal can now set grace safety orders to an absolute total — including back down to zero to reel in unused/test grace. The control shows the current count plus the resulting ceiling; adding and setting can't be combined in one request, filled grace orders stay filled, and the ceiling guard still applies.

## [v3.68.3] - 2026-12-09

### Fixed
- Grace safety-order pips now render on deals with a locked ATR price plan. The charts previously drew only the frozen targets, so grace orders added later (e.g. via Edit deal) were invisible even though the engine prices and trades them. Extra levels are derived from the plan's frozen parameters exactly like the engine does; frozen pips are unchanged.

## [v3.68.2] - 2026-12-09

### Fixed
- The linked-goal hover no longer shows a stale pre-sync delta: the cached preview is dropped whenever a sync or unlink succeeds, so the next hover refetches the current state.
- Creating a goal with link targets no longer creates the goal when the link is rejected: target validation (including the live-risk acknowledgment) now runs before anything is written, so a 400 leaves no orphaned goal behind.

## [v3.68.1] - 2026-12-09

### Fixed
- Linked expenses goals no longer report or sync the derived `target_value`: it is recomputed from items, so values saved at different recalc times showed phantom drift (and a confusing hover line). Sync now leaves it for the post-sync recalculation; balance/profit/income goals still compare and sync it normally.

## [v3.68.0] - 2026-12-09

### Added
- Unlinking a goal or schedule now asks for confirmation first, naming the item and the linked accounts it will detach from.
- Sync is explicit about direction everywhere: buttons and hovers state that syncing pushes the current card's settings to its linked siblings, and each linked card shows the other end ("Linked to Paper Trading: ...") under its title.
- Hovering a yellow (drifted) link icon now lists the actual differences instead of just "out of sync": changed fields as old → new, added/removed items by name.
- Sync scope choice: All (default, current behavior), Definition only, or Items only (goals; bots offer All / Definition only).
- Linked hover text now names what drifted: read-only sync-preview endpoints (`GET /api/reports/goals/{id}/sync-preview`, `GET /api/reports/schedules/{id}/sync-preview`, `GET /api/bots/{id}/sync-preview`) return the structured per-sibling diff a manual sync would apply — changed fields plus added/removed/changed expense items for goals, goal-link changes by name for schedules, trading-pair changes for bots. Nothing is written; previewing never touches your data. Manual sync endpoints also accept a `scope` option (`all`, `definition`, `items`) to push only part of the config — bots accept `all`/`definition` and reject `items`, since a bot has no separate item set.

## [v3.67.3] - 2026-12-09

### Fixed
- Goal and schedule cards now use the linked chain icon (yellow when configs drifted out of sync) instead of the static "Linked" pill, so drift is actually visible. Hovering the icon or the Unlink button names the linked accounts and their sync state.

### Security
- Public repository history was rewritten on 2026-12-05: internal operations documents (host runbook, backup and host-switch procedures) moved to a private repository and infrastructure identifiers (tunnel id, backup bucket name, old server addresses) were removed from every commit. Existing clones must re-clone or hard-reset. The database backup script and unit no longer ship a default bucket: set `S3_BUCKET` yourself.

### Added

- Standalone installer program: dependency plan with mandatory/optional labeling, text-mode wizard (`--tui`), self update check, uninstaller with mandatory backup, service enable/disable/start/stop, and a Windows choice between Task Scheduler and real Windows Services. Tagged `installer-v*` releases now ship CI-built macOS, Windows, and Linux binaries via `.github/workflows/build-installers.yml`.

- Open-source prep: the repo is public (open core, AGPLv3). Added CONTRIBUTING.md, SECURITY.md, CODE_OF_CONDUCT.md, issue/PR templates, .mailmap, and a CI secret-scan job; SharedGames is public (Apache-2.0). No live secrets were found in the full history; secret scanning and push protection are enabled.

- Cycle parity boundary pins (T-cycle-parity-tp-boundary): exact-boundary cases with exactly representable numbers for take-profit (100/10%, 50/25%, 200/5% with fee-tuned floors), safety-order triggers (98.0/96.0), and stop-loss (90.0) — at / one-ulp-below / one-ulp-above on both sides, killing the take-profit `>=` mutant. Generator position ids made unique per bot.
- Cycle parity property test (T-cycle-parity-real-state): seeded synthetic state generator (`parity/cycle_states.py`) plus a 500-case Python-vs-Rust agreement test (`parity/test_cycle_states.py`, fixed seed 20261130, corpus generated at test time, seed printed on failure). First run: 500/500 agree (buy 136, hold 208, none 275, sell 278).
- Quant research simulator (M0): daily-only DCA/safety-order backtester under `scripts/research/quant/` (loader, strategy engine, quick_dca.py cross-check driver) with unit tests under `backend/tests/research/`, reproducing the scratch `quick_dca.py` daily results on the candle archive.
- Quant simulator M1: multi-timeframe loader alignment, vectorized RSI/MACD/SMA/ATR indicators, adverse-first trailing take-profit, and configurable slippage (10 bps default).
- Quant simulator M2 (research tooling only): calendar-aligned walk-forward search over the DCA genome (`scripts/research/quant/search.py`) — UTC-range folds (180d unseen tests, expanding train), train-only selection with single-shot test scoring, same-fold baselines (equal-weight buy-hold, best-of-N random by the train rule, fold BTC for regime), fork-based multiprocessing, hourly-RSI entry gate. Honest report on the daily archive (65 coins, 6 folds, 43-63 coins/fold): evolved test mean +0.24/+0.23 (two seeds) vs buy-hold -0.07 and random-rule +0.09/+0.11, train mean +1.25/+1.46 vs test +0.24/+0.23; null control (champion on driftless panel) -0.008/+0.003 — the sim no longer leaks. Verdict: NO robust edge in this archive (small margin over random, persistent train/test gap); a valid, valuable answer. Champions are now real DCA shapes (n_so 3-5, TP 4-12%, trail 1-6%) instead of the rsi-70/tight-trail exploit. MTF-hourly arm +0.23, gate still unused by most winners. (Two voided headlines on the way: +8.0 from a price/RSI window-misalignment bug in evaluate_slices, then +4.6 from a same-bar-peak trailing-stop leak that printed +2.66 on driftless walks; both fixed with non-vacuous regression tests, the null test failing on the old trail code at mean +0.127.)
- Quant simulator M3 (research tooling only): hourly walk-forward (45d tests + 60d initial train x 6 folds; 60d tests do not fit the ~376d hourly span), 5 seeds, per-fold null control with bar-size-scaled sigma, per-config robustness (min over folds), genome-distance family clustering with common-fold rescoring, per-regime (BTC up/down/flat) and trades/coin reporting. Honest report on 157 hourly coins (90-127/fold): test mean -0.015 (spread -0.118/+0.025, consistent across seeds), vs buy-hold -0.056 and random-rule -0.017; null +0.045 at unscaled sigma but -0.002 at realistic hourly sigma (miscalibrated null, not a sim leak — verified by probe). Regime: up +0.009 (n=10), down -0.034 (n=15), flat -0.002 (n=5). Best family robust_min -0.048 (n=16, all seeds+folds); closest-to-flat family -0.005 (n=4). Verdict: NO robust edge at hourly scale either — do not change bots on this evidence. QR- proposal table posted in the room (not recommended).
- Quant simulator M4: driftless-price null (log-mean -sigma^2/2 so E[price] is flat; sigma scaled by sqrt(bar size)), null number per family champion in the report, and the written research summary at docs/quant_research_summary.md (method, folds, results, all bug fixes, no-robust-edge conclusion, QR- status).
- Rust cycle runner step 1 (library only, not wired into the server): read-only paper-tick (scoped snapshots in, intents out), hard refusal on any non-paper snapshot, no PgPool/exchange types in the public API by construction, mutation-hardened guards (7/7 mutants killed), golden intent run pinned. Missing market inputs (price, balance) are explicit error intents, never silent defaults.
- Cycle parity harness (test tooling only): Python-side comparator (parity/cycle_intents.py) that runs the Python strategy evaluators on recorded states and diffs intent sets against the new gated Rust bin (backend-rs/src/bin/cycle_intents.rs, JSON snapshots/market in, intents JSON out; not wired into the server). Fixture: sandbox-shaped paper account with open position. First agreement: identical buy cascade (amount 91.66666666666667) on both sides; teeth via missing-price divergence plus mirrored-guard agreement; scope-mismatch taxonomy tests.
- Cycle parity cases group 1 (test tooling only): recorded fixtures + asserted Python-vs-Rust intent equality for the DCA safety-order trigger (price below next SO) and the fixed take-profit sell; trades ride on positions as plain namespaces (SQLAlchemy-safe, no lazy loads); comparator teeth via missing-price divergence; each fixture names its expected action (the take-profit fixture initially yielded buy on both sides because DCA fired first — fixed by disabling DCA in its config so the sell path is exercised).
- Cycle parity price injection (test tooling only): the comparator and the Rust cycle runner now inject the market price into signal_data["price"] per product, mirroring live pair_processor.py:303 (previously both sides silently evaluated at price 0, which made every dip-buy trigger fire). Golden intent updated to the truthful take-profit sell; teeth test asserts price 0 differs from real prices, plus a documented single-SO saturation case. The harness-side market-JSON injection was removed again so the Rust lib injection stands alone (a wrapper injection would mask a lib regression - proven by mutant).
- Cycle parity cases-2 group A (test tooling only): trailing-stop fixture (TSL trigger at 114 vs price 113 -> sell; boundary at 116 -> TP sell instead, both sides agree), bidirectional entry-signal fixture (signal on -> buy; off -> none), short-entry fixture (short signal -> buy-side SHORT intent), two-accounts fixture (combined run equals separate runs on both sides). Runner seeds signal_data from recorded inputs plus per-product price injection; Python harness mirrors it. Mutant-proofed: removing the Rust injection makes entry/dca tests fail.
- Cycle parity rebuild guard (test tooling only): the harness always runs `cargo build --bin cycle_intents` (incremental) instead of build-if-missing, surfaces cargo stderr on failure, and a rebuild-proof test touches the bin source and asserts the binary got newer (verified it fails when the build is skipped).
 again so the Rust lib injection stands alone (a wrapper injection would mask a lib regression - proven by mutant: deleting the lib injection fails agreement + teeth tests).

### Changed

- Add a Rust base-entry and exit intent router that reuses the existing strategy
  evaluators. This is an integration primitive; production trading remains Python.
- Add a default-off Redis coordinator for Python and Rust market-stream public
  REST requests, preserving each stream's existing local request owners while
  sharing the rolling cap, request spacing, and 429 cooldown when enabled.

## [rust-0.9.77] - 2026-12-06

(rust-0.9.76 was tagged but its ship stopped at the parity gate on the Edit-deal config seeding; the coins/products routes and the Edit-deal change ship together as 0.9.77.)

### Added

- Edit deal can add grace safety orders (T-edit-deal-grace-rust): PATCH /api/positions/{id}/settings accepts add_grace_orders, bumps the position's grace count (new orders inherit the latest order's conditions), refuses to combine it with a max change or exceed the 100-order ceiling, and seeds an empty snapshot with the engine-effective config like Python v3.65.5.

## [rust-0.9.76] - 2026-12-06

(rust-0.9.75 was tagged but its ship rolled back at the live parity smoke on coin group ordering; the products/coins routes ship as 0.9.76 with the compare fixed.)

### Fixed

- Live parity tolerates unstable catalog order for /api/coins (T-coins-order-tolerance): each coin group's markets/product_ids compare as sorted lists while coin order and all other fields stay strict; unit tests pin reorder==equal, missing/extra==DIFF, and same-length-different-content==DIFF.

## [rust-0.9.75] - 2026-12-06

(rust-0.9.74 was tagged but its ship stopped at the parity gate before reaching production; these changes ship as 0.9.75.)

### Added

- GET /api/coins served by the Rust signed client (T-rust-batch-a1b): no-auth system route with Python-identical grouping/sorting, 10-minute result cache, unsupported-backend requests delegate to Python (no hard 501); parity agreement gated, live paper diff owed before ship.
- GET /api/products served by the Rust signed client (T-rust-batch-a1): per-account client with rule-12 scoping and system fallback, shared 1h catalog cache with bypass support, tradeable-only shaping/sort identical to Python; unsupported-exchange accounts fail closed (501). Parity: sandbox shaping/scoping/validation agreement; live paper diff still owed before ship.
- Cycle runner fail-closed refusal (T-cycle-refuse-unsupported): run_cycle emits an `error` intent (`kind: unsupported`, `detail` = the key) instead of silently deciding when a bot config carries keys the cycle flow cannot evaluate (safety_order_conditions, safety_order_overrides, minimum-mode take-profit conditions, non-bidirectional base-order conditions, non-indicator strategy types).

## [rust-0.9.73] - 2026-11-30

### Added

- Rust batch A2 group 1: ported GET /api/positions/exit-progress/by-account (pure-DB sale-in-progress shaping, account-scoped) and GET /api/untradable-positions (fail-open catalog + per-product dead verification, mirrored caches) to backend-rs bit-exact, with parity scenarios (incl. cross-account scoping) and recorded shaping/dead-answer unit tests on both sides.

## [rust-0.9.72] - 2026-11-30

### Added

- The Rust server now reads and saves the separate sell/buy drift thresholds for the portfolio rebalancer (`drift_over_pct`, `drift_under_pct`, with the clear flags and the effective values), matching Python v3.65.0. Without it, saving the new limits through the Rust-served settings route would not persist.

## [rust-0.9.71] - 2026-11-30

### Fixed

- The live production check now judges portfolio prices by how much a price gap moves the portfolio total (a small holding priced from Python's up-to-one-hour-old cache no longer fails the check), keeps totals and balances strict, and prints the first differing fields when a route differs. rust-0.9.70 passed every other route (220 of 222) and was held back only by this.

## [rust-0.9.70] - 2026-11-30 (tagged, activated then rolled back by the live smoke: stale Python prices on small portfolio holdings; shipped in 0.9.71)

### Fixed

- The live production check no longer fails on a cold Python cache: Python probes get a 120 s timeout (Rust 60 s) and each parameter source is warmed once first. This was the only thing that stopped rust-0.9.69 (all of its routes passed the full parity suite) from going live.

## [rust-0.9.69] - 2026-11-29 (tagged, activated then rolled back by the live smoke: cold-cache timeout in the smoke itself; shipped in 0.9.70)

### Added

- The Rust backend now serves the user-level aggregate portfolio read (`GET /api/account/portfolio`), merging the caller's owned live CEX accounts (shared memberships excluded) with a paper fallback and user-keyed caches, reusing the per-account portfolio math bit-for-bit and delegating nothing (DEX accounts simply do not merge).

### Fixed

- The public rate-limit parity check sends its setup requests concurrently so a loaded machine can no longer push them outside the limiter's 60-second window.

## [rust-0.9.68] - 2026-11-29 (tagged, never deployed: passed every gate except a load-sensitive limiter parity test; shipped in 0.9.69)

### Fixed

- Bots product lists follow product_id order from the junction table (deterministic and explicit); Python reads undefined heap order, so the live smoke compares product_ids unordered for that route.
- Live parity gains a per-route volatile tolerance: dust-sweep and paper portfolio bodies allow 3% on price-derived floats (Python's 1h-cached bulk prices versus fresh Rust fetches), while live Coinbase reads stay at the tight default.

## [rust-0.9.67] - 2026-11-29 (tagged, activated then rolled back by the live smoke: bots pair order and price tolerance; shipped in 0.9.68)

### Fixed

- Paper portfolio parity: the Rust port keeps unpriced altcoins as zero-value holdings in file order (never drops or sorts them) and prices them with one bulk catalog fetch (USD pairs, then a BTC-pair fallback) instead of one network call per coin, matching Python's `paper_valuation_service` exactly.
- Bots product lists preserve the bot's configured pair order instead of junction index order, matching Python's `get_trading_pairs`.

## [rust-0.9.66] - 2026-11-29 (tagged, activated then rolled back by the live smoke: paper-portfolio, bots-order and tolerance divergences; shipped in 0.9.67)

### Fixed

- The post-activation live check now finds the account ids it needs from the real accounts list (the old path returned the web app page and quietly skipped every per-account route), refuses to skip a route that must be proven live, and waits out a backend restart by the watchdog instead of failing the whole release.

## [rust-0.9.65] - 2026-11-29 (tagged, activated then rolled back by the live smoke: tooling issues; shipped in 0.9.66)

### Fixed

- Release the certified per-account portfolio read from the Python-side pin guard: `GET /api/accounts/{account_id}/portfolio` is explicitly listed in `RELEASED_TO_RUST` and the pin tests assert the 5 remaining account-read routes stay pinned plus the released route is `rust:true` in the committed ledger.

## [rust-0.9.64] - 2026-11-29 (tagged, never deployed: failed the ship gate on the pin guards; shipped in 0.9.65)

### Added

- The Rust backend now serves the per-account portfolio read (`GET /api/accounts/{account_id}/portfolio`), mirroring Python's holdings, PnL, and balance math bit-for-bit with the same shared file cache, and delegating unsupported account kinds (DEX, non-Coinbase CEX) to Python verbatim.

## [rust-0.9.63] - 2026-11-29

### Fixed

- The Rust check-bot route answers a missing `bot_type` query parameter with FastAPI's 422 `missing` shape instead of a plain-text 400, matching Python exactly (caught by the live parity smoke on the rust-0.9.62 train).

## [rust-0.9.62] - 2026-11-29 (tagged, deployed then rolled back by the live parity smoke; shipped in 0.9.63)

### Added

- The Rust backend now serves the soft-block config write (`PUT /api/positions/soft-block-config`), an owner-or-manager upsert mirroring the ORM no-op semantics.

### Fixed

- Test helpers that start throwaway Redis and PostgreSQL servers now retry on port races and wait for a real reply before use.

## [rust-0.9.61] - 2026-11-29 (tagged, never deployed; shipped in 0.9.62)

### Added

- The Rust backend now serves the account toggle write (`PUT /api/accounts/{account_id}/blacklist-liquidation-settings`), owner-scoped with the accounts write permission, completing the pair with the already-ported GET.

- The Rust backend now serves the pure-compute safety-order preview route (`POST /api/bots/so-condition-preview`), resolving per-order inheritance exactly like Python with no database, exchange, or auth involved.

### Fixed

- A flaky public rate-limit parity check now tolerates the limiter window rolling during setup.

## [rust-0.9.60] - 2026-11-29 (tagged, never deployed; shipped in 0.9.62)

### Added

- The Rust backend now serves the read-only collapse-risk route (`GET /api/blacklist/collapse-risk`), reading the same `coin_collapse_risk` settings row as Python and matching its fail-open staleness and entry-shape behavior bit-for-bit.

### Fixed

- A flaky parity check on invitation rate-limit timing now tolerates a one-second boundary.

## [rust-0.9.59] - 2026-11-29 (tagged, never deployed; shipped in 0.9.62)

### Fixed

- Tidied one Telegram send check so the Rust build passes the stricter lint gate; behavior is unchanged.

## [rust-0.9.58] - 2026-11-29 (tagged, never deployed; shipped in 0.9.59)

### Added

- The Rust backend now serves the read-only seasonality routes (`GET /api/seasonality` and
  `GET /api/seasonality/check-bot`), resolving the same Fear & Greed / CoinGecko ATH / BTC
  dominance metric caches and matching the Python responses bit-for-bit. `POST /api/seasonality`
  stays on Python.

## [rust-0.9.57] - 2026-11-23

### Added

- The Rust backend now serves coin icons (`/api/coin-icons/{symbol}`), sharing the Python backend's icon cache
  folder and matching its responses, including cache headers and partial-content requests, and its letter
  fallback when an icon cannot be fetched.

## [rust-0.9.56] - 2026-11-22

### Added

- The Rust backend now serves the positions page summary (completed-trade stats, realized profit and loss, and
  balances for one account), matching the Python backend, including per-account and per-user scoping and its
  20-second cache.

## [rust-0.9.55] - 2026-11-22

### Changed

- The live comparison that gates every Rust release now also tolerates live market prices and rolling
  evaluation counts moving between two requests, while still failing on any change in structure or fixed fields.
  This release also carries the market-data routes and public rate limiter first built as rust-0.9.54.

## [rust-0.9.54] - 2026-11-22

### Added

- The Rust backend now serves the ticker, batch prices, and the BTC and ETH price routes, matching the Python
  backend (live market data, cached the same way).
- The Rust backend now rate-limits its public market-data routes the same way the Python backend does (120
  requests per minute per client address), including routes it already served.

### Fixed

- A failed market-price lookup was cached for five minutes for any error; now only a "not found" answer is cached,
  as in the Python backend.
- The Rust backend now works out a visitor's address from the proxy headers exactly as the Python backend does.

## [rust-0.9.53] - 2026-11-22

### Changed

- The Rust backend now decides in one place whether an account is a paper account, a Coinbase account or an
  unsupported exchange, instead of each route doing it separately. An account on an unsupported exchange can no
  longer be quietly treated as a Coinbase account. No change to the answers for the current accounts.

## [rust-0.9.52] - 2026-11-22

### Added

- The Rust backend now serves an account's dust-sweep settings (which small balances count as dust and what the
  sweep would convert), matching the Python backend exactly, including per-account scoping.

## [rust-0.9.51] - 2026-11-22

### Changed

- The live comparison that gates every Rust release now tolerates the parts of a busy production system that
  legitimately move between two requests (new log rows, live price-derived bot numbers) while still failing on
  any real difference in structure, identifiers or fixed fields. No change to what the Rust backend serves.

## [rust-0.9.50] - 2026-11-22

### Fixed

- The Rust account balances route now reads tiny ETH amounts the exchange leaves out of its portfolio
  summary from the account list instead of reporting zero, matching the Python backend.

## [rust-0.9.49] - 2026-11-21

### Fixed

- The Rust account balances route no longer holds a briefly failed ETH balance lookup as a real zero
  for a minute; a failed or missing lookup is now retried on the next request, like the Python backend.
- The Rust market-data stream's request budget now heals gradually after a rate-limit response,
  matching the Python budget.

## [v3.67.2] - 2026-12-09

### Note
- `v3.67.1` was tagged on a commit whose ledger flip could not route (the map generator only pinned unported routes) and never deployed; the working fix below ships as `v3.67.2`.

### Fixed
- API routing: the 14 bot/goal/schedule read-write routes whose responses grew link fields (`link_group_id`, `linked_account_ids`, `in_sync`) are pinned to Python (`parity/ledger.py` `PYTHON_ROUTED`) until the Rust port catches up — so linked badges, yellow drift icons, and sync buttons actually render instead of silently receiving the old shape. The two list routes additionally needed exact nginx pins: they are shadowed by the `GET /api/reports/{report_id}` catch-all. Also fixed the map generator to pin any uncovered static route shadowed by a covered capture pattern, and fixed a vacuous regex assertion in `test_ledger.py` that never actually matched rendered Rust routes.

## [v3.67.0] - 2026-12-09

### Added
- Manual-only sync for linked bots, goals, and schedules: nothing propagates automatically anymore. Bots get a Link action (stopped, zero-balance config twin on another account), a Sync dialog (push this bot's strategy, parameters, pairs, and budget to chosen siblings — never positions, orders, trade history, P&L, or enabled state), and Unlink. Goals and schedules get Sync-to-linked buttons with the same push model. Linked items show a chain icon (yellow when configs drifted out of sync); hovering names the linked accounts and their sync state. Syncing or linking toward a live account requires explicit acknowledgment — typing the bot/goal name for paper-to-live syncs.
- Manual-only sync for linked bots, goals, and schedules (API): `POST /bots/{id}/link-to-account`, `POST /bots/{id}/sync-to-linked`, `POST /bots/{id}/unlink`, `POST /goals/{id}/sync-to-linked` and `POST /schedules/{id}/sync-to-linked` (subset-selectable; whole config including expense items and goal links, with schedule run state recomputed rather than copied). List and detail views carry an `in_sync` drift flag with the already-present linked-account info. Any copy, link, or sync toward a non-paper (live) account now requires `acknowledge_live_risk: true`, so live configuration can never change silently.

## [v3.66.2] - 2026-12-09

### Fixed
- Account toggle: switching between Live and Paper now prefers an account you own, falling back to a shared one. Previously the first paper account in server order won, so a shared "Demo USD Paper" could beat your owned "Paper Trading". Goal copy/link pairing uses the same owned-first preference.
- News: deselecting all sources no longer wipes the source filter list — the full list stays visible (parity with categories), so you can pick a handful directly.

## [v3.66.1] - 2026-12-09

### Note
- `v3.66.0` was tagged on the wrong commit and never deployed; the goal copy/link release below ships as `v3.66.1`.

## [v3.66.0] - 2026-12-09

### Added
- Financial Goals: added a copy-to-account button on each goal card to duplicate a goal (including all expense and savings-target items) to your paired Paper/Live account in one click, or pick from a dropdown when you have multiple active accounts. When the goal is linked to report schedules, a dialog lets you optionally copy any of those related schedules along with the goal (re-linked to the copied goal). Copies keep the original name unless that name already exists on the target account, in which case ` (Copy)` / ` (Copy 2)` is appended.
- Financial Goals: goals (and report schedules) can now be linked across accounts instead of copied. Edits to a linked goal — definitions, expense items, ordering — sync to its counterparts on other accounts, while each account keeps its own progress, saved-so-far balances, and snapshots. The copy dialog offers Copy (independent) or Link (synced), per-schedule link-or-copy choice, Linked badges, one-click unlink, and an opt-in "also delete linked goals/schedules" checkbox on delete (plain delete only detaches).

## [v3.65.5] - 2026-12-05

### Added
- Edit Deal: new "Add grace safety orders" control for deals that have used all of their regular safety orders. It adds to the deal's grace orders (the regular maximum is unchanged and the deal's budget is not resized); the new grace orders inherit the entry conditions of the latest order. Backed by a new `add_grace_orders` field on the deal-settings request.

### Fixed
- Editing a deal that had no stored settings copy no longer replaces the bot's whole configuration with just the edited field; the copy is now seeded from the bot's effective configuration first.

## [v3.65.4] - 2026-11-30

### Tests
- The test suite is now hermetic (no real network calls, order-independent) and has ~320 new tests around the market-stream pipeline; no behavior change. A timing-sensitive test now measures CPU time instead of wall-clock time, and one unused warning filter was removed. No application code changed, so there is nothing to deploy.

## [v3.65.3] - 2026-11-30

### Changed
- The advanced price-bar "Reset to defaults" button is now labelled "Reset effect settings" with a tooltip saying your on/off choice is kept (behaviour unchanged), and the panic-sell confirmation now reads "Cancel all deals" instead of repeating the page's own Cancel wording.

### Tests
- New unit tests for safety-order sizing and trigger conditions and for the market-stream readiness and repair gating, each verified by deliberately breaking the code and confirming the tests fail.

## [v3.65.2] - 2026-11-29

### Fixed
- Portfolio values on the Python backend no longer use coin prices that can be up to an hour old: valuation prices now refresh at most every 60 seconds (one shared fetch for concurrent requests), so small holdings are valued at close to live prices.
- The Rust code on the release line now matches the main line for rest-budget and Telegram handling, so its tests and lint are fully green.

## [v3.65.1] - 2026-11-29

### Changed
- Rebalancer drift controls redesigned: one slider by default ("Rebalance when off target by N%"); a new "Set sell and buy separately" link swaps it for two sliders ("Sell when over target by" / "Buy when under target by"), each also typeable up to 100%. "Use one value for both" returns to the single slider. No database or backend change.

## [v3.65.0] - 2026-11-30

### Added
- Separate sell/buy drift thresholds for the portfolio rebalancer: set "Sell when over target by" and "Buy when under target by" independently; leave a field empty to use the single drift threshold (unchanged behaviour for everyone who does nothing). Requires a database migration (two nullable columns on accounts).

## [v3.64.19] - 2026-11-29

### Fixed
- The host health watchdog no longer restarts the web or trader service after a single slow health check. It now needs three unhealthy checks in a row (about 105 seconds, configurable), so a brief garbage-collection pause cannot trigger a restart that resets the multi-hour quote warmup.

## [v3.64.18] - 2026-11-29

### Fixed
- The account rebalancer now measures drift the same way the Rebalance Status screen does (market value of everything the account holds), for paper and live accounts. Before, the screen could show a 7-point drift while the rebalancer, which counted open positions at cost and ignored altcoins, saw only 4 points and never traded. Detection and trade sizing now come from one shared calculation.

## [v3.64.17] - 2026-11-29

### Changed
- The season detector now reads Fear & Greed, BTC dominance and the all-time-high view from the shared metrics cache and only fetches live on a cache miss, so a rate-limited CoinGecko no longer silently drops the dominance signal and understates confidence.

## [v3.64.16] - 2026-11-28

### Added
- Trader slowdown watchdog and container guard (systemd units under deployment/): restart the trader only after consecutive bad checks, zero pending orders, a cooldown and a daily cap, with a single-instance lock so overlapping timer runs cannot double-restart; the guard recycles the shared container only when it cannot be entered.

## [v3.64.15] - 2026-11-22

### Security
- The news-source robots.txt check no longer follows redirects blindly or reaches internal addresses. Every address it contacts, including each redirect, must now be a public internet address; private, loopback, link-local, Tailscale/CGNAT and other non-public addresses are refused, and a refused address looks exactly like an unknown domain.
- The same stricter address check now protects the other places the server fetches web addresses (adding a news source, article content, news images, news previews).

## [v3.64.14] - 2026-11-21

### Fixed
- The account balances now include tiny ETH amounts the exchange leaves out of its portfolio summary, instead of showing zero.

### Changed
- Production now runs on the home server instead of the cloud host, with the same data and nightly backups.

## [v3.64.13] - 2026-11-15

### Fixed
- After the exchange briefly rate-limits the market stream, its request allowance now recovers within minutes instead of hours, so candle history repair is no longer starved and thin-coin series come back sooner.
- A coin that recovers from the delist-risk watch now comes back with its most recently reviewed category instead of the one it had when it was flagged.

### Added
- A low-overhead event-loop load sampler that records which application functions use the most CPU, so slow-cycle stalls can be traced to their cause.

## [v3.64.12] - 2026-11-09

### Added

- An optional shared request budget (off by default) lets the trading engine and the upcoming
  streaming service share one exchange request limit, so neither can starve the other. Nothing
  changes until it is switched on with `ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED=true`.

## [v3.64.11] - 2026-11-09

### Changed

- Busy trading minutes no longer freeze the trading engine for several seconds. When many
  candles were waiting to be finalized, every incoming trade batch re-sorted and rebuilt all of
  them; each candle is now rebuilt only when it actually received new trades.

## [v3.64.10] - 2026-11-09

### Changed

- The trading engine pauses far less often. Its periodic memory cleanup used to scan the whole
  in-memory market history every half minute or so, freezing the main loop for about 0.8 seconds
  each time and delaying bot cycles. Cleanup now runs on a calmer schedule, with one full pass
  every 20 minutes. It can be switched off with `GC_TUNING_ENABLED=false`.
- Saving candle history no longer creates a temporary database object for every candle, which
  cuts memory churn during warmup.

## [v3.64.9] - 2026-11-09

### Changed

- The trading engine's stall report now also shows how much time its memory cleanup takes
  (per generation, with a log line when a single cleanup is slow) and how much of each pause
  overlapped with it, so we can tell whether the periodic pauses come from garbage collection.

## [v3.64.8] - 2026-11-09

### Changed

- The trading engine's stall report now names the application code responsible for each pause
  of the main loop (not just the library underneath), and keeps a separate list of the
  innermost library calls, so slow database work can be traced to the feature that triggers it.

## [v3.64.7] - 2026-11-08

### Changed

- When the trading engine's main loop stalls, the server now records exactly which code was
  running and for how long, and reports it on the trader health page and in a single log line
  per stall. This makes the delays that make some bot cycles run late traceable to their cause.

## [v3.64.6] - 2026-11-08

### Changed

- The server does less repeated work when it finalizes market-data candle closes, leaving more
  room for bots to run on time. Candle-close planning is cheaper per series, and one check that
  compared every series against every candidate on each pass now runs once per pass.
- The market-data health report shows how often candle-close finalizing runs and how much time it
  takes, so slowdowns can be traced to their cause.

## [v3.64.5] - 2026-11-08

### Fixed

- The connection counts on the once-a-minute market-data health line always read zero, because they
  looked in the wrong place inside the HTTP client. They now show real in-use and idle connections,
  and a warning is logged once if they ever become unreadable again.
- **Phase 3 now judges canonical REST candles against their authoritative REST finalization.** Raw websocket-versus-REST differences remain visible for operations, but can no longer quarantine the canonical transport cohort or block promotion when the candle dispatched to strategies is authoritative.
- **The corrected canonical parity boundary starts a fresh Phase 3 evidence cohort.** Earlier samples that treated observational raw-feed differences as canonical failures are not reused.
- Complete the bounded restart-recovery proof from the authoritative canonical close without
  crediting normal acceptance evidence before that evidence is ready.
- **The bounded stream-reconnect exercise no longer waits for unrelated strategy-history warm-up.** It still requires a clean canonical transport baseline, zero repair-SLA breaches, drained shadow capture, full redundant coverage, dedup headroom, and a connected target shard.
- **Startup parity now quarantines a delayed first live trade in its actual candle minute.** A socket message delivered after the minute rolls over can no longer seed an incomplete canonical candle.
- **The delayed-first-trade parity cohort is discarded before Phase 3 evidence resumes.** Corrected startup coverage begins a fresh clean evidence generation.
- **Phase 3 promotion no longer treats unavailable strategy history as a canonical-stream failure.** The checker still reports strategy-history readiness, while the canonical two-close cohort remains the advancement requirement and strategy evaluation/trading stay fail-closed.
- **Canonical parity now excludes a source's first partial live minute after startup.** Evidence begins only after full-minute trade coverage, while an already-live alternate source can still cover the bucket.
- **The startup-parity-contaminated cohort is discarded before Phase 3 evidence resumes.** The corrected startup boundary starts a fresh clean evidence generation.
- **Delayed startup subscriptions now retain restart recovery identity after the first close sweep.** Initial backfill delays cannot turn earlier startup minutes into ordinary repair-SLA gaps after their temporary quarantine expires.
- **The invalid startup-gap cohort is discarded before Phase 3 evidence resumes.** The corrected lifecycle starts a fresh clean evidence generation.
- **Delayed initial stream subscriptions now keep every missed startup minute in restart recovery.** A long initial repair no longer turns the intervening startup buckets into ordinary live gaps, while genuine later gaps remain subject to the repair SLA.
- **The breached startup cohort is discarded before Phase 3 evidence resumes.** The corrected startup attribution begins a fresh clean evidence generation.
- **Restart recovery can now confirm a quiet exact one-minute gap without waiting for unavailable older REST history.** It uses only the immediately preceding restored live candle, while synthetic, noncontiguous, non-restart, and higher-timeframe history remain ineligible.
- **Phase 3 evidence now starts a new clean generation after the restart-repair correction.** The prior v6 cohort had fail-closed repair-SLA breaches and cannot be used for promotion.

## [v3.64.4] - 2026-11-07

### Added

- The once-a-minute market-data health line now also shows which part of the app made the Coinbase
  requests (bot evaluations, repairs, executors, routers and so on), and its connection counts now
  cover every event loop. This makes the next speed-up measurable. Nothing about how requests are
  sent or paced changed.

### Changed

- Internal tidy-up: the price and candle helper functions moved out of the large market-data module
  into their own module, with every caller updated. No behaviour change.

## [v3.64.3] - 2026-11-02

### Fixed

- Market data stopped refreshing a few hours after each restart: the shared connection pool to
  Coinbase slowly filled with stuck connections, so more and more bots waited on data and fell
  behind. A request that is cancelled or times out now keeps its slot until its connection is
  actually finished, and a sick pool is replaced with a fresh one (in-flight requests get 15
  seconds to finish first, and at most one replacement every 5 seconds). A pool timeout is no
  longer retried immediately, which only made a jam worse.
- The once-a-minute market-data health line is now visible in the production log (it was being
  dropped) and also reports pool use: connections in use and idle, active slots and how many
  times the pool was replaced.

## [v3.64.2] - 2026-11-02

### Fixed

- When many pairs asked for the same market data at once (for example the full product list), the
  first request giving up after its time budget also cancelled the shared fetch for everyone else,
  so the data was never stored and the next request started over. The shared fetch now keeps
  running when the first requester gives up, later requests join it instead of starting a second
  one, and everyone who was waiting gets the result.

### Changed

- Market-data retry and timeout messages in the log now say what kind of failure it was (for
  example a read timeout) instead of printing an empty message.
- The trader now logs one health line a minute with how long the event loop was blocked, how many
  public market-data requests of each kind were made, and how many are waiting in the queue, to
  help find the cause of slow data refreshes. It changes nothing about how requests are paced.

## [v3.64.1] - 2026-11-02

### Fixed

- A deal that closes in a single sale now records its own profit percentage directly. Before, the
  lifetime percentage was rebuilt by subtraction, which could round to zero or the wrong value for
  very large or very small amounts. Deals closed in several steps are calculated exactly as before.

### Changed

- Order and trade lookups that confirm an earlier fill (used to avoid placing the same order twice)
  are now served by a database index instead of scanning the whole trades table, so they stay fast
  as trade history grows. The index is created by the standard migration step during the update.

## [v3.64.0] - 2026-11-01

### Added

- Open positions on a pair that Coinbase can no longer trade are now flagged on the Positions
  page with a "No longer tradable" badge and a separate "Cancel position (keep coins)" button.
  Each pair is checked against Coinbase's own product list and verified one by one before it is
  flagged; if the check cannot be completed, nothing is flagged.

### Changed

- On a position card, the old "Cancel" button, which only expanded the details panel, is now
  labelled "Show/Hide details". Cancelling a position is its own clearly labelled action.
- Cancelling a position now checks its pending and limit-close orders with the exchange and only
  reports success when the exchange confirms; if a cancel cannot be confirmed you get an error, and
  the position stays open unless one of its orders filled in the meantime, in which case the error
  says the position was closed by the filled orders.
- The shared market-data rate limiter now releases the slot of a queued request that is cancelled,
  so later requests are not delayed by it. It stays bounded, and one disappearing waiter can no
  longer block the others.

### Fixed

- Stop asking Coinbase about retired products: a pair is treated as retired only when Coinbase
  itself answers "not found" in one of its two known retired-product forms for that exact product,
  and it is then skipped for an hour instead of being polled again and again.
- Aligned the BTC and USD zero lines on the PnL-by-pair chart while keeping tick labels in their
  currency units.

## [v3.63.46] - 2026-10-31

### Added

- Every new position now records why it was allowed to open: the 24-hour volume, the
  threshold, the 7-day median (when used), the spread, and the time of the check are
  saved with the position, so a thinly traded entry can always be explained afterwards.
- A bot can now require steady volume instead of a single busy day: with
  `volume_gate_use_7d_median` on, the volume that counts is the lower of the last 24
  hours and the median of the last 7 completed UTC days. Days with no trading count as
  zero, and a pair with fewer than 5 days of history is blocked rather than guessed at.
- A bot can now refuse to enter a pair whose order book is too wide: set
  `max_entry_spread_pct` and a new position only opens when the gap between the best bid
  and ask is within it. If the order book can't be read, the entry is blocked.
- A real-money bot with no minimum daily volume set is now blocked from opening new
  positions until you set one (or explicitly set `allow_unrestricted_volume`). Paper
  accounts are unaffected, and existing positions are never touched.

### Fixed

- A volume check could be fooled by a bad number from the exchange (not-a-number or
  infinite values slipped through as "enough volume"); those now block the entry. The
  cached 7-day figures are also kept separately per exchange and per day, so one market's
  history can no longer be used for another or carry over past midnight.

## [v3.63.45] - 2026-10-31

### Fixed

- A chunked exit (selling a large position in pieces) can no longer get stuck. After a
  piece sold and then 30 minutes passed with no fill, the stall check paused the exit
  every cycle, and since a pause sells nothing, the hold could never lift even when the
  order book became fillable again. A stall is now only a note on the plan: any piece that
  meets the exchange minimum and your price floor still sells, and the exit pauses only
  when nothing is fillable (the message then shows both reasons).
- One-shot scripts and background reviews (such as the weekly coin review) can no longer
  leave an open connection pool behind when they use public market data.

### Changed

- Public market-data requests now reuse a bounded connection pool on the main and
  background event loops instead of opening a new connection for every request. One-shot
  scripts keep using a short-lived connection that is always closed.
- Live candle checkpoints are written with a per-flush size budget: a single flush can no
  longer send an unbounded amount of full candle history to Redis. Series that do not fit
  are deferred to the next flush, and a failed retry no longer overwrites a newer
  correction for the same candle.

### Added

- Stream health now reports `full_deferred` and `full_deferred_bytes`, counting checkpoint
  sends deferred by the new size budget.

## [v3.63.44] - 2026-10-31

### Added

- Added a read-only planning component for identifying paper positions in
  confirmed-delisted products and estimating closes from valid reference
  candles. It does not close positions.

### Changed

- Simplified the profit and loss chart's currency-axis calculations while
  preserving their existing display behavior.

### Fixed

- Limited safety-order preview generation to the declared strategy limits,
  including when per-order overrides are present, preventing oversized
  configurations from consuming excessive resources during validation.

## [rust-0.9.48] - 2026-11-12

### Added

- The Rust market-data stream can now take its 5-minute, 15-minute, 1-hour and 6-hour candles from
  Coinbase's own candles instead of building them from 1-minute data, which differed from Coinbase
  by up to about 1%. It is off by default (`ZENITH_STREAM_NATIVE_CANONICAL`) and is enabled
  deliberately on the shadow stream first.

## [rust-0.9.47] - 2026-11-11

### Fixed

- Resetting an account's trade history (and any other action served by Rust that asks for an
  authenticator code) no longer rejects correct codes for accounts that use an authenticator
  app. Wrong codes now also count toward the same 5-failures-in-15-minutes lockout the Python
  backend uses.

## [rust-0.9.46] - 2026-10-29

### Fixed

- Rust web startup retries temporary branding-storage failures and falls back
  promptly if the storage service does not respond.

## [v3.63.43] - 2026-10-27

### Fixed

- Trade-replay gap check now rejects an oversized trade-ID gap before building
  the expected-ID set, so a large forwarded jump can no longer allocate memory or
  CPU ahead of the bounded page limit. Gaps within the bound behave exactly as
  before.
- Candle-fetch warnings for paper accounts are throttled per pair, shared across
  paper clients, and kept separate from price warnings. Repeated failures for a
  delisted pair (for example a paper position that can no longer be priced) log
  one warning per 15-minute window instead of one per fetch. Order placement is
  unchanged.

## [v3.63.42] - 2026-10-27

### Fixed

- Products Coinbase reports as delisted (confirmed by five consecutive "not
  found" repair cycles) are no longer polled and logged every cycle: they are set
  aside for six hours, a single warning is logged, and they are retried once the
  window ends. A product that answers again is restored immediately. The
  quarantine renews only on fresh "not found" evidence, so a deferred or failed
  retry never extends it. The six-hour window does mean a relisted product can
  take up to six hours to resume repair polling.
- Candle-history writes now use their own database connection pool instead of
  sharing the trading pool, so history traffic cannot starve trading writes of
  connections. No timeouts, concurrency limits or queries changed.

## [v3.63.41] - 2026-10-26

### Fixed

- Evaluation scheduler workers that exit unexpectedly are now restarted only
  after the previous task has finished cleanup, with exponential backoff and at
  most five restarts per minute; a worker that keeps failing is logged as
  critical and reported unhealthy instead of restarting in a tight loop. This
  detects real worker exits; it does not unstick a worker blocked in cleanup.
- Skip sorting the whole close-capture backlog when every account with pending
  closes has no remaining request headroom. Order and fairness are unchanged.
- Repair requests can use global request budget that would otherwise go unused
  while live-gap repairs are waiting, within the existing rolling cap, spacing
  and 429 cooldown; the Rust repair coordination mirrors the same rule with
  parity tests.

## [v3.63.40] - 2026-10-26

### Fixed

- Reduce trading-process restarts during busy warmup by renewing the trading
  leader lease independently of the event loop (from its own thread). Long calls
  that hold the Python interpreter lock can still delay renewal, and the process
  still fails closed, exiting if its leadership or loop-heartbeat safety window
  is lost. Whether this removes the restarts in production is not yet observed.

## [v3.63.39] - 2026-10-25

### Fixed

- Keep every scheduled interval job on UTC so host timezone and daylight saving
  transitions cannot delay weekly startup jobs.

### Changed

- Drain streaming candle rollup work in linear time as the queue grows.

- Pipeline stream route renewals in bounded batches while preserving an
  independent fencing check and failure result for each route.
- Plan Python incremental candle checkpoints from bounded trusted history
  snapshots, while keeping full validation on public saves and full-history
  healing for declined or forced writes. Rust now uses borrowed CandleStore
  history on its internal incremental path, with bounded suffix planning and
  logarithmic shape-5 anchor lookup; capacity-2/3 shape-3 digests exclude the
  evicted/new head correctly, while public saves retain strict validation.
- Group bounded durable candle-history writes across series in atomic
  transactions with deterministic lock ordering and retry retention.
- Verify the exact projected retained head and second candle before an
  incremental sparse checkpoint catch-up. Both Python and Rust now decline
  corrupted Redis prefixes into the existing full-history healing path.

## [v3.63.38] - 2026-10-25

### Fixed

- Align the zero baselines and zero tick marks on both currency axes in the
  PnL by pair chart.

## [v3.63.37] - 2026-10-24

### Security

- Redact WebSocket query credentials from Uvicorn protocol logs as well as
  access logs.

### Changed

- Keep sparse, ordered candle catch-up updates on the bounded incremental
  checkpoint path. Unverifiable or unordered windows still use the full-history
  repair path.

### Fixed

- Select sparse Shape-5 checkpoint candidates from elapsed timestamps, then
  enforce the append bound using retained candles after the attested tail.

## [v3.63.36] - 2026-10-24

### Security

- Redact credential-bearing query values from Uvicorn access logs and disable
  Nginx access logging for `/ws`, where WebSocket authentication uses a query
  token.

### Fixed

- Keep valid sparse-history same-start checkpoint amendments on the bounded
  incremental path instead of serializing and sending the full history.

## [v3.63.35] - 2026-10-24

### Changed

- Report `prior_none` checkpoint fallbacks by incremental shape so production
  telemetry can identify which fast-path precondition drives those Redis
  payloads.
- Flush durable candle history with at most two independent series writes at
  once, and rotate the series scan after deadline-limited cycles so slow early
  keys cannot starve later keys. Runtime requirement replacement waits for the
  active flush to finish before taking the candle mutation lock, so an
  in-flight trim cannot use stale lookback limits or stall trade processing.

## [v3.63.34] - 2026-10-24

### Changed

- Restore stored candle history with bounded database queries and streamed raw
  rows; persist buffered closes with bounded multi-row upserts to reduce
  restart and history-writer overhead.
- Let Lightsail deploy health checks wait up to seven minutes by default, with
  a configurable timeout, to accommodate measured trader startup time.

## [v3.63.33] - 2026-10-24

### Changed

- Reduce market-stream work for open positions by summing entry-order levels
  in the database while preserving account, direction, and cascade rules.
- Make the configured login background photo more visible while keeping the
  login form readable.

## [v3.63.32] - 2026-10-24

### Fixed

- Make the configured login background photo visible while keeping the login
  form readable.

## [rust-0.9.45] - 2026-10-24

### Fixed

- The Rust web backend now reads brand settings and login background images
  from the configured private S3 bucket, matching the Python backend while
  keeping the bucket private and serving images through the application.

## [v3.63.31] - 2026-10-24

### Changed

- Reduce repeated all-product candle close sweeps from 10 per second to 2.5,
  while keeping the configured close sweep under the existing two-second SLA.
- Use only the retained suffix needed by incremental checkpoint shapes when a
  restored candle window is partial, while preserving Redis validation and
  full-history healing when the available suffix cannot prove the write. Python
  and Rust use the same shape bounds.

## [v3.63.30] - 2026-10-24

### Changed

- Bound each warming series' history scan to its required lookback when
  calculating quote warmup progress, avoiding repeated scans of older retained
  candles without changing readiness decisions.

## [v3.63.29] - 2026-10-24

### Added

- Load shared brand settings and login images from the configured private S3
  bucket so the same brand is available on both production hosts.

### Changed

- Avoid encoding and allocating the full retained candle window on successful
  incremental checkpoint writes; encode only the token suffix and changed
  catch-up candles, while preserving full sends for forced heals and fallbacks.
  The same behavior is mirrored in Rust.

### Fixed

- Make `service.sh status` discover the active Python and Rust units and
  frontend routing across Fedora and Lightsail layouts.
- Make the warmup monitor read both Lightsail systemd/Redis and Fedora
  Distrobox telemetry so it can track either production host, and retry
  transient SSH timeouts instead of exiting.
- Paper Trading deposits and withdrawals now send currency and amount using
  the query parameters expected by the API, with validation and failure tests.
- Add a Lightsail web-only Python ship path, native Rust web activation with
  rollback and route-map verification, and a Fedora/Lightsail switch checklist.

## [v3.63.28] - 2026-10-23

### Added

- `zgctl up` / `zgctl down` start and stop the full stack (dry-run
  unless passed `--yes`; data services stop only with `--with-data`),
  `zgctl plan --json` emits a machine-readable plan for the upcoming
  `stack.sh` wrapper, and `zgctl status` now proves each unit with
  MainPID, deployed/checkout tags, and an honestly-labeled advisory
  health version. Rust units are skip-with-note; cloudflared/nginx are
  status-only. No production behavior changes (tooling only, host-side).
- New `deployment/stack.sh` presentation shim: `up` / `down` /
  `restart` / `status` / `watch` with TTY in-place rendering, `--yes`
  gating, and steady-state polling against exactly the units the plan
  restarts (data and rust units excluded where they stay put). No
  production behavior changes (tooling only, host-side).

### Fixed

- Chunked exits now name their end states: a sub-minimum dust remainder
  holds with a distinct "chunking complete" reason instead of the generic
  pause, and a book that never deepens holds with a "stalled" reason once
  no fill lands within the window. No fill, sizing, or close-lifecycle
  changes — observability only, mirrored in the Rust engine.

## [v3.63.27] - 2026-10-21

### Fixed

- Refreshed the strategy test fixtures behind several bot decisions
  (indicator periods, thin-book exits, stream recovery) and taught the
  Rust engine the same rules, so backtests and live trading agree on
  edge cases. No strategy behavior changes for valid configurations.
- Per-safety-order escalated rows now show the same strength names as
  the condition dropdown (Any, Mild+, ...) instead of raw numbers.

## [v3.63.25] - 2026-10-20

### Fixed

- The position price bar now labels its break-even point ("BE") where
  green starts, and shades the run-up to it yellow — hover it to see how
  much of that stretch is fee coverage.

## [v3.63.24] - 2026-10-20

### Fixed

- The position price bar is now honest about profit: green starts only
  once a gain truly clears trading fees (for shorts, once covering truly
  profits). The stretch before break-even stays neutral, with a hover
  note showing how much of it is fee coverage.

## [v3.63.23] - 2026-10-20

### Fixed

- The position price bar now marks the true take-profit price (after
  fees), and the run-up to break-even shades amber so it's clear when a
  gain is still just covering fees.

## [v3.63.22] - 2026-10-20

### Fixed

- PnL by pair chart could stay empty on mobile in landscape — it now
  always appears, even when the phone stalls animation frames.

## [v3.63.21] - 2026-10-18

### Security

- Updated the market-data connection library and the Ethereum library to
  their latest compatible releases, and removed three unused libraries.

## [v3.63.20] - 2026-10-18

### Security

- Updated the web app's libraries to their latest compatible releases. A
  security scan of everything the browser loads now reports no known
  vulnerabilities.

## [v3.63.19] - 2026-10-18

### Added

- New optional take-profit mode for thin order books: "Limit steps". When a
  take-profit sale is too big for the order book, the bot can place a few
  resting limit sell orders at and above your profit floor instead of selling
  in market chunks. The "Sale in progress" panel shows each step's price,
  amount and status. Off by default; turn it on per bot under the slippage
  guard settings. Paper accounts keep using market chunks.

### Changed

- Every way of closing a deal (stop-loss, failsafe, panic sell, sell-all,
  manual close) now first cancels any resting exit orders and records any
  fills, so a sale is never counted twice or missed.

## [v3.63.18] - 2026-10-18

### Security

- Updated the backend's software libraries to their latest releases. This
  replaces the login-token library, which had an unpatched vulnerability,
  with a maintained one. A security scan now reports no known
  vulnerabilities. Existing logins and passwords keep working.

### Changed

- The backend now runs on Python 3.13.
- Moved to Google's current Gemini library (the old one is no longer
  supported).

## [v3.63.17] - 2026-10-18

### Added

- New account setting: "Auto-sell positions in blacklisted coins" (off by
  default). When on, open positions in coins that are blacklisted, by you or
  by the coin review, are closed at market, for paper and real accounts.
  Coins you approve yourself are exempt, and delist-risk coins are never
  auto-sold.
- Deals holding a blacklisted coin now show a red halo on their card.

### Changed

- Bots can no longer be set to trade blacklisted coins.

### Fixed

- A leftover too small to sell (below the exchange's minimum order) now
  closes the deal instead of leaving it open forever.
- Force-closing a deal whose last crumb is dust now reports success instead
  of an error.

## [v3.63.16] - 2026-10-18

### Added

- Sale in progress: when a large position is sold in chunks because the
  market is too thin to sell it all at once, its card now shows a "Sale in
  progress" badge, a progress bar (how much has sold, the number of chunks,
  the average price) and an expandable table of each chunk.

### Fixed

- Bots release their database connection before scanning their pairs,
  which removes the last long-held connections behind the earlier
  "database busy" slowdowns.

## [v3.63.15] - 2026-10-18

### Fixed

- Bots no longer run the database out of connections under load. Each pair
  used to hold a database connection open while waiting on the exchange,
  which in busy moments aborted whole bot cycles; the account check now
  happens once per bot cycle and the connection is released before trading.

### Changed

- Disclosure for v3.63.14: that release also carried a change to how the
  live price stream fetches and publishes finished candles (fetching no
  longer waits on publishing, and slower timeframes now share the request
  budget evenly with one-minute candles). It was reviewed on the
  development line but not listed in that release's notes. It has been
  re-reviewed and is working normally.
- Release tooling now refuses to bring development-line changes into the
  production release line by accident.

### Fixed

- The Rust shadow stream's checkpoint fast path now stays incremental on candle series with gaps (minutes with no trades), which is most series. Previously any gap forced a full resend, so only about 17% of updates took the fast path.

## [v3.63.14] - 2026-10-17

### Fixed

- Fresh deposits no longer inflate buying power before funds are sorted.
  New positions pause while the account rebalances; exits and safety
  orders on open positions keep running.

## [v3.63.13] - 2026-10-17

### Fixed

- Large take-profit orders no longer get stuck when the order book is too
  thin to fill them at an acceptable price. The bot now sells what the
  book can take and keeps working the rest on later cycles.
- Quiet trading pairs warm up faster after a restart. Minutes with no
  trades are now counted for what they are instead of holding up the
  whole warmup, so status reporting settles sooner.
- Background indicator logging now runs on its own database lane, so a
  burst of telemetry can never delay trading-critical writes.

## [v3.63.12] - 2026-10-17

### Fixed

- Exit checks for a coin now get priority no matter which bot fetches its
  prices. Bots share price data, so a bot holding a coin could still end up
  waiting behind another bot's ordinary request for the same coin.
- Recording a failed new deal now has a last-resort retry on a fresh
  database connection, so a briefly exhausted connection pool can't leave a
  never-filled deal stuck open.

### Changed

- Background maintenance writes (history rebuilds, backfills) get their own
  small database connection pool, so they can never crowd out trading.
- Old frontend and Rust release builds are now cleaned up automatically
  after each deploy (the newest five plus the live and rollback builds are
  kept), so releases no longer pile up on disk.
- The production database watchdog (restarts a stopped database or cache
  within two minutes) is now part of the tracked release.

## [v3.63.11] - 2026-10-17

### Fixed

- Bots no longer crawl for 20-40 minutes after a restart. Checks on pairs
  where a bot holds an open position (take-profit, stop-loss, safety
  orders) now get first call on the exchange's public request budget,
  ahead of the background history download that runs after every
  restart. They still respect the exchange's pacing and rate-limit
  cooldowns, and the history download keeps a guaranteed share.

## [v3.63.10] - 2026-10-17

### Added

- Entry-gate telemetry phase 1: the confluence and trend-alignment knobs
  are now evaluated live instead of sitting inert in presets. Confluence
  scores passing base-order condition groups (AI confidence on AI paths);
  trend alignment reads the bot's trend timeframe, flat passing as no
  trend to fight. Would-block decisions log loudly while entries proceed,
  sizing the phase-2 enforcement flip. The third inert knob found along
  the way (ai-min-confluence-score) folds into the same threshold.
- P0 unit fix inside the new volume gate: the exchange reports 24h volume
  in base units but thresholds are quote currency, so majors (BTC at
  ~1700 base vs ~139M quote) were blocked while dust passed. Stats now
  carry quote_volume_24h (exchange estimate, else base x price) and every
  comparison uses it.

## [v3.63.9] - 2026-10-17

### Fixed

- Bot conditions are now enforced instead of displayed. The minimum-daily-volume
  gate ran only in the dead batch-analysis path, so sub-threshold pairs like
  KAVA-USDC could still open; it now runs in the entry preflight every path
  passes through, plus the bull-flag scanner, and fails closed when stats are
  unavailable. A new conditions-contract test fails the build if any
  registered gate loses its enforcement site or a new gate-looking key is
  read in the funnel untriaged. Two preset-only knobs (min-confluence-score,
  require-trend-alignment) have no enforcement anywhere and are tracked as
  strict-xfail until wired or removed.

## [v3.63.8] - 2026-10-17

### Fixed

- Position charts now render a continuous series on thin pairs. The candles
  endpoint fills buckets with no trades by carrying the previous close
  forward (flat, zero volume) instead of leaving holes — including inside
  3-minute aggregation, where a missing base minute used to drop the whole
  bar.

## [v3.63.7] - 2026-10-17

### Fixed

- Indicator calculators now reject zero, negative, or non-integer periods
  with a clear error instead of silently computing garbage through Python
  slicing — bad periods in a bot config fail loud on that pair instead of
  producing meaningless signals.

## [v3.63.6] - 2026-10-17

### Fixed

- The soft-block drag handle now sits on the shaded (flagged) bars instead
  of the N/k line when dust ties sort a flagged bar left of the boundary —
  shade and handle agree again on $0.00-rounded charts.

## [v3.63.5] - 2026-10-17

### Fixed

- One bad pair can no longer starve a whole bot's cycle. If batch AI
  analysis or pair resolution fails, the bot falls back to evaluating
  every pair individually (technical-only) instead of erroring everything —
  so take-profit and safety checks on open positions keep running.

## [v3.63.4] - 2026-10-17

### Fixed

- Restarts no longer lose warmed candle history when two restore sources
  overlap. The checkpoint restore used to discard a whole series if a
  persisted row differed from what was already restored, stalling warmup.
  Overlapping rows are now skipped in favor of the verified data, newer
  candles still append, and every recovered series counts toward warmup.

## [v3.63.3] - 2026-10-17

### Fixed

- Delisted pairs are no longer re-polled every cycle. Once Coinbase says a
  product does not exist, its candle and price lookups stop for a day, which
  frees up trader time and API budget. Open positions on those pairs are never
  closed or dropped: they are kept and flagged in the log, and held pairs
  re-check the exchange every 15 minutes so a relisting or a mistaken mark
  recovers quickly and sell checks are never starved.

## [v3.63.2] - 2026-10-17

### Fixed

- Pair evaluations no longer pile up behind a single slow market-data call.
  Up to 4 price/candle fetches now run at once, each pair gets a 25-second
  fetch budget (then it holds its previous values instead of timing out the
  whole task), and repeated spread lookups share a short cache — so bot
  cycles finish on time and take-profit checks run when they should.

## [v3.63.1] - 2026-10-17

### Fixed

- The trader no longer stalls when its stream evaluation queue fills up.
  A full queue used to make it rebuild and discard the same large batch of
  candle closes every second, using about half the trader's CPU and starving
  pair evaluations — so take-profit, DCA and entry checks timed out and
  sales stopped. It now waits until there is room, sizes batches to the space
  available, and logs the condition once a minute instead of every second.

## [v3.63.0] - 2026-10-17

### Added

- Bots can now use ATR and a new churn detector (efficiency ratio,
  0 = sideways, 1 = trending) in entry and safety-order conditions.

## [v3.62.31] - 2026-10-17

### Added

- App header shows the running frontend build next to the backend
  version, so a stale tab is recognizable without opening About.

## [v3.62.30] - 2026-10-17

### Fixed

- Soft-block N field is disabled with an explanatory hint while the
  toggle is off, so it no longer looks settable-but-broken.

## [v3.62.29] - 2026-10-17

### Fixed

- Soft-block drag marker tracks the chart's measured plot area (it
  previously fell back to full-width positioning that included the axes).

## [v3.62.28] - 2026-10-16

### Fixed

- Soft-block pairs and the house market-index view load again: the Rust
  backend now serves the pairs branch of the realized-PnL endpoint instead
  of silently returning the summary shape.

## [v3.62.27] - 2026-10-16

### Added

- About modal shows the running frontend build (tag, commit, date), so a
  stale cached tab is recognizable at a glance.

## [v3.62.26] - 2026-10-16

### Fixed

- Corrected the v3.62.24 entry: the house market-index view is on the Bots
  page (PnL chart, By-pair tab), not the Positions page.

## [v3.62.25] - 2026-10-16

### Fixed

- Split the oversized bot budget form into four section files with no
  behavior change, keeping the codebase under its file-size budget.

## [v3.62.24] - 2026-10-16

### Added

- House market-index view on the Bots page (PnL chart, By-pair tab): an equal-weighted
  composite of your pairs' 30-day realized PnL with a sparkline, a green/total
  breadth readout, and the blocked-vs-unblocked cohort spread. Presentational
  only — it never gates trading and adds no new data fetching.

## [v3.62.23] - 2026-10-16

### Added

- Soft-block v1.1: bots whose pairs are all soft-blocked sit out of the Bot
  Budget Rebalancer with zero weight, and their share flows pro-rata to the
  rest — no capital idles on pairs the gate won't open. Turning soft-block
  off restores prior sizes exactly.

### Fixed

- Positions Stats page loads again (a soft-block change broke how the page
  asks for realized PnL, crashing it with a 500).
- Soft-block settings now stay saved: a failed save keeps your values
  visible, tells you, and retries instead of silently reverting to off.
- Soft-block handle keeps tracking the chart's real plot edge as the chart
  lays out, including right after it first appears.
- Trader database sessions now close each unit of work before slow
  network/AI waits instead of holding one transaction across them, ending
  the idle-in-transaction connection leak that starved the write pool.

## [v3.62.22] - 2026-10-16

### Fixed

- Soft-block drag handle now sits on the chart's real plot edge instead of
  drifting off-chart (it ignored the axis widths).

## [v3.62.21] - 2026-10-16

### Added

- Soft-block losers (per account, off by default): cap new deals on your N
  worst 30-day pairs, with subtle shading on the PnL-by-pair chart and in
  the bot coin picker, plus a drag handle to resize the blocked set.

### Fixed

- Restored full database write-pool burst headroom after v3.62.20's pool
  accounting starved the trader under load.

## [v3.62.20] - 2026-10-16

### Fixed

- Database connection budgeting now covers the balance-lookup path too, keeping total
  connections inside the pool budget on larger setups.

## [v3.62.19] - 2026-10-16

### Fixed

- Bots cycle faster: trader concurrency now scales with the database pool instead of a fixed
  narrow limit, so full rounds finish inside the freshness budget on larger setups.

## [v3.62.18] - 2026-10-16

### Fixed

- Bots stuck on a broken exchange or account state no longer retry every few seconds; they back off
  and recover cleanly once the underlying issue clears.

## [v3.62.17] - 2026-10-14

### Added

- Safety orders can now use their own entry conditions per order: later orders either escalate the bot's shared
  conditions to longer timeframes or use a fully custom set, with a live preview in the editor. Bots without
  per-order settings behave exactly as before.
- New grace-budget cap: optionally limit how far bonus (grace) safety orders may over-allocate, as a percent of
  the deal's configured budget, per bot or per market. Left unset, behavior is unchanged.

### Fixed

- Bot configs that request a fixed BTC order size (`base_order_type` = "fixed_btc") are now rejected with a clear
  validation error at save time when the amount is missing, blank, not a number, or not positive. Previously such a
  value could be saved and only blew up later inside the trading loop. The order-sizing math also refuses a
  non-numeric amount (e.g. the legacy `base_order_btc` / `safety_order_btc` keys) with a clear error instead of
  passing it through — the affected pair is skipped for that cycle and the bot keeps running.

## [v3.62.16] - 2026-10-13

### Fixed

- Bots that split the budget across deals (the setting the live bots use) can open a second deal on the same pair
  again. The first deal's deployment — including any bonus (grace) safety orders it over-allocated — was being
  subtracted from the next deal's separate share, which pushed its available amount negative (a bot showed
  -14.94 USD) and blocked the deal. A new deal in that mode now keeps its whole own share, and the bot's overall
  budget (its percentage of the account's market value) still caps every deal.
- Bots that use the whole budget as one shared pool are deliberately unchanged: a second deal on the same pair still
  draws from whatever the first one left, so simultaneous deals can never add up to more than the pool. When a deal
  is blocked because the pool is used up, the available amount is now reported as 0 instead of a negative number,
  and the log says the pool was exhausted by same-pair deals (including grace safety-order over-allocation).
- Safety orders on an existing deal are sized exactly as before (only that deal's own deployment is subtracted),
  and budget-blocker messages in the logs now name the pair's real quote currency (e.g. USD) instead of always
  saying BTC.

## [v3.62.15] - 2026-10-13

### Fixed

- Fixed high CPU use when closing trades: the app no longer re-runs expensive market analysis on a
  closed position, so closing a trade stays fast and no longer slows down the rest of the app.

## [v3.62.14] - 2026-10-12

### Fixed

- News read-aloud with the Microsoft voices works again: Microsoft retired the server address the voice library used
  (it answered "403" in most regions), so articles were falling back to the local voice. The app now uses Microsoft's
  new address. The local voice remains the automatic fallback.

## [v3.62.13] - 2026-10-12

### Security

- Performance report emails, the in-app report view and AI summaries no longer render user-supplied names (goals,
  expenses, categories, schedule, account, display name) or AI-written text as raw HTML, and report links are
  restricted to http(s), so crafted text can't inject markup or scripts.

## [v3.62.12] - 2026-10-12

### Security

- Emails no longer render user-supplied names (display name, inviter, account name), codes, or links as raw HTML,
  so a crafted name can't inject markup or scripts into verification, password-reset, login-code and invitation
  emails. Links must be http(s), and line breaks are stripped from subjects.

## [v3.62.11] - 2026-10-12

### Fixed

- News read-aloud with the local fallback voice now stops promptly when the reader disconnects mid-article,
  instead of synthesizing the rest of the audio for nobody. Disconnections during Microsoft-voice synthesis
  already behaved this way.

## [v3.62.10] - 2026-10-12

### Fixed

- News read-aloud no longer fails when Microsoft blocks its speech service (every request returned "TTS service
  busy"). A local voice engine now takes over automatically, with the same word-by-word highlighting, and the
  app returns to the Microsoft voices on its own once they work again.

## [v3.62.9] - 2026-10-12

### Fixed

- Test-suite hygiene: declared the tz-skew tree-walking test in the selector registry and recalibrated a stale
  selector blast budget. No production behavior change — this release keeps the zero-failures gate green.

## [v3.62.8] - 2026-10-12

### Fixed

- Time-zone skew on the production host: the bot treated "now" as 7-8 hours in the future when deciding whether a
  candle had closed, so entries and indicators could run on a still-forming candle. Candle windows for the bull-flag
  scanner, stable-pair and BTC RSI lookups, the auto-buy stale-order cleanup, and the Fear & Greed timestamp now all use
  true UTC time. A guard test prevents the mistake from coming back.

## [v3.62.7] - 2026-10-12

### Added

- Native-candle canonical support behind the STREAM_NATIVE_CANONICAL flag (default OFF — behavior unchanged
  unless enabled): exchange-native slow candles win over 1-minute rollups and are fetched at close when the flag is on.

## [v3.62.6] - 2026-10-12

### Fixed

- Scannable scans now skip listed-but-dead products after 3 consecutive REST failures (400/empty) with a 24h cooldown
  and re-probe, so dead pairs (e.g. COMP-BTC, XTZ-BTC) stop burning full fetch timeouts every cycle; pairs with open
  positions are always still scanned.

## [v3.62.5] - 2026-10-12

### Fixed

- Bots that never completed a cycle now correctly report stale after 3 consecutive task timeouts instead of reading
  healthy forever (staleness visibility follow-up).

## [v3.62.4] - 2026-10-12

### Fixed

- New buys now respect a sellable-minimum floor, so the bot no longer opens dust-size positions it cannot later sell
  (for example the undersized AERO-USDC buy on bot 42); underfloor signals are skipped with a clear reason.
- Trader hot-retries now back off while the exchange is still failing, and scan results go fail-closed when scannable
  data is missing, cutting down on stale-cycle passes that left bot data out of date.

### Changed

- The market-stream repair introspection was split into a separate pipeline module; behavior is unchanged.

## [v3.62.3] - 2026-10-09

### Fixed

- The rebalancer panel now shows the live dynamic-max status saved by the latest trader pass instead of stale cold defaults,
  and calm passes with no budget moves still save their status.
- The update banner no longer reports an update when only frontend files changed; it now checks whether backend code differs.

## [v3.62.2] - 2026-10-09

### Added

- The Bot Budget Rebalancer now shows the dynamic-max preview per currency group: effective max versus ceiling, stress level, and whether it is holding, tightening, or loosening. A floor setting and an enable switch (with an explicit confirmation, since enforcement moves real money sizing) are in the same panel.

## [v3.62.1] - 2026-10-09

### Fixed

- Fixed the new rebalancer-preview migration, which used a database call the production database driver does not support and blocked the v3.62.0 deploy. The migration now issues statements through a cursor like the other migrations, with a regression test that reproduces the production failure exactly.

## [v3.62.0] - 2026-10-09

### Added

- The Bot Budget Rebalancer can now tighten its max total allocation automatically when deals run deep into their safety orders, and loosen back up after recovery once there is idle cash on hand. It ships in preview mode: it computes and shows the effective max without enforcing it, so you can watch it match your manual calls before switching enforcement on.

## [v3.61.4] - 2026-10-08

### Fixed

- The trader no longer burns most of its CPU rebuilding candle-history snapshots that are immediately thrown away: when a snapshot is already known to be blocked (for example while histories are still warming up), the heavy per-candle validation is skipped while the blocked reasons stay exactly the same. This relieves the event-loop pressure that was delaying bot updates and triggering timeout warnings.

## [v3.61.3] - 2026-10-07

### Fixed

- The dashboard's Compounded row now honors the rate-basis selector like the Projected row does: both use net deposits (or current value, whichever is selected) for their percentages, so compounded figures are never smaller than straight multiplication over the same period.

## [v3.61.2] - 2026-10-05

### Fixed

- The trader no longer gets steadily slower over hours: saving candle checkpoints now reuses work already done instead of re-encoding each coin's whole history on every new candle.

## [v3.61.1] - 2026-10-05

### Fixed

- The trader uses noticeably less CPU: expiring stale market-data buckets no longer rescans everything on every price update, which helps keep bot cycles on schedule.

## [v3.61.0] - 2026-10-04

### Fixed

- Paper-trading balances are now updated safely when several things happen at once (several pairs, a deposit, or a withdrawal at the same moment). Previously a deposit could be overwritten by a concurrent trade or the process could stall; the whole write now runs inside one real database lock, so parallel workers no longer race each other.
- Bots stopped opening new deals less often than intended: a deal that was admitted but then blocked, or that failed with an error part-way through, was still counted against the bot's maximum concurrent deals. Over time this ratcheted the limit down until the bot stopped trading.
- Modals (limit sell, add funds, panic sell, slippage warning, notes, reset trade history, add account) now fit on phones in both portrait and landscape instead of being cut off or overflowing the screen.
- The confirm dialog is announced correctly by screen readers and can be operated by keyboard.
- Positions show net unrealized P/L, matching the figure the backend uses.

### Changed

- The paper-trading balance, deposit, withdraw and reset routes now run on the Python service in production, so the locking fix above is the code that actually executes. Pinned in the route parity ledger.

### Security

- Per-user balance caches no longer collide across accounts, so one account's figures can never appear on another's.

## [v3.60.1] - 2026-10-04

### Fixed

- Deposits made from your linked bank through the Coinbase app (bank-funded purchases) and direct deposits are now recorded, so net deposits and the Dashboard's projected rate are correct. Internal USD/USDC conversions are not counted.
- The transfer sync now reads your full transaction history instead of stopping after 1,000 entries, and reports failures instead of silently skipping data.

## [v3.60.0] - 2026-10-04

### Security

- Demo (view-only) accounts can no longer change bot allocation, settings, transfers, strategy templates, notifications, sessions, news sources, voice preferences and similar controls. The matching buttons are disabled for users without permission.
- Admins: custom roles need the new `preferences:write` permission to use shared-login settings (Telegram, sessions, display name, alert rules, blacklist overrides, backtests, news sources, voice preferences). It is granted to traders, paper traders, admins and super admins by default. Run migration `add_preferences_write_permission` when deploying.

### Added

- Coins with a high collapse-risk score (5 or more) no longer get new deals (existing deals are unaffected), and the coin list shows a badge for them.

### Fixed

- Price bar: ATR now loads more safely, and the take-profit price agrees with older bot configs.

## [v3.59.8] - 2026-10-04

### Fixed

- The daily compounded value (and its percentage) in the Projected PnL table shows again; it was a blank dash.
- Projected PnL percentages no longer disappear when the chart period starts with an empty (zero-value) account snapshot: the rate basis is the account value at the first real snapshot of the chart period plus net deposits since then. When the basis cannot be computed, the tooltip now shows the basis tested (start value + net transfers).

## [v3.59.7] - 2026-10-04

### Fixed

- Bots no longer miss take-profit exits when the trader gets busy: crossing conditions (e.g. "BB% crossing below 90") are now judged from the price candles, so a cross that happened between two checks still triggers the sell.
- Deals you already hold are checked first on every bot cycle, so a slow scan for new coins can no longer delay their exits or safety orders.

### Added

- The trader now reports event-loop lag and how long each bot's cycle takes in its health check, and warns when it starts falling behind.

## [v3.59.6] - 2026-10-04

### Changed

- Dashboard Portfolio Totals: the Compounded row now always compounds on current account value (the capital at work), no matter which rate option is selected. The rate selector only changes the % shown on the Projected PnL row.
- The "Net deposits (chart period)" option now follows the Account Value Over Time chart's selected range: account value at the start of that period plus net deposits and withdrawals within it. When it is not positive, the dash shows a tooltip explaining that the recorded net deposits should be checked in Transfers.

## [v3.59.5] - 2026-10-03

### Added

- "Reset to defaults" button in price-bar effects settings: resets all effect settings to their defaults while keeping the enabled flag as it is.

### Changed

- New default price-bar effect settings when first turned on: hotter fire (heat 100, flame height 7, tip heat 100), full fire at 3x ATR above the take-profit price (was 2x multiple of target). Existing saved settings are unchanged.

## [v3.59.4] - 2026-10-03

### Changed

- Price-bar effect settings are now grouped into General, Fire and Ice sections, and only the slider for the selected scale (percent/ATR, target/ATR) is shown.

## [v3.59.3] - 2026-10-03

### Added

- New "Full fire at" price-bar setting: choose where flames reach full strength, as a multiple of the take-profit target (default 2x) or as a number of ATRs above the target.

### Fixed

- Price bar glow now shows on every deal that's in the bag, even if the take-profit primed-glow toggle is off, and flames start as soon as take-profit is in the bag and grow to full strength at twice the target (adjustable with the new "Full fire at" setting).

## [v3.59.2] - 2026-10-03

### Fixed

- Price bar glow and flames are back for deals well into profit: once take-profit is in the bag (after fees), the effects scale with your profit as before, instead of barely flickering.

## [v3.59.1] - 2026-10-03

### Added

- Dashboard projected PnL now has a rate-basis toggle: project from your net deposits (default) or from your current account value.
- Price bar ice depth can be set with an adjustable "Full freeze at" loss (default 20%), or in ATR-multiple mode.

### Changed

- Price bar ice is now measured as the % loss below your current cost basis instead of relative to safety order levels.
- The price bar glow/flame only appears once take-profit is truly in the bag, using the backend's price including fees.
- Snow motes on the price bar now sway gently.
- The PnL-by-pair chart uses a log scale so small pairs stay readable.

### Fixed

- Account totals no longer show another account's value for a moment after switching accounts.
- Overall stats update right after a position closes instead of waiting for the next refresh.

## [v3.59.0] - 2026-10-03

### Added

- Groundwork for moving the market stream to its own (Rust) service: the trader can now run in an "external stream" mode where it reads candles from that service instead of streaming them itself, and refuses to evaluate on stale data if the feed stops. It is switched off by default; nothing changes until it is turned on for a paper-only trial.

### Fixed

- Bots on thinly traded coins no longer sit blocked for minutes after a quiet stretch: the candle checker now fills the empty minutes those coins need before re-confirming minutes that already have trades, instead of queueing them behind hundreds of busy coins.
- A newly listed coin that simply has no older history no longer keeps the stream warmup from ever finishing.

## [v3.58.10] - 2026-10-03

### Security

- Your Telegram bot token and command-webhook secret are no longer sent back to the browser in plain text when you open Telegram settings. Both are now reported as "is one saved?" plus the last four characters, the same way saved AI credentials were already shown. Anyone who could read that page could previously copy a token that controls your bot and the secret that authorises commands to your trading bots.

### Fixed

- Buying and selling convenience orders (buy/sell with USD, buy/sell ETH against BTC) now have one shared implementation instead of three identical copies pasted across the ByBit, MT5 and prop-guard clients. Identical copies drift apart silently, and these place real orders. Prop-guard still checks every one of these orders before sending.
- The donations table is created correctly on SQLite databases: `SERIAL PRIMARY KEY` was accepted there but never auto-incremented, so every donation was stored with a null id while the migration reported success.
- The buy pre-checks (exchange minimum order size, and the balance re-check made immediately before ordering) are now genuinely exercised by the test suite. Every test that reached them replaced them with a stand-in, so roughly 45 lines guarding real money never ran once and could have rotted unnoticed.

### Changed

- Documentation no longer advises the one restart command that would take the whole site down. `CLAUDE.md` told agents to restart via `zenithgrid-local` in one place and to never run that exact command in another; following the first kills the database, cache and live trading, because the newer per-service units are configured to shut it down.

## [v3.58.9] - 2026-10-03

### Added

- The stream warmup report now names the series still holding warmup open (up to 40, biggest shortfall first, with their state and candles held/needed), so a warmup that never finishes can be diagnosed instead of guessed at.

## [v3.58.8] - 2026-10-03

### Fixed

- Price-bar ice depth is now measured against the bot's last configured safety order (grace levels excluded) and no longer changes when you switch the SO display filter at the top of Positions. A deal sitting near its last safety order looks deeply frozen whatever its % loss, which is why two deals on the same coin can show different cold.

## [v3.58.7] - 2026-10-03

### Fixed

- Sell and fill sizes are no longer short by one whole step because of a computer rounding quirk (0.086 + 0.235 is stored as 0.32099999…, which used to be cut down to 0.320). That quirk is what left deals holding a single unsellable crumb, such as 0.001 NMR, after their take-profit sale.

## [v3.58.6] - 2026-10-02

### Fixed

- A deal whose take-profit sale leaves only a crumb smaller than the exchange's smallest sellable unit (for example 0.001 NMR after selling 0.32 at a 0.01 step) now closes instead of sitting open as a "dust" deal forever. The crumb stays in the wallet, and the whole deal's cost and proceeds are booked as one close.
- Delisted pairs are now actually parked: a delisted pair's candle request failed quietly as an empty result, which the repair loop read as "alive but quiet" and so cleared its dead-pair count every round. The failure now surfaces as a real error, so after a few rounds the pair leaves warmup instead of holding it open forever.

## [v3.58.5] - 2026-10-02

### Changed

- Price-bar fire now varies per deal too: flame-tongue spacing, how tall the flames run, where the hot spots sit along the bar, and how many embers fly are all nudged per deal (within tight bounds), so profit bars no longer look alike.

## [v3.58.4] - 2026-10-02

### Changed

- Price-bar effects now vary from deal to deal: each deal gets its own stable look (frost height, icicle spacing and length, where the cold concentrates, shimmer and flame rhythm), so two deals at the same depth no longer look like clones.

### Fixed

- Cracks on a fully frozen bar are now thin bright hairlines instead of a dark checkerboard that read as stray black pixels.

## [v3.58.3] - 2026-10-02

### Fixed

- Delisted pairs whose candle requests come back as a 400 "valid product_id is required" now reach the dead-product detector (the explanation sits in the response body, and the failure was being swallowed before the detector could see it), so they are parked after a few repair rounds and no longer hold stream warmup open forever. Other 400 errors still never park a pair.
- The market-metrics snapshot pruning no longer skips its first run for the first hour after a host reboot.

## [v3.58.2] - 2026-10-02

### Fixed

- Price-bar flames now start warm and climb exactly as in the approved design, and the Heat setting is finally connected: the default of 70 matches the approved look, higher burns hotter and lower burns cooler.

## [v3.58.1] - 2026-10-02

### Fixed

- Price-bar ice now deepens against the safety orders actually drawn on the bar (the last drawn one sits at about 85% depth) instead of the whole hidden ladder, so a loss close to your last visible safety order shows frost, icicles and snow instead of only a flat blue bar.

## [v3.58.0] - 2026-10-02

### Added

- Optional "Advanced price-bar effects" (Settings, off by default). When on, a deal's price bar burns with pixel flames as likely profit climbs past the bot's minimum profit target, with the existing green glow still pulsing underneath. Losing deals cool from red into ice that deepens as the price sinks toward the safety-order ladder, growing frost, icicles, drips, snow and cracks toward the cold end. Heat, flame height, tip heat, speed, pixel size, icicle length and the drip, snow and crack toggles are adjustable once the effects are enabled. The animation runs from one shared loop, pauses when the tab or card is off-screen, and shows a still frame if your system prefers reduced motion. With the toggle off the bars look exactly as before.

## [v3.57.37] - 2026-10-02

### Fixed

- Delisted pairs are now recognized when Coinbase answers their candle requests with a 400 "valid product_id is required" instead of a 404, so they are parked after a few repair rounds and no longer hold stream warmup open forever (other 400 errors still never park a pair).

## [v3.57.36] - 2026-10-02

### Fixed

- Batched closes now use the fast checkpoint path: when several candles land between flushes, the checkpoint appends the whole run with one tiny check instead of resending the full history, and the proof covers a short trailing slice of the window so it works at full capacity too. Health snapshots now break down why any flush took the slow path, per reason, so a future miss points straight at its cause.

## [v3.57.35] - 2026-10-02

### Added

- Candle checkpointing is much cheaper: steady closes now prove the stored window with a tiny check instead of resending the whole history every time (a few hundred microseconds per series instead of milliseconds, far less data sent to Redis), with automatic full re-sends if anything ever disagrees, if the process restarts, or on a regular schedule. Dead-product detection gained a second signal: the high-rate price path now feeds the same shared counter as the repair loop (at most one strike per pair per 5-minute window), so delisted pairs park within about half an hour of a restart instead of waiting on repair cycles alone.

## [v3.57.34] - 2026-10-02

### Fixed

- Delisted pairs no longer scream on every tick: a dead product (5 straight repair rounds of "no such pair" errors, confirmed one strike per round so a busy coin can't fast-track itself) is parked automatically and stops spamming the log, and repeat price-fetch warnings are throttled to one per pair every 15 minutes. Also drops a leftover database index from the exchange-scoping migration (already applied in production; only fresh databases notice).

## [v3.57.33] - 2026-10-02

### Fixed

- Candle history is now stored per exchange, so a second venue's closes can never collide with or trim away Coinbase rows (one-time database migration, seconds even on million-row tables, applied during deploy). The writer also skips waiting on disk sync for each save — this data rebuilds from repair anyway — so big boundary batches clear much faster, and the "time since last save" gauge now tracks real saving progress instead of crying wolf during bursts (with a separate all-drained signal plus a count of burst overruns). Restart recovery only trusts clean, in-window data: corrupt, future, or ancient rows are skipped and counted, oversized gaps are left for repair instead of stalling startup, and brand-new safety switch CANDLE_HISTORY_RESUME=OFF (plus a restart) starts cold with no history reads at all. Dropped pairs no longer write or trim anything; an hourly sweep clears their old rows within fixed per-run limits.

## [v3.57.32] - 2026-10-01

### Added

- Logs are now tunable without code changes: LOG_LEVEL and LOG_FORMAT env knobs (leave both unset and logging behaves exactly as before; laptop `./bot.sh start` turns on INFO). Every response carries an X-Request-ID (kept only if it looks safe, otherwise generated) that also tags its log lines for tracing, and JSON log mode emits one object per line.

## [v3.57.31] - 2026-10-01

### Fixed

- The background candle-history queue itself could briefly stall trade finalization when completely full during a database outage (finding the oldest queued item scanned the whole queue — about 10 seconds on a big boundary batch). Overflow now drops the oldest item instantly with no scan, so the close path stays instant no matter how full the queue gets.

## [v3.57.30] - 2026-10-01

### Fixed

- Candle-history saving no longer runs inside trade finalization: closing prices are queued in memory (newest update wins per candle, 20,000 cap with oldest-first overflow counting) and a single background task saves them about every 30 seconds, so a slow database can't stall finalizing trades or warming-up price feeds anymore — that stall is what had frozen trading. If saving falls behind you'll see queue depth, overflow count, and time-since-last-save in stream health; failed batches stay queued for the next round instead of being lost. New safety switch: setting CANDLE_HISTORY_WRITES=OFF in .env (plus a restart) turns the writer off entirely while already-saved history stays readable.

## [v3.57.29] - 2026-10-01

### Fixed

- Candle-history writes now commit one series at a time: a big boundary batch (hundreds of series, ~6 seconds on a million-row table) no longer risks one 2-second timeout wiping out the whole batch — a stuck series costs only its own chunk, earlier chunks stay saved, and the rest refill from repair. Small live batches also slip through between chunks instead of waiting out a whole boundary. Write durations (last/longest chunk, last call, chunks saved) now show in stream health.

## [v3.57.28] - 2026-10-01

### Fixed

- Fixed the streaming candle-history writer deadlocking the database: two writers trimming the same series could lock rows in opposite order (~80 deadlocks in 12 hours, stalling finalization and repair). Trims are now a single oldest-first range delete, writes run one at a time in start order, and the close path stays bounded: if the database stalls, one write waits at most ~2 seconds while the rest skip immediately (counted in stream health), and gaps refill from repair. A dead database is logged, never fatal.

## [v3.57.27] - 2026-10-01

### Changed

- Deal cards: removed the duplicate Filled % label (the Budget Used line already shows it); '+4 more' now reads '+4 more SOs'; the 'Status' column is now 'Safety Orders' with Completed / Open / Max and hover explanations.

## [v3.57.26] - 2026-10-01

### Fixed

- Wound-down Coinbase books (limit-only, cancel-only, post-only, or
  disabled trading) no longer flood deal history with a failed row every
  bot cycle. The bot now holds the buy before any deal row is created
  (limit-order bots are unaffected — limit orders still fill on those
  books), and a rejection parks the pair for 6 hours so retries back off
  even if the product catalog is stale. Failed rows now keep the real
  exchange reason (e.g. "Orderbook is in limit only mode") instead of a
  bare "400 Bad Request".
- Stablecoin buys (USDC, USDT, EURC, DAI, PYUSD) no longer go out with an
  8-decimal fallback size that Coinbase rejects. Unknown stable pairs fall
  back to 2 decimals like USD, and a buy is refused up front when the
  product's precision cannot be fetched, instead of failing at the
  exchange.

## [v3.57.25] - 2026-10-01

### Changed

- The take-profit "primed" glow on deal cards now means what it
  says: for bots that sell on exit conditions once profit clears the
  minimum, the glow only appears when those conditions are actually
  met AND the price is within a modest move of the net-of-fees
  target. Before, price proximity alone lit it, even when the bot
  was still waiting for its indicators. Bots that sell at a fixed
  or trailing target are unchanged (price is their only criterion).

### Fixed

- The "exit conditions met, waiting for profit" state now clears
  when the indicator moves back off the exit side instead of staying
  flagged for the life of the deal. Selling behavior is unchanged: a
  fresh crossing still triggers on its own.

## [v3.57.24] - 2026-10-01

### Fixed

- Dynamic Deal Ceiling: if saving a new ceiling fails, the previous
  ceiling and its 24-hour cooldown timer are kept instead of being
  silently lost, so a restart can no longer skip the wait.
- Admin: assigning the same role or permission twice in one request
  was wrongly rejected or crashed; duplicates are now ignored.

### Changed

- Connecting a live Coinbase key now gives up cleanly after 15
  seconds if Coinbase does not answer the permissions check (the key
  is rejected, never accepted unchecked).
- Internal cleanup with no behavior change: one shared formula and
  one helper for the dynamic ceiling, one shared credential-decrypt
  helper, one shared ID-validation helper for admin roles, and the
  disabled auto dust-close code was removed so it cannot be switched
  back on by accident.

## [v3.57.23] - 2026-10-01

### Added

- New optional Dynamic Deal Ceiling on each bot. When switched on,
  the deal cap slowly settles toward the number of deals the bot
  actually runs (plus a little headroom for growth) so idle deal
  slots stop soaking up budget, and snaps back up the moment demand
  returns. Off by default; needs a week of history before it kicks
  in. The toggle lives next to the soft-ceiling setting.

## [v3.57.22] - 2026-10-01

### Fixed

- Automatic dust closing is switched off. It mistook full ~$1
  deals dipped just under the $1 order minimum for dust and closed
  them at small losses. Any amount covered by base or DCA buy orders
  is a real position and is never closed on its own again. The deals
  it closed wrongly were reopened with their history restored, and
  the dust note on cards no longer promises an auto-close.

## [v3.57.21] - 2026-10-01

### Fixed

- A deal left with a crumb too small to sell (like the 0.1 SXT stub
  from two partial take-profits) no longer sits in Positions forever.
  It is closed automatically, and its history now shows the leftover
  as a "Dust Close" line so bought, sold, and dust add up.
- A deal closed in several steps now books the profit from every
  step, not just the last one. Partial take-profit gains used to
  vanish when the final crumb closed, leaving histories showing
  pennies on dollars of real gains.
- A deal with its closing sell already sent now shows a pulsing
  "Closing" strip instead of the normal price bar, and its
  Cancel/Close buttons are switched off until the close finishes.
  Tiny leftover values show the real amount (for example $0.0012)
  with a dust note instead of a confusing 0.00.

## [v3.57.20] - 2026-10-01

### Fixed

- The RSI panel now shows its 30-70 band, and one broken indicator can
  no longer blank the other panels on a chart.
- The take-profit glow switch moved to Settings (one switch for all
  cards). Tapping it no longer opens or closes the card by accident.

## [v3.57.19] - 2026-10-01

### Fixed

- Deal charts again draw RSI, MACD, and Stochastic lines in their own
  panels instead of showing an empty box.
- Deal cards can now glow green on the price line when take-profit is
  close enough that a small price move could close the deal (fees taken
  into account). The glow can be switched off on the card.

## [v3.57.18] - 2026-10-01

### Fixed

- Connecting a live exchange account now requires a trade-only API key.
  Keys that can withdraw funds, keys that cannot trade, and keys whose
  permissions cannot be verified are all refused before anything is
  saved, so a connected key can never move funds off the exchange.
- A leftover network connection that was never closed could warn during
  shutdown; it is now closed cleanly every time.

## [v3.57.17] - 2026-10-01

### Fixed

- Price histories for coins that are no longer listed on the exchange no
  longer hold the warmup bar open forever. They are set aside and counted
  separately, so the bar can reach 100% while those coins simply wait.
  The watch line now shows the ready percentage alongside that set-aside
  count.

## [v3.57.16] - 2026-09-30

### Fixed

- A buy that fails before any fill can no longer leave an empty ghost
  row sitting in the Positions list. Failed entries are now always
  marked failed, even if the cleanup around the failure trips too.

## [v3.57.15] - 2026-09-30

### Fixed

- Listening to the news through a dead zone no longer skips through
  every article like they were broken. The player now waits for your
  connection to come back (with a spinner) and picks up the same
  article where it left off.

## [v3.57.14] - 2026-09-30

### Fixed

- The subscribed-sources list now always comes back in the same stable
  order (grouped by kind, then alphabetically) instead of an order that
  could shuffle as sources were added. Your groups and permissions list
  is stable too.

## [v3.57.13] - 2026-09-30

### Fixed

- Price-history warmup no longer retries coins with no history yet every
  few minutes. They wait quietly and fill in on their own as history
  becomes available.
- Fixed a rare database clash when live prices and history repair saved
  the same price candle at the same instant.

## [v3.57.12] - 2026-09-29

### Fixed

- The role and group lists in the admin panel now always come back in a
  stable order instead of an order that could shuffle after edits.

## [v3.57.11] - 2026-09-29

### Fixed

- Dollar amounts (USD, USDC, USDT) now show 2 decimals everywhere instead
  of a flood of trailing digits, and prices show just the digits that
  matter: 2 past the dot above $10, out to the tick below, more detail
  for sub-cent prices.

## [v3.57.10] - 2026-09-29

### Fixed

- Restarting no longer wipes warmed market history. The trading process
  now saves recent market data as it goes and picks up where it left off
  after a restart, so full coverage returns much faster.

## [v3.57.9] - 2026-09-29

### Fixed

- Positions now exit on time during busy market periods. Recording each
  market update rewrote far more saved data than needed, which could slow
  evaluations down enough to miss a planned sale. Only changed data is
  written now.

## [v3.57.8] - 2026-09-28

### Fixed

- The update list behind the version number in the header now shows the
  plain-language release notes instead of internal technical entries.

## [v3.57.7] - 2026-09-28

### Fixed

- Preparing each candle close for strategy evaluation no longer repeats
  store reads and candle validation once per bot when bots on the same
  market want different history depths. One validated window per market is
  now shared and each bot gets its own slice, so the trading process stays
  well clear of the CPU saturation that halted trading on 2026-09-27/28.
- The warmup watcher now also raises the alarm when the close-capture
  backlog keeps growing or reaches 40,000, and it gives the trader 20
  minutes of grace after a restart before judging gaps.

## [v3.57.6] - 2026-09-28

### Fixed

- Trading no longer stalls once price histories finish warming up. Preparing
  each candle close for strategy evaluation repeated the same heavy work for
  every bot on a market and rescanned whole histories, until it used all of
  the trading process's time and evaluation stopped (three times on
  2026-09-27). The work is now shared per market and bounded.

### Security

- Live-update connections are only accepted from this site's own pages, and
  each connection's message rate is limited.
- The server refuses to start in production with an open cross-site policy.
- Browsers are told not to grant this site camera, microphone, location or
  payment access.

## [v3.57.5] - 2026-09-27

### Security

- Anonymous price and candle requests now reject malformed products,
  oversized batches and unknown candle intervals before contacting the
  exchange, so they can no longer be used to exhaust the service's
  exchange request allowance.
- Password-reset and email-verification links now limit how many attempts
  one client can make.
- Static files and brand images can only be served from their own folders.
- News images can no longer be redirected to internal addresses.
- The Telegram webhook is rate-limited like other public endpoints.
- Updated libraries with published security fixes (image processing, HTTP
  client, configuration loading, and the web app's request and routing
  libraries).

## [v3.57.4] - 2026-09-27

### Fixed

- Stream evaluation no longer stalls for an account when a bot's settings
  change while one of its candles is still queued. That single conflicting
  entry used to reject the account's whole batch of work, and on the live
  account evaluation (and so trading) stopped for about two and a half hours
  until a restart. The conflicting entry is now skipped and counted on its
  own; everything else proceeds.

## [v3.57.3] - 2026-09-27

### Fixed

- Strategy evaluation no longer stalls on quieter markets while price
  history warms up. Warmup was using almost all of the market-data request
  budget, leaving too little to confirm minutes in which nothing traded;
  those unconfirmed minutes blocked evaluation for most markets. One
  confirmation request per market per minute is now always kept, and
  warmup uses what is left.
- The admin warmup indicator no longer counts a quiet minute that Coinbase
  has not yet confirmed as missing history.

## [v3.57.2] - 2026-09-27

### Fixed

- Price-history warmup no longer stalls behind a gap that repairs cannot
  close. A few quiet markets had a candle that Coinbase's one-minute data
  could never confirm; retrying it every few seconds kept the repair budget
  reserved for it, so warmup for everything else crawled for hours. Such a
  gap now backs off after three unsuccessful repairs, and warmup gets the
  capacity back.

## [v3.57.1] - 2026-09-26

### Fixed

- Price-history repair no longer fails when a live one-minute candle
  closes while a repair request is still in flight. Previously the repair
  could stop partway and wait for the next cycle, leaving warmup gaps open
  longer than necessary.

## [v3.57.0] - 2026-09-26

### Changed

- Releases can now restart only the parts of the service that changed.
  Updates that touch only the website or API no longer interrupt the trading
  engine, so price-history warmup keeps running through them.

### Fixed

- Periodic cleanup now runs in the web process too: stale live-update
  (WebSocket) connections, chat and game rate limits, game rooms, request
  limiters and intrusion-detection records are pruned again. Since the web
  and trading processes were split, this cleanup ran only in the trading
  process, which holds none of that state.

## [v3.56.1] - 2026-09-26

### Fixed

- The Admin page's quote warmup estimate now appears during a real warmup.
  Loaded history briefly dips while repairs replace it, and each dip used to
  restart the estimate, so it rarely showed. The estimate now follows the
  overall trend.

## [v3.56.0] - 2026-09-26

### Added

- The Admin page shows quote warmup progress to superusers: how much of the
  price history the trading engine needs is loaded (it rebuilds after a
  restart), how many price series are ready or waiting on repair, and an
  estimate of when warmup will be complete.

## [v3.55.3] - 2026-09-26

### Fixed

- The News page "Find Reading" button works again. With the Unseen filter
  on, the article being read is marked as seen, so the button's page lookup
  could no longer find it and silently did nothing. It now scrolls straight
  to the article when it is already on screen.

## [v3.55.2] - 2026-09-26

### Fixed

- When the market-data feed skips messages, the streaming engine now always
  treats the affected coins' current minute as incomplete. Before, if the
  first message after the skip was a subscription confirmation, the engine
  could keep trusting that minute until the connection dropped.

## [v3.55.1] - 2026-09-26

### Fixed

- A rejected price-history repair can no longer mark a missing candle as
  repaired. Before, an invalid repair could clear the gap flag even though
  the missing data was never written, so a series could look complete while
  a candle was still missing.

## [v3.55.0] - 2026-09-26

### Added

- The trading engine now publishes the list of price series it keeps warm,
  so the upcoming standalone market-data service can prepare exactly the
  same history. No change to trading behavior.

## [v3.54.11] - 2026-09-26

### Fixed

- Stored price history now always keeps each candle's exact price formatting.
  A cache inside the streaming engine could swap in the formatting of an
  earlier, equal-valued candle (for example "100.50" for "100.5"). Values
  were never affected.

## [v3.54.10] - 2026-09-25

### Fixed

- Coin categories are now resolved the same way everywhere, with a fixed
  precedence: your own override, then an exchange-specific rating, then the
  general rating. Previously the trading filter and the positions list each
  had their own copy and could pick whichever row the database returned
  last, so a coin flagged at risk of delisting on your exchange could still
  be treated as approved.
- The positions list no longer shows a coin rating that belongs to a
  different exchange than the position's account.
- A limit close that has fully filled now shows as 100% filled instead of 0%.
- Live orders on a deal are always listed in the same order.
- Checking a single coin's category (`/api/blacklist/check/...`) now knows
  about the Meme and Delist-risk categories, and reports hand-blacklisted
  coins as Blacklisted.

## [v3.54.9] - 2026-09-25

### Fixed

- The trading engine spends far less time checking whether price history is
  warmed up. Each check rebuilt a copy of a series' recent history just to
  measure it, for every series on every pass; it now reads a running value.

## [v3.54.8] - 2026-09-25

### Fixed

- Paging bot logs or the changelog with a negative offset now returns a
  clear validation error instead of a server error.

## [v3.54.7] - 2026-09-25

### Fixed

- Filtering bot logs by a time given with a timezone (for example
  `2026-09-01T11:00:00Z` or a Unix timestamp) no longer fails with a server
  error; the time is converted to UTC.
- Creating or editing a report goal with a target or start date that
  includes a timezone (what browsers send by default) no longer fails.

## [v3.54.6] - 2026-09-25

### Fixed

- Server restarts no longer occasionally leave the site down. Stopping the
  stack could leave its database process running, and the next start then
  failed repeatedly until someone stopped it by hand. Restarts now stop the
  database cleanly, and a start clears any leftover database process first.

## [v3.54.5] - 2026-09-25

### Fixed

- Warming up live price history no longer slows the trading engine to a
  crawl. Each backfilled minute rebuilt every later candle window by copying
  and scanning the whole history, so the work grew quadratically as warmup
  progressed and pushed the engine back to full CPU. Window lookups are now
  direct.

## [v3.54.4] - 2026-09-25

### Fixed

- Live market data warms up again after a restart. A bookkeeping step in the
  streaming engine re-scanned its whole backlog every time a candle closed;
  once the backlog grew, the trading engine spent all of its time on that,
  fell behind on the live feeds (reconnects, stale prices), and never
  finished warming up price history. The step now costs the same no matter
  how large the backlog is.

## [v3.54.3] - 2026-09-25

### Fixed

- The changelog in the About window shows past versions again. A release
  tag from a different series was being treated as the oldest version,
  which left the history empty.

## [v3.54.2] - 2026-09-25

### Fixed

- The trading engine no longer restarts itself several times a day. Its
  connection to the internal cache looked up "localhost" on a shared worker
  pool that stalls under load; the lookup timed out, the engine lost its
  safety lock, and shut down to stay safe. It now connects to 127.0.0.1
  directly.
- Background jobs that run a few seconds late (routine on a busy server) now
  still run, instead of being skipped until their next cycle — which for the
  weekly coin review meant a full week.
- The daily delist-risk review now retries at most once a day when its AI
  step fails (for example when the AI provider has no credits), instead of
  re-scanning every coin against Coinbase every hour.

## [v3.54.1] - 2026-09-24

### Fixed

- Background jobs scheduled "a few minutes after startup" (daily account
  snapshots, the delist-risk classifier, the ban monitor, cleanup jobs) now
  actually run then. On servers not set to UTC they were being scheduled
  about 7 hours late, so between restarts several of them rarely or never
  ran — the delist-risk review had not completed in three weeks.
- Adaptive rebalancer now prices "one deal" exactly like the soft ceiling
  does. Previously one pricier coin in a large pair list made a deal look
  5x more expensive, so borrowers were lent more than one deal's worth.
- A full bot that was lent budget keeps it while it stays full, instead of
  having the loan taken back every other pass.
- Lenders' spare budget is now measured against their target, so a bot that
  has already lent does not lend a different amount on the next pass.

## [v3.54.0] - 2026-09-24

### Added

- Adaptive rebalancer **lend strength** (Light / Medium / Heavy) per
  currency group. Light lenders keep a two-deal reserve, Heavy borrowers
  ask two deals per pass; Medium is unchanged behavior and the default.
  The one-deal lender reserve still holds at every level.

## [v3.53.14] - 2026-09-24

### Fixed

- Adaptive rebalancer passes now reset the shared DB session after a
  per-bot query failure, so one dead query can no longer cascade
  `invalid transaction` onto every sibling bot and silently no-op the
  whole pass. Driver-level failures keep their traceback for diagnosis.

## [v3.53.13] - 2026-09-24

### Fixed

- Adaptive rebalancer passes now also run once per monitor-loop iteration
  for every due group, instead of only when a member bot happens to cycle.
  Groups whose bots cycle slowly (long scans, deep queues) adapt within
  minutes instead of potentially never firing. Cadence is still throttled
  to one pass per group every 5 minutes.

## [v3.53.12] - 2026-09-24

### Fixed

- Generating a PDF report while AI insights are unavailable no longer
  crashes. The "temporarily unavailable" note is now sanitized for the
  PDF font, so the report-history Download option works again in that
  case.

## [v3.53.11] - 2026-09-24

### Fixed

- Report AI-insights failures no longer render as an empty insights section.
  When every AI provider fails, the HTML and PDF reports now say insights
  are temporarily unavailable instead of showing nothing.

### Added

- Delist-risk and delisted blacklists are now exchange-scoped. Category rows
  carry an exchange (`NULL` = every exchange); the Coinbase view ignores
  Binance rows and vice versa, and the delist classifier stamps the rows it
  manages with its exchange. AI review additionally answers whether a coin
  is already delisted — confirmed delistings are blacklisted per exchange
  (final, never auto-restored) while human bans stay untouched.
- The Bot Budget Rebalancer has an opt-in Adaptive allocation mode per
  currency group. When a bot is full (at max deals or its soft ceiling)
  while a sibling bot sits idle, the monitor temporarily lends the idle
  bot's unused share to the full bot as a soft-ceiling bump — always
  leaving the lender enough for one fresh trade, never exceeding Max Total
  Allocation, and reversing automatically when contention clears. Sliders
  keep showing your target and gain a live-allocation tick, live/target
  readout, and boost/lent pills. Details in docs/ADAPTIVE_REBALANCER.md.

## [v3.53.10] - 2026-09-24

### Added

- Stream REST spending is now host-aware via `STREAM_REST_PROFILE`. The
  default `conservative` profile keeps the historical 1-request/minute
  history-repair trickle for burstable hosts (Lightsail). Setting
  `standard` (fedora.local, EC2) spends spare REST capacity on histories
  still warming above a small canonical reserve, with larger repair batches,
  so cold-start warmup drops from hours to roughly half an hour. Live-gap
  repair and restart recovery still outrank warming on both profiles, and
  the Coinbase 429 backoff remains the ceiling. Per-host recipes are in
  docs/DEPLOYMENT.md ("Stream warmup tuning").

## [v3.53.9] - 2026-09-24

### Fixed

- Refreshing the changelog in the About window no longer freezes the site
  for everyone else while it checks for new versions — that work now runs in
  the background.

### Changed

- Internal cleanup with no behavior change: the Portfolio Management
  settings keep their loading, saving, and caching logic in a dedicated
  module, so every frontend file is now within the project's size limit.

## [v3.53.8] - 2026-09-24

### Fixed

- News videos no longer load from YouTube before you agree to functional
  cookies. The player shows a short prompt instead (play once, always allow,
  or open cookie settings), just like the TradingView charts. Because the
  cookie policy now covers YouTube too, everyone is asked once more.
- The cookie banner, cookie preferences, and Settings → Privacy & cookies now
  name YouTube, and list every outside service your browser talks to
  directly (Cloudflare, YouTube, TradingView, and news publishers for images
  not yet cached), since each one can see your IP address.
- Paging through the changelog in the About window no longer stalls the
  server while it checks GitHub for new versions on every page.

### Changed

- Internal cleanup with no behavior change: the Lode Runner and Dino Runner
  games' drawing code and help screens now live in their own files, and the
  test suite no longer reaches out to the internet.

## [v3.53.7] - 2026-09-24

### Fixed

- The public batch-price lookup no longer turns one request into hundreds of
  exchange calls: repeated coins are looked up once, and at most 20 coins that
  aren't in the bulk price list are fetched individually per request. This
  protects the exchange rate limit the trading engine relies on.
- The Lightsail ship script now refuses to run unless a target host is named
  explicitly, instead of defaulting to a host that no longer exists.

### Changed

- Internal cleanup with no behavior change: the game-music generator's genre
  presets and timbre tables now live in their own modules. Docs now name
  fedora.local as production.

## [v3.53.6] - 2026-09-24

### Changed

- No trading or user-facing changes. Production docs now describe fedora.local
  as prod (Lightsail as the stopped spare), the host-move runbook records the
  S3 transfer path and snapshot discipline, and the rollback/canary notes
  match verified fedora behavior. Adds the CPU-steal watchdog, the host-update
  wrapper, and the `switch_bigtruckincrypto_to` skill for future host moves.

## [v3.53.5] - 2026-09-23

### Security

- The fix from v3.53.4 now also finds the real visitor address behind the
  production proxy chain (Cloudflare tunnel, then nginx). It no longer
  depends on one Cloudflare header being present, so visitors can't end up
  sharing a single rate-limit bucket.

## [v3.53.4] - 2026-09-23

### Security

- Rate limits on login, signup, password reset, and the public market-data
  endpoints can no longer be bypassed by sending a fake `X-Forwarded-For`
  header. Intrusion logging also records the real visitor address, so a
  forged header can no longer point a ban at someone else's IP.

### Fixed

- The file-size check in the backend test suite passes again (the stream
  supervisor is split into a smaller trade-gap module; no behavior change).
- The frontend lint check passes again (no behavior change).

### Changed

- Game rules pop-ups now share one set of section, bullet, and bold text
  styles instead of 23 separate copies. They look the same as before.
- Frontend files now have the same size limit the backend already had.
  The four files still over the limit are capped at their current size,
  and plans to split them are in `docs/TECH_DEBT.md`.

## [v3.53.3] - 2026-09-21

### Added

- `python3 update.py --changelog YYYY-MM-DD` lists every version tagged
  on/after a date, each with its full commit range in the same
  version-and-bullets format the About modal shows.

### Fixed

- Architecture docs version header restored to the release tag and the
  bump pinned in the tagged release procedure (the consistency gate
  passes again).
- Owner-only resolver test patched at the real lookup seam after the
  settings `get_coinbase` unification (whole-tree audit caught the
  suite red).

## [v3.53.2] - 2026-09-21

### Fixed

- Quote-stream repair no longer re-fetches proven-quiet series at full
  live-gap cadence. When REST cleanly returns zero candles for a series
  (e.g. thin BTC-quoted pairs with no trades in the window), the series
  is now remembered and backed off exponentially (existing 1-hour cap)
  instead of retried every repair cycle. The marker clears as soon as
  the series produces data or its gap closes, so genuinely active gaps
  still repair at full speed. Cuts the empty-window REST churn to a
  fraction of previous volume with no behavior change for trading
  series.

## [v3.53.1] - 2026-09-21

### Fixed

- Unified a duplicated `get_coinbase` dependency: settings reuses the
  shared position-routers resolver (identical behavior, pinned by a
  parity test). No behavior change.
- Silenced a third-party `DeprecationWarning` from starlette 1.6's
  test client (upstream `anyio` alias) with a scoped pytest filter.

## [v3.53.0] - 2026-09-21

### Added

- Meta Muse is now a coin-review AI provider. Add the key (Meta Model
  API dashboard at dev.meta.ai) via Settings → AI credentials or the
  MUSE_API_KEY env var, then pick "Muse" as the review provider.
  Uses Meta's OpenAI-compatible endpoint (https://api.meta.ai/v1,
  `muse-spark-1.2` default, overridable via MUSE_MODEL).
- The Coin Categorization card now shows the last successful
  categorization run (date/time plus which AI ran it).
- The Bot Budget Rebalancer now offers a confirmation dialogue to
  proportionally rescale all bot sliders after the ceiling changes
  (up or down), respecting locked bots.

### Fixed

- Delist-risk screen closes five gaps: exchange book-status signals
  (offline / trading-disabled books flag directly; restricted modes
  support a flag), pair-level breadth (a sole remaining book supports
  a flag), regime-relative volume rank (bottom 5% of USD-book volume
  instead of a fixed dollar line in every market), missing-product
  detection (a coin gone from the catalog is flagged, never skipped),
  and a wider AI brief (regulatory/compliance, token migrations and
  swaps, pair wind-down, and a freshness rule with the current date).
- Category assignment hardening: free-text reason edits keep the
  row's category prefix (the delist-restore chain survives), unknown
  AI labels fail closed to BLACKLISTED, and legacy mixed-case symbols
  update in place instead of risking duplicate rows.

## [v3.52.0] - 2026-09-21

### Changed

- Phase 6 port deletion: removed 46 local engine shim files plus the
  space-invaders sprites module and test (now canonical upstream); 70
  component files import `shared-games/engines/*` directly. No
  gameplay or visual changes.
- Bumped the `shared-games` dependency to `^1.6.0`.

## [v3.51.0] - 2026-09-21

### Changed

- Canasta VS multiplayer now runs on the canonical `shared-games`
  multiplayer engine (`shared-games@1.5.0`) via a thin re-export shim.
  No gameplay or visual changes; the upstream merge is proven
  behavior-identical by a differential parity test, team-independent
  helpers now have a single implementation, and the engine gains an
  optional seeded RNG behind default-live randomness.
- Bumped the `shared-games` dependency to `^1.5.0`.

## [v3.50.0] - 2026-09-21

### Changed

- Blackjack VS multiplayer now runs on the canonical `shared-games`
  multiplayer engine (`shared-games@1.4.0`) via a thin re-export shim.
  No gameplay or visual changes; the upstream merge is proven
  behavior-identical by a differential parity test, and the engine
  gains an optional seeded RNG behind default-live randomness.
- Bumped the `shared-games` dependency to `^1.4.0`.

## [v3.49.0] - 2026-09-21

### Changed

- All remaining games now run on `shared-games` engines
  (`shared-games@1.3.0`) via thin re-export shims, with their tests moved
  upstream: blackjack, canasta, chess, euchre, bridge, texas-holdem,
  cribbage, rummy-500, dino-runner, centipede, lode-runner, crossword
  (plus backgammon, cheat, checkers, gin-rummy, go-fish, hearts, plinko,
  shalas, spoons). Every one of the 41 games is now canonical in
  `shared-games`. No gameplay or visual changes; several engines gained
  seeded determinism behind default-live randomness.
- Leftover local suites moved upstream where they had unique coverage:
  spades blind-nil bidding, space-invaders update loop.
- Bumped the `shared-games` dependency to `^1.3.0`.

## [v3.48.0] - 2026-09-21

### Changed

- Sixteen more games now run on `shared-games` engines
  (`shared-games@1.2.1`) via thin re-export shims, with their tests moved
  upstream: hangman, snake, nonogram, memory, tic-tac-toe, wordle,
  minesweeper, mahjong, 2048, ultimate tic-tac-toe, video poker,
  connect-four, war, freecell, sudoku, solitaire, crazy-eights, speed.
  No gameplay or visual changes; several engines gained seeded
  determinism behind default-live randomness.
- Bumped the `shared-games` dependency to `^1.2.1`.

## [v3.47.0] - 2026-09-21

### Added

- Spades VS multiplayer now runs on the shared-games room engine
  (`shared-games@1.1.0`): host-authoritative rooms with validated intents,
  sanitized guest views, rejoin resync, and the human team's result recorded
  to high scores. No visual or rules changes.
- Two long-standing VS gameplay fixes from the engine merge: AI partners no
  longer waste trumps on tricks their teammate already wins, and blind nil
  bids follow the variant rules like single-player mode.

### Changed

- Bumped the `shared-games` dependency to `^1.1.0` (canonical multi-seat
  spades engine, shared round scorer, `HostRoom.setState`).

## [v3.46.2] - 2026-09-20

### Fixed

- Rummy 500 round scoring now follows the standard rules: each player scores
  the cards they melded or laid off, minus the cards left in their own hand.
  Previously all meld points went to whoever went out, regardless of who
  melded them.
- Canasta multiplayer now has a How to Play button showing the full rules;
  previously the rules were only reachable from single-player mode.
- Cleaned up duplicated game code behind shared modules (one rules-modal
  shell, one hand-sorting helper, one wild-value list), fixed per-frame
  memory churn in Dino Runner and Space Invaders, and split the oversized
  Canasta multiplayer file into a game component plus a game-logic module.
  No gameplay or visual changes besides the fixes above.

## [v3.46.1] - 2026-09-19

### Fixed

- A base-order (new deal) that got cancelled by the pair watchdog right as
  the exchange definitively rejected it (e.g. Coinbase's "Orderbook is in
  limit only mode") could be left "open" forever with $0 spent, 0 coins
  acquired, and no error recorded — the real rejection reason was silently
  discarded. The deal now correctly gets marked failed with the actual
  reason instead of sitting stuck.
- Positions page: the price-bar safety-order marker cap now defaults to 1
  instead of "All" (still adjustable and remembered once changed).

## [v3.46.0] - 2026-09-19

### Changed

- News page articles are now paginated and filtered on the server instead of
  fetching every article in the retention window at once. On accounts with a
  large article history this cut the response size from 20+ MB to a normal
  page-sized response, and the page now loads promptly instead of stalling
  on every load and every 15-minute auto-refresh.
- API responses are now gzip-compressed, which further shrinks payloads for
  news, reports, and any other larger JSON response.

### Fixed

- "Jump to article" (from the TTS mini-player and playlist hover-sync) and
  "mark all as seen" continue to work correctly against the full filtered
  article set, not just the currently loaded page.

## [v3.45.9] - 2026-09-19

### Fixed

- The shared pricing helper behind the Portfolio page, account summary tile,
  and account-detail portfolio for paper/demo accounts still took ~2 minutes
  for accounts with a long trade history (v3.45.8 pointed the Portfolio page
  at this shared path, but the path itself hadn't been batched yet). Now
  prices every held asset in at most two batched requests instead of one
  network call per asset, matching the fix already applied to budget and
  aggregate-value calculations.

## [v3.45.8] - 2026-09-19

### Fixed

- Portfolio page for paper/demo accounts with a long trade history could take
  over two minutes to load. It re-priced every balance the account had ever
  held with its own one-at-a-time lookup instead of using the same batched,
  concurrency-limited pricing already used by the dashboard summary. Now
  shares that same path, so both stay fast and consistent.

## [v3.45.7] - 2026-09-19

### Fixed

- Paper/demo account portfolio value (polled every 60s by the frontend) could
  take up to a minute or more to calculate for accounts with a long trade
  history, because it priced every currency ever held — one at a time — with
  no caching. Now batched into two requests and cached for 5 minutes, the
  same approach already used for real exchange accounts.

## [v3.45.6] - 2026-09-19

### Fixed

- Bots page: loading it for an account with many open positions (demo/paper
  accounts especially, but any heavily-DCA'd account) could take 10+ seconds.
  The paper-trading budget calculation priced each open position with its own
  price lookup one at a time instead of fetching them all in a single batch —
  now fixed to match the batched approach already used for real exchange
  accounts.

## [v3.45.5] - 2026-09-19

### Fixed

- Migration runner: deployment tooling could silently record a schema
  migration as successfully applied without ever running it, if that
  migration used the current `async def run_migration(db)` pattern instead
  of the older script style. This is how v3.45.4's own `webhook_secret`
  column migration failed to actually apply on its first production deploy.
  Migrations now run through a runner that executes both styles for real.

## [v3.45.4] - 2026-09-19

### Security

- Telegram command webhook: commands (`/start`, `/stop`, `/status`, `/positions`,
  `/pnl`) are now authenticated by an unguessable per-user secret in the webhook
  URL, not just the sender's Telegram chat ID. Chat IDs aren't secret, so this
  closes a spoofing gap where anyone who learned a user's chat ID could have
  triggered bot start/stop commands without proving the request came from
  Telegram. Users with command dispatch already enabled need to re-save their
  Telegram settings and update their webhook URL with Telegram to keep commands
  working.

### Changed

- Removed two stray virtualenv directories (`.venv`, `.venv311`) that were
  accidentally committed to the repo; local copies are untouched, just no
  longer tracked.

## [v3.45.3] - 2026-09-19

### Changed

- Deal price bars: replaced the Buy/Current/Target overlap fix's "flip to the
  opposite side of the bar" behavior with a simpler two-tier stagger — a
  colliding label now shifts to a shorter tick with no margin so it settles
  into its own row right against the price line, directly beneath the label
  it was overlapping, instead of jumping across the bar. Same approach the
  SO/grace tick labels already use.

## [v3.45.2] - 2026-09-19

### Fixed

- Deal price bars: the Target (MP) label could still stay stuck overlapping
  the Buy label even after v3.45.1's overlap fix, specifically when Current
  was already pushed below the bar — a same-render check compared Target's
  about-to-move position against Current's rect before Target had actually
  repainted there, which flipped Target straight back to where it started.
  Each overlap is now resolved one at a time, always against the label's
  actual freshly-rendered position.

## [v3.45.1] - 2026-09-19

### Fixed

- Deal price bars: the Buy/Current/Target price labels could still overlap
  each other even when their marker positions looked far enough apart,
  because the old spacing check only compared positions as a % of the bar
  width and had no idea how wide the actual price text was (precision varies
  a lot by pair). Labels now measure their real rendered width and shift up
  or down to avoid colliding, settling automatically as prices move.

## [v3.45.0] - 2026-09-19

### Added

- Bots page has a new Quick-Start Bot Repo: a compact, mobile-friendly modal
  (opened from a header button) that replaces the old always-visible Sample
  Bots section. Browse your own bots alongside curated BTC/USD sample
  strategies, preview any of them with a nicely formatted read-only summary
  instead of opening the full editor, copy one into a new bot, or save one of
  your own bots as a reusable template.

### Fixed

- Positions page's SO marker-cap toggle (added in v3.43.41) was invisible on
  desktop in the default table view — it lived inside a control bar that hid
  itself there, even though the price bar it controls still shows in table
  rows. It's now reachable in every view mode and screen width.

## [v3.44.0] - 2026-09-19

### Added

- Settings → Notifications now has independent switches for base order, DCA
  order, and take-profit trade sounds, so any of the three can be silenced
  without turning off trade sound notifications entirely.

## [v3.43.42] - 2026-09-19

### Added

- Cookie consent flow: first-time visitors get a banner (Accept all / Reject
  non-essential / Customize) before any non-essential cookie can be set. The
  app itself sets no cookies; strictly-necessary Cloudflare security cookies
  are disclosed as always-on, and TradingView charts load only with functional
  consent (with a load-once option). Decisions are remembered per device and
  can be changed or withdrawn in Settings → Privacy & Cookies, with an
  explicit warning that withdrawing blocks TradingView charts.

## [v3.43.41] - 2026-09-19

### Added

- Positions page has a page-wide SO toggle (All / 1 / 2 / 3) in the sort bar:
  each deal card's price bar draws only the next few upcoming safety/grace
  orders instead of the full ladder, so far-off grace orders stop compressing
  the bar into a flat line. Levels the price already reached always stay
  visible, with a "+N more" hint for the hidden remainder. Choice persists
  across visits. Defaults to All (today's behavior).

## [v3.43.40] - 2026-09-19

### Fixed

- Bots page stays up when one exchange account's balance fetch fails: that
  account reads unavailable (same as missing credentials) instead of failing
  the whole list.

### Changed

- Per-account balance fetches on the bots list run concurrently (the slowest
  account sets latency, not the sum); per-account scoping is unchanged.

## [v3.43.39] - 2026-09-19

### Changed

- Hot read endpoints (positions and bots lists) reuse the loaded identity for
  60 seconds instead of reloading user + permissions on every poll. Logout and
  session kill still take effect immediately; deactivation, password-change
  revocation, and role edits apply within 60 seconds. Writes always use the
  live identity check.

## [v3.43.38] - 2026-09-19

### Fixed

- Positions page no longer shows 0 open deals when a single deal has no filled
  buys yet (e.g. entry still pending). Estimating that deal's budget triggered a
  lazy database load inside the async list endpoint, which failed the entire
  request while the bots and portfolio pages (different code paths) kept working.
  The estimate now only uses already-loaded data. Verified against production
  logs showing the same failure on every page poll.

## [v3.43.37] - 2026-09-19

### Fixed

- News router tests route all three news session makers (router, news service, fetch
  service) to the test DB. Unmocked paths opened real production sessions, leaking
  unclosed asyncpg connections. No production behavior changed.

## [v3.43.36] - 2026-09-19

### Fixed

- Rate-limit DB writes are isolated to per-test memory via a conftest fixture. Auth tests
  were opening sessions on the app engine (ambient `.env` points at production), writing
  real `rate_limit_attempts` rows and leaking un-awaited asyncpg coroutines
  (`Connection._cancel` warnings). Counting semantics are preserved so limit-tripping
  tests still exercise limits. Monitor tests route `bot_runner`'s own session maker to
  the test DB for the same reason. No production behavior changed.

## [v3.43.35] - 2026-09-19

### Fixed

- Stream-settings tests also clear ambient `STREAM_*` environment variables, not just the
  dotenv file. Import-time dotenv loading (migrations `db_utils` pulling in the production
  `.env`) writes them into `os.environ`, where they outrank defaults and re-broke four tests
  in full-suite runs. No production behavior changed.

## [v3.43.34] - 2026-09-19

### Changed

- Extracted order-sizing math (`calculate_base_order_size`, `calculate_safety_order_size`,
  `calculate_safety_order_price`, `_calculate_safety_order_amount`,
  `_recorded_base_order_size`, `_manual_base_order_size`) from the indicator-based strategy
  into an `IndicatorOrderSizingMixin` (`indicator_order_sizing.py`), following the existing
  calculation-mixin precedent. Method bodies are unchanged; `indicator_based.py` drops
  from 1166 to 1032 lines, back under the 1130 file-size ratchet. No behavior changed.

## [v3.43.33] - 2026-09-19

### Changed

- Extracted bucket-quarantine bookkeeping (`quarantine_products`, `quarantine_buckets`,
  `_expire_quarantined_buckets`, `_record_restart_gap_bucket`) from the streaming candle
  pipeline into a `StreamQuarantineMixin` (`pipeline_quarantine.py`), following the existing
  checkpoint/readiness mixin precedent. Method bodies are unchanged; `pipeline.py` drops
  from 1200 to 1121 lines, back under the 1130 file-size ratchet. No behavior changed.

## [v3.43.32] - 2026-09-19

### Fixed

- Ban refresh test patches the `_query_bans` dispatch entry point instead of `_query_fail2ban`.
  With `BAN_SOURCE=cloudflare` (ambient `.env` loaded by an earlier import) refresh never calls
  the fail2ban query, so the test failed depending on import order. No production behavior changed.

## [v3.43.31] - 2026-09-19

### Fixed

- Installer homebrew-rejection test reads the SSE stream incrementally. A read-to-EOF
  blocks forever on the intentionally open keep-alive stream, so the test timed out
  instead of asserting the macOS-only error event. No production behavior changed.

## [v3.43.30] - 2026-09-19

### Fixed

- Dropped the dead `auth.chat_message_reactions` table. The Phase 2.1 schema move left the
  pre-move copy behind, so the table existed in both `auth` and `social` — and with `auth`
  first in `search_path`, unqualified SQL would resolve to the dead copy. The leftover was
  empty and unreferenced; the live `social` copy is untouched.

## [v3.43.29] - 2026-09-19

### Fixed

- Shadow-comparison telemetry test pins `stream_execution_enabled` off. An ambient `.env`
  enabling execution made the shadow-ingestion config invalid, failing the test.
  No production behavior changed.

## [v3.43.28] - 2026-09-19

### Fixed

- Migration tests 078/085 force SQLite dialect like 077/082 already do. `db_utils` loads the
  ambient `.env` at import, flipping `is_postgres()` so helper calls outside `run()`'s patch
  blocks hit PostgreSQL-only queries that SQLite rejects. No production behavior changed.

## [v3.43.27] - 2026-09-19

### Fixed

- Stream-settings tests ignore any ambient `.env`, so they assert true defaults even when run from
  a checkout carrying production values (which enable streaming and set canary routes).
  No production behavior changed.

## [v3.43.26] - 2026-09-19

### Fixed

- Supervisor stream tests follow the canonical-prior seeding the starter performs. Two tests mocked
  the candle pipeline with `AsyncMock`, so the (sync) `latest_one_minute_closes` returned a coroutine
  instead of an iterable; the mocks now return `()` like the real method. A third test drives quiet
  REST proof directly, so it seeds a causally preceding prior (start=60) mirroring `start()` —
  without it the seedless-quiet skip (v3.42.14) correctly suppresses verification and parity stays
  quarantined. No production behavior changed.

## [v3.43.25] - 2026-09-19

### Fixed

- Ban-monitor tests route their `fail2ban-client` mocks on command suffix instead of exact length,
  so they pass with the `distrobox-host-exec` prefix inside `zenith-box` as well as on bare hosts.
  No production behavior changed.

## [v3.43.24] - 2026-09-19

### Fixed

- Resynced the symbol-registry snapshot with the shipped code. It was stale after the limit-order
  bot-row cache (`_get_cached_bot`) and the shared holding-percentages helper
  (`apply_holding_percentages`) landed, which the registry drift test flags. No behavior changed.

## [v3.43.23] - 2026-09-19

### Changed

- Diagnostic console output (websocket lifecycle, TTS tracing) now goes through a dev-only `devLog`
  helper and stays out of production browsers. Errors and warnings are untouched.

## [v3.43.22] - 2026-09-19

### Fixed

- Cache prefix invalidation now also clears negative-cache entries, so an invalidated scope (e.g. balances)
  stops serving stale "not found" verdicts. Stream pipeline and candle store reviewed — bounded and guarded,
  no change.

## [v3.43.21] - 2026-09-19

### Fixed

- Limit-close uses the shared order-id extractor (was top-level-first). Coverage for limit-close placement
  (priority, flooring, flags) and partial-sell fee allocation.

## [v3.43.20] - 2026-09-19

### Fixed

- Portfolio holding percentages share one helper across the build and merge paths. Also corrected three
  stale position-PnL expectations to the fee-aware values the backend authority computes.

## [v3.43.19] - 2026-09-19

### Fixed

- Limit-order monitor caches the bot row per cycle instead of re-querying it for every position (N+1).
  Missing-bot vs empty-config semantics preserved. Remaining perf notes need profiling before any change.

## [v3.43.18] - 2026-09-18

### Fixed

- Seasonality status is cached for 5 minutes (single-flight) instead of firing 3 external API calls per
  bot per cycle. The grid rotation wrapper was verified as pure delegation and left alone.

## [v3.43.17] - 2026-09-18

### Removed

- Retired the duplicated authed market-data module (`coinbase_api/market_data_api.py`). All reads go through
  `public_market_data` now: ported ticker negative-caching and a real public order-book fetch (the old stub
  claimed no public endpoint existed), moved `test_connection` to `account_balance_api`, and kept the legacy
  HMAC last-trade price branch as an explicit client fallback. Stable-pair shortcuts unchanged.

## [v3.43.16] - 2026-09-18

### Tests

- Coverage for the previously untested `build_pending_order` constructor and the manual market-sell path
  (success, clamp, missing order id, account/product/size/balance rejections). No production behavior changed.

## [v3.43.15] - 2026-09-18

### Fixed

- Trader startup cleanup now survives cancellation. A restart landing mid-activation used to strand live
  route leases (cleanup caught `Exception` but not `CancelledError`), and restarts arriving faster than the
  180s lease expiry replanted them indefinitely — the self-perpetuating trader outage. Abort now finishes
  every fence handback before honoring shutdown.

## [v3.43.14] - 2026-09-18

### Fixed

- Limit-close preview now shows fee-adjusted net P/L (entry fees + estimated exit fee) instead of gross,
  mirroring the backend `calculate_profit` authority, with a TSxPY parity test. Breakeven marker is net too.

## [v3.43.13] - 2026-09-18

### Fixed

- Order-id extraction now has one authoritative implementation (`extract_order_id`). Removed the private copy
  in the audit trail and replaced six inline variants (including one with reversed priority) across the buy,
  sell, close-short, bull-flag, and perps TP paths. The shared version also hardens non-dict responses.

## [v3.43.12] - 2026-09-18

### Security

- Bot read/update APIs (`GET /bots/`, `GET /bots/{id}`, `PUT /bots/{id}`, rebalancer listing) no longer
  return the TradingView webhook token. The token fires real trades but was visible to any authenticated
  reader, including shared-account viewers. Fresh issuance (create/regenerate/clone) still reveals it once,
  and a new `webhook_configured` flag preserves the enabled indicator.

## [v3.43.11] - 2026-09-18

### Security

- Article fetcher no longer lets aiohttp follow redirects on its own. Redirects are followed manually (max 5
  hops) with every hop re-validated as a public `http(s)` address, closing an SSRF bypass where a validated
  URL could bounce to an internal/metadata address.

## [v3.43.10] - 2026-09-18

### Security

- News article markdown links now allowlist `http(s)` targets. `javascript:`, `data:`, and other unsafe
  URLs render as plain text instead of clickable anchors (new `isSafeMarkdownUrl` check).

## [v3.43.9] - 2026-09-18

### Fixed

- Category cards again hide zero-eligible categories and show bare "(n)" counts — but only after the category data
  finishes loading. v3.43.7 hid cards based on not-yet-loaded data (every coin defaults to Approved until the fetch
  lands), which wrongly hid categories that do have coins.

## [v3.43.8] - 2026-09-18

### Fixed

- Category cards show a bare eligible count ("(12)") instead of "(12 of 122)". All cards stay visible, including
  zeroes — no hiding, no "of" totals.

## [v3.43.7] - 2026-09-18

### Fixed

- Category cards collapse redundant counts to a bare total ("122" instead of "122 of 122") and hide categories
  with no representation in the bot's pair list.

## [v3.43.6] - 2026-09-18

### Fixed

- Category cards count the bot's checked pairs per category ("12 of 122") instead of market-group totals, so the
  counts describe the pair list the x-ALL buttons (or hand-picks) actually selected. Unifies the per-base
  category fallback into one shared helper.

## [v3.43.5] - 2026-09-18

### Fixed

- Allowed Coin Categories cards now show eligible-in-market counts alongside global totals ("12 of 122") when
  the bot trades a whole market, so the eligible universe matches the deal estimate instead of implying every
  enabled coin is tradeable.

## [v3.43.4] - 2026-09-18

### Fixed

- Max Concurrent Deals no longer snaps down to the currently eligible pair count. The configured value is saved
  as-is (the engine only ever fills what pairs, repeats, and budget allow); the form now shows an amber hint
  when the max exceeds eligible pairs instead of silently clamping it.

## [v3.43.3] - 2026-09-18

### Fixed

- Daily account snapshots now survive slow post-restart startups instead of silently skipping a day (which left
  the dashboard's 7D/14D chart empty).
- Content-source seeding no longer crashes startup when web and trader boot together.

## [v3.43.2] - 2026-09-18

### Fixed

- Untrack accidentally committed frontend release artifacts; `frontend/releases/` is now gitignored.

## [v3.43.1] - 2026-09-18

### Added

- **Broader Business news coverage.** Entrepreneur and PYMNTS now provide small-business, payments, fintech, and
  banking coverage in the default News catalog.

### Fixed

- Monitor cycle prep now snapshots the active bot/pair sets while the parent DB session is still open, instead of
  reading ORM relationships after it closes.
- Recovery exercise is still refused while real candle gaps exist (pipeline-level gap check), even though warmup
  history alone no longer blocks it.
- Removed obsolete open-source-project claims across the UI; ZenithGrid is presented as a Romero Tech Solutions product.

## [v3.43.0] - 2026-09-18

### Added

- Speculative bucket now supports non-USD quote currencies. ETH-quoted cost basis converts via live ETH/USD price (plus a generic `quote_prices` map for any other quote), and the rebalancer starvation warning has per-currency floors (`rebalance_floor_too_low_btc/eth/usdc/usdt`) driven by each currency's `min_balance_*` reserve.

### Fixed

- Speculative bucket no longer warns about rebalancer starvation when the account has no speculative bots.
- Bot list and edit modal share one soft-ceiling helper so the Active Trades column and the form agree with the backend's `soft_ceiling_effective_max` instead of recomputing with stale frontend defaults.

## [v3.42.17] - 2026-09-18

### Fixed

- Settings Portfolio Management "Current Allocation" no longer double-counts coins held in open bot positions.  Base coins tied to a deal (e.g., ETH from an ETH-USDC bot, or BTC from a BTC-ETH bot) are subtracted from their wallet bucket and folded into the deal's quote-currency bucket, so allocation percentages follow the market the bot is trading instead of the asset it holds.

## [v3.42.15] - 2026-09-13

### Fixed

- Restore canonical close priors from checkpointed one-minute history after stream restarts so sparse markets can continue verified quiet-candle synthesis instead of staying warm after every deploy.

## [v3.42.14] - 2026-09-13

### Fixed

- Skip seedless quiet-candle REST verification until a product has a prior canonical close, reducing live stream close-finalization backlog on sparse markets without inventing prices.

## [v3.42.13] - 2026-09-13

### Fixed

- Give canonical close finalization more capacity during active restart recovery so current candle closes catch up while history repair continues for large streaming bot cohorts.

## [v3.42.12] - 2026-09-13

### Fixed

- Further reduce live streaming checkpoint write batches so production-sized candle-history flushes clear under Redis timeout pressure instead of retrying a few hundred retained histories.

## [v3.42.11] - 2026-09-13

### Fixed

- Persist large live streaming candle-history checkpoint flushes in bounded chunks so a restart does not drop bots back to near-cold indicator history after checkpoint backpressure.

## [v3.42.10] - 2026-09-13

### Fixed

- Preserve a meaningful canonical-close budget during restart recovery so history repair cannot starve current close finalization for large streaming bot cohorts.

## [v3.42.9] - 2026-09-13

### Fixed

- Extend live stream route ownership leases during execution so large bot cohorts keep their route fences through transient Redis/checkpoint delays instead of losing hundreds of leases mid-renewal.

## [v3.42.8] - 2026-09-13

### Changed

- Increase each canonical-close finalizer pass from 8 to 24 requests while preserving the configured per-minute cap, reducing close-to-evaluation backlog for large streaming bot cohorts.

## [v3.42.7] - 2026-09-13

### Fixed

- Align the stream runtime canonical-close capacity guard with the higher application setting limit, allowing large live streaming bot cohorts to start when production is configured above 240 verified closes per minute.

## [v3.42.6] - 2026-09-13

### Changed

- Allow a higher bounded canonical-close request capacity for large streaming bot cohorts, so active bots can keep stream execution enabled when the exchange product universe exceeds the previous 240-per-minute ceiling.

## [v3.42.5] - 2026-09-13

### Added

- Show each indicator evaluation's source engine, candle close, and close-to-evaluation latency so delayed rows can be diagnosed without inferring from log insert time.

### Changed

- Increase default streaming evaluator workers from 4 to 8 through a bounded configuration setting, reducing close-to-evaluation delay while preserving existing route fences and queue limits.

## [v3.42.4] - 2026-09-12

### Fixed

- Repair missing mature indicator candles even when older history already meets the required candle count. Eligible repairs receive existing background request capacity without requiring another series to be warming, while exchange publication grace and shared request limits remain in force.

## [v3.42.3] - 2026-09-12

### Fixed

- Require uninterrupted candle history before evaluating streaming indicators. Missing timestamps now trigger normal history repair even when the total candle count appears sufficient, while bots with a complete shorter lookback can continue evaluating.
- Let exchange-verified quiet candles establish canonical history readiness for sparse trading pairs. Recovery still requires distinct verified closes and preserves transport-gap safeguards, without inventing raw trade observations.
- Preserve each waiting candle series' place in the repair queue when other series complete or enter backoff, preventing repeatedly deferred indicator history from being skipped.

## [v3.42.2] - 2026-09-12

### Fixed

- Preserve quiet minutes between separate candle updates and verify fully quiet intervals against exchange history, allowing sparse trading pairs to build complete indicator candles.
- Keep verified quiet candles separate from raw trade observations so they are not queued repeatedly or counted as raw comparison evidence. Exchange publication grace, request limits, and trade-safety checks remain in force.

## [v3.42.1] - 2026-09-12

### Fixed

- Repair long candle-history gaps in full bounded pages instead of advancing one candle at a time, so streaming bots can catch up while new candles arrive.
- Show the latest reported history-waiting status in each bot's indicator panel. Blocked checks remain pending with zero evaluation credit, making missing history visible without inventing condition results.

## [v3.42.0] - 2026-09-12

### Added

- Choose streaming or scheduled polling in each bot's Monitoring & Timing settings. New bots prefer streaming when their account, strategy, and server support it; existing bots retain their current enrollment until a preference is saved.

### Changed

- Apply streaming preference changes during normal runtime reconciliation while preserving open deals and protecting in-flight orders. Unsupported accounts or conditions continue using polling; a streaming connection outage pauses new entries rather than switching execution engines automatically.

## [v3.41.41] - 2026-09-12

### Fixed

- Save complete repaired candle histories without duplicate timestamps, so restarted bots can restore their indicators instead of repeatedly rebuilding missing history.
- Show live streaming condition evaluations in bot indicator logs, including checks that do not trigger a trade, without letting diagnostic failures interrupt trading.

## [v3.41.40] - 2026-09-12

### Fixed

- Give the web and trading services time to start and let previous trading leases expire before watchdog recovery. Recovery restarts the application manager once and waits for both health checks, preserving intentional stops and avoiding disruptive container or unrelated-service restarts.

## [v3.41.39] - 2026-09-12

### Fixed

- Apply long/short condition tags during entry, safety-order, and take-profit evaluation, including armed take-profit checks. Bidirectional bots evaluate each side independently and honor configured short-side conditions and automatic mirroring.
- Recover streaming evaluation routes after a lease expires or a temporary renewal failure, without bypassing live-order protection. Newly enabled bots can join evaluation after recovery, and unchanged bot subscriptions also retry missing routes.
- Prevent a delayed lease-renewal response from removing a replacement route that has already recovered.

## [v3.41.38] - 2026-09-09

### Fixed

- Make transport gap gating depend on currently-active repair breaches instead of historical breaches that have already healed, so stale history does not permanently block Phase 3 acceptance. This keeps breach history visible for diagnostics without locking evidence readiness.

## [v3.41.37] - 2026-09-08

### Fixed

- Evaluate each bot with its own candle history requirements so another bot or account's longer lookback or missing timeframe cannot block a ready strategy. Restart replay uses the same snapshot selection.

- Keep shared selector and game data outside React component modules, and track reader keyboard dependencies explicitly, restoring warning-free frontend validation without changing those controls or visuals.

- Show stream activation usage errors before requiring a production runtime, while retaining all arguments when entering Distrobox.
- Separate stream readiness queries, repair loops, and acceptance counter restoration into their owning modules to restore the repository size limits without changing evaluation behavior.

- Measure the trading container as well as its launcher when checking Fedora resource usage. Container restarts or unavailable CPU/memory accounting invalidate the observation instead of producing an incomplete pass.

## [v3.41.36] - 2026-09-08

### Fixed

- Give waiting live-gap repairs and strategy history warm-up a turn even while restart gaps persist. Shared candle requests no longer hide independent histories that are waiting, and existing request limits remain enforced.

## [v3.41.35] - 2026-09-05

### Fixed

- Give queued trading-data requests a turn after four priority streaming requests so continuous history and candle traffic cannot indefinitely overtake them. Physical request spacing, serialization, and rate-limit cooldown still apply.
- Report why streaming evaluations are waiting for candle history, including missing timeframes and history counts, with diagnostic output limited to once per minute. Readiness checks remain enforced.

## [v3.41.34] - 2026-09-05

### Fixed

- Give unfinished strategy histories spare streaming request capacity after reserving current-candle, replay, and diagnostic capacity. Warm-up no longer stays at one request per minute when the configured budget has room, while shared limits and repair backoff remain enforced.

## [v3.41.33] - 2026-09-05

### Fixed

- Allow history repairs that need multiple requests to finish across successive rate-limit windows instead of being deferred indefinitely when their temporary allowance is smaller than the repair. Every request still obeys shared rate limits, and smaller batches retain priority and fairness.

## [v3.41.32] - 2026-09-05

### Fixed

- Pace streaming candle requests at the configured per-minute capacity instead of unintentionally limiting larger installations to 60 requests per minute. Shared limits, reserved capacity, and rate-limit backoff still apply.

## [v3.41.31] - 2026-09-05

### Fixed

- Apply history repairs in smaller batches so newly detected gaps do not wait behind an entire minute's request allocation.
- Continue successful repair catch-up promptly when more work is queued, preserving rate limits, failure backoff, and support for larger individual histories.

## [v3.41.30] - 2026-09-05

### Fixed

- Apply validated candle corrections to stored trading history instead of retaining overlapping raw values.
- Preserve authoritative quiet-minute fills from combined reference requests so recovered history includes those minutes.
- Refresh previously published longer-timeframe candles after source corrections while keeping newer history and checkpoint timestamps intact.

## [v3.41.29] - 2026-09-05

### Fixed

- Publish validated stream candles between small REST batches so completed references do not wait behind a full minute's request allocation.
- Recover multiple queued minutes for a market in one reference request, reducing repeated work during candle catch-up.
- Keep newer valid candles recoverable when an older missing minute prevents a combined reference window from completing.

## [v3.41.28] - 2026-09-05

### Fixed

- Stream evaluation routes resume after an expired or unavailable deferred candle is discarded, instead of remaining blocked behind it.
- Current captured candles supersede outdated replay work while preserving durable result notifications and account isolation.

## [v3.41.27] - 2026-09-04

### Fixed

- **Stale 3-minute and 5-minute stream candles catch up from live 1-minute history.** After restarts the 1-minute series stayed current while 3-minute closes lagged nearly an hour, so every snapshot was blocked and the live USDC canary stayed at zero evaluated pairs.
- Catch-up preserves existing candle history, avoids duplicate publications, and continues to block data gaps and quarantined feeds.

## [v3.41.26] - 2026-09-04

### Fixed

- **Stream evaluation no longer waits for unused BATCH candle history.** Multi-pair bots were requiring 15-minute/1-hour/4-hour lookbacks just because those sit in the REST batch set, and spread filters added another 15-minute candle demand even though spread is a live ticker. After a restart the live USDC canary had zero ready snapshots.

## [v3.41.25] - 2026-09-04

### Fixed

- **Stream sockets now subscribe to Coinbase ticker quotes on every shard's primary source.** The live USDC RSI canary needs bid/ask for its spread filter; the public sockets only subscribed trades/status/heartbeats, so every ready pair was suppressed as "live spread quote is unavailable."

## [v3.41.24] - 2026-09-04

### Fixed

- **USDC stream snapshots ignore quote-less alias tickers and reuse the USD transport bid/ask.** The live RSI canary was capturing ready pairs but suppressing every one as "live spread quote is unavailable" because a USDC ticker without best bid/ask hid the working USD quotes.

## [v3.41.23] - 2026-09-04

### Fixed

- **Live stream canaries evaluate raw candle closes without waiting for Coinbase REST confirmation.** Canonical REST still finalizes Phase 3 evidence, but execution capture no longer sits behind that queue, which had left the real USDC canary at zero evaluated pairs.

## [v3.41.22] - 2026-09-04

### Fixed

- **USDC stream snapshots reuse the USD transport ticker.** The real USDC canary requires live spread quotes; those tickers were stored only on BTC-USD, so every evaluated pair was suppressed as "live spread quote is unavailable."

## [v3.41.21] - 2026-09-04

### Fixed

- **Alias candle history is seeded after checkpoint restore.** The v3.41.19 copy ran before Redis history was loaded, so USDC canary snapshots still had only a few dozen live minutes and never evaluated.

## [v3.41.20] - 2026-09-04

### Fixed

- **Stream execution startup counts Coinbase transport products, not USD/USDC aliases, against the canonical REST budget.** Starting the real USDC canary doubled the logical universe to 354 and crashed the trader because the 240/min close budget was compared to aliases. BTC-USD and BTC-USDC share one REST transport, so they count once.

## [v3.41.19] - 2026-09-04

### Fixed

- **USD/USDC stream aliases now copy existing one-minute history onto the logical product.** Starting the real USDC canary subscribed 161 USDC pairs that only had ~20 live minutes of history, so strategy snapshots never became ready and the bot never evaluated. Alias products now reuse the already-warm USD transport candles.

## [v3.41.18] - 2026-09-04

### Fixed

- **Stream close capture no longer holds the evaluation lock while loading candle snapshots.** Workers were stuck acknowledging finished work while the next 193-product snapshot batch ran, so lagged 1-minute closes could not drain and the paper canary's durable queue climbed back toward the 2,000-per-account cap.

## [v3.41.17] - 2026-09-04

### Fixed

- **Stream evaluation drops 1-minute work that is more than one close behind the latest for that route.** The paper canary filled the 2,000-per-account durable queue with hours of leftover 1-minute closes, so workers never reached the live candle and bot 57 stayed at 0 evaluated pairs. Restored unready snapshots are acknowledged instead of being evaluated.

## [v3.41.16] - 2026-09-03

### Fixed

- **Stream evaluation no longer journals closes that are still warming.** Those incomplete snapshots were filling the 5,000-work durable queue, spamming `ShadowCaptureCapacityError`, and starving real evaluations. Capacity delays also no longer dump a full traceback on every retry.

## [v3.41.15] - 2026-08-27

### Fixed

- **Batch/stream one-minute history matches the 200-candle indicator warmup.** The old 300-candle 1m page left no room for delayed as-of snapshots under Coinbase's 300-candle REST limit, so stream evaluations stayed suppressed as warming after restart.

## [v3.41.14] - 2026-08-27

### Fixed

- **Stream execution stays on the live canary after subscription refresh.** Periodic reconcile no longer reloads every active bot (including BTC-quoted pairs) into the execution universe, which had starved paper canary evaluations.

## [v3.41.13] - 2026-08-27

### Fixed

- **Stream execution route filter test matches the live error.**

## [v3.41.12] - 2026-08-27

### Fixed

- **Stream execution only subscribes the live canary routes.** Starting execution no longer loads every active bot's pair universe, which exceeded canonical REST capacity and crashed the trader.

## [v3.41.11] - 2026-08-27

### Changed

- **Stream execution override also waives restart-recovery proof.** If you explicitly accept incomplete quantitative evidence, a fresh process start no longer blocks paper/real enablement while the 6-hour window is still filling.

## [v3.41.10] - 2026-08-27

### Fixed

- **Stream canary preflight accepts category-expanded subscriptions.** A bot can keep a short configured pair list while the stream still scans the approved-category universe; extra subscribed products no longer block enablement.

## [v3.41.9] - 2026-08-27

### Added

- **Stream evaluation now uses live Coinbase bid/ask for spread conditions.** Real bots that need spread no longer stay stuck on REST; they can take stream ownership. Missing quotes still skip that close instead of guessing.
- **Operator stream execution enablement for paper and real routes together.** `deployment/enable-stream-execution.sh` can allowlist multiple `account:bot:user` routes, including real Coinbase accounts, without waiting out the 6-hour volume window when you pass `--accept-incomplete-quantitative-evidence`.

## [v3.41.8] - 2026-08-27

### Changed

- **Stream resource review now allows 96 MiB of stream Redis keys.** The paper acceptance cohort holds about 50 MiB of candle history; the old 48 MiB ceiling failed a clean 15-minute sample by 1 MiB and would have blocked Phase 3 after a full 6-hour window.

## [v3.41.7] - 2026-08-27

### Fixed

- **Old late-trade repair holes no longer keep a pair broken forever.** If a late Coinbase trade marked a candle for content-change repair, and that candle has since aged out of stored history, the stream forgets the hole instead of retrying it for days. Thin pairs such as LSETH no longer latch the 5-minute Phase 3 repair SLA on history the bot no longer uses. This starts a fresh Phase 3 evidence cohort.

## [v3.41.6] - 2026-08-20

### Fixed

- **A planned shard reconnect no longer kills the Phase 3 window.** Gaps during an operator recovery exercise wait for a fresh repair clock after the shard is back, so a bystander pair cannot latch the 5-minute SLA. The Fedora recovery and paper-canary wrappers also keep their arguments when they re-enter zenith-box. This starts a fresh Phase 3 evidence cohort.

## [v3.41.5] - 2026-08-20

### Fixed

- **Startup gaps no longer fail the 5-minute repair SLA while restart recovery is still proving.** Thin pairs that lag behind the restart challenge wait for a fresh clock after restart credit, instead of latching Broken and killing the evidence window. This starts a fresh Phase 3 evidence cohort.

## [v3.41.4] - 2026-08-20

### Fixed

- **Stream evidence starts accruing again after restart recovery proves.** Completing the restart challenge now clears the startup-gap baseline so a successful restart is not left paused forever.

## [v3.41.3] - 2026-08-20

### Fixed

- **A schema-bump restart now arms the stream restart challenge.** Startup gaps after an incompatible snapshot no longer burn the 5-minute repair SLA, and the new cohort can actually prove restart recovery. This starts a fresh Phase 3 evidence cohort.

## [v3.41.2] - 2026-08-20

### Fixed

- **Stream close timing now matches the configured settle window.** Late Coinbase trades may arrive for 5 seconds after a minute closes; those closes no longer fail the 2-second live SLA. Reconnect repairs also no longer burn the 5-minute repair clock while a source is still reconnecting. This starts a fresh Phase 3 evidence cohort.

## [v3.41.1] - 2026-08-20

### Fixed

- **News listen recovers from a brief Microsoft speech outage.** If Edge TTS returns no audio or the service is busy, generation retries once and the player shows a recoverable error instead of sitting on a spinner. Temporary failures no longer mark articles as Broken, so you do not need a hard refresh after the service comes back. Empty articles are skipped instead of sending invalid speech requests.

## [v3.41.0] - 2026-08-13

### Added

- **ATR on Charts and deal charts.** Add Average True Range from the indicator picker (14-period Wilder default, same formula as safety-order spacing). It draws in its own pane under price on /charts, the expanded deal card, and the lightweight chart modal. TradingView deal charts also list ATR.

## [v3.40.7] - 2026-08-13

### Added

- **Spacebar pauses and resumes news audio and video** when you are not typing in a field.

### Changed

- **High-traffic modals share one close control.** About, password reset, invite, add funds, charts, logs, reports, debt ceiling, donations, add account, article preview, and news sources now use a named 44px close.

## [v3.40.6] - 2026-08-13

### Changed

- **More menus stay on a phone screen.** The video playlist, article reading queue, and account-invitations popover use the same max-width as the account switcher.
- **Invitation and Add Account close controls are labeled and easier to tap.** The header invitations bell is named too.
- **Settings theme switch no longer overflows on phones.** The row stacks, and the labels shorten to Neon / Classic on small screens.

## [v3.40.5] - 2026-08-13

### Changed

- **Account switcher menu stays on a phone screen.** The dropdown uses the same max-width as the News start-from lists.
- **News listen and source controls are easier to tap.** Skip / restart / stop in the preview TTS bar are 44px and labeled. Find Reading, Find Playing, and Reader Mode match. The Sources header button and the sources-modal close control have accessible names.

## [v3.40.4] - 2026-08-13

### Changed

- **News stays usable when one feed is slow or down.** The header and Articles/Videos tabs stay on screen while a tab loads or fails, so a stuck article fetch no longer blocks videos (and the other way around).
- **News filter and card actions are easier to tap on phones.** All / Unread / Read / Broken, Full articles, Mark all read, mark-as-read, and the open-on-source buttons are 44px. Start-from dropdowns stay inside a phone-width screen. The leftover “All News” heading under the page title is gone.
- **Icon-only top navigation now has names.** Below the 2xl breakpoint the nav is icons only; each link now has a title and accessible name (Dashboard, Bots, Positions, and the rest).

### Fixed

- **Article preview close control is labeled and large enough to tap.** The header X is named “Close preview” and matches the 44px target used elsewhere on News.

## [v3.40.3] - 2026-08-13

### Changed

- **News TTS polish.** The resume bar stacks on phones with full-width 44px actions. Voice and speed controls are shared between the preview bar and mini-player. Child voices stay out of the cycling picker. Davis, Nancy, and Tony join the US catalog. `GET /api/news/tts/voices` now returns the full catalog with an English-capable flag. Auto-play honors your enabled-voice checkboxes in the expanded player (unchecked voices are skipped; leaving them all on keeps the full English cycle).

### Fixed

- **Cached Nanami/Xiaoxiao names no longer show on English articles.** The local voice cache is sanitized on load.

## [v3.40.2] - 2026-08-13

### Fixed

- **Resuming an English article no longer keeps a native-language TTS voice.** A saved Nanami/Xiaoxiao/etc. session now falls back to an English-capable voice instead of replaying the hard-to-understand model.

## [v3.40.1] - 2026-08-13

### Changed

- **English news articles no longer cycle onto native-language TTS voices.** Auto-play and the article voice picker now use only Edge voices trained for English (`en-*`, including Indian English) or Multilingual Neural models. Japanese, Mandarin, Korean (non-multilingual), Arabic, Spanish, Hindi, and other language-specific Neural voices stay in the catalog but will not read English articles.

## [v3.40.0] - 2026-08-13

### Added

- **Volatility-adjusted safety-order spacing.** A new **Volatility Multiplier** (default 0.5) sizes the first safety order as a fraction of the pair's 14-day daily ATR. Later SOs still use Safety Order Step Scale. Targets are calculated and locked when the base order fills, so an open deal does not chase changing volatility. Price Deviation % remains the fallback when the multiplier is 0 or daily ATR is unavailable. Existing open deals keep their original static spacing. MACD / other safety-order conditions still have to fire after the price target is reached.

## [v3.39.189] - 2026-08-13

### Fixed

- **Confirmed-empty canonical retries now run in their own priority batch.** A fresh candle sharing the same close minute can no longer consume the retry's final request slot; Coinbase REST omissions reach an explicit terminal skip after three confirmed empty responses.
- **The same-minute retry-selection correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected canonical-reference queue has accrued fresh transport evidence.

## [v3.39.188] - 2026-08-13

### Fixed

- **Confirmed-empty canonical references now receive their bounded retries before newer closes.** Coinbase REST omissions can no longer remain behind a continuous stream of fresh candles; after three confirmed empty responses they become visible terminal skips that block Phase 3 promotion.
- **Transient canonical REST failures no longer consume the confirmed-empty retry budget.** Only authoritative empty responses can create a terminal skip.
- **The retry-priority correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected canonical-reference queue has accrued fresh transport evidence.

## [v3.39.187] - 2026-08-13

### Fixed

- **Repeatedly unavailable canonical Coinbase candles now become visible terminal skips after bounded retries.** A confirmed empty authoritative response can no longer consume canonical-reference capacity forever; the skipped close remains fail-closed and blocks Phase 3 promotion until the discrepancy is resolved.
- **The canonical-reference correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected fail-closed handling has accrued fresh transport evidence.

## [v3.39.186] - 2026-08-13

### Fixed

- **The guarded reconnect exercise now receives recovery credit after both targeted stream sources reconnect.** Recovery proof no longer depends on a transient per-source loss marker surviving the two-source disconnect race.
- **The recovery-credit correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after a guarded reconnect completes with the corrected proof accounting.

## [v3.39.185] - 2026-08-13

### Fixed

- **Reconnect recovery now separates new transport gaps from unavailable historical candles.** A reconnect repairs and proves its own exact live candle buckets without merging them into older delisted or unavailable history that Coinbase cannot return.
- **A second reconnect cannot hide an earlier live repair gap.** Only gaps that existed before the reconnect are diagnostic-only; a genuine unresolved live gap remains repair-SLA tracked until it clears.
- **The reconnect-gap attribution correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected recovery path completes without an SLA breach.

## [v3.39.184] - 2026-08-13

### Fixed

- **Live stream gaps now retain enough bounded repair capacity to meet the repair SLA.** Several one-, three-, and five-minute repair plans from a real reconnect no longer queue behind a one-request-per-minute lane while canonical confirmation keeps a protected reserve.
- **The live-gap repair-capacity correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected live recovery path runs without an SLA breach.

## [v3.39.183] - 2026-08-13

### Fixed

- **The guarded Phase 3 reconnect exercise now waits for proven live transport before closing a shard.** A newly started evidence cohort no longer accepts an unprovable reconnect attempt that would otherwise time out without recovery credit.

## [v3.39.182] - 2026-08-13

### Fixed

- **Unavailable historical candles no longer block Phase 3 transport recovery proof.** Gaps that already exist before a fresh evidence cohort's sockets are ready remain visible for diagnostics and repair, but do not receive a new repair-SLA clock.
- **A repaired-and-recurring gap still fails closed.** Once an inherited gap clears, any later recurrence is treated as a new live transport failure and is subject to the normal repair SLA.
- **The inherited-gap accounting correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected recovery proof completes without an SLA breach.

## [v3.39.181] - 2026-08-13

### Fixed

- **The guarded Phase 3 reconnect exercise now receives bounded repair capacity without starving fresh canonical confirmation.** Its temporary repair reserve clears the exercised shard’s live gaps within the repair SLA while the canonical lane retains the remaining coordinated REST capacity.
- **The reconnect-recovery correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after the corrected recovery path completes without an SLA breach.

## [v3.39.180] - 2026-08-13

### Fixed

- **Phase 3 canonical close confirmation no longer requires an unrelated prior quiet minute.** When Coinbase returns the exact requested one-minute candle, it now finalizes normally instead of being rejected because unavailable historical continuity could not be synthesized.
- **The confirmation-path correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after exact canonical confirmation works independently of unavailable prior history.

## [v3.39.179] - 2026-08-12

### Changed

- **Phase 3 stream health now separates canonical close deferrals by cause.** Operators can distinguish bounded-capacity selection, REST failures, and canonical responses missing the exact requested candle without changing evidence requirements or resetting the active cohort.

## [v3.39.178] - 2026-08-12

### Fixed

- **Active live candle repairs no longer disable canonical close finalization.** Repairs retain their bounded priority while the remaining coordinated REST capacity continues finalizing fresh canonical one-minute closes required for Phase 3 evidence.
- **The live-repair capacity correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only after canonical transport capacity remains available throughout fail-closed live-gap repair.

## [v3.39.177] - 2026-08-12

### Fixed

- **Canonical close recovery now prioritizes newly publishable candles over older unavailable history.** Deferred exact-candle retries remain fail-closed, but no longer consume every canonical REST slot before fresh trade-bearing closes can be finalized.
- **Stream health now reports canonical finalizer queue progress.** Operators can distinguish queued, ready, attempted, finalized, deferred, and REST-requested canonical closes while Phase 3 evidence accrues.
- **The canonical scheduling correction starts a fresh Phase 3 evidence cohort.** Phase 4 readiness is measured only from the fair, productive canonical finalization path.

## [v3.39.176] - 2026-08-12

### Fixed

- **Phase 3 product coverage now counts finalized canonical closes.** Live expected-close telemetry can no longer make incomplete canonical transport evidence appear ready; the corrected metric persists across safe service restarts.
- **The canonical-coverage correction starts a fresh acceptance cohort.** Earlier evidence without per-product finalization accounting is discarded before Phase 4 promotion is evaluated.

## [v3.39.175] - 2026-08-12

### Fixed

- **The Phase 3 recovery-capacity correction starts a fresh acceptance cohort.** Earlier repair-SLA breaches from the pre-fix recovery scheduler are discarded, so Phase 4 readiness is measured only from the corrected bounded transport recovery.

## [v3.39.174] - 2026-08-12

### Fixed

- **Phase 3 restart recovery now preserves canonical close capacity while prioritizing bounded transport repairs.** Fresh one-minute evidence continues during recovery, and unavailable strategy history cannot consume recovery priority or delay transport acceptance.

## [v3.39.173] - 2026-08-12

### Fixed
- **Multi-timeframe indicator checks now retain only their own prior values.** Shadow evaluation no longer duplicates every timeframe's cached indicators into each crossing snapshot, preventing bounded decision-state overflows while preserving per-timeframe crossing behavior.

## [v3.39.172] - 2026-08-12

### Fixed
- **Phase 3 canonical stream evidence no longer pauses for unavailable strategy history.** Strategy warmup and delisted-history diagnostics remain visible, while only restart-recovery proof can pause the transport cohort that determines Phase 4 readiness.

## [v3.39.171] - 2026-08-12

### Fixed
- **Phase 3 acceptance now uses the canonical stream tracker’s published evidence targets.** Shared REST repair capacity can no longer inflate the finalization, parity, and decision sample requirements beyond the canonical lane’s achievable six-hour capacity.

## [v3.39.170] - 2026-08-12

### Fixed
- **Active managed-restart gaps now retry at the bounded repair cadence after a transient REST error.** They no longer inherit exponential background-history backoff that can exceed the restart repair window.
- **The restart-retry correction starts a fresh Phase 3 evidence generation.** Earlier evidence that recorded pre-fix repair-SLA breaches is discarded automatically.

## [v3.39.169] - 2026-08-12

### Fixed
- **Active managed-restart repairs now run ahead of unrelated live and history repair work.** The bounded restart backlog receives the repair batch's first claim while recovery is pending, so it cannot be starved by unavailable noncanonical history.
- **The restart-priority correction starts a fresh Phase 3 evidence generation.** The prior managed-restart cohort recorded repair-SLA breaches and is discarded automatically.

## [v3.39.168] - 2026-08-12

### Fixed
- **A managed restart now temporarily prioritizes its bounded canonical gap repairs.** Restart recovery can finish within the Phase 3 repair window instead of being throttled behind background history work; ordinary post-recovery background repair remains rate-limited.
- **The restart-recovery capacity correction starts a new Phase 3 evidence generation.** Samples from the prior under-provisioned recovery boundary are discarded automatically.

## [v3.39.167] - 2026-08-12

### Fixed
- **A delayed first live trade now carries its exact startup-quarantined minute into the fresh Phase 3 baseline.** The intentionally discarded partial startup candle can no longer reappear as a live restart gap after its socket is active; later reconnect gaps remain fail-closed.
- **The delayed-first-live startup correction starts a new Phase 3 evidence generation.** Samples affected by the prior startup classification are discarded automatically.

## [v3.39.166] - 2026-08-12

### Changed
- **Release instructions now identify `fedora.local` and its `zenith-box` Distrobox as production.** Deployment and recovery guidance no longer points operators to retired Lightsail infrastructure.

### Fixed
- **Fresh Phase 3 cohorts now wait only for their own startup restart buckets to settle before evidence begins.** Delayed startup quarantine can no longer turn into a later live transport failure, while unavailable strategy history stays observational.
- **The startup-quarantine materialization correction starts a new Phase 3 evidence generation.** Existing samples from the affected startup boundary are discarded automatically.

### Changed
- **Canonical stream Phase 3 acceptance no longer waits for unavailable strategy decision history.** Candle transport, canonical REST parity, recovery, and resource gates can close independently; shadow decision evidence remains visible and continues to fail closed before any later execution admission.
- **Phase 3 status now separates blocking transport failures from observational strategy diagnostics.** Missing strategy decision history remains visible without being presented as a canonical-stream promotion blocker.

### Fixed
- **Fresh Phase 3 cohorts now collect exact restart buckets across every initial stream socket before evidence begins.** Delayed socket startup cannot turn inherited restart bookkeeping into a live blocker; any post-startup transport gap still fails closed.
- **The all-socket startup-baseline correction starts a new Phase 3 evidence generation.** Unavailable strategy history stays observational and does not delay canonical transport acceptance.
- **The bounded reconnect exercise now evaluates the same scoped transport cohort shown by Phase 3 acceptance.** Unavailable or non-cohort history can no longer veto a clean recovery proof; live cohort gaps still fail closed.
- **The recovery-proof scope correction starts a new Phase 3 evidence generation.** The fresh cohort remains independent of unavailable strategy history.
- **Fresh Phase 3 cohorts now wait for initial stream subscriptions before sealing their restart baseline.** Delayed startup subscriptions no longer create stale restart gaps after the cohort begins, while later transport failures continue to block promotion.
- **The delayed-subscription restart-baseline correction starts a new Phase 3 evidence generation.** Unavailable strategy history remains observational and cannot delay canonical transport acceptance.
- **Fresh Phase 3 cohorts now baseline restart backlog after pipeline restoration.** Only the exact restart buckets already present at startup are excluded; any later or expanded transport gap still blocks promotion.
- **The post-restore restart-baseline correction starts a new Phase 3 evidence generation.** Stale restart backlog cannot delay the current production cohort or make unavailable history a Phase 3 blocker.
- **A fresh Phase 3 cohort now ignores only the exact restart backlog that predates it.** Old restart-only buckets no longer block a newly corrected transport cohort, while any later or expanded bucket remains fail-closed.
- **The corrected fresh-cohort boundary begins a new Phase 3 evidence generation.** Counters from a generation that inherited old restart backlog are discarded automatically.
- **Proven restart-only gaps no longer reappear as active Phase 3 degradation.** Once the dedicated restart boundary closes successfully, historical restart catch-up stays observational while any newly expanded live gap still fails closed.
- **The corrected restart-accounting boundary begins a fresh Phase 3 evidence generation.** Cohort samples collected while settled restart gaps still reduced availability are discarded automatically.
- **Restart-only candle catch-up can no longer starve canonical Phase 3 close evidence.** Only active live transport gaps receive the full repair budget; restart recovery and unavailable history remain in the bounded background lane.
- **The corrected restart-repair budget begins a fresh Phase 3 evidence generation.** Samples collected while canonical close finalization had no budget are discarded automatically.
- **Stream-health publishing now reports the canonical-close REST lane correctly.** The new background-history budget split no longer causes health telemetry publication to fail.
- **Trader startup no longer waits for unavailable strategy-history warm-up.** Only active transport gaps are repaired before the trader role serves health checks; sparse indicator history now progresses through a bounded background lane.
- **Canonical close evidence keeps a dedicated 43-request-per-minute lane.** The remaining shared capacity is explicitly bounded for background history repair, parity diagnostics, and Exchange replay without exceeding Coinbase's 48-request-per-minute ceiling.
- **Phase 3 canonical-close evidence now has its own bounded Coinbase REST lane.** Strategy-history warm-up and optional parity diagnostics can no longer consume the authoritative close-finalization capacity; live gap repair and Exchange replay remain within the shared rate ceiling.
- **Phase 3 evidence volume now uses the canonical lane's actual capacity.** A fresh evidence cohort is required so acceptance cannot rely on samples collected while canonical finalization was incorrectly throttled through diagnostics.
- **A completed restart-recovery proof now advances every product to the next full evidence minute.** Delayed startup trades from a partial recovery minute can no longer become permanent missing-close penalties, while the first clean minute continues normal evidence collection.
- **The corrected restart accounting begins a fresh Phase 3 evidence generation.** Existing snapshots that could retain pre-fix startup misses are rejected automatically instead of being carried into the corrected cohort.
- **Coinbase startup snapshots no longer create acceptance-close obligations.** Only live trades can enter the Phase 3 availability cohort, matching the candle pipeline and preventing replayed snapshot data from appearing as missing candles.
- **The snapshot-filter correction begins a fresh Phase 3 evidence generation.** Previously persisted counters cannot carry snapshot-only misses into the corrected cohort.
- **Partial first-live minutes quarantined by the candle pipeline no longer create acceptance-close obligations.** Phase 3 now counts only trades admitted to raw candle construction, preventing intentionally discarded startup buckets from appearing as missing candles.
- **The startup-quarantine handoff correction begins a fresh Phase 3 evidence generation.** The corrected live-only cohort does not reuse counters created before the pipeline and acceptance paths were aligned.
- **A startup bucket quarantined by either duplicate source is now excluded from acceptance across both feeds.** The second feed can no longer reintroduce an intentionally discarded partial minute as a missing-close obligation.
- **The cross-source startup-quarantine correction begins a fresh Phase 3 evidence generation.** Counters from the preceding duplicate-source cohort are not reused.
- **Alternate-covered first live trades now end startup classification immediately.** A later source reconnect can no longer relabel an already-covered product minute as a new startup repair gap.
- **The alternate-covered startup correction begins a fresh Phase 3 evidence generation.** Existing counters and recovery attribution from the repeated-boundary cohort are rejected automatically.

## [v3.39.137] - 2026-08-12

### Fixed
- **Phase 3 now aligns parity and decision evidence with the actual evidence-ready time.** A normal post-startup warm-up no longer makes correctly aligned evidence look like a different generation, while genuinely mismatched evidence remains blocked.

## [v3.39.136] - 2026-08-12

### Fixed
- **Phase 3 canonical-stream evidence no longer waits for a bot's full indicator-history depth.** It now requires the same two settled one-minute candles used by canonical REST finalization, while strategy evaluation and trading remain blocked until their complete history is available.
- **The corrected readiness boundary starts a fresh Phase 3 evidence cohort.** Evidence collected while canonical transport readiness was coupled to sparse long-history repairs cannot be reused for promotion.

## [v3.39.135] - 2026-08-12

### Fixed
- **Canonical stream candles now wait two minutes for Coinbase publication to settle.** This avoids comparing or using provisional one-minute REST candles that Coinbase may still revise shortly after close.
- **The updated canonical timing starts a fresh Phase 3 evidence cohort.** Earlier parity and decision samples collected against provisional references cannot be reused for promotion.

## [v3.39.134] - 2026-08-12

### Fixed
- **Restored market-stream parity now resumes from the same ready-to-measure boundary as acceptance and decision evidence.** The new evidence generation discards the earlier timestamp-mismatched snapshot and starts a clean one-minute cohort.

## [v3.39.133] - 2026-08-12

### Fixed
- **Market-stream decision parity now starts when the one-minute evidence cohort is ready.** Decision, candle-parity, and acceptance samples use the same clean readiness boundary after startup or recovery.

## [v3.39.132] - 2026-08-12

### Fixed
- **Market-stream Phase 3 evidence no longer waits for unavailable higher-timeframe history.** Acceptance and live REST parity now measure the authoritative one-minute cohort, while newly listed or sparse-history assets remain independently blocked from indicator evaluation and trading until their full strategy history is available.

## [v3.39.131] - 2026-08-12

### Fixed
- **Market-stream acceptance evidence now matches the configured Coinbase REST capacity.** The six-hour gate keeps its 3,000-sample minimum but no longer demands more canonical closes than the finalizer can physically request.
- **Production candle parity now measures only authoritative one-minute closes.** Derived timeframes remain covered by deterministic rollup tests instead of inflating the live REST-evidence requirement.
- **Partially observed reconnect minutes can no longer count as valid alternate-feed coverage.** A source must have been live before the candle bucket began, preventing partial trade volume from contaminating canonical parity evidence.
- **New stream evidence generations discard stale acceptance and parity snapshots.** The corrected partial-minute and capacity rules always begin a clean, fail-closed production cohort.

## [v3.39.130] - 2026-08-11

### Fixed
- **USDC and USDT bots now check the matching quote-currency balance before opening a trade.** An unrelated USD balance can no longer block a funded stablecoin bot.

## [v3.39.129] - 2026-08-11

### Fixed
- **USDC bot budget status now uses the account's USDC-market balance.** Bots no longer show false insufficient-funds warnings or inflated utilization when USD and USDC balances differ.

## [v3.39.128] - 2026-08-11

### Fixed
- **Market-stream parity telemetry now includes the bounded raw and canonical candle values behind a mismatch.** Operators can diagnose price or volume differences without relying on field names alone.
- **Long-starved active bots are scheduled first.** Newly re-enabled bots can begin scanning before less-stale paper workloads consume the monitor wave.

## [v3.39.127] - 2026-08-11

### Fixed
- **Market-stream candles no longer use partial Coinbase subscription snapshots.** Only live trade updates can form raw candles, preventing snapshot-only price and volume mismatches from quarantining otherwise healthy pairs.
- **Stream telemetry retries and entry authorization renewals recover promptly.** Retried telemetry does not wait through an extra debounce, and active entry attempts refresh their authorization immediately before continuing on schedule.

## [v3.39.126] - 2026-08-11

### Fixed
- **Market-stream repairs now recognize Coinbase-confirmed empty buckets.** A late update can no longer leave a synthetic no-trade candle in an endless repair loop, while real candle discrepancies remain blocked for authoritative reconciliation.

## [v3.39.125] - 2026-08-11

### Fixed
- **Cancelled pair checks no longer interrupt the rest of a bot scan.** ZenithGrid records the cancellation and continues collecting results from the pairs that finished normally.

## [v3.39.124] - 2026-08-11

### Fixed
- **Unavailable ticker prices now skip a delisted pair safely.** Bot processing no longer raises an exception when both candles and the fallback ticker lack a valid price.

## [v3.39.123] - 2026-08-10

### Fixed
- **Market-stream acceptance no longer records false repair-SLA failures during startup history warm-up.** Repair timing begins only after a series is history-ready, while real live gaps continue to block promotion. Existing v7 snapshots are reset to start a clean corrected evidence window.

## [v3.39.122] - 2026-08-10

### Fixed
- **Market-stream acceptance now begins a fresh evidence window after restoring public trade updates.** Snapshots from the previously silent public-feed generation are rejected, so only live post-fix candles can qualify the next phase.

## [v3.39.121] - 2026-08-10

### Fixed
- **Coinbase public trade subscriptions now receive live updates again.** ZenithGrid no longer attaches an account JWT to public market-data channels, which had left the stream receiving heartbeats but not the live trades needed for accurate candle reconciliation.

## [v3.39.120] - 2026-08-10

### Fixed
- **An unavailable old REST candle no longer blocks canonical stream evidence behind it.** The finalizer now continues reconciling later ready closes within its existing Coinbase request allowance, while retaining the unavailable candle for retry.

## [v3.39.119] - 2026-08-10

### Fixed
- **Canonical stream acceptance now starts a fresh production cohort after the finalizer retry change.** Older snapshots containing terminal close skips are rejected instead of blocking the corrected release's evidence window.

## [v3.39.118] - 2026-08-10

### Fixed
- **Production stream acceptance commands now load the Fedora runtime environment.** Operators can run the documented gate and resource checks with the same configuration as the Distrobox-managed service.

## [v3.39.117] - 2026-08-10

### Changed
- **Production guidance now identifies Fedora as the live deployment environment.** Release, health, observability, and rollback instructions use the `zenith-box` Distrobox and its `zenithgrid-local.service` manager instead of the retired Lightsail host.

## [v3.39.116] - 2026-08-10

### Fixed
- **Canonical stream closes now retry when the shared Coinbase REST budget is temporarily allocated elsewhere.** A close is retained for authoritative reconciliation instead of being discarded during history warm-up, so an avoidable allocation delay cannot fail the production-evidence cohort.

## [v3.39.115] - 2026-08-10

### Changed
- **Streaming now treats Coinbase Advanced Trade updates as market triggers, not canonical OHLCV.** Every trade-bearing one-minute close is reconciled with Coinbase's REST candle before it can reach shadow or execution evaluation; slower candles are derived from that canonical one-minute history.
- **Canonical close capacity is explicitly fenced at 48 Coinbase requests per minute.** Execution refuses to arm if the exact eligible product universe exceeds the post-replay canonical capacity.

### Fixed
- **Raw WebSocket divergence no longer blocks a safe canonical-close rollout.** It remains observable in parity telemetry, while promotion now requires sufficient finalized canonical closes and zero terminal canonical skips.

## [v3.39.114] - 2026-08-09

### Fixed
- **Streaming now keeps the current-minute trades included in Coinbase's subscription snapshot.** The first candle after a socket or product subscription no longer drops already-published trades before canonical REST reconciliation and shadow evaluation.

## [v3.39.113] - 2026-08-09

### Fixed
- **Coinbase market-data sockets now authenticate every initial and incremental subscription.** The stream uses the configured real Coinbase credential to receive the complete Advanced Trade feed, preventing missing WebSocket trades from corrupting raw candle parity while remaining shadow-only.

## [v3.39.112] - 2026-08-09

### Fixed
- **Canonical stream-close checks now wait for Coinbase's publication grace period.** Shadow evaluation and parity compare each settled WebSocket candle only after the matching REST candle has time to become final, eliminating premature false divergence.

## [v3.39.111] - 2026-08-09

### Fixed
- **Advanced Trade stream IDs no longer trigger Exchange-only replay repairs.** The stream now relies on its native sequence continuity while preserving exact replay protection for the legacy Exchange protocol, preventing false gaps from starving candle-history warm-up.

## [v3.39.110] - 2026-08-09

### Fixed
- **Startup repair no longer resets an acceptance window that has not started.** Sparse-market recovery remains fail-closed while unaffected streaming evidence can complete warm-up.

## [v3.39.109] - 2026-08-09

### Fixed
- **Advanced Trade stream connections now subscribe to Coinbase heartbeats.** Stream freshness and acceptance monitoring can verify active sockets even during quiet market intervals.

## [v3.39.108] - 2026-08-09

### Fixed
- **Advanced Trade stream subscriptions now use Coinbase's required channel format.** Every market-data socket receives live `market_trades` messages instead of unrecognized legacy subscription responses.

## [v3.39.107] - 2026-08-09

### Fixed
- **Streaming now uses Coinbase Advanced Trade's public market-trades feed.** The legacy Exchange feed could omit trades, causing raw candles to diverge from Coinbase's canonical candle history.
- **Advanced Trade startup history cannot create false gap evidence.** Historical snapshot trades neither seed continuity watermarks nor quarantine old candle minutes; only an uncovered snapshot from the currently observed minute remains fail-closed until repair.

## [v3.39.106] - 2026-08-09

### Fixed
- **Snapshot safety now requires a genuinely live alternate trade source.** Subscription acknowledgements and snapshot messages cannot bypass exact-minute quarantine, and removed products discard stale live-source proof.

## [v3.39.105] - 2026-08-09

### Fixed
- **Redundant market-data sources no longer crash while checking alternate coverage.** Snapshot handling now calls the source-aware health API correctly, keeping both WebSocket sources connected and preserving the fail-closed candle path.

## [v3.39.104] - 2026-08-09

### Fixed
- **Snapshot quarantine now discards the exact partial raw candle already in progress.** A later complete minute for the same market remains live, while the affected minute stays fail-closed until authoritative repair completes.

## [v3.39.103] - 2026-08-09

### Fixed
- **Exchange subscription snapshots can no longer create partial one-minute candles.** An uncovered `last_match` snapshot now quarantines that exact minute until canonical repair confirms it, while a concurrently confirmed alternate source keeps the product live.

## [v3.39.102] - 2026-08-09

### Fixed
- **Streaming candle parity now waits briefly for late Exchange trades without missing the close-SLA measurement.** The initial WebSocket snapshot still proves timely delivery, while a bounded settled raw candle becomes the only input to canonical REST comparison and shadow evaluation.
- **Canonical close sampling now uses the live parity allocation.** It can collect the required evidence rate without borrowing repair capacity or exceeding the shared Coinbase request budget.

## [v3.39.101] - 2026-08-09

### Fixed
- **Canonical stream-close sampling now respects the backfill batch ceiling.** A high parity rate setting can no longer exceed the shared Coinbase backfill limit; unavailable canonical closes remain fail-closed instead of repeatedly logging errors.

## [v3.39.100] - 2026-08-09

### Fixed
- **Streaming decisions now wait for a bounded canonical REST close.** WebSocket closes still prove the two-second close SLA immediately, while parity and shadow evaluation use the matching canonical Coinbase candle.
- **Parity now records the real WebSocket-versus-REST comparison from the canonicalization request.** This avoids duplicate REST traffic and prevents an unverified or unsampled close from reaching shadow decisions.

## [v3.39.99] - 2026-08-09

### Fixed
- **Stream resource review now reserves the memory required by the bounded production candle cache.** The Redis ceiling is 48 MiB, covering the active daily-rollup histories while preserving a hard cache limit and all other resource checks.

## [v3.39.98] - 2026-08-09

### Fixed
- **The stream resource acceptance check now supports Fedora's Distrobox production service.** It samples the active user unit, verifies both web and trader health endpoints, and retains fail-closed detection for mixed legacy and local service layouts.

## [v3.39.97] - 2026-08-09

### Fixed
- **Streaming now verifies raw Exchange trade-ID jumps before accepting a later trade.** A missing intermediate trade is replayed through the normal candle path only when the bounded Exchange response proves the complete range; otherwise the product remains quarantined without retry storms.

## [v3.39.96] - 2026-08-09

### Fixed
- **Heartbeat-proven Exchange stream gaps now replay the exact missing trades before candle processing resumes.** Replay is bounded, paginated, and verified end-to-end; an incomplete response quarantines the affected product instead of advancing its watermark.
- **Streaming recovery now reserves capacity inside the shared REST safety budget.** Repair, parity, and exceptional trade replay remain globally rate-limited and observable.
- **Fedora production no longer carries a stale warm-standby startup block.** The active Distrobox deployment can start the guarded stream normally.

## [v3.39.95] - 2026-08-09

### Fixed
- **Heartbeat-detected stream gaps now stay fail-closed until their missing trades are recovered.** A newer heartbeat can no longer silently advance a source watermark past trades that the stream did not observe.

## [v3.39.94] - 2026-08-09

### Fixed
- **Streaming closes now retain their low-latency WebSocket path.** REST remains the bounded repair and parity authority when a continuity fault is detected, rather than serially delaying every candle beyond the two-second streaming SLA.

## [v3.39.93] - 2026-08-09

### Fixed
- **Streaming now releases each REST-confirmed candle batch without waiting behind unrelated pending timeframes.** Canonical close evidence advances within the bounded request budget while any still-unverified close remains fail-closed and retries normally.

## [v3.39.92] - 2026-08-09

### Fixed
- **Streaming strategy evaluation now dispatches only canonical Coinbase REST-confirmed candles.** The WebSocket stream still detects candle boundaries immediately, but a bounded finalizer replaces each closed stream estimate with its exact REST candle before parity, shadow evaluation, or any future canary decision can use it.
- **Unavailable canonical references now back off and remain fail-closed.** A transient REST gap cannot cause retry storms or allow an unverified stream candle into the evaluation path.

## [v3.39.91] - 2026-08-09

### Fixed
- **Streaming now detects a source that misses its product's latest Coinbase Exchange trade.** Per-product heartbeat trade IDs trigger the existing bounded candle repair before an incomplete candle can reach parity or paper-canary execution.
- **Shadow decision comparisons now accept a valid boundary-sized indicator payload.** The decision fingerprint reserves bounded metadata space around the established 4 KiB indicator-state limit, preventing valid shadow evaluations from failing solely because of fingerprint framing.

## [v3.39.90] - 2026-08-09

### Fixed
- **Streaming candles now use Coinbase Exchange's complete `matches` feed.** The previous Advanced Trade trade stream could omit valid trades, preventing reliable OHLCV parity; Exchange feed candles now reconcile with Coinbase's canonical REST candles.
- **Exchange feed sequence values no longer cause false reconnect recovery.** The feed's global sequence counter is not contiguous for filtered subscriptions, so continuity remains protected by redundant source coverage and candle/parity gates instead.

## [v3.39.89] - 2026-08-09

### Fixed
- **Streaming parity evidence now begins at the verified readiness timestamp.** Warm-up comparisons can no longer share a generation with the clean acceptance cohort.

## [v3.39.88] - 2026-08-09

### Fixed
- **Streaming parity now selects the exact REST candle from a preceding two-bucket reference window.** Sparse Coinbase responses can no longer compare a stream candle with an adjacent REST bucket.
- **A late-trade repair now restarts the shared acceptance and parity evidence cohort.** A repaired candle cannot leave a completed provisional comparison in the paper-canary gate.

## [v3.39.87] - 2026-08-09

### Fixed
- **Streaming now gives late Coinbase market-trade batches a 1.5-second canonical-close grace and sweeps every 100 ms.** The tighter sub-two-second fallback avoids prematurely publishing candles while reporting the actual residual source-delay margin for production verification.

## [v3.39.86] - 2026-08-09

### Fixed
- **Streaming now preserves ordinary end-of-minute trade tails without compromising the two-second close target.** A one-second grace and independent quarter-second close sweep publish candles even when no boundary WebSocket message arrives.

## [v3.39.85] - 2026-08-09

### Fixed
- **Shadow-stream parity and decision evidence now begin only after the complete cohort has warmed.** Initial backfill gaps and any parity request still in flight at readiness cannot dilute the six-hour acceptance sample; later pauses and restart recovery retain the established evidence generation.

## [v3.39.84] - 2026-08-09

### Fixed
- **Controlled stream reconnects no longer turn quarantined partial buckets into false missed-close evidence.** Recovery proof now excludes only the disconnected shard’s incomplete buckets until both sources and history are healthy again.

## [v3.39.83] - 2026-08-09

### Fixed
- **Streaming now closes canonical candles immediately while acceptance waits through the two-second SLA before declaring them missing.** This preserves strict timeliness measurement without turning normal close scheduling into false availability failures.

## [v3.39.82] - 2026-08-09

### Fixed
- **Streaming candle close grace now defaults to one second, matching the documented Phase 3 timing contract.** Fresh shadow evidence can measure the required two-second close SLA instead of inheriting a 30-second fallback.

## [v3.39.81] - 2026-08-09

### Fixed
- **Stream recovery regression coverage now mirrors the current acceptance-evidence schema.** Future checks exercise the same production gate used by the trader.

## [v3.39.80] - 2026-08-09

### Fixed
- **Fedora recovery exercises now create their trader-verifiable authority file with the required root ownership.** The guarded reconnect proof runs without changing service or execution ownership.

## [v3.39.79] - 2026-08-09

### Fixed
- **Stream recovery exercises now accept the current acceptance-evidence schema.** Required reconnect proof no longer fails solely because the production telemetry format advanced.

## [v3.39.78] - 2026-08-09

### Fixed
- **Fedora stream-operation checks now stay quiet when probing legacy system-service fallbacks.** The active user-service topology remains selected and validated without misleading container systemd warnings.

## [v3.39.77] - 2026-08-09

### Fixed
- **Fedora Distrobox stream tools now manage the live `zenithgrid-local.service` correctly.** Recovery, paper-canary activation, and rollback self-enter `zenith-box` when needed and retain explicit topology, health, tag, and fail-closed ownership checks.

## [v3.39.76] - 2026-08-09

### Fixed
- **Fedora production can now run the guarded stream recovery, paper-canary, and rollback tools.** Their root, tagged-checkout, health, exact-route, and fail-closed checks remain mandatory; only the obsolete warm-standby hostname rejection was removed.

## [v3.39.75] - 2026-08-09

### Changed
- **Streaming acceptance evidence now scales to the exact paper-canary cohort instead of unreachable full-fleet totals.** It still requires a six-hour window, 95% product breadth with 30 trade-bearing minutes per covered product, 99.9% availability/latency/parity/decision matches, full required-series validation, and zero quarantined series.

## [v3.39.74] - 2026-08-09

### Fixed
- **Streaming acceptance can now prove one exact paper-canary route without unrelated paper bots and illiquid markets consuming its repair, parity, or decision-evidence budget.** The route remains shadow-only and account-scoped; every other bot stays under the existing REST owner.

## [v3.39.73] - 2026-08-09

### Fixed
- **Streaming restart recovery now ignores historical trade updates that arrived before the new process began observing the feed.** Startup REST recovery remains authoritative for that interval, while genuinely late live updates after observation still fail closed and trigger repair.

## [v3.39.72] - 2026-08-09

### Fixed
- **Streaming candle parity can now fetch both pages required for an authoritative reference candle.** This prevents valid quiet or sparse markets from being rejected solely because their reference requires a coarse-history seed alongside the target page.

## [v3.39.71] - 2026-08-09

### Fixed
- **Fedora’s local production service now explicitly stops both Distrobox web and trader processes before restart.** This prevents orphaned listeners, duplicate trading-leader contention, and accidental evidence-window resets during a controlled deploy.

## [v3.39.70] - 2026-08-09

### Fixed
- **Streaming now rejects every Coinbase subscription snapshot without creating a second repair cohort during a healthy redundant-source reconnect.** Initial startup and genuine source-loss boundaries remain quarantined for authoritative recovery, so partial snapshot data cannot be traded or counted as parity evidence.

## [v3.39.69] - 2026-08-09

### Fixed
- **Restored the proven stream snapshot handling after the new startup-boundary quarantine caused a late-update backlog.** Shadow execution remains disabled while the safer replacement is investigated.

## [v3.39.67] - 2026-08-08

### Fixed
- **Streaming startup now discards expired Coinbase snapshot records before they enter the shared candle-ingestion lock.** Current-minute snapshot trades still build candles, while historical replay no longer delays live updates past their close deadline.

## [v3.39.66] - 2026-08-08

### Fixed
- **Reverted the parallel streaming-start experiment after it created an ingestion backlog.** The service returns to the proven serialized startup behavior while the remaining subscription-boundary defect is redesigned under shadow-only validation.

## [v3.39.64] - 2026-08-08

### Fixed
- **Streaming candles now retain real Coinbase snapshot trades that still belong to an open minute.** Historical replay remains excluded, but a snapshot can no longer discard valid current-minute volume or reserve its trade ID before redundant live updates arrive.

## [v3.39.63] - 2026-08-08

### Fixed
- **Streaming restart recovery now identifies replayed trades by their actual event time.** Valid trades from before a service restart no longer count as live repair-SLA failures merely because their candle closes after the process returns; genuinely late post-restart trades remain fail-closed and repairable.

## [v3.39.62] - 2026-08-08

### Fixed
- **Streaming subscriptions return to the stable 12-shard default.** The 32-shard experiment created too many concurrent Coinbase feeds and caused avoidable secondary-source disconnects; redundant market-trade ingestion remains enabled while the underlying candle-timing fix continues in shadow mode.

## [v3.39.61] - 2026-08-08

### Fixed
- **Streaming market data now spreads products across 32 Coinbase connections by default.** This keeps each redundant trade subscription small enough to avoid Coinbase’s observed multi-product delivery batching, so valid trades are less likely to arrive after a candle’s close deadline.

## [v3.39.60] - 2026-08-08

### Fixed
- **Streaming candle ingestion no longer subscribes to Coinbase ticker updates that it never uses.** Trade feeds remain redundant and product-status updates continue normally, while removing avoidable websocket work that delayed trade processing and caused incomplete first-pass candles.

## [v3.39.59] - 2026-08-08

### Fixed
- **Streaming candles now allow Coinbase trade messages up to 30 seconds to arrive before closing a minute.** This prevents valid delayed trades from being excluded from first-pass OHLCV candles and reduces avoidable REST repair while retaining fail-closed repair for anything later.

## [v3.39.58] - 2026-08-08

### Changed
- **Streaming parity telemetry now records the latest sampled bucket, mismatched fields, and bounded reference error for each series.** This keeps the production gate fail-closed while making a live mismatch directly diagnosable without retaining unbounded candle or account data.

## [v3.39.57] - 2026-08-08

### Fixed
- **Parity evidence no longer counts a provisional stream candle after a late trade has already sent that bucket to authoritative repair.** The comparison is discarded before it reaches Coinbase, and the first reference read now waits through Coinbase's 30-second candle-publication window. Genuine unmatched candles still quarantine normally; repair limits, close-latency accounting, account scope, and shadow-only execution remain unchanged.

## [v3.39.56] - 2026-08-08

### Fixed
- **Concurrent normal price lookups now share a single Coinbase ticker request.** When several bot evaluations need the same uncached product price at once, they now await one protected request rather than building duplicate work behind the public request limiter. Missing-product caching, price validation, global request limits, account scope, and streaming repair priority remain unchanged.

## [v3.39.55] - 2026-08-08

### Fixed
- **Streaming parity evidence now survives ordinary subscription-cohort changes across a healthy restart.** Previously a pair being added or removed caused parity’s restore check to discard every accumulated comparison total, even when the acceptance generation and most tracked pairs were unchanged. The retained overlap now restores safely, while newly added pairs remain quarantined until independently verified.

## [v3.39.54] - 2026-08-08

### Fixed
- **Streaming candle repair and parity checks now take the next public Coinbase API slot ahead of queued routine price requests.** A request already in flight still completes normally and every request remains globally rate-limited, but time-sensitive stream recovery work is no longer trapped behind an existing backlog of ordinary callers. This prevents repair SLA breaches and stalled acceptance evidence under normal bot-monitor load.

## [v3.39.53] - 2026-08-08

### Fixed
- **Streaming parity evidence now survives a healthy restart while the full production cohort is still being sampled.** A fresh snapshot can safely restore comparisons already made for the subset of pairs that has produced candles, while untouched pairs remain quarantined until they are independently verified. Previously the restore path required all configured pairs to appear in the snapshot, causing early-but-valid parity totals to be discarded after a restart.

## [v3.39.52] - 2026-08-08

### Fixed
- **A healthy streaming-service restart no longer erases already-valid acceptance evidence.** The acceptance tracker now restores its verified generation, availability/on-time samples, and prior recovery proofs from a fresh durable snapshot. It still fails closed: unfinished pre-restart samples are discarded, time while the service is restarting never counts, and collection remains paused until a newly streamed candle proves post-restart continuity.

## [v3.39.51] - 2026-08-08

### Fixed
- **Streaming acceptance can now make parity progress while other candle histories finish warming.** Repair work still receives most of the bounded Coinbase REST budget during warm-up, but ready series now retain a reserved share for REST parity checks instead of waiting behind every remaining repair. This prevents a long-lived repair backlog from indefinitely blocking the evidence required before the paper-stream canary, while preserving fail-closed repair behavior and REST execution ownership.

## [v3.39.50] - 2026-07-30

### Fixed
- **Missing news article thumbnails after the fedora.local migration now self-heal instead of staying broken forever.** The image-serving endpoint previously 404d permanently if a cached thumbnail file was missing from disk, even though the article record still had the original source URL — a gap exposed when local filesystem caches (not covered by the database migration) did not carry over during the 2026-07-29 host move. It now re-downloads and re-caches the image on demand the first time it is requested, matching the same download/compress pipeline the background news-fetch job already uses. New articles are unaffected.

## [v3.39.49] - 2026-07-29

### Fixed
- **Streaming acceptance evidence no longer resets every time trading activity changes what's being tracked.** Positions opening and closing, and routine category/delisting/status updates, change which pairs the streaming system watches every few minutes — previously each change discarded all accumulated evidence (hours of proof, on-time/availability tallies, gap-repair proofs), making it structurally impossible to complete the evidence window under real trading conditions. Evidence for unaffected pairs is now retained across these changes; only genuine outages (a connectivity gap) still start a fresh window. Momentary warming pauses evidence collection instead of discarding it.

## [v3.39.48] - 2026-07-28

### Fixed
- **Restarts no longer discard hours of streamed candle history.** Each streaming series now persists a bounded rolling history of its closed candles alongside the existing latest-candle checkpoint, and startup restores that history before repair begins. Previously every deploy re-fetched the entire warmed lookback through the capped Coinbase request budget — a 30+ hour warm-up on the full production cohort during which streaming acceptance evidence could not accumulate. Restored history is fail-closed: any malformed or missing stretch falls back to the normal restart-gap REST verification, and request ceilings are unchanged. The first restart after this release still warms cold while the new history stores fill; later restarts resume warm.

### Changed
- **Summary-only news sources now explain themselves.** Articles from publishers that disallow full-text extraction (ABC News, BBC, Business Insider, CBS, CNBC, NBC, NPR, PBS and similar) no longer offer Reader Mode; the article view shows a clear notice that only the publisher's summary is available, with a link to read the full story on the source website. The "Summary only" badge in the article list also gained an explanatory tooltip.

## [v3.39.47] - 2026-07-27

### Fixed
- **Trader restarts no longer repeat the global delist-risk classification and reset streaming acceptance coverage.** Successful classifications now store a tenant-free durable completion timestamp, recent runs are skipped, and an hourly due check prevents restart timing from postponing the next daily pass. The first upgraded scheduled run initializes the cadence without changing categories; failed runs remain eligible for retry. Bot category filters, account isolation, Coinbase request ceilings, and REST execution ownership remain unchanged.

## [v3.39.46] - 2026-07-27

### Fixed
- **Routine Coinbase status refreshes no longer invalidate streaming evidence after every trader restart.** The latest tenant-free online/offline product statuses are now stored in a bounded two-hour Redis checkpoint and restored before active bot candle requirements are built. Newer live status events still remove or restore products immediately, stale records expire, WebSocket ingestion remains nonblocking, and account scope, strategy/category rules, the 15-request-per-minute repair ceiling, and REST execution ownership remain unchanged.

## [v3.39.45] - 2026-07-27

### Fixed
- **Bot configuration changes no longer make in-flight streaming evaluations conflict with their durable journal records.** Each immutable, exact-account subscription now retains its own precomputed fingerprint, so work captured before a subscription-index replacement finishes against its original generation while new work uses the replacement. Minute-close performance reuse, account isolation, fail-closed replay, strategy behavior, and REST execution ownership are preserved.

## [v3.39.44] - 2026-07-27

### Fixed
- **Streaming minute-close fan-out no longer stalls the trader health loop by repeatedly hashing identical bot subscriptions.** Immutable subscription fingerprints are now computed once per exact account-scoped index generation, and public Coinbase requests reuse a prebuilt TLS trust context instead of synchronously rebuilding it for every client. Request serialization, the 15-request-per-minute repair ceiling, strategy conditions, account isolation, and REST execution ownership remain unchanged.

## [v3.39.43] - 2026-07-27

### Fixed
- **Transient minute-boundary Redis stalls no longer exhaust shadow terminal acknowledgements after two rapid attempts.** Idempotent terminal journal acknowledgements now use a separate five-attempt, one-second-spaced retry budget while retaining exact-account capacity and durable replay. Strategy evaluation retries, Coinbase request pressure, fail-closed admission, account scope, and REST execution ownership remain unchanged.

## [v3.39.42] - 2026-07-27

### Fixed
- **High-volume streaming markets no longer exhaust one-hour duplicate-replay protection.** The bounded closed-trade ID capacity now has fourfold headroom over the observed 473-product USD/USDC production cohort. One-hour expiry, fail-closed capacity telemetry, the shared 15-request-per-minute Coinbase ceiling, strategy behavior, and REST execution ownership remain unchanged.

## [v3.39.41] - 2026-07-27

### Fixed
- **USD and USDC streaming history now share each canonical Coinbase REST candle page.** Repair and parity preserve every bot's logical quote-currency pair while selecting, permitting, fetching, and charging identical physical pages once. The current production cohort reduces aligned full-pass REST work by 37.2% without increasing the shared 15-request-per-minute ceiling, subscription count, strategy scope, or execution ownership.

## [v3.39.40] - 2026-07-27

### Fixed
- **Rapid USD-to-USDC bot conversions no longer leave stale bots in the USD budget-rebalancer group.** Rebalancer refreshes now follow the bot's configured primary pair as well as its derived quote currency, and a slower response from an earlier conversion or previously selected account can no longer overwrite the newest account-scoped grouping.

## [v3.39.39] - 2026-07-27

### Fixed
- **Transient Redis stalls at minute close no longer discard streaming candle restart checkpoints.** The coalescing checkpoint writer now retains the newest pending candle per public product and timeframe and retries it outside the candle-publication path until Redis recovers. Graceful shutdown remains bounded and counts only checkpoints that truly cannot be drained, while stream health and Phase 3 admission expose pending, retry, and terminal-failure state. This adds no Coinbase requests and does not change pair coverage, strategy conditions, account scope, or execution ownership.

## [v3.39.38] - 2026-07-27

### Fixed
- **USD and USDC bots now share complete streaming candle coverage without duplicate Coinbase subscriptions.** Coinbase aliases markets such as `BTC-USDC` onto the canonical `BTC-USD` public feed. ZenithGrid now preserves each bot's logical quote-currency pair through health, candle repair, parity, and evaluation while subscribing only once to the canonical transport product. Missing or offline alias targets fail closed, alias pairs stay on the same shard, and quote changes reconcile without extra subscribe/unsubscribe traffic or any increase to the shared REST ceiling. A live Coinbase alias-target change is pinned until the next guarded restart so coverage cannot remain falsely confirmed during a transport swap.

## [v3.39.37] - 2026-07-27

### Fixed
- **Bots converted from USD to USDC no longer remain in the USD budget-rebalancer group.** Pair reads now constrain stale normalized rows to the configured quote for both multi-pair and legacy single-pair bots. Product-only edits safely replace legacy single-pair rows without collapsing normalized multi-pair bots, and ambiguous partial multi-pair quote changes are rejected. Daily pair maintenance uses the canonical quote, repairs incomplete normalized sets, clears delisted primary pointers, and reuses public history checks across bots, preventing stale USD products from returning to rebalancer and scan inputs without multiplying Coinbase candle requests.

## [v3.39.36] - 2026-07-26

### Fixed
- **Transient Redis stalls no longer discard published streaming closes before bot evaluation.** Closed candle identities now enter a bounded background writer immediately, leaving WebSocket ingestion free to continue while exact-account journal capture retries until it succeeds. Partial multi-account retries remain idempotent, shutdown is time-bounded and reports any true loss, and Phase 3/reconnect admission stays fail-closed until the retained queue drains. This adds no Coinbase requests and does not change strategy conditions, pair coverage, account scope, or execution ownership.

## [v3.39.35] - 2026-07-26

### Fixed
- **Transient Redis stalls no longer permanently discard a bot's newest streaming coverage snapshot.** After the bounded immediate attempts time out, the exact-account publisher retains the coalesced scope and retries it on a later debounce wave until Redis recovers. Graceful shutdown remains time-bounded and reports any scope that truly cannot be flushed. This adds no Coinbase requests and does not change pair coverage, strategy conditions, account scope, or execution ownership.

## [v3.39.34] - 2026-07-26

### Fixed
- **Live minute-close checkpoints no longer compete as one Redis write per stream shard or delay indicator evaluation.** Closed candles are immediately available to evaluation while a single background writer coalesces each public product/timeframe to its newest restart checkpoint and flushes any update that arrives during an in-flight write. Repair checkpoints use the same ordered writer before the production repair loop advances its backoff state, and caller cancellation cannot cancel the shared writer before shutdown flushes it. The existing one-second write deadline remains unchanged. This adds no Coinbase requests and does not change pair coverage, strategy conditions, account scope, or execution ownership.

## [v3.39.33] - 2026-07-26

### Fixed
- **A single delayed Redis response no longer loses a bot's streaming coverage snapshot.** The per-bot publisher retries once within a strict two-attempt bound, refreshes the coalesced exact-account snapshot before retrying, and reports retry attempts separately from permanent publication failures. Graceful flush remains capped below the service shutdown budget and counts any exact-account scopes still unpublished at that cap. This adds no Coinbase traffic and does not change pair coverage, strategy evaluation, or execution ownership.

## [v3.39.32] - 2026-07-26

### Fixed
- **Large stream-repair checkpoint passes no longer block every shard's minute-close checkpoints.** Checkpoint batches now use four bounded Redis write slots instead of one global lock, while every close pass retains the same one-second queue-and-write deadline. This prevents recurring best-effort checkpoint drops without returning to the old 20-per-candle Redis fan-out or changing market coverage and execution ownership.

## [v3.39.31] - 2026-07-26

### Fixed
- **Streaming candle checkpoints no longer fan out hundreds of simultaneous Redis writes at minute close.** Fully validated close batches now use bounded non-transactional Redis pipelines while preserving each timeframe's restart TTL and per-candle failure visibility. This protects shadow evaluation and bot telemetry from local Redis client bursts without increasing Coinbase requests, reducing pair coverage, or changing REST execution ownership.

## [v3.39.30] - 2026-07-26

### Fixed
- **Replayed startup candle gaps can no longer retain restart-only repair priority forever.** Once an exact pre-restart bucket has been authoritatively repaired, a later replay of that same bucket is treated as a live gap with primary repair priority, a fresh SLA clock, and live repair telemetry. Distinct delayed pre-restart buckets remain eligible for bounded restart recovery. Exact settled identities are memory-bounded and fail closed to live-gap handling if capacity is exhausted, and the Coinbase REST ceiling is unchanged.

### Documentation
- **Recorded the completed production proof for redundant Coinbase stream coverage.** Tagged Lightsail evidence now documents three natural single-source reconnects that preserved full dual-source coverage without candle gaps or throttling, together with an exact-tag 15-minute resource audit that passed every budget and topology gate.

## [v3.39.29] - 2026-07-25

### Changed
- **Indicator Evaluation Logs now leave substantially more room for condition PASS/FAIL rows.** The modal uses the available viewport height, keeps its REST and streaming coverage summaries visible in denser desktop rows, and gives the condition history a correctly bounded scroll region. Headers, filters, individual evaluation cards, and the footer are also more compact without removing any telemetry.

## [v3.39.28] - 2026-07-25

### Added
- **Live candle-gap repair outcomes are now visible in stream health.** Bounded tenant-free telemetry separates completed repairs, still-degraded confirmations, deferrals, errors, iteration failures, and contained telemetry failures, with exact gap windows for up to 100 active live series. This adds no Coinbase requests and cannot change repair backoff, bot coverage, strategy evaluation, or execution ownership.

## [v3.39.27] - 2026-07-25

### Fixed
- **Stream bot coverage telemetry no longer hammers Redis during minute-close evaluation bursts.** Repeated updates for the same exact-account bot are coalesced into a bounded five-second publication window, while explicit and graceful-shutdown flushes persist the newest snapshot immediately. Any remaining publication failure is now counted in aggregate shadow health and blocks acceptance instead of appearing only in logs.

## [v3.39.26] - 2026-07-25

### Fixed
- **Bot rebalancer state now follows quote-currency changes.** Moving a bot from USD to USDC, or any other quote-currency group, opts it out of the old allocation instead of silently carrying that target into the new group. The Bots page immediately reloads the currency groups, while edits that stay within the same quote currency preserve the configured allocation.
- **Bots-page portfolio requests no longer exhaust the web database pool while waiting on exchange data.** Bot budget and portfolio-rebalance status reads release their account-scoped database transactions before slow Coinbase balance and price calls, preventing unrelated rebalancer-state requests from failing during refresh bursts. Position counts and price prefetches are restricted to the exact returned account set, including for users with multiple or shared accounts.

## [v3.39.25] - 2026-07-25

### Fixed
- **Portfolio Management settings no longer wait for bot portfolio data.** Settings now render after their account-scoped configuration requests finish while lightweight bot summaries refresh the stablecoin-operation warning independently. Multi-pair bots are recognized, degraded warning queries fail closed, and the spinner clears even if summaries remain pending. The versioned cache is scoped to the authenticated user and exact account set, is cleared on logout, rejects stale async completions, and settings saves no longer extend stale bot-warning data.

## [v3.39.24] - 2026-07-25

### Fixed
- **Minute-close shadow evaluation no longer performs thousands of Redis operations while pruning expired route state.** Each account's bounded 1,000-route cleanup now removes expired hash and expiry-index entries with one bulk operation per key instead of two operations per route. Account isolation, retention limits, decision fencing, strategy behavior, and the shared Coinbase request ceiling are unchanged.

## [v3.39.23] - 2026-07-25

### Fixed
- **Restart-only candle gaps no longer wait exponentially between successful proof confirmations.** A completed exact-gap repair that still needs another unchanged-content confirmation retries on the normal one-minute repair cadence. Failed repairs and general history warm-up retain bounded exponential backoff, and all work remains inside the unchanged shared 15-request-per-minute Coinbase ceiling.
- **Split-process trading no longer shares its event loop with external content refresh fan-out.** The web role owns the scheduled news and video refresh jobs, while the trader role retains trading monitors, account maintenance, safety jobs, and cleanup work. Combined deployments keep the existing all-in-one schedule.

## [v3.39.22] - 2026-07-25

### Fixed
- **Public Coinbase requests can no longer bunch together after an event-loop stall.** Candle, ticker, paper, and stream-repair calls now keep one physical response turn active at a time across both application event loops while retaining the normal five-request-per-second clean-state cadence and repair priority. A confirmed Coinbase 429 pauses all public callers for 60 seconds instead of allowing a different endpoint to retry during the same throttle window.
- **Shadow indicator analysis no longer blocks market-data and journal scheduling.** Stream-safe, external-data-free strategy calculations run on a worker thread, while exact-account database loading, category/listing filters, strategy configuration, durable state, and order ownership remain on the trader event loop.

## [v3.39.21] - 2026-07-24

### Fixed
- **Transient shadow journal timeouts no longer permanently invalidate an otherwise recovered evaluation run.** Terminal acknowledgements now retry once within the existing bounded scheduler policy before using durable replay recovery. Phase 3 admission also explicitly requires zero shadow evaluation failures, and aggregate health reports absorbed acknowledgement retries for production verification.

## [v3.39.20] - 2026-07-24

### Fixed
- **New live candle gaps no longer inherit a delayed history retry.** A pair that becomes genuinely degraded now enters the live repair lane immediately and keeps repair capacity assigned even if an earlier WARMING or restart repair left a future retry deadline. Actual live repair failures still retry once per minute, and all repairs remain inside the existing 15-request-per-minute Coinbase ceiling.

## [v3.39.19] - 2026-07-24

### Fixed
- **Correlated Coinbase WebSocket reconnects now create smaller repair cohorts without increasing REST traffic.** Public market data now uses twelve logical shards, starts primary feeds before backup feeds, and serializes connection/subscription handshakes. A failed pair of sockets therefore affects roughly half as many products, while redundant sockets no longer begin with synchronized lifetimes and Coinbase subscription messages remain paced. The existing 15-request-per-minute candle repair ceiling, bot pair coverage, strategy rules, account scope, and shadow-only execution state are unchanged.

## [v3.39.18] - 2026-07-24

### Fixed
- **Exact restart-gap attribution now survives bot and product requirement reconciliation.** A requirement-generation reset still discards restart-challenge credit and all quantitative evidence, but overlapping pipeline-proven pre-start buckets retain their restart attribution instead of becoming false live five-minute SLA breaches. Removed series are pruned, repeated repaired buckets remain non-exempt, and mixed or post-start gaps still receive a fresh live SLA.

## [v3.39.17] - 2026-07-24

### Fixed
- **Delayed pre-start candle gaps now retain restart attribution by exact bucket rather than by series.** A newly discovered pre-start bucket can join an ongoing restart recovery even when the same product/timeframe repaired an earlier startup bucket. Reappearance of the same repaired bucket and any mixed or post-start live gap still receive the normal five-minute repair SLA. Coinbase request limits, repair priority, pair coverage, strategy behavior, and execution ownership are unchanged.

## [v3.39.16] - 2026-07-20

### Fixed
- **Repeated live-gap confirmations now reuse validated causal context without weakening proof.** After one fully closed, aligned hourly or daily seed page is validated, later retries for that exact public request window fetch only fresh fine-grained candles. Malformed seeds and different windows remain fail-closed, the cache is FIFO-bounded to 5,000 public windows, all three authoritative unchanged-content confirmations remain independent, and the shared adaptive 15-request-per-minute ceiling is unchanged.

## [v3.39.15] - 2026-07-20

### Fixed
- **Live stream candle gaps now retry within their five-minute recovery SLA without increasing Coinbase traffic.** Genuine live gaps remain on the configured repair cadence when an authoritative repair is still unresolved, allowing late-trade unchanged-content confirmation to complete promptly. Restart recovery and sparse-history warming retain exponential backoff, while fair selection, adaptive throttling feedback, and the shared 15-request-per-minute ceiling are unchanged.

## [v3.39.14] - 2026-07-20

### Fixed
- **Stream acceptance now preserves the real cause of requirement-generation resets.** The first WARMING observation after series configuration records readiness state without immediately starting a duplicate evidence generation and overwriting `requirements_changed`. Genuine later WARMING/READY transitions still reset quantitative evidence, so dynamic multi-bot membership changes remain fail-closed and diagnosable.

## [v3.39.13] - 2026-07-20

### Fixed
- **Thin-market stream history now broadens causal seed lookup without increasing Coinbase throughput.** After an authoritative fine-grained repair page proves that a series lacks a usable pre-window close, its next bounded retry adds one aligned hourly or daily context page and charges every physical page before fair-slice admission. A valid strictly earlier close can seed exact zero-volume quiet candles; empty, malformed, misaligned, or still-unseeded responses remain fail-closed. The shared adaptive 15-request-per-minute ceiling, live-gap priority, account routing, strategy conditions, and execution ownership are unchanged.

## [v3.39.12] - 2026-07-20

### Fixed
- **Paper-canary admission now enforces the documented strategy-decision evidence gate.** Phase 3 requires at least 10,000 same-generation, context-identical shadow/REST decisions with at least 99.9% matching outcomes. Exact-account comparison counters are aggregated without tenant identifiers, baselined whenever the candle evidence generation changes, and rejected if they regress, drift context, or do not reconcile exactly.

## [v3.39.11] - 2026-07-20

### Fixed
- **Live candle gaps now repair ahead of restart backlog without increasing Coinbase traffic.** The bounded repair selector uses independent fair rotations for live gaps, exact restart-recovery gaps, and ordinary history warming in that order. All tiers still share the same adaptive request limit and 15-request-per-minute ceiling, so broad recovery continues without starving fresh signal candles or reintroducing throttling.

## [v3.39.10] - 2026-07-20

### Fixed
- **Delayed Coinbase startup replay no longer masquerades as a live repair-SLA failure.** Late updates for timeframe buckets whose publication deadline was already past when that product's process restore began remain fail-closed and require authoritative REST repair, but now join restart recovery even when discovered after the initial quarantine window. Post-start buckets, newly subscribed products, mixed historical/live gaps, and previously repaired series retain the live five-minute SLA.

## [v3.39.9] - 2026-07-20

### Added
- **Stream health now attributes every late-after-close trade to its causal rejection fence.** Aggregate counters distinguish source-timely trades rejected after publication, source-late trades rejected after publication, and source/deadline-late trades rejected before publication, with a validated sum matching the existing total. This diagnostic-only release changes no candle, repair, Coinbase request, strategy, account, or execution behavior.

## [v3.39.8] - 2026-07-20

### Fixed
- **Live REST history repair can no longer outrun a draining WebSocket source.** One-minute backfill advances the candle builder's published fence only through the latest close-safe per-product source watermark, including pending startup/reconnect sources. Existing non-synthetic REST candles are reused at their source-safe close; provisional synthetic candles yield to real stream trades at both one-minute and rolled-up timeframes, and already-stored higher-timeframe REST candles are delivered exactly once when their source boundary drains. This preserves ingestion, deduplication, and every strategy close without adding Coinbase requests or weakening repair, account, or execution fences.

## [v3.39.7] - 2026-07-20

### Fixed
- **Startup WebSocket queueing no longer manufactures late-trade repair gaps.** Coinbase envelope publication time now determines whether an otherwise-current update reached the source before the configured candle deadline. Candle closure follows the slowest active source in each redundant shard, advances only after that source's envelope is ingested, and stops waiting when a source disconnects. Local receipt time remains authoritative for future-skew rejection, recorded publication time, health, and acceptance latency. Updates for already-published candles still fail closed into REST repair, and Coinbase REST ceilings, account routing, strategy conditions, and execution ownership are unchanged.

## [v3.39.6] - 2026-07-20

### Fixed
- **Validated quiet Coinbase windows can now warm from their real prior close.** When a bounded REST page contains an authoritative candle before the requested window but no trades inside it, stream repair carries that close forward as zero-volume synthetic candles instead of discarding the page as empty. Pages without a finite positive prior close still fail closed, synthetic candles still cannot prove a late-trade content correction, and Coinbase request ceilings, account routing, strategy conditions, and execution ownership are unchanged.

## [v3.39.5] - 2026-07-20

### Changed
- **Coordinator-bounded stream repair and parity now receive physical Coinbase request priority without increasing throughput.** Requests can enter the priority lane only when configured with the strict shared 15-per-minute permit; they skip the legacy future-reservation tail and take the next shared 200 ms physical slot while uncoordinated backfills remain ordinary traffic. Cancellation releases priority immediately, all requests remain serialized by the same emission fence, and repair warnings now include a bounded sample of actionable public-market errors.

## [v3.39.4] - 2026-07-20

### Fixed
- **Wide bots no longer prefetch candles before eligibility filters and fair slicing.** Each bot now requests candles on demand only for pairs that survive availability, category, rebalancer, stream-ownership, and rotating-slice checks. The process-wide candle cache still reuses sufficient histories and serializes same-market misses, while timeout carry-forward, open-position monitoring, conditional rules, and Coinbase pacing remain unchanged.

## [v3.39.3] - 2026-07-20

### Fixed
- **Delayed public Coinbase requests can no longer collapse into a burst.** The shared five-request-per-second queue now rechecks the actual physical request-start time, preserving broad market coverage while serializing slots that wake together after an event-loop stall.

## [v3.39.2] - 2026-07-20

### Fixed
- **Public Coinbase retries now reserve their own shared pacing slot.** Legacy monitor candles, tickers, stream repair, parity, and service lookups retain the existing five-request-per-second breadth budget, while every 429 or transport retry joins the tail of the same loop-agnostic queue instead of colliding with an already scheduled request.

## [v3.39.1] - 2026-07-19

### Fixed
- **Delayed redundant Coinbase trades no longer create false candle gaps after ten minutes.** Closed-candle trade IDs now remain available for one hour by default, covering the delayed physical-source replay observed in production while retaining the existing 250,000-ID hard ceiling, eviction telemetry, and fail-closed repair behavior.

## [v3.39.0] - 2026-07-19

### Added
- **Coinbase streaming now keeps two independent market-trade feeds per logical shard.** A single WebSocket EOF or sequence failure can continue on its confirmed alternate without quarantining candles or consuming REST repair capacity; only loss of the last clean source enters fail-closed repair. Primary feeds retain ticker/status traffic, secondary feeds carry only trades and heartbeats, subscription changes reach both, and bounded recovery exercises close both sources.

### Changed
- **Stream promotion now requires full source redundancy and bounded replay protection.** Health publishes logical and redundant subscription coverage separately, Phase 3 acceptance and recovery preflight require 100% redundant confirmation, and delayed alternate-source replay remains deduplicated for ten minutes after candle close under a 250,000-ID hard ceiling. Capacity eviction is visible and blocks acceptance; last-source sequence loss drops partial buckets exactly like EOF, and reconnect proof waits for both feeds. Coinbase REST ceilings, multi-bot subscriptions, account-scoped execution, and strategy conditions are unchanged.

## [v3.38.29] - 2026-07-18

### Fixed
- **A new live candle gap no longer inherits an old restart-recovery clock.** If a product/timeframe remains in planned restart quarantine past the five-minute live repair SLA and then acquires an additional unplanned gap while other histories are still warming, the new live repair generation now starts its own SLA clock instead of failing immediately with the exempt restart gap's age. Genuine live gaps still fail closed after 300 seconds; Coinbase request ceilings, multi-bot routing, strategy conditions, and execution ownership remain unchanged.

## [v3.38.28] - 2026-07-18

### Fixed
- **Adaptive stream throttling now preserves live gap-repair cadence.** Repair selects no more physical pages per batch than the shared budget can currently admit for its owner, so a five-request/minute throttle floor no longer creates a fifteen-page atomic batch that waits across three rolling windows before applying results. Temporarily larger histories remain fairly deferred rather than being treated as permanent errors; the configured 15-request maximum, Coinbase cooldown, multi-bot breadth, strategy conditions, and execution ownership remain unchanged.

## [v3.38.27] - 2026-07-18

### Fixed
- **Streaming repair now yields to Coinbase throttling caused anywhere in the process.** Public candle and ticker `429`s from paper or legacy monitor paths now trigger the same bounded stream cooldown, adaptive repair/parity ceiling reduction, and fresh acceptance/parity evidence generation as a stream-owned rejection. Coordinator-owned requests remain single-counted, feedback activates only after acceptance-safe supervisor startup and detaches on shutdown, and multi-bot routing, strategy conditions, and the 15-request/minute maximum are unchanged.

## [v3.38.26] - 2026-07-18

### Fixed
- **Adaptive stream throttling now starts with the concrete parity service.** Lifecycle retains the exact parity backfill it constructs and attaches Coinbase rate-limit feedback directly to that object, rather than reaching through a nonexistent service attribute. A concrete-class startup regression test complements the mocked wiring test, and production remains fail-closed if any future startup contract drifts.

## [v3.38.25] - 2026-07-18

### Fixed
- **Streaming repair now backs off globally when Coinbase reports throttling.** A public candle `429` pauses both repair and parity traffic, reduces their shared effective request ceiling with a bounded floor, and restores breadth one request at a time only after clean recovery intervals. The current ceiling, cooldown, owner usage, and throttle count are published in stream health, while the durable acceptance and parity evidence windows restart at the rejected request boundary so throttled data can never qualify a canary.

## [v3.38.24] - 2026-07-18

### Fixed
- **A repaired streaming candle no longer delays a later independent gap on the same market.** The pipeline now captures authoritative post-repair health under its mutation lock before checkpoint I/O, then clears that product/timeframe's exponential-backoff state when the repaired generation is healthy, including after the third unchanged-content confirmation. A gap arriving during checkpoint persistence starts fresh, still-unresolved repairs retain bounded backoff, and the shared 15-request/minute Coinbase ceiling, bot conditions, account routing, and execution ownership remain unchanged.

## [v3.38.23] - 2026-07-18

### Fixed
- **USD-only portfolio rebalancing no longer strands BTC during USDC conversion.** USD↔USDC intermediary routes now reconcile Coinbase's terminal first-leg fill and size the BTC second leg from the actual acquired amount using the shared balance haircut and precision rules. Returned order failures trigger the same direction-correct rollback as raised errors, preventing fees from making the second leg oversize and leaving a temporary BTC allocation. All balance, fill, and order operations remain scoped to the selected account.

## [v3.38.22] - 2026-07-18

### Fixed
- **Repeated authoritative candle matches no longer leave late-trade repair gaps stuck forever.** A closed candle that Coinbase REST confirms unchanged three times now settles as an already-incorporated or replayed trade, before the five-minute repair SLA. Confirmations are isolated to the exact product, timeframe, bucket, and captured baseline; changed data still repairs immediately, while synthetic or empty responses never count. The shared 15-request/minute Coinbase ceiling, bot conditions, account routing, and execution ownership are unchanged.

## [v3.38.21] - 2026-07-18

### Added
- **Streaming acceptance now explains every evidence-window reset.** Health snapshots expose a tenant-free reset reason and process-local reset count for startup configuration, restart snapshot outcomes, requirement membership changes, continuity gaps, history readiness transitions, and restart-ready transitions. This makes an invalidated production recovery challenge diagnosable without changing any acceptance gate, Coinbase request budget, bot condition, or execution path.

## [v3.38.20] - 2026-07-18

### Fixed
- **Startup subscription pacing no longer creates false live repair-SLA breaches.** The exact planned-restart quarantine now extends through each shard's first completed subscription, including an initial connection retry, so crossing a candle boundary during the bounded startup plan remains one restart-recovery window. Later reconnects and products added after startup remain ordinary live gaps, and the unchanged shared 15-request/minute Coinbase REST ceiling continues to protect breadth from throttling.

## [v3.38.19] - 2026-07-18

### Fixed
- **Late trades no longer create impossible gaps for candles that are still open.** A correction to a closed one-minute candle now propagates repair state only to enclosing timeframe buckets whose own publication deadline has passed. Still-open 3m/5m/15m/1h/4h/day buckets remain unpublished and will use the corrected source history when they close, avoiding unnecessary Coinbase repair requests without weakening fail-closed handling for already-published candles.

## [v3.38.18] - 2026-07-17

### Fixed
- **Repaired startup gaps no longer leave a false live-SLA failure.** When an exact restart-window gap repairs after five minutes while history is still warming, acceptance now discards that exempt gap's old clock before breach accounting. A series that remains degraded because its window expanded still retains its clock and fails the live SLA normally.

## [v3.38.17] - 2026-07-17

### Fixed
- **Streaming acceptance now reads repair state atomically.** GAP, WARMING, exact restart-window identity, and pending startup quarantine are captured under one pipeline lock, preventing a concurrently repaired startup series from being briefly misclassified as a live five-minute SLA breach. Restart recovery rules and the shared Coinbase REST ceiling are unchanged.

## [v3.38.16] - 2026-07-17

### Fixed
- **Planned restart repair no longer counts as a live continuity failure.** Acceptance now identifies only the partial candle buckets intentionally quarantined during checkpoint restore, blocks restart proof until that exact cohort and history warm-up recover, then starts a fresh evidence window and requires a newly streamed trade-bearing candle. New live gaps, reconnect gaps, and repaired startup series that gap again remain subject to the five-minute repair SLA; the shared 15-request/minute Coinbase ceiling is unchanged.

## [v3.38.15] - 2026-07-17

### Fixed
- **Streaming repair cadence now includes work time instead of adding it to the interval.** A repair iteration subtracts its elapsed runtime from the configured 60-second cadence, recovering the 15-19 seconds previously spent idle after each production batch. Overruns retry immediately, while the unchanged shared rolling budget still enforces at most 15 physical Coinbase requests per minute with minimum spacing.

## [v3.38.14] - 2026-07-17

### Fixed
- **One validated repair page now proves every bounded startup gap it actually covers.** Consecutive ordinary quarantine buckets for one product/timeframe are repaired as a single bounded span when that span fits one Coinbase page, avoiding repeated oldest-bucket replay. Wider spans retain exact oldest-bucket proof, and content-change gaps still require changed authoritative candle data before they clear; synthetic gap fills cannot overwrite their baseline or count as proof.

## [v3.38.13] - 2026-07-17

### Fixed
- **Aligned restart gaps now share one authoritative Coinbase page per product.** Closed gaps up to five hours use a canonical one-minute proof page, so aligned one- and five-minute gaps can both clear from one validated response and one REST permit. Selection remains capped at 15 unique physical pages, different products remain separately budgeted, and a shared transport or validation failure cannot clear any timeframe.

## [v3.38.12] - 2026-07-17

### Fixed
- **Thin-market exact-gap checks now use the unused context in their single Coinbase page.** Gap proof still costs one physical request and applies only to the exact target bucket, but the request includes leading market history so Coinbase can return an authoritative response when a one-bucket query would return no-data/404. This preserves 15-series-per-minute repair capacity without treating transport or validation failures as proof.

## [v3.38.11] - 2026-07-17

### Fixed
- **Exact stream gaps no longer spend multiple REST requests rebuilding unrelated history.** A closed gap now plans only its exact target-timeframe bucket, so even a 700-candle strategy lookback consumes one physical request for gap proof. Full history still warms through the separate fair cursor, synthetic timeframes fetch the exact underlying source span, and the global 15-request rolling ceiling is unchanged.

## [v3.38.10] - 2026-07-17

### Fixed
- **Validated sparse-market repair windows no longer lose no-trade proof.** When valid Coinbase candle pages cannot form complete strategy history without a causal prior close, the stream keeps the authoritative REST coverage needed to clear the exact gap while leaving the history fail-closed for normal warm-up. Transport failures and malformed or out-of-window responses still provide no proof, and the 15-request physical ceiling is unchanged.

## [v3.38.9] - 2026-07-17

### Fixed
- **Streaming reconnect gaps now repair before broad history warm-up.** Explicit GAP series use a separate fair weighted cursor and consume the existing 15-request physical slice before WARMING histories, while leftover capacity continues the normal warm-up cursor. A backed-off or oversized gap cannot block eligible breadth work, request pressure is unchanged, and a production-sized 304-gap cohort rotates without replaying the same slice.

## [v3.38.8] - 2026-07-17

### Added
- **Operators can now exercise one streaming shard's reconnect and repair path without enabling trading.** The root-only command requires a clean exact-tag production checkout, a root-owned short-lived authority file, one active trader, complete schema-v4 shadow readiness, full subscription coverage, no existing repair or restart challenge, a safe candle boundary, an explicit shard, and confirmation. It closes only that shard's socket with a bounded handshake, persists a ten-minute Redis cooldown across trader restarts, and passes only after the selected shard's exact reconnect recovery plus gap-repair counters advance within the bounded timeout. Completion is monotonic and retried after transient Redis publication failures, including reconnects that finish before the initial acknowledgement is polled.

### Fixed
- **Streaming candle repair now accounts for every physical Coinbase request.** Repair and parity requests no longer retry underneath the shared permit coordinator, the rolling ceiling is reduced from 20 to 15 requests per minute for headroom, and an eligible explicit transport gap temporarily receives the full bounded allowance without starving parity while repair is backed off. Ordinary non-stream public market-data calls retain their existing single retry.

## [v3.38.7] - 2026-07-17

### Fixed
- **Normal fenced production restarts can now arm streaming restart-recovery evidence.** Restart snapshot restoration now has a separate, strict 120-second age limit, accommodating the measured Lightsail leader-lease and startup sequence without weakening the 30-second live observation-gap reset. Restores still require the exact series cohort, discard all quantitative evidence, and reject stale or future snapshots.

## [v3.38.6] - 2026-07-17

### Fixed
- **Production-sized streaming cohorts can now prove restart recovery without reusing pre-restart acceptance samples.** Acceptance schema v4 keeps exact-cohort gap, reconnect, and restart recovery proofs through bounded history warm-up, resets quantitative close, latency, volume, breadth, and parity evidence, and starts a fresh evidence window when history becomes ready. A restored restart is credited only after readiness and a newly streamed trade-bearing candle closes; series-membership changes, stale snapshots, observation gaps, and malformed state still reset or reject the proof.

## [v3.38.5] - 2026-07-17

### Changed
- **Streaming history warm-up and parity now share Coinbase capacity according to the work that can produce valid evidence.** A rolling process-wide ceiling permits at most 20 REST requests in any 60 seconds with at least one second between requests: history repair receives the full allowance while any required series is warming, repair and parity split it when ready gaps remain, and parity receives it when no eligible repair is pending. Reassigning capacity never resets already consumed requests, so breadth converges faster without increasing Coinbase pressure or creating minute-boundary bursts.

## [v3.38.4] - 2026-07-17

### Fixed
- **Stream activation and rollback commands now accept canonical production frontend artifacts.** Exact-tag, tracked-file, unexpected-untracked-file, and checkout-inspection safety checks remain enforced, while the versioned release directory, active `dist` symlink, and previous-release pointer created by the deployment script no longer make the operator commands unusable.

## [v3.38.3] - 2026-07-17

### Added
- **Paper streaming canaries now have a fail-closed activation command.** Before changing production, it requires the complete quantitative shadow gate and explicit resource review, validates one active compatible paper bot with at least 20 currently filtered products and zero open positions for the exact account-and-bot scope, and refuses existing stream ownership. It stops both trader and active split web processes before repeating the same preflight, closing API position/configuration races. After restart it revalidates the paper account and filtered-subscription fingerprint, then verifies every expected route and live lease plus clean renewal/activation counters before restoring split web traffic. Early failures leave configuration untouched; any failure after activation configuration is written invokes the global REST handback.

## [v3.38.2] - 2026-07-17

### Added
- **Operators can now return every streaming entry route to REST with one fail-closed rollback command.** The command backs up production configuration, stops the active trading service, refuses live leadership, leases, or entry attempts, hands each validated account-scoped route back atomically, disables streaming, and restarts only after ownership is safe. It never deletes or bypasses the trading-leader lease.

## [v3.38.1] - 2026-07-17

### Fixed
- **REST indicator bots no longer abandon otherwise valid pair evaluations when candle histories include synthetic or still-forming intervals.** Native and synthetic monitor histories now contain exchange-aligned closed candles, and REST order identity uses the newest fully closed candle. Synthetic lookbacks are truthfully capped to the largest history available in one Coinbase request instead of caching a shorter response as complete. Configured indicator conditions, strict streaming close-event validation, and Coinbase request counts are unchanged.

## [v3.38.0] - 2026-07-17

### Changed
- **Stream-owned canaries no longer consume normal REST new-entry scan breadth.** Compatible exact-route canaries remove new-entry products before REST fair slicing while retaining every open-position product for DCA and exits. Unsupported strategies, live-spread conditions, external AI/fear-greed indicators, shadow mode, the execution kill switch, and non-allowlisted accounts keep full REST ownership.

### Fixed
- **Minute-boundary coordinator contention no longer masquerades as a Redis acknowledgement timeout.** Terminal workers retain bounded global and exact-account capacity while waiting for the coordinator lock; only the actual Redis journal operation uses the short Redis deadline. Genuine Redis failures enter bounded exact-account recovery and replay committed bookkeeping without rerunning strategy logic, while aggregate health counts and alerts on the failure.
- **Stream entry ownership now stays consistent across monitors, webhooks, UI, subscriptions, and durable route fences.** Current bot configuration is the single new-entry compatibility input, unsupported configuration changes fingerprint the subscription and explicitly hand ownership back to REST, and missing compatibility metadata fails closed to REST instead of activating a stream fence.
- **AI batch position budgets now remain isolated to the bot's exact account.** Batch analysis reuses the authoritative account-scoped open-position loader, preventing same-user second accounts or different users from affecting capacity, deployed budget, pair selection, or execution.

## [v3.37.0] - 2026-07-16

### Added
- **Stream canary ownership now has a disabled-by-default backend foundation.** Validated operator flags, a separate execution kill switch, and exact account/bot/category-user allowlisted routes resolve one authoritative REST, stream-shadow, or stream engine. Durable exact-route state requires an explicit token-fenced `rest` to `draining` to `stream` handoff with a monotonic epoch; future execution authority additionally requires a matching renewable live lease, while exact-account base-order decision claims safely resume ambiguous same-token retries before future execution wiring.
- **Future stream-owned base orders now have a stable exchange identity.** One deterministic, exact-account identity follows a claimed candle decision through the existing market, limit, and post-only buy executors to Coinbase, allowing an ambiguous response to be reconciled by retrying the same order request instead of risking a second order. REST comparison and stream execution derive that identity through one strict fastest-closed-candle helper. Exact-account ledger checks prevent already-booked Coinbase and paper retries from changing financial state twice; stream execution remains disabled by default.
- **REST and stream entry ownership now has an atomic single-flight primitive.** Exact-account route ownership, candle decisions, live stream leases, and renewable execution attempts are checked in one Redis operation. Concurrent workers cannot submit the same or a newer candle while an attempt is active, and a REST-to-stream transition cannot begin until the active REST attempt is durably completed or released.
- **New Coinbase entries now share one final authorization boundary.** Normal monitor entries, TradingView buys, and bull-flag buys use the same process-owned, exact-account Redis attempt fence and stable exchange identity. Authorization is renewed at the actual market/limit submission boundary and completed only after durable trade or pending-order booking; DCA and exits remain unchanged. A real paper client plus real Redis integration test establishes the first-canary path.
- **Stream canary routes now have a runtime ownership controller.** Only exact operator-allowlisted account, bot, and category-user subscriptions can activate their fastest base-order routes. Durable activation and live-lease creation are atomic; failed or cancelled startup attempts exact-fence REST handback and otherwise remains fail-closed. Once running, lease loss revokes only the exact route and never silently enables REST fallback. Same-user second accounts and different users remain isolated.
- **Exact stream canaries can now execute base orders through the existing trading engine.** Leader-owned lifecycle activation occurs after history repair and before durable workers start. The handler reuses exact-account filters and the immutable full strategy signal, then enters the normal budget, capacity, slippage, market/limit, booking, and idempotency path. Existing-position DCA and exits remain REST-owned. Real Redis and the actual paper client prove one booked order with replay suppression.
- **Stream execution ownership now has split-process-safe operational health.** The trader publishes aggregate target/active route, renewal, activation, loss, and handback state to the existing bounded Redis health snapshot. A superuser-only web endpoint reads that publication, and incomplete ownership, stopped renewal, or ownership failures emit machine-readable alerts without exposing account, bot, user, or product identifiers.
- **Indicator Logs now shows actual streaming evaluation coverage.** Each authorized bot can display its latest candle-close eligible, evaluated, suppressed, pending, and failed pair counts, plus bounded rolling coverage, evaluation latency, and actionable degraded-reason totals without exposing product routes in Redis telemetry.
- **Shadow evaluator health now retains its scheduler backlog high-water mark.** Operators can measure minute-boundary fan-out pressure even when the fixed worker pool drains before the next health poll; the aggregate metric contains no account, bot, or product identifiers.
- **Stopped stream canaries can now validate public subscriptions without evaluating or trading.** Operator-allowlisted stopped bots contribute their filtered candle requirements while creating zero strategy routes. The separate exact account/bot/category-user route allowlist remains the only path to execution, and stopped bots with open positions retain normal existing-position monitoring.

### Changed
- **REST keeps managing existing positions when a future canary owns new entries.** The ownership boundary blocks only new base and simultaneous deals, preserving DCA and exit handling without reducing current REST scan breadth or changing production shadow behavior.
- **Simultaneous same-pair entry eligibility now has one implementation.** Candle planning, REST execution, and stream execution share the same maximum-deal and exhausted-safety-order gate, including grace safety orders.
- **Indicator Logs now identifies configured entry ownership without overstating live coverage.** Per-bot telemetry reports REST or exact-canary stream as the configured base-entry owner, shows non-executing shadow comparison separately, and states that DCA and exits remain REST-owned. When stream is configured, existing fair-slice counters are labeled as the latest REST monitor pass rather than total streaming coverage.

### Fixed
- **Sparse Coinbase markets no longer remain permanently warming in the stream engine.** Bounded repair uses spare page capacity to obtain a real prior close, then causally fills leading, internal, trailing, and hierarchical no-trade buckets while retaining restart-safe synthetic provenance where REST can represent it. Coinbase-native rollups suppress unavailable internal-bucket metadata so identical REST/stream OHLCV remains parity-compatible. Seed pages are predeclared in the existing repair budget; missing seeds, empty responses, and invalid data fail closed.
- **Bull-flag positions and webhook tokens now fail closed across accounts.** Bull-flag capacity and exit reads require the bot's exact `account_id`, stable bull-flag retries reuse an already-booked exact-account trade instead of writing a duplicate, and corrupt duplicate webhook tokens cannot select an arbitrary same-user or different-user bot.
- **Cancelled base orders no longer leave empty open positions before submission.** If a watchdog cancels after the SQLite position checkpoint but before the exchange call, the position is closed as failed before the unused authorization is released.
- **Stream execution now validates shared-account write access before credentials can load.** Subscription discovery and the final authoritative reload accept account owners or active managers, while rejecting expired, read-only, or absent memberships. Exact-account position queries ignore inconsistent same-user and different-user rows.
- **Stream base-order decisions now match REST entry semantics and remain replayable.** Empty-condition strategies still delegate their unconditional entry decision to the trading engine, legacy conditional-DCA bots use the registered indicator strategy, simultaneous deals receive current base-order candles alongside frozen position inputs, and busy or ambiguous submissions retain the candle for stable-identity replay.
- **Fatal stream runtime failures now revoke live execution leases.** Unexpected ingestion task termination stops durable evaluation workers and the ownership controller without silently granting REST fallback, preventing a dead stream from retaining renewable order authority.
- **Stream health remains available when ownership telemetry degrades.** Controller sampling failures now publish an explicit telemetry-unavailable alert instead of suppressing the entire Redis health snapshot, and blocked subscription handback preserves the prior target count while reporting the failure.
- **Revoked managers can no longer read account-backed bot scan telemetry through creator identity.** Current account access is required for every account-backed bot; direct creator access remains only for legacy bots without an account.
- **REST monitor telemetry is now isolated by exact account and bot.** Split-process scan snapshots no longer use a bot-only Redis key, preventing account-scoped monitoring data from ever sharing a cache namespace.
- **Lookback-only stream requirement changes no longer discard valid acceptance evidence.** Candle history depth still updates immediately, while an unchanged product/timeframe cohort retains its evidence generation unless deeper history actually returns the series to warming. Real membership changes continue to reset acceptance and parity together.

## [v3.36.5] - 2026-07-15

### Fixed
- **Quiet reconnect buckets no longer remain permanently quarantined.** Bounded candle repair now anchors the existing fair-sliced request to the oldest unresolved bucket and carries the exact validated Coinbase request window into the candle store, so an absent candle proves an ordinary startup/reconnect bucket had no trades. Only a valid 200 candle payload provides proof; cached/live 404s and malformed responses fail closed. Late-trade gaps still require changed candle content, and request ceilings, concurrency, fair slicing, and normal monitor traffic are unchanged.

## [v3.36.4] - 2026-07-14

### Fixed
- **Bounded stream history repair now advances across the full eligible universe.** Each repair cycle resumes at the earliest eligible series deferred by the fixed Coinbase request budget instead of shifting by only one series and repeatedly refetching most of the prior slice; weighted multi-page histories cannot starve between lighter plans.

## [v3.36.3] - 2026-07-14

### Fixed
- **Streaming candle history now accepts Coinbase's inclusive REST end boundary.** The backfill loader discards only the candle at each exact page end while still rejecting out-of-window data, allowing startup and multi-page histories to warm without duplicate boundary candles or additional Coinbase requests.

## [v3.36.2] - 2026-07-14

### Fixed
- **Cold shadow routes no longer fail when their combined candle-readiness diagnostics exceed the bounded result size.** Oversized suppression detail is capped at the existing 500-character contract, so incomplete histories remain safely suppressed and replayable instead of producing evaluation failures.

## [v3.36.1] - 2026-07-14

### Fixed
- **Idle stream subscription invalidation channels no longer reconnect every five seconds on Redis 8.** The listener now uses bounded nonblocking polls, preserving immediate cross-process reconciliation while retaining the periodic database fallback and retrying genuine Redis failures.

## [v3.36.0] - 2026-07-14

### Added
- **Shadow acceptance is now driven by evidence volume and recovery coverage instead of elapsed days alone.** The fail-closed gate requires at least six continuous hours, 100,000 audited trade-bearing closes, three closes from 95% of eligible products, 10,000 comparable REST samples, complete retained-series validation, exact restart-boundary candle completion, and same-generation live reconnect recovery. Acceptance and parity evidence must share the exact requirement generation, so a restart or membership change cannot reuse stale comparison totals.
- **Shadow stream membership now reacts to committed configuration changes across processes.** Tenant-free Redis wake-ups cover bots, normalized bot pairs, accounts, positions, category policy, and bulk ORM changes only after the outer transaction commits, with the existing 60-second authoritative database reload retained as a failure fallback.
- **Shadow product discovery now refreshes from a bounded shared public source.** An hourly, single-flight public Coinbase product snapshot discovers listings and delistings without bypassing cache or consuming candle repair/parity budgets, while live status events update a fail-closed overlay outside websocket receive loops.
- **Shadow stream subscriptions now reconcile safely without increasing Coinbase REST pressure.** A bounded periodic DB reload updates multi-bot public candle requirements, activates missing products through paced additive socket messages, and keeps empty-start supervisors ready for later bots without wiring strategy evaluation or execution.
- **Shadow evaluation now has account-scoped subscription routing.** An immutable multi-bot index preserves financial `account_id` scope across public candle requirements and fastest-close fan-out without enabling strategy calls, orders, or changing REST monitor ownership.
- **Shadow evaluation state now has bounded atomic Redis primitives.** Two expiring, cluster-compatible keys per account hold capped route state and monotonic watermarks, while Redis-time token leases atomically claim, commit, release, and recover evaluations without creating keys per candle.
- **Shadow evaluation now has immutable candle snapshots and a bounded scheduler foundation.** Exact as-of snapshots capture each bot's own lookbacks under the candle-pipeline lock, while fixed FIFO workers enforce route, global-pending, and per-account-pending limits with exact overflow and shutdown replay. Lifecycle transitions are serialized, and analysis plus Redis margins must fit inside the injected state's actual fencing lease. The scheduler remains unwired and cannot call strategies, add Coinbase requests, emit signals, or place orders.
- **Shadow evaluation now has an account-safe, read-only strategy adapter and durable indicator continuity.** The unwired adapter reloads the exact bot/account/category owner and exact-account position, reapplies current listed/stable/category and candle-requirement policy, evaluates only fully closed stream snapshots, and suppresses missing product-cache, AI, or live-spread routes rather than adding external traffic. Raw phase flags remain explicitly non-executable until later decision gates exist. Prior indicators are bounded and committed atomically with each fenced route watermark so crossing state survives suppression, retries, slow timeframes, and restarts without mutating bots, positions, diagnostic rows, orders, or REST monitor caches.
- **Open positions now retain their frozen stream history requirements.** Standing subscriptions derive new-entry candles from current bot config and separately max-merge each exact-account position's frozen config, so bot edits or stops cannot silently remove DCA/exit timeframes. Same-user and different-user foreign-account positions cannot expand another account's stream retention.
- **Shadow strategy evaluation can now be activated independently from ingestion without changing trade ownership.** A separate default-off flag wires the existing read-only evaluator to every fastest-timeframe close only after history warm-up and subscription reconciliation. Fixed workers preserve exact account/category scope, reload current bot state, and keep REST as the sole execution owner.
- **Pending shadow evaluations now survive process restarts.** Compact account-scoped Redis journals reserve close work atomically in per-account batches, cap both account and global backlog, rebuild immutable as-of snapshots from the shared pipeline, and acknowledge only committed, deduplicated, or stale work.
- **Shadow evaluator capacity is now visible before activation.** Stream health reports aggregate route, in-memory backlog, durable journal count/account/byte usage, completion, deduplication, timeout, overflow, stale, and failure counters without exposing tenant identifiers. Utilization above 80%, evaluation failures, and unavailable Redis telemetry emit explicit alerts.
- **Shadow strategy decisions now have bounded, restart-safe REST comparison evidence.** REST and stream share phase-applicable candle inputs and effective strategy config, bind exact history plus current price and account-scoped position context, and classify input/config/prior/position/decision differences atomically. Failed post-commit observations replay before newer closes without rerunning strategy. Exact active-route admission, per-account queue limits, and newest-close coalescing prevent unsupported accounts or fast stream routes from starving fair-sliced comparisons. REST remains the sole execution owner until production evidence passes.

### Fixed
- **Offline and removed stream products can no longer return through stale refresh state.** Newer status watermarks survive cached product refreshes and failed reconciliation; transiently offline products keep a bounded socket watch for live recovery while their trades are ignored, and confirmed removals are unsubscribed and pruned from reconnect plans and health coverage without disconnect-driven candle repair.
- **Public and authenticated Coinbase product caches can no longer contaminate each other.** The unauthenticated product universe has its own single-flight cache key, preventing account-derived snapshots from becoming the stream's public membership source.
- **Streaming subscription churn can no longer leave stale or unsafe shadow state.** Requirement changes prune removed candles, builder deduplication, parity samples, and acceptance membership; failed activation stages retry before the new index commits, stale in-flight repairs are discarded, and stopped bots retain only exact-account open-position pairs.
- **Shadow claim retries can no longer lose work after an ambiguous Redis timeout.** Each queued close keeps one stable fencing token, renews only its own resumed lease, distinguishes another owner's pending lease from a completed watermark, and preserves oldest-close ordering across capacity deferral and shutdown replay.
- **Shadow streaming no longer mistakes quiet markets for missing Coinbase candles.** Acceptance now measures trade-bearing one-minute buckets, sparse REST histories and rollups remain valid, and only explicit transport or late-trade gaps enter bounded repair, preventing thin pairs from causing endless replay without increasing Coinbase request limits.
- **Shadow repair and parity evidence now fail closed.** Gap markers clear only when REST returns the affected bucket, late-trade repairs require corrected OHLCV content, fresh telemetry cannot hide stalled parity comparisons or candle progress, and restored future-dated progress is rejected.
- **Historical Coinbase trade snapshots no longer create incomplete candles or permanent repair loops.** Snapshot trades seed deduplication only; live updates build streaming candles, while REST remains authoritative for startup and reconnect buckets.
- **Shadow parity health can no longer expire behind slow REST comparisons.** A separate bounded publisher refreshes parity telemetry every minute while comparisons continue under the existing shared request budget.
- **Failed shadow evaluations can no longer let newer closes overtake durable replay.** The coordinator retries each route's oldest journaled close first, leaves timeouts and errors unacknowledged, and contains evaluator failures without disconnecting Coinbase ingestion or increasing REST traffic.
- **REST comparison now refuses oversized candle histories instead of trimming them into false parity.** The REST previous-indicator cache also includes `account_id`, preventing same-user or different-user accounts from sharing crossing state.
- **Open-position lookup now enforces the bot's exact financial account.** Same-user and different-user foreign-account positions can no longer influence authoritative REST strategy analysis, frozen configuration, prior indicators, or comparison context.
- **Shadow results can no longer commit after their subscription changes mid-analysis.** The scheduler revalidates immutable bot/account/category/config membership immediately before the fenced state commit and releases stale work without updating prior state or comparison evidence.
- **Position and crossing-state lookups can no longer bleed across financial accounts.** All active-position/count and deal-cooldown reads now include the bot's exact `account_id`; the shared previous-indicator cache is keyed by account, bot, and product.

### Changed
- **The stream acceptance evidence window now waits for complete candle-history warm-up.** Cold series remain visibly fail-closed without being mislabeled as five-minute repair failures, pending availability evidence survives restarts, and the default one-second lateness window leaves time to meet the two-second publication SLA.

## [v3.35.0] - 2026-07-13

### Added
- **Streaming market-data groundwork is now available behind disabled, shadow-only safety flags.** Typed trade, ticker, candle, and health contracts plus recorded protocol fixtures establish the testable foundation for moving broad pair evaluation away from per-cycle REST requests without changing live trading behavior.
- **Coinbase stream messages and subscriptions now have tested, network-free building blocks.** The parser and planner strictly handle public trade, ticker, heartbeat, and product-status messages, deterministically balance products across connections, and produce paced heartbeat-first subscription plans without changing trading behavior.
- **A disabled-by-default Coinbase shadow-stream supervisor can now collect broad market events without affecting trades.** When explicitly enabled on the fenced trading process, it uses bounded connection shards, paced subscriptions, capped reconnect backoff, and short-lived Redis health snapshots; it remains forcibly shadow-only and never invokes candle, strategy, signal, or execution paths.
- **Streaming trades now have a standalone, bounded candle-construction core.** It deterministically builds immutable UTC one-minute candles despite duplicate or out-of-order events, quarantines late/future-skew corrections, retains requirement-sized history, and derives every supported closed timeframe through the existing aggregation formula; it is not yet connected to live strategy evaluation.
- **Streaming candle recovery now has standalone, bounded persistence tools.** Compact timeframe-aware Redis checkpoints and globally paced, request-budgeted public REST backfill can fairly rotate deferred products while restoring or repairing immutable candle history without storing raw trades, increasing live Coinbase traffic, or changing strategy behavior; startup REST repair remains pending.
- **The shadow stream supervisor now builds and checkpoints live one-minute candles.** One shared pipeline restores the latest public checkpoint per product, quarantines startup and reconnect buckets until full coverage resumes, closes only each healthy shard's products using a validated lateness window, and bounds Redis restore/write pressure; it still cannot evaluate strategies or place orders.
- **Shadow streaming now warms every active Coinbase bot's full candle requirements through one bounded recovery coordinator.** REST and streaming share the same indicator/batch lookbacks, public histories max-merge across bots, exact-account open-position pairs remain covered, and hierarchical rollups keep weekly/monthly inputs within the global request budget. Startup and gap repair preserve candles published during in-flight REST calls, restore all required checkpoints, back off thin or unchanged markets, and cannot terminate WebSocket ingestion; the feature remains disabled by default and cannot evaluate strategies or trade.
- **Shadow streaming now measures its closed candles against bounded Coinbase REST samples.** A fair latest-candle queue shares a 20-request/minute, one-request/second background budget with candle repair while reserving capacity for both owners, distinguishes normal REST publication lag from missing/divergent OHLCV, publishes bounded rolling metrics, and keeps unknown or repeatedly mismatched public series fail-closed until restored parity proves recovery. Parity quarantine cannot create REST repair traffic, and bounded state exhaustion retries safely instead of latching permanently. This remains disabled by default and cannot evaluate strategies or place orders.
- **Shadow-stream acceptance is now measurable instead of inferred.** Durable bounded telemetry counts every configured one-minute close, missing and late publications, confirmed `market_trades` coverage, raw socket bytes, sequence gaps, repair-SLA age, heartbeat freshness, and seven-day continuity. A read-only checker fails closed on stale/missing evidence and still requires an explicit CPU/memory/network/Redis budget review before Phase 4. Coinbase's documented Go-style heartbeat timestamp is accepted without weakening trade/event timestamp validation. Streaming remains disabled by default and cannot evaluate strategies or trade.
- **Shadow-stream resource approval now requires reproducible evidence.** A read-only 15-minute sampler supports combined and split production topologies, calculates paired CPU and WebSocket-ingress rates, aggregates stream Redis memory, continuously probes API roles, detects restarts/counter resets, and checks service/kernel logs for trading-leader loss or OOM events. Missing or malformed evidence fails closed, and the example environment now documents every disabled-by-default stream setting.

## [v3.34.0] - 2026-07-12

### Added
- **Indicator logs now show the bot's actual latest monitor-pass coverage.** The modal separates configured, eligible, selected, completed, timed-out, errored, deferred, and retained-detail counts so intentionally sparse diagnostic logs no longer look like missing pair evaluation.

## [v3.33.48] - 2026-07-12

### Fixed
- **Delist-risk coins now stay distinct from manually blacklisted coins in bot configuration.** The bot editor shows the same account-aware DELIST_RISK count as Settings, and bots only scan those pairs when DELIST_RISK is explicitly enabled while continuing to manage any existing open positions.
- **Repeated timeout retries can no longer consume every fair-scan slot indefinitely.** Retry pairs still run first, while normal pair coverage keeps advancing even when the same markets repeatedly hit the watchdog.

## [v3.33.47] - 2026-07-12

### Changed
- **Timed-out pair scans now carry forward into the next cycle instead of waiting their turn in the normal fair slice.** When a pair hits the 120s watchdog, it is queued for immediate retry on the next pass so hot opportunities do not get stranded behind broad scan breadth.

## [v3.33.46] - 2026-07-12

### Changed
- **Exchange-client construction decomposed for maintainability — no behavior change.** The 213-line account-to-exchange-client resolver is now a small orchestrator dispatching to focused per-exchange builders (Coinbase, ByBit, MT5 bridge, DEX wallet, paper trading) plus a separate prop-firm guard wrapper. Credential decryption lives in exactly one place per exchange; caching and account scoping are unchanged. Completes the trading-path god-function cleanup (size-control pass 2, release 2).

## [v3.33.45] - 2026-07-12

### Changed
- **Monitor cycle summaries now show scan breadth and cache pressure at a glance.** The live summary now reports unique pairs seen in the cycle, plus the current empty-candle and pair-quality cache sizes so we can tell whether the scanner is spreading out or getting stuck on thin markets.

## [v3.33.44] - 2026-07-12

### Changed
- **Wide scanners now learn a live pair-quality score from candle outcomes.** Repeated empty candle windows push a pair toward the back of the fair slice, while healthy pairs stay toward the front so the scanner spends more of its budget on markets that are actually producing data.

## [v3.33.43] - 2026-07-12

### Changed
- **Empty candle logs now spell out why a pair came back blank.** Coinbase candle fetches now distinguish between unsupported/delisted 404s and valid 200 responses that simply had no candles in the requested window, and the public fallback path mirrors the same reason tags.

## [v3.33.42] - 2026-07-11

### Fixed
- **Empty candle responses now get a short negative cache instead of being retried every cycle.** Dead or illiquid pair/timeframe combinations stop burning exchange calls back-to-back, but the cache expires quickly so we still retry soon if candles start appearing again.

## [v3.33.41] - 2026-07-11

### Changed
- **Pair analysis now skips live spread lookups unless a strategy can actually use them.** Candle-only bots no longer pay for an extra ticker call on every pair, which trims work from the 120s timeout path.

## [v3.33.40] - 2026-07-11

### Added
- **Batch analysis now reuses the shared cycle candle snapshot.** RSI and MACD batch bots can now consume the same prefetched product candles that single-pair scans already use, so a warmed cycle does not keep re-querying Coinbase for the same market data.

### Changed
- **Fast 1m scanners now take a wider fair slice of fresh pairs.** The short-timeframe slice budget scales more aggressively with pair concurrency, which should let wide bots cover more candidates per cycle while still respecting the rate guardrails.
- **Batch market-data fetches now short-circuit on preloaded snapshots before retrying exchange fetches.** That trims dead work out of the 120s pair budget and helps the scanner spend more time on actual analysis instead of duplicated candle I/O.

## [v3.33.39] - 2026-07-11

### Added
- **Monitor cycles now prime a reusable market snapshot per product.** Once the shared candle warm-up finishes, the monitor caches the exact candles and current price for each product so pair scans can reuse them without repeating candle assembly inside the pair timeout.

### Changed
- **Pair processing prefers the cycle snapshot before falling back to fresh candle fetches.** That trims more work out of the 120s pair budget and helps the scanner cover more candidates before timeouts cut it short.

## [v3.33.38] - 2026-07-11

### Added
- **Live monitor status now exposes scan breadth and cache reuse.** The pair-monitor status payload includes the current bot/pair concurrency plus the latest cycle metrics and last completed cycle summary, so we can inspect breadth directly without relying on journal luck.

### Changed
- **Prod monitor logging now announces cycle prep and bot-wave breadth.** Each cycle logs how many bots are due, how many warm-up requests were queued, and the active bot/pair concurrency before the wave runs.

## [v3.33.37] - 2026-07-11

### Fixed
- **Multi-bot monitor now warms the shared candle cache once per cycle before fan-out.** Due bots collect a deduped candle plan up front, so common timeframes are fetched once and reused across every bot task.
- **Fast scanners stretch further when the machine has room.** The fair new-entry slice now scales with pair concurrency for short-timeframe bots, increasing breadth without sacrificing the throttle guardrails.

### Changed
- **Monitor cycle logs now include scan breadth and cache reuse.** Each cycle reports bots scanned, pairs requested versus processed, deferred pairs, and candle cache hits, misses, fresh fills, and slice reuse.

## [v3.33.36] - 2026-07-11

### Fixed
- **Bot scans now reuse a shared candle cache across all lookback sizes** so one fresh candle bundle can feed multiple bots and multiple indicator windows without repeating Coinbase fetches.
- **Indicator-based bots no longer burn an extra price lookup per pair**; the current price is derived from the same candle bundle used for the indicator calcs.
- **Fast bots get a slightly larger fair slice of new entries** when their configs explicitly use short timeframes, so they can cover more candidates without starving other bots or over-throttling Coinbase.

### Changed
- **Fast USD sample bots now advertise their scan budget explicitly** with `max_new_pairs_per_cycle`, so the preset UI matches the scheduler behavior.

## [v3.33.35] - 2026-07-11

### Changed
- **Six oversized backend modules decomposed — no behavior change.** The PDF report generator, report data service, application entrypoint, chat service, portfolio service, and limit-order monitor were each split into focused modules along their natural seams (all were within ~150 lines of the 1200-line file cap). Every move is a verified verbatim relocation; the full test suite (8,100+ tests) passes unchanged after every step.

### Added
- **File- and function-size guard test** — the suite now fails if any application module exceeds the size cap (ratcheted down to 1130 lines after these splits) or any single function exceeds 300 lines, so oversized files can no longer creep back in.

## [v3.33.34] - 2026-07-11

### Fixed
- **Installer test harness no longer leaks sockets** — the GUI-installer server tests shut the test server's request loop down but never closed its listening socket, and left HTTP responses unclosed; under strict warning enforcement these surfaced as garbage-collector warnings. The server now runs in a context manager that closes the socket, and every response is explicitly closed.

## [v3.33.33] - 2026-07-11

### Changed
- **Internal package reorganization for maintainability — no behavior change.** The flat services directory (60+ files) is now organized into six domain subpackages (monitors, reports, account, rebalance, speculative, chat); ten modules that had accumulated at the application root moved into their proper packages (trading engine, monitor, indicators, exchange clients, services); and account and news API routers each got a dedicated subpackage mirroring the existing bot-router layout. Every move is a pure rename with all references updated — the full test suite (8,100+ tests) passes unchanged after every step.
- **Two circular-import knots untangled** — the rate-limiter persistence backend and the AI grid optimizer no longer import their callers; each dependency now points one way.

### Added
- **Architecture guard test** — a new test builds the backend import graph and fails if anyone introduces a top-level import cycle, an upward layering violation (business logic importing API routers), or grows the known deferred-import cycles. The remaining intentional deferred imports are individually documented in the code.

### Removed
- **Dead code**: an unreachable duplicate indicator module that had been fully shadowed by the indicators package.

## [v3.33.32] - 2026-07-10

### Fixed
- **Intermittent test-suite warning eliminated** — tests that deliberately cancel orders mid-operation could leave an aiosqlite worker thread delivering its result after the test's event loop closed, surfacing as a flaky warning attributed to unrelated tests. The test harness now filters exactly that benign teardown race (verified against upstream aiosqlite through 0.22.1, which has no closed-loop guard) while passing every other thread exception through unchanged.

## [v3.33.31] - 2026-07-10

### Fixed
- **System status, dashboard, and settings endpoints no longer fail for paper-default users** — three divergent copies of the "resolve the user's Coinbase client" logic were consolidated into one; two of them didn't exclude paper-trading accounts, so the credential-less default paper account created at signup was selected first and returned 503 errors on those endpoints.
- **Mixed-case email lookups** — user-by-email lookups now normalize case, so a mixed-case input (e.g. from the admin-bootstrap installer) can no longer miss an existing account.
- **Close-short order reconciliation retries properly** — the short-position buy-back path now uses the shared exponential-backoff fill reconciler instead of a divergent flat 3-second retry loop.

### Changed
- **One authoritative implementation for drifted duplicate logic** — fill reconciliation, order-response parsing (PropGuard block detection, order-id extraction, pending-order construction), precision flooring, mark-price/spread math, and the unconfirmed-fill bookkeeping skeleton each now have a single shared implementation used by every trading path.
- **Bull-flag and standard-scanner rebalancer gates now agree** — both entry paths use the same budget-utilization and overweight formulas, so a bot gets the same gate decision regardless of strategy (the bull-flag path also now honors the legacy reserved-balance fallback the main path always had).
- **Manual market-sell logic moved to the service layer** — the trading router is now a thin validation layer; behavior and response shape unchanged.
- **Frontend error and date formatting consolidated** — a dozen hand-rolled API-error extractions now use the shared helper, and short-date displays share one formatter.

## [v3.33.30] - 2026-07-10

### Changed
- **Internal restructuring of the trading engine and bot monitor for maintainability** — the sell executor and multi-bot monitor were each split into focused modules, and the four largest functions (bull-flag processing, expense coverage, panic sell, buy execution) were decomposed into clearly named steps. No behavior change: the full test suite (8,000+ tests) passes unmodified, including the order cancellation-safety regression tests.

## [v3.33.29] - 2026-07-09

### Security
- **Read-only account members can no longer write or delete bot diagnostic logs** — creating scanner logs, clearing scanner logs, and creating AI reasoning logs on a shared account now require manager (write) access; view-only members keep read access.

### Fixed
- **Telegram /positions and /pnl no longer mix paper trading into real-money summaries** — both commands now exclude paper-trading accounts, so simulated profits can't inflate (or deflate) the reported real P&L.
- **Silent balance-lookup failures are now visible** — a failed ETH balance fetch, portfolio equity lookup, or spread calculation is logged instead of being silently treated as zero/absent.

### Changed
- **Auth helper functions moved to the services layer** — password hashing/verification and user-by-email lookup now live in one shared module, removing an upward routers-layer import and two legacy re-export shims.
- **Clearer naming for rebalance responses** — the settings-response builder was renamed to avoid colliding with the rebalance status builder.

### Removed
- **Three unused frontend components deleted** (TradingChart, ConditionalStrategyForm, PermissionGate) — none were referenced anywhere in the app.

### Added
- **Cancellation-safety "money tests" for the remaining order-finalize paths** — short-open, limit-buy, and close-short spans now have regression tests proving a watchdog cancel mid-fill still books the trade, plus a test that short entries defer on an exhausted pair time budget.
- **Telegram router test coverage** — settings CRUD is proven user-scoped and the webhook drops commands from unknown chats or when commands are disabled.
- **Rebalance-status cache tests** — the per-account TTL cache is proven to actually serve warm hits (protecting the account owner's Coinbase rate quota) and to bypass caching for paper accounts.

## [v3.33.28] - 2026-07-10

### Fixed
- **Timeout-hardening for live order booking** — trade finalization now runs cancellation-safe when a pair watchdog fires, reducing the risk of a live exchange order being left without a matching database record.
- **Bot monitor timeouts for wide bots** — per-bot watchdogs now scale from the bot's slice-bounded pair workload and pair concurrency instead of using one flat timeout, so legitimate wide-bot cycles are less likely to be cancelled while still preventing hangs.
- **Timeout budgets account for existing positions** — bots with more open-position pairs than their current max-deals setting still receive enough monitoring budget to check every open position plus the new-pair slice.
- **Paper-account detection consistency** — trading execution paths now use the shared paper-exchange detector for sync and async clients.

## [v3.33.27] - 2026-07-09

### Fixed
- **Spread condition log labels** — live spread checks no longer display a candle timeframe in indicator logs, because bid/ask spread is measured from ticker/order-book data rather than a timeframe candle.

## [v3.33.26] - 2026-07-09

### Fixed
- **Test suite restored to zero failures and zero warnings** — nine tests left stale by recent behavior changes (account-scoped trade history and balances, seasonality wording, grid-order cancel status spelling) were brought up to date, and a new test locks in the trade-history tool's fail-closed behavior when no account scope is present.
- **Test runs no longer touch the real development database** — the update-script migration tests could record fake migration entries in the live dev `trading.db` ledger, making the next full test run fail; they now run fully isolated.
- **Signal-processor tests exercised the wrong path** — a mock made the live-exchange path silently behave as paper trading during tests; live-path behavior is now genuinely tested.
- **Test suite runs from any directory** — collection previously broke unless started from a specific folder.
- **Installer deprecation warnings** — the setup wizard no longer uses Python-deprecated timestamp APIs when writing accounts and blacklist seeds.

## [v3.33.25] - 2026-07-09

### Fixed
- **Wide scanner slots still held too long under pair timeouts** — new-entry pair slices are now capped to one pair-concurrency wave, so a 392-pair scanner yields after a much smaller bounded slice while still checking all open-position pairs.

## [v3.33.24] - 2026-07-09

### Fixed
- **Wide scanner bots monopolizing monitor slots** — the trading monitor now slices large new-entry pair scans per cycle while always prioritizing pairs with open positions, so 392+ pair bots yield promptly and other users' bots can be serviced sooner.
- **Bot quote currency drift** — bot create/update now derives `strategy_config.quote_currency` from the configured trading pairs and rejects mixed quote-currency pair sets, so selecting USD pairs cannot persist a stale USDC quote.

## [v3.33.23] - 2026-07-09

### Fixed
- **Queued bots timing out before they start** — the trading monitor now starts the per-bot timeout only after a bot acquires a concurrency slot, so lower-priority/queued bots are no longer marked timed out before they can stamp `last_signal_check` or write indicator logs.

## [v3.33.22] - 2026-07-09

### Fixed
- **Indicator logs blocked by empty candle cache** — the trading monitor no longer caches transient empty candle API responses, so a brief empty Coinbase candle result does not suppress later indicator checks until the candle-cache TTL expires.

## [v3.33.21] - 2026-07-09

### Fixed
- **Trading monitor freeze from DB pool exhaustion** — a hung LLM call (no timeout) would hold its per-pair DB session open forever, eventually exhausting the PostgreSQL connection pool and freezing the entire trading monitor loop. Root cause: `provider.call_with_tools()` in `_call_llm()` had no timeout; if the AI provider hung (network, 404 retry loop, deprecated model), the `asyncio.gather()` for pair/bot tasks never completed, leaking sessions as "idle in transaction" until the pool was full. Three layers of timeout now prevent this:
  - LLM call: 90s `asyncio.wait_for` in `_call_llm()` (ai_spot_opinion.py)
  - Per-pair task: 120s `asyncio.wait_for` in `process_bot()` (multi_bot_monitor.py)
  - Per-bot task: 300s `asyncio.wait_for` in `monitor_loop()` (multi_bot_monitor.py)
  - PostgreSQL safety net: `idle_in_transaction_session_timeout = 15min` set both globally (ALTER SYSTEM) and per-connection (asyncpg `server_settings`) so stuck sessions auto-rollback even if all asyncio timeouts are somehow bypassed.
- **Deprecated Claude model ID** — `AnthropicProvider` and `coin_review_service` default model updated from `claude-sonnet-4-20250514` (404 not found at Anthropic) to `claude-sonnet-4-5-20250929` (current). Pricing table updated with the new model ID.

## [v3.33.20] - 2026-07-09

### Added
- **Sample bot: AI Consistent Profit DCA (USD)** — recommended default template for paper trading: HTF EMA200 trend filter, RSI pullback + dual-timeframe AI moderate entry, RSI-gated geometric DCA, trailing take-profit after 2.5%, hard stop −12%, soft ceiling, APPROVED-only quality filter. Copy from Bots → Sample Bots (USD).

## [v3.33.19] - 2026-07-09

### Changed
- **Single paper-trading helper** (`exchange_is_paper`) used for limit-close apply, partial-fill, and sell-fill notifications (sync or async clients).
- **Safety-order monitor** logs cycle timing like limit-close (`n_orders`, poll/apply ms; `MONITOR safety_order_cycle`).
- **Balances `untracked_usd_available`:** UI only shows the Untracked row when portfolio cache has been loaded (cold start no longer looks like “zero untracked”).

### Fixed
- Architecture docs no longer claim a fixed `PAIR_CONCURRENCY = 5` constant (concurrency is resource-plan + RAM sigmoid).

## [v3.33.18] - 2026-07-09

### Changed
- **Order monitors always use the scoped path** (read → parallel poll → apply); removed the serial legacy loop. Bare `db` injectors use `BoundSessionMaker`.
- **Account balances `untracked_usd` is cache-only** — no nested portfolio exchange fetch on the balances endpoint.
- **Pair processing delay scales with free RAM** (`compute_pair_processing_delay`) so multi-pair bots cycle faster when the box has headroom.
- Limit-order cycle metrics use `MONITOR limit_order_cycle` (not a pseudo-HTTP method).
- `/shipit` docs: production deploy is **`deployment/ship-lightsail.sh` only** (no on-box `npm run build`).

### Fixed
- Paper-exchange detection awaits async `is_paper_trading()` so AsyncMock/async clients do not leave un-awaited coroutines.

## [v3.33.17] - 2026-07-09

### Changed
- **Faster limit-close and safety-order monitoring:** exchange status polls run concurrently (capped) instead of one-by-one, so cycles stay short when many orders are open.
- **Faster multi-account portfolio load:** owned CEX accounts are fetched in parallel (each with its own DB session).
- **Faster account balances:** independent wallet and price reads fan out together instead of seven serial exchange calls.
- Limit-order monitor logs cycle timing (`n_orders`, poll/apply ms) for ops visibility.

### Added
- `ORDER_STATUS_POLL_CONCURRENCY` constant (default 8; set to 1 for serial fallback).
- Performance analysis report: `docs/performance-analysis-2026-07-09.md`.
- PRP: `docs/PRPs/performance-hot-paths.md`.

## [v3.33.16] - 2026-07-09

### Fixed
- **Unpinned wealth defaults are owned-only:** completed trade stats, realized P&L, and positions list no longer include membership-shared accounts when `account_id` is omitted. Pinning a shared account still works (spouse viewing that account).
- **Default balances** (no `account_id`) pick the user’s **owned** primary CEX, never a shared membership account.
- **Unpinned risk alerts** evaluate **owned** accounts only (not accounts shared with the user).

### Added
- `wealth_account_ids()` helper: unpinned → owned; pinned → accessible.

## [v3.33.15] - 2026-07-09

### Fixed
- **User-level portfolio is owned accounts only.** Shared memberships (spouse observe/manage) are access grants and are no longer summed into “my wealth.” Shared accounts stay on their own account page. Response `scope` is `owned_accounts`.

## [v3.33.14] - 2026-07-09

### Fixed
- **User-level portfolio merges each owned CEX account’s own holdings** (no more default-wallet + multi-account positions mashup). Response includes `scope` and `account_ids`.
- **Aggregate USD value requires `account_id`** (fail closed, same as market budget / aggregate BTC).
- **AI trade history requires account context** — returns unavailable instead of mixing paper/live history.
- **Orphan bots without `account_id` log at ERROR** so silent non-trading is visible in ops.
- **Bot budget util exposes `budget_data_available`** when exchange aggregates could not be loaded (UI can distinguish “0%” from “unknown”).

### Changed
- Documented `get_coinbase_from_db` as primary-CEX-only (do not use when an Account is already known).
- Deal/attempt number helpers document intentional user-wide odometer (not capital isolation).

## [v3.33.13] - 2026-07-09

### Fixed
- **Account balances always use that account’s exchange client** (not the user’s default CEX) so reserved capital and wallet balances never mix across accounts.
- **Market budget / aggregate BTC refuse `account_id=None`** (raise) instead of summing open positions across every account and user.
- **Bidirectional available-USD/BTC reservation calcs require `account_id`** (same fail-closed guard).
- **Monitor will not trade orphan bots** without `account_id` (no user-default or global exchange fallback).
- **AI `get_trade_history` is account-scoped** when the bot has an account, so paper/other-account history does not feed sizing.
- **Bot list budget util no longer falls back to another account’s aggregates** when a client cannot be built.

## [v3.33.12] - 2026-07-09

### Fixed
- **Seasonality USD-side is dollar stables only** (`USD`/`USDC`/`USDT`/`DAI`) — EUR/GBP pairs are no longer treated as risk-on/off USD bots.
- **Bull-flag account rebalancer gates only the bot’s own quote sleeve** (USDC bots are not blocked merely because free-USD is overweight).
- **TradingView sell webhooks force a market sell** (bypass strategy `should_sell` / limit-TP mark-profit gates) so explicit alerts always execute when a position is open.
- **Partial webhook sells pro-rate budget caps** (`max_quote_allowed`, `initial_quote_balance`) with remaining inventory; average buy price stays consistent.
- **Migration deploy uses a real ledger** (`system.schema_migrations`) so subsequent ships skip recorded files instead of re-running the whole set.
- **Ship health check is quiet during startup grace** (no noisy curl errors on the first probe).

### Changed
- Historical changelog entries for v3.31.2–v3.33.0 rewritten with clearer user-facing notes from release history.

## [v3.33.11] - 2026-07-09

### Fixed
- **Seasonality treats USDC/USDT (and other USD-like quotes) as USD-side**, not only exact `USD` — risk-on/off disable, start gate, and re-enable now cover Coinbase USDC bots.
- **Disabling seasonality re-enables bots it had auto-paused** (clears `seasonality_paused` and restarts them for the chosen scope).
- **Bull-flag honors account-level portfolio rebalancer overweight** (blocks new entries when the quote is overweight), not only bot-level util.
- **Webhook sell `quantity`** sells up to that base size (partial close leaves the position open with reduced inventory).
- **Cancel confirmation polls `get_order` briefly** after a successful cancel so exchange lag does not leave false “still open” rows.
- **Bot API exposes `check_interval_seconds`** on bot responses (including clones).
- **Migration deploy log noise reduced:** idempotent re-runs classify as “Already applied” more reliably; `safe_add_column` prints clear already-applied markers.

## [v3.33.10] - 2026-07-09

### Added
- **Seasonality re-enable:** bots auto-disabled by seasonality are marked `seasonality_paused` and automatically restarted when the mode flips back in their favor (manual stop clears the flag so user intent is not overridden).
- **TradingView webhook `quantity`:** optional base-size override converts to quote notional and is capped by the bot’s engine budget and available balance (never oversizes).

### Fixed
- **Pending cancel confirms terminal state via `get_order`** when available — cancel API success alone does not mark DB canceled if the exchange still reports the order open.
- **Bot rebalancer soft fail-open when utilization is unknown** (API blip / no reserved) instead of permanently blocking new base orders for that cycle.
- **Clone bot full config parity:** check interval, exchange/DEX metadata, rebalancer fields, market type; mints a fresh webhook token when the original had one (never copies the secret or wallet private key).
- **Bull-flag entries honor bot rebalancer overweight** (same idea as other strategies; unknown util soft fail-opens).

### Changed
- Historical changelog stubs for intermediate tags that previously skipped Keep a Changelog sections (see below).

## [v3.33.9] - 2026-07-09

### Fixed
- **Stop/cancel no longer marks pending orders canceled when the exchange cancel fails.** Monitors keep tracking live makers so fills are still booked.
- **Bot stop clears limit-close flags** (`closing_via_limit` / `limit_close_order_id`) so signal sells are not stuck after stop.
- **Seasonality and delist deactivation accumulate running time** via shared `deactivate_bot` (same as HTTP/Telegram stop).
- **Clone bot copies rebalancer participation and market type** so the twin matches config.

## [v3.33.8] - 2026-07-09

### Fixed
- **Telegram and automation bot starts honor seasonality** (same rules as the HTTP Start button). Shared `activate_bot` / `deactivate_bot` helpers keep start/stop parity for runtime stats and order cancel.
- **Automation stop accumulates running time** and clears `last_started_at` (was only flipping `is_active`).
- **Bull-flag entries reconcile the real fill** before booking a position, create a base Trade, and fail closed if the fill is unconfirmed (no more inventing size from the request).
- **Perps TP/SL bracket auto-closes write a Trade row** so history matches manual perps closes.
- **Seasonality docs clarify disable-only behavior** on mode flips (does not auto-restart bots when they become allowed again).

## [v3.33.7] - 2026-07-09

### Fixed
- **Bull-flag entries work on real exchanges.** Buys use `create_market_order(side=BUY)` (the real client API); the old non-existent `create_market_buy_order` call never placed live orders.
- **Bull-flag exits go through the shared market sell path** (cancel pending/limit-close, force market, record fills) instead of marking deals closed without a proper fill.
- **Stopped bull-flag bots only manage exits** — they no longer scan for or open new deals while stopped.
- **Bull-flag positions set `user_id`** and size from bot-level budget (`get_reserved_balance`) when available.
- **Bot rebalancer util uses percentage budgets correctly** (aggregate × `get_reserved_balance`), so enabling rebalancer no longer blocks all new base orders for bots that only use `budget_percentage`.
- **Automation sell-all counts only successful closes**, not every sell attempt.

## [v3.33.6] - 2026-07-09

### Fixed
- **Stop-loss and trailing stops no longer blocked by limit take-profit settings.** Protective exits skip the mark-profit gate, cancel a resting limit-close when needed, and always market-sell (including trailing take-profit).
- **Multi-pair delist cancels resting orders** and **deactivates the bot when no pairs remain** (parity with single-pair delist).
- **Bots with no configured pairs no longer invent ETH-BTC** at read time (`get_trading_pairs` returns an empty list).
- **Deleting a bot cancels its resting exchange orders** first so maker orders are not orphaned.
- **Bot rebalancer overweight gate uses real utilization** from open positions vs reserved capital; if utilization is unknown it fails closed (blocks new base orders) instead of always allowing them.
- **Seasonality mode transitions re-apply automatically** (hourly check) — not only when you toggle the feature on.

## [v3.33.5] - 2026-07-09

### Fixed
- **Seasonality auto-disable cancels resting exchange orders** when bots are turned off for risk-on/risk-off mode.
- **Delist monitor cancels pending orders** when it deactivates a single-pair bot whose product is delisted.
- **Panic sell “stop bots” phase cancels pending orders immediately** (does not wait for the sell phase).
- **AI failsafe market-exits for real.** Stuck limit closes are cancelled and the sell uses `force_market` so a passive limit cannot block profit protection.
- **Position pending-order counts include partially filled orders** (same as open-order list views).
- **Bot configs cannot enable unimplemented dynamic allocation** (rejected on create/update).

## [v3.33.4] - 2026-07-09

### Fixed
- **Force-close a single deal is a true market force-close.** Resting entry/exit limits are cancelled on the exchange first, the sell uses `force_market`, and the API no longer claims “closed successfully” when no fill was recorded.
- **Per-deal Cancel cancels resting exchange orders** (limit close + pending safety/entry) before marking the deal cancelled in the DB.
- **Telegram `/stop` cancels resting bot orders** and accumulates running time (same idea as the HTTP Stop button).
- **Automation start/stop by bot id is scoped to the rule’s account** so a config cannot act on another account’s bots.

## [v3.33.3] - 2026-07-09

### Fixed
- **Bot “Sell All Positions” now market-sells like Panic Sell.** Resting entry/exit limits are cancelled on the exchange first, and sells always use `force_market` so mid limit-close deals are not skipped.
- **Automation “cancel open orders” works again.** It no longer queries a non-existent `PendingOrder.account_id` or `exchange_order_id`; it uses the shared cancel helper and real `order_id`s.
- **Automation stop trading/strategies cancel resting limits** when an exchange client is available (same idea as the bot Stop button).
- **Public market price lookups refuse to return 0.0** (same fail-closed behavior as authenticated price).
- **Pending-order cancel status spelling unified to `canceled`** (matches the model).
- **US Debt milestones hide when debt rate is 0** and non-finite countdowns show “—” instead of `Infinityy…`.

## [v3.33.2] - 2026-07-09

### Fixed
- **US National Debt card no longer shows the same milestone twice.** When the next $1T and $5T round numbers coincide (e.g. both $40T near $39.4T), the second row advances to the next $5T step ($45T) with a countdown from current debt.

## [v3.33.1] - 2026-07-08

### Fixed
- **Panic Sell / Cancel All / Stop Bot no longer leave live exchange orders behind.** Resting limit and post-only orders are cancelled on the exchange before DB state is cleared or a force-market sell is placed, so a panic market sell cannot race a still-open limit close (double-sell risk).
- **Reset Trade History uses the authoritative purge path.** It now cancels open exchange orders, then calls `purge_account_history` (single source of truth), zeroing all bot capital reservations (including bidirectional long/short) and stopping bots with cleared runtime stats.
- **Portfolio market sell reports the size actually sold.** Size is clamped with the same haircut/precision helper as the trading engine, balance is fetched with `force_fresh`, and the API returns the clamped size (plus `requested_size` / `clamped`).
- **Seasonality enable defaults to the current user’s bots.** `scope=all` requires superuser so a settings-write user cannot stop other users’ bots by accident.
- **Aggregate portfolio dust threshold aligned with the Portfolio UI** ($0.10 instead of $1.00).
- **Soft-ceiling bidirectional sizing uses `is_soft_ceiling_enabled`** so column vs `strategy_config` stay consistent.
- **Missing ticker prices raise instead of returning 0.0**, so profit/sizing paths fail closed.
- **Security headers are applied on unhandled 500 responses** via pure ASGI middleware plus a safe exception handler.
- **Short/bidirectional bots cannot be configured with limit/post-only take-profit** (not implemented; validation rejects instead of silently marketing).
- **Dynamic allocation toggle hidden** until the feature is implemented (was a no-op control).

### Changed
- Reset Trade History modal copy clarifies that holdings are not sold and exchange limit orders are cancelled first.

## [v3.33.0] - 2026-07-08

### Fixed
- Pre-latent-bug series baseline: sell/decision edge-case tests and coverage for zero-coverage modules.

## [v3.32.4] - 2026-07-08

### Fixed
- Reset Trade History flushes all trade data per exchange account.

## [v3.32.3] - 2026-07-08

### Fixed
- Dust threshold lowered from $1.00 to $0.10 for portfolio dust handling.

## [v3.32.2] - 2026-07-08

### Fixed
- Market sell fetches actual Coinbase balance before ordering (avoids insufficient-fund failures).

## [v3.32.1] - 2026-07-08

### Fixed
- Allow selling available balance even when Coinbase reports a hold.

## [v3.32.0] - 2026-07-08

### Changed
- Panic sell modal defaults to “Sell All at Market” instead of Cancel.

## [v3.31.9] - 2026-07-08

### Fixed
- Follow-up reliability fixes after the wide-sweep pass (order-path / UI polish).

## [v3.31.8] - 2026-07-08

### Fixed
- Wide-sweep: four bugs and one warning from the multi-pass latent scan (order path and UI).

## [v3.31.7] - 2026-07-08

### Fixed
- Indicator evaluation log shows “Spread %” instead of raw `spread_pct`.

## [v3.31.6] - 2026-07-08

### Fixed
- Mobile layout: bottom of page no longer cut off (`100dvh` instead of `100vh`).

## [v3.31.5] - 2026-07-08

### Fixed
- Clearer restore-reason text for recovered delist-risk coins.

## [v3.31.4] - 2026-07-08

### Fixed
- Coins with a NULL blacklist reason are protected from AI review and delist-classifier overwrites.

## [v3.31.3] - 2026-07-08

### Added
- `>=` and `<=` operators in AdvancedConditionBuilder.

## [v3.31.2] - 2026-07-08

### Fixed
- Spread % condition: `isAggregate=false` so operator/value UI renders correctly.

## [v3.31.1] - 2026-07-08

### Fixed
- **Manually-blacklisted coins are now protected from the weekly AI review.** Previously, the AI coin review could re-categorize a coin you'd manually blacklisted (e.g. OMNI was blacklisted after a delisting announcement, then the weekly review re-categorized it as APPROVED, overwriting the blacklist). The `update_coin_statuses` function now skips any coin already tagged `[BLACKLISTED]`, matching the existing `[DELIST_RISK]` guard.
- **Spread % condition now appears in all condition builders.** The v3.31.0 release only added it to the basic ConditionBuilder, but the AdvancedConditionBuilder (used by DCA bots like "MACD (USD)") and the PhaseConditionSelector have separate indicator registries. All three now include Spread %.
- **Indicator dropdowns are now sorted alphabetically** in all three condition builders (ConditionBuilder, AdvancedConditionBuilder, PhaseConditionSelector).

## [v3.31.0] - 2026-07-08

### Added
- **Spread % condition** for DCA bot entry and DCA safety-order triggers. Users can now add a "Spread %" condition to any phase (base order, safety order, or take profit) in the condition builder, comparing the live bid-ask spread (as a percentage of mid price) against a threshold. Supports all operators (`>`, `<`, `≥`, `≤`) and the NOT modifier, so you can block buys when the spread is too wide (e.g. `NOT spread > 0.5%` to require a tight book) or only buy when the spread is wide (e.g. `spread > 1.0%` for a wide-spread strategy). The spread value is fetched live from the Coinbase ticker on each signal check and shows up in the signal conditions log alongside RSI, MACD, etc.

## [v3.30.1] - 2026-07-08

### Fixed
- The Settings page now correctly shows the count of coins in the "Delist Risk" category instead of always displaying "Delist Risk (0)". Three bugs in the BlacklistManager component caused `[DELIST_RISK]`-tagged coins to be miscategorized as "Blacklisted": `getCategoryFromReason` did not check for the `[DELIST_RISK]` prefix, `categoryCounts` did not initialize `DELIST_RISK` in its counts object, and `getReasonText` did not strip the `[DELIST_RISK]` prefix when displaying the reason text.

## [v3.30.0] - 2026-07-07

### Added
- New **"Delist Risk"** coin category with an automatic classifier that flags coins at risk of a Coinbase delisting. A daily job screens coins by measurable Coinbase liquidity signals (low/declining 24-hour & 30-day volume, deep price decline, wide spread), then runs an AI fundamentals re-review on the flagged candidates before tagging confirmed ones — with the reason shown on hover. It's a first-class category you can allow/disallow **per bot** (bots exclude it by default, so they stop opening *new* positions in at-risk coins; existing positions are still managed/sold normally). It never overrides a coin you've manually blacklisted, and it restores a coin's prior category if its metrics recover. Motivation: the existing categories score project fundamentals, not Coinbase liquidity — so a solid-looking coin (OMNI) could be "Approved" yet still get delisted.

## [v3.29.0] - 2026-07-07

### Changed
- Closing a position at market on a coin whose Coinbase order book is in "limit-only mode" (which Coinbase does ahead of a delisting/suspension) now **automatically falls back to a limit close at the best bid**, so the close still goes through instead of erroring. If there's no bid to place against, you still get a clear message to use Limit Close manually. (The limit-close creation is now a shared helper used by both the manual limit close and this fallback.)

## [v3.28.1] - 2026-07-07

### Fixed
- Closing a position at market on a coin whose Coinbase order book is in "limit-only mode" (which Coinbase does ahead of a delisting/suspension) now returns a clear, actionable message — "this market is in limit-only mode, use Limit Close" — instead of a confusing generic "An internal error occurred." Use a limit close to exit such positions.

## [v3.28.0] - 2026-07-07

### Added
- The coin's category badge (Approved / Borderline / Questionable / Meme / Blacklisted, with the reason on hover) now also appears in the **Closed Position history** next to the pair — matching the open-deals view, so you can see at a glance what category each closed deal's coin was in.

### Fixed
- Automatic OS security-update restarts (Ubuntu's unattended-upgrades bouncing the backend after a Python/library patch) no longer leave a spurious error traceback in the logs — the scheduled account-snapshot job now handles the shutdown cancellation cleanly.

## [v3.27.2] - 2026-07-06

### Fixed
- Post-Only Limit base orders no longer risk leaving an empty, stuck deal open when there's momentarily no bid to rest a maker buy on. The order is now cleanly aborted (a new deal is marked failed and retried on the next signal; a safety-order skip just continues) instead of silently creating a zero-fill open position that would also block future entries.
- Routine login-token expiry is no longer logged as an error. The app transparently refreshes expired access tokens, so that's now debug-level instead of cluttering the logs with benign "Signature has expired" messages. Genuinely malformed or bad-signature tokens are still logged as warnings.

## [v3.27.1] - 2026-07-06

### Added
- Post-Only Limit is now selectable as a **bot-level** execution type in the bot editor (Base Order, Safety Order, and Exit execution dropdowns) — set a whole bot to maker-only orders, not just individual deals. Existing bots and deals are unaffected; the default stays Market.

## [v3.27.0] - 2026-07-06

### Added
- Post-only limit execution mode with a per-deal switch (Deals view): flip an individual deal between **Market** (immediate fill, taker) and **Post-Only limit** (maker-only, ~0.60% fee guaranteed, passive fills that never cross to the taker side). Switching a deal cancels any resting order so it re-places in the new mode. Nothing is changed automatically — every deal stays on Market until you toggle it, with a confirmation prompt.
- Deals now show live limit-order status: which order it is (Entry / Safety #N / Exit), whether it rests on the **bid** or **ask**, whether it's post-only (maker), and its **partial-fill progress** (e.g. "42% filled") — matching how Coinbase surfaces partial fills.

## [v3.26.1] - 2026-07-06

### Added
- The Exchange Fees badge now includes a "Check fee tier on Coinbase" link to Coinbase's advanced-fees page, so you can jump straight to the source to confirm your live tier.

## [v3.26.0] - 2026-07-06

### Added
- Exchange fee tier is now shown on each live Coinbase account (expand the account under Accounts): current pricing tier, maker/taker rates, and trailing 30-day trading volume — pulled live from Coinbase and cached hourly. This is the figure that drives the fee-adjusted take-profit floor, so it's now visible right where you manage accounts.

## [v3.25.2] - 2026-07-03

### Fixed
- "AI Review" in Settings → Coin Categories no longer fails with a 500 error when multiple exchange accounts exist. It now selects an account that actually has API credentials to fetch the coin list, instead of picking a default account that may have none.

## [v3.25.1] - 2026-07-03

### Fixed
- Set the real license-signing public key now that the licensing server side is deployed, replacing the placeholder that shipped in v3.25.0. License activation tokens are now verified against the correct key. A safeguard test now rejects an invalid or placeholder key so this can't regress silently.

## [v3.25.0] - 2026-07-03

### Added
- A `zenithgrid --activate-license=<key>` command that activates a license against the ZenithGrid licensing service and stores a signed, cryptographically verified token locally. This is the client half of a license activation system whose server half (issuing and managing licenses) isn't deployed yet, so this command won't work against production until that's live — it fails cleanly with a clear error in the meantime rather than crashing.

## [v3.24.0] - 2026-07-03

### Added
- A `zenithgrid --fingerprint` command that prints a stable, cross-platform hardware identifier for the machine it runs on. This is the first building block toward node-locked licensing for the binary distribution — it doesn't enforce anything yet, but gives a real identifier that can be used for future license activation.

## [v3.23.0] - 2026-07-03

### Added
- A `single_user_mode` setting that hides multi-user-only features (account sharing, friends, chat, and multiplayer games) — automatically enabled for the compiled binary distribution, since it's a single-person local trading tool, not a multi-tenant service. The standard multi-user deployment is unaffected. When enabled, the corresponding API endpoints are not mounted and the corresponding navigation is hidden in the UI.

## [v3.22.2] - 2026-07-02

### Added
- The binary installer can now set up ZenithGrid to start automatically on login/boot. On macOS it installs and loads a LaunchAgent pointing directly at the standalone executable; on Linux it creates a systemd unit and gives the exact commands to install it (installing system-wide services requires `sudo`, which the installer doesn't run unattended). This closes the last remaining gap in binary-mode installation.

## [v3.22.1] - 2026-07-02

### Fixed
- The binary installer's browser setup wizard now correctly skips steps that don't apply to a standalone binary install (installing Python packages, building the frontend) instead of showing them as required. It automatically detects a compiled binary distribution and jumps straight to database setup. Verified end-to-end through an actual browser session, not just direct API calls.

## [v3.22.0] - 2026-07-02

### Added
- **Standalone binary installer (`deployment/build-installer-binary.sh`), second slice of binary distribution.** Compiles the existing GUI setup wizard into its own binary (`zenithgrid-installer`), shipped alongside the app binary. It detects when it's installing a compiled binary instead of a source checkout and routes database/admin-account bootstrap through the app binary's new one-shot CLI modes (`zenithgrid --init-db`, `zenithgrid --create-admin`) instead of a Python virtual environment that a binary distribution doesn't have. Redis setup is unchanged (the existing Homebrew-based install/start flow works as-is). Verified end-to-end against a genuinely empty install directory: Redis check, `.env` + database creation, admin account creation, and login all work correctly. The browser wizard's step-by-step UI isn't binary-mode-aware yet — see `deployment/README-binary-build.md` for what's left.

### Changed
- The compiled app binary (`zenithgrid`) now builds as a directory of files (`--standalone`) instead of a single compressed executable (`--onefile`), after finding that onefile silently dropped command-line arguments for this app's specific dependency set — breaking the new `--init-db`/`--create-admin` modes while normal serving looked unaffected. See `deployment/README-binary-build.md`.
- Extracted admin-user creation into a single shared implementation (`backend/app/services/admin_bootstrap.py`), used by both the installer and the CLI mode. Incidentally fixes a latent bug where the previous implementation only worked against SQLite and would have silently created accounts in the wrong database on a PostgreSQL-configured install.

## [v3.21.0] - 2026-07-02

### Added
- **Proof-of-concept standalone binary build (`deployment/build-binary.sh`).** Compiles the backend and embedded frontend into a single self-contained executable with Nuitka — first step toward distributing ZenithGrid as a licensed self-hosted binary (see `docs/PRPs/executable-licensing.md`). Local macOS only for now; no licensing, code signing, or cross-platform builds yet. See `deployment/README-binary-build.md` for what was learned building it.

### Changed
- Centralized 9 places across the backend that resolved filesystem paths relative to their own source file into a single shared helper (`backend/app/utils/resource_paths.py`) so the app can correctly locate its frontend assets, caches, and repo root whether running from source or compiled into a binary. No behavior change in normal dev/prod use.

## [v3.20.3] - 2026-07-01

### Fixed
- **Bidirectional bots' "Enable Dynamic Allocation" toggle silently did nothing.** Both code paths behind the toggle were identical (the feature was never actually implemented), so a bot with it enabled just used the static long/short budget split with no indication anything was different. It now logs a warning when enabled so this is visible instead of silent. No bots (dev or prod) currently use this toggle, so no live behavior changes.
- Removed a vestigial `if/else` in the account dust-sweep endpoint where both branches called the exact same function — dead code from an earlier refactor, no behavior change.

## [v3.20.2] - 2026-07-01

### Fixed
- **"Price Change %" bot conditions always silently failed.** The condition type was never actually implemented — it unconditionally returned no value, so any bot using it could never trigger. It's now computed as the % change from the previous candle's price. No existing bots (dev or prod) used this condition, so nothing changes for running bots; the type is now usable going forward.
- **VWAP's "Increasing"/"Decreasing" conditions had the same gap-vs-trend bug fixed for SMA/EMA in v3.20.0.** Those operators measured whether the price-to-VWAP gap was widening rather than whether VWAP itself was trending, and (like the earlier SMA/EMA case) were unreachable in one of the two condition-editor UIs. Both are now fixed and consistent with SMA/EMA. No existing bots used VWAP conditions, so this is a no-op for running bots.

## [v3.20.1] - 2026-07-01

### Fixed
- **The SMA/EMA "Increasing"/"Decreasing" operators added in v3.20.0 were actually unreachable in the bot editor's condition UI.** The main condition builder explicitly excluded SMA/EMA from the set of indicators offered those operators, and a second, more restrictive condition editor only offered SMA/EMA a hardcoded "Crossing Above"/"Crossing Below" pair (missing `>`, `<`, `=` too). Both now expose the full operator set, matching RSI/MACD/etc.

## [v3.20.0] - 2026-07-01

### Changed
- **SMA/EMA "Increasing"/"Decreasing" conditions now check the average's own trend, not price's position relative to it.** Previously these operators measured whether the gap between price and the average was widening — a value that could increase even while price itself was flat or falling as the average moved instead. Now `increasing`/`decreasing` (with magnitude) on an SMA/EMA condition asks "is the average itself rising/falling," letting a rule like "price crosses above the SMA" + "SMA increasing" express "crossing above a genuinely rising average" — which existing `>`/`<`/crossing operators on these conditions can't distinguish on their own. `>`, `<`, `crossing_above`/`crossing_below` are unaffected and still compare price to the average as before.

## [v3.19.1] - 2026-07-01

### Changed
- **Renamed "SMA Cross"/"EMA Cross" conditions to "SMA"/"EMA"** in the bot condition builder, phase condition selector, and indicator logs. The "Cross" suffix implied these only supported crossing detection, but like RSI and MACD they support the full operator set (>, <, crossing above/below, increasing, decreasing) — the new names match how RSI/MACD are already labeled. Purely a display-label change; the underlying condition type and existing bots are unaffected.

## [v3.19.0] - 2026-07-01

### Added
- **Must-pay-expenses reports now show a "catch up to ideal pace" deposit hint when behind schedule.** Alongside the existing "deposit to fully cover expenses" hints, reports now suggest a smaller deposit that would just bring current coverage back in line with the ideal linear trend line — the same "Behind" comparison already shown on the goal's trend chart.

## [v3.18.17] - 2026-07-01

### Fixed
- **Migration 098 (armed take-profit for minimum-TP bots) never actually ran.** It defined its logic but had no script entry point, so `update.py` executed it as a no-op — any install with positions predating the change was silently missing `positions.tp_condition_armed` and the retroactive arming. Rewritten using the standard migration helpers and verified against a real database (correctly armed existing open minimum-TP positions).
- **`update.py` now runs every compatible migration on each update instead of guessing which ones "changed."** The prior optimization (only run migration files present in the current git pull's diff) is exactly what let migration 098 go undetected — any gap in that inference permanently strands an install behind. Migrations are already required to be idempotent, so the safe default is to always run the full set; the `--run-all-migrations` flag is removed since it's no longer meaningful.
- **`setup.py --services-only` now reports it clearly if Redis setup fails** instead of silently continuing to install LaunchAgents that would then fail without explanation.
- **The backend LaunchAgent now resolves `git`'s location instead of assuming it's on launchd's default PATH**, matching the same fix already applied to the frontend LaunchAgent's `npm`/`node` resolution — prevents the displayed version from silently falling back to "dev" on machines where `git` isn't in launchd's minimal environment.
- **Production deploys now actually run database migrations.** `deployment/ship-lightsail.sh --backend` previously only pulled code and restarted the service — migrations were never applied as part of a deploy. It now stops the backend, backs up the database and runs all migrations (`update.py --migrate-only`), then starts the backend, so schema changes land before the new code needs them instead of relying on someone remembering to migrate by hand.
- **`update.py` no longer crashes on a normal (non-`--skip-pull`) run.** A tuple-unpacking mismatch introduced alongside the migration-selection change above meant every real update (not just the `--dry-run` path exercised by tests) would fail with `ValueError: not enough values to unpack` immediately after pulling.

## [v3.18.16] - 2026-07-01

### Fixed
- **Stopping the frontend (via `bot.sh` or `uninstall.sh`) no longer leaves a stray Vite process holding its port.** `npm run dev` forks Vite as a child process, so only killing the tracked wrapper PID could leave the real server running. Both scripts now also stop the child process, with a fallback that frees the port directly if needed.
- **`./uninstall.sh` now asks whether to keep your `.env` and database** (default: keep) instead of silently preserving them with no way to opt out, and always reports accurately which was chosen.
- **Redis is now handled consistently and transparently across install/uninstall.** On macOS, Redis is always started via `brew services` when available (so it survives reboots) instead of sometimes falling back to an untracked background process without saying so. `./uninstall.sh` now detects whether Redis is managed by Homebrew, systemd, or a plain process on both macOS and Linux, and reports precisely which — including fixing a Linux bug where a manually-started Redis process was falsely reported as "not running" and left untouched.
- **`setup.py --services-only` no longer generates a broken frontend LaunchAgent.** The launchd plist hardcoded `/usr/local/bin/npm` (Intel Homebrew's path), which doesn't exist on Apple Silicon or non-Homebrew Node installs; it now resolves the real `npm`/`node` location and sets `PATH` accordingly. This flow now also offers to set up Redis via `brew services`, so a single `--services-only` run covers the backend, frontend, and Redis auto-start together.

## [v3.18.15] - 2026-07-01

### Fixed
- **`update.py` now detects SQLite vs PostgreSQL before backing up or migrating.**
  SQLite installs back up the configured database file, PostgreSQL installs use
  `pg_dump -Fc`, and a missing configured database now stops the update instead
  of continuing into migrations.
- **`update.py` no longer replays every migration on each update.** Normal
  updates now run only migration files changed by the git pull, skip helper
  files, and avoid clearly SQLite-only migrations on PostgreSQL. The old replay
  behavior is available only with the explicit `--run-all-migrations` flag.

## [v3.18.14] - 2026-07-01

### Fixed
- **News categories with no content are now populated again.** Legacy news/video sources (CryptoCurrency, Finance, Business, AI, Technology, Science, Health, World) had silently stopped being fetched because their "enabled" flag was never set on some installs, excluding them from every background fetch cycle. The source seeder now self-heals this on startup, so affected installs recover automatically on their next restart.
- **Desktop navigation bar no longer overflows on common screen widths.** The top nav's full-label view now only appears once there's enough width for every item; below that it shows a compact icon-only row. Previously, labels could show before there was room for all of them, pushing items like "Admin" past the edge of the screen.

## [v3.18.13] - 2026-07-01

### Added
- **Armed take-profit for BB% Recovery (minimum-TP) bots.** When a Bollinger-Band% crossing signal fires while the position's profit is below the fee-adjusted floor, the position is now flagged as "armed." On every subsequent cycle the bot checks whether BB% is still on the correct side of the threshold — without requiring a fresh crossing — and sells as soon as profit clears the floor. Previously a near-miss crossing (e.g. signal at +3.1% vs a 3.2% required floor) could be permanently lost if the market climbed back above the threshold before profit recovered. Retroactive: all currently open minimum-TP positions are armed automatically on migration so they benefit immediately without waiting for a new crossing.

## [v3.18.12] - 2026-07-01

### Fixed
- **Live trading on SQLite no longer holds a write transaction open during exchange API calls.** New live spot positions on local SQLite now commit an auditable attempt row before calling the exchange, then record the trade or failure afterward, reducing `database is locked` risk for home/dev installs that choose SQLite.

## [v3.18.11] - 2026-07-01

### Fixed
- **Paper trading deals no longer self-deadlock during initial buys on SQLite.** The paper exchange client now writes simulated balance changes through the active trading session during order execution, so a new position, trade record, and paper balance update commit together instead of the balance update timing out behind the pending position write.
- **AI paper bots now receive the active database session during pair analysis.** The multi-pair monitor passes the current DB session into strategy analysis instead of `None`, preventing AI strategies from rejecting scans with a missing database context.

## [v3.18.10] - 2026-07-01

### Fixed
- **Paper trading bots no longer collide on local SQLite balance updates.** Paper account balance writes are now serialized across event loops/threads and retry longer when SQLite is temporarily busy, so concurrent paper bots can open simulated deals instead of failing every initial buy with `database is locked`.

## [v3.18.9] - 2026-07-01

### Added
- **Home installs can configure local-friendly email delivery.** Email sending now supports `EMAIL_PROVIDER=none`, `ses`, or `smtp`, so reports and auth emails can use Amazon SES in production, a mailbox SMTP server on a home computer, or stay disabled for local-only installs.
- **The browser setup wizard now includes email delivery settings.** Local setup defaults to no outbound email, with SMTP and SES options available when report email delivery is needed.

### Fixed
- **Email-disabled messages are provider-aware.** Startup and report scheduling now describe disabled email generically instead of assuming every installation uses SES.

## [v3.18.8] - 2026-07-01

### Fixed
- **Rerunning setup now backfills the default paper trading account for an existing admin.** If an earlier setup attempt created the admin user but failed before account creation, setup now reuses that admin and creates the missing paper account instead of skipping account setup entirely.

## [v3.18.7] - 2026-06-30

### Added
- **Setup can now offer local startup service installation.** CLI setup can install/enable/start generated systemd services or macOS LaunchAgents, and the browser setup wizard can create startup service files with macOS LaunchAgent loading.

### Fixed
- **Local setup admins no longer get stuck at email verification.** The setup-created admin is marked email-verified and email MFA is disabled until the user opts into it, matching the fact that setup does not configure outbound email.
- **Rerunning setup repairs the previous unverified local admin state.** If a setup-created admin already exists with email verification still pending, setup now marks it verified so localhost login works without an email provider.
- **Local start/status output points at the app, not the raw API.** The macOS helper now highlights `http://localhost:5173`, and the backend root explains that the frontend app runs there when no production frontend bundle is present.

## [v3.18.6] - 2026-06-30

### Fixed
- **Setup now installs and starts Redis on macOS.** The CLI and browser setup flows both check Redis, install it with Homebrew when needed, and ensure it is running before the backend is expected to start.
- **Fresh SQLite installs now start correctly.** Runtime database initialization uses the same domain-schema flattening as setup, so backend startup no longer tries to create unsupported SQLite schemas such as `auth.users`.

## [v3.18.5] - 2026-06-30

### Fixed
- **The macOS start script no longer reports false positives.** `bot-macos.sh` now waits for the backend and frontend ports to actually listen before reporting success, and shows recent log output when a process starts but the site is not reachable.

## [v3.18.4] - 2026-06-30

### Fixed
- **The browser setup wizard is safer to rerun after partial setup.** Reruns now preserve existing `.env` AI settings, reuse existing users/accounts/seeds, and fail clearly if a required setup substep does not complete instead of closing as if setup succeeded.

## [v3.18.3] - 2026-06-30

### Fixed
- **Fresh GUI setup now creates default accounts successfully.** Paper and Coinbase account inserts include the required speculative allocation field, and the Coinbase credential step no longer overwrites the paper trading account.
- **The GUI setup completion instructions now match the host OS.** macOS installs are told to use `./bot-macos.sh restart` instead of the Linux/nginx-oriented `./bot.sh restart --dev` path.

## [v3.18.2] - 2026-06-30

### Fixed
- **The browser setup wizard no longer needs `cryptography` in the outer setup process.** `.env` encryption keys are now generated with Python's standard library in the same Fernet-compatible format, so `setup.py --gui` can complete database setup before backend dependencies are available to the launcher Python.

## [v3.18.1] - 2026-06-30

### Fixed
- **The browser setup wizard now collects complete Coinbase credentials.** `setup.py --gui` asks for both the Coinbase API key name and private key, validates that they are provided together, and stores them on the initial account when the admin user is created.
- **The browser setup wizard installs missing backend dependencies before database/admin setup.** If required packages such as `cryptography` are not installed yet, the wizard now installs backend requirements before generating `.env` or creating the admin user, avoiding the previous `No module named 'cryptography'` failure.

## [v3.18.0] - 2026-06-30

### Added
- **Perps bull-flag 2R backtest.** A new **Backtest** tab lets you replay the bull-flag setup over historical candles and simulate leveraged perpetual-futures deals — entering on the breakout, risking a defined stop (1R), targeting 2R, and trailing the rest. It models leverage, fees, and isolated-margin liquidation (so you can see, for example, that at 10x a liquidation happens before a wider stop ever triggers). Pick a product, date range, granularity, and leverage, and get total return, win rate, profit factor, drawdown, and a per-deal breakdown. The simulation uses the same trailing-exit math as the live trading engine.

## [v3.17.15] - 2026-06-30

### Fixed
- **The compact price bar on each position card now shows grace safety orders.** Previously, once a deal filled all of its configured safety orders, the price bar drew no further tick marks — even when the bot still had "grace" (bonus) safety orders available to fire. The bar now extends the ladder to include grace levels and draws them in amber with "G" labels (matching the full deal chart), so you can see the remaining levels a deal can still reach.

## [v3.17.14] - 2026-06-30

### Changed
- **Reports now show the current total unrealized P&L, not just the period change.** A report previously stated only how much open-position value *changed* during the period (e.g. "-$4.37"), which was easy to mistake for the total. It now reports the current total unrealized P&L on open positions (matching the live "uPnL (active)" figure) AND, separately and clearly labeled, the change over the period.

## [v3.17.13] - 2026-06-30

### Fixed
- **Expense-coverage trend chart no longer doglegs up at the right edge.** The ideal (pace) line's end-of-chart point was still computed on the old dollar-expense scale while the rest of the line used the new 0→100% coverage scale, so it shot up to ~$31 at the edge. Both now use the same coverage scale, giving a smooth pace line.

## [v3.17.12] - 2026-06-29

### Changed
- **Report AI gets real per-bot performance.** Each bot's actual realized P&L is now provided, so the analysis reports true per-strategy numbers instead of fabricating a per-bot profit breakdown (which previously produced impossible figures like a "loss" on an all-wins bot).
- **The AI's goal narrative now uses the trajectory projection.** It's given the projected coverage at the deadline (matching the on-track badge) and told not to state a naive "decades to 100%" extrapolation — so the goal section is consistent with the trajectory-based status.
- **The golden-ratio ladder is better respected.** The AI is now explicitly told not to recommend increasing the base order size to "boost profit" (which breaks the deliberate small-base scale-in design) and to suggest growth within the ladder instead.

## [v3.17.11] - 2026-06-29

### Fixed
- **Expense-coverage goals no longer show a misleading "Behind" status.** The status now reflects your TRAJECTORY toward the deadline — it projects your recent coverage run-rate forward and checks whether it reaches 100% by the target date — instead of demanding a strict straight-line pace. And the progress chart now plots coverage % against a real 0→100% pace line, fixing a bug where the "ideal" line was pinned near zero (because these goals have no dollar target), which made the chart look wildly ahead while the badge said behind.

## [v3.17.10] - 2026-06-29

### Fixed
- **Report AI no longer mislabels an unrealized loss as a gain.** A sign-handling bug fed the AI an unrealized (and market-value) change with its minus sign dropped, so a loss showed as a positive number and got described as a favorable gain. The change is now stated with explicit direction (unrealized LOSS vs GAIN).
- **A boundary-straddling deposit is now attributed definitively.** When an unreconciled residual matches a deposit recorded just after the period's cutoff (its value already in the ending balance), the report now states plainly that the residual IS that deposit, instead of hedging ("possibly an unsynced transfer").

## [v3.17.9] - 2026-06-29

### Changed
- **Report deposit accounting is now boundary-accurate.** A deposit that clears in the gap between a report period's cutoff and when the daily account snapshot is actually captured is now counted in that period (the transfer window aligns to the snapshot's real capture time), eliminating the small phantom "unreconciled" gaps those edge cases produced.
- **The report AI now understands the golden-ratio ladder strategy.** When safety orders are scaled by ~1.618 with a deliberately small base order, the AI is told this is an intentional scale-in strategy — so it no longer frames the small base order as "under-sizing" or the safety-order ladder as over-exposure.

## [v3.17.8] - 2026-06-29

### Changed
- **Report AI analysis gets better inputs.** The AI summary now sees each bot's actual base order size, budget %, soft-ceiling, and grace safety orders (instead of guessing), and is told that capital is budget-gated — so its risk assessment reflects real constraints rather than a worst-case `max deals × full ladder` estimate. The bot watchlist is summarized as a count plus a few examples rather than dumping hundreds of pairs.
- **Reports now flag an unreconciled residual.** When account growth doesn't fully add up from recorded deposits, realized profit, and unrealized changes, the leftover is shown explicitly as "unreconciled (possible unsynced transfer)" and the AI is told not to invent deposits/withdrawals to explain it. This surfaces inflows the transfer sync may have missed instead of hiding the mismatch.

## [v3.17.7] - 2026-06-29

### Fixed
- **Report Status badges no longer break mid-word on mobile.** Coverage badges like "Uncovered" and "Blocked" stay on one line; the Status column now takes the width it needs from the roomier Category/Name columns instead of getting crammed.

## [v3.17.6] - 2026-06-29

### Fixed
- **"Generate Now" on a report schedule no longer fails instantly.** Manually kicking off a report whose schedule had goals linked errored out immediately due to an internal database-loading bug in the background generator. Manual generation now loads the linked goals correctly, matching the automatic scheduled runs.

## [v3.17.5] - 2026-06-29

### Fixed
- **Generated reports are now readable on mobile.** Report tables (expense items, savings targets, etc.) no longer push their right-most columns — like the coverage Status badges — off the edge of a phone screen. Long category/name text now wraps, fonts and padding tighten on narrow screens, and any table that still can't fit scrolls horizontally instead of being clipped. (Applies to newly generated reports.)

## [v3.17.4] - 2026-06-29

### Security
- **Strategy settings are now range-checked when a bot is created or updated.** Values that fall outside a strategy parameter's declared range (or are the wrong type / not a real number) are rejected with a clear message, instead of being passed through to the trading engine. This closes a gap where a config submitted directly to the API or via JSON import could carry a nonsensical value (e.g. a wildly large volume scale or a negative safety-order count). Normal bots are unaffected — the checks use the same ranges the bot form already shows, and over-allocation budgets remain allowed.

## [v3.17.3] - 2026-06-29

### Changed
- Internal hardening of the notification broadcast layer (defensive guard against a delegate-resolution edge case). No user-facing behavior change.

## [v3.17.2] - 2026-06-28

### Fixed
- **Background memory cleanup for the auto-buy and rebalance monitors now actually runs.** A wiring bug meant their stale-entry pruning never fired, so internal timer/order tracking could grow over a long-running process. The periodic sweep now prunes them and reports the counts.
- **Order-fill pop-ups will keep working under the split web/trader process layout.** Notifications raised by the trading process are now routed through the shared channel so they reach your browser (previously they could be dropped in that deployment mode).

### Security
- **Signup rate limiting and the throwaway-email block now use the real client IP** (read from the proxy headers) instead of the loopback address, so they can no longer be trivially bypassed or accidentally lock out everyone at once.
- **The MFA email-link verification endpoint is now rate-limited**, matching the email-code and resend paths.
- **TradingView webhook alerts now validate the `side` field** — only `buy`/`sell` (any case) are accepted; anything else is rejected before it reaches the trading engine.
- **Input bounds added** to reject nonsensical or resource-abusive requests: non-negative bot reservation/budget values (over-allocation above 100% is still allowed by design), alert-rule thresholds/cooldowns (plus a 50-rule-per-user cap), and backtest/optimize parameters (positive capital, sane fee range, and a cap on optimization sweep size).

### Changed
- Minor frontend correctness fixes: the bot start/stop control reads fresh state from the right cache key, and a trade pop-up no longer shows "(0%)" when no profit percentage was provided.

## [v3.17.1] - 2026-06-28

### Fixed
- **Budget calculation could error for bidirectional bots that held open positions.** The reservation lookup now loads each bot's positions correctly, so available-capital math runs reliably for accounts running long/short bots.
- **Auto-buy limit orders now keep their intended dollar amount when re-priced.** Previously, when a pending stablecoin→BTC limit order was re-priced after a couple of minutes, it reused the old coin quantity — so a price move between placement and re-price made it spend slightly more or less than intended. It now re-derives the size from the target spend at the new price.

### Changed
- Internal robustness: consolidated the safety-order sizing math to a single shared implementation (no behavior change), and replaced several silently-swallowed errors with proper warnings so issues are diagnosable in the logs.

## [v3.17.0] - 2026-06-28

### Added
- **Configurable risk alerts.** A new "Risk Alerts" section in Settings lets you create your own watch rules and get a pop-up when one trips. Three conditions are available: a bot with an open position that hasn't traded in N hours, an account that has fallen N% below its 30-day peak, and a position that has N (or fewer) safety orders left to deploy. Each rule can target one account or all of them, can be enabled/disabled, and has a per-rule cooldown so a persistent condition won't spam you. Rules are checked automatically every few minutes.

## [v3.16.0] - 2026-06-28

### Added
- **Strategy Preview — backtest a bot before you enable it.** The bot create/edit form now has a "Preview last 30 days" button that replays your exact configuration over recent market history and shows what to expect: return, win rate, number of deals, max drawdown, typical safety orders per deal, and profit factor. It turns guessing at DCA deviation/safety-order/budget settings into evidence, before any real money is committed.

## [v3.15.2] - 2026-06-28

### Fixed
- **Decision History prices now show the correct currency and precision.** Prices render in the pair's quote currency (e.g. USD with 2 decimals) instead of always being labelled "BTC" with 8 decimals.
- **Short positions now record why each order fired**, matching long positions.
- **A position's blacklist/category label is no longer affected by other users' private overrides.**
- Hardened a bot-config edge case that could error when a bot had no strategy configured.

### Changed
- **Faster Decision History and reports.** Added database indexes for the decision-log lookups, removed a redundant double-fetch when opening the Decision History, and report goal progress now computes in parallel.
- **More accurate perpetual-futures P&L** — the closing execution fee is now deducted (previously only funding fees were), and perps trades record an explicit timestamp.

### Internal
- Production 500 errors are now logged with a traceback (previously several handlers swallowed them silently). Consolidated duplicated prop-firm default constants and disambiguated two same-named formatting helpers.

## [v3.15.1] - 2026-06-28

### Added
- **Orders now record the exact reason they fired.** Each base order, safety order, and close stores the engine's own trigger reason at execution time (the entry signal, the exit reason, etc.), and the Decision History shows it verbatim instead of a reason derived after the fact. Orders placed before this release still show a derived reason from the trade ledger, so nothing is blank.

### Database
- Adds a nullable `trigger_reason` column to the `trades` table (migration 095, additive — no backfill needed).

## [v3.15.0] - 2026-06-28

### Added
- **The position Decision History modal now shows the actual order fills.** Previously it only listed AI opinions and indicator-condition matches, so a classic DCA bot (which places safety orders on price drops, not on indicator signals) showed an empty history even while it was actively trading. The modal now also lists the base order, each safety order, and the close — interleaved chronologically with any AI/indicator decisions — with a derived reason for each (e.g. "Safety order #2 — 4.20% below average entry"). This works retroactively for existing positions and for every bot type.

## [v3.14.14] - 2026-06-28

### Internal
- Broke up the three largest trading-engine functions (the sell-decision logic, the sell-execution flow, and the per-bot processing loop) into smaller, single-purpose pieces. Each is now easier to read and test in isolation. No behavior change — the logic was moved verbatim and verified identical by the full test suite plus an independent regression review.

## [v3.14.13] - 2026-06-28

### Fixed
- **Coin-category filter now blocks unreviewed coins.** When a bot has a category filter set, a coin that hasn't been reviewed (absent from the category table) is now held back instead of slipping through as "approved." Once a coin is reviewed and labeled an allowed category, it trades normally.
- **Short-position percentage display** no longer shows a wildly wrong number in a degenerate state (no quote sold) — it reads 0%, matching the long-position behavior.

### Changed
- **Backtests and a couple of background fetches now log their failures** instead of swallowing them silently, so a strategy error during a backtest (or an upstream data fetch failure) is visible rather than producing a clean-looking but wrong result.
- **Faster admin and tournament screens.** Tournament player counts and admin role/group/permission saves now use single batched database queries instead of one round-trip per row.
- **Smoother bot-config form.** The minimum-order estimate updates immediately when you switch a bot's quote currency, instead of briefly showing the previous currency's value.

### Internal
- Removed several copy-pasted code blocks that could drift (the AI-provider credential map, the bot-write permission check, and a duplicate strategy-list endpoint), consolidating each to a single source of truth. Per-bot trade locks now release their memory automatically. No user-visible change from these.

## [v3.14.12] - 2026-06-27

### Internal
- Split the oversized bot-monitor module (it had grown past the project's per-file size limit) by extracting two self-contained pieces — the in-memory "rebalancer gate" state and the trading-pair availability/category filters — into their own modules. The live trading loop itself is unchanged; this is purely a maintainability cleanup. No user-visible change.

## [v3.14.11] - 2026-06-27

### Fixed
- **Per-bot budget % now reflects the bot's own account.** On the bots list, each bot's budget-utilization percentage and "insufficient funds" flag are computed against the balance of the account that bot actually trades on — previously every bot was measured against your default account's balance, so bots on a second exchange or a paper account showed misleading numbers.
- **History badge counts only the selected account.** The "new closed positions" badge now counts closed positions for the account you're viewing, instead of mixing in closed positions from all of your accounts.
- **Donation report errors are no longer silent.** If submitting a donation report fails, the modal now shows an error message instead of quietly doing nothing; a missing donation-goal bar is logged rather than swallowed.

### Changed
- **Faster portfolio and price loading.** Per-coin price lookups and multi-timeframe candle fetches now run concurrently instead of one after another, cutting cold-load latency; closed-trade P&L for non-Coinbase accounts is now computed with a bounded database aggregate instead of loading the entire trade history into memory.
- **More resilient trading-process failover.** If the shared lock that ensures exactly one trading process can't be renewed due to a Redis hiccup, the process now retries within the lock's lifetime and fails safe (stops trading) once the lock could have expired, instead of silently stopping its own renewal.

### Internal
- Consolidated the BTC/USD fallback price used in P&L conversion into a single shared constant + helper (was copied across five places and could drift), with a warning log when it's used. Surfaced a previously-silent edge case in safety-order base sizing via a debug log. Split the report-scheduler timing math into its own module and memoized several React context values to reduce re-renders. No user-visible change.

## [v3.14.10] - 2026-06-27

### Changed
- **Zero frontend lint warnings — the lint-debt cleanup is complete (no behavior change).** Cleared the last of the long-standing warnings on two fronts. First, the remaining `react-hooks/exhaustive-deps` warnings in the multiplayer games (the final 32) are resolved, so every game effect now has correct, lint-clean dependencies. Second, every `react-refresh/only-export-components` warning (25) is gone: the app's context files (Theme, Brand, Confirm, Video, Notification, Account, Auth) were split so each context file exports only its hook(s) and the matching `…Provider` component lives in its own file, and a handful of shared constants/helpers (coin-id map, password-validation, donation schedule, game last-path, advanced-condition presets) were moved out of component files into small sibling modules. The net effect for users is faster, more reliable hot-reload during development; nothing about the running app changes. Verified behavior-identical by the full 2,792-test suite, a clean type-check, and a zero-warning lint run.

## [v3.14.9] - 2026-06-27

### Changed
- **All trading/account React Hooks dependency warnings resolved (no behavior change).** Finished the hook-dependency cleanup for every non-game view: the deal & price charts, the limit-close modal, the DCA budget configurator, the P&L chart, the trading chart, and the article reader now have correct, lint-clean effect dependencies (functions stabilized with `useCallback` from the linter's own analysis, true write-effects and continuously-ticking values documented as intentional). Also memoized derived hand/pile values in the multiplayer card games. The exhaustive-deps warning count is down to 32 (from 182), with the remainder confined to multiplayer game components. Verified behavior-identical by the full 2,792-test suite.

## [v3.14.8] - 2026-06-27

### Changed
- **More React Hooks dependency cleanup (no behavior change).** Continued working off the hook-dependency lint debt: stabilized the auth context's action functions (login/MFA/signup/password) with `useCallback` so the auth context value no longer churns on every render, and tightened effect dependencies in the bots page, notifications, paper-trading, chart, TTS, and account-summary views. Each fix was derived from the linter's own scope analysis (or documented as an intentional one-time/narrow trigger), and verified behavior-identical by the full 2,792-test suite. The exhaustive-deps warning count is now down to 48 from the original 182; the remainder (a few trading-chart callbacks and the multiplayer game-state triggers) are being finished separately with individual review.

## [v3.14.7] - 2026-06-27

### Changed
- **React Hooks dependency cleanup (no behavior change).** Worked off a large chunk of long-standing lint debt: cleared 118 of the app's 182 `react-hooks/exhaustive-deps` warnings (plus an unused-variable warning). The headline fix memoizes the game sound/music hooks (`useGameSFX`/`useGameMusic`) so their controls are stable references — this was the root cause of ~150 warnings across the multiplayer games, where every effect that plays a sound was flagged. Also stabilized several derived values and effect dependencies in the trading stats, charts, and account views, and hoisted a couple of true constants out of render. All verified behavior-identical by the full 2,792-test suite; the remaining hook-dependency warnings (auth context, a few chart/trading callbacks, and intentional game-state triggers) are being worked through separately with individual review.

## [v3.14.6] - 2026-06-27

### Changed
- **Removed every remaining suppressed `any` (no behavior change).** Beyond the flagged warnings cleared earlier, this eliminates all 50 deliberately-suppressed `any` types (the `eslint-disable` escapes) across the bot config forms, the deal/price charts, the article reader, and TTS sync — the web app now has truly zero `any`, flagged or suppressed. Strengthening these types completed the shared bot-config types (`StrategyConfig`, `BotTemplate`, `BotCreate`) to match what the backend actually exchanges, so the editor catches even more config-shape mistakes at build time. Verified behavior-identical by the full 2,792-test suite.

## [v3.14.5] - 2026-06-27

### Changed
- **Frontend type-safety cleanup complete (no behavior change).** This release types the last of the web app's test-suite mocks, finishing the campaign that removed every loose `any` type from the frontend codebase — all 352 original `any` warnings are now gone across application code and tests. The build now catches a whole class of type-mismatch bugs that previously slipped through, with no change to runtime behavior (verified by the full 2,792-test suite).

## [v3.14.4] - 2026-06-27

### Changed
- **Multiplayer game messaging is now strongly-typed (no behavior change).** The multiplayer WebSocket bus and every game's message handler (lobby, race overlay, invites, and all board/card games) now use typed message shapes instead of loose `any` payloads, so malformed-message bugs surface at build time. This completes the type-safety cleanup of all application code — every non-test `any` in the web app has been eliminated (183 of 352 total; the remainder are test-suite mocks). Verified behavior-identical across the full 2,792-test suite.

## [v3.14.3] - 2026-06-27

### Changed
- **Bot-config forms are now fully strongly-typed (no behavior change).** The DCA budget configuration form, the conditional-strategy builder, and the soft-ceiling / DCA-multiplier sizing helpers no longer use loose `any`-typed config objects — they share one strongly-typed bot-configuration shape covering every field (sizing, profit/risk, execution, and entry/exit conditions). This catches config-field typos and type mismatches at build time in exactly the area that drives position sizing. Verified behavior-identical by the existing sizing/soft-ceiling parity tests. Brings the campaign to 165 of 352 `any` warnings eliminated.

## [v3.14.2] - 2026-06-27

### Changed
- **Continued internal type-safety cleanup (no behavior change).** Second batch of the `any`-elimination effort, covering the trading & account-value charts, the TradingView chart modal, the closed/failed-orders and bot-list display fields, the login/demo-login error handling, the bot-config validation hook, the P&L chart tooltip, and the chart indicator-settings system (now uses the shared strongly-typed settings interface). 158 of the app's 352 `any` warnings are now gone; the remainder follow in later releases.

## [v3.14.1] - 2026-06-27

### Changed
- **Internal type-safety cleanup (no behavior change).** Began eliminating loose `any` types across the web app's TypeScript, replacing them with precise types so more bugs are caught at build time. This batch covers the bot list and bot import/edit flows, the trading charts, the closed/failed-orders history, the admin user/role/group/security/donations screens, and the reports goal & expense editors. A new shared helper now handles API error messages and canceled-request detection consistently everywhere (replacing dozens of ad-hoc error casts). 121 of the app's 352 `any` warnings are gone so far; the rest follow in later releases.

## [v3.14.0] - 2026-06-27

### Changed
- **Reports now generate in the background instead of making you wait.** Clicking "Generate Now" returns instantly and the report appears in Report History as "Generating…", then becomes the finished report on its own (the list refreshes itself while it works) — no more staring at a spinner or wondering whether it worked. If a report can't be produced it shows a clear "Failed" state instead of silently going missing, and a report that's still generating can't be opened until it's ready. This removes the earlier class of problem where a slow report finished on the server but never showed up on screen.

## [v3.13.30] - 2026-06-27

### Fixed
- **"Generate Now" reports no longer silently fail to appear.** Report generation can take up to a minute (AI summary + charts + PDF), which previously outran the app's request timeout — the report was created and emailed on the server, but the on-screen Report History stayed empty as if nothing happened. Generation now waits long enough to finish, the Generate button shows a spinner while it works, and a confirmation jumps you to Report History when it's ready. If generation ever runs unusually long, the history list still refreshes and a notice tells you to check back in a moment.

## [v3.13.29] - 2026-06-27

### Changed
- **Bot decision log components now use shared API response types.** The AI, scanner, indicator, and position decision log views no longer rely on local explicit `any` casts for typed log data.

## [v3.13.28] - 2026-06-27

### Changed
- **Frontend API client typing is stricter.** Removed the remaining explicit `any` warnings from the report/API client lint target so future report-provider changes stay warning-clean.

## [v3.13.27] - 2026-06-27

### Added
- **Report AI provider choices now match your configured Settings keys.** Goal/report review schedules can use Claude, OpenAI, Gemini, xAI Grok, or Groq when you have an active key saved, instead of only showing the older three-provider list.

### Fixed
- **Report summaries no longer start with a stale Claude model id.** The report AI path now uses the shared current Claude model before falling back to other configured providers, avoiding an avoidable failed first attempt.

## [v3.13.26] - 2026-06-27

### Changed
- **Expense goal trend status now separates funding from pace.** The trend chart can show `0.90% Covered • Underfunded` and `On Track` at the same time, making it clear when a goal still needs funding but the actual line is ahead of the ideal schedule.

## [v3.13.25] - 2026-06-27

### Fixed
- **`/api/health/version` now returns JSON instead of the frontend shell.** The deploy/prod-check alias is an explicit health route again, matching `/api/health` with status, version, process role, and startup time.

## [v3.13.24] - 2026-06-27

### Fixed
- **Daily RSI logs now explain missing history instead of saying `indicator value is None`.** When a one-day indicator cannot be computed because a product is too new or sparse, the Indicator Evaluation Log now reports the candle shortage, such as `not enough ONE_DAY candles: 11/30`.
- **Auto-add skips products that cannot satisfy one-day entry conditions yet.** Bots with `ONE_DAY` entry indicators no longer automatically onboard brand-new Coinbase listings until enough daily candles exist for those conditions to evaluate.

## [v3.13.23] - 2026-06-27

### Added
- **Financial goals can reset their tracking start date.** Existing goals now expose a Tracking Start date in Reports -> Goals so old goals can be restarted after an account reset without deleting and recreating them.

### Fixed
- **Coinbase USD market buys now use the product's quote precision.** Quote sizes like the failed GNO-USD base order are floored to cents instead of being submitted with extra decimal padding, preventing Coinbase precision-related `400 Bad Request` rejects.

## [v3.13.22] - 2026-06-26

### Changed
- **Documented the next no-infrastructure trader session-scope cleanup.** Added the post-deploy finding that rebalancer-group, blacklist, position, and trade reads can still appear as short `idle in transaction` rows even though overall PostgreSQL connection pressure is now healthy.

## [v3.13.21] - 2026-06-26

### Changed
- **Backend symbol registry snapshot is current again.** Regenerated the symbol registry after the v3.13.20 order-monitor session-scope refactor so future duplicate-function checks include the new helper entry points.

## [v3.13.20] - 2026-06-26

### Fixed
- **Limit and safety order monitors no longer hold their parent database transaction while polling the exchange.** The real-time order monitor now snapshots pending order IDs in a short read session, closes that transaction, polls the exchange, then opens a short write session to apply fill/cancel updates. This trims another source of trader-side `idle in transaction` pressure without changing fill accounting.

## [v3.13.19] - 2026-06-26

### Fixed
- **Trader scheduling no longer holds its parent database transaction while bots run.** The trader now closes the scheduler's bot-discovery session before launching per-bot processing tasks; each bot still reloads itself in its own isolated session, and each pair keeps its separate session. This reduces `idle in transaction` pressure from the trader without changing order logic.

## [v3.13.18] - 2026-06-26

### Added
- **More article-reader voices for a global news-anchor feel.** The TTS picker and automatic article rotation now include the newer high-fidelity US multilingual voices plus a curated set of Spanish, French, German, Italian, Brazilian Portuguese, Indian, Japanese, Korean, Arabic, and Mandarin neural voices, so English news articles can rotate through polished accented readers.

### Changed
- **Article voice rotation now favors adult news-reader voices.** Child voices remain available as manual choices, but automatic article cycling skips them so routine news playback feels more consistent.

## [v3.13.17] - 2026-06-26

### Fixed
- **Account value activity no longer 500s on PostgreSQL.** The daily activity aggregation now reuses the same grouped win/loss expression in SELECT and GROUP BY, avoiding a Postgres grouping error that showed up as repeated `/api/account-value/activity` failures while browsing charts.

## [v3.13.16] - 2026-06-26

### Fixed
- **More no-infrastructure performance cleanup.** The Active Deals page summary now uses a short user/account-scoped cache so repeated refreshes and tab focus events do not immediately redo completed-stats, realized-P&L, and balances work. Coinbase public product lookup now resolves USD-equivalent stable pairs locally, avoiding noisy `USDC-USD` product probes. Scheduler cancellations during service restart are treated as normal shutdown noise instead of emitting broken tracebacks.

## [v3.13.15] - 2026-06-26

### Changed
- **Trader concurrency is capped more conservatively on Lightsail.** Post-deploy checks still showed trader sessions sitting idle-in-transaction during active bot-processing windows, so the trader now runs at most 2 bots x 2 pairs and uses a smaller PostgreSQL connection slice. This favors web/API responsiveness over bot throughput until the deeper trader session-scope refactor is done.

## [v3.13.14] - 2026-06-26

### Fixed
- **Active Deals no longer fires one AI-reasoning request per position card.** The Positions page now batch-loads the latest AI opinion rows for visible active deals, which keeps a single page from spawning dozens of database-backed requests and starving the web pool.
- **Trader diagnostics no longer compete with order-critical database work.** Indicator evaluation logs now use a tiny best-effort lane and are dropped when that lane is full, instead of waiting on a saturated pool. The trader process also keeps a smaller PostgreSQL connection budget and lower bot/pair concurrency caps so web/API work has more headroom.

### Added
- **Capacity guard endpoint for production checks.** Superusers can now inspect `/api/performance/capacity` for web/trader pool utilization, resource-plan limits, host memory, load average, and CPU steal percentage when available. Trader loop duration is also recorded in the existing performance summary.

## [v3.13.13] - 2026-06-26

### Fixed
- **Paper-trading portfolio valuation no longer hammers Coinbase for missing direct pairs.** The trader now checks the cached Coinbase product list before probing `COIN-BTC` or `COIN-USD` fallback pairs, so USD-only coins do not generate repeated `COIN-BTC` 404s and BTC-only coins still price through their valid BTC pair.

## [v3.13.12] - 2026-06-26

### Fixed
- **Mobile and dashboard loading no longer stall behind saturated backend/database work.** The Lightsail nginx config now serves the frontend shell and hashed assets directly, so Safari does not sit on a white page while FastAPI is busy. Split web/trader processes also get separate PostgreSQL connection budgets, preventing the two pools from collectively exhausting the database and blanking the Positions page summary cards.
- **Active Deals price loading no longer blocks the stats and balances cards.** The batch prices endpoint now uses the cached public Coinbase product list for the common path instead of launching one ticker request per deal, then falls back to per-product pricing only for missing symbols.

## [v3.13.11] - 2026-06-26

### Added
- **Grace safety orders now fire on a deep dip to catch the rebound.** When the price drops to a grace safety-order level, the bot funds that order even if it exceeds the deal's configured budget — intentional just-in-time overallocation, bounded by the configured grace count and sized off the deal's actual base order. Previously a grace order could be blocked by the configured budget cap and had to be added by hand. Regular (configured) safety orders still respect the deal's budget — only grace orders overallocate.

## [v3.13.10] - 2026-06-26

### Fixed
- **Grace (and regular) safety orders are now sized off the deal's actual base order.** For auto-calculated deals, each safety order's size was re-derived from the deal's current budget rather than the base order that was actually placed. When a deal's allocated budget exceeded its base-order ladder, this inflated every safety order — so a grace safety order could come out larger than the entire remaining budget and get blocked (you had to add it by hand). Safety orders now scale off the recorded base order, matching what was placed and the deal's budget math, so grace orders fit and fire on their own. Normally-allocated deals are unaffected.

## [v3.13.9] - 2026-06-26

### Fixed
- **Deal price-bar shows every safety-order label again.** Once a deal had 4 or more safety orders, the price bar only drew the first and last SO labels and hid all the middle ones — so bumping a deal's Max Safety Orders made the other SO labels vanish. All SO labels now render, staggered onto two rows so they don't overlap.

### Changed
- The safety-order "budget blocker" log now records the position, product, and full budget context (max allowed, configured/grace/effective max, deployed count) — added to diagnose why a grace safety order can occasionally fail to be funded (investigation ongoing).

## [v3.13.8] - 2026-06-26

### Fixed
- Fresh-install database parity: the ORM now declares the same `ON DELETE CASCADE` behavior the migrations already apply in production for two foreign keys (an AI-opinion row's owner, and a rebalancer group's account), so a brand-new install matches a long-migrated one. Production was already correct — this only affects fresh installs — and a guard test now keeps the two in sync. (Also reconciled the original code-review tracking doc so its status reflects what's actually fixed.)

## [v3.13.7] - 2026-06-25

### Fixed
- Code-review sweep #5 (batch B — reliability & observability). Perpetual-futures positions: a close now books its profit at the **confirmed fill price** instead of the pre-trade estimate, and if an order is placed but the database write then fails, it's flagged loudly as an **orphaned position** needing reconciliation rather than looking like a plain rejection. The PropGuard kill-switch now records the kill decision **durably before** attempting emergency liquidation (so a breached prop account stays flagged even if the liquidation call fails), and each account is committed independently so one account's error can't discard another's equity snapshot. The speculative-calibration pass now uses a **fresh database session per user**, so one user's database error can't silently skip everyone after them. Plus better diagnostics: failed bot cycles and a close-short BTC-price lookup now log full detail instead of swallowing it.

## [v3.13.6] - 2026-06-25

### Security
- Closed a server-side request forgery (SSRF) hole: a logged-in user could register a custom news source whose website pointed at an internal or cloud-metadata address, which would then let the article-content fetcher reach that internal address server-side. Custom-source URLs and websites are now validated when added, and the article fetcher refuses internal/loopback/metadata addresses even if a source's domain is on the allow-list.

### Fixed
- Code-review sweep #5 (security + correctness batch). Every order now gets a globally-unique id, so two orders placed in the same millisecond can no longer be silently de-duplicated by the exchange (which previously could drop one of them). Order sizes are now always rounded **down** to the exchange's precision instead of to-nearest, preventing "insufficient funds"/invalid-precision rejections when a size rounded up past the available balance. And during an exchange-API outage the budget check no longer falls back to a tiny fabricated balance — it reports zero and declines to open new positions, so the bot can't trade on invented data.

## [v3.13.5] - 2026-06-25

### Fixed
- Code-review sweep #4 (batch 2). Perpetual-futures positions: modifying TP/SL or closing a position now routes those orders to the exchange account that actually owns the position, not the signed-in user's default exchange. This only affected managed/shared accounts, but could otherwise have sent orders to the wrong broker. Reliability/clarity too: account-value snapshots now log a failed BTC-price fetch instead of silently swallowing it, and the DEX/non-Coinbase portfolio fallback reports prices as unavailable rather than substituting a stale hardcoded guess.

### Changed
- Performance and internal cleanup: market-season indicators are now fetched in parallel (faster bot starts and seasonality checks), goal-progress snapshots are captured with one batched query instead of one query per goal, and a duplicated buy-fee-reserve value was consolidated into a single shared constant.

## [v3.13.4] - 2026-06-25

### Fixed
- Code-review sweep #4 (correctness batch). Two chart fixes that affect everyone: the grid visualizer no longer breaks its layout when a grid's price range collapses to a single value, and the TradingView chart's profit-target line now uses the correct per-exchange fee (it always assumed Coinbase's, so the target was slightly off for ByBit/MT5). Plus a set of forward-looking short/bidirectional trading fixes — these matter once short trading is enabled (now being exercised on a paper bot, not with real money): a short can again be closed by a limit take-profit (it was getting permanently held); short safety-order trigger prices no longer collapse to zero; short budget accounting no longer overstates available capital; and closing a short is now crash-safe (a shutdown mid-close can't strand the position open or record a phantom close). The duplicated "deployed capital" calculation behind several of these was consolidated into one shared, tested implementation.

## [v3.13.3] - 2026-06-25

### Fixed
- **Creating and cloning bots works again.** On the production database the `bots` table had lost the auto-numbering that assigns each new bot its id, so the "New Bot" and "Clone" actions failed behind the scenes. Bot id numbering is restored, and a self-healing database migration now re-checks and repairs it on every deploy so it can't quietly break again. (Live trading was never affected — only the creation of new bots.)

## [v3.13.2] - 2026-06-25

### Changed
- Code-review sweep #3 (tier 3/4) — performance and cleanup, no user-facing behavior change. The candle cache is no longer over-evicted on its periodic cleanup (it now honors each timeframe's TTL instead of a flat 5 minutes, cutting needless re-fetches of hourly/daily data), and orphaned fetch locks are released with their cache entries. The webhook rate-limit memory is now bounded against scanning. The portfolio chart modal cancels superseded candle requests. The positions list no longer re-renders every card on each refresh tick. Plus internal tidy-ups: a duplicated safety-haircut constant single-sourced, a hot-path allocation lifted out of the loop, stale comments corrected, and the architecture docs re-synced.

## [v3.13.1] - 2026-06-25

### Fixed
- Code-review sweep #3 (tier 1/2) — short-position robustness. These are forward-looking: the account currently runs long-only, so none could trigger today. Short-position *opens* now wait for the order to fully complete before recording (the short-open twin of the mid-fill bug fixed for buys/long-sells); a short position's safety-order/grace budget remainder is now computed from what the short actually deployed instead of always showing the full budget; and the pattern/bull-flag trailing stop no longer applies its long-oriented math to shorts.

### Security
- The report viewer now sandboxes the report-HTML iframe, so the generated report content can't run scripts or submit forms in the app's origin.

## [v3.13.0] - 2026-06-25

### Added
- **Grace Safety Orders is now configurable in the bot editor** — a new field next to "Max Safety Orders" (in the DCA/budget config). Grace safety orders were introduced in v3.11.0 with full engine support and amber chart markers, but there was no way to set them from the editor; now you can. Help text explains they fire only after the configured safety orders are spent, are excluded from the budget (intentional just-in-time overallocation), and default to 0 (off).

## [v3.12.6] - 2026-06-25

### Changed
- Internal refactor (code-review sweep #2, tier 4) — no user-facing or behavior change. Three oversized modules were split into focused files to stay under the project's size limit: short-position sell handling, portfolio rebalance trade-planning, and the strategy engine's indicator-calculation methods now live in dedicated modules. Verified behavior-preserving by the full test suite (7376 backend tests passing).

## [v3.12.5] - 2026-06-25

### Fixed
- Quarterly performance reports now compute the correct prior quarter when the schedule's quarter-start month isn't January and the run lands in an early month (previously the window could be a full year off).
- The trades and signals lists now include data from accounts shared with you, not only accounts you own — matching every other view.

### Security
- The TradingView webhook endpoint now also rate-limits per source IP (in addition to per bot token), so a single source can't probe many tokens unbounded.

### Changed
- Code-review sweep #2 (tier 4, cleanup). Internal tidy-ups with no user-facing behavior change: removed dead code, de-duplicated the AI-provider billing URLs into one place, narrowed a position-list refresh so it no longer needlessly refetches other accounts, added logging to a few previously-silent error fallbacks, bounded an in-memory rate-limit map, and corrected a chart-sync type signature.

## [v3.12.4] - 2026-06-25

### Changed
- Performance (code-review sweep #2, tier 3). The daily-activity breakdown (the chart's win/loss/deposit/withdrawal markers) is now aggregated in the database instead of loading every closed position and transfer into memory and summing them in Python. Behavior is unchanged — verified by the full existing test suite plus new coverage for card-spends and sub-$1 transfers.

## [v3.12.3] - 2026-06-25

### Fixed
- Bull-flag/pattern take-profit now honors the bot's configured trailing deviation instead of always trailing by 1%.

### Changed
- Performance (code-review sweep #2, tier 3). The Account Value chart is now created once and updated in place rather than being torn down and rebuilt on every refresh and live-value update — which also means it no longer resets your zoom each time. Deal-chart and chart-modal candle fetches now cancel superseded requests so a slow response for a previous pair can't overwrite the current view. The transfer summary is aggregated in the database instead of loading every transfer into memory. Per-bot budget checks now make their two exchange calls concurrently. And the positions price feed no longer refetches just because open positions changed order.

### Fixed
- Manual safety-order sizing (code-review sweep #2). For bots that size safety orders as a percentage of the base order and don't use auto-calculated sizes, the base-order reference is now taken from the deal's actual first order rather than averaged from total spent. Previously, with volume scaling (or a safety-order percentage other than 100%), safety orders were mis-sized — and increasingly so deeper into a deal. Bots using auto-calculated sizes or fixed safety-order amounts were unaffected.

## [v3.12.1] - 2026-06-25

### Fixed
- Code-review sweep #2 (tier 2). Several correctness and stats fixes: the candle cache is no longer thrown away and re-fetched from Coinbase every monitor cycle (a key-matching bug defeated it, adding needless API load); limit-order closes on USD/USDC pairs now count toward win-rate stats (previously only BTC-quoted closes did); portfolio unrealized P&L is now correct for short positions and includes USDC-quoted positions (shorts previously showed $0 and USDC was omitted); short positions now use their actual paid fee rate for the fee-adjusted take-profit threshold instead of always assuming the default; wiping an account's history now also clears its bots' reserved balances so they can open new positions immediately; and a couple of guards against divide-by-zero in profit checks. Also, fetching news article content no longer briefly blocks the server while honoring a source's crawl delay.

## [v3.12.0] - 2026-06-25

### Added
- **Pause / resume a report schedule in one click.** Each schedule in Reports → Report Schedules now has a pause button — pause one to stop it from generating/emailing reports without deleting it or opening the editor, and resume it the same way. The Active/Paused badge updates immediately.

### Fixed
- Code-review sweep #2 (tier 1 — real-money & security). Closing a short position now waits for the buy-back order to fully complete before recording it (a partial mid-fill could previously mark the short closed while the rest was still filling — the same class of bug fixed for buys/long-sells in v3.11.6). Closing a position as "dust" when the wallet holds less than recorded no longer over-books proceeds it never received (it now values only what's actually held). Backtesting now verifies a supplied account belongs to you before using it.

## [v3.11.6] - 2026-06-25

### Fixed
- **Order fills are now recorded only after the order is actually complete.** A market order can fill in several pieces across price levels; the bot was reading the fill too early and recording a partial as if it were the whole order — e.g. a buy that ultimately filled 1.9 units was booked as 0.1, marking the deal "done" while the remaining 1.8 landed in the wallet untracked (and the mirror case on sells, under-booking a sale and misattributing its proceeds). The fill reconciler now waits for the exchange to report the order in a terminal state and records the full filled quantity. If an order can't be confirmed complete within the retry window, it's treated as unconfirmed and **not** booked (rather than booked at a partial), and the order-reconciliation monitor corrects it once it settles. This is what caused the "Untracked" balance to jump.

## [v3.11.5] - 2026-06-25

### Fixed
- **Report emails (and all other emails) now send.** On the production host they were authenticating with the server's cloud instance role, which has no permission to send email — so every scheduled/report email silently failed (and so did verification, password-reset, and MFA emails, which use the same path). Email now uses the configured sender credentials. When a report email *does* fail, Report History now shows the real reason (e.g. the actual delivery error) instead of a generic "Email delivery failed," and email errors are no longer swallowed.

## [v3.11.4] - 2026-06-25

### Security
- Requesting another account's coin blacklist when you aren't a member now returns a generic "account not found" instead of "not a member of this account," so account existence can't be probed.

### Fixed
- The virtualized positions list now measures its scroll offset after mount (and on window resize) instead of on first render, so rows line up with the list's actual position rather than the top of the viewport.

### Changed
- Code-review sweep (tier 4, cleanup). Routine per-cycle budget-breakdown log lines are now emitted at info level instead of warning — they aren't problems, and at warning they flooded log aggregators and buried real warnings. Plus internal tidy-ups with no behavior change (removed a dead query, a redundant parameter-type label).

## [v3.11.3] - 2026-06-25

### Changed
- Performance (code-review sweep, tier 3). Added database indexes for several hot-path lookups (per-account AI win-rate history, a bot's pending orders, the latest speculative-weights proposal per account, and the auth rate limiter) that were previously doing full table scans. The disk-backed portfolio cache no longer blocks the server's event loop while reading/writing, the sync database connections self-heal after idle periods, and an internal market-context cache is now memory-bounded so it can't grow without limit over a long uptime. No behavior change — these only make things faster/leaner.

## [v3.11.2] - 2026-06-25

### Fixed
- Code-review sweep (tier 2). `fixed_usd` bots now get a proper per-deal budget cap (previously their budget could fall back to the whole balance). Safety-order exhaustion is now counted correctly across cascade fills and short positions when deciding whether to open another same-pair deal. The order-reconciliation monitor no longer requests more orders than the exchange will return in one page (which could miss fills). Chart data fetches are cancelled when you switch pairs/intervals, so a slow response can't briefly show the wrong pair. Candle caching no longer serves a 100-candle price fetch to a 200-candle indicator request. Order-fill parsing is null-safe. A few resilience fixes: batch processing rolls back cleanly on error; the rebalancer API surfaces HTTP errors instead of returning malformed data; the position card's take-profit label and the in-card price bar's profit target now match the deal chart.

## [v3.11.1] - 2026-06-25

### Fixed
- Short (bidirectional) positions now manage correctly: their take-profit/stop-loss are computed from the short's actual cost basis (previously they used long-only fields, so a short showed 0% profit and could hit a divide-by-zero), trailing stops/take-profits trail in the right direction (price falling = winning), the mandatory price-drop check now applies to short safety orders, and grace safety orders activate on shorts.
- Dust position closes (when a remaining amount is too small to sell) now record the sale price and convert profit to USD correctly for BTC-quoted pairs, matching normal closes.
- Bull-flag exits now actually place the sell order (an internal call used a method that didn't exist, so the exit silently failed and left the position open) and only close the position once the exchange confirms the sale.
- Limit-order repricing (moving a resting limit order to the bid) now works on Coinbase — the cancel-confirmation was read incorrectly and always reported failure.
- Admin "force end session" now verifies the session belongs to the specified user before ending it.
- Bot statistics for a shared account now use that account's exchange credentials instead of the viewer's.
- Portfolio cache is now namespaced per account vs. per user (so a user whose account id coincides with their user id can't get the wrong portfolio served) and ignores stale on-disk entries after a restart.
- AI-decision history for a position now returns the full set (a null-position-id filter wasn't matching).

## [v3.11.0] - 2026-06-24

### Added
- **Grace safety orders.** A new per-bot setting, "Grace Safety Orders," lets a deal fire a few bonus safety orders *beyond* its configured maximum once the configured ones are used up — automatically, so you no longer have to manually bump a deal mid-dip. Grace orders are excluded from your up-front budget and concurrent-deal planning (so they don't reserve capital or reduce how many deals you can run); a deal's budget only expands — just-in-time, exactly like manually bumping "Max Safety Orders" — once that deal actually crosses into grace. They size and trigger by continuing the normal volume-scale/step ladder, and stack on top of any manual per-deal bump. On the deal chart, grace trigger levels and fills are drawn in a distinct amber so non-standard orders are easy to spot. Default is 0 (off) — existing bots are unchanged.

## [v3.10.1] - 2026-06-24

### Fixed
- Charts page now renders again. A performance change that lazy-loads the charting library caused the chart to be created while its container was briefly hidden during data load, leaving it 0 pixels wide with no way to recover — so no chart ever appeared (unless you happened to resize the browser window). The chart now tracks its container size directly and draws correctly once data loads.

## [v3.10.0] - 2026-06-23

### Added
- "Untracked" row in the Balances panel: shows the USD value of coins sitting in your wallet that aren't backed by any open deal (e.g. leftovers from a partial/closed sell, or pre-existing holdings). This makes the panel reconcile with Account Value — previously such holdings were invisible, so In Pos. + Available could silently fall short of the total. The row only appears when there's a non-trivial amount.

### Fixed
- A buy (base order or DCA) that the exchange never confirmed as filled is no longer booked as a $0 trade. Previously a non-filling buy would record an empty trade and, for a base order, leave a phantom "open" position holding nothing. Now an unconfirmed buy is rejected: the stray order is cancelled and the position is failed (new) or the DCA add skipped — mirroring the sell/short safeguards. No money was ever at risk here (buys never fabricated holdings); this removes the empty-position bookkeeping artifact.

## [v3.9.2] - 2026-06-23

### Fixed
- Positions can no longer be marked "closed" from a sell the exchange didn't confirm. If a market close order returned no fill data after retries (a true non-fill), the close logic could have assumed the full amount sold and booked phantom proceeds — closing the position while the coins stayed in the wallet. Now a close is only recorded from a confirmed, (substantially) complete exchange fill; an unconfirmed or partial fill leaves the position open to retry on the next cycle, defensively cancels the stray order, and flags the position for audit. This closes a latent path that could otherwise strand coins on a non-fill.
- The same fix was applied to the short-selling path (bidirectional bots): a short position is no longer opened or grown from a sell the exchange didn't confirm. An unconfirmed short fill is now rejected instead of inflating the short's recorded size with coins that never left the wallet.

## [v3.9.1] - 2026-06-19

### Fixed
- News fetching no longer floods the server logs with error traces when a linked article page returns unusually large HTTP headers. Such pages are now read with a larger header allowance and, when one still can't be parsed, it's skipped quietly (the article simply appears without its preview image/description, as before).

## [v3.9.0] - 2026-06-19

### Added
- Multi-agent AI trading team (`ai_team` strategy): instead of a single AI opinion, a team of specialized agents debates before each decision — a signal agent reads the setup, a bull and a bear agent argue both sides, a risk judge weighs the debate into a risk score and action, and a distribution step sizes the trade. Every decision is recorded with the full reasoning trail (per account) so you can see exactly why it chose buy/sell/hold. Conservative by design: it holds on any error, timeout, or low-confidence read, and never deploys more than the available budget. Opt-in per bot; configurable model, confidence floor, max risk, and max deploy fraction.

## [v3.8.0] - 2026-06-19

### Added
- Custom DSL scripting strategy (`dsl_trading`): write your own trading logic in a small, sandboxed mini-language — e.g. `if rsi(14) < 30: limit('buy', 'ETH-USD', 0.05)` or `if price('BTC-USD') > 100000: market('sell', 'BTC-USD', all)`. Supports `price()`, `rsi()`, `macd()`, Bollinger `%B`, and `limit`/`market` order actions with an optional `price='-1%'` offset. The script is parsed and validated when you save the bot (clear errors with line/column), and runs in a strict sandbox that cannot import modules, read files, reach the network, or access attributes — only the whitelisted market-data and order functions.

## [v3.7.0] - 2026-06-19

### Added
- TradingView webhook integration: bots can now receive alert webhooks from TradingView to trigger buy/sell actions. Each bot gets a unique webhook token (generated on creation with `webhook_enabled=True` or via the `POST /api/bots/{bot_id}/webhook-token` endpoint). Webhooks are rate-limited to 10 requests/minute per token and rejected for stopped bots.
- Telegram notification integration: users can configure a Telegram bot token and chat ID in settings to receive trade fill, position opened/closed, and bot started/stopped notifications. Supports commands via Telegram webhook: `/status`, `/positions`, `/pnl`, `/start <bot>`, `/stop <bot>`, `/help`. Notification types are individually toggleable.
- Fear & Greed Index indicator: adds FEAR_GREED as a tradeable aggregate indicator in the condition builder (e.g., `FEAR_GREED <= 25` to buy in extreme fear). Fetches from the alternative.me API with a 1-hour process-level cache and graceful fallback to the last known value on API failure.
- Backtesting engine: replay historical candle data through any strategy and get a performance report (total return, win rate, max drawdown, Sharpe ratio, profit factor, equity curve, trade list). Available via `POST /api/backtesting/run`. Uses a SimulatedBroker that handles buys, DCA, sells, and fee deduction.
- Automation rules: user-configurable if-then rules with trigger types (price threshold, holding threshold, profitability threshold, period check) and action types (cancel open orders, sell all positions, stop all bots, stop specific bots, start bot, send Telegram notification). Rules are account-scoped. CRUD via `/api/automation/rules`, manual trigger test via `/api/automation/rules/{id}/test`.
- Crypto basket / index trading strategy: a new `basket_trading` strategy that maintains a weighted basket of cryptocurrencies and auto-rebalances when allocations drift beyond a configurable threshold. Supports JSON string or list composition, weight normalization, drift computation, and generates buy/sell rebalance signals.
- Strategy optimizer / parameter sweep: sweep parameter permutations through the backtesting engine and rank results by fitness metrics (total return, Sharpe ratio, profit factor, win rate, max drawdown inverse). Generates all combinations from parameter ranges, runs a backtest for each, and returns a ranked report with the best configurations. Exposed via `POST /api/backtesting/optimize`.
- Market making strategy: a new `market_making` strategy that provides liquidity by placing symmetric buy/sell limit orders around a reference (order-book mid) price, profiting from the spread. Supports configurable spread (bps), order size, max inventory, recenter threshold, and inventory-skew that biases quotes to mean-revert holdings. Account-scoped; created stopped.

## [v3.6.0] - 2026-06-19

### Changed
- Take-profit targets are now honored **net of trading fees**. A bot no longer sells the instant gross profit reaches your target if round-trip fees would drop the net below it — every take-profit path (fixed, trailing activation, condition/minimum, the limit-order and order-book profit guards, and the market-order fallback) now requires your configured target to clear *after* fees, calibrated from the fee rate each position was actually charged.

## [v3.5.0] - 2026-06-19

### Added
- Closed deals now show whether the exit was manual or automatic, the triggering reason, exchange order ID, process role, and host that executed it.
- Automatic exits from an unexpected production process display a persistent warning, making stale-host activity immediately visible.

### Changed
- Bidirectional short trades now record actual entry and cover fees and report fee-net realized P&L; the account-scoped fee backfill supports both long and short spot history.

## [v3.4.12] - 2026-06-19

### Fixed
- The account-scoped spot-fee backfill now runs correctly from its documented repository location.

## [v3.4.11] - 2026-06-19

### Changed
- Spot trade P&L now uses actual exchange fees from both entries and exits, with a safe account-scoped backfill for existing Coinbase history.

## [v3.4.10] - 2026-06-19

### Fixed
- Final safety orders now tolerate only product-specific fill-rounding drift and round down to the exchange's quote increment, allowing the remaining position allocation to be used without exceeding its hard budget cap.

## [v3.4.9] - 2026-06-19

### Changed
- Production can now run the public web API separately from the exclusive trading worker, keeping page requests isolated from trading-loop load.
- The canonical deploy script detects split mode, restarts both services, and verifies each process reports its expected role.

### Added
- A self-verifying Lightsail cutover script installs the web/trader systemd units and automatically restores the combined service if either role fails health checks; `--rollback` restores combined mode explicitly.

## [v3.4.8] - 2026-06-19

### Added
- Web and trader process roles can now be staged independently, while the default combined role preserves the current deployment.
- Trading startup is protected by a renewable Redis leader lease; a second trader is rejected, and lease loss terminates the trader fail-closed before another process can take over.

## [v3.4.7] - 2026-06-19

### Changed
- Open-position loading now returns trade counts, safety-order totals, first/last buy data, and pending-order counts in the account-scoped position query, eliminating four database round-trips per refresh.

## [v3.4.6] - 2026-06-18

### Added
- Privacy-safe in-memory p50/p95/max timing summaries for backend route templates and browser startup milestones, available only to superusers at `/api/performance/summary`.

### Fixed
- The atomic Lightsail deploy now waits up to 60 seconds for application readiness instead of failing while systemd is active but Uvicorn is still starting.

## [v3.4.5] - 2026-06-18

### Changed
- Production frontend releases are now built off-host, uploaded as immutable versioned artifacts, and activated with an atomic symlink switch instead of rebuilding the live `dist` directory on the trading server.
- The canonical Lightsail deploy command now validates a clean tagged checkout, verifies production health, and supports immediate frontend rollback to the previous artifact.

## [v3.4.4] - 2026-06-18

### Changed
- Hard refresh metadata no longer waits for a remote `git fetch`; the app bootstrap endpoint now uses short-lived local version caches while explicit changelog refreshes retain remote update checks.

### Fixed
- Backend rebalance, TTS, and news-image tests no longer escape their fixtures and attempt live Coinbase, Bing, or DNS requests.

## [v3.4.3] - 2026-06-18

### Added
- Hard refreshes can paint a two-minute, user- and account-scoped tab cache immediately while revalidating every restored value against production.
- Browser startup milestones and API `Server-Timing` headers make authentication, account, route, and page-data latency visible in performance tooling.

### Changed
- The Positions page now loads completed-trade statistics, realized P&L, and balances through one account-scoped startup request instead of three HTTP round trips.
- Realized P&L native-currency totals are fully aggregated by product in SQL, eliminating row-by-row closed-position materialization.

## [v3.4.2] - 2026-06-18

### Changed
- Route-specific Lucide icons no longer inflate the blocking framework bundle, reducing the shared compressed startup payload by about 32 KB.

## [v3.4.1] - 2026-06-18

### Changed
- Hard refreshes restore valid authentication immediately instead of flashing a full-screen login loader.
- Positions and Bots begin loading against the saved account in parallel with account metadata, without first issuing duplicate unscoped requests.
- Direct-route bundles preload during startup.

## [v3.4.0] - 2026-06-18

### Changed
- Optimized Positions and Pages page load times:
  - **Backend**: `/positions/realized-pnl` now uses SQL conditional aggregation (`CASE WHEN` inside `SUM`) instead of fetching all closed positions and bucketing them in Python, reducing response time from O(n) Python iteration to a single indexed SQL query for USD profit sums.
  - **Frontend**: Position polling interval reduced from 5s to 10s, batch price polling from 5s to 15s, reducing API call frequency by ~60%.
  - **Frontend**: Combined four independent `usePosLfilter` loops (markets, bots, pairs, categories) into a single O(n) pass, reducing client-side recalculation work.
  - **Frontend**: Prior stats, realized-PnL, and balances queries retain their 120s interval; bots list retains 30s interval.

## [v3.3.9] - 2026-06-18

### Fixed
- Trading safety guards now fail CLOSED instead of fail-open: when the exchange API is unreachable, the bot HOLDS rather than executing market orders with zero slippage protection, unverified balance, or unverified profit thresholds.
- Limit order fill processing errors now re-raise instead of silently rolling back, preventing positions from staying "open" after the exchange has already sold the coins.
- Cancel-and-replace limit orders abort the replacement if the cancelled order's fill state can't be verified, preventing potential double-sells.
- Safety order (DCA) reconciliation errors now re-raise and isolate per-order, preventing stale average entry prices and infinite retry loops.
- Rebalance monitor no longer sets failed balance fetches to 0.0 (which caused unnecessary buy trades); the currency is skipped entirely instead.
- Perps bracket order cancel failures now abort the close instead of continuing, preventing double-close scenarios.
- Position budget bar no longer shows "Infinity%" when max_quote_allowed is zero.
- Loss amounts in the Position card now show a minus sign instead of relying on color alone.
- WebSocket no longer disconnects/reconnects when toggling audio notifications.
- Toast messages for friend online/offline and account invitations no longer show "undefined" when backend payload fields are missing.
- Add Funds modal no longer propagates NaN when aggregate value fields are missing from the API response.
- Limit Close modal now cancels in-flight API requests on unmount via AbortController.
- Bot toggle in Position card reads fresh state from the query cache to prevent double-toggle on stale memoized renders.
- Bots list is now filtered server-side by account instead of fetching all accounts' bots and filtering client-side.

## [v3.3.8] - 2026-06-18

### Fixed
- The Bots-page P&L chart now keeps a guaranteed mobile height without shrinking the full-height desktop chart.

## [v3.3.7] - 2026-06-18

### Fixed
- The Bots-page P&L chart keeps its intended height instead of collapsing out of view in responsive layouts.

## [v3.3.6] - 2026-06-17

### Fixed
- Clicking Link or Unlink in the Bot Budget Rebalancer no longer also toggles the bot details drawer.

## [v3.3.5] - 2026-06-17

### Changed
- Bot Budget Rebalancer max total allocation raised from 200% to 300%.

## [v3.3.4] - 2026-06-17

### Fixed
- The bot editor's "Current effective ceiling" no longer shows `calculating…`; it starts from the known exchange floor for the quote currency and refines when the live worst-case minimum loads.

## [v3.3.3] - 2026-06-16

### Changed
- Bot Budget Rebalancer sliders now behave more intuitively: dragging one slider down leaves the others alone, and dragging one slider up only redistributes when it would exceed the group's max total allocation. When redistribution is needed, it takes from the unlocked bot with the most allocation first.
- Bot Budget Rebalancer max total allocation raised from 150% to 200%.

### Added
- Backend validation test for the 200% rebalancer cap and account ownership checks.
- Pure frontend unit tests covering the rebalancer slider redistribution rules (lock, bound, max-cap, and 200% mode).

## [v3.3.2] - 2026-06-16

### Fixed
- The account-value chart no longer shows deposits, withdrawals, and trades from before you started tracking. Activity markers are now bounded to your tracking start (the first snapshot — e.g. right after an account reset), so months-old fiat transfers and card spends no longer get crammed onto a freshly-reset chart. Accounts that haven't started tracking yet are unaffected (still use the normal rolling window).

## [v3.3.1] - 2026-06-16

### Fixed
- The Overall-stats balances panel understated available funds. It subtracted the cash an open position had already spent buying its coin a second time — but that money already left the wallet, so the available figure was double-reduced (e.g. it showed $12.85 available when the real wallet balance was $29.43, matching the Portfolio view). Available now equals the live wallet balance minus only what's committed to unfilled limit buy orders, and matches the Portfolio breakdown. The same fix applies to every currency row (BTC/ETH/USD/USDC/USDT).

## [v3.3.0] - 2026-06-15

### Added
- A background safety audit that hourly checks every real trading account's open positions against the live exchange wallet and warns (in the real-money audit log) if a position no longer holds enough of its coin to sell the full size. This catches the kind of balance drift that previously surfaced only as a failed sell (`INSUFFICIENT_FUND`) — now it's flagged proactively, before you try to exit.

## [v3.2.2] - 2026-06-15

### Fixed
- Fixed the foreign-key cleanup migration so it correctly relaxes the order-history bot link before unlinking orphaned rows (the previous build tried to unlink first and stopped partway). Added guard tests that keep the migration's policy table from ever drifting out of sync with the models.

## [v3.2.1] - 2026-06-15

### Changed
- Order-history rows are now preserved when the bot that created them is deleted (the link is unlinked rather than the row blocking the delete) — an order audit trail should outlive the bot it belonged to. This makes both order-history links behave the same way.

### Fixed
- Applying the new foreign-key policy to the live database also cleans up years of accumulated orphaned rows left over from before these rules were enforced: dead (already-cancelled) order references are removed, stranded audit/analysis rows are unlinked from the records they could no longer reach, and millions of context-less leftover signal rows (whose position was long gone) are cleared out. The cleanup refuses to run and stops safely if it ever finds an orphaned order that isn't already finished, so a live exchange order can never be dropped.

## [v3.2.0] - 2026-06-15

### Changed
- Made every trading-record foreign key declare its delete behavior explicitly and consistently, so deleting a parent row can never silently erase financial history. Trades, positions, and pending orders now refuse the delete (RESTRICT); analysis and audit records (signals, order history, AI-opinion logs) keep their row and simply unlink when the thing they referenced is removed (SET NULL); derived value snapshots still clean themselves up (CASCADE). A guard test now fails if any future foreign key is added without the correct policy.

### Fixed
- Corrected the fresh-install database script, which had defined the trades→position link to cascade-delete — meaning a position delete would have wiped its trade ledger. It now uses the same protective RESTRICT policy as every other install path.

## [v3.1.0] - 2026-06-15

### Added
- A single, tested account-purge path (`app.services.account_purge.purge_account_history` + `scripts/purge_account.py`) that wipes one account's trade/order/position/value history in the correct foreign-key order, in one transaction, while preserving the account and its bots. Replaces ad-hoc reset scripts. Documented the trading-record foreign-key delete policy (RESTRICT on financial tables, SET NULL on analysis links, CASCADE on derived snapshots).

## [v3.0.2] - 2026-06-15

### Changed
- Hardened the paper-notification bridge so a future provider-wiring mistake can no longer blank the whole screen: it now reads its contexts through non-throwing accessors and degrades silently if mounted in the wrong place. Added a regression test that renders it with no providers and asserts it never throws.

## [v3.0.1] - 2026-06-15

### Fixed
- Fixed a blank/dark screen on load introduced in v3.0.0: the paper-notification bridge was mounted outside the notification provider and threw on render. Moved it inside the provider.

## [v3.0.0] - 2026-06-15

### Added
- A notification preference (Settings → Notifications) to **hide paper-trading trade pop-ups while a real account is selected**. When you're focused on a real account, paper-account trade notifications (and their sounds) are muted; switch back to a paper account and they reappear. Off by default.

### Changed
- Version numbering: the minor number now caps at 99 and rolls the major instead (so this release is v3.0.0, not v2.171.0). A major bump on this project no longer implies a breaking change.

## [v2.170.0] - 2026-06-15

### Added
- A dedicated real-money trade audit trail. Every buy or sell placed against a real exchange account is now recorded as one structured line — what was traded, the amount, the resulting order id, success/failure (including the exchange error on failure), and crucially **which subsystem initiated it** (a specific bot, the dust sweep, the portfolio rebalancer, a panic sell, or a manual operation). It also records when a position close has to be clamped because the wallet holds less than the position recorded — the exact signal behind the "stuck, can't sell" problem — so that class of issue is greppable after the fact. The trail lives in `backend/logs/real_money_trades.log` and also appears in the normal application log. Paper accounts are never recorded.

## [v2.169.4] - 2026-06-15

### Fixed
- Positions could get permanently stuck, unable to sell, with a repeating `INSUFFICIENT_FUND` error when the coins actually held on the exchange had drifted below what the position recorded (from fees, earlier rebalances/dust sweeps, or partial fills). Closing a position now sells what the wallet actually holds (with a tiny safety haircut) instead of blindly trying the full recorded size — so a drifted position closes for its real proceeds and stops retrying forever. If the remaining amount is below the exchange minimum, the position is closed as dust.

### Changed
- Added protective regression tests proving neither the dust sweep nor the portfolio rebalancer will ever sell coins that are held in an open bot position.

## [v2.169.3] - 2026-06-15

### Changed
- The Account Value figure in the header now shows cents (e.g. `$58.42` instead of `$58`), so small balances and intraday changes are no longer rounded away.

## [v2.169.2] - 2026-06-14

### Fixed
- The page can no longer be dragged sideways in portrait, exposing a blank strip on the right. A deal's price-bar edge labels could overhang past the screen edge and make the whole page scroll horizontally; that overflow is now clipped at the app level (without affecting the sticky header).

## [v2.169.1] - 2026-06-14

### Fixed
- Landscape phones now use the compact header and icon-only navigation instead of the dense desktop versions, which overflowed the screen — the header no longer spills past the edge, and the navigation bar no longer has to be side-scrolled to reach every tab. The full multi-column header and labeled tabs now appear once the screen is genuinely wide enough (≈1024px).
- The Active Deals **Grid** view now tiles two cards across on a landscape phone or small tablet (previously it only tiled on a laptop-width screen and showed a single column on a phone), so the toggle's grid layout is honored on the screen sizes where it matters.

## [v2.169.0] - 2026-06-14

### Added
- Active Deals now has a view-mode switch (Table / Cards / Grid) in the top-right of the page. **Table** keeps the compact sortable rows; **Cards** shows the full rich deal card one-per-row at every width; **Grid** tiles the rich cards side by side — two across on a laptop, three on a wide monitor. Your choice is remembered.

### Fixed
- Rotating your phone to landscape (or using a small tablet) now actually uses the extra width. The whole app was previously pinned to a fixed narrow width on those screen sizes, leaving large empty margins; it now fills the available width up to large-desktop size. This also un-cramps the Active Deals page.

## [v2.168.21] - 2026-06-14

### Changed
- The dust sweep now clears everything that's actually sellable: it sweeps free, non-reserved, non-target coins down to the exchange minimum (~$1) instead of a flat $5 floor. The per-coin "dust threshold" setting now acts only as an optional *higher* floor — set it above the minimum to deliberately keep some small holdings. New accounts default to sweeping everything sellable.

### Fixed
- The dust sweep now respects minimum-balance reserves — a coin held back as a reserve (e.g. a USDT spending float) is never swept.
- The "raise min_balance_usd so the rebalancer doesn't drain cash" warning no longer fires on accounts targeting ~100% USD, where the rebalancer can only move money *into* USD and can't drain it.

## [v2.168.20] - 2026-06-14

### Fixed
- Minimum balance reserves are now always honored, even when the shortfall is tiny. If a reserve (e.g. "keep 5 USDC") is just under target, the rebalancer buys the exchange's smallest allowed order to reach it — slightly overshooting rather than leaving you below the reserve — and that small surplus isn't sold back off. Top-ups are sourced from your largest free balance first so each order clears the exchange minimum, and nothing is bought if you can't afford even one minimum order.

## [v2.168.19] - 2026-06-14

### Fixed
- The portfolio rebalancer now sells small non-USD holdings it previously left stuck. It was using a flat $10 minimum order size (actually Coinbase's *perpetual-futures* minimum) for spot trades, so a few dollars of BTC/USDC/ETH could never be converted toward a 100%-USD target. It now uses each market's real minimum (with a $1 safety floor) and validates each order against it before sending.

### Changed
- The rebalancer's default "minimum trade size" guard dropped from 5% to 2% of the portfolio, so smaller allocations rebalance too. (Existing accounts keep their saved setting; adjust it under Rebalance settings.)

## [v2.168.18] - 2026-06-14

### Changed
- Syncing deposits/withdrawals from Coinbase is now much faster for accounts that hold many coins: the per-currency lookups run in parallel (bounded) and duplicates are checked in a single query instead of one per currency.
- Internal cleanup: income- and expense-goal progress now share one realized-income calculation instead of two copies of the same logic. No change to reported numbers.

## [v2.168.17] - 2026-06-14

### Changed
- Portfolio loads stay fast as trading history grows: realized profit/loss is now totaled by the database directly instead of loading every closed position into memory on each refresh. A new index keeps that lookup quick.
- The portfolio rebalancer's "dust" cleanup prices leftover coins in parallel (bounded) instead of one slow lookup at a time, so a rebalance check with many tiny balances finishes much faster.

### Added
- Developer tooling: a live symbol registry (`scripts/symbol_registry.py`) that scans the backend and flags duplicate function definitions, to keep the codebase DRY.

## [v2.168.16] - 2026-06-14

### Changed
- Pages that show charts now load a little leaner: the two charting libraries are bundled separately, so a page only downloads the one it actually uses instead of both.
- Internal cleanup: replaced a deprecated asyncio call across several backend services with its supported equivalent. No change to behavior.

## [v2.168.15] - 2026-06-14

### Changed
- Internal/test tooling only: updated the `pytest-asyncio` test dependency to clear a spurious "unclosed event loop" warning during the test run. No change to application behavior; production runtime is unaffected.

## [v2.168.14] - 2026-06-14

### Fixed
- The backend now shuts down cleanly. A restart previously logged "Application shutdown failed" because the Redis notification listener, when stopped, raised a timeout that aborted the orderly shutdown sequence; the shutdown path now handles that case and closes the listener's connection gracefully.
- Fixed an internal resource leak where the secondary background task loop did not fully release its database connections and event loop when stopped, accumulating across restarts.

## [v2.168.13] - 2026-06-14

### Changed
- Internal code cleanup: consolidated several copy-pasted pieces of logic into single shared helpers, with no change to behavior in most places. The session-maker plumbing shared by five background services (rebalancer, auto-buy, perps, delisted-pair, content-refresh) now lives in one place, as does USD currency formatting (Dashboard, Portfolio, prop-firm status) and quote-currency price precision (slippage, limit-close, and depth-chart views).

### Fixed
- Prices quoted in USDT or USDC now display with 2 decimals (matching USD) instead of 8 in the slippage-warning dialog and the order-book depth chart — previously only plain "USD" pairs got the 2-decimal treatment.
- Negative dollar amounts in the prop-firm drawdown panel now render in the standard `-$1,234.56` form instead of `$-1,234.56`.

## [v2.168.12] - 2026-06-13

### Fixed
- **The portfolio rebalancer no longer sells coins held inside open bot positions.** Coins a bot buys (e.g. BTC bought by a USD bot on BTC-USD) sit in the spot wallet as ordinary spendable balance, so the rebalancer counted them as free and — with a target like 100% USD — would sell them out from under the open position (leaving the position with nothing to take profit on). The rebalancer now subtracts coins committed to open positions before deciding what to sell, so it only ever trades genuinely-free funds. Each position's deployed capital still counts toward its quote currency at cost (BTC-bought-with-USD counts as USD, BTC-bought-with-ETH as ETH, ETH-bought-with-USDC as USDC), which also removes a double-count in drift detection. (The bot soft-ceiling/budget calculation already accounted for positions correctly and is unchanged.)

## [v2.168.11] - 2026-06-13

### Changed
- The auto-calculated base-order sizing now derives its DCA multiplier from the single authoritative full-cycle formula instead of re-deriving the same geometric series inline. No change to the sizes any bot produces — it removes a second copy of the math that could have drifted from the soft-ceiling calculation over time.

### Fixed
- A degenerate bot configuration (e.g. a negative volume scale that collapses the DCA multiplier to zero) no longer crashes auto-calculated order sizing; it now returns a finite fallback size instead.

## [v2.168.10] - 2026-06-13

### Fixed
- **Shared-account members can now see transfer history on accounts shared with them.** Deposit/withdrawal history, the transfer summary totals, and the dashboard's recent-transfers widget were owner-only, so a manager or view-only member who could already see an account's positions, bots, and order history saw an empty transfer list for it. Members now see the transfer history, summary, and recent-transfers for any account shared with them, consistent with the rest of that account's data. No data crosses the account boundary — passing an account ID you don't have access to still returns nothing.

## [v2.168.9] - 2026-06-13

### Fixed
- **Shared-account managers can now market-sell on accounts shared with them.** The manual market-sell action was owner-only, so a manager who could already cancel orders, force-close positions, and add funds on a managed account couldn't market-sell on it. Managers can now market-sell when they specify the managed account; view-only members and non-members still cannot, and the no-account convenience default remains owner-only. The order always executes against the owning account's exchange credentials.

## [v2.168.8] - 2026-06-13

### Fixed
- **Portfolio data could leak between a user's own accounts.** The persistent (restart-surviving) portfolio cache was keyed by user instead of by account, so a user with multiple accounts (e.g. a live exchange + a paper account) could be served one account's balances/positions for another after a restart. It's now keyed per account.
- **Short bots now count their safety orders correctly.** The DCA engine counted only buy trades, so a short position — which adds via sells — reported zero safety orders, corrupting safety-order numbering, size scaling, and trigger spacing. It now counts the direction-correct entry side and uses the short average entry price as the DCA reference. (Long bots were unaffected.)
- **The bot editor's auto-calculated order sizes now respect the soft ceiling.** When a soft ceiling reduced the effective deal count (e.g. 20 → 5), the budget calculator still sized base/safety orders for the raw configured max, under-sizing them. It now uses the same effective deal count the engine and the on-screen breakdown use.
- **Shared-account access gaps closed.** Shared-account managers can now see and act on perpetual-futures positions, and view order history, on accounts shared with them (these previously returned empty or errored for non-owners); bot AI/scanner log writes now match their read permissions.

### Added
- Parity tests pinning the frontend DCA-multiplier math to the authoritative backend formula, to catch soft-ceiling sizing drift between the two.

## [v2.168.7] - 2026-06-13

### Fixed
- **Bot edit modal: condition rows now wrap on mobile instead of being clipped.** The previous attempt stopped the sideways scroll by clipping horizontal overflow, which hid the right side of the condition builder's dropdowns so they couldn't be reached. This removes the clipping and instead wraps each condition's controls onto multiple lines on small screens (with the builder scrolling horizontally as a fallback), so the controls fit *and* stay reachable.

## [v2.168.6] - 2026-06-13

### Fixed
- **The bot create/edit modal no longer scrolls sideways on phones.** The advanced condition builder lays out its conditions with fixed-width dropdowns that are wider than a phone screen; because the whole modal shared one scroll area, that width stretched every section, clipping all the form fields off the right edge. The condition builder now scrolls horizontally on its own, and the modal panel contains horizontal overflow — so every other section (basic info, market type, budget, etc.) fits the screen, and only the condition rows scroll sideways when needed.

## [v2.168.5] - 2026-06-13

### Fixed
- **The price bar and deal chart no longer show a phantom safety-order marker after a cascade.** v2.168.4 corrected the "Completed" count, but the price-bar pip and the deal chart still derived their "safety orders triggered" count from trade rows — so a fully-deployed two-level cascade still drew a pending "SO2" marker. They now use the same authoritative deployed count.

## [v2.168.4] - 2026-06-13

### Added
- **Safety orders are numbered in Trade History, with combined labels for cascades.** Each safety order now shows its level number (e.g. "Safety Order #1"). When several levels filled together in one cascade order, they're labelled as a group — "Safety Order #1 & #2" or "Safety Order #1, #2, & #3".

### Fixed
- **The position card and price bar now reflect cascaded safety orders correctly.** After the v2.168.3 engine fix, the UI still under-reported cascades — showing "Completed: 1" and a phantom pending safety-order marker on the price bar when both levels were already filled — because it counted DCA trade rows. The backend now reports an authoritative count of safety-order levels deployed, and the "Completed" count and price-bar markers use it.

## [v2.168.3] - 2026-06-13

### Fixed
- **Cascaded safety orders now count every level they deployed.** When price drops past several safety-order trigger levels between checks, the bot correctly combines them into a single "cascade" order (one real exchange order). But it counted completed safety orders by trade rows, so a 2-level cascade was counted as 1 — under-reporting progress (e.g. showing "1 of 2" when both were done) and, on bots with remaining budget, letting it re-place an already-deployed level instead of moving to the next one. Trades now record how many safety-order levels they cover, and the completed count sums those levels. (Adds migration 086. Past cascades aren't retroactively recounted; new ones are accurate.)

## [v2.168.2] - 2026-06-13

### Fixed
- **Bot edit modal no longer scrolls sideways on phones.** The remaining horizontal overflow came from the form *sections* the bot modal renders — strategy config (preset thresholds), budget, and DEX config — which still used fixed multi-column grids on the smallest screens. These now stack to a single column on mobile and expand at the `sm` breakpoint, like the rest of the modal. The responsiveness regression guard was widened to cover modal form sections (not just files named `*Modal*`), since that gap let this overflow ship; game boards and other intentional fixed-geometry grids are deliberately out of scope.

## [v2.168.1] - 2026-06-13

### Fixed
- **Modals no longer overflow sideways on phones.** Several modals (Add Account, Create/Edit Bot, Limit Close, News Source Subscriptions, Donation) laid out form fields and value pairs in fixed two-column grids at every screen size, which crammed content and forced horizontal scrolling on narrow mobile screens. Those grids now stack to a single column on small screens and expand to two columns from the `sm` breakpoint up, so everything fits without sideways scrolling. Desktop layout is unchanged.

## [v2.168.0] - 2026-06-12

### Added
- **Limit orders for short safety orders.** Short bots set to limit DCA now place their safety orders as resting limit sells that *add* to the position when they fill, instead of silently falling back to a market order. This gives short DCA the same maker-style, price-controlled entries that long bots already had.

### Fixed
- **Filled limit DCA safety orders are now applied to the position.** Previously a limit safety order could be placed but its fill was never reconciled back into the position (it would show up only as a "stuck pending order"). A new reconciler now detects safety-order fills — for both long and short bots — and grows the position correctly (updating size and average entry), records the trade in your order history, and sends a fill notification. It never closes the position on a safety fill and is safe against partial fills and duplicates.

## [v2.167.12] - 2026-06-12

### Fixed
- **Transient Coinbase auth rejections (HTTP 401) are now retried with fresh credentials.** Authenticated requests regenerate their JWT/HMAC signature on each attempt and retry 401s (alongside the existing 429 handling) with exponential backoff, instead of failing immediately. This smooths over short-lived clock-skew / token-timing rejections that previously surfaced as spurious errors. Persistent 401s still raise after the retries are exhausted.
- **`service.sh status` no longer errors on older Bash.** Replaced a Bash 4+ uppercase expansion with a portable equivalent so the status command works on stock macOS Bash 3.2.

## [v2.167.11] - 2026-06-12

### Fixed
- **Bidirectional bots with auto-calc + soft ceiling now size their base orders correctly.** When the soft ceiling was active, bidirectional (long/short) bots split their budget across the *configured* max deals (e.g. 20) instead of the *effective* soft-ceiling count, under-sizing every base order (often flooring it to the exchange minimum) even though only a few deals could actually open. They now divide by the same effective ceiling the engine uses to gate new deals — matching the long-only path. Long-only bots were already correct.

## [v2.167.10] - 2026-06-12

### Fixed
- **Bot editor's "Current effective ceiling" now matches the bots page and the trading engine.** The editor recomputed the soft ceiling with its own copy of the formula, which divided by the per-deal cost before the exchange minimum had loaded — yielding a divide-by-zero that silently defaulted the ceiling to your configured maximum (e.g. showing "20" when the real cap was 1). It now uses the same shared calculation as the bots-page badge, falls back to the backend's authoritative value when the live estimate isn't ready, and shows "calculating…" instead of a wrong number.
- **Auto-calculated base order in the editor now matches actual deal sizes.** The same divide-by-zero made the editor split your budget across the configured max deals (e.g. 20) and floor the base order to the exchange minimum (showing "$1"), while the engine correctly split by the real soft ceiling (giving, e.g., "$1.83"). The editor now sizes orders against the same effective ceiling the engine uses.

### Changed
- The soft-ceiling helper now reports "not computable" (rather than a misleading number) when the exchange minimum is unavailable, so callers fall back to the authoritative backend value.

## [v2.167.9] - 2026-06-12

### Fixed
- **Bot budgets and soft ceilings no longer count other accounts' positions.** A bot's budget base (and therefore its DCA order sizes and soft-ceiling deal cap) is now calculated strictly from its own account's balance and open positions. Previously the market-budget calculation ran unscoped — summing the value of every position in the matching quote currency across *all* of your accounts (including paper accounts) and even other users — which could inflate a small account's budget enormously and let the soft ceiling allow far more concurrent deals than the account could fund. Budgets and ceilings now reflect reality.
- **Account budget views show the selected account.** The bots page and the "add funds" dialog now request budget figures for the specific account being viewed, instead of always showing the first connected exchange account. Multi-account users (and anyone viewing a paper-account bot) now see the correct per-account numbers.
- **Incomplete-candle aggregation test corrected.** A stale test was updated to match the shipped behavior where the still-forming final candle is kept and flagged as partial rather than dropped.

### Security
- **Per-account isolation for budget and balance calculations.** Exchange clients are now always scoped to a single account, and the aggregate-value endpoint authorizes account ownership before returning data. This closes a path where one account's (or user's) position values could bleed into another's budget math, and adds a loud warning if any future code path requests an unscoped calculation.

## [v2.167.8] - 2026-06-12

### Fixed
- **USD-equivalent stable valuation pairs no longer hit Coinbase tickers.** `USDC-USD`, `USDT-USD`, and other USD-pegged stable-to-stable valuation pairs now resolve locally to `1.0` in both authenticated and public Coinbase price helpers, preventing noisy ticker 404s while preserving USDC/USDT as separate quote-currency budget buckets.

## [v2.167.7] - 2026-06-12

### Fixed
- **Aggregate USD valuation no longer calls tickers for delisted products.** Whole-portfolio USD valuation now checks Coinbase's cached product catalog before pricing nonzero alt balances, uses catalog prices when available, and skips missing `{currency}-USD` products instead of generating ticker 404s for delisted assets.

## [v2.167.6] - 2026-06-12

### Fixed
- **Bot soft-ceiling displays now use the same quote-currency bucket as trading execution.** The account aggregate API now exposes a dynamic `market_values` map for Coinbase quote buckets discovered from the product catalog, and the bot UI uses the selected quote's bucket for soft-ceiling fallback math. USD, BTC, ETH, USDC, USDT, EUR, and any other Coinbase-supported quote market are treated as distinct deployable buckets instead of folding stablecoin markets into whole-account USD.
- **Soft-ceiling enablement now reads from a compatibility helper.** Runtime paths share one helper for the soft-ceiling flag so persisted effective caps are computed consistently across signal and batch flows.

## [v2.167.5] - 2026-06-12

### Fixed
- **Soft-ceiling enforcement now matches the GUI for percentage-budget bots.** The execution path now calculates soft ceiling from the real aggregate quote balance instead of `0`, and batch analysis splits budgets by the effective soft ceiling rather than the raw configured max deals. This fixes bots showing `1 / 2 (SC: Max 20)` while the backend still blocked second deals as if the ceiling were `1`.

## [v2.167.4] - 2026-06-12

### Fixed
- **The delisted-pair pruning job now cleans normalized bot pairs too.** Bots using the `bot_products` junction table now have delisted pairs removed from that table, not only from legacy JSON `product_ids`, so the startup/manual cleanup job matches the scanner's active pair source.

## [v2.167.3] - 2026-06-12

### Fixed
- **Configured delisted pairs are skipped before candle scans.** The multi-bot monitor now filters configured trading pairs through the cached Coinbase product list before pair processing, while still preserving pairs that have open positions so they can be managed or exited. The daily pair-pruning job also runs shortly after startup.
- **Bug-created sub-minimum failed orders can be purged from history.** Added a targeted cleanup for failed order-history rows whose error matches `Order size ... is below minimum ...`, leaving successful orders and unrelated failures intact.

## [v2.167.2] - 2026-06-12

### Fixed
- **Bots with legacy JSON trading-pair lists scan their configured pairs again.** Some production bots had their pair list stored in `bots.product_ids` but no `bot_products` junction rows, causing the monitor helper to fall back to `ETH-BTC` and miss new deal opportunities even when the UI showed capacity remaining. The helper now supports both storage formats, with regression coverage.
- **The version badge no longer reports an older tag as an available update.** The backend now checks git ancestry before setting `update_available`, so an untagged commit ahead of the latest tag does not show as "latest tag available." Release checks now verify `CHANGELOG.md`, `docs/architecture/index.json`, and git tags stay aligned.
- **Production runbooks now point at `fedora.local`.** Stale `testbot` and EC2-era commands were replaced with the current `zenithgrid.service` / distrobox production flow.

## [v2.167.1] - 2026-06-12

### Fixed
- **Candle API calls no longer hammer delisted products every cycle.** When Coinbase returns 404 for a product's candles (delisted pairs like WLUNA-USD, USDC-USD, etc.), the result is now negative-cached so subsequent requests skip the API call entirely for the cache TTL. Previously, every 10-second monitor cycle re-fetched candles for ~20 delisted products — wasting hundreds of API calls and slowing the loop.
- **QFL base_timeframe now correctly extracted in all code paths.** The `base_timeframe` key (used by QFL's multi-timeframe mode to fetch the ONE_HOUR base candle) was missing from the `indicators` dict loop in `get_timeframes_for_phases` and `calculate_bot_check_interval`. Bots using the `indicators` config format could miss base candles the same way the conditions-format path did before v2.167.0.
- **`aggregate_candles` no longer drops the most recent (forming) candle.** When aggregating smaller candles into larger timeframes (e.g., 3x ONE_MINUTE → ONE THREE_MINUTE), a trailing partial group was silently discarded. This meant the current forming candle — the most price-relevant one — was invisible to strategies. Partial groups are now included and marked with `_partial=True` so strategies can decide whether to use them.
- **Refresh token expiry message now says "Refresh token expired" instead of generic "Invalid or expired token".** Previously, when a user's refresh token expired, the API returned the same vague error as an invalid access token, making users think their session was broken rather than just needing to re-login.
- **Panic sell now clears rebalancer gate state when disabling rebalancing.** The panic sell flow sets `rebalance_enabled = False` but was missing the in-memory cache invalidation that the normal settings endpoint does (added in v2.167.0). Bots could remain stuck with a "Rebalancer paused" badge after a panic sell until the backend restarted.
- **Concurrent pair tasks can no longer exceed max_concurrent_deals.** When a bot was below its max-deal capacity, multiple pair tasks running concurrently shared a stale `open_positions_count` snapshot, allowing them to collectively open more positions than the configured limit. A per-bot lock now serializes the position-count check so each task sees the updated count.
- **Budget re-validated at order execution to prevent overspend.** The quote balance computed during budget calculation could be stale by the time the order hits the exchange (another concurrent pair task may have consumed part of it). Available balance is now re-checked just before order placement.
- **Position re-fetched before sell decision to prevent double-sells.** A position fetched at the start of signal processing could be closed by a concurrent task or limit order fill before the sell decision runs. The position is now re-fetched from the DB immediately before executing a sell, and the AI failsafe path does the same.
- **USD↔USDC two-leg rebalance now attempts rollback on partial failure.** The USD→USDC and USDC→USD conversions execute as two separate market orders (via BTC as intermediary). If the second leg fails, the first leg is now reversed to restore the original portfolio allocation instead of leaving the account in an intermediate state.
- **Silent exception swallowing replaced with logged warnings.** Several error handlers that silently discarded exceptions (`except Exception: pass`, bare `return None`) now log warnings with stack traces so failures in AI review provider queries, BTC/USD price lookups, and OG meta fetching are visible in logs.
- **Monitor loop errors now preserve stack traces.** Five background monitor loops (limit order, order reconciliation, missing order detector, startup reconciliation, PropGuard) were logging errors without `exc_info=True`, making root-cause diagnosis impossible. All now include full tracebacks.

## [v2.167.0] - 2026-06-11

### Fixed
- **Turning off portfolio rebalancing no longer leaves bots stuck "Rebalancer paused".** When you disable rebalancing on an account, the account's in-memory rebalancer gate cache is now invalidated and any bots currently in the gate/overweight sets are released, so they resume normal trading on the next monitor cycle. Previously, a stale 6-hour cache could keep showing the "Rebalancer paused" badge on bots that should have been un-paused, with a backend restart being the only way to clear it.

## [v2.166.19] - 2026-06-10

### Fixed
- **Fresh installs work on Python 3.13/3.14 again.** The pinned dependency versions (FastAPI, pydantic, uvicorn) had fallen behind what production actually runs; the old pydantic pin had no prebuilt packages for newer Python versions, so a fresh `pip install -r requirements.txt` failed trying to compile from source. Pins now match the production-proven versions (fastapi 0.136.3, pydantic 2.13.4, pydantic-settings 2.14.1, uvicorn 0.49.0), verified with a clean install and full test run on Python 3.14.

### Changed
- Test suite stays at zero warnings on Python 3.14 as well (replaced a deprecated asyncio helper in two tests; added the `httpx2` test dependency that newer Starlette's test client prefers).

## [v2.166.18] - 2026-06-10

### Fixed
- **Blank white screen after an update (seen on mobile).** The app's HTML page was served without cache headers, so browsers could keep a stale copy that pointed at JavaScript files deleted by the next deploy — the app then failed to boot. The HTML is now always revalidated (`no-cache`), and the versioned JavaScript/CSS files are cached as immutable for a year, which also makes repeat visits faster. If you currently see a blank screen, one hard refresh fixes it permanently.
- **News article dates from non-UTC feeds are now read correctly.** Published timestamps like `14:30+05:00` had their timezone stripped instead of converted, shifting them by up to several hours — which could prune fresh articles or keep stale ones.

### Changed
- **Test suite now runs with zero warnings** (down from 129): the backend migrated from FastAPI's deprecated `on_event` startup/shutdown hooks to the lifespan API, a deprecated SQLAlchemy union query pattern was modernized, dropped fire-and-forget coroutines are now closed properly, and dozens of test mocks were corrected (several were silently patching the wrong target or running real code unintentionally).
- Internal: migration files no longer hack `sys.path` (the migration runner provides the import path since v2.166.13).

### Security
- Upgraded `python-jose` (JWT library) from 3.3.0 to 3.5.0, picking up the fixes for CVE-2024-33663 and CVE-2024-33664.

## [v2.166.17] - 2026-06-10

### Fixed
- **The backend test suite now passes in a bare environment** — a fresh checkout with no Redis server, no `.env`, and no local secrets runs `pytest tests/` fully green, in any timezone:
  - The Redis integration test now skips cleanly (with a reason) when no Redis server is reachable, instead of failing.
  - The encrypted-credential masking test generates an ephemeral key instead of requiring `ENCRYPTION_KEY` in `.env`.
  - Seven tests that called `asyncio.get_event_loop()` (deprecated, and broken under newer pytest-asyncio) now use `asyncio.run()`.
  - Tests that built timestamps with local time (`datetime.now()`) or converted naive UTC datetimes with `.timestamp()` were timezone-dependent — they failed on any machine not set to UTC. They now build timestamps in UTC, matching the code under test.

### Added
- The `redis` Python package is now declared in `requirements.txt` — the backend imports it at runtime (rate limiting, broadcasts), but fresh installs previously had to install it by hand.

## [v2.166.16] - 2026-06-10

### Changed
- **Pages load faster: the charting library now loads only when you open a chart.** The Portfolio, Positions, and Charts pages no longer download and parse the charting engine up front — it is fetched the first time a chart actually appears (opening an asset chart, expanding a position, or landing on the Charts page). The Portfolio holdings table and the positions list now render without waiting for it.
- **The open-positions list stays smooth with 100 positions per page.** The list is now virtualized, so only the position cards on screen are rendered instead of all 100 at once — scrolling no longer lags on large pages. Grouping headers, card expansion, charts, notes, and pagination all work exactly as before.

## [v2.166.15] - 2026-06-10

### Changed
- Internal: replaced the deprecated `datetime.utcnow()` / `datetime.utcfromtimestamp()` calls throughout the backend with a small naive-UTC helper, clearing ~970 Python deprecation warnings from the test suite. Behavior is unchanged — timestamps are computed exactly as before — this just future-proofs the code against Python removing those APIs.

## [v2.166.14] - 2026-06-10

### Fixed
- **Stopping or restarting ZenithGrid now only ever touches ZenithGrid.** The previous release's clean-restart fix matched its shutdown signal too broadly, so on a server hosting several apps it could also signal another app's process. The shutdown now targets ZenithGrid's own listener (port 8100) specifically, leaving every other app on the host untouched.

## [v2.166.13] - 2026-06-10

### Fixed
- **Your accounts screens keep working even if bot records can't be read.** If the database's bot table becomes temporarily unreadable (for example during a storage-corruption event), the Accounts list and detail pages now still load and simply show a bot count of zero, instead of failing the whole page with an error.
- **Database migrations now apply correctly on PostgreSQL installs.** The migration runner was missing the PostgreSQL driver and didn't make migrations importable or point them at the right schema, so newer migrations could silently fail to apply on PostgreSQL. They now run correctly.
- **The backend service restarts cleanly.** On the containerized production host, stopping the service used to leave the old process holding its network port, so the next start crash-looped with "address already in use." The service now shuts its in-container process down on stop, so restarts and upgrades come up correctly the first time.

### Added
- PostgreSQL drivers (asyncpg, psycopg2) are now declared as project dependencies, so fresh installs on PostgreSQL work without installing those packages by hand.

## [v2.166.12] - 2026-06-10

### Changed
- **Performance pass across the platform — fewer API calls, faster pages.** Every change either reduces or leaves unchanged the number of requests to Coinbase and other third parties; nothing new bursts against exchange rate limits.
  - **Trading engine**: identical candle requests made at the same time now share one exchange call instead of each hitting the API; the seven chart timeframes per pair are fetched in parallel (capped at three in flight) instead of one after another; the limit-order checker connects once per account instead of once per position.
  - **Database**: added indexes for the position-detail and pending-order lookups that run constantly (pending-order lookups previously scanned the whole table), and several screens now ask the database for exactly what they need instead of loading every row — most visibly the AI cost summary, which no longer loads every logged AI call to add up totals.
  - **Web app**: the Portfolio, Bots, and Charts pages now share one portfolio refresh instead of each polling separately; invitation checks ride the existing real-time push with only a slow safety-net poll (previously every user polled every 60 seconds plus on every tab focus, forever); Dashboard widgets refresh on staggered timers so returning to the tab no longer fires five requests at once.

## [v2.166.11] - 2026-06-10

### Fixed
- **Corruption recovery now actually keeps the monitor cycle alive** — when a database read failed due to a bad storage block, the recovery path left the database transaction in an aborted state, so the very next read in the same cycle failed anyway and the whole cycle was lost. The transaction is now rolled back after a corruption error, so the remaining reads in the cycle (and your other bots) genuinely keep working.
- **Startup order reconciliation no longer logs a duplicate error during storage corruption** — a corruption event during the startup pass now produces the single concise warning it was supposed to, instead of also emitting the full startup error line.
- **Fewer false corruption alarms** — file-permission problems and missing database files are no longer mistaken for storage corruption; they surface immediately as real errors instead of being silently retried, so genuine misconfiguration gets noticed right away.

## [v2.166.10] - 2026-06-06

### Fixed
- **Trading keeps running through database storage corruption** — if the database develops a bad block, the background monitor loops now skip only the affected read and keep managing your other bots and open positions, instead of stalling the whole cycle. During such an event the logs show a single clear warning per cycle rather than a flood of repeated error tracebacks. Genuine (non-corruption) database errors still surface immediately.

### Changed
- Internal housekeeping: finished migrating leftover hardcoded host paths to the current production environment. No user-facing change.

## [v2.166.9] - 2026-04-24

### Fixed
- **Frontend test suite: 339 pre-existing `localStorage` failures resolved** — `jsdom@28` ships `window.localStorage` / `sessionStorage` as empty plain objects rather than `Storage` instances, so any test that called `localStorage.clear()` / `getItem()` / `setItem()` crashed with `TypeError: ... is not a function`. Added an in-memory Web Storage polyfill in `src/test/setup.ts` that installs real `getItem` / `setItem` / `removeItem` / `clear` / `key` / `length` when jsdom's slot is missing them. Suite goes from 2326 passed / 339 failed → **2669 passed / 0 failed (108 files)**. No product code touched.

## [v2.166.8] - 2026-04-24

### Changed
- **PWA icons updated to front-view neon truck** — swapped the tab/home-screen icons (16/32/180/192/512) to a dedicated square front-view of the neon truck with glowing headlights. Much more recognizable at small favicon sizes than the previous three-quarter view cropped from the login hero.

## [v2.166.7] - 2026-04-24

### Added
- **PWA icon + home-screen support** — neon truck icons (16/32/180/192/512) cropped from the login hero image, plus `site.webmanifest`, `apple-touch-icon`, and theme color so the app installs with a branded Zenith Grid icon on iOS and Android.

### Changed
- **Initial `<title>` is "Zenith Grid"** instead of the generic "Trading Platform" for a cleaner pre-load tab label. The brand-driven runtime title (`${shortName} - ${tagline}`) continues to override it once `BrandContext` resolves.

## [v2.166.6] - 2026-04-23

### Security
- **Order book endpoint no longer borrows other users' API credentials** — The `/api/orderbook/{product_id}` endpoint had a last-resort fallback that would grab any active CEX account in the system when the caller had no CEX account of their own. Even though the order-book data is public, this consumed the unrelated user's Coinbase API rate budget for strangers' requests. The fallback is removed — users without their own CEX account now get a 503 with a clear message to add one in Settings.

### Fixed
- **Bot-log endpoints no longer hide owner-bots when the user has shared accounts** — The bot access filter on AI logs, scanner logs, and indicator logs routers used a ternary (`Bot.account_id.in_(account_ids) if account_ids else Bot.user_id == current_user.id`) that silently excluded bots the user OWNS but which have no `account_id` set once the user accepted any shared-account invitation. Switched to `or_(Bot.user_id == current_user.id, Bot.account_id.in_(account_ids))` across all five affected sites. Not a security issue (over-restricted, never granted extra access), but a visible UX bug for users with both owned and shared bots.
- **Cumulative-profit chart query now correctly filters closed positions** — `Position.closed_at is not None` was Python `is not`, evaluating to `True` at query-build time (the Column object's identity) and never reaching SQL. Same for `Position.profit_usd`. Replaced with `.isnot(None)` so the filters actually apply. No security impact — the separate `account_id` filter still scopes correctly — but the PnL chart was pulling unclosed rows that happened to have `status = 'closed'` flipped without a `closed_at` or `profit_usd`.

## [v2.166.5] - 2026-04-23

### Security
- **Shared-account managers' order actions now correctly route to the owner's broker** — Four position-mutating endpoints (`limit-close`, `cancel-limit-close`, `update-limit-close`, `add-funds`) were using a FastAPI dependency that built a Coinbase client from the **caller's** default CEX account, even when the caller was a shared-account manager acting on a position that lives on someone else's account. The result was cross-account mis-routing: a manager clicking "close limit order" on your position would place the sell against **their** broker (selling their ETH); clicking "add funds" would spend **their** USD while the PnL accrued on your position. All four endpoints now resolve the exchange client from `position.account_id` instead, matching the pattern already used correctly in `force_close_position` and `sell_all_positions`. The `slippage-check` endpoint was also moved over for consistency since it reads ticker prices from the same broker. Regression tests pin the fix: the exchange resolver must be called with the position's account_id, not the caller's id, otherwise the vulnerability is re-introduced.

## [v2.166.4] - 2026-04-23

### Changed
- **Bots-list endpoint ~6x faster on cold cache** — `GET /api/bots/` was spending up to 18s on the first request every 5 minutes pricing each of the user's ~75 position products one-by-one through an authenticated ticker endpoint that has a 150ms global rate-limit lock. Now uses a single cached (1-hour TTL) public bulk-product fetch that returns all ~600 Coinbase product prices at once, falling back to the per-product path only for products the bulk response didn't cover (delisted, bulk endpoint failure). Cold-path wall clock measured 18.0s → 3.2s in production. Same fix also benefits `calculate_market_budget` (aggregate BTC/USD budget values), which propagates to every caller of that function — trading signal processor, bot validation, account snapshots, bull-flag processor, batch analyzer.

## [v2.166.3] - 2026-04-23

### Changed
- **Auto-calibration test coverage tightened** — internal test sweep found five previously-unexercised branches in the code shipped in v2.166.0–v2.166.2: the DB-exception fallback path in the per-user weights cache (trading keeps working when a query fails), the SQLite JSON-string parse branch (values coerced back to int), the apply endpoint's token-sub-mismatch rejection (forged token with wrong subject), the integer-rounding shave-down path, and the tuner's public-API ValueError propagation on impossible clamp constraints. No behavior changes — just more confident that regressions stay caught.

## [v2.166.2] - 2026-04-23

### Changed
- **Proposal status values consolidated** — the five status strings (`pending`, `applied`, `rejected`, `superseded`, `reverted`) are now defined once in a `ProposalStatus` class in the models module and imported everywhere, replacing ~10 scattered hardcoded string literals. A typo at any call site would have been silent before.
- **Calibration email link TTL now has one source of truth** — dismiss-token and apply-token modules both derive their 30-day TTL from a single `CALIBRATION_EMAIL_LINK_TTL_DAYS` constant, so they can no longer drift apart on a future tweak.
- **Proposals-list row cap pulled to a named constant** — the implicit 200-row ceiling on the history endpoint now lives as `_MAX_PROPOSAL_HISTORY_ROWS`. No behavior change.

## [v2.166.1] - 2026-04-23

### Fixed
- **Weight proposals list now scopes to the requested account** — `GET /api/accounts/{id}/speculative-weights/proposals` was filtering only by `user_id`, so users with multiple speculative-hosting accounts saw a merged list regardless of which account they queried. Now correctly filters by `account_id` too. Same-user only, so not a privacy leak — but confusing UX in the Settings → Weight Calibration History panel. Also switched the endpoint's auth from `get_current_user` to `require_permission(Perm.ACCOUNTS_READ)` for parity with the other account endpoints.

## [v2.166.0] - 2026-04-23

### Added
- **Auto-calibration pipeline for speculative scorer weights (Phase 1 — proposal mode)** — The Phase F calibration email that previously said "open Claude and paste this prompt" now ALSO runs a built-in tuner and appends a one-click "Apply proposed weights" link alongside the existing Claude block. The tuner (proportional-to-alpha algorithm) looks at per-component win rates, nudges high performers up and low performers down, respects floor/ceiling and a ±5 per-cycle change cap, and produces a new weights dict that always sums to 100. Kicks in once you've accumulated ≥500 closed speculative positions — below that, only the standard email with the Claude prompt fires.
- **Per-user scorer weights with full history** — New `trading.speculative_weights_proposals` table stores every proposal + its state machine (`pending` → `applied` / `rejected` / `superseded`). The scorer now resolves each user's effective weights from the latest `applied` row, falling back to the built-in defaults when none exists. Applied proposals take effect on the next AI evaluation (60-second cache, invalidated immediately on apply). One user's tuning never bleeds into another's.
- **One-click apply endpoint + dismiss flow** — `POST /api/accounts/{id}/speculative-weights/apply-proposal` behind a short-lived JWT (30-day TTL, scoped to user_id + account_id + proposal_id). Clicking the email link lands on Settings, the page transparently POSTs the token, shows a success/failure toast, and scrubs the URL so a reload can't double-apply.
- **Weight calibration history in Settings** — The Speculative Bucket card now renders a compact proposal history per account: status badges (applied / pending / superseded / reverted), the per-component deltas of each change (+3 volume_surge, −3 correlation_break, etc.), sample size, and date. Hidden on accounts with no history yet.

### Changed
- **`speculative_signals.WEIGHTS` renamed to `DEFAULT_WEIGHTS`** — The module constant now signals "these are the defaults used when a user has no applied proposal". A back-compat `WEIGHTS` alias stays in place so any external consumers still work. `score_speculative_setup()` gained an optional `weights` kwarg; existing callers behave identically.

## [v2.165.4] - 2026-04-22

### Fixed
- **Speculative sample + template: use ai_buy instead of ai_opinion** — Copying the Speculative Catalyst Hunter sample (or loading the DB template) filled the form with an `ai_opinion` / `"buy"` condition. The condition-builder widget renders the value into a number input, so the string `"buy"` triggered a browser "cannot be parsed, or is out of range" warning loop. Both the sample and the DB template now use `ai_buy` with numeric value `1`, matching the existing AI-Autonomous sample's convention.

## [v2.165.3] - 2026-04-22

### Added
- **Speculative Catalyst Hunter (USD) sample bot** — The "Sample Bots" section on the Bots page (the bots users see front-and-center, before clicking Create Bot) now includes a ready-to-copy speculative catalyst hunter alongside BB-Recovery, RSI-Runner, AI-Autonomous, and MACD. Click Copy to pre-fill the Create Bot form with the full catalyst-hunt configuration: AI entry across all USD pairs, 2x target in 24h, tight stop-loss, trailing take-profit, 24h max-hold, and the `is_speculative` bucket tag. Still requires a non-zero Speculative Allocation on the target account (Settings → Speculative Bucket) before save.

## [v2.165.2] - 2026-04-22

### Added
- **"Speculative Catalyst Hunter" starter template** — A new built-in default bot template for the speculative preset. Pick it from the template list in the "+ Add Bot" modal to copy a ready-made high-risk catalyst-hunter bot: `indicator_based` strategy with an AI-opinion buy condition, `ai_risk_preset: "speculative"` set, and a 1% base-order size. The preset-defaults merger fills in the tight stop-loss, trailing take-profit, 24h max-hold, and catalyst-mode prefilter on create. You still need a non-zero Speculative Allocation on the target account (Settings → Speculative Bucket) before the bot can open positions.
- **`/api/templates/seed-defaults` adds only missing defaults** — Instances that already seeded the older three-template set (Conservative/Balanced/Aggressive DCA) can now re-run seed-defaults to pick up the new Speculative Catalyst Hunter without duplicating the existing three. Previously the endpoint was all-or-nothing and would no-op on any pre-existing defaults.

## [v2.165.1] - 2026-04-22

### Added
- **Speculative Bucket card warns when rebalance floor is too low** — If Portfolio Rebalancing is enabled on an account and its `min_balance_usd` floor is less than 2× the speculative per-slot budget, the Dashboard bucket card now shows an amber "Rebalance USD floor is $X but per-slot budget is $Y — raise min_balance_usd to at least $Z" warning. This catches the case where the rebalancer would silently drain free cash out from under the speculative bot between entries, even though the bucket still shows headroom.

### Fixed
- **Bot form hides the Speculative preset UI when the strategy can't honor it** — The "+ Add Bot" modal was rendering the Risk Preset panel for every strategy type, which misled users into thinking Grid Trading or Arbitrage bots could be made speculative. In practice only `indicator_based` bots get the full package (bucket cap + catalyst-mode AI prompt + time-based forced exit), so the panel is now hidden on other strategies. Picking Speculative on an unsupported strategy no longer wedges the save button either — blocking state is cleared when the panel is hidden.

## [v2.165.0] - 2026-04-22

### Added
- **Speculative preset for catalyst-hunt trading** — A new "speculative" risk preset turns an AI bot into a 2x-in-24h catalyst hunter on microcap and midcap pairs. Picking it from the bot form's Risk Preset dropdown automatically fills in a tight stop-loss, trailing take-profit, a 24-hour max-hold timer, and a prefilter that welcomes already-up setups while still blocking crashers and too-late entries. The LLM is also switched into catalyst mode: its question becomes "is this likely to double?" and it's asked to return a 0-100 doubling-probability score alongside the usual signal.
- **Account-level speculative bucket with a hard cap** — Each account now has a Speculative Allocation setting (0-100% of portfolio USD) in Settings. All bots tagged with the speculative preset on that account share that pool; once committed cost-basis fills the bucket, new speculative entries are blocked until something closes. Winners do NOT expand headroom — cost-basis accounting keeps the "5% of portfolio" promise honest. A new Dashboard card shows bucket usage, available headroom, and the separate realized PnL from speculative closed positions.
- **Speculative signal breakdown on the AI reasoning view** — When the bot ran in catalyst mode, the Position AI Reasoning expander now surfaces the LLM's doubling-probability score plus a per-component fire breakdown (volume surge, compression breakout, momentum acceleration, micro/mid cap, correlation break, volume-vs-marketcap) so you can see exactly which signals scored the entry.
- **Calibration alert when real outcomes diverge from the initial weights** — A background monitor watches closed speculative positions and, once 50+ have accumulated and component win rates meaningfully diverge, emails the account owner a report plus a copy-paste prompt that a fresh Claude Code session can act on to re-tune the signal weights. You'll also see an in-app toast. The email has a one-click "dismiss" link that silences the alert for another 30 days.
- **Bracket exit discipline** — Indicator-based bots now honor a `speculative_max_hold_hours` setting: if a speculative deal doesn't pay off in time, it force-exits so the bucket slot releases on schedule instead of turning into a long-term bag.

### Changed
- **AI opinion log persists the full speculative scorer breakdown** — Every speculative-mode AI evaluation now records its doubling-probability score and per-component fire list alongside the usual signal/confidence/tool-call audit. This is what makes the calibration alert's per-component win-rate analysis possible.

## [v2.164.13] - 2026-04-22

### Changed
- **Open deals rows shed a few more fields the live list never reads** — The hot `GET /api/positions?status=open` path now omits several optional values that matter for detail or closed-position views but not for the active-deals list: `account_id`, `user_attempt_number`, close/profit-at-close fields, and `limit_close_order_id`. That trims each row a bit further on the 5-second open-deals refresh without changing the open positions UI.
- **Closed and detail views keep their full data** — The trimming only applies to the open positions list route. Closed/history views and single-position detail fetches still return those fields where they’re actually used.

## [v2.164.12] - 2026-04-22

### Changed
- **Open positions list stops carrying the full frozen strategy config on every poll** — The hot `GET /api/positions` list route now trims each row’s `strategy_config_snapshot` down to just the keys the open-positions UI actually reads for its cards and list-level affordances. That reduces per-row payload size on the 5-second open-deals refresh without changing the card behavior.
- **Full strategy snapshots still come back when a single deal is fetched** — `GET /api/positions/{id}` still returns the complete frozen strategy config, so chart, modal, and edit flows keep full-fidelity position detail when they need it. The optimization only applies to the list route.

## [v2.164.11] - 2026-04-22

### Changed
- **Open positions refreshes keep more of their backend work on the list-safe path** — The hot `GET /api/positions` list now reuses the aggregated first-buy quote amount when it needs to compute resize-budget hints for snapshot-less positions, instead of needing a trade-backed fallback path. That keeps the 5-second open-deals polling route leaner while preserving the “Resize budget” affordance on affected deals.
- **Active limit-close rows stop expanding fill-by-fill history on every poll** — The Positions list only shows summary limit-close status such as price and fill percentage, so the hot list endpoint no longer JSON-parses and serializes the full `fills[]` history for those rows. The response keeps the summary fields the card view actually uses and drops avoidable per-poll payload and CPU work.

## [v2.164.10] - 2026-04-22

### Changed
- **Open positions polling now spends its hottest refresh budget only where it matters** — The Positions page now polls open deals adaptively: active deals stay on a 5-second cadence, but accounts with no open positions back off to 30 seconds. Bot metadata on that page is no longer kept on its own 10-second polling loop, and the `/prices/batch` refresh is now driven by React Query instead of a separate manual timer. The page also slowed its secondary summary widgets (completed stats, realized PnL, balances) to a 2-minute cadence and only polls the currently visible tab on the Closed Positions page.
- **Each `GET /api/positions` refresh does less backend work** — The hot list endpoint no longer hydrates every position’s full `trades` and `pending_orders` collections just to build the list view. It now uses aggregate queries for trade counts, first/last buy prices, and pending-order counts, and only looks up the specific limit-close orders needed for rows that are actively closing via limit. The route also scopes blacklist lookups to just the symbols on the current page and only loads bot configs for positions that cannot compute resize budgets from their frozen strategy snapshot alone.

## [v2.164.9] - 2026-04-22

### Changed
- **Account-scoped bot views stop overfetching cross-account data** — The Dashboard, Closed Positions page, and open positions hook were still loading the full bot list and filtering it client-side when an account was selected. `GET /api/bots/` now accepts `account_id`, verifies that the caller can access that account, and returns only the relevant bots. Those frontend views now pass the selected account through, which trims response payloads and removes a chunk of wasted work on account-specific screens.
- **Positions page stops background batch-price polling in hidden tabs** — Even after the React Query polling cleanup in `v2.164.8`, the positions page still had a manual `setInterval(..., 5000)` loop for `/prices/batch` that kept running while the tab was hidden. That custom price-refresh loop now pauses when the document is hidden, cutting unnecessary frontend and backend churn when users switch away from the tab.

## [v2.164.8] - 2026-04-22

### Changed
- **Dashboard first paint is lighter after the Account Value fast-path work** — The Dashboard still kicked off a burst of non-critical requests on mount even after v2.164.6 fixed the slow account-value summary path. Reservations, transfer summary, PropGuard status, and per-bot stats are now deferred for 2 seconds after first paint, so the initial render can show the core totals, bot list, and deal counts sooner. Open and closed position summary queries are also now scoped by `account_id` at the API call instead of fetching broader result sets and filtering in the browser, and those polling queries stop while the tab is hidden.
- **Market price fetch policy is now shared instead of duplicated** — BTC/USD and ETH/USD price fetches were being managed independently in multiple places (`App`, `ClosedPositions`, positions hooks), which made polling/staleness behavior easy to drift over time. A shared `useMarketPrice()` hook plus `marketDataApi.getPrice()` helper now centralizes that path so those views reuse the same query behavior and cache shape.
- **Positions batch-price requests stop sending duplicate markets** — When multiple open positions shared the same product, the positions page still sent repeated symbols to `/prices/batch`. The request now deduplicates product IDs first, cutting a little unnecessary payload and backend work on every polling cycle.

## [v2.164.7] - 2026-04-22

### Changed
- **Product precision cache is no longer committed to git** — `backend/app/product_precision.json` auto-grows at runtime whenever the bot encounters a trading pair it hasn't seen before (that's been the case since v2.148.1). The file was still tracked in git, so every new coin showed up as a dirty working tree forever and the `.gitignore` entry for it never did anything on existing clones. The tracked baseline has been moved to `product_precision.seed.json` (read-only snapshot) and the runtime file is now properly untracked. Both loaders prefer the runtime file when present and fall back to the seed, so fresh clones start with precision data instead of an empty dict. No user-visible change — just no more spurious "modified" entries in `git status` after the bot runs.

## [v2.164.6] - 2026-04-22

### Changed
- **Account Value appears almost immediately on first login** — On paper accounts with lots of non-stable assets (the worst case on `testbot` was a paper account with 135 assets taking ~27 seconds on a cold cache), the Dashboard header used to sit on a spinner while the backend valued every holding one by one through Coinbase's public price API — USD lookup first, BTC fallback second, serial, no concurrency cap. The header now calls a new lightweight endpoint, `GET /api/accounts/{id}/account-value-summary`, that returns just `total_usd_value`, `total_btc_value`, and `btc_usd_price`. The summary is cached for 60 seconds, refreshed in the background when stale, and — for paper accounts — built through a shared valuation helper with bounded concurrency (max 5 in-flight price lookups) so we stay friendly to Coinbase rate limits. The Portfolio page still gets full holdings detail on demand via a new `include_details` flag on the portfolio endpoint. Net effect: the header shows a number in well under a second on first login instead of hanging on a cold-cache burst, without trading latency for throttling.
- **Dashboard startup is lighter** — The Dashboard page now code-splits its `AccountValueChart` and `MarketSentimentCards` widgets with `React.lazy` / `Suspense`, so the first render doesn't block on chart libraries it doesn't need yet. Also trims a little redundant work on the live portfolio warm-up path.

## [v2.164.5] - 2026-04-22

### Fixed
- **Positions page no longer spams the browser console with AI-opinion 404s** — The Positions page renders an "AI reasoning" expander for every row, which pre-fetches `GET /api/positions/{id}/ai-opinion` on mount so the widget can hide itself when no tool-use detail exists. For the common case of a freshly opened position with no opinion logged yet, the endpoint was raising `HTTPException(404, "No AI opinion logged for this position")`. The React component already swallowed the error in UI, but browsers still log every 4xx response to the devtools console — opening Positions with 20+ rows produced a wall of red "404 (Not Found)" entries. A missing opinion is a legitimate "no data" case, not a "not found" case. The endpoint now returns `200` with a `null` body when no opinion exists, and only returns `404` for the actual not-found cases (nonexistent position, or a position on an account the caller cannot access). No user-visible change on the page itself; the devtools console just stays quiet.

## [v2.164.4] - 2026-04-22

### Changed
- **Shared-account members can now see bot indicator logs** — `GET /api/bots/{bot_id}/indicator-logs` and `/indicator-logs/summary` previously filtered strictly by `Bot.user_id == current_user.id`, which meant a friend you shared an account with could see the bot and its trades but hit a 404 on the logs explaining *why* each trade fired. Both endpoints now use the same `accessible_account_ids` pattern the scanner-log and AI-log endpoints already use, so any role (owner, manager, shadow) can read the reasoning for bots on accounts they have access to.
- **Bot rebalancer view now reflects the shared account, not just your own bots** — The GET side of `/api/bots/rebalancer` verified account access via `accessible_accounts_filter` (correct) but then re-filtered the bot list by `Bot.user_id == current_user.id`, so a shared member always saw an empty rebalancer page even though the bots existed. The inner filter is removed; the bot list now comes straight from the account. The PUT side remains strictly owner-only since saving rebalancer settings can move real money.
- **Shared-account reports: PDF download opens up; delete stays owner-only** — `GET /api/reports/{report_id}/pdf` previously required `Report.user_id == current_user.id`, blocking managers and observers of a shared account from downloading the PDF of a report they could already read on the web. It now goes through the same `_get_accessible_report` helper the `get_report` endpoint uses, so any member with read access to the owning account can download. `DELETE /api/reports/{report_id}` and the bulk-delete endpoint remain owner-only — report deletion is irreversible and there's no undo.

### Security
- **`list_members` redacts peer emails for non-owners** — `GET /api/accounts/{id}/sharing/members` previously returned every other member's full email address to anyone with at least shadow access. If an owner shared one account with three friends, each friend got the other two's emails as a side-effect of opening the sharing panel. The service now takes the caller's account role; only the account owner sees the raw `email` field. For non-owner callers, `email` is null and `invited_by` falls back to the inviter's display_name rather than their email. Display name alone is enough to identify who's on the account without leaking a contact address.

## [v2.164.3] - 2026-04-22

### Changed
- **Portfolio calculations deduplicated** — `portfolio_calculations.py` previously carried four near-identical helpers that shadowed four others: `_process_cex_holdings` (shadow of `_build_portfolio_holdings` without bot-held-position tracking), `_apply_unrealized_pnl` (shadow of `_compute_position_pnl` + the inline apply loop), `_calculate_balance_breakdown` (positional-arg shadow of the `BalanceBreakdownParams`-dataclass `_compute_balance_breakdown`), and `_calculate_realized_pnl` (dict-shaped shadow of the tuple-returning `_compute_closed_pnl`). The four shadows have been deleted. The aggregated cross-account portfolio view (`get_account_portfolio_data`) now uses the same four canonical helpers as the single-account view (`get_cex_portfolio`) so the two paths stay in lock-step. A tiny behavior improvement comes along for free: the aggregated view now tracks bot-held base-currency amounts when computing each holding's `available` figure (previously it used Coinbase's `available_to_trade_crypto` as-is, which doesn't know about our open bot positions). The inline "apply asset_pnl to holdings" loop that was duplicated in both callers was also factored into `_apply_asset_pnl_to_holdings`. 189 lines of duplicate code removed; 62 portfolio-adjacent tests still pass.

## [v2.164.2] - 2026-04-22

### Changed
- **Accounts routers decoupled: schemas and TTL caches moved to shared modules** — `accounts_mutation_router.py` previously reached across the router layer with `from app.routers.accounts_query_router import AccountCreate, AccountResponse, AccountUpdate, AutoBuySettings, AutoBuySettingsUpdate, DustSweepSettingsUpdate, RebalanceSettingsUpdate, _TTL_REBALANCE_STATUS`, a classic router-imports-from-router anti-pattern that made the two files impossible to reason about independently. The eight Pydantic request/response classes now live in `app/schemas/accounts.py` (joining the existing `schemas/` package alongside `dashboard.py`, `market.py`, `position.py`, and `settings.py`), and the two per-account TTL caches (`_TTL_REBALANCE_STATUS`, `_TTL_DUST_SWEEP`) plus their interval constants now live in `app/services/account_cache.py`. Both routers import from the new shared modules; the cross-router import is gone. Test imports that had been reaching for the schemas via the query router were also retargeted at `app.schemas.accounts`. No behavior change — same endpoints, same responses, same TTLs. 171 affected tests pass.

## [v2.164.1] - 2026-04-22

### Changed
- **Silent exception swallows now log** — Twelve call sites that previously caught an exception and silently continued (bare `except: pass`) now emit a log line with full stack trace via `exc_info=True`. Targets: paper-portfolio coin pricing fall-through (3 sites in `portfolio_service.py` and `account_service.py`, plus the paper-trading client's own BTC/USD fallback), AI provider / broadcast failures (admin friend-notification push, invitation WebSocket push), cleanup paths that can't fail the caller (PIL image close in news-image cache, DB rollback after pair-processor error, ByBit WebSocket shutdown, last-error persistence after sell failure), and malformed-data parsing (content-source website URLs, CoinGecko ATH date). No behavior change — the same fallbacks still fire, but failures are now diagnosable from the logs. Bulk and top-level dust-sweep exceptions were also upgraded from plain `logger.warning(str(e))` to structured `logger.warning(msg, exc_info=True)` so stack traces are captured.

## [v2.164.0] - 2026-04-22

### Security
- **MFA lockout after repeated failures** — The shared `verify_mfa` helper (used by panic-sell, account deletion, account conversion, and anything else that gates on a fresh code) now counts failed attempts per user and returns HTTP 429 after 5 invalid codes within 15 minutes. A successful verification clears the counter, so legitimate users who mistype once are never locked out in practice. Previously an attacker who had session access could brute-force the 6-digit TOTP window indefinitely.
- **Invitation endpoints now rate-limited per user** — Invitation actions are capped by an in-memory sliding-window limiter keyed by user ID (not just IP). Inviting: 10/hr per account owner per specific account and 30/hr total across all an owner's accounts (the global cap is new; the per-account cap existed but ran as a DB query on every call — the new limiter is 0-RTT). Token actions (preview / accept / decline): 30/hr per authenticated user. Legit users never notice; enumeration / spray tooling hits 429 quickly.
- **Invitation-token errors no longer leak token state** — Previously the preview / accept / decline endpoints returned distinct error text for "token does not exist" vs. "already accepted" vs. "already declined" vs. "expired" vs. "invited email does not match your account," which let anyone with one valid-looking token probe for state transitions. All five failures now collapse to a single generic "Invalid or expired invitation." The service layer still raises descriptive errors for internal tests and logging.
- **Perps-portfolio endpoints no longer leak account existence** — `GET /accounts/{id}/perps-portfolio` and `POST /accounts/{id}/link-perps-portfolio` previously responded with 403 "Not authorized" when an authenticated user queried an account they could not access, which disclosed that the account existed. Both endpoints now uniformly return 404 "Account not found" for any inaccessible account ID. The GET endpoint additionally honors account-sharing membership (accessible to owners, managers, and shadows) rather than strict ownership; linking remains owner-only.

### Added
- **`services/user_rate_limit.py`** — Small in-memory per-user sliding-window limiter module. `check_user_rate_limit` counts allowed requests, `record_user_failure` / `clear_user_failures` handle brute-force-sensitive counters, and `prune_stale` returns memory. Drop-in: swap the module-level dict for a Redis store if the deployment ever goes multi-process.

## [v2.163.4] - 2026-04-22

### Changed
- **Code-quality quick-wins batch** — Four trivial cleanups flagged by the post-v2.163.3 audit: (1) the `_accessible_accounts_filter` wrapper in `accounts_query_router.py` was a pass-through to `account_access.accessible_accounts_filter` and has been removed; all eight call sites now use the shared function directly, and a redundant inline import in `get_bots_for_account` was also deleted. (2) `_ACTIVE_MEMBERSHIP = lambda uid: (...)` in `account_access.py` (which required a `# noqa: E731`) was promoted to a proper `def _active_membership_clauses(uid)` with a real docstring. (3) Migration 081's `cost_usd` column default was `DEFAULT 0` on a `DOUBLE PRECISION` / `REAL` column — corrected to `DEFAULT 0.0` to match the column type. (4) `docs/architecture/backend.json` claimed `portfolio_service.py` was 777 LOC after Phase 5; actual was 786 — corrected. No behavior change; all 166 account-related tests pass.

## [v2.163.3] - 2026-04-22

### Changed
- **Coverage gap cleanup for multi_bot_monitor and news_router** — Eleven new tests (four + seven) fill the two paths the prior sweep explicitly deferred. `news_router.get_videos_for_user` now has tests for both the PostgreSQL SQL-retention branch (mocked dialect) and the SQLite Python-side retention fallback, pushing router coverage from 75% to 85%. `multi_bot_monitor.monitor_loop` now has tests for empty bot-list handling, due vs. not-due bot scheduling, first-iteration 5-per-2s staggering, dynamic concurrency adjustment when memory capacity changes, per-bot scheduling errors being contained to that bot, stale cache pruning across indicators/schedule/candles, and outer-exception recovery — lifting monitor coverage from 67% to 82%. No production code was modified.

## [v2.163.2] - 2026-04-22

### Changed
- **Test coverage sweep for five historically-thin modules** — 80 new tests (1,735 lines) added across `multi_bot_monitor.py` (0% → 67% line coverage; 17 new tests covering cache cleanup, active-bot filtering, rebalancer-group logic, status reporting, pair-category filtering, and per-bot processing), `sources_router.py` (→ 96%; 11 new tests covering subscribed-source listing, dedup on custom-source add, and helper utilities), `blacklist_router.py` (→ 98%; 17 new tests covering AI provider settings, single-add, reason updates, blacklist checks, tenant isolation, user-override edge cases, and category settings shape), `accounts_query_router.py` (→ 82%) + `accounts_mutation_router.py` (→ 80%; 13 new tests covering default-account selection, perps portfolio status, and dust-sweep settings/execution — the Phase-5.3 split is now fully exercised), and `news_router.py` (44% → 75%; 22 new tests covering article image serving with path-traversal defense, cache stats/cleanup, video sources/feeds, article content, fallbacks, and DB-backed video retrieval). All 256 tests in these files pass, flake8 is clean, and no production code was modified. Remaining gaps are PostgreSQL-dialect-only SQL paths (not reachable from SQLite tests) and time-dependent asyncio scheduler loops that need a fuller orchestration harness.

## [v2.163.1] - 2026-04-22

### Changed
- **Architecture documentation drift fixes** — Two service modules that were never recorded in `docs/architecture/backend.json` are now listed: `services/account_access.py` (shared multi-user access filter helpers) and `services/account_sharing_service.py` (invitation and membership business logic). Four stale frontend component paths in `docs/architecture/frontend.json` were corrected to reflect their actual locations after Phase 5.4: `DCABudgetConfigForm`, `AdvancedConditionBuilder`, and `AccountValueChart` now point at `components/trading/`, and `BlacklistManager` points at `components/settings/`. No code changes.

## [v2.163.0] - 2026-04-21

### Changed
- **Code-quality sweep Phase 5 — modularization** — Six backend files that exceeded the 1200 LOC cap were split into focused modules, four frontend components followed the same treatment, and long functions inside the grid trading engine were decomposed into named helpers. No behavior change — identical public contracts, same tests, same routes. Backend splits: `database_seeds.py` → `app/seeds/` package, `signal_processor.py` → `app/strategies/signal_processor/` package with buy/sell decision submodules, `expense_builder.py` → three report modules, 470 LOC of pure math extracted from `portfolio_service.py` into `portfolio_calculations.py`, 255 LOC of SVG chart helpers moved out of `html_builder.py` into `html_charts.py`, and `indicator_based.py` helpers split out. Three cross-router private helpers were promoted to proper service modules — `_get_*_goal` / `_report_to_dict` moved from `reports_crud_router.py` to a new `report_access.py`, `_build_rebalance_response` moved from `accounts_query_router.py` to `account_responses.py` (taking its pydantic DTO with it so the service stays self-contained), and `_verify_mfa` moved from `panic_sell_router.py` to a new `auth/mfa_verification.py` and is now shared by the account conversion and account deletion flows. Frontend splits: `ExpenseItemsEditor.tsx` extracted `SortableExpenseRow` plus frequency/date helpers, `Settings.tsx` extracted `ActiveSessions` and `AdminDisplayNameField` plus device/time helpers, `DCABudgetConfigForm.tsx` extracted the DCA ladder calculator and condition normalization, and `PortfolioManagement.tsx` extracted currency/mode constants and cache helpers. All 11 touched files now sit under 1200 LOC. Architecture documentation (`docs/architecture/backend.json` and `frontend.json`) was synced; the long-missing `account_sharing_router.py` entry was also added.

## [v2.162.1] - 2026-04-21

### Changed
- **Code-quality sweep Phase 4 — silent failures now logged, dead code removed** — Six code paths that previously swallowed exceptions with a bare `pass` (perps monitor broadcast, background presence-update JSON parsing, offline presence broadcast, paper-trading USD/BTC price lookups, MFA email attribute parsing, multi-bot-monitor stale-client close) now log at warning/debug with `exc_info=True` so real failures are visible in the logs. Exception catches were also narrowed from bare `except Exception` to the specific errors each branch actually expects. Twelve unused-local and one unused-import site were deleted outright (not just silenced with `# noqa`) across the indicator calculator, bot/template routers, grid services, bull-flag / spatial-arbitrage strategies, the buy/sell executors, and `ai_spot_opinion`. No behavior change; flake8 `F401` + `F841` now reports zero findings under `backend/app/` and `backend/tests/`.
- **Ethereum RPC URL is now configurable via env** — A stray `ETHEREUM_RPC_URL = "https://mainnet.infura.io/v3/"` partial-URL constant in `dex_constants.py` was never read by any caller and was replaced with a proper `ethereum_rpc_url` setting in `config.py`. When set, `DexWalletService` uses it as the chain-1 RPC endpoint in preference to the public-node fallback; when empty (the default), the public RPC continues to be used.

## [v2.162.0] - 2026-04-21

### Added
- **AI usage & cost dashboard** (Settings → AI section) — A new panel summarizes your bots' AI activity over a selectable window (7 / 30 / 90 days) and shows total calls, input/output tokens, and estimated USD cost. Breakdowns are rendered by provider and by model so you can see which Claude / GPT / Gemini model family is driving spend. Scoped to the current user — other users' activity is never visible. Pre-Phase-F rows that predate per-call cost tracking appear under a "(legacy)" model bucket so historical activity stays visible.
- **Per-bot AI model override** — A new "AI Model Override" dropdown on the bot editor lets you pick a specific SDK model ID (e.g. `claude-haiku-4-5` for speed/cost, `gpt-4o-mini` for cheap prefilter, `gemini-1.5-pro` for long context) independently from the provider selector. Leaving it as "(provider default)" preserves the old behavior where the adapter's default model is used.
- **Per-call cost accounting in the audit log** — Every AI spot-opinion call now records `model_used`, `input_tokens`, `output_tokens`, and `cost_usd` on its `ai_opinion_log` row. The cost is computed from a built-in pricing table matched longest-prefix against the provider's reported model string, so dated snapshot IDs resolve to their base family's price. Unknown models fall through to zero cost rather than fabricating a number.

### Changed
- **AI adapters now report token usage** — The Anthropic, OpenAI, and Gemini providers all return a `TokenUsage` record alongside the response text and normalized tool calls. Usage is summed across every turn of a tool-use loop so multi-turn calls bill the complete token count, not just the final turn.

## [v2.161.1] - 2026-04-21

### Changed
- **Auth router test coverage expanded** — Added focused test coverage for four previously under-tested auth modules: `password_router` (forgot-password generic success / repeat-clears-old / reset-bumps-tokens-valid-after / cross-user token isolation), `email_verify_router` (valid token / forged / expired / used / cross-user isolation for both link-click and 6-digit code flows, plus the 3-per-hour resend rate limit), `device_trust_router` (list / revoke / revoke-all with expired-device filtering and cross-user isolation on every path), and `helpers.get_client_ip` + `_create_device_trust`. 33 new tests, all green. Also repaired two pre-existing broken account-member tests that the v2.160.5 goal-create fix had left with unresolved forward-reference imports.

## [v2.161.0] - 2026-04-21

### Security
- **Writes to global settings are now superuser-only** — The "update blacklist categories", "update AI provider setting", "update settings" (bulk), and "update setting by key" endpoints all wrote to the single global `Settings` row. They previously only required the `settings:write` / `blacklist:write` permission, which meant any permitted user could overwrite platform-wide trading configuration, the Coinbase API key, and blacklist taxonomy for every other user on the instance. These endpoints are now gated on superuser status. Non-superusers with the permission receive 403. Reads are unchanged.
- **Template name-uniqueness no longer leaks other users' template names** — Creating or renaming a bot template previously ran a global name-lookup and returned "Template with name 'X' already exists" if ANY user in the system already had one by that name — disclosing the existence of another account's private template. The uniqueness check now only considers the caller's own templates plus the globally-visible default presets. If a cross-user collision still trips the database's legacy unique constraint, a generic "could not be created" error is returned instead of leaking the name.
- **AI API key preview shortened from 8 to 4 plaintext characters** — The last four characters are enough to recognize a key in the Settings UI while minimizing what is shown on screen or in logs if a screenshot is shared.
- **Public market-data endpoints are rate-limited per IP** — Ticker, batch prices, candles, product precision, coin lists, and the BTC/ETH USD price helpers route through the existing `PublicEndpointRateLimiter` middleware (120 requests / 60 seconds / IP). Regression tests were added so the coverage list and the enforcement behavior stay pinned — previously there were none.

## [v2.160.5] - 2026-04-21

### Security
- **`resize_all_budgets` no longer falls through to a global rewrite when the caller has no writable accounts** — A code-quality sweep found that the bulk position-budget endpoint skipped its account filter entirely when a user with the `positions:write` permission had zero writable accounts AND supplied no `account_id` parameter. The query collapsed to `WHERE status = 'open'` across every user on the platform, rewriting `max_quote_allowed` on every open position. The filter is now always applied — empty writable-accounts lists match nothing instead of everything.
- **JWT signing key can no longer silently ship with its public default value in production** — The `jwt_secret_key` setting defaulted to the literal string `"jwt-secret-key-change-in-production"`. If `.env` was missing or the env var was unset, the bot booted with a publicly-known signing key. The config now refuses to instantiate when the default secret is used and `environment=production`, and logs a loud warning in development.

### Fixed
- **Creating a Reports goal no longer crashes with `AttributeError`** — `create_goal` read `body.minimap_threshold_days`, but the `GoalCreate` schema did not declare that field, so any real POST to `/api/reports/goals` raised `AttributeError` before the goal could be persisted. The field is now declared on both `GoalCreate` (default 90) and `GoalUpdate`, and end-to-end create tests pin the round-trip.

## [v2.160.4] - 2026-04-21

### Fixed
- **Canasta hands no longer freeze the browser when the AI cannot meet the initial meld threshold** — The AI's melding loop detected progress via a reference check, but the meld function returns a new state object (with an error message) even on rejected attempts. When the AI held three low-point cards and owed an initial 50-point meld, the loop kept retrying the same rejected meld and never advanced to discard. The loop now measures progress by whether cards actually left the hand.

### Changed
- **Frontend test-suite maintenance (round two)** — Fixed 86 further pre-existing test failures that had been masked by the Canasta engine hang. Covers AuthContext (wrapped renders in `QueryClientProvider` after the provider began reading from React Query), `computeEffectiveAggregateValues` import moved to `components/bots`, user-scoped storage keys in game-state tests, the new `cards` game category, score entries now storing `{score, score_type}` objects, updated `positionsApi` default limit, and corrected mock paths in the accounts management test. Full frontend suite now runs green (2606/2606) in under three minutes.

## [v2.160.3] - 2026-04-21

### Fixed
- **Expense categories dropdown in Reports now loads correctly** — The "Expenses" target editor was showing an empty category list, making it impossible to pick a category when adding or editing an expense item. The `/api/reports/expense-categories` endpoint was being shadowed by the `/api/reports/{report_id}` int-typed catch-all route because the CRUD router was registered before the generation router, so the backend returned a 422 before the intended handler could run. Fixed by reordering router registration so the specific endpoint matches first, and added regression tests that assert the route resolution order.

### Changed
- **Frontend test-suite maintenance** — Fixed 22 pre-existing test failures that had accumulated as games, audio catalogs, and components evolved past their original assertions: PanicSellModal, NotificationContext, songRegistry, sfxRegistry, dinoRunnerEngine, and EuchreEngine test files now pass. Mock paths corrected where the system-under-test import moved, hardcoded game/song counts replaced with dynamic assertions, and Euchre's `ordering up` flow updated to reflect the `goAlonePrompt` phase that now sits between order-up and dealer discard.



### Changed
- **Internal cleanup: frontend ESLint errors zeroed out** — Resolved all 58 remaining ESLint errors across 28 frontend files. Fixes include renaming a shadowed `Infinity` identifier in the games icon map, combining `let` + destructure-and-reassign patterns into `const` destructuring across the card/arcade game engines, replacing deprecated `Function` types with explicit signatures in a chart test, hoisting several `useCallback`s above conditional early returns in multiplayer lobbies (Crazy Eights, Gin Rummy, Go Fish, and the race overlay) to comply with React's rules of hooks, and adding explicit ignore comments to intentional empty catch blocks. No user-facing behavior change.

## [v2.160.1] - 2026-04-21

### Changed
- **Internal cleanup: Pydantic V2 + React hook deps** — Migrated 19 deprecated `class Config:` blocks across 10 schema/router modules to Pydantic V2's `model_config = ConfigDict(...)` form, silencing all Pydantic deprecation warnings on startup. Also fixed a React `exhaustive-deps` warning in the positions filter hook by stabilizing `getGroupKey` with `useCallback`. No user-facing behavior change.

## [v2.160.0] - 2026-04-21

### Added
- **"AI reasoning" expander on position cards** — Every open position that was evaluated with tool use now shows a small collapsible "AI reasoning" row under its notes. Expanding it reveals the AI's signal (buy/sell/hold), its confidence, the model it used, the reasoning text, and the list of tools it called (portfolio, recent prior signals, etc.) with an expandable "what the AI actually saw" summary for each tool. Single-shot evaluations (no tool use) stay hidden to keep the card uncluttered.

### Changed
- **Type cleanup around position P&L cache** — Introduced named types (`CachedPnL`, `PositionWithPnL`, `SlippageCheckResult`) to replace scattered `any` usages in the positions module. No behavior change, but future errors around cached P&L shape will be caught at compile time.

## [v2.159.0] - 2026-04-21

### Added
- **AI analyst now learns from its own track record** — Every time an AI bot decides to buy or sell, its full reasoning (signal, confidence, reasoning, and any tool calls it made) is saved. When the trade eventually closes, the outcome (win/loss/breakeven and realized P&L) is stitched back onto the original opinion. A new tool `get_prior_ai_signals` exposes this history to future evaluations, so the AI can see how its recent calls on the same product have actually played out before giving a new opinion. Logs are kept for 90 days and then pruned automatically.
- **Multi-provider AI tool use** — The AI analyst now supports tool calls across every provider (Anthropic, OpenAI, Gemini, Grok, DeepSeek). A unified provider adapter layer normalizes the tool-call loop so all providers receive the same portfolio + position context and the same set of tools, regardless of their native API shape.
- **Portfolio + position context tools** — AI evaluators can now ask for the user's current portfolio breakdown, open-position status, and recent outcomes as structured tool results instead of fixed prompt text. Tools can take arguments (e.g. lookback window), so the AI pulls only the context it actually needs for each decision.

### Fixed
- **Chat unread-counts query no longer runs for users without chat permission** — The frontend was querying unread counts unconditionally on page load, triggering a noisy 403 for users whose group lacks `social:chat`. The query is now gated on the permission check.


### Fixed
- **WebSocket reconnect no longer spams console errors when the access token is expired** — After a 30-minute session without a page reload, the JWT in the WebSocket URL could expire (e.g. if the browser tab was throttled or the auto-refresh timer fired late). The reconnect now checks token expiry first and silently refreshes it before opening the socket. If the refresh fails the socket is simply not reopened until the user logs back in.

## [v2.158.13] - 2026-04-03

### Added
- **Caps Lock warning on all password fields** — All password inputs (sign-in, sign-up, reset password, and all three fields in the Settings change-password form plus the MFA confirmation fields) now show an amber "⇪ Caps Lock is on" hint whenever Caps Lock is active. The warning disappears automatically when Caps Lock is turned off. The sign-in field suppresses the warning when the "show password" eye toggle is active (since the characters are already visible).

## [v2.158.12] - 2026-04-03

### Changed
- **Settings: Change Password now enforces the same complexity rules as account creation** — The "Change Password" form now shows the password strength meter (4-segment bar + requirements checklist) and requires the new password to meet the same rules: at least 8 characters with uppercase, lowercase, and a number. The submit button stays disabled until all requirements are met.

## [v2.158.11] - 2026-04-03

### Fixed
- **Bots page: 500 error on products for shared/paper accounts** — The `/api/products` endpoint was wrapping its entire body in a broad `try/except` that swallowed the 404 `HTTPException` from the account ownership check and re-raised it as a 500. Fixed by moving the access check outside the try block. Also updated the check to use the `accessible_accounts_filter` so member accounts (including Demo BTC Paper) work correctly.
- **Bots page: 404 on rebalancer for shared accounts** — The rebalancer endpoint (`GET /api/bots/rebalancer`) used a strict owner-only query, rejecting accounts accessible via membership. Updated to use `accessible_accounts_filter` so managers and account members can view the rebalancer state.
- **Bot form: "worst case minimum" always 405** — Frontend was calling `POST /api/bot-validation/get-worst-case-minimum` but the endpoint is mounted at `/api/bots/get-worst-case-minimum`. Fixed the URL in `api.ts`.

## [v2.158.10] - 2026-04-03

### Fixed
- **Dashboard market metric cards no longer show 503 when data sources are unavailable** — All metric endpoints (Fear/Greed, BTC block height, US debt, BTC dominance, altseason index, stablecoin market cap, total market cap, mempool, hash rate, Lightning, ATH, BTC RSI) now fall back to stale cached data if the upstream API is unreachable. Previously any cache miss during an outage returned a 503; now the last known value is served with a warning log, and 503 is only raised if no cache exists at all.
- **US National Debt card: duplicate projected milestone** — When current debt is just below a round trillion that is also a round 5-trillion boundary (e.g. $39.xT → next $1T and next $5T both land at $40T), the second milestone row now advances to the next $10T boundary instead of repeating the same value.

## [v2.158.9] - 2026-04-03

### Fixed
- **README accuracy corrections** — Fixed several stale or incorrect claims: strategy count corrected from 6 to 5 (Bull Flag and AI Spot Opinion are sub-modes of Indicator-Based, not separate strategies; Grid Trading added to the list); indicator card count corrected from "16+" to 14; replaced "Never Sells at a Loss" promise language with accurate "profit-target enforcement" framing; Python version recommendation updated from 3.13 to 3.11+; troubleshooting log command updated from stale `.pids/backend.log` to `journalctl`; Twitter/Reddit "Sentiment Ready" claim clarified as planned rather than implemented.

## [v2.158.8] - 2026-04-03

### Fixed
- **Dashboard sparkline width(-1)/height(-1) warning fully eliminated** — The previous fix deferred chart rendering by two animation frames, but Recharts' `ResponsiveContainer` always initializes its internal state to -1 before its own ResizeObserver fires, so the warning still appeared on first render. Replaced `ResponsiveContainer` with direct container measurement: a `ResizeObserver` on the wrapper div passes explicit pixel dimensions to `AreaChart`, so the chart only renders when a real measured width is available.

## [v2.158.7] - 2026-04-03

### Fixed
- **Dashboard sparklines no longer log width(-1)/height(-1) warnings** — Recharts was measuring carousel cards the moment sparkline data arrived from the API, before the browser had laid out off-screen cards. The render deferral now triggers from when data first becomes available (not from component mount), so the chart waits two animation frames for layout to settle before measuring.

## [v2.158.6] - 2026-04-03

### Security
- **npm dependency security update** — Updated frontend dependencies to address flagged vulnerabilities: `react-router-dom` 7.10.1 → 7.14.0 (CSRF/XSS patches), `rollup` 4.53.3 → 4.60.1 (path traversal fix), `undici` 7.22.0 → 7.24.7 (WebSocket/HTTP smuggling fixes), `axios` 1.13.2 → 1.14.0 (safe upgrade away from the supply-chain-compromised 1.14.1). None of these vulnerabilities were directly exploitable in our deployment, but the updates are clean and non-breaking.

## [v2.158.5] - 2026-04-03

### Fixed
- **Dust sweep and rebalance status endpoints no longer time out** — The v2.158.2 parallel-fetch fix used `asyncio.gather()` over individual ticker calls, but those calls go through a 200ms rate-limiter lock that serializes them regardless of concurrency. An account with 40 altcoins would still wait 8+ seconds minimum. Both endpoints now use a single bulk `list_products()` call (cached 1 hour, returns all ~500 products with current prices) — pricing 40 coins now takes milliseconds instead of up to 45 seconds.

## [v2.158.4] - 2026-04-03

### Fixed
- **Delisted pairs in paper accounts no longer spam 404 errors** — Coins that were once traded but are no longer listed on Coinbase (e.g. RONIN after its delisting) would cause repeated failed price lookups on every bot cycle. The daily pair-sync job now identifies these coins and the paper trading client skips pricing attempts for them. Balances are preserved exactly as on a real exchange — you can't remove worthless coins from your wallet, and neither can we.
- **Single-pair bots with a delisted pair are now auto-deactivated** — The daily pair-sync previously only scanned the multi-pair list (`product_ids`) but ignored the legacy single-pair field (`product_id`). A bot whose sole trading pair was delisted would keep running and firing 404s indefinitely. It is now detected, deactivated, and its pair cleared automatically.

## [v2.158.3] - 2026-04-02

### Fixed
- **Rebalancing toggle reverts on page refresh** — Turning rebalancing on or off now survives a page refresh within the same browser session. The session storage cache was not being updated after a mode change, so a fresh page load within 5 minutes would restore the old state from cache instead of showing the current setting.

## [v2.158.2] - 2026-04-02

### Fixed
- **Rebalance status timeout** — The portfolio rebalance status endpoint no longer times out when an account has many open positions. Price lookups for all open positions are now fetched in parallel instead of one at a time.
- **Dust sweep settings timeout** — The dust sweep settings endpoint no longer times out for accounts with many altcoin balances. Altcoin USD price lookups are now fetched in parallel instead of sequentially.

## [v2.158.1] - 2026-04-02

### Fixed
- **Frontend component path cleanup** — Removed stale import path references after component folder reorganization in v2.158.0.

## [v2.158.0] - 2026-04-02

### Security
- **MFA required to delete accounts** — Deleting an account now requires MFA verification (TOTP or email code) before the deletion proceeds.
- **MFA required to sell portfolio to base currency** — The "Sell Portfolio to Base" action now requires MFA verification.
- **TOTP required to disable email MFA** — If you have TOTP (authenticator app) active, disabling email MFA now requires your TOTP code as a second confirmation.
- **Task ownership enforcement** — Panic sell status and portfolio conversion status can no longer be read by users other than the one who initiated the task.
- **Shared-account access fixed** — Managers on shared accounts can now correctly place, cancel, and update limit close orders and perform manual position operations (add funds, update notes). Previously only the account owner could do these.
- **Rate limiting on auth endpoints** — `/auth/refresh` is now limited to 60 requests/hour. `/auth/change-password` is limited to 5 requests per 15 minutes.
- **Email MFA resend rate limiting** — Resending a login email code is now rate-limited to 5 attempts per 5 minutes.

### Fixed
- **Rebalancing toggle: 400 error** — Turning portfolio rebalancing off no longer returns a 400 "percentages must sum to 100%" error. Percentage validation is now skipped when only toggling the enabled flag.

### Changed
- **Internal: service layer extracted** — Business logic for portfolio rebalancing, P&L calculations, news querying, and seasonality management has been moved from routers into dedicated service classes. No user-visible behavior change.
- **Internal: router files split** — The accounts and reports routers have each been split into separate query and mutation files for better maintainability. No user-visible behavior change.

## [v2.157.2] - 2026-04-02

### Added
- **Portfolio: Hide Dust toggle** — The Holdings table now has a "Dust hidden" / "Show all" button in the header. When enabled (default), holdings worth less than $1 USD are hidden. The count of hidden dust entries is shown in the button. The setting is remembered across page refreshes and navigation.

## [v2.157.1] - 2026-04-02

### Fixed
- **Panic Sell: force market orders** — Panic sell now always forces a market order for each position, bypassing the bot's limit-order preference and profit-floor checks. Positions that had a pending limit close order are reset before selling so they are not skipped.
- **Panic Sell: rebalancers disabled before sells** — Rebalancers, auto-buy, and minimum balance reserves are now disabled in a phase that runs *before* position selling begins, preventing the rebalancer from buying into other bases while sells are in progress.
- **Manual force-close: slippage override** — When a bot's VWAP profit is below its take-profit floor, force-closing a position now shows a "Sell Below Target?" confirmation dialog instead of a dead-end error toast, letting you proceed or cancel.

## [v2.157.0] - 2026-04-02

### Added
- **Panic Sell — Emergency Liquidation**: A new "🚨 Panic Sell" button on the Positions page lets you immediately cancel or market-sell all open positions across every bot on your account in one action. Options include: converting all freed balances to a target currency (USD / USDC / USDT / BTC / ETH) using automatic intermediate-pair routing if a direct pair doesn't exist; stopping all active bots; disabling the portfolio rebalancer and bot rebalancer groups; disabling auto-buy BTC; and zeroing all minimum balance reserves so conversion can proceed fully. The operation runs as a background task with a live per-phase progress meter. Protected by MFA — requires your authenticator code (TOTP) or a one-time email code before execution.
- **Portfolio Conversion: USDC, USDT, ETH targets**: The "Convert Portfolio" feature now supports USDC, USDT, and ETH as target currencies in addition to BTC and USD. Coins without a direct pair to the target are automatically routed through USD as an intermediate.

## [v2.156.1] - 2026-04-02

### Changed
- **Performance: Database Indexes** — Added 3 missing indexes that were causing full table scans: `signals` by position ID (used by position detail view), `order_history` by bot + timestamp (used by paginated order history), and `account_value_snapshots` by user + date (used by snapshot aggregation).
- **Performance: Filter Counts** — Position filter dropdowns (market, bot, pair, category) now compute option counts in a single pass over positions instead of re-scanning the list for each unique value. No visible change; just faster on large position sets.
- **Performance: Indicator Extraction** — Candle OHLCV arrays are now built in one loop instead of four separate passes.
- **Performance: Background Polling** — Position and bot data no longer refetch every 5–10 seconds while the browser tab is hidden, reducing unnecessary network traffic.

## [v2.156.0] - 2026-04-02

### Added
- **Report Schedule Retention Policy**: Each report schedule can now set a retention policy — keep only the last N reports, delete reports older than N days, or both. When both limits are set, a report is deleted only if it exceeds both (more permissive). Old reports are cleaned up automatically after each scheduled run. All 6 existing schedules default to keeping the last 4 reports.

## [v2.155.0] - 2026-04-02

### Added
- **Self-Sustaining Recurring Savings**: Recurring savings targets now compute a minimum "hold" seed — the amount that, when kept after each withdrawal, compounds back to cover the next cycle's withdrawal (including tax) without any further contributions. The savings report breakdown now shows `Spend · Tax · Hold → accumulate` so you can see exactly what you're building toward.
- **"Ready" Badge for Savings**: Savings targets that have accumulated enough to make their full withdrawal right now display a "Ready" badge instead of "On Track".

### Fixed
- **Missing Trading Pairs**: Hundreds of USDT and ETH trading pairs were disappearing from the bot edit modal due to a `bypass_cache` parameter that was not forwarded through the adapter layer — causing a fallback to a tiny default list. All pairs are restored.
- **Savings Report Breakdown**: The spend line now correctly breaks out Tax and Hold components alongside the Spend amount.
- **Coin Category Tooltip Clipping**: The coin categorization hover tooltip on deal cards was being clipped by the card frame. It now renders in front of the card.
- **Product List Cache**: Removed a hardcoded `force_refresh=true` that was bypassing the product cache on every page load.
- **Test Isolation**: Fixed `TestGeminiClientWrapperKwargs` tests that failed when run after other tests that had already imported `google.generativeai`.

## [v2.154.7] - 2026-03-31

### Added
- **Full USDT & ETH Market Access**: Unlocked hundreds of USDT and ETH trading pairs in the backend by expanding `_TRADEABLE_QUOTES`.
- **Cache Refresh**: Added `force_refresh` capability to the product listing endpoint to ensure new market pairs appear immediately without waiting for the 1-hour cache expiry.

### Fixed
- **Soft Ceiling Logic Expansion**: Expanded all budgeting and soft ceiling calculations to fully support ETH as a quote currency (including exchange minimums and aggregate portfolio values).

## [v2.154.6] - 2026-03-31

### Added
- **USDT and ETH Pair Selection**: Added "USDT All" and "ETH All" quick-filter buttons to the bot creation/edit modal. These pairs are now correctly grouped and available for all strategies.
- **Improved Pair Filtering**: Updated backend to include USDT and ETH in the list of tradeable quote currencies, enabling hundreds of new trading pairs.

### Fixed
- **Bot Form Summary (Soft Ceiling)**: The summary block at the bottom of the edit modal now correctly bases its capital calculations on the clamped "Soft Ceiling" value instead of the unconstrained "Max Concurrent Deals" when enabled.

## [v2.154.5] - 2026-03-31

### Added
- **Expanded Trading Pairs**: Added official support for USDT and ETH quote currency trading pairs in bot configuration.
- **ETH Rebalancing Budget**: The budget calculator now includes aggregate ETH portfolio value for bots trading ETH pairs.

### Fixed
- **Bot Edit Modal Summary**: The DCA Budget Calculator summary in the bot edit modal now uses the "Soft Ceiling" (clamped max deals) for its calculations when enabled. This ensures the summary matches the actual trading limits and prevents false "Over-Allocation" warnings when the soft ceiling is active.
- **Unified Calculation Logic (ETH/USDT)**: Updated shared calculation utilities to correctly handle exchange minimums and aggregate values for ETH and USDT quote currencies.

## [v2.154.4] - 2026-03-31

### Added
- **Separate USDT Rebalancing**: USDT is now treated as a first-class citizen in the rebalancing system, separate from USDC. Users can now set independent target percentages and minimum balance reserves for both USDC and USDT.

### Fixed
- **Active Trades Column**: The "Active trades" column on the Bots page now correctly shows the Soft Ceiling (SC) preview (e.g., "13/24 (SC: Max 50)") even before the backend has performed its first evaluation cycle. It now uses the same calculation logic as the bot edit modal.
- **Unified Calculation Logic**: Centralized DCA multiplier and budget calculations into a shared utility to ensure consistency between the bot list, edit modal, and strategy configuration sections.

## [v2.154.3] - 2026-04-01

### Fixed
- **Bot Budget Rebalancer rounding (again)**: Slider values now stay on exact 0.5% boundaries throughout — redistribution rounds to the nearest 0.5 instead of 0.01, so dragging one bot to 32.5% no longer causes adjacent bots to drift to 32.49%/15.01%. Saving also normalizes any legacy sub-step values already in the database to the nearest 0.5%.

## [v2.154.2] - 2026-04-01

### Fixed
- **Soft Ceiling display**: SC effective max now shows the correct number on the bot list. The budget calculation was silently ignoring the value of all open positions (returning only the free cash balance) because the raw SQL queries used unqualified table names that PostgreSQL couldn't resolve. Fixed by qualifying all table references with the `trading.` schema.
- **Bot Budget Rebalancer rounding**: Sliders no longer save slightly off values (e.g. 32.53%/32.47% instead of 32.5%/32.5%). The distribution algorithm now corrects floating-point rounding error by assigning any remainder to the last adjusted slot.

## [v2.154.1] - 2026-03-31

### Changed
- **Active Trades column — SC computation**: Soft ceiling effective max is now computed client-side using the same formula as the bot edit modal, so the correct number is always visible immediately — no waiting for a background monitor cycle.

### Fixed
- **Active Trades column — SC warmup**: Removed the broken backend warmup that was returning incorrect values (used free balance instead of full account aggregate). Client-side computation matches what the edit modal shows.

## [v2.154.0] - 2026-03-31

### Changed
- **Active Trades column — SC format**: Soft ceiling now displays inline as `14/22 (SC: Max 50)` — current open / SC-computed cap / configured max — all on one line. Before the first cycle the denominator shows the configured max with `(SC)` as placeholder.

### Fixed
- **Soft ceiling warmup**: The SC-computed effective max is now computed on the first monitor cycle after restart (when the stored value is missing), so the correct number appears without waiting for a natural buy-signal evaluation.

## [v2.153.0] - 2026-03-31

### Changed
- **Active Trades column**: When Soft Ceiling is enabled, the column now shows the SC-computed effective cap as the denominator (e.g. `14/22`) with a `SC: Max 50` sub-label showing the configured hard max. Before the first signal cycle the column shows `SC` as a placeholder.
- **Budget column**: Removed the redundant `N/M deals SC` line — deal slot info is now shown exclusively in the Active Trades column.

## [v2.152.0] - 2026-03-31

### Added
- **Rebalancer slider lock**: Pin individual bot allocations in the Bot Budget Rebalancer so they stay fixed while you slide others. Locked bots show a blue border and lock icon; unlocked bots absorb the redistribution proportionally.

### Fixed
- **Rebalancer auth**: The rebalancer API was using axios without auth headers, causing 401 errors. Switched to `authFetch`.
- **Rebalancer number inputs**: Backspace now works correctly in the Max Total Allocation and Overweight Tolerance fields — values are parsed and clamped only when you leave the field.

## [v2.151.0] - 2026-03-31

### Added
- **Bot Budget Rebalancer**: New panel on the Bots page that lets you distribute your total budget allocation across bots in each currency group (USDC, BTC, etc.) using sliders. Set each bot's target allocation percentage, configure a max total cap (up to 150%), and save — the rebalancer writes the budget percentage directly onto each participating bot.
- **Overweight gating**: Bots whose deployed capital exceeds their target allocation (plus a configurable tolerance) are automatically soft-blocked from opening new base orders until they come back within range. Overweight bots display a badge in the bot list.

## [v2.150.4] - 2026-03-31

### Fixed
- **Account invitation toast**: The real-time notification for incoming account invitations now includes a "Review" button that takes the user directly to the invitation acceptance page.

## [v2.150.3] - 2026-03-31

### Fixed
- **QFL Indicator — Base TF selector in basic condition builder**: The "Base Timeframe" dropdown for multi-timeframe QFL setup was only available in the advanced condition builder. It is now also present in the standard condition builder, matching the advanced builder's feature set.
- **QFL Indicator — Silent fallback on missing base candles**: When the configured Base Timeframe candles are not yet available, the system now logs a warning rather than silently falling back, making misconfigured setups easier to diagnose.
- **QFL Indicator — Lint and code quality**: Removed trailing whitespace and fixed a line length violation in the QFL implementation introduced in v2.150.2.
- **Dead configuration removed**: Removed the `vwap_bounce_timeframe` strategy config parameter, which was registered but had no effect — VWAP bounce timeframe is correctly controlled by the per-condition timeframe selector.
- **ConditionBuilder type safety**: Added missing VWAP, VWAP Bounce, and QFL entries to the indicator metadata map in `ConditionBuilder.tsx`, resolving a TypeScript type error.

### Added
- **QFL multi-timeframe tests**: Added 5 new tests covering the `base_candles` code path, the invalid-setup rejection (base TF < crack TF), and fallback behavior.

## [v2.150.2] - 2026-03-31

### Added
- **Multi-Timeframe QFL Support**: The QFL (Quick Fingers Luke) indicator now supports separate timeframes for **Base Identification** and **Crack Detection**. This allows "pro" setups like finding strong support on 1h/4h candles while triggering entries on 5m/15m candles for faster execution.
- **QFL Validation**: Added backend enforcement to ensure the Base timeframe is greater than or equal to the Crack timeframe.

## [v2.150.1] - 2026-03-31

### Fixed
- **Bot Form → Indicator Selection**: Fixed a bug where newly added VWAP, VWAP Bounce, and QFL indicators were not selectable in the indicator-based strategy condition builder. Added support for these indicators and their specific parameters (lookback, bounce %, crack %) to the advanced condition builder.
- **Bot Form → UI Consistency**: Synced `Volume RSI` and `Gap Fill %` indicators across all condition builder components to ensure consistent availability.

## [v2.150.0] - 2026-03-31

### Added
- **VWAP indicator** in the bot condition builder. Select "VWAP" as a condition type and use operators like "Above", "Below", "Crossing Above", or "Crossing Below" — works exactly like EMA/SMA cross conditions.
- **VWAP Bounce Up** pattern indicator: fires when the penultimate closed candle's wick touched or crossed below VWAP, and the most recent closed candle closed back above it (bullish retest confirmation).
- **VWAP Bounce Down** pattern indicator: fires when the penultimate closed candle's wick touched or crossed above VWAP, and the most recent closed candle closed back below it (bearish retest confirmation).
- **QFL Crack (Quick Fingers Luke)** indicator: scans historical candles to identify validated support bases (pivot lows followed by a significant bounce), then signals when price cracks below a base. Configurable lookback candles, minimum bounce %, and crack % — displayed live in the condition builder.

### Fixed
- **Portfolio Management → Current Allocation**: reserved amount now correctly reflects the actual balance available to reserve. Previously, setting a $100 reserve while only having $50 would show "$100 reserved" immediately — now it shows the actual $50 in effect. The chart updates immediately after saving instead of requiring a manual refresh.

## [v2.149.9] - 2026-03-31

### Changed
- TV Chart controls overhaul: replaced TradingView's built-in top toolbar with our own persistent header bar. Interval (1m–1M), chart type (Candles, Heikin-Ashi, Bars, Line, Area, Baseline, HLC Area, Renko, Line Break, Kagi, P&F), and indicators (18 built-in studies across Trend/Momentum/Volume categories) are all saved to localStorage and restored on every open. TradingView's side toolbar (drawing tools) is preserved.

## [v2.149.8] - 2026-03-31

### Added
- TV Chart (click a pair in Deals) now has interval buttons (1m → 1W) and a Heikin-Ashi toggle in the header. Both settings persist across all pairs via localStorage — whatever you chose last is restored when you reopen any chart.

## [v2.149.7] - 2026-03-31

### Fixed
- Budget column now shows deal slot usage (`current/max deals`) alongside `% in use`, turning amber when all slots are full. Bots with Soft Ceiling enabled show a purple **SC** badge.
- `update.py --changelog` no longer shows duplicate entries when a merge commit and feature commit share the same message.

## [v2.149.6] - 2026-03-31

### Added
- Sample Bot cards now show an **Edit** button for superusers — opens the form in fully editable mode without the "(Copy)" name suffix, making it easy to tweak and test configs.
- Superusers can now update and delete default/system bot templates via the API.

### Fixed
- Chart settings (timeframe, chart type, Heikin-Ashi) are now remembered across opens — no more resetting to defaults every time you open a pair chart.

## [v2.149.5] - 2026-03-31

### Fixed
- Win rate no longer counts manually force-closed deals — only bot-driven closes (take profit, stop loss, trailing stops) factor into win rate. Manual closes are now tagged with `exit_reason = "manual"` and excluded from the denominator and numerator across all win rate calculations (bots list, bot detail, positions stats, dashboard).

## [v2.149.4] - 2026-03-31

### Fixed
- **Deal chart Safety Order lines now respect the configured DCA target reference** — the SO trigger price lines now honor the bot's "DCA Target Reference" setting (Base Order, Average Price, or Last Buy Price), matching exactly how the engine decides when to place the next safety order. For "Base Order" bots all remaining SO levels are drawn since they're fixed at open time; for "Average Price" and "Last Buy" bots only the immediately-next SO is shown (since the reference shifts after each fill). This option is already available in the bot edit form under Safety Orders.

## [v2.149.3] - 2026-03-31

### Fixed
- **Deal chart Stop Loss line no longer shows for deals without stop loss configured** — the SL line was hardcoded to always appear at −2% from average buy price. It now only appears when stop loss is actually enabled in the bot's strategy, and at the correct percentage.
- **Deal chart Safety Order lines now use the correct base price and skip triggered SOs** — SO levels were calculated from the average buy price (which shifts as SOs fill), causing them to appear at wrong levels or off-chart entirely. They now use the initial base order price as the anchor (matching how the engine triggers them) and skip any SOs that have already been executed.

## [v2.149.2] - 2026-03-30

### Fixed
- **Admins and account owners now see paper trading / demo accounts in the Accounts dropdown** — the account switcher previously hid all paper trading accounts from the dropdown regardless of who was looking. Superusers now see demo accounts they manage (via membership) in the "Shared With You" section. Account owners see their own paper trading accounts in a dedicated "Paper Trading" section. The switcher also no longer disappears when an admin or owner has a paper trading account selected.

## [v2.149.1] - 2026-03-30

### Fixed
- **Market Sentiment carousel removed from News page** — it was mistakenly left on the News page after being moved to Dashboard. It now lives exclusively on the Dashboard.

## [v2.149.0] - 2026-03-30

### Added
- **Market Sentiment carousel moved to Dashboard** — the full sentiment carousel (Fear & Greed, BTC Dominance, Altseason index, etc.) now appears at the top of the Dashboard page. It has been removed from the News page.

### Changed
- **Projection basis is now remembered across pages and reloads** — the time-range selector on the Portfolio Totals section (Dashboard) and the PnL chart (Bots page) now share and persist the same preference in localStorage. Navigating between pages no longer resets it to "All-time"; the chart also initializes from the stored value instead of always defaulting to "All-time".
- **Bots table Projected PnL cal/active toggle is now remembered** — the "cal" / "active" rate toggle on each bot's projected PnL column persists across page reloads and navigation. All bots share the same preference.

### Fixed
- **Settings → Paper Trading "Virtual Balances" is now collapsible** — the balance grid can be collapsed to save screen space. The expanded/collapsed state is remembered across reloads and navigation.

## [v2.148.2] - 2026-03-30

### Fixed
- **Max Simultaneous Capital now respects reserves and rebalancer target allocations** — the DCA budget summary in the bot edit form previously computed capital against the raw total portfolio value, ignoring any configured reserve amounts and rebalancer currency targets. It now uses the deployable value (total minus all reserves) sliced by the target allocation percentage for the bot's quote currency. If the rebalance target hasn't been reached yet, it caps at the current allocation so the display never overstates available capital; if the portfolio is overweight, it caps at the target so smaller deals help rebalance it back down.

### Added
- Unit tests for `computeEffectiveAggregateValues` covering rebalancer enabled/disabled, reserves, at-target, not-yet-reached, and overweight scenarios (15 frontend tests).
- Unit tests for `ensure_product_precision` covering happy path, fetch error handling, missing base_increment, and integer increments (5 backend tests).

## [v2.148.1] - 2026-03-30

### Fixed
- **JUPITER sell orders no longer fail with INVALID_SIZE_PRECISION** — JUPITER-USD/USDC requires at most 1 decimal place (`base_increment=0.1`), but the precision cache didn't have an entry for it and defaulted to 8. Added JUPITER-USD, JUPITER-USDC, RAY-USD, RAY-USDC, BOBBOB-USD, and BIRB-USD to the precision table.
- **New coins auto-populate precision on first sell** — the sell executor now calls `ensure_product_precision()` before rounding any order size. If a product is missing from the local precision cache, it fetches the correct `base_increment` from the Coinbase public API, uses it immediately, and writes it back to disk so future restarts don't need to re-fetch.

## [v2.148.0] - 2026-03-30

### Added
- **Superuser (admin) has manager access to all demo accounts** — the platform admin account now has manager-level access to the Observer/demo paper-trading accounts, allowing bots, goals, expense items, and report schedules to be configured on those accounts without requiring a separate login.

### Changed
- **Account sharing role renamed from "Observer" to "Shadow"** — to avoid confusion with the "Observers" RBAC group used for demo users, the read-only account-sharing role is now called "Shadow". Existing shadow members and pending invitations have been updated automatically. The banner now reads "Shadow Mode" when viewing a shared account with read-only access.

## [v2.147.3] - 2026-03-30

### Fixed
- **Reserved balances now show in their currency's color in all rebalancer charts** — the current and target bars and the pie chart now include a per-currency dashed segment for any reserved balance (e.g., a USD minimum balance reserve shows as a dashed green segment alongside the solid green deployable USD). Previously v2.147.2 made the reserve disappear entirely from the charts. The dashed border visually distinguishes reserved from deployable for the same currency. The pie chart legend also shows the reserve as a faded slice of the same color.

## [v2.147.2] - 2026-03-30

### Changed
- **Rebalancer sliders now show effective portfolio percentage** — when minimum balance reserves are configured, each slider's label shows the real portfolio impact (e.g., "47.5%") alongside the stored target ratio (50%) in grey, so you can see exactly what percentage of your total portfolio will be in each currency after reserves are accounted for. Previously, the label only showed the stored ratio, which could never actually be reached when a reserve was in place.
- **Allocation bar reflects the reserve** — the colored target allocation bar now scales the currency segments to the deployable portion of your portfolio, with a grey segment representing the reserved balance at the right end. This makes it visually clear that the currency targets fill only the deployable fraction, not the full bar.
- **Current allocation in rebalancer status uses deployable pool** — the current allocation percentages shown in the rebalancer status view (pie chart and progress bars) now compare against the deployable pool rather than the full portfolio, so current and target percentages are in the same frame and can actually converge.

## [v2.147.1] - 2026-03-30

### Fixed
- **Rebalancer badge no longer disappears between rebalancer check cycles** — the gate's in-memory state was being cleared every time the per-bot cycle ran and the allocation cache had expired (90 s TTL vs. 15–240 min rebalancer intervals). The badge would flash off on the next bot tick even though the portfolio was still overweight. Fixed by: (1) extending the cache TTL to 6 hours, and (2) only clearing the gated state when fresh allocation data from the rebalancer explicitly confirms the currency is back within target — stale or missing cache no longer resets the gate.

## [v2.147.0] - 2026-03-30

### Added
- **Rebalancer gate for bot base orders** — when an account's rebalancer is active and a bot's quote currency is overweight (above target + drift threshold), the bot is restricted to managing existing positions only (DCA safety orders and take-profits still run). New base orders are blocked until the currency rebalances back to within the target range. Grid bots are exempt since their full range is planned at creation time.
- **"⏸ Rebalancer" badge on bot cards** — bots currently gated by the rebalancer show a small orange badge next to their name so you can see at a glance which bots are waiting for rebalancing to complete.
- **Scanner log entries for rebalancer gate events** — each time a bot is gated, a scanner log entry is written showing which quote currency is overweight and that new base orders are being held back.
- **Deployable pool context on rebalancer sliders** — when minimum balance reserves are configured, a note appears under the target allocation sliders explaining that percentages apply to the deployable balance (total portfolio minus reserves), with the exact dollar amounts shown.

### Fixed
- **Rebalancer drift detection now ignores reserve balances** — previously, a reserve held in a currency with a 0% target (e.g., a $50 USD buffer when USD target is 0%) could trigger a false-positive drift and cause unnecessary rebalance trades. Drift is now measured against the deployable portfolio (after subtracting reserves), matching how the rebalancer actually executes trades.

## [v2.146.2] - 2026-03-30

### Changed
- **Savings target line items now show your actual spend target alongside the accumulation total** — when tax withholding or principal preservation (recurring targets) inflate the amount you need to accumulate, line items in the expense editor and the emailed report now display "Spend: $X → accumulate: $Y" so you can always see exactly what you planned to spend vs. what needs to be in the account.

## [v2.146.1] - 2026-03-30

### Fixed
- **Days Active no longer resets to 0 after stopping and restarting a bot** — bots that were running when the tracking columns were first added had no recorded start time, so when stopped, zero elapsed time was accumulated and the counter reset to 0 on the next start/stop cycle. A one-time migration backfills the start time for all currently-active bots so the counter continues correctly from here.

## [v2.146.0] - 2026-03-30

### Fixed
- **Market filter on Positions page now shows your actual markets** — the filter dropdown was hardcoded to only show "USD" and "BTC" options. It now derives options dynamically from your open positions, so USDC (and any other quote currency) appears automatically. The same fix applies to Trade History.
- **Market filter options no longer show as disabled** — USD and BTC were showing as greyed-out and unclickable when you only had USDC positions, because they had a count of zero. Now only markets that actually have positions appear.
- **Missing positions on Positions page** — if you had open positions spread across many accounts, only the 100 most recently-opened were being fetched (across all accounts combined), which could silently drop older positions from the view. The page now fetches positions for the selected account specifically, so all your positions for that account are always shown.

## [v2.145.3] - 2026-03-29

### Fixed
- **Soft ceiling preview now uses real exchange minimums** — the bot editor's "Current effective ceiling" display was using a hardcoded fallback (0.0001 BTC / $1 USD) instead of the actual exchange minimum order size for your selected pairs. It now fetches the real worst-case minimum from the exchange so the soft ceiling preview reflects accurate numbers.
- **Auto-correct no longer re-runs on every form keystroke** — the automatic correction that clamps `Max Concurrent Deals` to the effective ceiling was subscribing to all form data changes, causing it to re-evaluate on every field edit. It now only runs when the effective ceiling itself changes.
- **Auto-correct also fixes `Max Simultaneous Deals (Same Pair)` if needed** — when the auto-correct reduces `Max Concurrent Deals`, it now also reduces `Max Simultaneous Deals (Same Pair)` if that value would exceed the new limit.

## [v2.145.2] - 2026-03-29

### Changed
- **Renamed `calculate_aggregate_quote_value` → `calculate_market_budget`** across the entire codebase (17 source files, 12 test files). The old name implied a portfolio-wide aggregate, but the function computes the bot budget for one specific quote-currency market (free balance + capital deployed in open positions for that market's pairs). The new name makes the distinction clear and prevents misuse like the v2.141.3 rebalancer regression.
- **Fixed pre-existing test mocks** in `test_account_balance_api.py` — tests were patching `sqlite3.connect` but the implementation uses SQLAlchemy's `get_sync_engine()`. Updated all 9 affected tests; the two "with-positions" tests now actually verify position values are included.

## [v2.145.1] - 2026-03-29

### Fixed
- **Rebalancer direction bug** — fixed a critical regression where the portfolio rebalancer was computing allocations using the wrong data source, causing it to see BTC as severely underweight (~17%) when it was actually overweight (~58%). The root cause was using the Coinbase accounts-API available balance (~$59) instead of the portfolio-breakdown view (~$411), which includes all assets. The rebalancer now builds its allocation view the same way the UI does: free balances plus capital locked in open bot positions. This also fixes the reserve math so that 50%/50% targets correctly apply to the investable balance (portfolio minus reserves), not the full portfolio total.

## [v2.145.0] - 2026-03-27

### Added
- **Deal Count Soft Ceiling** — introduced a new "Soft Ceiling" feature that dynamically limits concurrent deals based on your current budget and the minimum order size requirements of your selected coins. 
    - This allows a bot to be configured with a large list of coins but only open as many positions as it can actually afford to fully fund (including all safety orders).
    - As your portfolio balance grows from earnings or deposits, the soft ceiling automatically "unlocks" more concurrent deals until it reaches your specified maximum.
    - Provides real-time feedback in the Bot Editor showing the current effective ceiling based on your settings.

## [v2.144.9] - 2026-03-27

### Added
- **Over-allocation Warning** — added a prominent visual warning in the Bot Editor when the budget percentage exceeds 100%. This ensures users are aware of the intentional over-allocation of capital while still allowing it up to the 150% limit.

## [v2.144.8] - 2026-03-27

### Added
- **Unit tests for Max Deals Clamping** — added automated test cases to verify the intelligent clamping logic for "Max Concurrent Deals", ensuring it correctly calculates and enforces limits based on selected pairs, categories, and simultaneous deal settings.

## [v2.144.7] - 2026-03-27

### Added
- **Intelligent Max Deals Clamping** — the Bot Editor now automatically corrects "Max Concurrent Deals" to a sensible maximum based on the specific coins and categories selected for the bot. The limit is calculated as: `(Coins in Allowed Categories) * (Max Simultaneous Deals per Pair)`. This prevents "insane" values that would otherwise cause validation timeouts.

## [v2.144.6] - 2026-03-27

### Fixed
- **Bot Editor crash** — fixed "Minified React error #310" (Rendered more hooks than during the previous render) by moving hook calls above early return statements in the Bot Form Modal.

## [v2.144.5] - 2026-03-27

### Fixed
- **Exhaustive wiring check** — performed a full TypeScript compilation check across the entire frontend to ensure all new features (dynamic filters, enhanced toasts, and timezone detection) are correctly imported and wired.

## [v2.144.4] - 2026-03-27

### Fixed
- **Bots Page crash** — resolved a persistent `ReferenceError` in the bot editor by cleaning up unused imports and verifying the entire frontend with the TypeScript compiler.

## [v2.144.3] - 2026-03-27

### Fixed
- **Bots Page crash** — fixed a `ReferenceError: useMemo is not defined` in the bot editor strategy configuration section caused by a missing import from React.

## [v2.144.2] - 2026-03-27

### Fixed
- **Bots Page crash** — fixed a `ReferenceError: useMemo is not defined` in the bot editor modal caused by a missing import from React.

## [v2.144.1] - 2026-03-27

### Fixed
- **Bot Editor market detection** — further improved the "Active Market" detection logic to use a frequency map of all selected pairs. This prevents USDC-based bots from occasionally defaulting back to USD (causing "mixed coins" errors) when being edited.

## [v2.144.0] - 2026-03-27

### Added
- **Dynamic Max Deals calculation** — the Max Concurrent Deals limit in the bot editor is now calculated dynamically based on the number of selected trading pairs and the allowed simultaneous deals per pair (up to a system maximum of 1000).
- **Over-allocation support** — bots can now be configured with up to 150% budget allocation, allowing for intentional over-allocation of portfolio capital.

### Fixed
- **Market selection accuracy** — improved the logic for detecting the active market (USD vs USDC) in the bot editor. The modal now correctly identifies the primary market based on all selected pairs, preventing accidental resets to USD when USDC was intended.
- **Safety Order limits** — increased the maximum number of allowed DCA safety orders from 20 to 100.

## [v2.143.1] - 2026-03-27

### Fixed
- **Positions Page crash** — fixed a `ReferenceError` where dynamic filters were being used before being properly destructured from their hook.

## [v2.143.0] - 2026-03-27

### Added
- **Bot names in trade toasts** — WebSocket fill notifications (Buy, DCA, Close) now display the name of the bot that executed the trade, making it easier to track multi-bot activity.
- **Dynamic filter counts on Positions & History** — filter dropdowns (Market, Bot, Pair, Category) now show the number of matching items in parentheses. Counts update dynamically based on other active selections.
- **Improved filter sorting** — filter items are now sorted alphabetically. Trading pairs are sorted by quote currency (USD, then BTC) and then by base currency.
- **Automatic timezone detection** — the app now detects your browser's timezone and translates all date/time entries (especially on the History page) to your local time automatically.

### Changed
- **Linger duration for trade toasts** — trade-related notification toasts now stay on screen for 16 seconds (2x longer than before) to give you more time to review the details.

## [v2.142.0] - 2026-03-25## [v2.141.2] - 2026-03-25

### Fixed
- **Portfolio rebalancer now correctly executes USD↔USDC trades** — the Coinbase convert endpoint was returning 400 errors for fiat-to-stablecoin conversions, silently blocking all USD→USDC rebalancing every hour. The rebalancer now routes USD↔USDC via BTC as an intermediary (USD→BTC→USDC and USDC→BTC→USD), which uses proven market-order paths available on all account types.

## [v2.141.1] - 2026-03-25

### Fixed
- **Paper trading allocation now sums to 100%** — the previous fix double-counted deployed capital: open positions were added to the BTC/USD bucket AND the same coins appeared in the altcoin total used as the denominator. The allocation now folds each free altcoin into its quote-currency bucket (BTC for BTC-pair trades, USD for USD-pair trades) without using open position values separately, so percentages always sum to 100%.
- **Dust sweep settings no longer times out** — loading the Settings page for accounts with many altcoin balances could exceed the 45-second browser timeout because the endpoint was making one sequential Coinbase price API call per altcoin. Now caps at 40 price lookups (sorted by balance descending) to keep the response fast.
- **Coin icon 429 errors on pages with many positions** — nginx was rate-limiting `/api/coin-icons/` requests under the general `/api/` zone (30 req/s burst=50). A dedicated location block now exempts coin icons from rate limiting entirely, since they are served from disk cache and do not touch the database.

## [v2.141.0] - 2026-03-25

### Added
- **Positions — filter by coin category** — the Positions page now has a "Coin Category" filter dropdown (APPROVED, MEME, BORDERLINE, etc.). Categories are derived dynamically from the blacklist database — only categories actually present in your positions appear. No hard-coded lists.
- **Positions — group by** — positions can be grouped by Category, Market, Bot, or Pair. Group headers appear inline in the list. Grouping persists across page navigation (saved to localStorage).
- **Positions — pagination** — positions now default to 10 per page with a toggle for 100 per page. Previous/next navigation and a "X–Y of N" counter are shown at the bottom.
- **Reports PDF — savings targets section** — generated PDF reports now include a "Savings Targets" section for each expense goal, showing each target's name, goal amount with deadline, and funding status (reserved ✓, % funded, or blocked). Previously only regular expense items appeared in PDFs.

### Fixed
- **Portfolio allocation includes open position values** — live CEX accounts now correctly show allocated capital in the rebalancing chart. Previously, only free (uninvested) balances were counted, making e.g. a BTC bot with all capital in positions show 0% BTC allocation. The fix mirrors how paper trading accounts already calculated this.
- **Expense goals endpoint 500 error** — fixed a `ResponseValidationError` where FastAPI rejected the `/api/reports/goals/{id}/expenses` response because the return type annotation was `List[dict]` but the function returns an envelope `{items, coverage_summary}`. Guarded with regression tests.

## [v2.140.0] - 2026-03-25

### Added
- **"# today" in Bots Trade Stats column** — each bot now shows how many positions it closed today (UTC) in parentheses next to the all-time closed count. Only shown when at least one trade was closed today.

### Fixed
- **Coin icon 429 errors eliminated** — coin icons are served from a local disk cache and no longer pass through the public IP rate limiter. Pages with many positions (or many different coins) were triggering the 120 req/min limit, causing icons to fail to load with "429 Too Many Requests". Icons now load unconditionally.

## [v2.139.5] - 2026-03-25

### Added
- **Deposit coaching for savings goals** — "Manage Expenses & Savings" now shows a deposit coaching bar when a savings target in the middle of your priority list is underfunded. It tells you exactly how much to deposit to fund the savings goal, and how much more to also cover the next blocked expense below it. Previously, coaching was only shown for income-shortage situations; savings capital gaps were silently ignored.

### Fixed
- **Deposit coaching no longer breaks when a savings goal sits between expenses** — expenses blocked by an underfunded savings target now correctly show coaching, instead of coaching disappearing entirely.

## [v2.139.4] - 2026-03-25

### Fixed
- **Expense goal metrics now scoped to the goal's linked account** — account balance and growth rate calculations for savings targets and expense coverage now use only the account that the goal is tied to (shown in the account selector). Previously, paper trading accounts and any other accounts were included, which inflated the available balance and diluted the growth rate. A paper trading account with a large simulated balance would make every savings target appear funded (false ✓) while also suppressing the displayed growth rate. Now each goal uses only its own account's real balance and real trading history.

## [v2.139.3] - 2026-03-25

### Fixed
- **Expense goal target now computed dynamically from items** — the "$X/monthly" total shown on each Expenses goal card is now always recalculated live from the current active items instead of reading a potentially stale cached value. Goals that were stuck showing "$1/mo" will now display the correct sum.
- **500 error on Manage Items fixed** — a math overflow crash (`OverflowError: math range error`) could occur when the account snapshot query returned an inflated value, causing the savings target capital-required calculation to receive an astronomically large growth rate. The snapshot query now correctly sums the latest per-account values (one row per account, not multiple snapshots), and an explicit overflow guard returns 0 for any rate that would exceed float range.

## [v2.139.2] - 2026-03-25

### Added
- **Projected Monthly & Annual Return in Key Metrics** — the HTML, PDF, and email report Key Metrics section now shows the projected monthly return (%) and compound-annualized return (%) derived from your 30-day trading history. This is the same growth rate used to project savings target funding, tithe amounts, and income coverage.

### Fixed
- **Savings targets no longer show partial funding when higher-priority expenses are uncovered** — a savings goal will now be marked "Blocked" (indigo badge) when any expense ranked above it in your priority list is uncovered or only partially covered. The system correctly recognises that uncovered expenses have first claim on all resources, so the savings target should not reserve capital until those obligations can be met.
- **Growth rate for savings targets was stuck at a stale value** — the Goals page was computing the account return rate using a sum of recent daily snapshots instead of the latest single snapshot. This inflated the denominator and produced an artificially low rate (e.g. 6.9% when the true compound rate was much higher). Now the most recent snapshot is used, matching the Dashboard Portfolio Totals calculation.

## [v2.139.1] - 2026-03-25

### Fixed
- **Expenses goal tabs no longer bleed between goals** — when you have two or more Expenses goals, clicking the Coverage/Upcoming/Projections tabs in one goal was activating the wrong tab in the other. Each goal now gets its own unique CSS IDs so their tab controls are fully independent.
- **Savings targets shown in priority order within the coverage table** — savings goals now appear interleaved with expense rows at their correct position in the sort order. Each savings row shows what percentage of the capital reservation is currently funded (e.g. "63% funded ($619 / $980)") so you can see at a glance where the funding pipeline stands.
- **Tithes and percent-of-income items no longer show $0** — items calculated as a percentage of projected income were displaying $0 in the Manage Expenses panel because the normalized amount was being re-computed outside the waterfall. Now the waterfall-computed amount (which has access to projected income) is used consistently.
- **Account Value Over Time chart timeframe buttons stay enabled** — selecting a short time range (e.g. 7D) was graying out longer ranges like 30D and 3M even when the account has 90+ days of data. The chart now remembers the widest data span it has ever loaded for the current account, so timeframe buttons stay enabled correctly.
- **Paper trading allocation now includes open positions** — the rebalance status panel was counting only free (uninvested) balances, making allocations look like they didn't add up to 100%. Open long positions are now valued at current market prices and added to their quote-currency bucket.

## [v2.139.0] - 2026-03-25

### Changed
- **Savings targets are now capital reservations, not monthly contributions** — the system now shows how much of your account balance needs to be set aside today ("capital required") so compound growth reaches your goal by the target date. If your current balance already covers the required reservation, it shows "Reserved: $X ✓ — funded by growth" with zero income claim. Only when the balance is insufficient does it calculate a monthly income contribution for the shortfall.
- **Sort order determines savings priority** — placing a savings target above expenses in your list means it has first claim on your account balance. The income available for expenses below it is reduced by the income that the reserved capital would have generated. Move a target lower and it gets whatever balance remains after higher-priority items.
- **Growth rate uses compound annualization** — the savings growth rate is now calculated as `(1 + daily_rate)^365 − 1`, matching the "Compounded" row on the Dashboard Portfolio Totals, rather than the simpler linear annualization used previously.
- **Recurring + tax gross-up** — recurring savings targets now correctly gross up the withdrawal for taxes and preserve the rollover principal so the next cycle can restart. For example, if you need $30k after taxes every 2 years and want to keep $500 in the account to restart, the system targets `($30k / (1 − tax%)) + $500` as the FV.
- **"Currently Saved" field renamed** to "Recurring rollover reserve" with a note clarifying its purpose: it sets the principal to preserve after withdrawal for recurring goals. Actual reservation is determined dynamically by position in the list.

### Added
- **Savings targets in HTML reports** — the Coverage tab now includes a Savings Targets section below the expense table with per-target reservation status, growth rate (with "auto" badge when using live account return), and on-track/behind badges. Summary stats gain a Total Claims row and a Surplus/Shortfall line when savings targets are present.
- **"Blocked" status for expenses** — if an underfunded savings target sits above an expense in your list, that expense is now marked "Blocked" (indigo badge) in both the editor and the HTML report, making the priority chain visible.

## [v2.138.1] - 2026-03-24

### Changed
- **Savings target growth rate is now driven by your account's live projected return** — since savings sit in the trading account and earn through trading, the required monthly contribution is automatically calculated using your account's annualized daily return rate (the same figure used to project income in your expenses goal). No manual entry needed.
- **Growth rate override still available** — if you want to model a specific rate (e.g. a HYSA at 4.5% or a fixed-income assumption), you can enter it in the optional "Annual Growth Rate" field on the savings target. Leave it blank to use the live account projection.

### Fixed
- **Goals 500 error after v2.138.0 deploy** — migration 071 added the savings target columns to the model but failed to execute against PostgreSQL because the migration file had no `if __name__ == '__main__'` entrypoint. Columns are now applied and the goals endpoint is restored.

## [v2.138.0] - 2026-03-24

### Added
- **Savings targets in expense goals** — you can now add "save up for" items alongside regular expenses in any expenses goal. Create a savings target with a goal amount (e.g. $5,000 for a cruise), a target date, how much you've already saved, and an assumed annual growth rate. The system uses the PMT formula to calculate the required monthly contribution and shows it in the same coverage waterfall as your expenses — so you can see at a glance whether your income covers both your bills and your savings goals.
- **Savings target progress tracking** — each target shows a progress bar, percentage saved, months remaining, and an on-track indicator. Recurring targets (e.g. vacation fund that replenishes every 24 months) are supported.
- **Expense editor redesigned as unified items editor** — the "Manage Expenses" panel now has an Expense / Savings Target toggle at the top when adding a new item. Savings targets display with a green piggy-bank badge and show "Goal: $X by [date] · Y% saved" instead of amount/frequency.
- **Goal cards show item type counts** — the expenses goal card now shows separate counts for expenses and savings targets (e.g. "3 expenses, 2 savings targets").

## [v2.137.0] - 2026-03-24

### Added
- **Observer mode banner shows account owner's name** — the purple observer banner now reads "Viewing [Owner]'s account '[Account Name]' (Read-Only)" so it's always clear whose account you're viewing.
- **7 new TTS voices** — added Davis, Nancy, and Tony (high-quality US Neural voices), plus four Multilingual Neural variants (ava-multi, emma-multi, brian-multi, andrew-multi) which use Microsoft's higher-fidelity model tier.

### Fixed
- **Portfolio auto-refreshes without manual intervention** — the portfolio now fetches live exchange data on every 60-second poll instead of serving backend-cached results. Manual "Refresh" button is no longer needed to see current balances.
- **Portfolio refreshes immediately after completed trades** — any buy or sell order fill (from bots or manual trades) triggers an instant portfolio refresh via WebSocket notification.

## [v2.136.8] - 2026-03-24

### Added
- **Manager role is now fully functional** — account managers can start/stop/force-run bots, create and delete bots, edit bot configuration, cancel and force-close positions, and update position settings on accounts they manage. Previously the manager role had the same read-only access as observer.
- Manager access applies to bot cloning, copy-to-account, cancel-all-positions, and sell-all-positions as well.

### Fixed
- **Security: invite rate limit** — account owners are now capped at 10 invitations per account per hour to prevent invite spam.
- **Security: rebalance and dust-sweep pages cache live API calls** — member requests no longer directly trigger repeated Coinbase API calls using the account owner's credentials. Responses are cached per account (30s for rebalance status, 60s for dust sweep).
- Account bots list (`/api/accounts/{id}/bots`) now correctly returns bots for observers and managers, not just the account owner.

## [v2.136.7] - 2026-03-24

### Fixed
- **Observer: Coin Categories shows account owner's overrides** — when viewing a shared account, the Coin Categories page now displays the account owner's personal category overrides instead of the observer's own. The override column is read-only in this context.

## [v2.136.6] - 2026-03-24

### Fixed
- **Observer: Portfolio Management settings blank in Settings** — auto-buy, rebalance, minimum balance reserves, and dust sweep settings for shared accounts were returning 404 for observers. All four read endpoints now allow access via account membership.
- **Observer: rebalance/auto-buy/dust controls not disabled** — write controls in Portfolio Management (mode selector, sliders, save buttons, dust sweep) are now disabled per-account when the account is observed.
- **Observer: "Observer — Read-Only" badge in Portfolio Management** — each shared account section in Settings now shows the role badge next to the account name.

## [v2.136.5] - 2026-03-24

### Fixed
- **Observer: bot AI logs 404** — observers can now view bot decision logs and scanner logs for shared accounts (was returning 404 because the endpoint enforced ownership instead of account membership).
- **Observer: account balances 503** — the balances endpoint was fetching exchange credentials using the observer's user ID (who has no credentials) instead of the account owner's. Now correctly uses the resolved account owner.

## [v2.136.4] - 2026-03-24

### Added
- **Observer mode banner** — when viewing a shared account as an observer, a persistent violet banner displays at the top of every page indicating the account name and read-only status.

### Fixed
- **Observer: sell buttons visible in Portfolio** — sell-to-USD and sell-to-BTC buttons are now hidden for observers on shared accounts.
- **Observer: write actions accessible in Positions** — add funds, edit notes, edit settings, and resize all budgets are now disabled for observers.
- **Observer: account sharing panel shown to observers** — the sharing/invite panel in Account Settings is now hidden for observers (it's an owner/manager feature only).
- **Observer: bot modal missing read-only indicator** — the bot detail modal now shows a "Read-Only — observer access" label when opened by an observer.
- **Charts: account name and observer badge** — the Charts page now shows the selected account name and an "(Observer)" label under the heading when in observer mode.

## [v2.136.3] - 2026-03-24

### Fixed
- **Observer: expense items and report details returning 404** — viewing an expense goal's items (`/reports/goals/{id}/expenses`) and opening a specific report from history (`/reports/{id}`) both returned 404 for observers on shared accounts. Both endpoints now check membership in addition to ownership when authorizing access.

## [v2.136.2] - 2026-03-24

### Fixed
- **Observer access to shared account data** — observers and managers could accept an invitation but then see blank pages everywhere (bots, positions, portfolio, dashboard, reports). All account-scoped read endpoints now correctly resolve membership: balance, portfolio, bot list, bot details & stats, positions, account value history, dashboard, and report goals/schedules/history all return the account owner's data for members with active memberships.
- **Account value chart blank for observers** — the history and activity endpoints were querying snapshots by the current user's ID rather than the account owner's ID. Fixed via owner-ID resolution when an `account_id` is supplied.
- **Report Goals/Schedules/History blank for observers** — same root cause as above; all three list endpoints now resolve the account owner's user ID when filtering by a specific account.
- **Bot modal shows Edit for observers** — observers on shared accounts now see "View Bot" (read-only modal) instead of "Edit Bot". The bot list item shows an eye icon instead of a pencil for observer accounts.
- **Reports page shows edit/delete controls to observers** — pencil icons on Goals and Schedules, and trash icons on Report History, are now hidden for observers on shared accounts.

## [v2.136.1] - 2026-03-24

### Security
- **Email MFA on by default** — all new accounts now have email MFA enabled automatically. Existing verified accounts were backfilled. MFA activates at login once email address is verified; the signup verification email doubles as the first MFA step. Users can still add an authenticator app; only one method needs to pass.
- **Disposable email jail** — IPs that attempt to sign up with throwaway email addresses twice within 24 hours are rate-limited for the remainder of that window. First attempt is still allowed through; the second is blocked with a neutral error message.

### Fixed
- USDC-based bots could open deals against DAI and other stablecoins because the stable-pair check only matched an explicit list. Now any pair where both sides are known stablecoins (e.g. `DAI-USDC`, `USDT-USDC`) is blocked regardless of whether it appears in the list.

## [v2.136.0] - 2026-03-23

### Added
- **Account sharing / co-management** — account owners can now invite other users to collaborate on a CEX account, Google Docs-style. Two access levels are available:
  - **Manager** — can manage bots, view positions, run reports, and place orders on the account.
  - **Observer** — read-only access to balances, bots, positions, and order history.
- **Invite by email** — owners send a one-time, 7-day expiring invitation link to any email address. The recipient must authenticate as the invited address before they can accept, preventing accidental or malicious membership.
- **Real-time invitation notification** — if the invitee is currently logged in, they receive an instant in-app notification via WebSocket push in addition to the invitation email.
- **Inbound invitation bell** — a bell icon in the header shows a badge when pending invitations are waiting. Clicking it reveals a popover to review, accept, or decline each invitation without leaving the current page.
- **Shared accounts section in account switcher** — accounts shared with you appear in a separate "Shared With You" section in the account dropdown, each labelled with your role and the owner's name.
- **Sharing panel in Settings** — each CEX account in Settings now has an Account Sharing section. Owners can invite members, change roles, remove members, and revoke pending invitations. Members see their current role and a "Leave Account" button.
- **Accept Invite page** — deep-link at `/accept-invite?token=…` handles the full accept/decline flow with auth-gate redirect for unauthenticated users and a clear error screen for email-mismatch cases.
- **Audit trail** — all membership events (invited, accepted, declined, role changed, removed, left, revoke) are recorded in an append-only event log for each account.

## [v2.135.11] - 2026-03-23

### Fixed
- **Rebalance status timeout** — the portfolio allocation endpoint was making 7 Coinbase API calls sequentially, each with a 30-second timeout. If any one call stalled, the total response time blew past the frontend's 45-second limit. All balance and price fetches are now parallelised with `asyncio.gather()`, cutting response time by ~6× and eliminating cascading timeouts.

## [v2.135.10] - 2026-03-23

### Added
- **Meme coin category** — meme coins (DOGE, SHIB, PEPE, WIF, etc.) now have their own distinct category, shown in purple throughout the coin manager. Previously they were mixed in with blacklisted coins, making it hard to tell community-driven speculative coins apart from proven rugpulls and dead projects. Meme coins that are also confirmed rugpulls or abandoned projects continue to be classified as Blacklisted.

### Changed
- **AI coin review distinguishes meme from blacklisted more precisely** — the AI is now instructed that a meme coin's community origin does not protect it from being blacklisted if it is also a proven scam, rugpull, or dead project.
- **One extra PostgreSQL connection slot reserved for external access** — ad-hoc psql connections and maintenance scripts no longer hit the "remaining connection slots reserved for superuser" error during normal operation.

### Fixed
- **Coin review service tests** — four tests were patching a module attribute that no longer existed after an import rename. Tests now correctly pass the session factory as a parameter, matching how the function actually works.

## [v2.135.9] - 2026-03-23

### Fixed
- **Backend shuts down cleanly on restart** — the monitor loop previously blocked SIGTERM for up to 20+ seconds while finishing the current cycle (reconciliation, exchange API calls). The monitor task is now cancelled immediately on shutdown and exits within a second. Fixes 502 errors that appeared during service restarts.

## [v2.135.8] - 2026-03-23

### Fixed
- **Admin Bans grouping sort** — when grouping bans by country, ISP, or jail, the list now sorts by group key first so all members of a group are contiguous across pagination pages. Previously, group headers could show a count that disagreed with the visible rows because items from the same group were spread across different pages.

### Changed
- **Bot monitor concurrency now scales with available RAM** — instead of hardcoded limits, bot and pair concurrency are derived each monitor cycle using a sigmoid curve over available system memory. Concurrency rises smoothly from a safe minimum at low memory to its carrying capacity at comfortable memory levels, then plateaus regardless of how much RAM is free. The sigmoid midpoint scales with total RAM so the curve stays meaningful after a hardware upgrade.
- **Database pool sizes now auto-derive from PostgreSQL's `max_connections`** — on startup the backend queries `max_connections`, subtracts superuser-reserved slots, and allocates the remainder across the write pool, read pool, and API connections using a configurable resource share ratio. The only value that needs manual tuning when switching hardware is `MONITOR_RESOURCE_SHARE` in `server_resources.py`.

## [v2.135.7] - 2026-03-23

### Fixed
- **Concurrent pair processing connection pool exhaustion** — the initial concurrent implementation created up to 25 simultaneous database sessions against an 8-connection pool, causing widespread 500 errors. Fixed by: bumping the write pool to 15 connections (pool_size=10, max_overflow=5), reducing bot concurrency to 3 (from 5), and setting pair concurrency to 2 — giving a safe budget of 3 × (1+2) = 9 monitor sessions plus 6 for API requests, staying within the PostgreSQL max_connections=25 limit.

## [v2.135.6] - 2026-03-23

### Changed
- **Bot pair processing is now concurrent** — the monitor now processes up to 5 trading pairs simultaneously per bot (using an asyncio semaphore with per-pair database sessions) instead of sequentially. A bot with 20 pairs now completes a monitoring cycle in ~6 seconds instead of ~30 seconds. The per-pair API throttle delay is preserved to keep things t2.micro friendly.
- **DCA price bar calculation optimised** — the position price bar now uses an O(n) closed-form formula for remaining DCA level prices instead of an O(n²) nested loop. The helper `calculateDCAPrices` is now a reusable, tested utility in `positionUtils`.
- **Safety order chart lines are cheaper to render** — the deal chart now uses lightweight price lines for safety order levels instead of creating full time-series line data (one data point per candle per level). This eliminates redundant O(levels × candles) chart work on every position update.

## [v2.135.5] - 2026-03-23

### Changed
- Architecture documentation split from a single monolithic `architecture.json` into three focused files (`docs/architecture/index.json`, `backend.json`, `frontend.json`) for faster, more targeted access. Also corrected several stale entries in the process (middleware headers, ban monitor geo-IP, models package structure, missing contexts and services).

## [v2.135.4] - 2026-03-23

### Fixed
- **Child voice content filter restored and significantly expanded** — Ana (en-US-AnaNeural) has been restored to the voice list. The existing content-filtering system (which automatically swaps child voices to an adult voice for inappropriate content) was always the correct mechanism; the voice was incorrectly removed entirely in v2.135.2. The adult-content keyword list has been substantially expanded to cover categories that were missing: death and fatal events (death, died, killed, fatal, fatality, victim, house fire, building fire), drowning, choking, asphyxiation, suffocation, strangulation, cardiac arrest, hit-and-run, war crimes, airstrikes, civilian casualties, hate crimes, extremism, abortion, miscarriage, stillbirth, self-harm, autopsy, morgue, animal cruelty, neglect, and starvation. The filter now covers 200+ keywords across 8 categories.

## [v2.135.3] - 2026-03-23

### Fixed
- **Orphaned order monitor no longer creates phantom positions** — the auto-reconciliation added in v2.135.2 used a net-balance calculation from the exchange API, but the API hard-caps responses at 1000 orders, meaning older sell orders could be missing from the result. This made it appear that untracked buy orders left a larger net holding than actually existed, leading to phantom positions with inflated quantities. The reconciler now logs newly-detected orphaned orders once at WARNING (so the issue is visible) and silently suppresses all future detections of the same orders — no phantom positions are created.

## [v2.135.2] - 2026-03-23

### Fixed
- **Orphaned orders from cancelled positions now auto-reconcile** — when the order monitor detects filled exchange orders that have no matching trade records (e.g., from positions that were deleted), it now computes the net holding per product. Products with a net positive balance get a tracking position created automatically (with full trade history linked), so the portfolio reflects the real holdings and the log warnings stop permanently. Products that net to zero (fully closed) are silently acknowledged.
- **Child voice removed from TTS** — `en-US-AnaNeural` (a Microsoft Azure child voice) has been removed from the available TTS voices. Any article previously assigned this voice will fall back to the default (Aria). A child's voice reading news about deaths, disasters, or other serious topics was clearly inappropriate.

## [v2.135.1] - 2026-03-22

### Fixed
- **TradingView chart restored** — the app-level Content-Security-Policy added in v2.135.0 was stacking with nginx's CSP and the browser was applying the most restrictive intersection, blocking `s3.tradingview.com`. CSP and HSTS are now owned exclusively by nginx (which already had the correct complete policy); the app-level fallback has been removed.
- **Ban report now shows country names and ISP** — geo lookups were returning empty results because ipinfo.io was rate-limiting unauthenticated requests. Switched to ip-api.com batch endpoint (no API key required, returns full country names and ISP directly, 100 IPs per request).

### Security
- **RBAC sweep — all `require_superuser` gates replaced with specific permissions** — endpoints now use fine-grained RBAC permissions instead of the blunt superuser check: blacklist write operations use `BLACKLIST_WRITE`, settings reads use `SETTINGS_READ`, settings writes use `SETTINGS_WRITE`, monitor start/stop use `SYSTEM_RESTART`, shutdown use `SYSTEM_SHUTDOWN`, pair monitor status uses `SYSTEM_MONITOR`, user registration uses `ADMIN_USERS`, news write operations use `NEWS_WRITE`, and template seeding uses `TEMPLATES_WRITE`. The `require_permission` dependency already has a built-in superuser bypass, so superusers retain full access.

### Changed
- **Removed `pycountry` dependency** — full country names are now returned directly by ip-api.com; there is no longer any local country code mapping to maintain.

## [v2.135.0] - 2026-03-22

### Security
- **Auth rate limiting now correctly keys on real client IP** — requests were previously bucketed on `127.0.0.1` (the nginx proxy address) instead of the actual client IP, meaning all users shared a single rate limit slot. Login, forgot-password, and device trust lookups now read `X-Forwarded-For` correctly.
- **Admin ban/unban endpoints validate IP format** — inputs are now validated as proper IP addresses before being passed to fail2ban or firewalld subprocesses.
- **Log grep uses fixed-string matching** — the ban detail endpoint now uses `grep -F` to treat the IP as a literal string rather than a regex pattern.
- **Session terminate endpoint verifies ownership** — terminating a session now confirms the session belongs to the requesting user before ending it.
- **News cleanup restricted to superusers** — the manual article/video cleanup endpoint previously accepted any authenticated user; it now requires superuser privileges.
- **Session policy endpoints accept typed input** — replaced the unvalidated `dict` body with a typed model enforcing field ranges.
- **Article domain error no longer reveals allowed domains** — the error message for unsupported article sources is now generic.
- **Content-Security-Policy and HSTS headers added** — applied at the application layer as a fallback alongside the existing nginx-level headers. Deprecated `X-XSS-Protection` header removed.
- **Refresh bans endpoint rate-limited** — the admin ban snapshot refresh is now limited to once per 10 seconds to prevent rapid subprocess spawning.

### Added
- **Full country names in Security ban reports** — the admin security panel now shows full country names (e.g., "United States", "Russian Federation") instead of 2-letter ISO codes. Powered by `pycountry`; country data is maintained externally.

### Fixed
- **Test suite SQLite/PostgreSQL compatibility** — router tests were crashing since the v2.132.0 domain schema migration because in-memory SQLite doesn't support PostgreSQL named schemas. The test engine now uses `schema_translate_map` to flatten schemas for SQLite. Tests also print which database backend they are running against.

### Changed
- **Admin geo-lookup parallelized** — observer IP geolocation lookups in the user list now run concurrently instead of serially, improving load time when many observer sessions are active.
- **Git version endpoint cached** — `/api/version` and `/api/health` now cache the git tag result for 30 seconds instead of spawning a subprocess on every poll.
- **Architecture documentation updated** — docs now reflect the current 33 routers, 65 models across 6 PostgreSQL schemas, APScheduler tiered background task architecture, and all Phase 3 seam modules.

## [v2.134.4] - 2026-03-22

### Added
- **Picture-in-Picture for video player on iOS** — videos now float as a PiP window automatically when you switch to Maps or another app. Enabled by adding `playsinline=1` to the YouTube embed URL, which combined with the existing `allow="picture-in-picture"` iframe attribute triggers iOS's automatic PiP on app switch.

## [v2.134.3] - 2026-03-22

### Fixed
- **Video player starts unmuted on iOS** — previously forced to muted autoplay; now lets iOS handle autoplay policy naturally (video starts paused, plays with sound when you tap play).
- **Volume slider hidden in video player on iOS** — consistent with TTS player; use hardware volume buttons.
- **`playsinline` added to YouTube iframe** — improves background audio continuation when switching apps on iOS.

## [v2.134.2] - 2026-03-22

### Changed
- **Volume slider hidden on iOS** — iOS ignores software volume control (`audio.volume`); the slider has been removed on iOS devices to avoid confusion. Use hardware volume buttons as usual.

## [v2.134.1] - 2026-03-22

### Fixed
- **TTS continues playing while in other apps (iOS)** — the Web Audio API GainNode was permanently connected to the audio element via `createMediaElementSource`, which iOS suspends when the app is backgrounded, stopping playback. Removed the GainNode routing entirely; audio now plays through the standard `<audio>` element which iOS allows to continue in background. Volume slider continues working on desktop and Android. iOS users control volume with hardware buttons as usual.

## [v2.134.0] - 2026-03-22

### Added
- **TTS background audio recovery** — audio resumes immediately when returning from another app. Handles AudioContext interruptions from phone calls, navigation prompts, and app switches. The keepalive audio session is also restored on return so there are no gaps between articles.

## [v2.133.2] - 2026-03-22

### Fixed
- **APScheduler startup crash** — reverted Redis jobstore back to the default in-memory store. `RedisJobStore` pickles the full job object including bound-method targets; monitor objects hold `threading.Lock` attributes that cannot be pickled, causing `TypeError: cannot pickle '_thread.lock' object` on every startup. The in-memory store requires no pickling and interval-based jobs tolerate missing one cycle at restart.

## [v2.133.1] - 2026-03-22

### Fixed
- **`SimpleCache.get_or_fetch` cross-loop safety** — `_in_flight` futures are now keyed by `(loop_id, cache_key)` instead of a plain string. Previously, if the main event loop put a Future in-flight for key `X` and the secondary event loop checked the same key, it would `await` the wrong loop's Future and raise `RuntimeError: Task got Future attached to a different loop`. The fix gives each event loop its own in-flight slot; the single-flight guarantee within a loop is preserved.
- **`PersistentPortfolioCache` lock type** — `asyncio.Lock` replaced with `threading.Lock`. The lock-guarded blocks contain only sync file I/O (no `await`), so `asyncio.Lock` was both incorrect (raised `TypeError` on `with` usage) and unnecessary.

## [v2.133.0] - 2026-03-22

### Added
- **Redis rate limiting** — login, signup, MFA, and password-reset rate limit attempts now persist to Redis (INCR + TTL fixed window) instead of PostgreSQL, reducing DB load and enabling cross-process consistency. In-memory fast path is preserved; Redis is used for warming the cache after restart.
- **Redis WebSocket broadcast** — `RedisBroadcast` backend publishes WebSocket fan-out messages (`send_to_user`, `send_to_room`, `broadcast_order_fill`) to Redis pub/sub channels (`ws:user:*`, `ws:broadcast`, `ws:room`). A per-process subscriber loop dispatches incoming messages to the local `WebSocketManager`. Enables multi-process fan-out in Phase 3 with no call-site changes.
- **Full broadcast backend migration** — all remaining call sites (`sell_executor`, `buy_executor`, `limit_order_monitor`, `perps_monitor`, `friend_notifications`, `game_ws_handler`, `chat_ws_handler`) now use `broadcast_backend` instead of calling `ws_manager` directly for fan-out. Connection registry calls (`connect`, `disconnect`, `get_connected_user_ids`) remain on `ws_manager`.

## [v2.132.1] - 2026-03-22

### Added
- **Health check endpoint** (`GET /api/health`) — returns `{status, version, started_at}` as JSON. Used for service monitoring and deploy verification.

## [v2.132.0] - 2026-03-22

### Changed
- **Domain-scoped PostgreSQL schemas** — all 63 database tables are now organized into six named schemas (`auth`, `trading`, `reporting`, `social`, `content`, `system`), replacing the flat `public` schema. Zero behavior change for the running app. Each schema groups related tables by domain, laying the groundwork for future service extraction where each schema can become an independent database with no additional data migration. Cross-schema foreign keys are preserved and enforced by PostgreSQL.

## [v2.131.0] - 2026-03-22

### Added
- **ServiceRegistry** (`app/registry.py`) — single injection point for all four service backend abstractions: `event_bus`, `broadcast`, `rate_limiter`, and `credentials`. Expose via `Depends(get_registry)` so routers can receive all backends through one object instead of importing singletons directly. The registry is the Phase 3 swap point: replacing `_default_registry` at startup switches all four backends (NATS, Redis, remote credentials service) simultaneously with no router changes. All fields hold today's in-process / local implementations — zero behavior change.

## [v2.130.0] - 2026-03-22

### Added
- **CredentialsProvider abstraction** (`app/services/credentials_provider.py`) — `CredentialsProvider` protocol and `LocalCredentialsProvider` implementation wrap `get_exchange_client_for_account()`. Callers can pass an existing DB session (`db=`) or a session factory (`session_maker=`); when neither is provided, the default pool is used automatically. Zero behavior change today. The seam enables a future `RemoteCredentialsProvider` swap for a credentials microservice with no call-site changes. `RemoteCredentialsProvider` stub documents the Phase 3 HTTP API architecture.

## [v2.129.0] - 2026-03-22

### Added
- **Rate limit backend abstraction** (`app/auth_routers/rate_limit_backend.py`) — `RateLimitBackend` protocol and `PostgresRateLimitBackend` implementation wrap the three PostgreSQL persistence helpers in the rate limiter (`record_attempt`, `count_recent`, `cleanup`). Zero behavior change today. The seam enables a future `RedisRateLimitBackend` swap for atomic cross-process rate limiting (`INCR` + `EXPIRE` per key) with no changes to call-site code. `RedisRateLimitBackend` stub documents the Phase 3 Redis key pattern and raises `NotImplementedError` until implemented.

## [v2.128.0] - 2026-03-22

### Added
- **WebSocket broadcast abstraction** (`app/services/broadcast_backend.py`) — `BroadcastBackend` protocol and `InProcessBroadcast` implementation wrap the existing WebSocket manager's fan-out methods (`broadcast`, `send_to_user`, `send_to_room`, `broadcast_order_fill`). Zero behavior change today. The seam enables a future `RedisBroadcast` swap for multi-process WebSocket fan-out with no changes to call-site code. `RedisBroadcast` stub documents the Phase 3 architecture and raises `NotImplementedError` until implemented.

## [v2.127.0] - 2026-03-22

### Added
- **In-process event bus** (`app/event_bus.py`) — lightweight pub/sub layer for domain events. Publishers fire `order.filled` events on every buy, sell, partial fill, and limit-order close; `bot.started` and `bot.stopped` on bot control actions. On each fill, the `auto_buy_monitor` and `rebalance_monitor` APScheduler jobs are triggered immediately (via `job.modify(next_run_time=now)`) instead of waiting up to 10–30 seconds for their next scheduled tick. Polling fallback stays intact — events are an additive latency optimization, not a replacement. Interface-swappable for NATS/Redis Streams when multi-process scale demands it.

## [v2.126.1] - 2026-03-22

### Fixed
- **TTS shutdown test** — updated test to match the APScheduler refactor: removed patches for services that no longer exist as module-level names in `main.py` after the v2.126.0 background task migration.

## [v2.126.0] - 2026-03-22

### Changed
- **APScheduler replaces hand-rolled background loops** — all Tier 2 and Tier 3 background tasks (auto-buy monitor, rebalance monitor, transfer sync, account snapshot, ban monitor, report scheduler, content refresh, domain blacklist, debt ceiling monitor, coin review, trading pair monitor) and all 8 database/memory cleanup jobs now run under APScheduler's `AsyncIOScheduler`. Each job function runs once per call; scheduling intervals and staggered startup delays are configured centrally in `app/scheduler.py`. Eliminates `while True: await asyncio.sleep(N)` loops and the secondary event loop's `schedule()` calls.
- **Service singletons relocated** — `auto_buy_monitor`, `rebalance_monitor`, and `trading_pair_monitor` singletons moved from `main.py` into their respective service modules to eliminate circular imports with the scheduler.

## [v2.125.14] - 2026-03-22

### Fixed
- **PaperTradingClient cross-loop crash** — `_reload_balances`, `_save_balances`, and `calculate_aggregate_quote_value` were importing and using `async_session_maker` (the main event loop's connection pool) directly. When `RebalanceMonitor` on the secondary loop called these methods for paper trading accounts (3, 9, 11), the secondary loop tried to `await main_pool_queue.get()` and crashed with "Queue is bound to a different event loop". Fixed by adding a `session_maker` parameter to `PaperTradingClient.__init__` and using it in all three methods (falls back to global for non-injected callers). `exchange_service.py` now passes `session_maker` when constructing `PaperTradingClient` so the correct pool is used.

## [v2.125.13] - 2026-03-22

### Fixed
- **SimpleCache threading.Lock** — `api_cache._lock` was an `asyncio.Lock` that would bind to the main event loop on first use. Any secondary-loop task calling `calculate_aggregate_quote_value()` (which reads from `api_cache`) would crash with "Future attached to a different loop". All internal operations in `SimpleCache` are pure dict reads/writes with no `await` inside the lock, so converting to `threading.Lock` is safe and loop-agnostic.
- **ByBitClient rate-limit lock** — `_rate_lock` converted from `asyncio.Lock` to `threading.Lock` using the slot-reserve pattern: compute wait and advance `_last_request_time` inside the lock, then `await asyncio.sleep(wait)` outside it. ByBit client is now callable from either event loop.
- **PropGuardClient per-account lock** — replaced a fixed `asyncio.Lock` stored at construction time (bound to the creation loop) with a lazy lookup keyed by `(id(current_loop), account_id)`. Each event loop gets its own lock per account; no cross-loop sharing.
- **PaperTradingClient per-account balance lock** — same loop-aware `(id(loop), account_id)` key pattern as PropGuardClient.
- **Test fixes** — updated pre-existing tests that asserted `_rate_lock` was `asyncio.Lock` (now correctly checks for `threading.Lock`); updated `TestAccountLock` tests to run inside an event loop (required since `_get_account_lock` calls `asyncio.get_running_loop()`). Added 8 new tests for `SimpleCache` lock thread safety and 6 new tests for `ByBitClient` rate lock.
- **pybit package** — was listed in `requirements.txt` but not installed. Installed via pip.

## [v2.125.12] - 2026-03-22

### Fixed
- **Completed background monitor loop migration** — auto-buy, rebalance, trading-pair, account snapshot, and transfer sync monitors have been moved to the secondary event loop. This was previously blocked by two module-level `asyncio.Lock` objects (`_rate_lock` in the public market data module and `_exchange_client_lock` in the exchange client service) that would bind to whichever loop first acquired them and then crash when called from a different loop. Both locks have been converted to `threading.Lock`, making them loop-agnostic. Async work (DB queries, HTTP requests) continues to happen outside the lock using `asyncio.sleep`, so timing and behaviour are unchanged.
- **PropGuardClient now uses the correct DB pool when called from the secondary loop** — the session maker is now threaded through the exchange client factory so prop firm accounts' drawdown checks run against the secondary loop's connection pool rather than the main pool.

## [v2.125.11] - 2026-03-22

### Fixed
- **Background monitor cross-loop crash** — auto-buy, rebalance, trading-pair, account snapshot, and transfer sync monitors have been moved back to the main event loop. Moving them to the secondary loop caused `RuntimeError: Future attached to a different loop` and `asyncio.Lock is bound to a different event loop` crashes because helper functions they call deep in the stack (aggregate value calculation, exchange client cache, public price fetch) share module-level asyncio locks that bind to whichever loop first acquires them. These monitors will be fully migrated in a future phase once all shared asyncio primitives in their call chains are converted to threading-safe equivalents.
- **Content refresh service remains on secondary loop** — it does not call the affected helpers and continues to run on the dedicated secondary event loop with its own DB pool.

## [v2.125.10] - 2026-03-22

### Fixed
- **Connection pool exhaustion** — reduced PostgreSQL connection pool sizes across all three pools (main 12→8, read 6→4, secondary 5→3 max connections) to comfortably fit within the server's `max_connections=25` limit. The previous budget of 23 max connections plus superuser reserved slots caused sporadic `TooManyConnectionsError` errors.
- **Leaked idle-in-transaction connections** — set `idle_in_transaction_session_timeout=15min` at the PostgreSQL level so connections left open by service restarts are automatically terminated rather than accumulating until they exhaust the connection limit.

## [v2.125.9] - 2026-03-22

### Changed
- **Exchange client rate limiter is now loop-agnostic** — the per-client rate limit lock was changed from `asyncio.Lock` to `threading.Lock`. This eliminates a subtle crash where a cached Coinbase client (whose lock was acquired first by the main loop) would raise `RuntimeError: is bound to a different event loop` if a secondary-loop task tried to use it. The actual rate-limiting sleep still uses `await asyncio.sleep()` so the 150 ms request spacing is unchanged.
- **5 more background services moved to the secondary event loop** — auto-buy monitor, portfolio rebalance monitor, trading pair monitor, account snapshot capture, and transfer sync now run on the dedicated secondary asyncio loop (with its own DB pool) instead of the main trading loop. This was unblocked by the threading.Lock fix above. Content refresh service (news and video fetching) also moves to the secondary loop now that its database calls use the secondary session maker.
- **Thread-safe in-memory timer maps** — auto-buy and rebalance monitors now protect their `_account_timers` dict with a `threading.Lock`. The main-loop cleanup job and the secondary-loop monitors accessed this dict from different threads without synchronization.

## [v2.125.8] - 2026-03-21

### Changed
- **Batch cleanup jobs now run on a dedicated secondary event loop** — 12 background tasks (all 8 database cleanup jobs, ban monitor, report scheduler, coin review scheduler, domain blacklist, and debt ceiling monitor) have been moved off the main trading event loop onto a separate secondary loop running in a daemon thread. The secondary loop has its own smaller DB connection pool (`size=3, overflow=2 = 5 max connections`), so cleanup queries no longer compete with order fills and bot monitoring for connection slots. The remaining 15 tasks stay on the main loop because they use the shared exchange client cache (whose asyncio locks are bound to the main loop).

## [v2.125.7] - 2026-03-21

### Changed
- **Report and account value reads now use a dedicated connection pool** — analytics queries (report history, goal trends, account value charts, daily activity) are routed to a separate read-only connection pool (`size=4, overflow=2 = 6 max connections`) instead of competing with trading writes for the shared pool (`size=8, overflow=4 = 12 max connections`). Market metrics history queries also use the read pool. No infrastructure change — both pools point at the same database.

## [v2.125.6] - 2026-03-21

### Changed
- **Banned IP geo lookups now run concurrently** — when the ban monitor refreshes and has many uncached IPs, geolocation requests (country, ISP, city) are now fired in parallel (up to 10 at a time) instead of one at a time. This makes the first load after a restart roughly 10× faster. Subsequent refreshes are instant due to the existing per-process cache.

## [v2.125.5] - 2026-03-21

### Changed
- **TTS file I/O offloaded to a dedicated thread pool** — reading and writing audio files (MP3 cache) no longer blocks the async event loop. A bounded 2-worker `ThreadPoolExecutor` handles all disk operations, preventing slow file writes from stalling trading API responses or bot monitoring. Note: audio generation itself (`edge_tts`) was already async and unaffected.

## [v2.125.4] - 2026-03-21

### Fixed
- **Bot config fields no longer auto-fill defaults when you backspace** — clearing any numeric field (Max Concurrent Deals, Safety Orders, Price Deviation, Take Profit %, Slippage Guard, etc.) now leaves the field empty so you can type the value you want. The default is only applied when you leave the field blank and move focus away. All 14 numeric inputs in the bot editing modal were updated.
- **Banned IP country and ISP/provider data no longer shows as "Unknown"** — geo lookups (via ipinfo.io) are now cached per IP for the lifetime of the process. Previously, every monitor refresh re-queried all IPs at once, hitting ipinfo.io's rate limit and causing most entries to return empty. Data is now looked up once and reused on subsequent refreshes.
- **Banned IP list: group by ISP/Provider** — added "ISP" as a grouping option alongside Country and Jail.

## [v2.125.3] - 2026-03-21

### Fixed
- **Bot save no longer times out when many pairs are active** — database connection pool increased from 8 to 12 connections. When the multi-pair bot monitor ran at the same time as an HTTP request, the pool would exhaust and cause a 30-second timeout. Also reduced the wait time before a connection request fails from 30s to 10s for faster error feedback.

## [v2.125.2] - 2026-03-21

### Added
- **Banned IP list: search, sort, and group** — search box filters across IP, country, org, jail, city, and hostname in real time and shows a result count. Column headers are clickable to sort asc/desc. Group by Country or Jail adds section headers with member counts. All controls operate across the full dataset before pagination.

## [v2.125.1] - 2026-03-21

### Fixed
- **Banned IP pagination no longer shows all page numbers** — replaced the full page list with a windowed control showing first/last pages, current page ±2, and `…` gaps. Much cleaner on mobile.

## [v2.125.0] - 2026-03-21

### Added
- **Disposable email warning at registration** — the signup form now detects known throwaway/disposable email providers and auto-generated-looking addresses. Users are shown a clear warning that accounts registered with throwaway emails are likely to be banned along with their IP, and must explicitly acknowledge before proceeding. Detection uses both a curated list of known disposable mail services and a local-part entropy heuristic for obviously bot-generated addresses (e.g. `1qe9k827b1@gmail.com`). Legitimate addresses like `james194@gmail.com` are never flagged.

## [v2.124.2] - 2026-03-21

### Fixed
- **Indicator logs now load correctly for all bots** — fetching logs with a time filter crashed with a timezone mismatch error, causing the indicator logs tab to show nothing even when logs existed

## [v2.124.1] - 2026-03-21

### Added
- **Admin Security chart toggle** — ban type and country distribution charts now support a bar/pie view toggle

## [v2.124.0] - 2026-03-21

### Fixed
- **Safety order chart lines now accurate** — lines previously used wrong config fields and ignored `dca_target_reference`, causing visible SOs at wrong prices. Now mirrors backend calculation exactly: geometric step scale, correct reference price (average/base_order/last_buy), and skips already-filled SOs
- **Portfolio Management total value includes altcoins** — paper trading accounts with altcoin balances (AMP, IOTX, SOL, etc.) now show the correct total instead of only counting USD/BTC/ETH/USDC
- **Portfolio Management balance chart shows physical holdings** — live accounts previously showed 99% USD for users who physically hold 99% BTC (the old view showed market-deployment allocation, not actual asset holdings)
- **Account Value Over Time BTC portion no longer shrinks** — the By Quote Currency chart previously only tracked free BTC balance, which decreases as bots deploy capital into positions. Now tracks aggregate quote value (free balance + open position values), keeping the BTC portion stable as bots work
- **Admin nav icons corrected** — Users tab now shows a single-person icon; Groups tab shows a multi-person icon

## [v2.123.1] - 2026-03-15

### Security
- **Intrusion detector now scans GET query strings** — previously only POST/PUT/PATCH bodies were scanned, leaving GET-based SQL injection and XSS undetected
- **Fail2ban nginx-exploit filter catches all HTTP methods** — HEAD, PUT, DELETE, PATCH, OPTIONS now detected (previously only GET/POST)
- **Instant ban on first exploit probe** — lowered nginx-exploit threshold from 3 attempts to 1 (these patterns are never legitimate)
- **New fail2ban jail for malformed requests** — repeated 400 errors (protocol abuse, host header probing) now trigger a ban
- **Unknown hostnames rejected** — nginx default server block drops connections to unrecognized domains with no response (444)

### Fixed
- **SSRF false positive log spam** — image downloader no longer warns on `undefined` or empty URLs every 30 minutes; quietly skips them instead

## [v2.123.0] - 2026-03-15

### Added
- **450 new unit tests** across 14 test files covering previously untested modules: auth rate limiters, auth helpers, indicator params, convert API, public rate limiting, article content service, ban monitor, chat WebSocket handler, ByBit WebSocket, price feed base/DEX, templates router, strategies router, and PDF generator
- **Navigation bar separators** — added visual dividers between Reports/Games and Social/Settings for clearer menu grouping

### Fixed
- **BS card game facedown cards** — opponent cards now render at proper mini-card size instead of appearing as thin lines
- **Zero-quantity order book crash** — `OrderBook.get_execution_price()` now returns `None` instead of raising `ZeroDivisionError` when called with zero quantity
- **Strategy parameter metadata loss** — `paper_trading_only` field on `simulate_slippage` param is now preserved in the `StrategyParameter` model instead of being silently dropped

## [v2.122.3] - 2026-03-14

### Fixed
- **Paper trading sell quantity drift** — multiple bots sharing an account could deplete the simulated wallet, causing sells to be capped below the position's actual holdings; the sell executor now tops up the paper wallet to ensure full position sells
- **RSI Runner missing take-profit** — both RSI Runner bots (BTC and USD) now have a 2% minimum take-profit target to prevent conditional TP from triggering at a net loss

## [v2.122.2] - 2026-03-14

### Added
- **Ban detail modal** — click any banned IP to see attack categories with percentage bars, total request count, and sample request log entries

## [v2.122.1] - 2026-03-14

### Added
- **Security report tab** — visual breakdown of bans by jail type (bar chart), country distribution, and top ISPs with summary stats
- **Banned IP pagination** — 10 per page with page navigation

### Changed
- **Color-coded jail badges** — SSH (amber), nginx-exploit (red), intrusion detection (purple) throughout the Security tab
- **Replaced misleading "Total Failed" stat** with "Jails Active" count

## [v2.122.0] - 2026-03-14

### Security
- **Application-level intrusion detection** — new ASGI middleware scans POST/PUT/PATCH request bodies for injection attacks (SQL, XSS, NoSQL, LDAP, SSRF, template injection, XXE, shell commands, encoded variants); 2 attempts in 1 hour triggers automatic 2-year IP ban via fail2ban
- **Expanded nginx exploit filter** — added detection for .env file enumeration, WordPress deep scans, backup file probes, admin panel discovery, API framework scanners, Docker registry access
- **24 malicious IPs banned** — SSH brute-force (8), web exploit scanning (16), including Azure/DigitalOcean/Contabo-hosted botnets

## [v2.121.0] - 2026-03-14

### Added
- **Chat-to-game lobby** — game controller icon in the chat input bar lets you start a multiplayer game with everyone in the channel; pick a game from the searchable list, a lobby is created, and all channel members get an invite notification

## [v2.120.0] - 2026-03-14

### Added
- **Server-side game score types** — scores now support types (high_score, fastest_time, level_reached) with per-type comparison logic (fastest_time: lower wins)
- **Score display on game cards** — hub shows formatted scores with appropriate icons (Trophy for points, Timer for time) and labels per game
- **Shalas fastest win tracking** — game card shows fastest VS win time
- **9 games tagged with score types** — Snake, 2048, Centipede, Dino Runner, Space Invaders, Lode Runner, Plinko (high_score); Minesweeper, Shalas (fastest_time)

### Fixed
- **Shalas 7 card not working in 2-player** — missing `choose_seven_action` UI; game would enter dead state after playing a 7
- **Shalas top row touch targets** — overlapping card layers intercepted touch events; increased hit areas and disabled pointer events on covered cards

## [v2.119.1] - 2026-03-14

### Fixed
- **Plinko bet exploit** — bet amount is now locked to each ball at drop time; changing the bet while balls are in flight no longer affects their payout

## [v2.119.0] - 2026-03-14

### Added
- **Lode Runner spectator mode** — watch your opponent's game live after being eliminated in race mode, with full canvas rendering and spectate navigation
- **Lode Runner state broadcasting** — game state now broadcasts to opponents during multiplayer (was declared but never called)

### Fixed
- **Giphy search returning no results** — chat GIF search was hitting `/api/api/chat/giphy/` (double prefix); fixed to use correct path
- **Lode Runner mobile controls too tight** — wider spacing between d-pad buttons and dig controls to prevent accidental presses

## [v2.118.0] - 2026-03-14

### Added
- **Multiplayer final scores** — race result modal now shows both players' scores side-by-side with color-coded win/loss indicators across all 40 multiplayer games
- **Chat auto-open** — admin messaging from the Users tab now navigates to the Chat page and automatically opens the conversation

### Fixed
- **Dino Runner spectator crash** — fixed React error #300 (max update depth exceeded) caused by `setDisplayScore` firing at 60fps inside the requestAnimationFrame loop; now only updates on actual score changes
- **Observer login locations** — admin user list uses RBAC group membership (Observers) instead of email prefix for identifying shared accounts

## [v2.117.0] - 2026-03-14

### Added
- **Admin messaging** — admins can message any user directly from the Users tab, creating official admin DM channels that don't require friendship
- **Admin display name** — admins can set a separate display name for official communications (e.g., "Louis" instead of "Louis Romero"), configurable in Settings
- **Admin badge** — verified shield icon on admin messages and members, server-provided and impossible to spoof via display names
- **Observer login tracking** — admin Users tab shows active login locations (IP + city/region/country/ISP) for shared accounts (Observers group) with support for multiple simultaneous sessions
- **Last login timestamp** — shown for all users in the admin Users tab

### Fixed
- **Dashboard chart markers** — win/loss arrows no longer disappear after portfolio PnL calculations finish loading

## [v2.116.0] - 2026-03-14

### Added
- **Admin Security tab** — view all fail2ban banned IPs with full geolocation (city, region, country, ISP, hostname) sourced from ipinfo.io
- **Ban monitor background job** — queries fail2ban daily and caches results; admin can force-refresh anytime
- **Admin unban** — unban individual IPs directly from the Security tab with confirmation dialog
- **Admin user filter** — "Show Offline" toggle on the Users tab (off by default, showing only online users)
- **Responsive admin tabs** — icons-only on mobile, labels on larger screens

### Changed
- **Donation goal is now quarterly** ($300/quarter instead of $100/month) — popup shows once per quarter
- **Donation self-report auto-dismisses** — submitting a donation report suppresses the popup for the rest of the quarter

## [v2.115.0] - 2026-03-14

### Added
- **Donation support system** — monthly donation goal meter with progress bar, self-report workflow (user reports → admin confirms), and admin management tab
- **Donation modal** — polite popup for logged-in users showing crypto addresses with QR codes (BTC, USDC), payment app links (PayPal, Venmo, CashApp), and self-report form
- **Admin donations tab** — manage monthly goal target, confirm/reject self-reported donations, manually add donations, filter by status
- **QR codes for crypto donations** — Bitcoin and USDC addresses render scannable QR codes in the donation modal
- **Venmo and CashApp** donation options added alongside existing BTC, USDC, and PayPal

## [v2.114.1] - 2026-03-14

### Added
- **Live admin user presence** — admin users list updates online/offline status in real-time without page refresh

### Changed
- **Admin presence broadcasts use proper RBAC** — live online/offline updates sent only to users with the `admin:users` permission via the full RBAC chain (groups → roles → permissions), not just superusers

## [v2.114.0] - 2026-03-14

### Added
- **Friend online toast notifications** — real-time toast when a friend comes online, pushed via WebSocket instead of polling
- **Friend request accepted toast** — notifies you instantly when someone accepts your friend request
- **Admin online indicator** — user list in the admin panel now shows a green dot for online users and gray for offline
- **Social toast type** — new cyan-themed toast style for friend/social notifications

## [v2.113.0] - 2026-03-13

### Added
- **Cheat (aka BS) card game** — Classic bluffing card game with 1 human vs 3 AI opponents, full challenge/reveal system, and strategic AI that bluffs and calls BS based on hand analysis
- **Cheat multiplayer VS mode** — 2-4 player real-time matches via WebSocket with host-authoritative game state, plus first-to-win race mode
- **Cheat engine test suite** — 21 unit tests covering game creation, card play, BS calls, challenge resolution, AI behavior, and win conditions

## [v2.112.0] - 2026-03-13

### Added
- **SSRF protection** — URL fetching for news images and article content now validates targets, blocking internal IPs, localhost, and AWS metadata endpoints
- **Exchange API circuit breaker** — Coinbase API calls now use a circuit breaker pattern (5-failure threshold, 60s recovery) to stop hammering the API during outages
- **Public endpoint rate limiting** — Unauthenticated API endpoints (ticker, candles, coin icons, brand, etc.) are now rate-limited to 120 requests/min per IP
- **Game WebSocket rate limiting** — Game message handler now enforces per-user rate limiting (30 msgs/5 sec), mirroring existing chat rate limiting
- **Encryption key rotation** — Switched from Fernet to MultiFernet, supporting comma-separated keys in ENCRYPTION_KEY for zero-downtime key rotation
- **Coin icon cache protection** — Disk cache capped at 5,000 icons to prevent fill attacks from symbol enumeration

### Fixed
- **Memory leak: monitor account timers** — Auto-buy and rebalance monitors now prune `_account_timers` entries for deleted/deactivated accounts during the 5-minute sweep
- **Memory leak: orphaned pending orders** — Auto-buy monitor pending orders older than 30 minutes are now cleaned up automatically
- **Memory leak: friend request rate limiter** — Expired entries from the friend request rate limiter dict are now pruned by the periodic sweep
- **Memory leak: portfolio conversion tasks** — `cleanup_old_tasks()` is now called by the periodic sweep (was defined but never invoked)

### Changed
- Documentation updated to reflect PostgreSQL migration, new middleware, resilience patterns, and current model/migration counts

## [v2.111.1] - 2026-03-13

### Fixed
- **Memory leak: fire-and-forget async tasks** — Rate limiter and market metrics DB writes now use bounded task tracking (max 100/50 pending) with automatic backpressure, preventing task pile-up during slow database periods
- **Memory leak: rate limiter tracking sets** — `_warmed` set capped at 10,000 entries and cleared when exceeded; stale empty dict keys now pruned during periodic cleanup
- **Memory leak: exchange client cache** — Monitor exchange cache now capped at 20 clients with overflow eviction
- **Memory leak: PIL image objects** — News image compression now explicitly closes PIL Image and BytesIO objects instead of relying on garbage collection
- **Memory leak: refresh token subscribers** — Frontend token refresh subscriber array capped at 50 to prevent unbounded growth during concurrent 401 responses
- **Periodic rate limiter pruning** — Rate limiter in-memory entries now pruned by the 5-minute cache sweep job even when no auth requests are incoming

## [v2.111.0] - 2026-03-13

### Added
- **Blackjack insurance and even money**: When the dealer shows an Ace, players can take insurance (half bet, pays 2:1 if dealer has blackjack) or even money (guaranteed 1:1 payout on natural blackjack)
- **Blackjack dealer peek**: Dealer checks for blackjack before players act on 10-value or Ace up cards, preventing splits/doubles into dealer blackjack
- **Plinko physics improvements**: Enhanced ball physics with variable bounce behavior, realistic pin interactions, and configurable risk levels

### Changed
- **Euchre multiplayer**: Improved trick evaluation logic and multiplayer state sync for more reliable 4-player games
- **Canasta multiplayer**: Better meld validation and multiplayer hand synchronization
- **Spades multiplayer**: Improved bid tracking and score display in VS mode

### Fixed
- **Memory leak: unbounded in-memory caches** — Added periodic 5-minute sweep of all in-memory caches (token prices, candle data, indicator history, game rooms, chat rate-limit tracking) to prevent RAM exhaustion on the 1GB server
- **Memory leak: stale WebSocket connections** — Added automatic detection and cleanup of WebSocket connections that silently disconnected without triggering cleanup handlers
- **Memory leak: frontend timer leaks** — Fixed uncancelled setTimeout chains in article reader auto-advance and version check notifications that accumulated on navigation
- **Memory leak: unbounded voice cache** — Capped article voice preference cache at 200 entries to prevent unbounded localStorage and state growth

### Security
- **Rate limiting hardened**: Authentication rate limiter rewritten with hybrid in-memory + database persistence — failed login tracking now survives app restarts
- **API docs disabled**: Swagger/ReDoc/OpenAPI endpoints removed from production
- **Backend bound to localhost**: uvicorn now listens on 127.0.0.1 only (nginx handles external traffic)
- **Error sanitization**: Trading endpoint no longer leaks raw exception details to clients
- **fail2ban protection**: Automated brute-force detection with incremental bans (1h → 4h → 24h → 2 years)
- **Journal log cap**: systemd journal capped at 200MB to prevent disk exhaustion

## [v2.110.0] - 2026-03-13

### Added
- **VS mode for 11 card games**: Gin Rummy, Crazy Eights, Go Fish, War, Cribbage, Speed, Hearts, Spades, Euchre, Bridge, and Canasta now support real-time VS multiplayer — 21 games total with VS mode
- **4-player VS with AI partners**: Hearts, Spades, Euchre, Bridge, and Canasta run as 2 humans + 2 AI opponents with host-authoritative state sync
- **Real-time Speed VS**: Speed multiplayer runs in real-time (not turn-based) — both players play simultaneously
- **GIF support in chat**: Send GIFs in group chat via built-in Giphy search and trending picker — GIF button next to send, with search, trending view, and inline rendering
- **Giphy proxy endpoints**: Backend proxies Giphy API calls to keep the API key server-side (`/api/chat/giphy/search`, `/api/chat/giphy/trending`)
- **Memory VS mode**: Host-authoritative card matching with synchronized flips and turn-based scoring
- **Lobby chat**: Players can chat while waiting in the game lobby
- **Lobby configuration**: Host can change game difficulty and multiplayer mode from within the lobby
- **Ghost room cleanup**: Stale rooms from server restarts are automatically detected and cleared

### Fixed
- **Memory card flip race condition**: Rapid clicks can no longer sneak in extra card flips during match/mismatch resolution — refs update synchronously with state
- **Mode propagation**: Multiplayer mode now correctly propagated in all room messages so guests render the right game variant

## [v2.109.0] - 2026-03-12

### Added
- **Simultaneous start**: Multiplayer race/survival games now require both players to ready up before a 3-2-1 countdown begins — prevents one player from gaining an advantage by starting early
- **Shared seed for identical courses**: Dino Runner multiplayer uses a seeded PRNG so both players face the same procedurally-generated obstacles, weather, and biomes
- **Countdown overlay**: Animated Ready/Waiting/3-2-1-GO! overlay for multiplayer sync-start games

### Fixed
- **Dino Runner spectator bug**: Loser can now properly spectate the winner in survival mode — self-echo of `race_finished` message no longer bypasses the skull dismiss flow

### Changed
- **Framework-level sync-start**: Dino Runner, Centipede, and Space Invaders all use the new `syncStart` option from `useRaceMode` — any future race/survival game gets it automatically
- **Dino Runner engine**: All randomness now routes through a pluggable RNG function, enabling deterministic replay and shared multiplayer courses

## [v2.108.0] - 2026-03-12

### Added
- **Blackjack VS Mode**: Two human players sit at the same table with a shared dealer and shoe — host-authoritative turn-based play with simultaneous betting, split, double down, and real-time state sync
- **Friends' Lobbies**: Game Hub now shows friends' open lobbies at the top — one click to join their game
- **Room reconnection**: Navigating away from a game and returning automatically rejoins your active room
- **Back to Lobby**: After a multiplayer game ends, players can return to the lobby together for a rematch without recreating the room
- **Room check on mount**: Multiplayer games detect and restore existing room state on page load

### Changed
- **Multiplayer infrastructure**: Stale room cleanup, auto-leave when switching games, buffered join results that survive page navigation
- **WebSocket hardening**: Duplicate connection prevention, stale socket cleanup, oversized message type logging
- **RaceOverlay**: Debounced disconnect overlay (1.5s delay prevents flash), survival spectator timing fixes
- **Game history endpoint**: Moved detail endpoint after `/scores` and `/visibility` to prevent path capture conflicts

### Fixed
- **Survival spectator race condition**: Guard prevents 'won' result from being overwritten by near-simultaneous opponent death
- **WebSocket reconnect**: Stale socket handlers no longer fire after a new connection replaces them

## [v2.107.0] - 2026-03-11

### Added
- **Social:chat permission**: Chat and friends features now use a dedicated `social:chat` permission, separate from `games:multiplayer` — users can message friends without needing game permissions
- **WebSocket RBAC enforcement**: Chat WebSocket messages now require `social:chat` permission, closing a bypass where observers could send messages via WebSocket
- **Chat send rate limiting**: WebSocket message sends are throttled (10 per 5 seconds) to prevent flooding
- **Friend request rate limiting**: Limited to 20 friend requests per hour to prevent spam
- **Blocked user message filtering**: Messages from blocked users are no longer delivered in group channels

### Changed
- **ChatPanel modularized**: Split from 1142-line monolith into 5 focused components (MessageBubble, ChatInput, MembersPanel, NewChatDialog, ChatPanel) — net reduction of ~300 lines
- **WebSocket manager optimized**: Replaced list-based connection tracking with dict-based O(1) lookups for connect, disconnect, and broadcast operations
- **Chat queries optimized**: Batch reaction loading, single-query DM lookup, joined unread counts — eliminates N+1 query patterns across 5 hot paths
- **User search includes superusers**: Superusers now appear in friend search results regardless of RBAC chain

### Fixed
- **Observer lock modals**: Chat and Social pages show proper "account required" lock modal for unauthorized users; floating social button is hidden entirely
- **WebSocket input validation**: All channelId/messageId fields are now type-validated to prevent type confusion attacks
- **Friends endpoint tests**: Fixed 23 pre-existing test failures caused by detached SQLAlchemy instances in RBAC dependency chain

### Security
- Chat WebSocket handler validates `social:chat` permission on every message (was previously unchecked)
- WebSocket message fields are coerced to expected types before processing
- Content validation added to WebSocket send/edit paths (defense-in-depth)
- ILIKE wildcards properly escaped in chat message search

## [v2.106.1] - 2026-03-11

### Added
- **Dedicated Chat page**: Chat now has its own top-level page in the navigation with a MessageSquare icon and unread badge, separate from the Social page

### Changed
- Social page now focuses on friends, game history, and tournaments — chat has been moved to its own page

## [v2.106.0] - 2026-03-11

### Added
- **Emoji reactions**: React to messages with 16 common emojis — see who reacted, toggle your own reactions on/off
- **Reply/quote messages**: Reply to a specific message with a quoted preview, keeping group conversations organized
- **Message search**: Search messages across all your channels or within a specific channel
- **@Mentions**: Type @ in the compose box for autocomplete of channel members — mentioned names are highlighted in blue
- **Pinned messages**: Admins and owners can pin important messages — view all pinned messages from the pin icon in the channel header
- **Online presence in chat**: Green dot next to online members in the members panel

## [v2.105.1] - 2026-03-11

### Added
- **Group of one**: Create group chats with no additional members — add friends later when ready
- **Delete group**: Group owners can permanently delete a group chat with confirmation dialog
- **Role delegation**: Group owners can promote members to admin or demote admins back to member
- **Self-leave**: Group members can leave a group chat at any time

## [v2.105.0] - 2026-03-11

### Added
- **Chat system**: Full real-time chat with DMs, group chats, and channels — send messages to friends, create group conversations, edit and delete messages, with typing indicators and read tracking
- **Toast notifications for chat**: Incoming messages show a notification with sender name and message preview, displayed for a duration proportional to message length
- **Unread badges**: Social nav icon shows total unread message count; individual channels show their own unread counts
- **Channel management**: Create/rename groups, add/remove members, leave channels — with owner/admin role-based permissions
- **Chat message history**: Infinite scroll to load older messages, with 2000-character message limit (Discord standard)
- **Admin chat retention setting**: Configurable message retention period (default: keep forever)

### Changed
- Social page now features Chat panel at the top, above friends, game history, and tournaments

## [v2.104.0] - 2026-03-11

### Added
- **Spectator framework**: Eliminated players in race mode can now choose to spectate remaining players or return to the lobby — with left/right paging through multiple active players
- **Loser result flow**: Losers see a skull "You Lost!" overlay first, then choose between spectating or leaving — more satisfying UX
- **Friend lobby joining without invite**: See what game your friends are in and join their lobby directly from the Social page or floating friends panel — no invite needed. Lobby host gets a non-blocking toast notification
- **Social page**: New dedicated page (between Games and Settings in the nav bar) for friends, game history, and tournaments — all expanded by default
- **Shalas 2-player card powers**: 7 now offers a choice between picking a table card or pushing the entire discard pile to the opponent; 3 blocks the push; wildcards (2) and four-of-a-kind can act as either 7 or 3 in multiplayer — contributed by David Greene
- **Multiplayer race support for all games**: Every game with race mode now properly suppresses the game-over modal in multiplayer and passes leave/dismiss callbacks through the race overlay

### Changed
- Friends online endpoint now returns game room info (game ID, room status) so the UI can show what friends are playing
- Race overlay upgraded from z-40 to z-[110] to always render above game-over modals
- Social panels (friends, history, tournaments) moved from Games hub to dedicated Social page

### Fixed
- Invite acceptance race condition: accepting a game invite now reliably brings you to the friend's lobby even when the join response arrives before the lobby component mounts
- Sessions router crash on startup: fixed incorrect import (`get_current_active_user` → `get_current_user`)

*Thanks to David Greene for alpha testing the social gaming features and Shalas refinements.*

## [v2.103.0] - 2026-03-10

### Added
- **Shalas VS multiplayer**: Play Shalas head-to-head with a friend — both players see the same board but only their own hand, with Player 2 dealt an extra hand from the draw stack
- **Shalas 2-player engine**: Engine now supports full 2-player turn-based gameplay including the 7-Selector penalty (opponent takes 10 cards) and 3-Blocker defense

## [v2.102.0] - 2026-03-10

### Added
- **Multiplayer for 20 more games**: Hearts, Gin Rummy, Crazy Eights, Cribbage, Euchre, Go Fish, Blackjack, Bridge, Canasta, War, Spades, Memory, Centipede, Space Invaders, Lode Runner, Minesweeper, Sudoku, Wordle, Hangman, and Mahjong now all support race mode multiplayer
- **Reconnection framework**: Disconnected players get a 60-second window to rejoin their game automatically — game pauses with countdown for remaining players
- **Session management**: View and terminate other active sessions from Settings; required before entering multiplayer to prevent multi-device play
- **Forfeit and disconnect handling**: Players can gracefully forfeit (counts as loss) or disconnect (game suspended, no result recorded) — distinct from each other in tournaments and scoring
- **Play-on mode**: In Memory, Minesweeper, Sudoku, Wordle, Hangman, and Mahjong races, the loser can keep playing after the winner finishes while the winner spectates
- **Spectator state broadcasting framework**: All 28 multiplayer games support the `onStateChange` interface for sharing visual game state with spectators; arcade games use throttled broadcasts to minimize data
- **Multiplayer badges and hub filter**: Game cards show multiplayer badges; hub filter lets users browse multiplayer-enabled games

### Changed
- Disconnection no longer immediately removes players from in-progress games — they stay in the room during the reconnect window
- Race overlay now shows pause screen with countdown timer when opponent disconnects

## [v2.101.0] - 2026-03-10

### Added
- **Multiplayer mid-game join**: Host can invite friends to replace AI players during active games (Texas Hold'em first)
- **Game invite notifications**: Global toast overlay for incoming game invites with Accept/Decline buttons
- **Floating Social button**: Access friends panel and social features from within any game, not just the hub
- **Race mode level announcements**: Multiplayer race opponents see a toast when a player reaches a new level
- **Sent friend requests tab**: View and cancel pending friend requests you've sent
- **Display names in Connect Four multiplayer**: Player names shown instead of generic "You"/"Opponent"
- **Tournaments panel**: Browse, create, join, and manage game tournaments (with defensive loading)

### Fixed
- **Texas Hold'em blind overflow**: Blinds no longer show astronomical numbers on resumed saved games; replaced exponential scaling with a capped 10-level blind schedule
- **Texas Hold'em multiplayer routing**: Fixed broken condition that always routed to VS mode instead of Race
- **Tournaments blank page crash**: Added Array.isArray guard to prevent crash when tournament API returns non-array data
- **Mobile game filters**: Category filter pills now wrap on mobile instead of requiring horizontal scroll

## [v2.100.0] - 2026-03-10

### Added
- **Connect Four physics engine**: Discs fall with real gravity and bounce with plastic-on-plastic coefficient of restitution via requestAnimationFrame physics simulation
- **Connect Four realistic board proportions**: Blue frame has proper rib thickness between holes, thicker border, bottom shelf, and 3D molded-plastic gradient
- **Connect Four board details**: Vertical column divider ridges, horizontal row divider ridges, raised rim highlights, and inner shadow rings around each hole matching real injection-molded board
- **Connect Four track clearance**: Holes are 88% of disc diameter (disc rim hides behind frame); discs settle with small random horizontal offset simulating loose fit in track

### Fixed
- **Dashboard bot profit currency**: USD-based bots on the Dashboard now correctly show profit in USD instead of BTC

## [v2.99.0] - 2026-03-10

### Added
- **Connect Four gravity drop**: Discs now fall under gravity with a realistic bounce and settle animation, just like the real game
- **Connect Four drop toggle**: Switch between instant "Snap" placement and natural "Drop" with gravity animation (Drop is default)
- **Connect Four new game button**: Quick-start a fresh game without changing difficulty
- **Connect Four realistic discs**: 3D-styled discs with radial gradients, highlights, and inner rings matching real Connect Four pieces

### Changed
- **Bot profit display**: USD bots now show profit in USD as the primary value (BTC as secondary), and vice versa for BTC bots
- **Connect Four AI timing**: AI opponent now pauses briefly before making a move for a more natural feel
- **Connect Four mobile layout**: Controls split into two rows on mobile to prevent crowding; hover indicators hidden on touch devices
- **Texas Hold'em mobile**: Bid and raise buttons now fit properly on mobile screens
- **Admin page mobile**: User management page now uses a card-based layout on mobile for easy group editing
- **Centipede mobile**: Game map now fits within the mobile viewport

### Fixed
- **Minesweeper mobile unflag**: Long-pressing a flagged cell now correctly removes the flag instead of revealing the cell
- **Snake mobile input lag**: Swipe controls now respond instantly via touchmove instead of waiting for finger lift
- **Snake mobile fit**: Game board and D-pad controls now fit on screen without scrolling
- **Snake pause bug**: Pausing and unpausing no longer restarts the game

## [v2.98.2] - 2026-03-10

### Fixed
- **Coin icon 429 errors**: Fallback SVGs for unknown coin symbols are now cached on disk, preventing repeated requests to CoinCap that trigger rate limiting

## [v2.98.1] - 2026-03-10

### Changed
- **Mobile nav icons**: Navigation icons now distribute evenly across the screen instead of overflowing
- **Shalas status message**: Game instructions moved to bottom of play area for cleaner layout

### Removed
- **Shalas timer & leaderboard**: Removed due to mobile layout issues — may revisit in a future release

### Fixed
- **Shalas card selection double outline**: Fixed duplicate ring effect when selecting cards from hand
- **Shalas mobile layout**: Wrapped game content in vertical flex container to prevent horizontal overflow

## [v2.98.0] - 2026-03-10

### Added
- **Shalas game timer & leaderboard**: Tracks solve time per game with an arcade-style top 3 leaderboard — enter 3-letter initials on fastest wins (contributed by David Greene)
- **Shalas consecutive run plays**: Select and play consecutive cards from your hand in one move (e.g., 4-5-6-7) — special card effects don't trigger in runs
- **Crossword themed backgrounds**: Each puzzle displays a subtle themed background with large emoji behind the grid matching the daily theme (snowmen for winter, rockets for space, etc.)

### Changed
- **Shalas wildcard 2 mimics specials**: Choosing 7 triggers Selector ability, choosing 10 triggers Destroyer ability
- **Shalas 4-of-a-kind Wild Set**: Now works like wildcard 2 — player chooses any rank including special abilities; also supports cross-discard counting (hand cards + matching discard pile top)
- **Shalas hover highlights**: Playable hand cards show a yellow ring on hover
- **Shalas face-down card confirmation**: Blind plays now require a "Flip & Play" button press instead of immediate play
- **Crossword grid padding**: Added spacing between outermost cells and the grid border
- **Crossword clues spacing**: Clues panel now stacks below the grid on mobile with proper padding

## [v2.97.1] - 2026-03-09

### Fixed
- **Version update toast timing**: Toast no longer appears before the backend has restarted — now requires both a version change and a confirmed server restart before prompting users to reload

## [v2.97.0] - 2026-03-09

### Added
- **Daily Crossword puzzle**: Themed crossword puzzles with Easy, Medium, and Hard difficulty — one puzzle per difficulty per day, algorithmically generated from 100+ themed word banks (contributed by Shantina Jackson-Romero)
- **How to Play help modals**: Every game now has a blue "?" button with rules, controls, strategy tips, and game-specific details — 40 games covered
- **Live account restrictions**: Non-privileged users see a friendly notice explaining paper trading access, with links to self-host or use commercial platforms

### Fixed
- **Session limit enforcement**: Login session limit and cooldown errors are no longer swallowed by the catch-all error handler — they now correctly block login as intended

## [v2.96.0] - 2026-03-09

### Added
- **Shalas card game**: New original card game invented by David Damir Greene — special card mechanics (Destroyer, Wildcard, Selector, Blocker, 4-of-a-kind Wild Set), Ace dual-rank rule, staggered hand fan layout, undo support, and circular discard fan (contributed by David Greene)
- **Speed difficulty selection**: Choose Easy, Normal, or Adept AI difficulty before starting a game of Speed (contributed by Shantina Jackson-Romero)
- **Speed face-down deal**: Cards dealt face-down with simultaneous center card flip to start the game (contributed by Shantina Jackson-Romero)
- **Spoons game modes**: Turn-based and Real-time modes with Easy/Normal/Adept AI difficulty (contributed by Shantina Jackson-Romero)
- **Blackjack animated dealer**: Step-by-step dealer card reveals with AI-narrated commentary (contributed by David Greene)
- **GameLayout subtitle support**: Shared game wrapper now accepts an optional subtitle displayed beneath the title

### Changed
- **Blackjack card size**: Player and dealer cards use standard size instead of compact for better readability (contributed by David Greene)
- **Texas Hold'em larger player cards**: Player hole cards now use the large card size for easier viewing (contributed by David Greene)
- **Texas Hold'em touch-friendly raise slider**: Drag-based vertical raise slider with touch support (contributed by David Greene)

## [v2.95.2] - 2026-03-09

### Added
- **Texas Hold'em flop bonus**: +1,000 chips added to pot when the flop shows three of a kind, a run (consecutive ranks), or all same suit (contributed by David Greene)
- **Texas Hold'em J/2 bonus hand**: Winners holding J/2 now earn a 1,000 chip bonus alongside J/J, 2/3, and Q/7 (contributed by David Greene)

### Changed
- **Texas Hold'em raise slider**: Taller vertical slider now spans the full player card area for easier adjustment (contributed by David Greene)

## [v2.95.1] - 2026-03-09

### Added
- **Texas Hold'em bonus hands**: Winners holding J/J, 2/3, or Q/7 earn a 1,000 chip bonus (contributed by David Greene)
- **Texas Hold'em winning card highlights**: Winning 5-card hand highlighted with blue ring and lifted on both hole cards and community cards (contributed by David Greene)
- **Texas Hold'em vertical raise slider**: Raise slider moved to a vertical orientation beside action buttons, low-to-high bottom-to-top (contributed by David Greene)

### Changed
- **Texas Hold'em smarter AI**: AI uses Sklansky-inspired pre-flop evaluation, flush/straight draw awareness, pot odds, occasional slow-plays and bluffs (contributed by David Greene)
- **Texas Hold'em auto all-in**: AI goes all-in after 3+ re-raises in a single betting round (contributed by David Greene)
- **Mini card layout**: Small opponent cards in Texas Hold'em now show only rank + suit centered for better readability at small sizes

## [v2.95.0] - 2026-03-08

### Added
- **Speed card game**: Real-time 2-player race to empty your hand — play cards ±1 rank on center piles (contributed by Shantina Jackson-Romero)
- **Spoons card game**: 3-player grab game — collect 4-of-a-kind and race to grab a spoon before opponents (contributed by Shantina Jackson-Romero)
- **Card back branding**: Neon blue truck logo overlay on all playing card backs
- **Subcategory subgrouping**: Games hub "All" view now groups card games by subcategory (Casino, Classic, Rummy, etc.)

### Changed
- **Texas Hold'em betting rounds**: Fixed community cards dealing — flop, turn, and river now each require a full betting round before advancing (contributed by David Greene)
- **Texas Hold'em blind display**: Small blind and big blind badges shown on each player, rotating correctly between hands (contributed by David Greene)
- **Texas Hold'em AI pacing**: AI opponents take 2 seconds per decision with visible action text so players can follow the action (contributed by David Greene)
- **Texas Hold'em blind levels**: Blinds double every 10 minutes (10/20 → 20/40 → 40/80, etc.) for tournament-style pressure (contributed by David Greene)
- **Texas Hold'em new game**: Added always-visible New Game button to restart the tournament at any time (contributed by David Greene)
- **Card size standardization**: All 16 card games now use shared size constants from PlayingCard.tsx — no more per-game hardcoded sizes
- **Game category pills alphabetized**: Category and subcategory filter pills sorted alphabetically

## [v2.94.2] - 2026-03-08

### Fixed
- **News/video page 503 error**: SQL retention filter used PostgreSQL-only syntax that crashed at runtime; now uses dialect-aware approach
- **Changelog version history**: Commits were incorrectly attributed to the wrong version; fixed parsing logic
- **Order reconciliation**: API fetch limit now scales with number of active products instead of a fixed 200

### Added
- **News pagination tests**: Unit tests for `get_articles_for_user` covering retention filtering, pagination, and page_size=0

## [v2.94.1] - 2026-03-08

### Changed
- **Performance optimizations across backend and frontend**: Reduced database queries, API calls, and computation complexity in 16 modules
- **Order reconciliation**: Single API call to check all products instead of one call per product
- **Coin review service**: Batch database lookup instead of per-coin individual queries
- **News/video feeds**: Retention filtering and pagination now handled in SQL instead of Python
- **Volume analysis**: Concurrent API calls for market stats instead of serial fetching
- **Grid order cancellation**: Single batch cancel API call instead of individual cancels per order
- **Trade stats and PnL**: SQL aggregation instead of loading all closed positions into memory
- **Dashboard win rate**: SQL count instead of materializing all positions
- **Changelog cache**: Single git subprocess instead of two per version tag
- **Frontend indicators**: O(N) running sums and monotonic deques replace O(N×P) slice operations for SMA, Bollinger Bands, and Stochastic calculations
- **Bot detail queries**: SQL COUNT replaces loading all positions; clone name check uses single LIKE query
- **Report bulk delete**: Single SQL DELETE instead of per-row deletion loop
- **Candle cache**: Evicts data for inactive trading pairs to bound memory usage

## [v2.94.0] - 2026-03-08

### Changed
- **Portfolio holdings table**: "Avail" and "Hold" columns replaced with **"Free"** (balance not in any deal) and **"In Deals"** (amount tied up in active bot positions). Balance column remains unchanged as the total
- **Portfolio Management allocation bar chart**: Fixed invisible segments — colors are now visible instead of showing only a percentage number

### Fixed
- **Rebalance status endpoint**: 0% allocation targets displayed as defaults (34/33/33) due to same `or` falsy-zero bug fixed in v2.93.1

## [v2.93.1] - 2026-03-08

### Fixed
- **Rebalancer ignored 0% allocation targets**: Setting a currency target to 0% was silently treated as the default (34% USD, 33% BTC, 33% ETH) due to Python's `or` operator treating `0.0` as falsy. Now correctly uses `is not None` checks for all target percentages, drift threshold, and minimum trade size

## [v2.93.0] - 2026-03-08

### Added
- **USD↔USDC conversion for rebalancing**: Uses Coinbase's 1:1 convert endpoint instead of market orders (no spread, no fees). Deposited USD now flows directly to USDC allocations in a single rebalance cycle
- **Paper trading convert support**: Paper accounts simulate USD↔USDC conversions with instant 1:1 balance swaps

### Changed
- **USD is now a valid donor for USDC reserves**: USD can top up USDC minimum balances directly via conversion, no longer stuck or routing through BTC/ETH

## [v2.92.4] - 2026-03-08

### Changed
- **Portfolio Management cache survives page reloads**: Settings are now persisted in sessionStorage so refreshing the page shows data instantly without re-fetching

## [v2.92.3] - 2026-03-08

### Fixed
- **Dust sweep shows success and failure feedback**: Sweep results now clearly report which coins were sold and which failed (with reason), instead of silently dropping failures

## [v2.92.2] - 2026-03-08

### Fixed
- **Dust sweep now works on live accounts**: Fixed "Insufficient balance" errors by properly formatting sell amounts with correct product precision and a small safety margin

### Changed
- **Portfolio Management loads instantly**: Settings are cached so navigating away and back shows data immediately instead of re-fetching every time
- **Loading spinner**: Shows a spinner while portfolio settings are loading on first visit
- **Dust sweep section remembers state**: Collapse/expand preference is saved per account in the browser; defaults to expanded when dust sweep is enabled

## [v2.92.0] - 2026-03-08

### Added
- **Dust sweeper**: Automatically sells non-target altcoin dust (ADA, SOL, UNI, etc.) into the most underweight portfolio currency to help rebalancing
- **Position-aware sweeping**: Coins locked in active bot deals are excluded from dust sweeps — only truly free balances are swept
- **Monthly auto-sweep**: Optional toggle to sweep dust automatically every 30 days
- **On-demand sweep**: "Sweep Now" button in the Portfolio Management panel for immediate dust cleanup
- **Configurable threshold**: Set a minimum USD value for dust positions to avoid sweeping trivially small amounts (default $5)
- **RBAC-controlled**: Observers can view dust positions but only users with write access can execute sweeps

## [v2.91.2] - 2026-03-08

### Fixed
- **Portfolio allocation loads automatically**: Current allocation percentages now display on page load for accounts with rebalancing enabled, instead of requiring a manual Refresh click

## [v2.91.1] - 2026-03-08

### Fixed
- **Portfolio rebalancing now works for paper trading accounts**: Current allocation display reads simulated balances instead of requiring live exchange credentials
- **Settings sections no longer hidden by paper trading mode**: RBAC is now the sole mechanism controlling feature visibility — Portfolio Management and Accounts Management are visible to all users with appropriate permissions

## [v2.91.0] - 2026-03-08

### Added
- **USDC portfolio rebalancing**: USDC is now a 4th rebalanceable asset alongside USD, BTC, and ETH with its own target allocation percentage
- **Minimum balance reserves**: Set a floor per currency (e.g., keep at least $500 USDC for debit card spending) — the rebalancer will top up from other currencies proportionally if a balance falls below its reserve
- **Unified Portfolio Management settings**: Auto-Buy BTC and Portfolio Rebalancing are now grouped together in a single settings card with a clear mode selector

### Changed
- **Auto-Buy BTC and Portfolio Rebalancing are now mutually exclusive**: Enabling one automatically disables the other to prevent conflicting trade loops

## [v2.90.9] - 2026-03-08

### Changed
- **Dino Runner rhythm mode — beat-locked timing** (inspired by Alexa Adams, who heard what the rest of us were only seeing): Obstacles now arrive exactly on musical beats using frame-based countdown locked to the BPM grid, not pixel distances that drift with speed changes
- **Dino Runner rhythm energy matching**: Obstacle phrases now mirror the music's intensity — gentle quarter-note patterns when only drums and bass are playing, rapid double-time sequences when the full band kicks in
- **Dino Runner ground specks**: Particles re-enter at random positions instead of wrapping to fixed spots, eliminating the repeating pattern

## [v2.90.8] - 2026-03-08

### Changed
- **Dino Runner rhythm mode reimagined** (Alexa Adams): Obstacles now arrive in musical phrase patterns — call-and-response, quick-quick-steady, triple hits with breathers — instead of random spacing, creating a true rhythm game feel
- **Dino Runner AI improved for rhythm mode**: Auto-play AI now handles rapid obstacle sequences much better with extended look-ahead and smarter landing-zone planning

## [v2.90.7] - 2026-03-07

### Changed
- **Dino Runner ground detail**: Ground specks now move with parallax across 3 depth layers — bright surface highlights and deeper dirt particles create a richer scrolling ground effect

## [v2.90.6] - 2026-03-07

### Fixed
- **Dino Runner seamless terrain**: Parallax scrolling landscape no longer has abrupt visual cuts — terrain layers now tile seamlessly using whole-cycle wave frequencies

## [v2.90.5] - 2026-03-07

### Added
- **Dino Runner variable-height jump on mobile**: Hold your finger down to jump higher, quick tap for a short hop — matches keyboard spacebar behavior

## [v2.90.4] - 2026-03-07

### Fixed
- **Dino Runner mobile controls**: Tap to jump and swipe-down to duck both work correctly — quick taps jump immediately, swipe-down ducks without triggering a jump

## [v2.90.3] - 2026-03-07

### Fixed
- **Dino Runner mobile duck**: Swiping down on mobile now correctly ducks instead of jumping — touch input waits briefly to detect swipe direction before committing to a jump

## [v2.90.2] - 2026-03-07

### Fixed
- **Live version reporting**: Backend now reports the current git tag without requiring a restart — frontend-only deploys via `./bot.sh build` immediately trigger the "new version" toast
- **Blank page after deploy**: Navigating to an unvisited page after a deploy no longer shows a blank page — stale chunk references now auto-reload

## [v2.90.1] - 2026-03-07

### Added
- **Dino Runner ground particles**: 3 layers of pixel dirt particles scroll beneath the ground line with parallax depth — surface particles match ground speed, deeper layers move progressively faster

## [v2.90.0] - 2026-03-07

### Added
- **Game state persistence**: All puzzle and board games now preserve state when navigating away and back — Nonogram, Sudoku, Minesweeper, Connect Four, Tic-Tac-Toe, 2048, Ultimate Tic-Tac-Toe, Hangman, Mahjong, Wordle, and Snake settings

### Fixed
- **Portfolio allocation double-counting**: ETH (or BTC) held as base currency in positions for other markets was counted in both the position's quote aggregate and the free balance aggregate — now correctly deducted to prevent inflated allocation percentages

## [v2.89.5] - 2026-03-07

### Added
- **Allocation charts**: Current allocation display now offers pie chart and stacked bar views — toggle between them to compare current vs target allocations visually

## [v2.89.4] - 2026-03-07

### Fixed
- **Rebalance allocation scoping**: Current allocation now correctly shows only the selected account's positions — was previously summing positions from all accounts including paper trading, inflating the reported value

## [v2.89.2] - 2026-03-07

### Added
- **Min trade size setting**: Configurable minimum trade size (1-25% of portfolio) in rebalance settings — prevents micro-trades that barely move the allocation needle

### Changed
- **Trade sizing**: Sells are now capped to available free balance — never tries to sell more than you have, eliminating failed order errors
- **Trade failure logging**: Downgraded from error to warning — expected when free capital is limited, not a system failure

### Fixed
- **Rebalance allocation display**: Current allocation now correctly shows aggregate portfolio value (free balance + open position values per currency) instead of showing 0% for all currencies
- **Rebalance monitor**: Drift detection uses aggregate allocation; trades execute against free balances only

## [v2.89.0] - 2026-03-07

### Added
- **Portfolio rebalancing**: Set target allocation percentages for USD, BTC, and ETH per exchange account — system automatically rebalances free capital when drift exceeds configurable threshold
- **Rebalance settings UI**: Per-account linked sliders (always sum to 100%), drift threshold control, check interval selection, and live allocation status display in Settings
- **Rebalance status endpoint**: View current vs target allocation percentages and total free capital value

### Fixed
- **Bot budget calculation**: USD bots no longer see BTC/ETH balances as part of their budget — now correctly uses only free quote currency plus open position values in that currency's pairs

## [v2.88.0] - 2026-03-07

### Added
- **Procedural music engine**: Every game now has unique synthesized background music with adaptive BPM, intensity layers, and ambient weather effects — all generated in real-time via Web Audio API
- **Procedural SFX system**: 53 sound effect recipes across 8 categories (UI, cards, board pieces, tonal feedback, arcade, word games, ambient, and game-over jingles) with natural variation
- **Music toggle control**: Per-game mute button with persistent preference for both music and SFX
- **Smooth game-over transitions**: Music fades out over 800ms, game-over jingle plays (win/lose/draw), and the modal animates in with backdrop fade + card scale-in
- **Game hub categories**: Games are now organized into categories (Card, Board, Puzzle, Arcade, Word) with filter pills for easier browsing

### Changed
- Game-over modal now orchestrates audio transitions centrally — individual games no longer manage music stop/start on game end

## [v2.87.0] - 2026-03-04

### Added
- **Dino Runner game**: Pixel-art endless runner with variable-height jumping, ducking, day/night cycle, progressive speed, pterodactyls, and high score tracking — 43 engine tests included

## [v2.86.0] - 2026-03-04

### Added
- **8 new card games**: War, Go Fish, Rummy 500, Cribbage, Euchre, Texas Hold'em, Bridge, and Canasta — each with full rule implementations, AI opponents, and test coverage
- **Card game subcategories**: Card games are now organized into Trick-Taking, Rummy, Casino, Solitaire, and Classic subcategories with filter pills
- **22 new regression tests**: Coverage for dust close profit calculation, NULL profit_quote fallback, signal processor dust close handling, login resilience under DB lock, currency label in order validation, and datetime timezone parsing

### Fixed
- **Dust close positions now calculate actual profit**: Positions too small to sell (dust) are now closed with accurate profit at current price instead of being written off at -100%
- **Signal processor distinguishes dust closes from limit orders**: When a sell returns no trade, the system now checks if the position was dust-closed vs. a limit order pending
- **NULL profit_quote fallback for USD pairs**: Realized PnL stats now fall back to profit_usd when profit_quote is NULL on USD-like pairs, fixing mismatches between per-quote and overall totals
- **Win rate display shows breakevens**: Stats panel now shows breakeven count (e.g., "56W / 0L / 1B") so the math adds up with total trades
- **Chart markers skip sub-penny trades**: Trades with less than $0.01 profit/loss no longer show misleading win/loss arrows on the account value chart
- **Playing card bottom-right position**: The inverted rank/suit on playing cards now correctly appears on the right side

## [v2.85.0] - 2026-03-04

### Added
- **Chess threefold repetition draw**: Repeated positions are now tracked and the game correctly ends in a draw after three occurrences of the same position
- **Sudoku unique solution enforcement**: Generated puzzles are now guaranteed to have exactly one solution across all difficulty levels
- **Spades blind nil bidding**: Players can now bid blind nil for higher stakes (+/-200 instead of +/-100)

### Fixed
- **Gin Rummy knock skipping discard**: Knocking now correctly discards the worst deadwood card first (matching AI behavior) instead of resolving with 11 cards
- **Gin Rummy knock button accuracy**: The "Knock" option now correctly evaluates whether discarding the worst card brings deadwood to 10 or below
- **Card sizing in Spades, Hearts, Crazy Eights, and Gin Rummy**: Face-up cards now use consistent dimensions matching Solitaire, fixing suit/rank content overflow on smaller cards

## [v2.84.11] - 2026-03-04

### Fixed
- **Backgammon click targeting**: Moving to a point that already has your checkers no longer re-selects it as a source — the move executes correctly
- **Backgammon dice obligation rules**: Must now use both dice if possible; if only one can be played, must use the larger die (standard backgammon rules)

## [v2.84.10] - 2026-03-04

### Fixed
- **Negative cache for delisted product 404s**: Price lookups for delisted coins (e.g., TON-BTC, PNG-BTC) that return 404 are now cached for 5 minutes, eliminating ~68 redundant API calls per 15-minute cycle and reducing log noise

## [v2.84.9] - 2026-03-04

### Fixed
- **Suppressed "Future exception was never retrieved" asyncio warnings**: Single-flight cache futures for failed price fetches (delisted coins returning 404) now properly mark exceptions as handled when no concurrent waiters exist

## [v2.84.8] - 2026-03-04

### Changed
- **Remaining 97 print() calls converted to structured logging**: Cleaned up phase_conditions (13), auto_buy_monitor (19), batch_analyzer (2), and main.py (63) — all hot-path and startup console output now routes through Python logging with proper severity levels
- **Transfer categorization reduced from O(N²) to O(N)**: Replaced list membership check (`if tr not in staking`) with single-pass partition in report AI service
- **Blacklist global+user query merged into single SELECT**: Combined two sequential blacklist queries into one using OR condition
- **Seasonality settings fetched in single query**: Added batch settings helper to retrieve multiple config keys in one WHERE IN query instead of sequential lookups
- **News content seen-status uses bulk insert**: Replaced serial db.add() loop with db.add_all() batch for marking content as seen
- **Frontend .find() lookups replaced with O(1) Maps**: Pre-computed bot/strategy/account lookup Maps via useMemo in ClosedPositions, Positions, Bots, and PairSelector — eliminates O(N) linear scans per render/filter iteration

## [v2.84.7] - 2026-03-04

### Changed
- **Trading engine hot loop 50+ print() calls eliminated**: Converted all console print statements to structured logger.debug() calls across the monitor, signal processor, and pair processor — removes unnecessary I/O from every bot cycle
- **Blacklist check uses single query**: Merged two sequential blacklist database queries (user-specific + global) into one combined OR query per trading pair
- **Open position count threaded through call chain**: Position count computed once per bot cycle and passed through instead of re-querying the database for each trading pair
- **Safety order prices computed in O(1)**: Replaced iterative loop with closed-form geometric series formula for safety order deviation calculation
- **Indicator calculation avoids redundant recomputation**: Sell-side checks reuse indicators already computed during buy analysis; recursive previous-period calculation skipped when monitor cache is available
- **Strategy instances cached per config snapshot**: Reuses strategy objects when position config matches bot config instead of reinstantiating per position
- **Account snapshot prices fetched in parallel**: Serial per-position price API calls replaced with deduplicated asyncio.gather() batch fetch
- **Bot statistics computed in single pass**: Merged 6 separate iterations over closed positions into one loop computing all PnL, win rate, and capital metrics
- **Transfer duplicate check uses bulk query**: Replaced per-transfer SELECT with single WHERE IN batch lookup
- **Order reconciliation uses bulk queries**: Replaced per-product-group trade/pending-order queries with two batch WHERE IN queries
- **Balance lookup uses cache by default**: get_balance() no longer forces a fresh API call on every invocation — uses cached accounts with opt-in refresh
- **Sell-all endpoint fetches prices in parallel**: Deduplicated product IDs and batch-fetched via asyncio.gather() before sell loop
- **Frontend components memoized**: Added useMemo/useCallback across Positions, Portfolio, Bots, Charts, News, and Reports pages — prevents unnecessary recalculations on every render
- **Polling intervals reduced**: AI sentiment polling increased from 30s to 120s; portfolio polling increased from 30s to 60s
- **Stochastic %D avoids redundant window computation**: Reuses already-computed K value for the final iteration instead of recalculating max/min over the same window

### Fixed
- **Flaky indicator log test**: Fixed test isolation issue where async DB session leaked across event loops in test suite
- **Account snapshot test missing mock**: Added explicit get_current_price mock to prevent MagicMock arithmetic contaminating snapshot values
- **Trend chart PNG test wrong import path**: Updated import after function moved from html_builder to chart_renderer module

## [v2.84.6] - 2026-03-04

### Changed
- **MACD indicator calculation 10x faster**: Replaced O(n²) nested EMA recomputation with incremental single-pass O(n) algorithm — identical results, dramatically less CPU work per bot cycle
- **Database queries optimized**: Added 5 composite indexes on hot-path columns (positions, trades, bots) and replaced 6 N+1 query patterns with batch aggregation queries — fewer round-trips to PostgreSQL per API call
- **Order statistics use SQL aggregation**: Stats endpoint now computes counts in the database instead of loading all rows into Python
- **Signal processor budget check uses SUM query**: Open position budget calculation now runs a single SQL SUM instead of loading all position objects
- **Duplicate database query eliminated**: Multi-bot monitor was running the same open-positions query twice per cycle — removed the redundant call
- **Dashboard and Closed Positions pages render faster**: Memoized all derived values, wrapped list components in React.memo, and reduced closed-positions polling from 5s to 60s (data doesn't change that frequently)
- **React context re-renders reduced**: Auth, Account, and Notification context values are now memoized, preventing unnecessary re-renders of the entire component tree on every state change
- **TTS playback no longer triggers 4Hz re-renders**: Removed high-frequency currentTime/duration from ArticleReader context dependencies — playback progress updates no longer cascade through the whole app
- **Grid percentile lookup uses binary search**: Replaced linear scan with bisect for O(log n) percentile bucket finding
- **Report generation pre-groups data**: Win rate and transfer calculations now use single-pass dictionary grouping instead of nested loops

## [v2.84.5] - 2026-03-03

### Fixed
- **Misleading order validation error messages**: Failed order errors showed "BTC" as the currency even for USD pairs (e.g., "0.038 BTC is below minimum 1 BTC for IOTX-USD"). Coinbase API returns `quote_currency_id`/`base_currency_id` but validation was reading the non-existent `quote_currency` key and defaulting to "BTC". Now reads the correct API field with proper fallback
- **Missing currency labels in fallback validation**: When product API lookup fails entirely, the fallback defaults now include correct currency labels derived from the product ID instead of omitting them

## [v2.84.4] - 2026-03-03

### Fixed
- **502 errors on History page preferences endpoint**: The nginx `location /api/auth/preferences/` block was pointing to the Vite dev server (port 5173) instead of the backend (port 8100), causing persistent 502 Bad Gateway in prod mode. The `bot.sh` mode switch now normalizes all `/api/` location blocks to the backend port on every switch, preventing this class of bug

## [v2.84.3] - 2026-03-03

### Fixed
- **News/video/metrics loading after PostgreSQL migration**: Fixed timezone-aware vs naive datetime mismatches that broke all cache expiry checks and content refresh after migrating to PostgreSQL. Standardized all datetime operations to naive UTC across 6 backend files
- **Stale timezone-aware cache files**: Old JSON cache files (news, video, market metrics) contained timezone-aware timestamps from pre-migration code. Cache loaders now strip timezone info when parsing, preventing "can't subtract offset-naive and offset-aware datetimes" crashes
- **Demo account snapshot accuracy**: Corrected March 1st and 2nd snapshots for all three demo paper trading accounts where price-fetch failures during snapshot capture caused account values to be underreported

## [v2.84.0] - 2026-03-03

### Added
- **PostgreSQL database backend**: Migrated production from SQLite to PostgreSQL, eliminating all "database is locked" errors from concurrent bot operations. SQLite's single-writer lock was causing ~18 lock errors/min with 23 active bots — PostgreSQL's MVCC handles concurrent writes natively
- **Dual database support in setup wizard**: New installs can choose between SQLite (simple, default) or PostgreSQL (recommended for production) during setup
- **SQLite-to-PostgreSQL migration script**: One-command data migration (`scripts/migrate_sqlite_to_postgres.py`) transfers all tables with row count verification
- **Dual-mode migration helpers**: New `migrations/db_utils.py` provides `column_exists()` and `safe_add_column()` for both SQLite and PostgreSQL, enabling future migrations to work with either backend

### Changed
- **Database engine configuration**: PostgreSQL connections use pooling (`pool_size=5, max_overflow=3`) tuned for t2.micro; SQLite retains single-threaded mode
- **Balance and coin review queries**: Replaced raw `sqlite3.connect()` calls with SQLAlchemy sync engine helper for database-agnostic operation
- **News retention filtering**: Per-user retention days now computed in Python instead of SQLite-specific `datetime()` functions, making it portable across databases
- **Content seen/unseen tracking**: Replaced SQLite-dialect `INSERT OR IGNORE` with check-then-insert pattern for cross-database compatibility

### Fixed
- **LodeRunner game crash from corrupted save state**: Game crashed with "Cannot read properties of undefined" when localStorage contained stale/incomplete saved state missing required array fields — now validates all required arrays exist before loading, and clears corrupted saves automatically
- **PostgreSQL JSON DISTINCT error**: Fixed "could not identify an equality operator for type json" when querying inactive bots with open positions by using ID subquery instead of full-model DISTINCT

## [v2.83.1] - 2026-03-03

### Fixed
- **Paper trade execution failures from DB lock cascade**: Indicator log writes now use an isolated database session, so a "database is locked" error on diagnostic logging can no longer poison the trading session and kill subsequent trade execution
- **Redundant mid-cycle DB commit removed**: Eliminated an unnecessary commit per open position per cycle that was competing for SQLite's write lock

## [v2.83.0] - 2026-03-02

### Added
- **Paper trading slippage simulation**: Paper trade fills now walk the real order book (VWAP) instead of using mid-price, producing realistic fill prices that account for spread and depth — toggle per bot in Slippage Guard settings
- **"Simulate Slippage" parameter**: New paper-trading-only toggle in bot config; enabled by default for all paper bots via migration
- **Last-seen badge counts in user profile**: Closed/failed position badge counts are now returned in the user profile response, eliminating a separate API call on every page load

### Changed
- **Paper portfolio valuation**: Altcoin prices now fetched as USD pairs first (with BTC fallback), improving accuracy for coins with direct USD markets
- **Account snapshot service**: USD/BTC portion calculation simplified — everything non-BTC is now the USD portion, avoiding double-counting from open positions

### Fixed
- **SQLite "database is locked" errors**: Indicator log writes reduced ~80-85% by skipping non-actionable evaluations (no signal fired, no open position) — the common case that was generating thousands of unnecessary commits per cycle

## [v2.82.10] - 2026-03-02

### Fixed
- **Dashboard chart blank after switching users**: Stale account ID in localStorage caused chart to show "No historical data" when logging in as a different user — now validates stored account belongs to current user and re-selects default if not
- **Logout clears account selection**: Prevents stale account ID from carrying over between user sessions

## [v2.82.9] - 2026-03-02

### Fixed
- **Login crash under DB contention**: Login failed with 500 when SQLite was busy because ORM attributes expired after rollback, triggering MissingGreenlet errors — now all user data is resolved before any writes
- **Demo user Dashboard chart blank**: Chart showed "No historical data available yet" because login/API requests were crashing under DB contention (same root cause as above)

## [v2.82.8] - 2026-03-02

### Added
- **All 150 classic Lode Runner levels**: Complete set of original Apple II (1983) levels, up from 10

### Fixed
- **Dig input sometimes requires double-press**: Dig key press was being consumed even when the player was mid-step or falling, so the input was lost before the engine could process it — now buffered until aligned

## [v2.82.7] - 2026-03-02

### Added
- **Classic Lode Runner levels**: Replaced custom levels with authentic Apple II (1983) levels 1-10 with original layouts, including trap bricks and escape ladders
- **Trap brick tile**: New tile type that looks like a normal brick but entities fall through — faithful to the original game's false brick mechanic
- **Post-respawn invincibility**: Player gets 2 seconds of invincibility after dying (with blink effect) instead of instant game over

### Fixed
- **Lode Runner guard bar pathing**: Guards can now drop from monkey bars instead of getting stuck when hanging
- **Lode Runner diagonal guard fall**: Guards now fall vertically like the player instead of moving diagonally during pathfinding
- **Dust position sell failure**: Positions where the sell amount rounds to zero (e.g., missing paper balance) are now closed gracefully as dust instead of sending a zero-amount order to the exchange

## [v2.82.6] - 2026-03-02

### Fixed
- **Dashboard chart missing for paper trading accounts**: Account value chart was querying before the selected account loaded, causing paper trading accounts to show "No historical data available yet" despite having snapshots

## [v2.82.5] - 2026-03-02

### Fixed
- **Login crash under database contention**: Fixed crash where login would fail completely when SQLite is locked — user attributes are now pre-loaded before any database write, so login succeeds even if the last-login timestamp update fails

## [v2.82.4] - 2026-03-02

### Changed
- **Lode Runner guard AI**: Guards now use BFS pathfinding to navigate across platforms, ladders, and bars to reach the player — no more standing directly above without pursuing
- **Lode Runner guard speed**: Guards are slower (55 px/s vs player's 100 px/s) for better gameplay balance
- **Lode Runner escape ladder**: Only a single hidden ladder column at the escape route instead of the entire top row

### Fixed
- **Lode Runner player in holes**: Player passes through open brick holes freely and only dies if caught when the brick fully regenerates — not trapped like enemies
- **Lode Runner guard gold drop**: Guards now drop carried gold above the hole immediately when trapped, not only when killed by brick regeneration

## [v2.82.2] - 2026-03-02

### Fixed
- **Lode Runner bar position**: Raised monkey bar line to top of cell so player hands align correctly when hanging
- **Lode Runner escape ladder**: Hidden escape ladders now extend down from row 0 through column 2 to connect with the topmost reachable platform — previously unreachable from any level

## [v2.82.1] - 2026-03-02

### Fixed
- **Login error on database contention**: Fixed PendingRollbackError crash when updating last_login_at during SQLite lock — login now succeeds gracefully even under heavy write load

## [v2.82.0] - 2026-03-02

### Added
- **Skip stable/pegged pairs**: New bot setting to automatically skip stablecoin pairs (USDC-USD, DAI-USD) and wrapped token pairs (WBTC-BTC, CBETH-ETH) that rarely move in price — enabled by default
- **Dynamic stable pair detection**: Daily background job analyzes trading pair prices to automatically detect new stablecoins and pegged assets, logging discoveries for review
- **Lode Runner dig projectile**: Visible yellow beam from player's hand to target brick during digging, with gradual brick dissolution effect
- **Lode Runner game state persistence**: Game progress auto-saves and restores when navigating away and back
- **Lode Runner drop from bar**: Press down while hanging on a bar to drop to the cell below
- **Lode Runner escape ladder**: Player can now reach hidden escape ladders from the row below (grab from underneath)

### Changed
- **Lode Runner sprite polish**: Running sprites now lean into their direction (C64 style), idle hanging sprites hold still, feet touch ground, brick refill time increased from 0.6s to 1.5s

### Fixed
- **Trading category filter**: Bot buy decisions now use the bot's own allowed categories instead of global settings, preventing questionable coins from slipping through
- **Missing MEME category**: Coins tagged as [MEME] are now properly categorized instead of defaulting to BLACKLISTED
- **Auto-add pairs ignoring categories**: New pairs added by the daily sync now respect the bot's allowed category and stable pair filters
- **SQLite lock retries**: Paper trading balance saves now use exponential backoff with jitter (5 attempts) to better handle write contention

## [v2.81.0] - 2026-03-02

### Added
- **Lode Runner C64 brick visuals**: Bricks now render with classic C64-style offset brick pattern with mortar lines and highlights
- **Lode Runner dig blast effect**: Digging a brick shows a spark/zap animation at the dig site
- **Lode Runner brick refill animation**: Bricks refill with a V-shaped stepped pixel-art pattern instead of a flat slide-up
- **Lode Runner falling sprites**: Player and guard fall sprites now show arms raised above head, matching classic arcade pose

### Fixed
- **Paper trading bot can't sell**: Fixed greenlet_spawn error that prevented paper trading bots from executing sell orders — balance operations now use fresh database sessions instead of the shared session from initialization
- **Lode Runner levels**: Fixed row-length inconsistencies across all 10 levels (padded/trimmed to exactly 28 columns), fixed unreachable gold in Levels 1 and 2

## [v2.80.1] - 2026-03-02

### Fixed
- **Lode Runner edge running**: Player and guards can now run off platform edges and fall, matching classic Lode Runner behavior — entities finish their horizontal step before gravity kicks in
- **SQLite lock storms**: Indicator log writes now batch into a single commit instead of committing individually, dramatically reducing "database is locked" errors during bot scan cycles
- **SQLite busy timeout**: Increased from 15s to 30s and enabled synchronous=NORMAL for WAL mode to further reduce write contention

## [v2.80.0] - 2026-03-02

### Added
- **Lode Runner C64 sprites**: Player and guard sprites replaced with classic C64-style pixel-art with animation sequences (running, climbing, hanging, falling, digging)

### Fixed
- **Lode Runner movement**: Player can now climb ladders and step onto platforms above — ladders extend through brick floors matching classic arcade behavior
- **Positions page stale data**: Switching between demo users no longer shows the previous user's overall stats — React Query cache now clears on logout

## [v2.79.0] - 2026-03-02

### Added
- **Lode Runner**: Classic puzzle-platformer with 10 hand-crafted levels — collect all gold, dig holes to trap guards, then escape via hidden ladders at the top
- **Centipede engine improvements**: Smoother grid-stepping movement for centipede chains

## [v2.78.0] - 2026-03-02

### Added
- **Centipede**: Classic arcade shooter — blast a centipede winding through mushroom fields, dodge spiders, level up as speed increases
- **Space Invaders**: Defend Earth from 5 rows of marching aliens with destructible bunkers, UFO fly-overs, and escalating waves

### Fixed
- **Plinko double-drop on mobile**: Tapping on a phone no longer drops 2 balls — replaced separate click/touch handlers with a single pointer event handler

## [v2.77.0] - 2026-03-02

### Added
- **7 new card games**: Blackjack, Video Poker, Hearts, Spades, Crazy Eights, Gin Rummy, and Freecell join the Games Hub with full AI opponents, game state persistence, and undo support
- **Cards category filter**: New "Cards" category in the Games Hub groups all 8 card games (including Solitaire) for easy discovery
- **Shared card infrastructure**: Reusable card rendering components and deck utilities power all card games with consistent visuals
- **24 new Nonogram puzzles**: Expanded from 11 to 35 total puzzles across all difficulty sizes (5x5, 10x10, 15x15)

### Fixed
- **Portfolio balances update faster**: Reduced backend cache TTL from 60s to 25s so portfolio data refreshes reliably on each 30-second poll cycle
- **"In Grids" column header alignment**: The header in the Positions balances table is now right-aligned to match the other column headers

## [v2.76.19] - 2026-03-02

### Fixed
- **Successful logins no longer count toward rate limit**: Only failed login attempts (wrong email/password) are recorded. Logging in and out of multiple accounts from the same IP no longer triggers a 429 lockout

## [v2.76.18] - 2026-03-02

### Fixed
- **Login no longer fails when bots are writing to the database**: The `last_login_at` update and session creation are now non-blocking — if SQLite is locked by bot activity, login still succeeds
- **Demo account no longer gets rate-limited across multiple visitors**: Per-username rate limiting is now skipped for Observers group (shared demo accounts), using RBAC group membership instead of hardcoded username checks. Per-IP rate limiting still applies

### Added
- **Account value chart shows live current value**: The "Account Value Over Time" chart now appends a real-time data point for today using the current portfolio value, so the chart extends to "right now" instead of ending at the last midnight snapshot

## [v2.76.17] - 2026-03-02

### Fixed
- **Reduced login failures after restart**: Bots now stagger their first signal checks over ~8 seconds instead of all firing at once, preventing SQLite lock contention that caused transient 500 errors on login
- **Increased SQLite busy timeout**: Raised from 5s to 15s so queries wait longer for locks instead of failing

## [v2.76.16] - 2026-03-02

### Fixed
- **Paper trading growth goals now show actual values**: Goals linked to paper/demo accounts were always showing $0 current value and "behind target" because the snapshot system excluded paper trading accounts. Goals now use per-account snapshot values so demo accounts see their real balances and profits
- **Goal backfill includes paper account data**: When viewing a goal's trend chart for the first time, the backfill now correctly includes paper account snapshots instead of returning empty data

## [v2.76.15] - 2026-03-02

### Fixed
- **No more 429 errors on History page**: Moved preferences endpoint out of strict auth rate-limit zone (5r/min → 30r/s) and removed redundant 30-second refetch loop
- **Paper trading accounts can now view depth charts and ticker data**: Orderbook and ticker endpoints now fall back gracefully for paper-only accounts instead of returning 503 errors

### Changed
- **Reduced 4 oversized backend files below 1200-line limit**:
  - `signal_processor.py`: Extracted `_record_signal()` helper, moved inline imports to top-level
  - `html_builder.py`: Extracted chart rendering to `chart_renderer.py`
  - `pdf_generator.py`: Extracted PDF chart rendering to `chart_pdf_renderer.py`
  - `indicator_based.py`: Extracted order sizing math to `safety_order_calculator.py`

## [v2.76.14] - 2026-03-02

### Fixed
- **Paper trading bot stats now display**: Bots list page now shows win rate, PnL, and projections for paper-only accounts (demo users). Previously these fields were blank because the stats calculation required a real CEX account
- **Scheduled report emails now deliver**: Fixed missing SES sender email configuration that caused all scheduled report emails to fail silently since the last server migration
- **Cleaned up stale recipient data**: Removed obsolete `level` field from report schedule recipients, replaced with correct `color_scheme` field

## [v2.76.13] - 2026-03-02

### Changed
- **Decomposed report builder god functions**: Broke down 4 oversized report-building functions into focused orchestrators with helpers
  - `_build_expenses_goal_card()`: 484→~40 line orchestrator + 7 helpers
  - `_build_pdf_expense_goal()`: 408→~60 line orchestrator + 4 helpers
  - `_build_summary_prompt()`: 307→~100 line orchestrator + 3 helpers
  - `gather_report_data()`: 254→~88 line orchestrator + 4 helpers
- **Decomposed complex control flow functions**: Extracted focused methods from high-complexity functions
  - `shutdown_event()`: Replaced 10 cancel blocks + 6 monitor stops with loop + `_cancel_task()` helper
  - `_evaluate_single_condition()`: Extracted `_evaluate_crossing()` and `_evaluate_direction_change()` dispatch methods
  - `get_cex_portfolio()`: Extracted 4 helpers for holdings, PnL, balance breakdown, and closed PnL
  - `run_portfolio_conversion()`: Extracted `_sell_currency_with_fallback()` and `_convert_intermediate_currency()`
- **Extracted BudgetSection component**: Split out the 247-line budget configuration section from BotFormModal (1362→1115 lines)

### Fixed
- **Paper trading partial-sell bug**: Fixed stale balance reads in paper trading that caused positions to sell less than they bought, turning profitable trades into losses. The root cause was SQLite WAL transaction snapshot isolation — `get_balance()` now forces a fresh DB read with `expire_all()` before returning balances
- **Retroactively corrected 4 affected paper deals**: Fixed historical P&L data for deals incorrectly recorded as losses due to the stale balance bug

## [v2.76.12] - 2026-03-02

### Changed
- **Extracted strategy parameter definitions**: The 190-line parameter data constant was moved from `indicator_based.py` to its own `indicator_params.py` module, bringing the strategy file under the size limit (1424→1232 lines)
- **Centralized AI provider settings**: Deduplicated AI provider constants and lookup functions that were duplicated between `blacklist_router` and `coin_review_service` into a single source of truth in `settings_service`
- **Moved API key masking to encryption module**: The `mask_api_key` utility (formerly `_mask_key_name`) now lives in `encryption.py` alongside the decrypt/encrypt functions it depends on
- **Fixed TTS hook import direction**: Moved `useTTSSync` from page-specific hooks to shared hooks directory, correcting a context→page import violation

### Fixed
- **4 RBAC tests now pass**: Fixed pre-existing test failures where non-admin permission tests bypassed FastAPI's dependency injection. Tests now properly validate the `require_superuser` security chain

## [v2.76.11] - 2026-03-02

### Changed
- **Split models.py into domain sub-modules**: The 1672-line monolithic models file was reorganized into 5 focused domain modules (auth, trading, content, reporting, system) — all existing imports continue to work unchanged
- **Fixed bull_flag circular import**: Resolved a circular dependency chain (indicators → strategies → indicators) that caused 900+ test collection errors when running the full test suite. The `sys.modules` hack in the test file was removed in favor of a proper lazy import

## [v2.76.10] - 2026-03-02

### Changed
- **Decomposed 4 oversized functions**: Broke down the largest functions in the trading engine and monitoring system into focused, single-responsibility helpers while preserving exact behavior
  - `process_bot_pair()`: 489→104 lines orchestrator + 11 helpers
  - `get_account_portfolio_data()`: 358→~50 lines orchestrator + 5 helpers
  - `process_bot_batch()`: 463→~45 lines orchestrator + 7 helpers
- **Trading engine TradeContext dataclass**: Internal signal processor functions now use a shared `TradeContext` instead of threading 8-13 individual parameters through every call

## [v2.76.9] - 2026-03-01

### Changed
- **Article content extraction moved to service layer**: The 290-line `get_article_content` function (caching, fetching, rate limiting, content extraction) was extracted from news_router into `article_content_service.py`, improving separation of concerns
- **Session service no longer depends on FastAPI**: Session limit checks now raise domain exceptions (`RateLimitError`, `SessionLimitError`) instead of `HTTPException`, properly decoupling the service layer from the web framework
- **Removed duplicate exchange client helper**: `get_coinbase_from_db()` in bot CRUD router was a duplicate of the portfolio_service version — consolidated to single source of truth

## [v2.76.8] - 2026-03-01

### Fixed
- **Auto-calculate bots with percentage-of-base safety orders used 3x the base order**: When `split_budget_across_pairs` was enabled, the pair processor divided `safety_order_percentage` by `max_concurrent_deals`, double-counting the budget split already done per-position. This corrupted the order sizing multiplier (4.0 became 1.3), causing base orders to consume 77% of budget instead of 25%. Only affected bots using `percentage_of_base` safety order type with auto-calculate enabled (e.g., RSI Runner). Fixed 7 open positions with inflated budgets.

## [v2.76.7] - 2026-03-01

### Fixed
- **Logout now properly ends server-side sessions**: The logout request was missing the Authorization header, so the server never received the token needed to end the session. This caused session slots to remain occupied after logout, blocking re-login for demo users with per-IP session limits.

## [v2.76.6] - 2026-03-01

### Fixed
- **PnL breakdown color mismatch**: USD-like currencies in the PnL breakdown now correctly show green for gains and red for losses. Previously, `Math.abs()` stripped the minus sign while the color still reflected the negative value, making losses appear as positive numbers in red. Also fixed dollar-sign placement to show `-$0.92` instead of `$-0.92`.

## [v2.76.5] - 2026-03-01

### Changed
- **Session limit errors show when to retry**: When login is denied due to max sessions (total or per-IP), the error message now tells the user when the earliest session slot will free up (e.g., "A session slot will free up in about 10 minutes").

## [v2.76.4] - 2026-03-01

### Fixed
- **Login error after logout**: Fixed crash when server returns non-JSON error responses (e.g., nginx HTML error pages). All 15 auth error handlers in AuthContext now gracefully handle non-JSON responses instead of throwing "Unexpected token '<'" parse errors.

## [v2.76.3] - 2026-03-01

### Fixed
- **Plinko energy conservation**: Peg collision biases no longer inject energy. Lateral spread now redistributes existing velocity from vertical to horizontal instead of adding a fixed speed floor — slow balls get proportionally small deflections, fast balls get larger ones, but total energy never increases.

## [v2.76.2] - 2026-03-01

### Changed
- **Plinko gravity reduced**: Halved gravitational acceleration so balls fall more slowly and interact with pegs more naturally.

## [v2.76.1] - 2026-03-01

### Fixed
- **Add Account button RBAC**: The "Add Account" button in the account switcher (both empty-state and dropdown) is now disabled for users without `accounts:write` permission.

## [v2.76.0] - 2026-03-01

### Security
- **Portfolio sell endpoint RBAC**: `POST /trading/market-sell` now requires `accounts:write` permission. Previously any authenticated user could execute sell orders.

### Changed
- **Eliminated all hardcoded demo account checks**: Replaced every `isDemoAccount` email-pattern check across the frontend with proper RBAC permission hooks (`usePermission`). Affected: Settings page (password/MFA sections), AI Providers manager (key management buttons).
- **Seasonality toggle uses RBAC**: Backend changed from superuser-only to `settings:write` permission; frontend uses `usePermission` instead of `is_superuser` check.
- **Portfolio sell buttons**: Disabled for users without `accounts:write` permission (visible but grayed out with "Read-only account" tooltip).
- **Auto-buy stablecoin inputs**: All sub-controls (checkboxes, min-value inputs) now properly disabled for read-only users. Previously only the Save button was disabled.
- **Position modals defense-in-depth**: Edit Position Settings and Add Funds modals now accept a `readOnly` prop and hide their submit buttons when the user lacks `positions:write`.

## [v2.75.9] - 2026-03-01

### Fixed
- **MFA setup prompt skipped for demo accounts**: Demo and observer users are no longer shown the MFA encouragement screen on login, since they lack security settings permissions and don't need MFA.

## [v2.75.8] - 2026-03-01

### Added
- **Demo account quick-login buttons**: Login page now shows three demo account buttons (USD Demo, BTC Demo, Both Demo) below the sign-in form for easy one-click access to demo trading accounts.

## [v2.75.7] - 2026-03-01

### Added
- **Session expiry countdown**: A red banner appears 30 seconds before session expiry with a live countdown ("Session expires in 15s — you will be logged out automatically").

### Fixed
- **Game over "Games" button**: Clicking the "Games" button in the game over modal now correctly returns to the games hub instead of redirecting back to the same game.

## [v2.75.6] - 2026-03-01

### Fixed
- **Session cooldown false positives**: Expired sessions were recording `ended_at = now` (cleanup time) instead of `ended_at = expires_at` (actual expiry time). This caused relogin cooldowns to trigger incorrectly — even hours after a session expired, logging in would hit the cooldown because the system thought the session just ended.

## [v2.75.5] - 2026-03-01

### Changed
- **Reports page uses RBAC permissions**: Replaced hardcoded `isDemoAccount` email check with proper `reports:write` and `reports:delete` RBAC permission checks for all create/edit/delete controls.
- **Dashboard bot controls respect RBAC**: Start/Stop buttons on dashboard bot cards are disabled for users without `bots:write` permission.
- **Read-only icons**: Goal and schedule edit buttons show an Eye icon (instead of Pencil) for read-only users.
- **Demo bot max deals**: USD-based demo bots now allow 10 concurrent deals (was 5), matching BTC-based demo bots.

### Fixed
- **History shows only completed trades**: Reverted inclusion of failed positions (which never traded) in the closed positions list — only fully executed trades appear in History now.

## [v2.75.4] - 2026-03-01

### Fixed
- **Paper trading portfolio crash**: Portfolio page returned 500 for demo users with altcoins that lack BTC trading pairs (TON, BAND, HBAR, etc.). Now falls back to USD pair pricing, so all holdings show accurate values.
- **Plinko ball drop animation**: Balls now drop from just off-screen instead of appearing mid-board — a natural gravity-drop entrance.

## [v2.75.0] - 2026-03-01

### Added
- **Read-only bot modal for demo users**: Demo users can now view bot configurations via "View Bot" in the actions menu — all fields visible but disabled, no save/create button.
- **Read-only goal modal for demo users**: Demo users can click goals to view their full configuration in a read-only modal with all fields visible but disabled.
- **Read-only schedule modal for demo users**: Demo users can click schedules to view their full configuration in a read-only modal with all fields visible but disabled.
- **Games navigation persistence**: Navigating away from a game and back to the Games hub automatically resumes the last game you were playing. Explicitly clicking "Back to Games" returns to the hub.

### Changed
- **Plinko bounce physics restored**: Ball drops now use reflection-based bounce physics with Galton rotation (matching the v2.70.5 feel) instead of pure deflection. Minimum speed floors prevent ball death at lower rows while preserving the bell-curve distribution.
- **Coin badge tooltips**: Status badges (Approved, Borderline, etc.) on position cards now use custom CSS tooltips with a 250ms delay instead of the native browser tooltip (~1 second delay). Added support for Meme coin category (purple badge).
- **Session relogin cooldown reduced**: Demo account relogin cooldown reduced from 5 minutes to 1 minute.

## [v2.74.0] - 2026-03-01

### Added
- **Paper Traders role**: New default role for registered users — full trading access but cannot add or manage exchange accounts. Platform is paper-trading entertainment only; only admins and traders can manage real accounts.
- **Auto-assign group on registration**: New users (both admin-created and self-signup) are automatically assigned to the Paper Traders group.
- **Limit close modal view-only mode**: Observers can open the limit close interface to explore pricing, depth charts, and order details, but cannot submit orders. Submit button shows "View Only" when read-only.

### Changed
- **Account management gated by RBAC**: Add Account, Delete, Convert Portfolio, Link Perps, paper trading deposit/withdraw/reset, and auto-buy settings now check `accounts:write` permission instead of just demo account detection. Controls remain visible but disabled for users without permission.
- **Position card read-only for observers**: Notes show as plain text (no edit prompt), market close/cancel/add funds/edit deal/resize budget buttons hidden, while "Close at limit" remains accessible in view-only mode.

### Fixed
- **Bot menu dropdown positioning**: Action menu no longer pins to top of screen when space is tight — now stays near the button and scrolls within available viewport space.

## [v2.73.2] - 2026-03-01

### Fixed
- **Expense items viewable by demo users**: "View Expenses" button now visible on expense goals for demo users (was completely hidden). Opens the expense list in read-only mode — no add, edit, delete, or reorder controls.

## [v2.73.1] - 2026-03-01

### Added
- **Expense-covering goals for demo users**: Each demo account now has a realistic household expense goal with 25% tax withholding — renter lifestyle (demo_usd, 18 items), urban minimalist (demo_btc, 15 items), family household (demo_both, 23 items).
- **Semi-monthly expense schedule**: Each demo user gets a semi-monthly schedule (1st & 15th, MTD) linked to all goals, matching Louis's scheduling pattern.

## [v2.73.0] - 2026-03-01

### Added
- **Session limits system**: Per-group and per-user session policies with configurable timeout, max simultaneous sessions, max sessions per IP, re-login cooldown, and auto-logout. Policies resolve most-restrictive across all user groups with optional per-user overrides.
- **Session limits admin UI**: Group and user session policy editors in the admin panel, with effective policy viewer and active session management (view/force-end).
- **Session limits popup**: Full-screen notice shown after login when session limits are active, listing all applicable restrictions in plain language.
- **Auto-logout timer**: Frontend automatically logs out users when their session expires (if auto_logout is enabled in their policy).
- **Demo login shortcuts**: `/demo_usd`, `/demo_btc`, `/demo_both` URL paths auto-login to the corresponding demo account with full session limits enforcement.
- **Demo user goals and reports**: Each demo account seeded with 2 balance goals, 1 expense goal with items, and 2 report schedules (weekly + monthly) linked to their paper trading accounts.
- **Demo AI provider configuration**: Demo accounts pre-configured with Gemini AI credentials for report generation.
- **Session cleanup job**: Daily background task expires stale sessions and purges old inactive sessions (>30 days).

### Changed
- **Deal/position RBAC**: All 12 position write endpoints (close, force-close, edit settings, resize budget, add funds, notes, limit orders, perps TP/SL) now require `positions:write` permission. Read endpoints unchanged.
- **Account RBAC**: All 6 account write endpoints (create, update, delete, set-default, link-perps, auto-buy settings) and 3 paper trading endpoints (deposit, withdraw, reset) now require `accounts:write` permission.
- **AI provider RBAC**: Create, update, and delete AI credentials now require `settings:write` permission. Demo users see providers read-only.
- **Reports RBAC**: Goal/schedule/expense create/update require `reports:write`, delete operations require `reports:delete`. Demo users see reports read-only.
- **Database maintenance**: Settings page DB maintenance section now restricted to admin-level users (was superuser-only).
- **Demo account lockdown**: Demo users see all features but cannot modify accounts, paper trading balances, AI providers, goals, schedules, or reports. Controls are visible but disabled with appropriate styling.
- **Login error messages**: Session limit errors (max sessions, cooldown) now show user-friendly messages with specific details instead of generic errors.

### Security
- **24 write endpoints gated**: Comprehensive RBAC enforcement across positions, accounts, paper trading, AI credentials, and reports — observers/demo users cannot modify data.
- **Session tracking**: All sessions tracked in database with IP, user agent, and expiry. Stale sessions automatically reclaimed.

## [v2.72.0] - 2026-03-01

### Added
- **Role-based access control (RBAC)**: Full Users → Groups → Roles → Permissions hierarchy replaces the single `is_superuser` flag. Includes 4 built-in groups (System Owners, Administrators, Traders, Observers), 4 roles (super_admin, admin, trader, viewer), and 29 granular permissions.
- **Admin management page**: New `/admin` page with Users, Groups, and Roles tabs for managing RBAC assignments. Admins can enable/disable users, assign group memberships, create custom groups and roles, and configure permission sets.
- **Permission-gated dependencies**: New `require_permission()` and `require_role()` FastAPI dependency factories for endpoint-level access control. Superusers bypass all checks for backward compatibility.
- **Frontend permission hooks**: `usePermission`, `useHasPermission`, and `useIsAdmin` hooks for conditional UI rendering based on RBAC permissions.
- **Admin nav link**: Yellow shield icon in the navigation bar, visible only to users with admin-level permissions.

### Changed
- **Admin endpoint protection**: All 6 blacklist admin endpoints, the user registration endpoint, and template seeding now use `require_superuser` dependency instead of inline checks.
- **Seasonality toggle scope**: Added `scope` parameter (`all` or `own`) to the seasonality toggle endpoint.
- **User login response**: Now includes `groups` and `permissions` arrays resolved from the RBAC chain.
- **Config defaults**: `ses_sender_email` and `frontend_url` default to empty strings instead of hardcoded operator-specific values.

### Fixed
- **Dead code branches**: Removed 4 instances of `current_user.id if current_user else None` (user is always present when authenticated).

### Security
- **MFA enforcement on admin groups**: Users cannot be assigned to groups containing MFA-requiring roles unless they have MFA enabled.
- **System entity protection**: Built-in groups and roles cannot be deleted through the admin interface.

## [v2.71.0] - 2026-02-28

### Added
- **Comprehensive test coverage sweep**: 48+ new test files covering backend monitors, routers, services, indicators, price feeds, news data, and frontend contexts, hooks, and pages. Over 700 new tests total.

### Fixed
- **Bull flag position creation**: Fixed 3 production bugs in `bull_flag_processor.py` — position creation used non-existent `total_quantity` column (now `total_base_acquired`), exit sell orders read wrong field, and invalid `strategy_type` kwarg was passed to Position constructor.
- **Sell executor limit order tests**: Mock exchange was incorrectly detected as paper trading, causing limit sell path to be skipped in tests.
- **API test assertions**: Fixed frontend API test assertions that didn't match actual call signatures for `positionsApi.close`, `reportsApi.getGoals`, and `reportsApi.getSchedules`.

## [v2.70.5] - 2026-02-28

### Added
- **Solitaire hint button**: New "Hint" button highlights the best available move with amber pulse animation. Prioritizes foundation moves, then tableau moves that expose hidden cards, then waste plays. Detects and displays "No more moves available" when the game is stuck.

### Changed
- **Plinko peg alignment**: Classic layout pegs now align with slot positions — bottom row has a peg centered above each slot opening for proper 50/50 deflection. Even vertical spacing between all peg rows including the gap to the slot dividers.
- **Plinko center bias**: Peg collisions now use a Galton board 50/50 coin flip for left vs right deflection with random magnitude (9°–30°), matching the binomial distribution used by real Plinko boards. Balls always deflect meaningfully to one side instead of occasionally going straight through.

## [v2.70.4] - 2026-02-28

### Fixed
- **Plinko Pyramid/Diamond layouts**: Layouts now render correct shapes — pyramid widens from 3 pegs at top to 12 at bottom, diamond narrows at top and bottom with 12 pegs in the middle. Pegs use consistent spacing and centering instead of stretching every row to full width.
- **Solitaire black card text**: Clubs and spades are now dark text on the white card face (was nearly invisible light gray).
- **Solitaire face-down cards**: Tableau face-down cards now render with proper card height instead of collapsing to thin blue lines.

## [v2.70.3] - 2026-02-28

### Fixed
- **Plinko physics**: Peg collisions no longer inject energy into the ball. Randomness now comes from rotating the bounce angle (±15°) rather than adding lateral velocity, so balls always leave a peg slower than they arrived — matching real-world peg board behavior.

## [v2.70.2] - 2026-02-28

### Fixed
- **Plinko board not updating**: Changing the board layout (Classic/Pyramid/Diamond) or risk level now immediately redraws the board instead of waiting for a ball drop.
- **Plinko controls during play**: Risk and Board layout buttons are now disabled while balls are still falling, preventing mid-game configuration changes.

### Changed
- **Plinko bet input**: Replaced preset bet buttons with a freeform number input plus ½×, 2×, and Max multiplier buttons for more flexible betting.

## [v2.70.1] - 2026-02-28

### Fixed
- **Chess piece visibility**: Pieces now use filled glyphs with CSS color and outline — white pieces are bright with a dark edge, black pieces are solid dark with a subtle light edge. Both stand out clearly on light and dark squares.

## [v2.70.0] - 2026-02-28

### Added
- **Chess game**: Full chess implementation with AI opponent (minimax + alpha-beta pruning). Supports all rules including castling, en passant, and pawn promotion. Three difficulty levels with piece-square table evaluation.
- **Solitaire game**: Classic Klondike solitaire with click-to-move, undo, and auto-complete. Seven tableau piles, four foundation piles, stock/waste draw.
- **Memory game**: Card-matching game with CSS 3D flip animations. Three grid sizes (4×3, 4×4, 6×4) across easy/medium/hard difficulties. Move counter and timer.
- **Backgammon game**: Full backgammon vs AI with dice rolling, bar/bearing-off rules, and heuristic AI opponent. Three difficulty levels with pip-count and positional evaluation.
- **Plinko ball-to-ball collision**: Balls now collide with each other using elastic collision physics, adding realistic multi-ball interactions.
- **Plinko slot landing animation**: Winning slot flashes and springs downward when a ball lands, giving satisfying visual feedback.
- **Plinko slot separator pegs**: Pegs now line the borders between slots so balls are cleanly guided into a single slot.

### Changed
- All games now show a visible "New Game" button in the controls bar (previously some only offered restart from the game-over modal).
- Games Hub now includes 17 total games (up from 13).

## [v2.69.0] - 2026-02-28

### Added
- **Checkers game**: Classic checkers vs AI with three difficulty levels (easy/medium/hard), mandatory captures, multi-jump chains, and king promotion. Game state persists across page reloads.
- **Plinko game**: Physics-based arcade game — drop balls through a peg board to land in multiplier slots. Features three risk levels, configurable bets, and balance tracking that persists across sessions.
- **Game state persistence**: New `useGameState` hook saves game progress to localStorage so games survive page reloads and navigation.

## [v2.68.9] - 2026-02-28

### Fixed
- **Mahjong blocked tile visibility**: Blocked (unclickable) tiles now appear subtly shadowed instead of a different yellow color, making it clearer which tiles are free to click.

## [v2.68.3] - 2026-02-28

### Added
- **Mahjong tile theme toggle**: Switch between "Classic" (Unicode/emoji characters with high-contrast colors) and "Kanji" (CJK two-line labels) tile styles using the toggle button in the controls bar.

## [v2.68.2] - 2026-02-28

### Fixed
- **Mahjong tiles more readable**: Replaced hard-to-distinguish Unicode mahjong characters with clear two-line labels (suit symbol + number) color-coded by suit. Winds, dragons, flowers, and seasons now show distinct CJK characters.

## [v2.68.1] - 2026-02-28

### Changed
- **Deal editing auto-resizes budget**: When changing max safety orders on a deal, the position's budget (max_quote_allowed) is automatically recalculated to reflect the new order count. Previously, users had to manually resize the budget after editing.

## [v2.68.0] - 2026-02-28

### Added
- **11 playable browser games**: All games in the Games Hub are now fully implemented and playable:
  - **Tic-Tac-Toe**: Classic 3x3 with AI opponent (easy/medium/hard)
  - **Hangman**: Random word guessing with on-screen QWERTY keyboard
  - **Snake**: Canvas-based with arrow/WASD/swipe/D-pad controls, speed levels
  - **2048**: Slide-to-merge puzzle with arrow/WASD/swipe, undo, score tracking
  - **Connect Four**: Drop-disc strategy with minimax AI (3 difficulty levels)
  - **Minesweeper**: Classic mine-clearing with beginner/intermediate/expert, first-click safety, long-press flagging on mobile
  - **Wordle**: Daily and random modes, hard mode, share results, color-coded keyboard
  - **Nonogram (Picross)**: Logic puzzles at 5x5, 10x10, and 15x15 with validation feedback
  - **Sudoku**: Backtracking-generated puzzles with 4 difficulty levels, notes mode, conflict highlighting, hints
  - **Ultimate Tic-Tac-Toe**: Meta-board strategy game with AI opponent and active-board highlighting
  - **Mahjong Solitaire**: Tile matching with two layouts (pyramid/turtle), shuffle, hint, undo
- **246 game engine unit tests**: TDD test coverage across all 11 game engines

### Fixed
- **Deal editing not persisting**: Editing deal settings (e.g., max safety orders) showed a success message but changes were silently lost. Root cause was SQLAlchemy not detecting in-place mutations on JSON columns. Added `flag_modified()` to ensure changes are committed to the database.

## [v2.67.0] - 2026-02-28

### Added
- **Games Hub**: New "Games" section in the navigation bar with a hub page displaying 11 available browser games organized by category (Puzzle, Strategy, Word, Arcade). Games include Tic-Tac-Toe, Connect Four, 2048, Minesweeper, Hangman, Sudoku, Wordle, Snake, Ultimate Tic-Tac-Toe, Mahjong Solitaire, and Nonogram.
- **Game scaffolding**: Shared components (game layout wrapper, game cards, difficulty selector, game over modal), localStorage-based high score tracking, game timer hook, and keyboard input hook. Individual games will be implemented in subsequent releases.

## [v2.66.6] - 2026-02-27

### Fixed
- **Balances table fills full width on mobile**: Value columns now use flex-grow to distribute available space evenly instead of fixed widths that left a gap on the right.

## [v2.66.5] - 2026-02-27

### Fixed
- **Balances table compact on mobile**: Currency column narrowed from flexible-width to a tight fixed width, eliminating wasted space between the currency name and value columns. All columns now sit in a flat row with consistent spacing.

## [v2.66.4] - 2026-02-27

### Fixed
- **Form inputs accept finer granularity**: All percentage and scale inputs on the bot strategy form now accept values with 2 decimal places (e.g., 1.55% take profit, 2.75% deviation, 1.05x scale). Previously only exact tenths were valid.
- **Safety order scale max raised to 10x**: Volume scale and step scale max increased from 5.0 to 10.0 to support more aggressive DCA strategies.
- **Overall stats panel responsive on mobile**: PnL rows and balances wrap gracefully on narrow screens instead of overflowing. Reduced padding on small viewports.

## [v2.66.3] - 2026-02-27

### Fixed
- **Slippage guard rejected valid values**: Max slippage inputs only accepted values in 0.1 increments (e.g. 0.1, 0.2, 0.3). Values like 0.45 from sample bots triggered a browser validation error. Now accepts any value with up to 2 decimal places.

## [v2.66.2] - 2026-02-27

### Fixed
- **Bot budget now uses only quote-currency assets**: Budget percentage calculation was based on total portfolio value across all markets. A USD bot with 20% budget was getting 20% of the entire portfolio (including BTC holdings converted to USD). Now each bot's budget is calculated from only its native market's assets — USD bots use USD assets, BTC bots use BTC assets, USDC bots use USDC assets, etc.
- **Stablecoin balances no longer conflated**: USDC and USDT balances were being aliased to USD. Each currency is now treated as its own independent market, matching how Coinbase handles them.

## [v2.66.1] - 2026-02-27

### Fixed
- **Consistent currency order in PnL breakdown**: Quote currencies now sort alphabetically (BTC, USD, USDC) across all rows instead of varying by insertion order.

## [v2.66.0] - 2026-02-27

### Changed
- **Realized PnL broken down by quote currency**: All realized PnL rows (today, yesterday, historical, to-date, cumulative, net) now show per-currency amounts instead of converting everything to a single BTC number. USD-quoted trade profits display as native USD, BTC-quoted as BTC. Backend endpoint returns `_profit_by_quote` breakdown for each time period.

### Fixed
- **Realized BTC total was inflated by USD→BTC conversion**: Previously, closing a BTC-USD deal with $228 profit added a fake `0.00338 BTC` to the BTC total. Now `_profit_btc` only contains native BTC-quoted profits.

## [v2.65.4] - 2026-02-27

### Changed
- **Independent colors for all PnL values**: Every BTC and USD amount across all PnL rows (uPnL, Realized today, historical, to-date, cumulative/net) is now colored green or red based on its own sign. Previously the entire line used one color.
- **Pipe divider for PnL values**: Replaced `/` with `|` between BTC and USD amounts for cleaner readability.

## [v2.65.3] - 2026-02-27

### Fixed
- **uPnL per-currency colors**: Each currency in the uPnL breakdown is now colored independently — a positive BTC amount shows green even if the USD amount is negative, and vice versa.

## [v2.65.2] - 2026-02-27

### Fixed
- **Wildly inflated unrealized PnL when mixing quote currencies**: Paper trading showed "+$6M" when BTC-USD and ETH-BTC deals were open simultaneously. The USD-quoted profit was being multiplied by the BTC/USD price again. Now correctly handles USD, USDC, USDT (pass through), BTC (convert with live price), and other quote currencies. uPnL display shows per-currency breakdown with accurate USD total.

## [v2.65.1] - 2026-02-27

### Fixed
- **The Independent articles returning summary only**: Article content fetcher was blocking The Independent Entertainment articles because their RSS feed uses a redirect domain (`the-independent.com`) that differed from the source's registered domain (`independent.co.uk`). Added domain alias support so redirect/CDN domains are recognized.

## [v2.65.0] - 2026-02-27

### Added
- **Full-article news sources for 4 categories**: Politics, Nation, Entertainment, and Sports now have full-article sources. Added 12 new robots.txt-verified sources (Salon, ProPublica, Democracy Now, The Independent, Common Dreams, ET Online, Sports Illustrated) and reclassified 7 existing CBS/PBS sources whose robots.txt allows our user-agent. The "Full Articles Only" filter now returns results in all categories.

### Fixed
- **Slippage guard toast showing $0.00 for altcoins**: The VWAP and price values in slippage guard notifications now use adaptive decimal formatting (2-8 decimals based on price magnitude) instead of always showing 2 decimals. Sub-penny altcoins like SHIB now show meaningful prices instead of "$0.00".

## [v2.64.3] - 2026-02-26

### Fixed
- **Depth chart missing from limit close modal**: The order book depth chart on the right side of the "Close at Limit" modal was not rendering. The orderbook API endpoint was falling back to an unauthenticated client that cannot fetch order book data. Now uses the user's authenticated exchange client.
- **Force-close at market crash**: Closing a deal at market from the Positions page returned a 500 error when the position's strategy used conditions-based take profit (take_profit_percentage was null in the config snapshot). Slippage guard now correctly falls back to defaults.

## [v2.64.1] - 2026-02-26

### Fixed
- **Architecture documentation sync**: Updated architecture.json and ARCHITECTURE.md to reflect all 40 models, 53 migrations, 25 routers, 41 services, 24 core modules, and 20 background tasks in the actual codebase.

## [v2.64.0] - 2026-02-26

### Added
- **Mobile sort on Positions page**: Deals can now be sorted on mobile via a dropdown menu (by Date, PnL, Volume, Pair, or Bot) with ascending/descending toggle, visible below the desktop breakpoint.
- **Background audio playback**: Article reader TTS now continues playing when you switch apps on mobile. Lock screen shows article title, source, and play/pause/next/previous controls via the Media Session API.
- **Safety order cascade execution**: When price drops past multiple safety order trigger levels at once and a DCA condition fires, all eligible safety orders now execute in a single cycle instead of requiring one evaluation per level. Budget-aware — stops when balance is exhausted.

### Fixed
- **Mobile chart modal accessibility**: Chart popup on Positions page now dismisses with Escape key or tapping outside the modal. Improved header wrapping and added bottom padding so the MiniPlayer doesn't overlap chart controls.
- **Bot sort not working**: Sorting deals by "Bot" on the Positions page was silently doing nothing due to a missing switch case.

## [v2.63.3] - 2026-02-26

### Changed
- **Minimap shows only when needed**: The overview minimap now appears only when the main chart doesn't extend to the target date, instead of using a fixed days-from-target threshold. No minimap clutter when the full timeline is already visible.
- **Minimap toggle moved to schedule settings**: The minimap on/off checkbox is now in the schedule's "Chart Display" section alongside horizon and multiplier, instead of being on each individual goal. Simplifies configuration — one place for all chart display options.

### Removed
- **Goal-level chart display section**: Removed the collapsible "Chart Display" section from the goal form (minimap toggle + threshold). All chart display options are now on the schedule.
- **Minimap threshold setting**: Removed the configurable days-from-target threshold — no longer needed since minimap visibility is automatic based on whether the chart reaches the target.

## [v2.63.2] - 2026-02-26

### Fixed
- **Chart clipping not working**: Main trend chart still showed the full timeline to the target date even with a short horizon setting. The clipping function was keeping the original ideal-line endpoint at the target date, which stretched the x-axis. Now creates a synthetic endpoint at the horizon date with an interpolated ideal value.
- **Multiplier precision too coarse**: Look-ahead multiplier input only accepted increments of 0.1 (e.g., 0.33 was rejected). Changed step to 0.01 and minimum to 0.01.

## [v2.63.0] - 2026-02-26

### Added
- **Schedule-level chart horizon**: Chart horizon settings (Auto, Elapsed, Full, Custom) are now configured per schedule instead of per goal, letting you use different zoom levels for the same goal across different report schedules.
- **Period-aware auto horizon**: Auto mode calculates look-ahead as schedule period days multiplied by a configurable multiplier. For example, a quarterly schedule with multiplier 0.33 shows ~1 month ahead.
- **Elapsed fraction horizon**: New "Elapsed" mode sets look-ahead as a fraction of the days elapsed since the goal started. For example, 12 days into a goal with fraction 0.33 shows ~4 days ahead.
- **Look-ahead multiplier in schedule form**: New "Chart Display" section in the schedule modal with horizon mode select and multiplier/fraction input, including computed look-ahead preview text.

### Changed
- **Chart horizon moved from goal to schedule**: The chart horizon select has been removed from the goal form. Minimap settings (toggle + threshold) remain on the goal. A note in the goal form's chart settings directs users to the schedule settings.

### Fixed
- **PDF report generation crash**: Fixed crash when generating PDF reports with trend chart minimaps. The `set_alpha()` method doesn't exist in fpdf2 v2.8.6 — replaced with `local_context(fill_opacity=...)`.

## [v2.62.0] - 2026-02-26

### Added
- **Configurable chart horizon**: Goal trend charts now zoom into the relevant data range instead of showing mostly empty future space. Auto mode keeps data filling ~2/3 of the chart width with a smart look-ahead. Per-goal overrides available: "Full Timeline", "Auto", or custom days.
- **Minimap overview**: A compact full-timeline chart appears below the main trend chart when the goal is far from its target date, with a viewport indicator showing the zoomed region. Rendered in all formats: web preview, email, PDF, and the interactive frontend chart.
- **Chart display settings in goal form**: New collapsible "Chart Display" section lets you configure horizon mode, enable/disable the minimap, and set the minimap visibility threshold (days from target).

## [v2.61.1] - 2026-02-26

### Fixed
- **Report generation crash on expense trend charts**: Fixed TypeError when generating reports with expense goal trend charts. The target endpoint data point (used to extend the ideal line to the goal date) had null values that crashed the SVG, PNG, and PDF chart renderers.
- **Trend chart x-axis dog-leg**: Goal trend charts now space the x-axis proportionally by date instead of by data point index. Previously, a few days of data plus a far-future target endpoint would look flat then spike — now the ideal line slopes smoothly across the full timeline.
- **PDF not generated for reports with expense goals**: The PDF renderer crashed on the same null values as the HTML renderer, resulting in reports stored without a PDF attachment.

## [v2.61.0] - 2026-02-26

### Added
- **Expense goal trend charts**: Expense coverage goals now show interactive progress trend charts in the UI and in emailed reports. The chart plots your actual projected income against the ideal path to full coverage by your target date.

### Changed
- **Expense goal on-track calculation**: "On Track" / "Behind" status for expense goals now compares coverage progress against time elapsed toward the target date, matching how balance and profit goals work. Previously it only showed "On Track" at 100% coverage.

### Fixed
- **Missing on-track indicator for expense goals**: The HTML report now shows "On Track" or "Behind" next to the coverage percentage for expense goals, matching the status badges already shown on balance and profit goals.

## [v2.60.5] - 2026-02-26

### Fixed
- **Child voice reading adult content**: Added missing keywords to the TTS child voice content filter. Standalone words like "sex", "drug", "drugs", "illicit", and phrases like "sexual affair", "extramarital", "adultery" were not in the filter, allowing child voices (Ana, Maisie) to read articles about sensitive topics instead of automatically switching to an adult voice.

## [v2.60.4] - 2026-02-26

### Fixed
- **Report email delivery failure**: Fixed a serialization bug where updating a report schedule corrupted recipient email addresses, causing all email deliveries to fail with "Email delivery failed" status.

## [v2.60.3] - 2026-02-26

### Fixed
- **Expense coverage chart mixing accounts**: Goal progress snapshots for expense and profit goals now correctly filter by the goal's assigned account. Previously, paper trading profits leaked into live account goal charts (and vice versa), inflating the coverage values shown in the trend chart.

### Added
- **Email report color scheme toggle**: Each email recipient can now be set to receive reports in "Dark" (default) or "Clean" (white background, dark text) theme. The clean theme is easier to read on paper or in email clients that struggle with dark backgrounds.

## [v2.60.2] - 2026-02-26

### Fixed
- **Media player UI text in articles**: Stripped "Select Voice", "Select Speed", "1.00x" and other audio player control labels that some news websites embed in their HTML and were being extracted as article text.

## [v2.60.1] - 2026-02-26

### Fixed
- **Volume slider stutter during drag**: The TTS volume slider in the Article Reader now drags smoothly on both desktop and iOS. Previously, frequent time-position updates caused the entire player to re-render during drag, causing visible jank.

## [v2.60.0] - 2026-02-26

### Changed
- **Major structural refactoring**: Eliminated all spaghetti-check findings — 1 CRITICAL bidirectional dependency, 137 HIGH, and 230 MEDIUM structural issues resolved across the entire codebase.
- **auth_router.py split into sub-routers**: 2151-line monolith decomposed into 9 focused modules under `auth_routers/` (core auth, email verification, password reset, TOTP MFA, email MFA, device trust, preferences, shared helpers, rate limiters).
- **multi_bot_monitor.py split into monitor package**: 2039-line file decomposed into focused modules (`batch_analyzer`, `pair_processor`, `bull_flag_processor`) with the core class trimmed to 861 lines.
- **Business logic extracted from routers to services**: `account_router` (1035→176 lines), `news_metrics_router` (1105→323 lines), `accounts_router` (1132→893 lines), `reports_router` (1262→1065 lines) — all now thin endpoint wrappers.
- **news_router ↔ news_fetch_service circular dependency eliminated**: Moved 12 business logic functions from router to service layer, fixing the only CRITICAL finding.
- **God functions decomposed**: `process_signal()` (951 lines, CC=86) broken into 7 focused helpers; `execute_buy()`/`execute_sell()` decomposed with shared `fill_reconciler` module.
- **Strategy definitions made data-driven**: `get_definition()` methods in `indicator_based.py` and `grid_trading.py` converted from 400+ lines of constructor calls to compact parameter config lists.
- **Domain exceptions replace HTTPException in services**: New `exceptions.py` with `AppError`, `ValidationError`, `ExchangeUnavailableError`, `NotFoundError` — services no longer coupled to FastAPI.
- **Parameter dataclasses for heavy-param functions**: `create_exchange_client()`, `log_order_to_history()`, `broadcast_order_fill()` now use typed dataclass parameters instead of 10-15 positional args.
- **Frontend components extracted**: `News.tsx` (1586→477 lines) split into `ArticleSection`, `VideoSection`, `NewsFilterBar`, `ArticlePreviewModal`. `BotFormModal.tsx` (1540→1362 lines) with `useBotForm` hook, `CoinCategorySelector`, `StrategyConfigSection` extracted.

## [v2.59.4] - 2026-02-25

### Fixed
- **TTS generation timeout on long articles**: Increased backend TTS timeout from 60s to 90s and frontend timeout from 45s to 90s to handle long uncached articles on t2.micro.
- **TTS resource waste on disconnect**: Backend now detects client disconnects during TTS generation and cancels early instead of finishing unused audio.
- **TTS prefetch blocking**: Prefetch endpoint no longer blocks when user already has TTS in flight, preventing queue stalls.

### Changed
- **TTS loading indicator**: Play button now shows "Loading..." or "Generating..." status text under the spinner so users can see what's happening.

## [v2.59.3] - 2026-02-25

### Added
- **Test coverage sweep**: Added 374 unit tests across 11 previously untested modules including trading engine, exchange clients, AI service, URL utilities, robots checker, brand service, and several routers (transfers, seasonality, account value, order history).

## [v2.59.2] - 2026-02-25

### Fixed
- **Paper trading balance race condition**: Multiple paper bots running concurrently on the same account could silently overwrite each other's balance changes (last writer wins). Balance operations are now serialized with per-account locks and always re-read from the database before modifying.
- **Paper balance data repair**: Restored lost balances for UNI, BCH, and ATOM on the paper trading account by reconciling with open position holdings. Cleared the "Insufficient UNI balance" error on deal #212.
- **Dashboard transfer note on paper accounts**: The deposit/withdrawal note no longer shows for paper trading accounts, which have no real deposits.

### Added
- **Database VACUUM on startup**: SQLite VACUUM runs automatically at startup to reclaim space and optimize page layout.

## [v2.59.1] - 2026-02-25

### Fixed
- **Dashboard chart crash on account toggle**: Clicking the "Showing: paper trading" / "Showing: All Accounts" button threw "Object is disposed" errors because chart series refs weren't cleared when the chart was recreated. Series refs are now properly nulled on disposal.
- **"All Accounts" toggle hidden for paper trading**: When a paper trading account is selected, the "Showing: All Accounts" button is no longer shown since mixing real and paper trading data in one chart is meaningless.

## [v2.59.0] - 2026-02-25

### Added
- **Expense changes tracking in reports**: Reports now show what changed since the prior report — items that increased, decreased, were added, or were removed, with color-coded deltas in both HTML emails and PDF exports.
- **Orphaned pending order sweep**: The limit order monitor now automatically cleans up stale pending order records whose positions are already closed, running every 5 minutes.
- **Paper order auto-resolution**: Paper trading orders stuck as "pending" are now automatically detected and resolved as filled by the limit order monitor.

### Fixed
- **Paper trading limit orders permanently stuck**: Paper trading accounts that used limit sell orders would create phantom "pending" records that could never be resolved, blocking all future sell evaluation for those positions. Paper accounts now correctly skip the limit order path and execute as market orders.
- **Case-insensitive order status matching**: The limit order monitor now normalizes status strings to uppercase before comparison, preventing mismatches between exchange clients that return different cases (e.g., "filled" vs "FILLED").
- **Trailing mode slippage guard too restrictive**: Trailing take-profit exits were blocked by the same raw slippage check as fixed mode, which asks the wrong question for a trailing exit. Trailing mode now uses the VWAP profit floor check (like minimum mode), allowing profitable exits even when the order book is thin.
- **Silent failures in limit order monitor**: Unrecognized order statuses now log a warning instead of silently doing nothing.

### Changed
- **Order fill sound effects**: Buy orders now play a descending tone (money spent) and sell orders play an ascending chime (money made), swapping the previous assignment.

## [v2.58.2] - 2026-02-25

### Fixed
- **Chart labels overlapping recent candles**: Added right-edge padding to all chart panels so price labels and last-value markers don't crowd the most recent candles.

## [v2.58.1] - 2026-02-25

### Fixed
- **Chart zoom shrinks past data bounds**: The actively-scrolled chart could zoom out beyond its data edges while synced charts stopped at their bounds, creating visual gaps. All charts now anchor to their data edges so zoom and pan stay consistent across panels.

## [v2.58.0] - 2026-02-25

### Added
- **Market selector with search**: Charts page now has a searchable pair dropdown with market tabs (USD, USDC, BTC, etc.) replacing the basic select element. Portfolio pairs are highlighted with a green dot and sorted first.

### Fixed
- **Chart controls require page refresh**: Changing chart type, time interval, or indicators now takes effect immediately without needing to refresh the page. Only Heikin-Ashi toggle worked before — now all controls update the chart in real-time.
- **Indicator charts not syncing with main chart**: Zooming or panning the main price chart now correctly syncs RSI, MACD, and Stochastic panels, and vice versa.
- **MACD chart missing Y-axis values**: The MACD oscillator panel now displays price scale values on the right axis.
- **Unnecessary API re-fetches**: Changing display-only settings (chart type, HA toggle, indicators) no longer triggers a data re-fetch — only pair or interval changes fetch new candle data.

## [v2.57.0] - 2026-02-25

### Added
- **Expense coverage goal trend charts**: Expense goals now display actual-vs-ideal progress charts showing income after tax trending toward full expense coverage over time. Charts appear in web reports (SVG), emailed reports (PNG), and PDF reports — matching the visual style of existing balance/profit goal charts.
- **Expense goal daily snapshots**: The daily snapshot cycle now captures progress for expense goals, enabling historical trend tracking and chart rendering.
- **Expense goal backfill**: When generating a report for a goal with no prior snapshots, historical data is automatically backfilled from closed-position profit history.

## [v2.56.4] - 2026-02-25

### Fixed
- **AI summary incorrectly reporting withdrawals**: When no deposit/withdrawal records exist (e.g. paper trading), the AI summary was misinterpreting an accounting residual as "net withdrawals" — attributing BTC price drops to money being withdrawn. The prompt now clearly separates confirmed transfers from valuation reconciliation and instructs the AI to never use deposit/withdrawal language when no transfer records exist.

## [v2.56.3] - 2026-02-25

### Fixed
- **Paper trading portfolio missing altcoin values**: Account value in the header and portfolio page only counted BTC, ETH, and USD balances — all other altcoins (LTC, AAVE, ADA, GRT, COMP, etc.) were valued at $0. Now fetches live BTC prices for every held altcoin so both the BTC and USD totals accurately reflect the full portfolio.

## [v2.56.2] - 2026-02-25

### Fixed
- **Crossing detection missing rapid threshold crossings**: When an indicator (BB%, RSI, etc.) moved through a threshold within 1-2 candle periods, the crossing was missed because the candle-based previous value was already on the same side of the threshold. Now also checks the cycle-based previous (from the last bot check) to catch these rapid crossings. Affects all crossing_above/crossing_below conditions for both live and paper trading bots.

## [v2.56.1] - 2026-02-25

### Fixed
- **Force-close on paper trading positions**: Manual close button now correctly uses the paper trading client instead of the real exchange client, which was causing a 500 error

## [v2.56.0] - 2026-02-25

### Changed
- **Report generator modularized**: Split the monolithic report generator (2900+ lines) into three focused modules — `expense_builder`, `html_builder`, and `pdf_generator` — improving maintainability with zero changes to report output

## [v2.55.6] - 2026-02-25

### Fixed
- **PDF table borders crossing page breaks**: All bordered tables (expense coverage, upcoming, lookahead, transfers) now check remaining page space and break to a new page before rendering if needed, preventing split borders
- **PDF expense summary label**: Changed "Total:" to "Total Required:" so users don't confuse expense target with income

### Changed
- **PDF deposit guidance text**: The "Finish covering / Then cover / Cover all" deposit hints below expense tables now use a smaller centered font with spacing to visually associate them with the table above
- **PDF section spacing**: Added vertical gaps before "Next Month Preview" and "Projections" headers for clearer visual separation

## [v2.55.5] - 2026-02-25

### Changed
- **PDF transfers table styled to match other tables**: Individual transfer rows now use the same inset table style with header row, zebra striping, border outline, and measured column widths as expense coverage tables

## [v2.55.4] - 2026-02-25

### Fixed
- **PDF report section ordering**: Goals and expense coverage now appear above Capital Movements in PDF reports (matching the email/web fix in v2.55.3)

## [v2.55.3] - 2026-02-25

### Fixed
- **Goal trend charts now display in emailed reports**: Charts are rendered as PNG images and embedded via CID inline attachments, since email clients strip SVG tags
- **Report section ordering improved**: Goals and expense coverage now appear above Capital Movements in email and web report views

## [v2.55.2] - 2026-02-25

### Fixed
- **Native-currency accounting works on historical snapshots**: BTC price is now derived from existing snapshot data when not stored directly, so reports covering periods before v2.55.0 also get accurate market value effect and deposit calculations

## [v2.55.1] - 2026-02-25

### Fixed
- **AI report summaries now explain market context**: AI summaries include BTC start/end prices, open position value changes (e.g. ETH price movement), and clear instructions to separate market conditions from trading performance and capital movements

## [v2.55.0] - 2026-02-25

### Added
- **Market Value Effect metric**: Reports now show how much of the account's USD value change is attributable to BTC price movement alone, separate from trading performance and deposits
- **Native-currency accounting for deposits/withdrawals**: Report deposit calculations now work per-currency in native units (BTC in BTC, USD in USD) before combining, eliminating phantom deposits/withdrawals caused by BTC price swings
- **Unrealized PnL tracking in snapshots**: Daily account snapshots now capture unrealized profit/loss from open positions and the current BTC/USD price, enabling more accurate deposit isolation

### Fixed
- **All accounts (not just paper) showing phantom withdrawals**: BTC price drops were misattributed as large withdrawals in any account holding BTC — native-currency accounting now correctly separates market movement from actual capital flows

### Removed
- Paper trading workaround for implied deposits — replaced by the universal native-currency accounting fix

## [v2.54.3] - 2026-02-25

### Fixed
- **Orphan image cleanup**: News article cleanup now deletes the exact articles it collected file paths for, preventing image and TTS files from being left on disk when their DB records are removed

### Removed
- Eliminated redundant `cleanup_old_articles()` function that duplicated deletion logic and caused the orphan file leak

## [v2.54.2] - 2026-02-25

### Fixed
- **Paper trading reports showing phantom withdrawals**: BTC price drops were being misattributed as large withdrawals in paper trading account reports — paper accounts now correctly skip the implied deposit/withdrawal calculation

## [v2.54.1] - 2026-02-25

### Fixed
- **Reports missing today's trades**: Month-to-date, week-to-date, and other "to-date" reports now include trades closed today — previously the period end was truncated to midnight, excluding anything after 00:00 UTC

## [v2.54.0] - 2026-02-25

### Added
- **Donations expense category**: New built-in category for tracking charitable giving and tithes
- **Percent-of-income expenses**: Donation items can be set as a percentage of pre-tax or post-tax income instead of a fixed dollar amount — the calculated amount updates dynamically with income projections
- **Amount mode toggle**: When adding a Donations expense, choose between "Fixed Amount" or "% of Income" modes with a pre/post tax selector

### Fixed
- **PDF report crash**: Fixed encoding error when generating PDF reports with expense coverage titles (Unicode em-dash in title string was incompatible with Helvetica font)

## [v2.53.6] - 2026-02-25

### Changed
- **PDF expense coverage table**: Reordered columns to Category | Name | Amount | Status for better readability
- **PDF expense coverage title**: Now reads "Returns Cover X% of Monthly Expenses" instead of the redundant "(Expenses/Monthly) - X% Covered"

## [v2.53.5] - 2026-02-25

### Changed
- **PDF expense tables**: Tables are now slightly narrower than page content with a light outline border, header separator line, and zebra-striped rows for easier horizontal scanning
- **PDF expense tables**: Column widths now auto-size to fit the widest value in each column instead of using fixed widths — Upcoming and Next Month Preview tables share consistent column sizing

## [v2.53.4] - 2026-02-25

### Fixed
- **PDF expense coverage table**: Widened Category column so long names like "Marriage Settlement Agreement" no longer bleed into adjacent columns
- **PDF upcoming and next month preview tables**: Same Category column width fix to prevent text overlap with Name column

## [v2.53.3] - 2026-02-25

### Fixed
- **PDF expense coverage table**: Reduced Name column width so Category and Amount fields no longer overlap
- **PDF next month preview table**: Now matches the Upcoming table layout with Category and color-coded Status columns

## [v2.53.2] - 2026-02-25

### Added
- **Slippage guard on manual close**: "Close at market" on deal cards now checks order book depth before selling — warns the user if slippage will erode profit, with options to proceed anyway or switch to a limit order
- **Stop loss helper text**: Stop loss field now shows a % suffix and explains the value (e.g. "-10 = sell at a 10% loss")

### Fixed
- **Stop loss always sells at market**: Stop loss and trailing stop loss now force market orders regardless of take-profit order type configuration — previously a limit TP config could cause stop losses to place limit orders instead of executing immediately

## [v2.53.1] - 2026-02-25

### Changed
- **Slippage guard enabled on all sample bots**: New bots created from templates now have slippage guard on by default
- **README updated**: Added slippage guard to safety features and strategy features documentation

## [v2.53.0] - 2026-02-25

### Added
- **Slippage Guard**: New toggleable order book depth check before market orders — blocks execution if estimated slippage exceeds the configured threshold (buy and sell sides)
- **Per-phase order execution type**: Base orders and DCA orders can now independently be set to market or limit execution

### Changed
- **Take Profit mode redesign**: Replaced legacy trailing/condition fields with a clear three-mode selector — Fixed (sell at TP%), Trailing (trail from peak after TP%), Minimum (TP% is floor, conditions trigger exit)
- **Default exit order type changed to market**: New bots default to market exit orders instead of limit
- **Coverage items table in PDF reports**: Improved formatting with color-coded status badges and columnar layout

## [v2.52.9] - 2026-02-25

### Fixed
- **Expense reorder endpoint unreachable**: Fixed route ordering so the reorder endpoint is matched before the parameterized expense item routes (was returning 422)

## [v2.52.8] - 2026-02-25

### Fixed
- **Expense order persists to waterfall**: Reordering items in Manage Expenses now saves and reflects in the coverage waterfall; list and waterfall always use user-defined sort order

## [v2.52.7] - 2026-02-25

### Fixed
- **Header pills uniform height**: All three header pills (market season, account switcher, paper trading toggle) now share the same fixed height; removed multi-line subtitle from account switcher button

## [v2.52.6] - 2026-02-25

### Fixed
- **Edit expense overlay too transparent**: Darkened the overlay behind the edit form in the Manage Expenses modal

## [v2.52.5] - 2026-02-24

### Changed
- **Expense sort moved to Manage Expenses modal**: Quick-sort buttons (Low→High, High→Low) now live in the expense editor header; removed waterfall order selector from goal creation form
- **Waterfall always uses user-defined order**: Expense coverage waterfall respects the manual item order set in the editor

## [v2.52.4] - 2026-02-24

### Fixed
- **Expense reorder always available**: Drag-to-reorder, move-to-top/bottom, and move-to-position controls now work in the Manage Expenses modal regardless of waterfall sort mode

## [v2.52.3] - 2026-02-24

### Fixed
- **Uniform header pill heights**: Account switcher and paper trading toggle now match the market season indicator height; reverted unnecessary width constraints

## [v2.52.2] - 2026-02-24

### Changed
- **Uniform header pill widths**: Market season indicator, account switcher, and paper trading toggle now share a consistent minimum width and centered content for a polished header layout

## [v2.52.1] - 2026-02-24

### Fixed
- **News source filter toggle**: Clicking a selected source pill now deselects it (showing all other sources) instead of making it the only selected source — matches category pill behavior

## [v2.52.0] - 2026-02-24

### Added
- **Expense waterfall sort order**: Choose how expenses are prioritized for coverage — smallest first, largest first, or custom drag-to-reorder with move-to-top, move-to-bottom, and move-to-position controls
- **Account name in report headers**: Reports now show the account name (e.g., "Paper Trading") next to the user name in HTML and PDF headers

## [v2.51.2] - 2026-02-24

### Fixed
- **AI report summaries for zero-trade periods**: No longer mentions "0% win rate" or implies poor performance when no trades closed — focuses on account value and capital movements instead

## [v2.51.1] - 2026-02-24

### Fixed
- **Paper trading reports showing live income**: Income and expense goal calculations now filter by account, so paper trading reports only show paper trading profits and vice versa

## [v2.51.0] - 2026-02-24

### Added
- **Bot actions menu on deal cards**: Click the bot name on any position card to stop/start the bot or open it for editing in the Bots page
- **Persistent deal chart settings**: Chart type, timeframe, Heikin-Ashi toggle, and indicators now persist across deal cards — change settings once and they apply to every chart you open

## [v2.50.1] - 2026-02-24

### Changed
- **Goal form clarity**: Renamed "Time Horizon" to "Goal Deadline" with hint "When you want to reach this goal by". Updated Expense Period hint to "How often to compare income vs expenses"

## [v2.50.0] - 2026-02-24

### Added
- **Paper/Live trading badges on notifications**: Order fill toast notifications now show an amber "PAPER" or green "LIVE" badge so you can immediately tell which account triggered the alert

### Fixed
- **Deal chart Y-axis label duplication**: Fixed a bug where entry, TP, SL, and SO price labels on the expanded deal chart would duplicate every few seconds until the axis was unreadable
- **Position card notes click region**: Narrowed the clickable area for the notes placeholder to just the icon and text, instead of spanning the full card width
- **setup.py schema sync**: Added 3 missing tables (email_verification_tokens, prop_firm_state, prop_firm_equity_snapshots), 6 missing columns, fixed 2 wrong defaults, and synced seed data (151 content sources, 352 coins) to match the current database schema
- **update.py color constant**: Fixed undefined `Colors.FAIL` reference (now `Colors.RED`)

### Changed
- **De-branded documentation and code**: Replaced all competitor-specific references with neutral language across README, docs, and code comments. Renamed `ThreeCommasStyleForm` component to `DCABudgetConfigForm`

## [v2.49.1] - 2026-02-24

### Changed
- **README comprehensive update**: Added missing feature descriptions for reports & goal tracking, account value charts, transfer tracking, closed positions page, paper trading details, in-app version history, and account-scoped isolation. Updated comparison table, safety features, roadmap, and database stores sections to reflect v2.30–v2.49 features.

## [v2.49.0] - 2026-02-24

### Added
- **News filter toggle behavior**: ALL button now toggles between all and none for both categories and sources (articles and videos). Categories can be fully deselected for empty results. Source selection memory persists across category changes.

### Fixed
- **Paper trading products page error**: Fixed 500 on `/api/products` for paper trading accounts — was calling non-existent `get_products()` instead of `list_products()` on the exchange adapter
- **Paper trading snapshot capture error**: Fixed `'CoinbaseAdapter' has no attribute 'get_price'` by using the correct `get_current_price()` method
- **Paper trading session persistence**: Paper balance saves now use `db.merge()` to re-attach Account objects that may have become detached, preventing "not persistent within this Session" errors
- **History page rate limiting**: Reduced last-seen-history polling from every 2 seconds to every 30 seconds, preventing 429 Too Many Requests errors

## [v2.48.0] - 2026-02-24

### Added
- **Account value chart split view**: New "By Quote Currency" toggle on the Dashboard chart shows where capital is deployed — USD Portion (free USD/USDC/USDT + USD-quoted positions) and BTC Portion (free BTC + BTC-quoted positions) as separate lines
- **Account-scoped reports and goals**: Reports and goals can now be linked to a specific exchange account instead of always aggregating across all accounts

### Changed
- **SQLite foreign keys enforcement**: `PRAGMA foreign_keys = ON` now enabled on all connections, preventing orphaned records from accumulating
- **Paper trading resilience**: Paper balance saves now retry on SQLite lock contention instead of failing immediately

## [v2.47.0] - 2026-02-24

### Added
- **Bulk delete for report history**: Select multiple reports with checkboxes and delete them all at once — email-app-style multi-select with select-all, bulk action bar, and confirmation dialog
- **AI summary toggle per schedule**: New toggle switch in schedule settings to enable/disable AI-powered insights — skips AI provider calls entirely when off, useful when credits are exhausted or summaries aren't needed
- Toggle switches for all schedule boolean settings (Enabled, AI Insights, Expense Preview) — consistent, modern UI replacing old checkboxes

### Fixed
- **AI credential error message**: Reports now show "AI insights temporarily unavailable — provider rate-limited or credits exhausted" instead of the misleading "Add AI provider credentials" when providers exist but calls fail
- **Stray delimiter artifacts in AI summaries**: AI-generated `---DELIMITER---` text no longer leaks into rendered report content
- **Maintenance page CSP compliance**: Nginx maintenance page now uses external script instead of inline (blocked by CSP)

## [v2.46.0] - 2026-02-24

### Added
- **Expense goal lookahead**: xTD reports now show a greyed-out "Next Month Preview" (or Next Week/Quarter/Year) section beneath Upcoming Expenses, displaying bills due in the first 15 days of the next period — no more surprise rent on the 1st
- **Togglable per schedule**: New "Show next-period expense preview" checkbox in schedule settings (enabled by default), only visible when an expenses goal is linked
- **Auto-prior suppression**: Lookahead automatically hides on period-start days (1st of month, Monday) when reports auto-switch to full prior period view

## [v2.45.3] - 2026-02-24

### Fixed
- **TradingView chart loading**: Fixed Content Security Policy blocking TradingView widget scripts and iframes — charts now load correctly in deal view

### Added
- **CSP audit script**: New `scripts/audit_csp.sh` detects mismatches between frontend external URLs and nginx CSP headers before they reach production
- **Spaghetti check command**: New `/spaghetti-check` command audits code length, modularity, and separation of concerns across the codebase
- **220 new unit tests**: Comprehensive test coverage for grid trading strategy (19%→92%), AI grid optimizer (10%→100%), email service (33%→100%), report data service (0%→tested), report scheduler (0%→tested), and security headers middleware

### Changed
- **Nginx config template synced**: `deployment/nginx-trading-bot.conf` now matches the live production config including CSP, HSTS, rate limiting, and SSL

## [v2.45.2] - 2026-02-24

### Fixed
- **Show all period transfers**: Removed top-10 transfer limit that was hiding activity before mid-month in reports

## [v2.45.1] - 2026-02-24

### Fixed
- **Staking rewards row visual separation**: Added thicker border under staking rewards summary row to visually separate it from individual transfers below

## [v2.45.0] - 2026-02-24

### Changed
- **Staking rewards aggregated in reports**: Staking reward deposits are now shown as a single summary row (e.g. "Staking Rewards — 12 deposits, +$0.85") in HTML, PDF, and AI reports instead of cluttering the table with individual penny-sized entries

## [v2.44.2] - 2026-02-24

### Added
- **BTC accumulation context for AI**: AI reports now understand the crypto-maximalist thesis behind BTC-pair trading — that alt/BTC trades are a BTC accumulation strategy, not traditional trading with "capital lockup" risk

### Fixed
- **AI strategy context accuracy**: Restructured strategy notes to clearly separate DCA mechanics from investment philosophy, preventing generic risk warnings that miss the point of the strategy

## [v2.44.1] - 2026-02-24

### Fixed
- **AI strategy context accuracy**: AI now receives safety order step scale and volume scale parameters, and understands that safety orders require both a minimum price drop (increasing with each order) AND momentum signals — preventing incorrect claims about premature DCA entries

## [v2.44.0] - 2026-02-24

### Added
- **Bot strategy context in AI reports**: AI summaries now receive actual bot configurations — indicator entry/exit conditions (BB%, RSI, Volume RSI), take profit targets, safety order settings, and DCA mechanics — for bots that had trades in the period, so the AI can accurately interpret win rates and trading patterns

## [v2.43.1] - 2026-02-24

### Fixed
- **PDF generation crash**: Fixed "Not enough horizontal space" error when AI summary had bullet points followed by paragraph text
- **PDF error logging**: PDF errors now include full stack traces

## [v2.43.0] - 2026-02-24

### Changed
- **Two-tier AI report summaries**: Report AI analysis simplified from three tiers (Beginner/Comfortable/Experienced) to two — "Summary" (plain language, encouraging) and "Detailed Analysis" (expert depth, opinionated, may include extra sections like Risk Assessment or Strategy Notes)
- **Expense Coverage section placement**: Expense-type goals now appear immediately after Capital Movements in reports, before other goal types, for better visual flow

### Removed
- **Per-recipient experience level**: Recipients no longer have an experience level setting — all recipients receive the same report with both Summary and Detailed tiers available

## [v2.42.0] - 2026-02-24

### Added
- **Card spend itemization on reports**: Coinbase Card transactions now show as "Card Spend (BTC)" or "Card Spend (USD)" instead of generic "Withdrawal" in HTML, PDF, and AI report summaries
- **Transfer type labels**: All transfers now display descriptive labels — "Bank Deposit", "Bank Withdrawal", "Crypto Transfer", "Exchange Transfer" — across reports and AI narratives
- **Card spend on USD chart line**: Coinbase Card spend markers now appear on the USD line of the Dashboard Account Value chart (previously appeared on BTC line since the currency is BTC)

## [v2.41.1] - 2026-02-24

### Added
- **Marker visibility toggles**: Chart legend items are now clickable — show/hide trade wins, losses, deposits, and withdrawals independently

### Fixed
- **Staking rewards shown as deposits**: Coinbase staking/earn rewards (sub-$1 micro-transfers) no longer appear as deposit markers on the chart
- **AI omitting withdrawals in report narrative**: Strengthened AI prompt to require mentioning both deposits and withdrawals when both occurred, so the math always adds up

## [v2.41.0] - 2026-02-24

### Added
- **Chart activity markers**: Account Value chart now shows categorized markers — trade wins (green), trade losses (red), deposits (blue), withdrawals (amber) — placed on the correct BTC or USD line based on the trading pair or currency
- **Chart activity endpoint**: New `GET /api/account-value/activity` endpoint aggregates closed trades and transfers by day for chart markers
- **Trading summary in reports**: Capital Movements section in HTML, PDF, and AI reports now shows a trading activity summary row ("X trades (YW/ZL), net P&L: +$Z.ZZ") above individual deposit/withdrawal rows
- **Individual transfer table in reports**: HTML, PDF, and AI summaries now show a "Capital Movements" table listing the most recent deposits and withdrawals with dates, types, and amounts

### Changed
- **Adaptive coverage precision**: Expense coverage percentages now use adaptive decimal places — small values like 0.31% no longer misleadingly round to 0%. Applies to HTML badges, PDF badges, goal headers, and AI prompts
- **Deposit metrics always visible**: HTML report Key Metrics section now always shows the Net Deposits and Adjusted Growth row, even when deposits are zero (previously hidden when net deposits were exactly 0)

## [v2.40.16] - 2026-02-23

### Fixed
- **Transfer sync never ran**: CoinbaseAdapter was missing the `get_deposit_withdrawals` method, so the daily transfer sync silently failed — deposits and withdrawals were never recorded. Reports now have accurate deposit/withdrawal data from Coinbase

## [v2.40.15] - 2026-02-23

### Fixed
- **Report AI conflates deposits with trading profit**: AI summaries now always receive capital movement/reconciliation data (account change, trading profit, net deposits) and are instructed to never present account value growth as trading performance
- **Implied net deposits when no transfer records**: When the Coinbase transfer sync has no records, reports now compute implied net deposits from the accounting identity (account change - trading profit) instead of showing $0
- **PDF report crashes on AI bullet rendering**: Fixed fpdf2 "Not enough horizontal space" error when rendering bulleted lists in AI summaries by using explicit width calculation instead of implicit remaining width
- **PDF report missing capital movement metrics**: Period start value, net deposits, and adjusted growth are now always shown in the PDF Key Metrics section (previously only shown when deposits were non-zero)

## [v2.40.14] - 2026-02-23

### Fixed
- **News article thumbnails blocked by CSP**: Broadened `img-src` to allow HTTPS images from any news source domain (previously only YouTube CDN was whitelisted)
- **TTS silence init blocked by CSP**: Added `data:` to `media-src` so the silent WAV used for AudioContext initialization isn't rejected
- **PnL chart console warnings**: Added mount guard to defer Recharts rendering until container has valid dimensions, eliminating repeated "width(-1) and height(-1)" warnings

## [v2.40.13] - 2026-02-23

### Fixed
- **Report AI summaries broken for Gemini**: GeminiClientWrapper didn't forward kwargs (like `system_instruction`) to the underlying Google AI library, causing a silent TypeError that made all Gemini-powered report summaries fail
- **Report AI provider has no fallback**: When a specific AI provider was configured for a report schedule but failed (expired key, service down), the system gave up immediately. Now tries the preferred provider first, then falls back to other available providers

### Added
- **Comprehensive test coverage**: Expanded from 433 tests / 11% coverage to 3,101 tests / 55% backend coverage across 3 rounds of parallel test-writing agents
- **Backend test coverage**: 2,516 tests covering services, routers, strategies, trading engine, exchange clients, Coinbase API, and core logic modules
- **Frontend test coverage**: 585 tests covering contexts, hooks, utilities, helpers, and API service layer

## [v2.40.12] - 2026-02-23

### Fixed
- **Smooth volume slider on mobile**: Slider is now uncontrolled during drag — volume changes go directly to GainNode/audio element with zero React re-renders, then state syncs on release

## [v2.40.11] - 2026-02-23

### Fixed
- **Volume control works on iOS**: GainNode now initialized synchronously during the user gesture (in `stop()`) before any async gaps — fixes iOS AudioContext suspension that caused complete silence

## [v2.40.10] - 2026-02-23

### Fixed
- **Volume control works on iOS**: Added Web Audio API GainNode for volume control — iOS WebKit (used by all iOS browsers including Chrome) ignores `audio.volume`, so GainNode handles actual amplitude. Lazily initialized on first user gesture to avoid iOS AudioContext suspension.

## [v2.40.9] - 2026-02-23

### Fixed
- **Volume slider restored to original smooth behavior**: Removed unnecessary Web Audio API / GainNode complexity that caused stuttering and silence — reverted to simple direct `audio.volume` control which works correctly on Chrome iOS

## [v2.40.8] - 2026-02-23

### Fixed
- **Volume slider draggable on iOS**: Enlarged touch target from 14px to 28px and added `touch-action: none` to prevent iOS from hijacking horizontal drags as scroll gestures

## [v2.40.7] - 2026-02-23

### Fixed
- **Smooth volume slider on mobile**: Volume slider no longer stutters during drag — audio volume changes instantly via direct GainNode/audio element access while React state only updates on release

## [v2.40.6] - 2026-02-23

### Fixed
- **Volume control works on iOS**: Rewrote audio volume to use Web Audio API GainNode with lazy initialization on first user gesture — iOS Safari ignores `audio.volume` entirely
- **Volume slider no longer jittery on mobile**: Changed to uncontrolled input with `step="any"` and `onInput` to prevent React re-render conflicts with touch dragging

## [v2.40.5] - 2026-02-23

### Fixed
- **Article reader volume control on iOS**: Volume slider now works on iPhone/iPad using Web Audio API GainNode (iOS Safari ignores the standard audio.volume property)
- **Volume slider smoothness**: Changed slider step from 5% to 1% for smooth, fine-grained volume control

## [v2.40.4] - 2026-02-23

### Fixed
- **Article reader volume control**: Volume slider in the mini player now immediately changes audio volume instead of being delayed or unresponsive

## [v2.40.3] - 2026-02-23

### Changed
- **Codebase structure cleanup**: Extracted seed data from database.py (1319 → 55 lines), moved bot stats and validation logic into dedicated services, relocated shared frontend types and helpers out of pages/
- **Eliminated dependency violations**: Fixed service→router inversion in news fetch, removed cross-router imports for TTS cache path and position budget helper, fixed 4 frontend component→page import inversions
- **Reduced file sizes**: database.py (-96%), bot_crud_router.py (-33%), accounts_router.py (-15%) — moved business logic to proper service layer

## [v2.40.2] - 2026-02-23

### Added
- **Comprehensive unit test coverage**: Added 333 new tests across backend and frontend, nearly doubling the test suite from 336 to 669 total tests
- **Trading engine tests**: Order logger, trailing stops, position manager budget calculations
- **Auth & security tests**: JWT token handling, encryption roundtrips, token revocation, RequireAuth component
- **Strategy tests**: Grid trading arithmetic/geometric level calculations, condition mirroring for bidirectional bots
- **Business logic tests**: Currency formatting, precision handling, order validation, portfolio conversion service
- **Router helper tests**: Account key masking, SSRF protection for prop firm bridge URLs
- **Frontend utility tests**: Bot indicator detection, position PnL calculations, chart data transforms, news filtering/pagination, markdown-to-text conversion

## [v2.40.1] - 2026-02-23

### Fixed
- **Duplicate version history entries**: The About modal was showing each commit twice because `--no-ff` merges create a merge commit with the same subject as the feature commit — now deduplicated

## [v2.40.0] - 2026-02-23

### Added
- **Structured AI summaries**: AI report summaries now use markdown with consistent section headers (Performance Overview, Goal Progress, Capital Movements, Outlook & Action Items) across all tiers, with styled rendering in both HTML and PDF
- **Expense projection table**: Expenses goal card now shows income projections (daily avg, linear, compound after tax), deposit needed (both models), and trade basis — matching the projection math already available on income goals
- **System message for AI providers**: All three AI providers (Claude, OpenAI, Gemini) now receive a system message that enforces structured output format

### Changed
- **AI summary token limit**: Increased from 2048 to 4096 tokens to support richer structured content across three tiers
- **AI summary HTML rendering**: Switched from plain paragraph splitting to full markdown rendering with dark-theme styled headers, bold, bullets, and italic text
- **PDF AI rendering**: Summaries now render markdown headers in brand color, bullets as indented items, and bold text via fpdf2's built-in markdown support
- **PDF emoji handling**: Emoji characters are now stripped from PDF output (Helvetica lacks emoji glyphs) while preserved in HTML

## [v2.39.7] - 2026-02-23

### Fixed
- **PDF upcoming expenses**: PDF report now uses the same upcoming logic as HTML — correct anchor-aware dates, bill amounts, and current-month scoping
- **DRY upcoming logic**: Extracted shared `_get_upcoming_items` helper used by both HTML and PDF report generators, eliminating duplicated code that was drifting out of sync

## [v2.39.6] - 2026-02-23

### Fixed
- **Upcoming scoped to current month**: Weekly, biweekly, and every-N-days expenses no longer spill into next month in the upcoming tab — only shows what's due the rest of this month

## [v2.39.5] - 2026-02-23

### Changed
- **Upcoming due labels**: Due dates now include the month (e.g., "Fri Feb 27th" instead of "Fri 27th", "Feb 15th" instead of "15th")

## [v2.39.4] - 2026-02-23

### Fixed
- **Upcoming expense amounts**: Upcoming tab now shows the actual bill amount due on that date instead of the monthly-normalized amount

## [v2.39.3] - 2026-02-23

### Fixed
- **Biweekly due dates**: Biweekly expenses with different anchor dates now show correct next due dates instead of both landing on the same week
- **Every-N-days in reports**: Expenses with custom day intervals now appear in the Upcoming tab and show their computed next due date
- **Every-N-days anchor date**: Custom interval expenses can now set a start date in the expense editor so the system knows when to count from

### Added
- **Frontend test infrastructure**: Vitest setup with React Testing Library for frontend unit testing

## [v2.39.2] - 2026-02-23

### Fixed
- **Email reports missing expense data**: Coverage and Upcoming expense sections were hidden in email reports because CSS-only tabs don't work in email clients — now rendered as stacked inline sections
- **PDF reports missing upcoming expenses**: PDF reports only showed expense coverage items but completely omitted the Upcoming expenses section
- **Weekly expense due labels**: Upcoming expense due dates for weekly/biweekly items now show day-of-week and day-of-month (e.g., "Fri 27th") instead of just the day name

## [v2.39.1] - 2026-02-23

### Changed
- **Styled confirmation dialogs**: All native browser confirm/alert popups replaced with themed modal dialogs matching the app's dark trading UI
- **Toast notifications**: Error and success alerts now appear as styled toast notifications instead of browser popups

### Fixed
- **Expense fields not saved on create**: Due day, due month, and login URL were not being saved when creating new expense items (only when editing existing ones)

## [v2.39.0] - 2026-02-23

### Added
- **Expense due month**: Quarterly, semi-annual, and yearly expenses now support a due month selector so you can specify exactly when they're due (e.g., March 15th for annual insurance)
- **Day-of-week selector**: Weekly and biweekly expenses now show pill buttons to pick which day of the week they're due (Mon–Sun)
- **Biweekly start date**: Biweekly expenses can set a calendar anchor date so the "upcoming" tab knows which weeks they fall on
- **Expense login URLs**: Add an optional login URL to any expense — clicking the expense name in the HTML report opens the payment/login page in a new tab
- **Smart upcoming tab**: Upcoming expenses tab now handles weekly, biweekly, and multi-month frequencies correctly — not just monthly

## [v2.38.0] - 2026-02-22

### Added
- **Expense due days**: Set the day of month (1-31 or last day) when each expense is due
- **Upcoming expenses tab**: Report expense cards now have two tabs — "Coverage" (existing waterfall) and "Upcoming" (bills remaining this month sorted by due date)
- **Due day badges**: Expense list in the editor shows a compact "Due 15th" or "Due last" badge next to each item

## [v2.37.1] - 2026-02-22

### Fixed
- **AI summaries now visible in report viewer**: All three AI summary tiers (Simplified, Analysis, Technical) now display correctly when viewing reports in the app — CSS specificity issue prevented tab panels from appearing

### Added
- **`/code-quality` command**: New slash command to run comprehensive code quality sweeps across security, testing, architecture, dead code, and documentation
- **`code-hygiene` agent**: Audits dead code, modularization violations, hardcoded values, documentation gaps, and error handling anti-patterns
- **`regression-check` agent**: Diffs changes before shipping to flag deleted code, changed API contracts, and behavioral side effects

## [v2.37.0] - 2026-02-22

### Added
- **Semi-monthly and semi-annual expense frequencies**: Two new options for expenses that occur twice a month or twice a year
- **Pill-based frequency selector**: Expense editor now uses a clean pill button UI instead of a dropdown, making all frequency options visible at a glance
- **Custom frequency option**: "Custom" pill reveals an inline "Every ___ days" input for non-standard intervals

### Changed
- **Expense editor opens as overlay**: Add/edit expense form now appears as a centered overlay on top of the list, so you don't lose your scroll position with long expense lists
- **Deposit guidance shows incremental amount**: "Cover all listed expenses" line now includes the additional deposit beyond individually mentioned items, e.g. "~$12,345 total (+$3,456)"

### Fixed
- **Report AI summary tabs now work reliably**: Tab switching in report viewer no longer breaks intermittently
- **Custom expense categories available immediately**: Adding an expense with a custom category now shows it in the dropdown right away for the next expense

## [v2.36.4] - 2026-02-22

### Fixed
- **Report AI summary tabs now clickable**: Tabs were blocked by Content Security Policy; switched to blob URL rendering which bypasses CSP restrictions
- **Deposit calculation accounts for taxes**: Deposit suggestions now factor in tax withholding — shows how much trading capital to add so that after-tax returns cover expenses
- **Per-item deposit amounts**: Each uncovered expense shows the specific deposit needed, e.g. "Finish covering Insurance: deposit ~$2,400" and "Then cover Rent: deposit ~$21,800 more"

## [v2.36.3] - 2026-02-22

### Changed
- **Granular deposit guidance**: Expense reports now show targeted suggestions like "Finish covering Insurance: $165 more needed" and "Next: Rent ($1,500)" instead of just a total deposit figure
- Deposit guidance appears in HTML reports, PDFs, and AI summaries

## [v2.36.2] - 2026-02-22

### Changed
- **Tabbed AI summaries in reports**: The three AI analysis tiers (Simplified, Performance Analysis, Technical) now appear as clickable tabs instead of stacked sections
- **Email reports show single tier**: Emails display only the recipient's preferred analysis tier for a cleaner reading experience

### Fixed
- **Report delivery status**: Reports generated from schedules with no email recipients now correctly show "Manual" instead of getting stuck on "Pending"

## [v2.36.1] - 2026-02-22

### Fixed
- **Expenses goal creation**: Goal form no longer stays open after creating an expenses goal (async lazy-load crash)
- **Expense editor auto-opens**: After creating an expenses goal, the expense items editor opens automatically so you can start adding items right away

## [v2.36.0] - 2026-02-22

### Added
- **Expenses goal type**: New goal type that tracks itemized living expenses and measures how close your trading income is to covering them
- **Expense items management**: Add, edit, and delete individual expense items with flexible frequencies (daily, weekly, biweekly, every N days, monthly, quarterly, yearly)
- **Coverage waterfall**: Reports show which expenses are covered, partially covered, or uncovered by your income — sorted from cheapest to most expensive
- **Tax withholding**: Optional tax percentage deducted from income before expense coverage comparison
- **Automatic normalization**: All expense items normalized to your chosen period (weekly, monthly, quarterly, yearly) regardless of individual billing frequency
- **12 default expense categories**: Housing, Utilities, Transportation, Food, Insurance, Healthcare, Subscriptions, Entertainment, Education, Debt, Personal, Other — plus custom categories
- **Expense coverage in reports**: HTML and PDF reports include a detailed expense card with coverage progress bar, itemized waterfall table, and deposit-to-go suggestion
- **AI summary integration**: AI analysis now includes expense coverage data when summarizing reports with expenses goals

## [v2.35.1] - 2026-02-22

### Changed
- **Goal trend charts now appear in generated reports**: Trend line visualizations (actual vs ideal trajectory) are embedded directly in HTML and PDF reports instead of the Goals tab
- **Goals tab simplified**: Removed interactive trend chart from the Goals tab — goals are now clean and focused on targets

## [v2.35.0] - 2026-02-22

### Added
- **Goal trend line chart**: Visual progress tracking for financial goals — shows actual portfolio value vs. ideal trajectory over time with an interactive chart
- **Daily goal progress snapshots**: Automatic daily capture of goal progress during the account snapshot cycle for historical trend data
- **Auto-backfill on first view**: Existing goals automatically reconstruct historical progress from account value snapshots when you first view their trend
- **Smart on-track detection**: Chart shows whether you're ahead or behind your target trajectory with color-coded status badges

## [v2.34.1] - 2026-02-22

### Added
- **Development workflow commands**: New slash commands `/primer`, `/generate-prp`, `/execute-prp`, and `/fix-github-issue` for structured development workflows
- **Validation and documentation agents**: Automated code quality gating and architecture documentation sync
- **Domain knowledge reference**: Trading domain specifics (budget calculation, AI allocation flow) now in a dedicated reference doc

### Changed
- **Restructured project guide**: Cleaner, more focused development instructions with clear philosophy, rules, and architecture reference

## [v2.34.0] - 2026-02-22

### Added
- **Password visibility toggle on login**: Eye icon to show/hide password while typing, auto-hides after 5 seconds
- **TradingView chart loading indicator**: Spinner overlay while the chart widget downloads and initializes
- **Max Synthetic Candles % setting**: New bot-level filter to skip pairs with too many gap-filled candles during analysis
- **Broken articles "Retry All"**: When filtering to Broken articles, "Read All" becomes "Retry All" and re-attempts TTS instead of skipping

### Fixed
- **Modal buttons hidden behind mini player**: Modals now render above the article reader mini player
- **Number input snapping to 0**: Editing deal settings (take profit, safety orders, etc.) no longer snaps to 0 when clearing the field
- **Category filter resetting source selection**: Changing news/video categories no longer clears your source filter
- **"All" category button toggling confusingly**: "All" now always selects all categories instead of toggling to a single category

### Changed
- **Indicator logs responsive on mobile**: Filters wrap, condition details stack vertically, modal uses full viewport width
- **Bot config modal responsive on mobile**: Capped to viewport width, reduced padding, action buttons wrap
- **Balance columns readable on mobile**: Narrower columns, smaller text, BTC values show 6 decimals instead of 8

## [v2.33.0] - 2026-02-22

### Added
- **Video tab pagination**: Videos now load 50 at a time instead of all ~4000 at once, dramatically reducing thumbnail requests and page load time. Pagination controls match the article tab style. "Play All" and the playlist dropdown still use the full filtered list.

## [v2.32.8] - 2026-02-20

### Fixed
- **YouTube videos and news cleanup working again**: A timezone mismatch caused the video/article cleanup to crash, which broke the entire refresh cycle. Videos and news articles now refresh normally.

## [v2.32.7] - 2026-02-20

### Fixed
- **Crossing detection now uses candle data instead of stale cache**: Crossing above/below conditions (e.g., "MACD cross above 0") were comparing against cached values from a previous check cycle, which could be stale after service restarts or long gaps. Now compares the two most recent closed candles — a crossing only fires when it actually happened on the latest candle close.

## [v2.32.6] - 2026-02-20

### Fixed
- **Increasing/Decreasing conditions now work**: These operators were available in the condition builder but silently ignored at runtime — they always returned false. Now properly compares current vs previous closed candle values.
- Condition logs now show both previous and current values for increasing/decreasing checks (e.g., "48.2 → 52.3 ↑") instead of just one number

## [v2.32.5] - 2026-02-20

### Fixed
- Editing an existing bot no longer fails with "Please select an account" — the bot's existing account is preserved during updates

## [v2.32.4] - 2026-02-20

### Added
- Report title (schedule name) now appears in generated HTML reports, PDFs, and email subject lines instead of generic "Performance Report"

## [v2.32.3] - 2026-02-20

### Fixed
- Report viewer (eye icon) was broken — clicking it did nothing due to missing eager-load on schedule relationship

## [v2.32.2] - 2026-02-20

### Changed
- Report history table now shows the report name alongside frequency for easier identification

## [v2.32.0] - 2026-02-20

### Added
- **Auto wrap-up for period-start days**: When a report runs on the 1st of the month (MTD) or Monday (WTD), it automatically wraps up the full prior period instead of covering just one day. Solves the "missed last-day trades" problem in 24/7 crypto markets.
- **Three-state day toggle**: Period-start days (1st, Monday) cycle through amber (wrap-up), blue (standard), and deselected. Other days remain the normal two-state toggle.
- **Day picker legend**: Color key appears below the day picker explaining amber (wraps up prior period) vs blue (standard) when relevant

## [v2.31.3] - 2026-02-20

### Changed
- Report history "Created" column now shows the time in your local timezone (e.g., "Feb 20, 2026 11:53 PM")

## [v2.31.2] - 2026-02-20

### Fixed
- **PDF generation failing on Unicode characters**: AI summaries containing en-dashes, smart quotes, or other Unicode characters would crash PDF generation — now sanitized to Latin-1 equivalents

## [v2.31.1] - 2026-02-20

### Fixed
- **Goal lookback controlled by schedule**: Income goal projections now use the report schedule's period window (WTD, MTD, trailing N days, etc.) instead of a separate lookback setting on each goal — one place to control how far back reports look

### Removed
- Lookback Window dropdown from goal form (redundant with schedule-level period window)
- Lookback badge from goal cards on Reports page

## [v2.31.0] - 2026-02-20

### Added
- **Flexible report scheduling**: Replace the rigid frequency dropdown with two independent controls — pick exactly when reports run (specific weekdays, days of month, quarterly/yearly dates) and how far back they look (full prior period, WTD, MTD, QTD, YTD, or trailing N days/weeks/months/years)
- **Multi-day schedules**: Weekly schedules can run on multiple days (e.g., Mon + Wed), monthly on multiple dates (e.g., 1st & 15th), with "Last day" option for month-end reports
- **Ad-hoc reports don't affect schedule**: Manually generating a report no longer advances the schedule's next run time — your scheduled cadence stays intact

### Changed
- Schedule cards now display a human-readable description (e.g., "Every Mon, Wed - full prior period") instead of a single word

## [v2.30.0] - 2026-02-19

### Added
- **Goal date picker**: Set a specific target date for goals instead of just month presets — custom date input with prominent blue badge display on goal cards
- **Deposit/withdrawal tracking**: Automatically fetches deposits and withdrawals from Coinbase and stores them locally for accurate performance analysis
- **True PnL in reports**: Reports now show net deposits, adjusted account growth (excluding capital injections), and transfer counts — so you can see real trading performance separate from money added/removed
- **AI summary awareness**: AI-generated report summaries now factor in deposits and withdrawals, explicitly noting when account growth includes capital movements
- **Dashboard deposit note**: When deposits occurred in the last 30 days, a subtle info bar appears below the projection table explaining the capital context
- **Account value chart markers**: Deposit and withdrawal events appear as arrow markers on the account value chart so you can see exactly when capital was added or removed
- **Transfer management API**: Full REST API for syncing, listing, and manually entering transfers — with automatic daily background sync from Coinbase
- **Manual transfer entry**: Add transfers manually for deposits/withdrawals the API can't see

### Changed
- **Report trade count label**: Now shows "Total Trades (last Nd)" with the actual period length for clarity

## [v2.29.0] - 2026-02-19

### Added
- **Experience-level reports**: Each email recipient can be tagged as Beginner, Comfortable, or Experienced — the AI generates three summary tiers in a single call, and each recipient's email highlights their level's analysis with the others still accessible
- **Report delete**: Delete reports from the history tab with a confirmation prompt
- **Coin review scheduler**: Weekly AI-powered coin categorization now runs automatically inside the backend (no more external timer)

### Changed
- **Email branding**: Report emails now use the brand accent color instead of hardcoded blue for headers and AI section highlights
- **Tab persistence**: Active tab on the Reports page now survives page refresh and navigation
- **Gemini model updated**: Switched from deprecated `gemini-1.5-pro` to `gemini-2.0-flash` across all AI services (reports, coin review, grid optimizer)

### Fixed
- **AI report summaries not generating**: Gemini provider was failing silently due to deprecated model name — now uses `gemini-2.0-flash` and logs provider errors at warning level instead of debug

## [v2.28.1] - 2026-02-19

### Added
- **Performance disclaimer**: Income goal projections now include a professional disclaimer that past performance does not guarantee future results, both in the HTML report card and in AI-generated summaries

## [v2.28.0] - 2026-02-19

### Added
- **Income Goals**: New goal type that tracks your earning rate — set a target like "$1,000/month" and reports project your current income both linearly and with compounding, plus advise how much additional capital to deposit to reach the goal
- Configurable lookback window for income calculations (7/14/30/90/365 days or all-time)
- Income goal cards in reports show daily average, linear/compound projections, and deposit-needed estimates

### Fixed
- **Report account value**: Performance reports no longer include paper trading or inactive accounts when calculating total account value — previously inflated values by counting simulated accounts

## [v2.27.0] - 2026-02-19

### Added
- **Performance Reports & Goals**: Full reporting system with customizable financial goals (balance, profit, or both targets in USD/BTC), scheduled report generation (daily through yearly), AI-powered analysis summaries using your own AI provider credentials, and email delivery with PDF attachments
- **Report History**: View and download past reports in-app with HTML preview and PDF download
- **Goal Progress Tracking**: Visual progress bars showing on-track status relative to time elapsed, integrated into reports
- **Period-on-Period Comparison**: Reports automatically include prior period data for trend analysis
- **GitHub link on login page**: "Zenith Grid" text on the login page now links to the open source repository

## [v2.26.9] - 2026-02-19

### Fixed
- **Auto-buy BTC now actually executes**: Fixed three layered bugs preventing auto-buy from converting USD to BTC:
  1. Logs were invisible (uvicorn suppressed logger output)
  2. Coinbase order responses were parsed incorrectly — order_id was always None, failures were silently ignored
  3. Sending 100% of available balance failed because Coinbase needs room for taker fees (~0.6%)
- **Portfolio sell now returns real order details**: Manual "Sell to USD/BTC" was silently swallowing Coinbase errors and returning null order IDs
- **Account consolidation fee buffer**: USD-to-BTC consolidation now reserves 1% for exchange fees

## [v2.26.7] - 2026-02-19

### Fixed
- **Auto-buy logging now visible**: Auto-buy monitor messages (balance checks, triggers, order placements) now appear in production logs — previously invisible due to uvicorn logger configuration

## [v2.26.6] - 2026-02-19

### Fixed
- **Portfolio sell buttons now work**: Fixed "Sell to BTC" and "Sell to USD" failing with "Failed to execute market sell" — Coinbase API requires uppercase side parameter
- **Auto-buy BTC now executes**: Fixed auto-buy monitor silently failing when open USD positions existed due to referencing a nonexistent field; added visible logging so auto-buy activity shows in logs
- **Sell uses selected account**: Portfolio sell now targets the currently selected account instead of always using the default

## [v2.26.5] - 2026-02-19

### Fixed
- **Portfolio balances now match Coinbase**: Refresh button bypasses all backend caches and fetches live data directly from Coinbase
- **Faster portfolio updates**: Auto-refresh interval reduced from 60s to 30s, data refreshes on tab focus and page navigation
- **Bot action menu cut off**: Fixed dropdown menu on the Bots page overflowing off-screen — "Cancel All Deals", "Sell All at Market", and "Delete" options were hidden when many accounts existed

## [v2.26.4] - 2026-02-19

### Fixed
- **Bot action menu cut off**: Fixed dropdown menu on the Bots page overflowing off-screen — "Cancel All Deals", "Sell All at Market", and "Delete" options were hidden when many accounts existed. Menu now scrolls and positions correctly on all screen sizes.

## [v2.26.3] - 2026-02-19

### Fixed
- **News page loading**: Fixed regression where news articles failed to load — page_size=0 (return all) was incorrectly rejected as invalid
- **TTS audio playback**: Fixed Content-Security-Policy blocking blob: audio URLs used by the article reader

### Security
- **Server-side token revocation**: Logout now invalidates the token server-side — stolen tokens can no longer be reused
- **Password change invalidates all sessions**: Changing or resetting your password immediately logs out all other devices
- **WebSocket connection limits**: Each user is now limited to 5 concurrent WebSocket connections, with 4KB message size limit and 5-minute idle timeout
- **Image path traversal guard**: Added defense-in-depth path validation on the article thumbnail endpoint

## [v2.26.2] - 2026-02-19

### Security
- **Login timing attack fixed**: Response time is now identical whether an email exists or not, preventing username enumeration
- **MFA brute-force protection**: TOTP and email MFA verification endpoints now rate-limit to 5 attempts per token within 5 minutes
- **Nginx security headers**: Added HSTS (Strict-Transport-Security) and Content-Security-Policy headers
- **Nginx rate limiting**: Auth endpoints limited to 5 req/min, API endpoints to 30 req/s per IP — floods are blocked before reaching the application
- **Request size limit**: Added 10MB max body size in nginx to prevent memory exhaustion from oversized POST bodies
- **Unbounded page_size fixed**: News endpoint now clamps page_size to 200 max, preventing full-table dumps
- **Settings endpoint restricted**: Individual settings lookup now requires superuser access
- **Article flagging restricted**: Mark-article-issue endpoint now requires superuser access
- **Per-user article fetch rate limit**: External article content extraction limited to 30 per user per hour
- **Per-username login rate limiting**: Login attempts now tracked by both IP and email — rotating IPs can't bypass the limit
- **Per-email forgot-password rate limiting**: Password reset requests limited to 3 per email per hour
- **WebSocket timeout reduced**: Idle WebSocket connections now timeout after 5 minutes instead of 24 hours

## [v2.26.1] - 2026-02-19

### Changed
- **Architecture documentation overhaul**: Updated architecture.json, ARCHITECTURE.md, and README.md to reflect the current state of the application — added 13 missing migrations, 7 missing services, 5 missing models, 16 sentiment card components, multi-exchange support, MFA/email features, and TTS article reader
- **README modernized**: Added Security & Multi-User section, Multi-Exchange Support section, expanded features comparison table, updated roadmap with completed milestones, fixed stale URLs and descriptions

## [v2.26.0] - 2026-02-19

### Added
- **Parallel bot processing**: Bots now process concurrently (up to 5 at a time) instead of sequentially — 3-5x faster cycle times for multi-bot setups
- **Thundering herd prevention**: When cached prices/products expire, only one request fetches fresh data while others wait for the result — eliminates redundant API calls under load
- **Candle chart caching**: The charting endpoint now caches candle data with per-timeframe TTLs — multiple users viewing the same chart no longer trigger duplicate API calls
- **Rate limiter self-cleaning**: Login/signup/password-reset rate limiters now prune stale entries hourly to prevent slow memory growth

### Fixed
- **Exchange client cache race condition**: Added async locking to prevent duplicate client creation when multiple requests hit the same account concurrently
- **Monitor exchange cache race condition**: Same double-checked locking pattern applied to the bot monitor's per-account exchange cache
- **Candle cache shared across users**: Candle data (which is public/identical for all users) no longer includes account ID in cache keys — with 5 users trading the same pair, candle fetches drop from 5x to 1x
- **Unbounded cache growth**: Indicator and scheduling caches now prune entries for deleted/deactivated bots each cycle

## [v2.25.3] - 2026-02-19

### Fixed
- **"Full articles" filter now works**: The `content_scrape_allowed` field was being stripped from API responses by the Pydantic response model, so the frontend filter had no data to filter on — added the field to the response schema

## [v2.25.2] - 2026-02-19

### Changed
- **"Summary only" badge on article cards**: Renamed from "RSS" to "Summary only" with amber styling to clearly indicate articles that only have a summary (source blocks full content scraping)
- **Filter tooltip updated**: "Full articles" button tooltip now describes hiding summary-only articles instead of referencing RSS

## [v2.25.1] - 2026-02-19

### Changed
- **Source badge colors now driven by API category**: Source badges on articles, videos, and mini-players derive their color from the backend category field instead of a hardcoded frontend mapping — new and custom sources automatically get correct category colors

### Removed
- **Hardcoded source-to-category dictionaries**: Deleted ~100 lines of duplicated frontend mappings (SOURCE_CATEGORY, VIDEO_SOURCE_CATEGORY) that had to be manually kept in sync with the database

## [v2.25.0] - 2026-02-19

### Added
- **47 mainstream news sources**: BBC, NPR, CBS News, NBC News, ABC News, PBS NewsHour, The Hill, and Politico across World, Politics, Nation, Business, Technology, Entertainment, Sports, Science, and Health categories
- **RSS badge on article cards**: Articles from RSS-only sources (no in-app reader/TTS) now show a muted "RSS" badge next to the source name
- **"Full articles" filter toggle**: Button in the filter bar hides RSS-only articles so users can browse only sources that support full in-app reading and TTS; persists to localStorage

### Changed
- **Replaced frozen CNN feeds**: CNN RSS feeds (stale since Aug 2024) replaced with active feeds from BBC, NPR, CBS, NBC, ABC, PBS, The Hill, and Politico

### Removed
- **CNN RSS feeds**: 7 CNN category feeds dropped (rss.cnn.com returns stale content frozen since August 2024)

## [v2.24.0] - 2026-02-19

### Added
- **7 CNN RSS feeds**: CNN World, CNN Politics, CNN US, CNN Business, CNN Tech, CNN Entertainment, CNN Health — each mapped to its matching category
- **Politics category**: New news category slotted between World and Nation

### Changed
- **Equidistant category colors**: Rebalanced the 12-category color spectrum — Health moved from emerald to teal, Politics uses sky — so hues are evenly spaced across the Tailwind palette

## [v2.23.2] - 2026-02-19

### Fixed
- **URL scheme normalization for custom sources**: Bare domains like `cnn.com` are now automatically prefixed with `https://` before robots.txt checks, deduplication, and storage. Applies to `add_custom_source`, `check_robots`, and `normalize_feed_url`

## [v2.23.1] - 2026-02-19

### Fixed
- **robots.txt check: unreachable domains no longer show green checkmarks**: Connection-level failures (SSL errors, DNS failures, connection refused) now correctly block adding the source instead of defaulting to "all allowed"
- **Friendly error messages**: Raw SSL/DNS exception text replaced with human-readable messages (e.g., "SSL/TLS connection failed" instead of `[SSL: TLSV1_UNRECOGNIZED_NAME]...`)

## [v2.23.0] - 2026-02-19

### Added
- **robots.txt validation for custom sources**: When adding a custom news source, the system now fetches and parses the domain's robots.txt to determine RSS feed access, article scraping permissions, and crawl delay
- **"Check Source" button** in Add Custom Source form: Users can preview the robots.txt policy before adding — shows green (full access), amber (RSS-only), or red (blocked) status panel
- **Backend enforcement**: Custom news sources that block RSS access are rejected at the API level. Permitted sources automatically get `content_scrape_allowed` and `crawl_delay_seconds` set from robots.txt
- **New `/api/sources/check-robots` endpoint**: Authenticated POST endpoint that returns parsed robots.txt policy for any URL

## [v2.22.0] - 2026-02-19

### Added
- **Per-source content scraping policies**: robots.txt audit of all 47 news sources. Sources that block AI bots/scrapers are now marked RSS-only (`content_scrape_allowed=0`) — RSS feeds still work, but article body scraping is blocked. 26 sources marked RSS-only
- **Per-domain crawl delays**: Sources with specific crawl-delay in robots.txt are respected (e.g., Bitcoin Magazine 5s, SCMP 10s). Module-level tracking prevents hammering
- **20 new permissive sources**: 9 crypto (NewsBTC, CryptoPotato, Bitcoinist, U.Today, CoinJournal, The Crypto Basic, Crypto Briefing, Watcher Guru, Blockchain.News), 5 world (VOA News, Global Voices, RFE/RL, Africanews, SCMP), 6 science (Quanta Magazine, ScienceAlert, Futurism, Live Science, Space.com, Smithsonian Magazine)
- **SOURCE_SCRAPE_POLICIES dict** in database.py: Centralized policy definitions that seed function syncs to DB on every startup

### Removed
- **8 dropped sources**: Reddit r/CryptoCurrency, Reddit r/Bitcoin, Reddit r/artificial (ToS prohibit scraping), BBC World, The Guardian World, Al Jazeera (explicit legal prohibitions), New Scientist (aggressive anti-bot), The Block (broken feed + anti-scrape)

### Fixed
- **Stale frontend category map entries**: Removed leftover `ft_markets`, `marketwatch`, `reuters_finance`, `techcrunch` entries from newsUtils.tsx

## [v2.21.1] - 2026-02-19

### Changed
- **Video filter labels**: News Videos tab now shows "Watched/Unwatched" instead of "Read/Unread" for filter pills, bulk action buttons, and per-video eye button tooltips

## [v2.21.0] - 2026-02-19

### Added
- **Fetch once, never re-fetch**: Backend now persists `content_fetch_failed` flag on articles when external content extraction fails. Subsequent requests return instant failure from cache — no external network call. Prevents hammering failing sources
- **content_fetch_failed migration**: Backfills existing broken articles (`has_issue=1 AND content IS NULL`) so they're never re-fetched

### Changed
- **Retry button → Regenerate audio**: The "Retry full article" button now says "Regenerate audio" and regenerates TTS from existing text (content or summary) without any external fetch
- **Single fetch replaces exponential backoff**: Frontend no longer retries content fetch 4 times with increasing delays. One fetch attempt is sufficient since failures are now persisted server-side

### Removed
- **medicalxpress.com source**: Removed from all source lists, seed data, and category maps. Cleanup migration deletes existing articles, TTS cache, and source record. medicalxpress blocked our EC2 IP after repeated fetch attempts

## [v2.20.4] - 2026-02-19

### Fixed
- **TTS cache falsely invalidated for old records**: v2.20.2 content_hash check treated NULL hash (all pre-existing TTS) as a mismatch, causing regeneration on first play. For articles where the source site now blocks our server, this replaced full-content audio with summary-only audio. Fix: only invalidate when a hash exists AND differs

## [v2.20.3] - 2026-02-19

### Fixed
- **Broken articles skip instead of showing retry button**: Clicking a `has_issue` article auto-skipped to the next article before the mini-player could mount, making the retry button unreachable. Auto-skip now only fires during playlist auto-advance — user-initiated clicks always show the mini-player with the retry button visible. Also clears `has_issue` if the content fetch succeeds on open (not just on explicit retry)

## [v2.20.2] - 2026-02-19

### Fixed
- **TTS cache ignores text changes**: `_get_or_create_tts()` cached audio by `(article_id, voice)` only. When article content changed (e.g., retry fetched full text after initial summary-only), stale summary audio was returned. Cache now stores a `content_hash` (MD5-8) and invalidates on mismatch — deletes old audio file + DB record, regenerates from new text

## [v2.20.1] - 2026-02-19

### Fixed
- **TTS audio cache-buster**: Browser was serving stale (short) audio after article content was re-extracted. Audio URLs now include `?v={content_hash}` so the browser fetches fresh audio when the underlying text changes

## [v2.20.0] - 2026-02-19

### Added
- **Retry button for broken articles**: Articles flagged as `has_issue` or playing summary-only now show a blue "Retry" button in the mini-player (both expanded and collapsed modes). Clicking re-attempts full content extraction; on success, clears the broken flag and plays the full article
- **Persistent article content cache**: Extracted article text is now stored in the database (`news_articles.content` column). All users share the same cache — content is fetched once via trafilatura, then served from DB on all subsequent requests. Eliminates redundant fetches and survives backend restarts
- **TTS cleanup on article deletion**: When articles age out (>7 days), their TTS audio cache directories and DB records are now deleted alongside image files. Prevents orphaned files from accumulating on disk

### Fixed
- **setup.py lint cleanup**: Fixed all 154 flake8 violations (E302, E501, E128) — formatting only, no logic changes

## [v2.19.0] - 2026-02-18

### Added
- **Summary-only indicator**: Amber "Summary only" badge in mini-player (expanded + collapsed) when content extraction fails and falls back to RSS summary
- **Content fetch retry with backoff**: Article content now retries 4 times with exponential backoff (0s, 1.5s, 3s, 6s) before falling back to summary

### Changed
- Articles that fall back to summary are now auto-flagged as `has_issue` (appear in Broken filter)

### Fixed
- **Flake8 lint cleanup**: Fixed all 145 E501 (line too long) violations and 1 F401 (unused import) across 28 backend files. Formatting only — no logic changes

## [v2.18.9] - 2026-02-18

### Fixed
- **Version reporting accuracy**: Backend now snapshots the git version at startup and serves it from memory. Previously, `git describe --tags` ran on every API call, so pushing a new tag caused the old (still-running) backend to report the new version before being restarted — triggering premature update toasts

## [v2.18.8] - 2026-02-18

### Fixed
- **Version toast stability**: Now verifies the server is fully stable before showing the update notification. Performs 3 health checks over 20 seconds — all must return the same new version before prompting the user to reload

## [v2.18.7] - 2026-02-18

### Fixed
- **Resume from where you left off**: Session now saves playback position (every 5s), voice, and speed. On resume, restores the same voice and seeks to the saved position instead of starting the article over from the beginning

## [v2.18.6] - 2026-02-18

### Fixed
- **Version update toast timing**: Toast now waits 5 seconds and re-verifies the server is responding before prompting. Prevents showing "New Version Available" while the backend is still restarting

## [v2.18.5] - 2026-02-18

### Added
- **"Broken" filter pill**: New filter option alongside All/Unread/Read to show articles flagged with playback issues. Amber-tinted when active. Articles tab only

### Fixed
- **Issue badge always visible**: Amber AlertCircle badge now shows on flagged articles regardless of read/unread status (was hidden on read articles). Takes visual priority over the seen checkmark

## [v2.18.4] - 2026-02-18

### Fixed
- **Resume prompt after refresh**: Session was silently failing to save because the full 12k+ article playlist exceeded localStorage's 5MB quota. Now saves only a 50-article window ahead of current position (~25KB)

## [v2.18.3] - 2026-02-18

### Fixed
- **Article card click during playback**: Clicking an article that's already playing now expands the mini-player instead of restarting the article from the beginning

## [v2.18.2] - 2026-02-18

### Fixed
- **Optimistic mark-as-read**: Clicking the eye button now updates the UI instantly instead of waiting for a full data refetch (was re-downloading ~6MB of articles on every click). Reverts automatically if the API call fails
- **Nginx gzip compression**: Enabled gzip for JSON, JS, CSS, and other text types. News API response compressed from 6.5MB to 1.8MB (72% reduction)

## [v2.18.1] - 2026-02-18

### Added
- **"Powered by Zenith Grid" branding**: Subtle footer text on Login page, About modal, main app footer, and maintenance page

### Fixed
- **TTS retry before flagging**: Articles now get one retry before being flagged as having issues. First TTS error retries after 3s; only flags and skips on second failure (4s delay). Content fetch also retries once (1.5s) before giving up
- **Maintenance page branding**: Updated and synced `maintenance.html` to nginx server root

## [v2.18.0] - 2026-02-18

### Added
- **Continuous play toggle**: ON by default for "Read All", OFF for single article clicks. Repeat icon button in mini-player controls. When OFF, playback stops after each article but mini-player stays visible for manual control
- **Resume-on-refresh prompt**: Instead of silently auto-resuming TTS after page refresh, shows "Continue where you left off?" banner with Resume/Dismiss buttons
- **Article issue tracking**: `has_issue` flag on news articles for TTS failures. Amber AlertCircle badge on affected cards and playlist items. Backend `POST /api/news/article-issue` endpoint
- **Auto-skip failed articles**: TTS errors auto-flag the article and skip after 2s delay. Content fetch failures (no content AND no summary) skip after 1s. Known-bad articles skipped instantly (300ms) on future plays
- **Full retention period in News**: Removed 500-article cap — users now see all articles within their retention window (14 days default or custom override). Backend `page_size=0` returns all articles; client-side filtering + pagination handles display

### Fixed
- Mini-player now stays visible when article finishes with continuous play OFF (was disappearing)
- Missing `id` field in 2 of 4 ArticleItem construction points in News.tsx (article dropdown, text body click)
- `togglePlayPause` now handles stopped-but-visible state (replays current article)

## [v2.17.0] - 2026-02-18

### Added
- **Read/seen tracking for news articles and videos**: Per-user tracking of which articles and videos have been consumed. Polymorphic `user_content_seen_status` table with `content_type` discriminator scoped by `user_id`
- **Seen filter pills**: Three-state toggle (All / Unread / Read) above the news grid, with separate state for articles and videos tabs. Filter state persisted to localStorage
- **Seen indicators on cards**: Subtle check badge (top-left corner) and dimmed title on read articles/videos. Full card remains clickable
- **Per-card seen toggle**: Eye/EyeOff button on each article and video card to manually mark as read/unread
- **Bulk mark read/unread**: "Mark all read" / "Mark all unread" button operates on all currently filtered and visible items
- **Auto-mark on TTS completion**: Articles automatically marked as read when TTS finishes playing them
- **Auto-mark on reader open**: Articles marked as read when opened in the article reader
- **Auto-mark on video end**: Videos marked as read when YouTube player reaches the end
- **Backend API endpoints**: `POST /api/news/seen` (single) and `POST /api/news/seen/bulk` for marking content seen/unseen, with SQLite upsert-on-conflict handling
- **Video ID in API response**: `video_to_item()` now includes `id` field for seen tracking

## [v2.16.0] - 2026-02-18

### Added
- **Full rebrand to BTC-Bot**: "Big Truckin' Crypto Bot" identity across login, header, emails, maintenance page, favicon, about modal, and all auth screens. Truck icon replaces Activity icon throughout
- **Dynamic branding system**: All brand values (name, tagline, colors, images) loaded from `branding/custom/brand.json` — no hardcoded strings. New users copy `branding/template/` to get started. Backend serves `/api/brand` (public) and `/api/brand/images/` endpoints
- **Theme toggle**: Electric Blue Neon (`#00d4ff`) and Classic Blue (`#3b82f6`) themes via CSS custom properties. Toggle in Settings > Appearance, persists to localStorage. Brand config sets default theme for new users
- **BrandContext + ThemeContext**: React contexts provide `useBrand()` and `useTheme()` hooks to all components. Brand config fetched once from API, theme applied via CSS class on document root
- **Branding folder structure**: `branding/template/` (tracked, Zenith Grid defaults) + `branding/custom/` (gitignored, user's brand). README with full setup instructions

### Changed
- Email templates now use brand service for name, tagline, and copyright instead of hardcoded values
- FastAPI title, API root message, and TOTP issuer all read from brand config dynamically
- Tailwind extended with `theme-*` color utilities mapped to CSS variables and `neon`/`neon-sm` box shadows

## [v2.15.0] - 2026-02-18

### Added
- **"New Version Available" reload notification**: After a deployment, users with the app already open see a persistent amber toast prompting them to reload. Detected via WebSocket reconnect (fires ~5s after backend restart) and periodic 5-minute polling. Dismissing the toast allows it to reappear on the next check until the user actually reloads. Extends the Toast system with `persistent` flag, action buttons, and `'update'` type styling

## [v2.14.1] - 2026-02-18

### Fixed
- **TTS fails on long articles**: Increased TTS text limit from 15,000 to 50,000 characters — long review articles (e.g. drone roundups) no longer return 422 Unprocessable Entity
- **Maintenance page 403**: Moved `maintenance.html` to `/usr/share/nginx/html/` so nginx can serve it without traversing the user's home directory (was getting 403 Forbidden due to `700` perms on `/home/ec2-user`)

### Changed
- **Maintenance page auto-retry**: Page now counts down from 60 seconds and auto-reloads, in addition to the manual Retry button

## [v2.14.0] - 2026-02-18

### Added
- **Sample bots section**: Bots page now shows 8 pre-built bot templates (4 BTC + 4 USD) between the P&L chart and bot list — BB% Recovery, RSI Runner, AI Autonomous, and MACD Crossover strategies with real configs. View opens read-only modal, Copy pre-fills the create form. Collapsible with state saved in localStorage
- **Read-only modal mode**: BotFormModal now supports `readOnly` prop — disables all inputs via fieldset, hides validation, changes submit to "Close"

### Fixed
- **Changelog 401 error**: AboutModal used raw `fetch()` without JWT token to hit the auth-protected `/api/changelog` endpoint. Replaced with authenticated `api.get()` — changelog now loads correctly
- **Ship-it tag placement**: Tags were placed on dev branch commits before merging, causing `git describe` to show `vX.Y.Z-1-g<hash>` on main. Moved tag step to after merge so it lands on the merge commit. Fixed existing v2.13.0 tag

## [v2.13.0] - 2026-02-18

### Added
- **TTS volume slider**: Volume control in the TTS player settings dropdown — slider from 0-100% with mute/unmute toggle, persists across sessions via localStorage
- **Article playlist hover-to-scroll**: Hovering over articles in the TTS reading queue now scrolls to and highlights the article in the news list, automatically navigating to the correct pagination page if needed (matches video player behavior)
- **Persistent portfolio cache**: Portfolio data survives backend restarts via JSON file cache at `backend/.portfolio_cache/` — loads in ~1ms instead of re-fetching from Coinbase

### Changed
- **40x portfolio speed improvement**: Portfolio endpoint now uses Coinbase breakdown's built-in `total_balance_fiat` instead of making 30+ individual price API calls. Fresh fetch dropped from ~25s to ~0.6-1.4s
- **Sparkline charts 50% taller**: Dashboard carousel sparklines increased from 36px to 54px height, now pinned to card bottom with consistent positioning so eyes don't scan up and down when scrolling through cards

### Fixed
- **Dashboard/Bots portfolio skeleton stuck**: App header and Dashboard showed infinite pulsing grey boxes because the portfolio query was gated on `selectedAccount` (null during initial render). Added fallback to singular endpoint like Positions/Bots pages already use
- **Sparkline charts not rendering in PROD**: ResizeObserver never fired in production builds; replaced with `requestAnimationFrame` deferred mount

## [v2.12.5] - 2026-02-17

### Fixed
- **MFA mobile page eviction**: Switching to authenticator app on mobile caused the browser to evict the page from memory, losing MFA state and trapping users in a login loop. MFA challenge state now persists to `sessionStorage` (survives page reload, cleared on browser close)
- **News "1/500" on fresh mobile browsers**: Default category filter was `CryptoCurrency` only, so fresh browsers with no saved preferences saw nearly no articles. Default now selects all categories
- **Tab badges showed unfiltered count**: Article/video tab badges showed raw API total instead of filtered count, creating a confusing mismatch (e.g., badge "500" but only 1 article visible)

### Added
- **News retention info visible**: Pagination footer now shows "(last 14 days, min 5 per source)" so users understand the article retention policy. Backend includes `retention_days` in API response

## [v2.12.4] - 2026-02-17

### Fixed
- **Balances 500 error with multiple accounts**: `scalar_one_or_none()` crashed when a user had multiple active CEX accounts ("Multiple rows were found when one or none was required"). Added `.limit(1)` to 9 queries across 7 files — fixes "In Pos.", "In Grids", and "Available" columns showing "..." on the Active Deals page
- **Portfolio loading skeleton condition**: Changed from `isLoading && !portfolio` to `!portfolio` — React Query sets `isLoading=false` for disabled queries, so the skeleton never appeared when waiting for account selection

## [v2.12.3] - 2026-02-17

### Added
- **Service qualifier for bot.sh restart**: `--dev` restart now requires `--back-end`, `--front-end`, or `--both` to specify which service(s) to restart. Prevents unnecessary frontend restarts when only backend Python changed

### Fixed
- **Account Value loading skeleton**: Dashboard header and Account Value card now show animated pulse placeholders while portfolio data loads, instead of displaying misleading zeros
- **Rate limit messages include retry time**: All 4 rate limiters (login, signup, forgot-password, resend verification) now tell users exactly when they can try again ("Try again in X minutes") with standard `Retry-After` HTTP header

### Changed
- **Updated all documentation**: README.md, QUICKSTART.md, DEVELOPMENT_GUIDELINES.md, CLAUDE.md, and slash commands updated to reflect new `--back-end`/`--front-end`/`--both` syntax

## [v2.12.2] - 2026-02-17

### Fixed
- **"No accounts configured" on first login**: AccountProvider was mounted outside AuthProvider, so the accounts query fired before authentication completed. Moved AccountProvider inside the auth-gated content so accounts only fetch after login is confirmed
- **Account value slow to appear after login**: Portfolio query fired immediately with no selected account, hitting a legacy fallback endpoint, then re-fetching once accounts loaded. Added `enabled: !!selectedAccount` so portfolio only fetches after account selection — removes one wasted round-trip

## [v2.12.1] - 2026-02-17

### Fixed
- **Firefox silent WAV decode error**: Replaced 44-byte empty WAV (header only) with 844-byte WAV containing actual audio samples. Firefox requires real sample data to decode without `NS_ERROR_DOM_MEDIA_METADATA_ERR`
- **blob: ERR_FILE_NOT_FOUND on page refresh**: Delayed keepalive audio `src` assignment via `setTimeout(0)` so React Strict Mode cleanup can cancel it before the browser starts loading a blob URL that gets immediately revoked
- **WebSocket "closed before established" warning**: Delayed initial WebSocket connect via `setTimeout(0)` so React Strict Mode's immediate cleanup cancels the first attempt, preventing a connection that would be immediately closed

## [v2.12.0] - 2026-02-17

### Added
- **Mode-aware bot.sh restart**: `./bot.sh restart` now requires `--dev` or `--prod` flag. Manages nginx routing, frontend service, and backend as a single atomic operation
- **Mode-switch guard**: Warns when switching between dev/prod modes and requires `--force` to prevent accidental deployment changes ("Did you mean to switch to PROD deployment?")
- **Mixed-mode detection**: Detects inconsistent infrastructure state (e.g., nginx in dev but frontend service stopped) and warns on `restart` and `status`
- **Dynamic nginx discovery**: `bot.sh` searches standard nginx directories (`conf.d`, `sites-enabled`, `sites-available`) for the app's config — no hardcoded paths
- **Status enhancements**: `./bot.sh status` now shows current mode (DEV/PROD), nginx config path, and mixed-mode warnings

### Changed
- **All restart references in CLAUDE.md**: Replaced direct `systemctl` calls with `./bot.sh restart --dev/--prod`. The script is now the single source of truth for service management
- **`.gitignore` updated**: Added SQLite WAL files (`*.db-shm`, `*.db-wal`) and root-level cache files (`*_cache.json`)

## [v2.11.1] - 2026-02-17

### Fixed
- **Settings page slow to draw**: SQLite was using `delete` journal mode — reads blocked on writes from bot trading cycles. Switched to WAL mode (concurrent reads during writes). API response times dropped from 5-7s to sub-second
- **Coins endpoint hitting Coinbase API on every page load**: Added 10-minute cache for `/api/market-data/coins` — product listings rarely change. First hit from external API, subsequent hits from cache (5.3s → 4ms)
- **BlacklistManager blocking on slowest API call**: Split `Promise.all` into two phases — essential data (blacklist + categories) loads first and renders immediately, supplementary data (coins list + AI provider) loads in background. UI draws in ~0.2s instead of waiting 7.5s
- **database.py lint**: Reformatted all `DEFAULT_CONTENT_SOURCES` tuples to comply with 120-char line limit

## [v2.11.0] - 2026-02-17

### Added
- **Admin-only UI guards**: "AI Review" button (system-wide AI categorization) and "System Key" badges on AI providers are now hidden from non-superuser accounts. Regular users still see all providers and can manage their own API keys
- **Auth dependencies package** (`app/auth/`): Canonical home for `get_current_user`, `require_superuser`, `decode_token`, `get_user_by_id` — eliminates 57-module cascade load from router-level imports
- **Service layer extractions**: `ai_credential_service`, `settings_service`, `portfolio_service`, `news_fetch_service` — utility functions moved from routers to proper service layer
- **News data package** (`app/news_data/`): News models, sources, cache utilities, and debt ceiling data moved out of routers into dedicated data package
- **Paper trading validation**: Bot config validation now works for paper trading accounts using public market data

### Fixed
- **Settings 403 for non-admin users**: `GET /settings/{key}` was gated to superusers only — regular users couldn't load `decision_log_retention_days` on the Settings page. Changed to `get_current_user` (read access for all authenticated users, write remains admin-only)

### Changed
- **Import architecture overhaul**: Zero service→router imports remaining. All cross-package dependencies flow downward (auth → services → routers). ~3000 lines net reduction
- **`routers/__init__.py` gutted**: No longer eagerly imports 8+ routers — `main.py` imports each router directly
- **`main.py` cleanup**: All `noqa: E402` inline imports moved to top-level import section
- **Paper trading balance lookups**: `account_router.py` uses public market data API instead of requiring authenticated client for paper accounts
- **CLAUDE.md & whitebox command**: Added "do the right thing" and "no spaghetti code" architecture rules

### Removed
- **`routers/auth_dependencies.py`**: Replaced by `app/auth/dependencies.py` (all 30 consumers updated)
- **`routers/accounts/` subpackage**: Portfolio utils moved to `services/portfolio_service.py`
- **`routers/news/` subpackage**: Data files moved to `app/news_data/`

## [v2.10.1] - 2026-02-17

### Fixed
- **Empty article bodies (Yahoo Finance, etc.)**: aiohttp's default 8KB header limit rejected responses with large Set-Cookie headers (~27KB). Increased `max_field_size` to 32KB in article-content endpoint
- **"Invalid URI" console errors (Firefox)**: Replaced `audio.src = ''` and `removeAttribute('src')+load()` with a tiny silent WAV data URI to properly clear the audio element without triggering browser console errors
- **Keepalive audio cleanup**: Removed unnecessary `audio.src = ''` on unmount that triggered spurious errors

## [v2.10.0] - 2026-02-17

### Added
- **Gap Fill % condition type**: New bot condition that detects the percentage of synthetic/filler candles in a timeframe (0-100). Lets users block trades when data quality is poor (e.g., illiquid pairs where 50-80% of candles are synthetic)
- **Synthetic candle tagging**: `fill_candle_gaps()` now marks gap-filled candles with `_synthetic: True`; `aggregate_candles()` propagates synthetic counts through higher timeframes
- **Portfolio chart UX**: Escape key closes chart modal; click outside modal to close; resize observer keeps chart responsive

### Fixed
- **TEN_MINUTE timeframe extraction**: Added missing `"TEN"` prefix to indicator timeframe parsing — TEN_MINUTE conditions now work correctly
- **Paper trading candle order**: `PaperTradingClient.get_candles()` now reverses Coinbase API results to chronological order, matching `CoinbaseAdapter` behavior
- **Portfolio N+1 query**: Batch-fetch all position prices in parallel instead of sequential per-position API calls
- **News retention NULL handling**: `SQLite printf('-%d days', NULL)` returns `'-0 days'` not NULL — replaced `coalesce` with explicit `case()` for correct per-user retention
- **Deprecated `datetime.utcnow()`**: Replaced all remaining calls in news_router with `datetime.now(timezone.utc)`
- **Portfolio TypeScript**: Removed `as any` casts by adding `unrealized_pnl_usd` and `unrealized_pnl_percentage` to `Holding` interface
- **Account portfolio valuation**: Use public market data API (cached) instead of instantiating authenticated CoinbaseClient

### Changed
- **WebSocket routing in dev/prod commands**: `/ws` routes directly to backend (port 8100) instead of through Vite dev server — fixes fragile WebSocket proxying
- **Whitebox audit command**: Added "clean up dead code" rule
- **News article image endpoint**: Removed unnecessary auth requirement from `/api/news/image/{article_id}`

## [v2.9.6] - 2026-02-17

### Changed
- **Track `.claude/commands/`**: Removed blanket `.claude/` gitignore so slash command definitions (shipit, setdev, setprod, whitebox) are shared with other users
- **Updated `/shipit` command**: Added frontend deployment mode detection step and mode-aware deploy instructions

### Added
- **Coin icon cache gitignore**: `backend/coin_icons_cache/` now ignored (runtime-downloaded assets)
- **Whitebox audit command**: `.claude/commands/whitebox.md` — reusable slash command for structured security/performance audits

## [v2.9.5] - 2026-02-17

### Fixed
- **Carousel re-render storm**: Moved `liveDebt` (100ms) and `liveCountdown` (1s) timer state from parent into `USDebtCard` and `HalvingCard` — eliminates ~11 unnecessary re-renders/sec across all 14 cards
- **Deprecated `datetime.utcnow()`**: Replaced 3 calls with `datetime.now(timezone.utc)` in metric snapshot recording, pruning, and history queries
- **Prune on every read**: Metric snapshot pruning now guarded by 1-hour timestamp — no longer fires on every `/metric-history` request

### Changed
- **Monolith split**: `MarketSentimentCards.tsx` (1,948 lines) split into 17 individual card components in `components/cards/` with barrel export
- **Season detection extracted**: `determineMarketSeason` moved to `utils/seasonDetection.ts`; `useMarketSeason` hook updated to import from utility
- **Shared aiohttp session**: All 11 external API fetch functions now share a single `aiohttp.ClientSession` instead of creating per-request sessions
- **React.memo on all cards**: All 14 carousel card components wrapped in `React.memo` to prevent unnecessary re-renders
- **Resize debounce**: Carousel resize handler debounced with 150ms timeout
- **Fear/Greed color caching**: `getFearGreedColor()` result cached in variable instead of recalculated

### Added
- **Error states**: All cards accept `isError` prop and render `CardError` fallback when data fetch fails
- **Escape key handler**: `DebtCeilingModal` now closes on Escape key press

### Removed
- **Dead `funding_rates` code**: Removed `fetch_funding_rates()`, `/funding-rates` endpoint, and cache functions (CoinGlass API was non-functional)
- **Dead `exchange_flows` cache**: Removed `EXCHANGE_FLOWS_CACHE_FILE` and load/save functions (never used)

## [v2.9.4] - 2026-02-17

### Fixed
- **TTS memory leak**: Per-user semaphore dict now bounded (100 max, 1hr TTL) — prevents unbounded growth in multi-user environments
- **TTS duplicate generation**: Per-key dedup locks prevent concurrent requests from running edge-tts twice for the same article+voice
- **TTS bandwidth waste**: `/tts-sync` returns `audio_url` instead of base64 when `article_id` is provided — saves ~33% bandwidth and ~5MB peak RAM per request
- **Frontend memory triple-allocation**: Base64 audio decode now uses `atob()` + `Uint8Array` instead of `fetch(data:...)` which tripled peak memory
- **Stale word refs**: `wordRefs` array now reset at top of `renderedContent` useMemo — prevents stale DOM ref retention across article switches
- **Redundant import**: Removed duplicate `from sqlalchemy import delete` in TTS cleanup function

### Changed
- **Word click performance**: Replaced ~2000 per-word `onClick` closures with single event delegation handler via `data-tts-idx` attributes
- **TTS prefetch**: Next article's TTS is prefetched 5 seconds after playback starts, eliminating loading gaps between articles
- **New `/tts/prepare` endpoint**: Warms TTS cache without returning audio payload — used by frontend prefetch

### Added
- **`/whitebox` custom command**: Reusable audit command that bakes in standing assumptions about multi-user, security, performance, and code quality

## [v2.9.3] - 2026-02-17

### Fixed
- **Recharts width/height warnings (proper fix)**: Sparkline defers `ResponsiveContainer` render via `ResizeObserver` until parent has real dimensions — eliminates all 24 width(-1)/height(-1) warnings from off-screen cards in horizontal scroll

## [v2.9.2] - 2026-02-17

### Fixed
- **Recharts width(-1) warning**: Added `minWidth={1}` alongside `minHeight={1}` on all `ResponsiveContainer` components — both dimensions needed to suppress the warning during initial render

## [v2.9.1] - 2026-02-17

### Fixed
- **Recharts width/height -1 warnings**: PnLChart container changed from `min-h-[300px]` to explicit `h-[300px]`; added `minHeight={1}` to all `ResponsiveContainer` components in PnLChart and Sparkline

### Added
- **Debt ceiling countdown**: US National Debt card now shows countdown to when debt hits the ceiling, or time since exceeded if already past

## [v2.9.0] - 2026-02-17

### Added
- **TTS caching system**: Article TTS audio cached to disk and DB (`article_tts` table), shared across users — no re-generation for same article+voice
- **TTS history tracking**: `user_article_tts_history` table records last-used voice per article per user for auto-resume
- **Voice subscription preferences**: `user_voice_subscriptions` table for per-user voice enable/disable
- **TTS serve endpoint**: `GET /tts/audio/{article_id}/{voice_id}` serves cached MP3 files directly
- **Article source_id FK**: `news_articles` and `video_articles` now have `source_id` FK to `content_sources` for proper relational lookups (backfilled on migration)
- **Source subscription enhancements**: `user_category` (per-user category override) and `retention_days` (visibility filter) columns on `user_source_subscriptions`
- **Domain blacklist service**: New `domain_blacklist_service.py` for URL domain filtering
- **URL utilities**: New `url_utils.py` for URL normalization and validation
- **Custom commands**: `/shipit` (full release process), `/setdev` (switch to Vite dev mode), `/setprod` (switch to production dist/ mode)

### Fixed
- **S1: Voice path traversal**: Voice parameter validated against `TTS_VOICES` keys before filesystem use — rejects unknown voices with 400
- **S2: Path containment escape**: `serve_tts_audio` verifies resolved path stays within `TTS_CACHE_DIR` — blocks DB-driven path traversal
- **R1: TTS race condition**: `IntegrityError` caught in `_get_or_create_tts` — concurrent requests for same article+voice no longer cause 500 errors
- **R2: Rate parameter injection**: Strict regex validation (`^[+-]\d{1,3}%$`) rejects malformed rate strings like `+abc%`
- **Q1: Deprecated datetime**: `datetime.utcnow()` replaced with `datetime.now(timezone.utc)` in TTS history

### Changed
- **O(1) word highlighting (MiniPlayer)**: Removed `currentWordIndex` from `renderedContent` useMemo deps; highlighting via direct DOM class toggle instead of rebuilding 1000+ spans per word
- **O(1) word highlighting (ArticleContent)**: Same DOM-based pattern — `useEffect` toggles highlight classes on prev/current word refs
- **Source subscriptions modal**: Enhanced with category/retention controls
- **News router**: Extended with source_id-aware queries and domain blacklist integration
- **Sources router**: Enhanced subscription management with category and retention support

## [v2.8.0] - 2026-02-17

### Fixed
- **Article cache race condition**: Added `asyncio.Lock` to prevent `KeyError` during concurrent cache eviction
- **Auto-buy monitor broken**: `PendingOrder` usage had wrong field names and missing columns — replaced with in-memory `AutoBuyPendingOrder` dataclass so repricing actually works
- **Broadcast crash**: `sell_executor`/`buy_executor` called non-existent `broadcast_position_update()` — fixed
- **Gemini AI race condition**: Fixed in AI service credential lookup

### Added
- **Auth on all news endpoints**: All 23 previously unprotected news/metrics endpoints now require authentication — unauthenticated scraping no longer possible
- **Per-user TTS semaphore**: TTS concurrency limited to 1 per user (nested inside global limit of 3) — one user can no longer starve others
- **Admin-gated endpoints**: Settings, seasonality, blacklist categories, template seed-defaults, strategy, monitor/shutdown/pair-sync all require superuser
- **ContentSource ownership**: Added `user_id` column + ownership check on delete
- **Per-user AI credentials**: AI service looks up credentials per-user via `AIProviderCredential`
- **Migration: content_source_user_id**: Adds `user_id` column to `content_sources`

### Changed
- **news_router modularized**: Split 2700-line `news_router.py` into 3 files — `news_router.py` (articles/videos), `news_metrics_router.py` (market metrics), `news_tts_router.py` (TTS)
- **Frontend auth enforcement**: 23 `fetch()` calls switched to `authFetch()` across MarketSentimentCards, useNewsData, useMarketSeason
- **Context memoization**: `ArticleReaderContext` value wrapped in `useMemo` — eliminates unnecessary 4Hz re-renders
- **MiniPlayer performance**: Constants moved to module scope; progress bar uses ref pattern for stable `useEffect` deps
- **Order reconciliation scoped**: `OrderReconciliationMonitor` and `MissingOrderDetector` scoped by `account_id`
- **Balance API scoped**: `account_id` passed to all `get_accounts()`/`get_btc_balance()` calls
- **Per-instance rate limiter**: No more cross-user API throttling
- **Market data**: Prefers system/public credentials over random user account
- **Bull flag scanner**: `BlacklistedCoin` query scoped to global + user

### Removed
- Dead `order_monitor.py` (231 lines), `SyncedArticleReader` component, `useTTS` hook, dead `calculate_available_balance`, dead `limit_order_monitor` methods

## [v2.7.0] - 2026-02-17

### Fixed
- **Order history data leak**: All 4 endpoints now filter by `Bot.user_id == current_user.id` — previously any user could see all orders
- **Perps position ownership**: `modify_tp_sl()` and `close_perps_position()` now verify position belongs to current user via account ownership chain — previously any user could modify/close any position by ID
- **Scanner logs data leak**: All 3 scanner log endpoints now filter by bot ownership
- **Signals data leak**: `GET /api/signals` now scoped to current user's positions via account chain — previously returned all users' signals
- **News cleanup unauthenticated**: `POST /api/news/cleanup` now requires authentication — previously anyone could purge the news cache
- **Account balance data leak**: `GET /account/balances` now filters by `Account.user_id` in both specified and default account branches
- **Bot name uniqueness**: Changed from global unique to per-user unique via composite constraint `(user_id, name)` — different users can now have bots with the same name
- **Delisted pair monitor hardcoded account**: Replaced `Account.id == 1` with dynamic query for any active CEX account

### Added
- **Migration: bot_name_per_user_unique**: Drops global unique index on `bots.name`, creates composite unique index on `(user_id, name)`

### Changed
- **Architecture docs**: Documented multi-user hardening patterns and ownership chain

## [v2.6.0] - 2026-02-17

### Changed
- **bot_products junction table**: Extracted `bots.product_ids` JSON array into a normalized `bot_products` table with proper indexes; enables SQL queries like "find all bots trading ETH-BTC" without JSON parsing
- **bot_template_products junction table**: Same normalization for bot templates
- **Bot.get_trading_pairs()**: Now reads from junction table instead of JSON column
- **News images moved to filesystem**: Article thumbnails stored as WebP files in `backend/news_images/` instead of base64 blobs in the database; reduces DB bloat by ~50MB
- **News image serving**: `/api/news/image/{id}` now serves from filesystem; cleanup also deletes orphaned image files
- **Bot CRUD operations**: Create, update, clone, and copy-to-account all sync `bot_products` junction table rows

### Added
- **Migration: extract_bot_products**: Creates `bot_products` and `bot_template_products` tables, populates from existing JSON data
- **Migration: move_news_images_to_filesystem**: Extracts base64 `image_data` from `news_articles` to `backend/news_images/` directory

## [v2.5.0] - 2026-02-17

### Added
- **Per-user coin category overrides**: Users can override the global AI-generated coin category (APPROVED/BORDERLINE/QUESTIONABLE/BLACKLISTED) for themselves; overrides are marked with an asterisk (*) in the UI
- **Override API endpoints**: `GET/PUT/DELETE /api/blacklist/overrides/{symbol}` for managing per-user overrides
- **Public market data fallback**: Paper trading and market data endpoints now fall back to Coinbase public API (no auth required) when no user credentials are available
- **Multi-user audit plan**: Comprehensive audit document (`MULTI_USER_AUDIT_PLAN.md`) tracking all data isolation work across 5 phases

### Changed
- **Multi-user data isolation (Phases 1-5)**: All user-facing queries now scoped by `user_id` or `account_id` — positions, trades, portfolio, dashboard stats, bots, WebSocket notifications, and balance caches are fully isolated between users
- **Balance cache keys scoped by account_id**: Cache keys like `balance_eth`, `aggregate_btc_value` now include account_id suffix (e.g., `balance_eth_3`) to prevent cross-user cache pollution
- **Aggregate BTC position query scoped**: `calculate_aggregate_btc_value()` now JOINs through bots table to scope positions to the correct account
- **Hardcoded DB path removed**: `account_balance_api.py` now uses `os.path.dirname` instead of `/home/ec2-user/...`
- **WebSocket manager user-scoped**: Connections stored as `(websocket, user_id)` tuples; `broadcast_order_fill` routes notifications only to the owning user
- **Portfolio/account queries strictly scoped**: Removed legacy `account_id IS NULL` fallbacks in `portfolio_utils.py` and `accounts_router.py`
- **Signal processor override-aware**: Buy decisions check per-user coin category overrides before falling back to global entries
- **Bot monitor category filtering**: `filter_pairs_by_allowed_categories()` now respects per-user overrides via `user_id` parameter
- **Paper trading client**: All 10 fallback methods now use public API instead of system credentials
- **Blacklist list endpoint**: Returns `user_override_category` field when current user has an override

### Fixed
- **Cross-user balance cache pollution**: User A's cached balances could be returned for User B (critical multi-user bug)
- **Unscoped position queries**: Dashboard stats, trades, portfolio PnL, and bot budget pre-fetch now filtered to current user's accounts
- **`get_coinbase_from_db()` not user-scoped**: Bot CRUD and validation routers now pass `user_id` to get the correct user's exchange client

## [v2.4.0] - 2026-02-16

### Added
- **Multi-method MFA**: Users can now choose between authenticator app (TOTP), email verification code, and email verification link for two-factor authentication
- **Email MFA login flow**: Login sends a styled HTML email with both a 6-digit code and a clickable "Verify Login" link; either completes the MFA challenge
- **Tabbed MFA UI on login**: When multiple MFA methods are enabled, login shows Authenticator / Email Code / Email Link tabs — only one method needs to succeed
- **Email MFA settings toggle**: Enable/disable email MFA independently from TOTP in Settings, with password confirmation and mutual-exclusion guard (can't disable your last MFA method)
- **MFA email resend**: "Resend code" button with 60-second cooldown during login MFA challenge
- **`/mfa-email-verify` route**: Handles email link clicks — auto-verifies and redirects to dashboard
- **Resend MFA email endpoint**: `POST /api/auth/mfa/resend-email` invalidates old tokens and sends fresh code+link
- **MFA encouragement updated**: Now mentions both authenticator app and email verification as options

### Changed
- **Login response**: Now includes `mfa_methods` list (e.g. `["totp", "email_code", "email_link"]`) so frontend knows which tabs to show
- **Device trust helper extracted**: `_create_device_trust()` shared across all MFA verify endpoints (DRY)
- **Trusted devices section**: Now visible when any MFA method is enabled (not just TOTP)
- **MFA encouragement gate**: Checks both `mfa_enabled` and `mfa_email_enabled` before showing encouragement screen

## [v2.3.0] - 2026-02-16

### Added
- **HTTPS domain access**: App publicly accessible at `https://tradebot.romerotechsolutions.com` via Nginx reverse proxy with Let's Encrypt SSL (auto-renewing)
- **TOTP MFA (Two-Factor Authentication)**: Authenticator app support (Google Authenticator, Authy, etc.) with QR code setup, manual key entry, and encrypted secret storage (Fernet)
- **MFA login flow**: Two-step login — password then 6-digit TOTP code — with auto-focus, numeric input, and "Back to login" escape
- **Remember device for 30 days**: Optional checkbox during MFA login stores a device trust token, skipping MFA on subsequent logins from the same browser
- **Trusted device management**: Settings page shows all trusted devices with browser/OS name, IP geolocation (city, state, country), and date added; individual or bulk revocation
- **Login page branding**: Subtle gradient accents, feature highlights (Automated Trading, AI Analysis, Grid Strategies), and polished card styling
- **Public signup disabled**: Registration locked down; new users created by admin only via `POST /api/auth/register`

### Infrastructure
- **Route53 DNS**: A record `tradebot.romerotechsolutions.com` -> EC2 (54.226.70.55)
- **EC2 security group**: Ports 80 and 443 opened for HTTP/HTTPS
- **Nginx**: Installed and configured as reverse proxy to localhost:8100, with WebSocket upgrade support
- **Certbot**: SSL certificate obtained and auto-renewal configured

## [v2.2.0] - 2026-02-16

### Added
- **Production frontend build**: Frontend now built with `vite build` and served by FastAPI backend — eliminates React dev-mode overhead that caused `DataCloneError: out of memory` (tab crashes on iPad/mobile during overnight TTS playback)
- **TTS session resilience**: Wake Lock API keeps screen awake during playback, silent audio keepalive prevents browser from discarding tab, session auto-resumes from localStorage after tab kill
- **Article reader UI improvements**: Full-screen mode on mobile, pinned image with blurred background fill (YouTube-style), pinned article info section with gradient separator, fade-out edges on scrollable text
- **Child voice content filter**: Expanded adult content keywords from ~25 to ~90+ covering sexuality, guns/weapons, alcohol, smoking/tobacco, drugs, and violence

### Changed
- **Single-service deployment**: Backend serves the production frontend bundle — `trading-bot-frontend` systemd service no longer needed
- **`bot.sh` production awareness**: Detects production build (`frontend/dist/index.html`) and skips frontend service operations
- **`update.py` builds frontend**: Automatically runs `vite build` when frontend changes are detected during updates
- **Badge polling reduced**: Closed/failed position badge queries reduced from 10s to 60s
- **News page size reduced**: Article fetch reduced from 10,000 to 500 per request
- **Slider-vertical fix**: MiniPlayer volume slider uses `direction: 'rtl'` instead of deprecated `-webkit-appearance: slider-vertical`
- **WebSocket cleanup fix**: NotificationContext properly detaches handlers before closing to prevent StrictMode reconnection cascade

### Removed
- **Vite client strip plugin**: No longer needed — production build doesn't include `/@vite/client`
- **HMR disable setting**: No longer needed — production build has no HMR
- **Page reload diagnostics**: Investigation scaffolding removed (DIAG_KEY, logDiag, /api/diag endpoint)
- **Root health check route**: Moved from `/` to `/api/` only, so SPA catch-all can serve frontend at root

## [v2.1.1] - 2026-02-16

### Fixed
- **TTS article reading interrupted by auth logout**: The 401 interceptor immediately cleared all tokens (including refresh token) and forced logout on any expired access token. Now attempts a token refresh first, with a mutex to prevent concurrent refresh races. This was the primary cause of "page refreshes" during long listening sessions.
- **TTS article reading interrupted by refetch cascades**: MarketSentimentCards had 23 React Query hooks refetching every 5-15 minutes regardless of user engagement, causing re-render cascades that disrupted TTS playback. All refetch intervals now pause when the user is actively listening to articles.

### Changed
- **Mobile header redesign**: Separate mobile/desktop header layouts for a cleaner design
  - Row 1: Brand + version (left), Account Value (right)
  - Row 2: Season indicator, Live/Paper toggle, Account Switcher, Logout — all equal-height pills with consistent styling
  - BTC/ETH prices hidden on mobile, version link visible and tappable
- **Consistent header control sizing**: Season badge, Paper Trading toggle, Account Switcher, and Logout button now share matching border-radius (`rounded-lg`), padding, and icon sizes across mobile and desktop
- **Season indicator visible on all screen sizes**: Previously hidden below `lg` breakpoint, now shown on mobile (in controls row) and tablet (in right-side controls)

## [v2.1.0] - 2026-02-16

### Added
- **Mobile-responsive layouts**: Full mobile-friendly UI across all pages and components (21 files updated)
  - **App shell**: Header hides Paper Trading toggle and Account Switcher on mobile; nav separator hidden on small screens
  - **Dashboard**: Projection table columns hidden on mobile, PropGuard grid stacks to single column, recent deals wrapped in overflow scroll
  - **Positions**: Balance panel tightens column widths and hides "In Grids" on mobile; action buttons wrap
  - **Bots**: Bot table hides non-essential columns on mobile; header buttons wrap
  - **Portfolio**: Hides Balance and Price columns on mobile for clean 4-column layout
  - **Charts**: Toolbar separators hidden on mobile; chart type and time interval buttons wrap
  - **History**: Trade history grid wraps on mobile; pagination controls wrap
  - **News**: Article and video grids transition to 2-column at smaller breakpoint
  - **Mini players**: Both article reader and video mini players now stack progress bar above centered buttons on mobile with auto-height; expanded mode stacks controls vertically
  - **Market sentiment carousel**: Responsive card count (1 on mobile, 2 on tablet, 3 on desktop) with resize listener
  - **Modals**: All modals use full-width on mobile with proper margin; internal grids stack to single column
  - **Charts**: PnL chart stats stack above chart on mobile; Account Value chart header and time buttons wrap

## [v2.0.1] - 2026-02-16

### Fixed
- **PropGuard fail-safe on DB unavailability**: `_load_state()` and `_snapshot_daily_start()` now raise RuntimeError on database failures, blocking all orders rather than silently allowing them through
- **WS equity staleness detection**: PropGuard now rejects WebSocket equity data older than 60 seconds and falls back to REST, with NaN/Inf guard on equity values
- **WS staleness check in monitor**: PropGuard background monitor now applies the same 60-second staleness check as the order preflight path
- **Exchange client cache cleanup**: Shutdown handler now properly closes all cached exchange clients (fixes httpx connection leak for MT5), and `clear_exchange_client_cache(None)` now closes clients before clearing
- **Missing null checks on exchange client**: Added null checks for `get_exchange_client_for_account()` in `bot_control_router` and `account_router` portfolio conversion
- **API key encryption for all exchanges**: `api_key_name` is now encrypted at rest for Coinbase accounts (was only encrypted for ByBit), decrypted on use, and masked in API responses
- **Frontend account validation**: Bot form now validates account selection before submission; AddAccountModal validates required credentials for ByBit, MT5, and Coinbase
- **PropGuardStatus 404 handling**: Frontend now treats 404 as "not initialized" instead of showing an error state
- **TradingView ByBit symbol mapping**: Correctly maps internal `-USD` suffix back to `-USDT` for ByBit charts on TradingView

## [v2.0.0] - 2026-02-16

### Added
- **Multi-Exchange Architecture**: ByBit V5 (HyroTrader) and FTMO MT5 Bridge exchange adapters implementing the ExchangeClient interface — ZenithGrid is no longer Coinbase-only
- **PropGuard Safety Middleware**: Real-time drawdown monitoring decorator that wraps any exchange client with pre-flight safety checks (daily/total drawdown limits, spread guard, volatility buffer, kill switch)
- **ByBit WebSocket Manager**: Real-time position, order, wallet, and ticker streams via pybit for sub-second equity monitoring
- **PropGuard Background Monitor**: Async service running every 30s to check all prop firm accounts, update equity state, and trigger kill switch on drawdown breach
- **PropGuard API Endpoints**: GET status, POST reset kill switch, POST manual emergency kill, GET history (`/api/propguard/{account_id}/...`)
- **PropGuard Status Widget**: Frontend dashboard card with live equity, color-coded daily/total drawdown progress bars, and manual kill/reset controls
- **Prop firm badges** on account cards in Settings showing firm name (HyroTrader/FTMO)
- **Database schema**: `prop_firm_state` table and 5 new columns on `accounts` (prop_firm, prop_firm_config, prop_daily_drawdown_pct, prop_total_drawdown_pct, prop_initial_deposit)
- **Account creation UI**: Exchange dropdown (Coinbase/ByBit/MT5 Bridge) with conditional fields per exchange type, prop firm dropdown, drawdown configuration with input validation
- **ByBit global rate limiter**: 100ms minimum spacing between ByBit API calls via async lock to prevent rate limit violations
- Added `pybit>=5.8.0` dependency for ByBit V5 API integration

### Changed
- Exchange factory now accepts `exchange_name` parameter to route to ByBit/MT5 adapters (backwards-compatible, defaults to Coinbase)
- Exchange service wraps clients with PropGuard decorator when `account.prop_firm` is set
- ByBitAdapter wraps order responses in Coinbase-compatible `success_response` format for consistent parsing by buy/sell executors
- ByBit `from_bybit_symbol()` maps USDT→USD so products appear as standard `-USD` pairs system-wide
- ByBitAdapter `calculate_aggregate_btc_value()` and `calculate_aggregate_usd_value()` use `totalEquity` (includes unrealized PnL)
- TradingClient buy/sell/get_balance now support USDT and USDC quote currencies alongside USD and BTC
- Order validation parameter renamed from `coinbase_client` to `exchange` for exchange-agnostic clarity
- Candle data reversal moved into each adapter's `get_candles()` — each adapter returns chronological (oldest-first) order
- Multi-bot monitor candle cache now keyed by account_id to prevent cross-account data bleed
- Missing order detector now checks all active accounts instead of only account_id=1
- Order reconciliation monitor iterates all active accounts for startup reconciliation
- Bot creation/update budget validation now uses `get_exchange_client_for_account()` instead of Coinbase-only factory calls
- Grid order fill handler uses bot's `account_id` to get correct exchange client
- Account creation validates exchange names, prop firm names, and bridge URLs (SSRF prevention)
- ByBit API keys encrypted at rest during account creation and update
- Exchange config changes trigger client cache invalidation (including monitor cache)
- Indicator-based strategy removes hardcoded 0.0001 BTC minimum floor — exchange-specific minimums enforced by order_validation at execution time
- ByBitAdapter `cancel_order()` falls back to order history when order not found in open orders
- ByBitAdapter `list_products()` and `get_product()` return Coinbase-compatible field aliases (`base_currency_id`, `quote_currency_id`, `display_name`) and normalized `"online"` status
- TradingView chart modal uses exchange-specific symbol prefix
- Frontend `authFetch()` used for all account management API calls (update, delete, setDefault)
- INTX perps section hidden for non-Coinbase accounts
- Fee-adjusted profit multiplier accepts optional `exchange` parameter
- Replaced Coinbase-specific error messages in buy/sell executors with exchange-agnostic wording

### Fixed
- **CRITICAL**: Infinite recursion in ByBit rate limiter — `_rate_limited_call()` was calling itself instead of `asyncio.to_thread()`
- **CRITICAL**: Bot creation/update called `create_exchange_client(db, account_id)` with wrong signature — would crash for all exchanges
- **CRITICAL**: ByBit buy orders treated as failures because buy_executor expected Coinbase's nested `success_response.order_id` format
- **CRITICAL**: ByBit `get_order()` missing `total_fees` field — fee calculation defaulted to zero
- **CRITICAL**: PropGuard safety blocks not detected by trading engine — now raise clear `PropGuard blocked:` errors
- **CRITICAL**: ByBit `cancel_all_orders()` failed for linear category — now passes `settleCoin="USDT"` as required by ByBit V5 API
- Fixed wrong Trade model field names in `execute_sell_short()` and `execute_buy_close_short()` — used nonexistent `size`/`filled_value`/`commission`/`executed_at` instead of `base_amount`/`quote_amount`/`timestamp`
- Fixed `sell_executor.execute_sell_short()` calling `validate_order_size()` without `await` and with wrong argument order
- Fixed grid order fill handler querying random active account instead of using bot's `account_id`
- Fixed limit order monitor `list_orders()` expecting dict wrapper instead of direct list return
- Fixed missing order detector removing unsupported `start_date` kwarg from `list_orders()` call
- Added USDT/USDC to order validation `DEFAULT_MINIMUMS` fallback (10 USDT min notional)
- Added `quote_min_size` (from ByBit `minNotionalValue`) to ByBitAdapter product responses
- Removed unused variable warnings from sell_executor and order_reconciliation_monitor

## [v1.31.13] - 2026-02-15

### Changed
- Moved Perpetual Futures portfolio linking from standalone Settings card into expandable per-account row in Centralized Exchanges section — each CEX account now shows its own perps status inline
- Perps portfolio fields (UUID, leverage, margin type) now included in accounts API response, eliminating extra API calls

### Fixed
- Fixed `link-perps-portfolio` endpoint passing wrong arguments to `get_coinbase_for_account()`

## [v1.31.12] - 2026-02-15

### Added
- Budget rejection events (insufficient funds, below exchange minimum) now appear on the History page's Failed Orders tab, not just in indicator logs
- Deduplication prevents repeated identical failed order entries for the same deal — a new entry is only logged when the error message changes

## [v1.31.11] - 2026-02-15

### Fixed
- Fixed `max_quote_allowed` set to raw per-position budget ceiling instead of actual expected deal cost when `auto_calculate_order_sizes=True`, causing misleading budget utilization percentages (e.g., 87% instead of ~100%)
- Fixed `calculate_max_deal_cost()` not accounting for `auto_calculate_order_sizes` flag — when enabled with fixed safety order type, safety orders now correctly equal base order size (matching actual trading logic in `indicator_based.py`)

## [v1.31.10] - 2026-02-15

### Fixed
- Fixed crossing conditions (bb_percent, MACD, etc.) being detected but not triggering trades — `analyze_signal()` results were discarded and conditions re-evaluated after previous indicators had already been updated, causing crossing events to be consumed before `process_signal()` could act on them

## [v1.31.9] - 2026-02-15

### Fixed
- Fixed safety order "Insufficient balance" errors caused by negative available balance calculation — when a position already exists, budget is now calculated from the position's own `max_quote_allowed` instead of pair-level budget which could over-subtract across multiple positions

## [v1.31.8] - 2026-02-15

### Fixed
- Updated `docs/architecture.json` version from v1.31.4 to v1.31.8
- Added missing `routers/auth_dependencies.py` to architecture.json routers section
- Added missing `components/news/newsUtils.tsx` to architecture.json sub_components section

## [v1.31.7] - 2026-02-15

### Fixed
- Fixed circular import in `routers/__init__.py` that prevented backend startup after `__pycache__` cleanup

### Removed
- Deleted 7 stale docs/ files (ARBITRAGE_PLATFORM_HANDOFF, CANDLE_FETCH_OPTIMIZATION_PLAN, COMPLETE_DOCUMENTATION, DEVELOPMENT_ROADMAP, LIMIT_ORDERS_TODO, PROJECT_OVERVIEW, TODO_MIN_PROFIT_GUI_DISPLAY)

### Changed
- Rewrote `docs/CONDITIONAL_STRATEGY.md` — reflects completed system with all operators (INCREASING/DECREASING), all indicators (AI_BUY/AI_SELL/BULL_FLAG/VOLUME_RSI), phase-based conditions
- Rewrote `docs/USER_GUIDE_CONDITIONAL_STRATEGY.md` — updated strategy name, phase-based conditions, correct JSON format, new operators and indicators
- Rewrote `docs/QUICKSTART.md` — correct ports, systemd instructions, setup.py workflow, removed MACD-centric content
- Rewrote `docs/DEVELOPMENT_GUIDELINES.md` — correct file paths, current architecture patterns, removed stale TODOs
- Updated `docs/FEATURE_CHECKLIST.md` — marked 50+ completed features (grid trading, paper trading, bidirectional, AI providers, notifications, security hardening, etc.)
- Updated `README.md` — fixed broken doc links, corrected strategy listing
- Updated `COMMERCIALIZATION.md` — marked Phase 1 items as complete

## [v1.31.6] - 2026-02-15

### Removed
- Deleted 18 stale root-level markdown files (completed migration plans, session handoffs, status reports) — all preserved in git history

### Changed
- Moved `AUTO_CALCULATE_BUDGET_LOGIC.md` and `SECURITY_AUDIT_v1.31.0.md` to `docs/` folder

## [v1.31.5] - 2026-02-15

### Added
- `docs/architecture.json` — Machine-readable catalog of all backend and frontend modules
- `docs/ARCHITECTURE.md` — Mermaid diagrams (system overview, backend layers, frontend layers, trading flow, data model) plus prose on auth, multi-tenancy, and background tasks

## [v1.31.4] - 2026-02-15

### Changed
- Removed dead commented-out code: `AuthTokens` interface in AuthContext.tsx, GALA mapping in dex_wallet_service.py
- Updated news_router.py docstring to reference dynamic news_sources.py config instead of hardcoded source list
- Fixed stale TODO comments in buy_executor.py and sell_executor.py (limit order tracking is implemented)
- Clarified TODO comments for short order limit logic (buy_executor, sell_executor)
- Removed obsolete `TODO: Support multiple exchange accounts per user` from order_monitor.py (Account model exists)
- Fixed inconsistent section numbering in BotFormModal.tsx (dropped numbers, kept descriptive names)
- Added explanatory comment for 3Commas-style DCA ladder calculation in ThreeCommasStyleForm.tsx
- Added explanatory comment for PnL carousel infinite-scroll pattern in BotListItem.tsx
- Added BUG comment flagging broken user credential lookup in ai_service.py (uses nonexistent User attrs)
- No behavioral changes — all fixes are comment/docstring only

## [v1.31.3] - 2026-02-15

### Changed
- Fixed all 175+ Python flake8 lint issues across 50 files (zero remaining)
- Fixed all 7 frontend TypeScript errors (zero remaining)
- Sorted imports with isort on all modified files
- Removed dead code: shadowed method definitions in PaperTradingClient, unused variables, unused imports
- Replaced bare `except:` with `except Exception:` (E722)
- Changed SQLAlchemy `== True/False` comparisons to idiomatic `.is_(True)/.is_(False)` (E712)
- Fixed f-strings without placeholders, ambiguous variable names, whitespace formatting
- Removed unused `global` declarations that only read (never assigned) module-level variables
- Added `logger` definition to exchange_clients/base.py (was undefined)
- Fixed PnLChart.tsx to use correct field names (`cumulative_pnl_usd` instead of `cumulative_pnl`)
- No behavioral changes — all fixes are mechanical/cosmetic

## [v1.31.2] - 2026-02-15

### Changed
- Codebase housekeeping: deleted 16 stale markdown docs, 17 duplicate/obsolete scripts from backend
- Removed unused arbitrage package (stat_arb_analyzer, triangular_detector) and empty bot_monitoring module
- Removed unused FundingRatesResponse type from frontend
- Replaced duplicate SELL_FEE_RATE constant in TradingViewChartModal with import from positionUtils
- Removed ~20 debug console.log statements from frontend (useIndicators, DealChart, Charts, ClosedPositions)
- Downgraded WebSocket lifecycle logs from console.log to console.debug in NotificationContext
- Moved 4 useful scripts (clean_slate, sell_all_simple, check_all_accounts, update_trade_fills) to backend/scripts/

### Fixed
- get_coinbase() in dependencies.py, settings_router.py, and system_router.py now filters by authenticated user's account (was grabbing first account in DB regardless of user — critical for multi-user support)
- Removed stale "TODO: Once authentication is wired up" comments (auth has been wired up since v1.31.0)

## [v1.31.1] - 2026-02-15

### Changed
- Remove dead `get_current_user_optional` from auth_dependencies.py and auth_router.py
- Add Query bounds (ge/le) on all paginated limit parameters to prevent abuse
- Sanitize remaining `str(e)` in error responses across templates, news, and trading routers

### Fixed
- Removed console.log that leaked wallet_private_key in BotFormModal
- Sanitized WebSocket console.log to not expose JWT token or message payloads
- Fixed broken slippage-check fetch in helpers.ts (wrong env var → authFetch)
- Closed positions page now correctly fetches up to 500 results (was broken by undefined base URL)

### Security
- Added security headers middleware (X-Frame-Options: DENY, X-Content-Type-Options: nosniff, X-XSS-Protection, Referrer-Policy)
- File permissions hardened: .env, trading.db, and backups set to 600
- Added DB-level unique index migration for bot names to prevent race conditions
- All query limit parameters now bounded to prevent DoS via unbounded result sets

## [v1.31.0] - 2026-02-15

### Added
- Fernet encryption for API keys at rest (exchange credentials + AI provider keys)
- `authFetch()` helper and exported `api` instance for centralized authenticated HTTP calls
- WebSocket authentication via JWT query parameter
- Login rate limiting (5 attempts per 15 minutes per IP)
- Password strength requirements (min 8 chars, uppercase, lowercase, digit)
- JWT secret startup validation (refuses to start with default/empty secret)
- Auto-generate `JWT_SECRET_KEY` and `ENCRYPTION_KEY` in `setup.py`

### Changed
- Enforce authentication on all protected API endpoints (100% coverage)
  - Backend: all bot, position, settings, system, order history, strategies, scanner logs, validation, and limit order endpoints now require JWT
  - Only intentionally public endpoints remain unauthenticated (market data, candles, news, coin icons, auth)
- Frontend: eliminate all bare `axios` imports in favor of auth-enabled `api` instance
  - Fixed 13 frontend files using raw `fetch()` or bare `axios` that bypassed auth headers
  - Affects: LimitCloseModal, PositionCard, usePositionMutations, PerpsPortfolioPanel, Portfolio, Settings, useValidation, useBotsData, useChartsData, usePositionsData, DealChart, DepthChart, useChartData
- Tighten CORS (explicit methods/headers instead of wildcards)
- Sanitize error responses (generic messages instead of leaking internal exceptions)

### Fixed
- Portfolio page "Failed to fetch portfolio" error caused by missing auth headers on auto-refresh
- PnL chart showing "No closed positions yet" due to unauthenticated `/api/positions/pnl-timeseries` call
- AISentimentIcon causing continuous 401 errors every 30 seconds
- Path traversal vulnerability in coin icons endpoint
- Debug print statements leaking JWT tokens in `coinbase_api/auth.py`

### Security
- Every non-public endpoint now returns 401 without valid JWT token
- API keys encrypted at rest using Fernet symmetric encryption
- Credential decryption at all read points (exchange client, AI service, settings)
- `.env.bak*` patterns added to `.gitignore` to prevent accidental secret commits

## [v1.30.1] - 2026-02-15

### Fixed
- Widen bot edit modal (max-w-2xl → max-w-4xl) to fit volume/RSI indicator fields without horizontal scrolling

## [v1.30.0] - 2026-02-15

### Added
- Coinbase INTX perpetual futures support: API layer, bracket TP/SL orders, position monitoring
- Futures bot configuration: leverage (1-10x), margin type (Cross/Isolated), TP/SL percentages, direction
- Perps portfolio linking in Settings (discovers INTX portfolio UUID)
- Futures position display: leverage badge, liquidation price, TP/SL, unrealized PnL, funding fees
- Perps portfolio panel: margin balance, open positions summary
- Backend endpoints for perps products, portfolio, positions, modify TP/SL, close position
- Database migration for perpetual futures fields (accounts, bots, positions)

## [v1.29.0] - 2026-02-14

### Added
- CHANGELOG.md
- Min volume filter UI for bot configuration
- Increasing/decreasing operators for indicators

## [v1.28.2] - 2026-02-14

- Remove 6 PnL cards from Portfolio page

## [v1.28.1] - 2026-02-14

- Remove Portfolio Totals from Bots page (moved to Dashboard)

## [v1.28.0] - 2026-02-14

- Fix bot toggle switch, add Portfolio Totals to Dashboard, add same-pair deals config

## [v1.27.0] - 2026-02-14

- Fix indicator logs crash, add 7d projection basis, persist UI state

## [v1.26.3] - 2026-02-14

- Add compounded projected PnL row to Portfolio Totals

## [v1.26.2] - 2026-02-14

- Fix sparkline width by adding w-full to wrapper div

## [v1.26.1] - 2026-02-14

- Add show-stopped toggle, smart resize button, resize-all improvements

## [v1.26.0] - 2026-02-14

- Add all-time PnL, sparkline time labels, bot PnL %, fix PnL/day calc

## [v1.25.7] - 2026-02-14

- Add cascading filters to History page

## [v1.25.6] - 2026-02-14

- Add bot, market, and pair filters to History page

## [v1.25.5] - 2026-02-14

- Drive progress bar at 60fps via direct DOM updates, bypass React state

## [v1.25.4] - 2026-02-14

- Sort article and video source chips by category order

## [v1.25.3] - 2026-02-14

- Fix timeline progress bar getting stuck during TTS playback

## [v1.25.2] - 2026-02-14

- Remove all window.location.reload() calls to prevent TTS interruption

## [v1.25.1] - 2026-02-14

- Filter adult content from child TTS voices

## [v1.25.0] - 2026-02-14

- Add simultaneous deals for same pair (max_simultaneous_same_pair)

## [v1.24.3] - 2026-02-14

- Add missing source color mappings, suppress reconnect refetch when engaged
- Add missing article sources to category color map

## [v1.24.2] - 2026-02-13

- Assign rainbow-ordered colors to category filters (red→violet)

## [v1.24.1] - 2026-02-13

- Fix news source color mappings, sort categories, suppress refetch when engaged

## [v1.24.0] - 2026-02-13

- Add Volume RSI indicator and 10m/4h timeframes for bot conditions

## [v1.23.0] - 2026-02-13

- Add deal cooldown per pair to prevent immediate re-entry after close

## [v1.22.15] - 2026-02-13

- Fix MACD crossing detection: pass indicator cache for all strategies + noise filter

## [v1.22.14] - 2026-02-08

- Add Total Budget column to Positions page overall stats

## [v1.22.13] - 2026-02-08

- Fix TTS tracking drift, source filter colors, drop paywalled news sources

## [v1.22.12] - 2026-02-08

- Fix news sources missing summaries: replace title-only feeds, add og:description fallback

## [v1.22.11] - 2026-02-08

- Fix crossing detection re-firing bug & improve position decision history UX

## [v1.22.10] - 2026-02-08

- Fix AI/Finance news: correct RSS URLs and YouTube channel IDs

## [v1.22.9] - 2026-02-08

- Add AI and Finance as distinct news categories

## [v1.22.8] - 2026-02-08

- Show relative PnL delta on non-All timeframes in summary chart

## [v1.22.7] - 2026-02-08

- Add news router enhancements, sentiment card updates, and coin icons
- Add multi-select for news sources, matching category filter behavior
- Add resize deal budget feature to recalculate max_quote_allowed

## [v1.22.6] - 2026-02-08

- Respect bot reservations in auto-buy, remove force-run button from bot actions

## [v1.22.5] - 2026-02-08

- Exempt grid bots from seasonality, smooth sparkline data to 30 averaged points

## [v1.22.4] - 2026-02-08

- Refine carousel animation with realistic archery-inspired draw timing

## [v1.22.3] - 2026-02-08

- Enhance carousel bowstring animation with longer tension hold

## [v1.22.2] - 2026-02-08

- Clarify UI labels for AI analysis interval and cycle-based bot management

## [v1.22.1] - 2026-02-08

- Fix Portfolio Today PnL bug, persist news filters, remove article cap

## [v1.22.0] - 2026-02-08

- Add sparkline charts, replace dead feeds, add YouTube sources for all categories

## [v1.21.4] - 2026-02-07

- Restore projected debt milestones to US National Debt card

## [v1.21.3] - 2026-02-07

- Consolidate TTS voices into single shared constants file

## [v1.21.2] - 2026-02-07

- Fix Find Reading to navigate across pagination pages

## [v1.21.1] - 2026-02-07

- Fix bot actions menu clipped by overflow-hidden container

## [v1.21.0] - 2026-02-07

- Add multi-category news system with 50 sources across 9 categories

## [v1.20.41] - 2026-02-06

- Add pip dependency installation to update.py

## [v1.20.40] - 2026-02-03

- Implement seasonality auto-management for bots (Phase 4)

## [v1.20.39] - 2026-02-03

- Fix spurious error from audio.onerror when clearing src

## [v1.20.38] - 2026-02-03

- Fix race condition causing red button during TTS load

## [v1.20.37] - 2026-02-03

- Fix red button showing during article load

## [v1.20.36] - 2026-02-03

- Fix TTS button colors: grey spinner during loading

## [v1.20.35] - 2026-02-03

- Fix TTS auto-retry and error state handling

## [v1.20.34] - 2026-02-03

- Add 50+ TTS voices from all English locales

## [v1.20.33] - 2026-02-03

- Fix TTS article navigation state sync issues

## [v1.20.32] - 2026-02-03

- Sync frontend season wheel with halving-anchored backend logic

## [v1.20.31] - 2026-02-03

- Enhance season detector with halving cycle anchoring

## [v1.20.30] - 2026-02-03

- Add seasonality toggle to Bots page

## [v1.20.29] - 2026-02-03

- Fix clone bot, update season colors, position wheel icons

## [v1.20.28] - 2026-02-02

- Add margin-right to season badge for spacing

## [v1.20.27] - 2026-02-02

- Fix season badge spacing in header

## [v1.20.26] - 2026-02-02

- Move season indicator to site header

## [v1.20.25] - 2026-02-02

- Rename market seasons to Winter/Spring/Summer/Fall

## [v1.20.24] - 2026-02-02

- Fix market season algorithm: better bear vs accumulation detection

## [v1.20.23] - 2026-02-02

- Add market season card and info tooltips to carousel
- Add 6 new market metrics cards to carousel

## [v1.20.22] - 2026-02-02

- Reset auto-cycle timer on manual carousel interaction

## [v1.20.21] - 2026-02-02

- Fix carousel transform calculation for infinite scroll

## [v1.20.20] - 2026-02-02

- Add infinite carousel with swipe/touch support

## [v1.20.19] - 2026-02-02

- Add spring animation to market sentiment carousel

## [v1.20.18] - 2026-02-02

- Add market metrics carousel with BTC dominance, altseason index, and stablecoin supply

## [v1.20.17] - 2026-02-02

- Add debt ceiling display and weekly AI monitoring

## [v1.20.16] - 2026-02-02

- Fix synthetic chart timeframes and stabilize debt rate calculation

## [v1.20.15] - 2026-02-02

- Reorder mini player controls: volume before replay, queue before close
- Revert "Reorder mini player controls: volume before replay, queue before close"

## [v1.20.14] - 2026-02-02

- Reorder mini player controls: volume before replay, queue before close

## [v1.20.13] - 2026-02-02

- Update article reader controls to match YouTube pattern

## [v1.20.12] - 2026-02-02

- Improve word highlighting for TTS sync

## [v1.20.11] - 2026-02-02

- Mini player thumbnail click navigates to News and finds article

## [v1.20.10] - 2026-02-01

- Add missing news sources to setup.py defaults

## [v1.20.9] - 2026-02-01

- Revert Playwright implementation
- Skip Playwright for bot-blocked sites like The Block
- Add Playwright support for JS-heavy sites like The Block

## [v1.20.8] - 2026-02-01

- Make video and article players mutually exclusive

## [v1.20.7] - 2026-02-01

- Use migration flag for voice cycling localStorage fix
- Force clear stale voice cycling localStorage value

## [v1.20.6] - 2026-02-01

- Restore voice cycling toggle with proper localStorage handling
- Debug: Force voice cycling always on to isolate issue
- Use persistent Audio element to fix autoplay between articles

## [v1.20.5] - 2026-02-01

- Change progress bar to word-based instead of time-based

## [v1.20.4] - 2026-02-01

- Fix word highlighting for en-dash separated words

## [v1.20.3] - 2026-02-01

- Fix word highlighting for em-dash separated words
- Add TODO for Playwright support for JS-rendered articles

## [v1.20.2] - 2026-01-31

- Fix word highlighting for hyphenated words and end-of-playback

## [v1.20.1] - 2026-01-31

- Fix voice cycling and improve word highlighting sync

## [v1.20.0] - 2026-01-31

- Add article reader with mini-player and voice cycling TTS
- Add synchronized TTS with word highlighting and auto-scroll

## [v1.19.1] - 2026-01-27

- Revert "Add acronym expansion for consistent TTS pronunciation"
- Add acronym expansion for consistent TTS pronunciation
- Strip markdown formatting from article text before TTS
- Fix TTS autoplay blocked by browser policy

## [v1.19.0] - 2026-01-27

- Add text-to-speech for reading news articles aloud

## [v1.18.4] - 2026-01-27

- Add missing dependencies for complete fresh install

## [v1.18.3] - 2026-01-27

- Sync setup.py schema defaults with production database

## [v1.18.2] - 2026-01-27

- Add polished toast notification for clipboard copy

## [v1.18.1] - 2026-01-27

- Improve bot import/export UX

## [v1.18.0] - 2026-01-27

- Add bot import/export functionality

## [v1.17.9] - 2026-01-27

- Fix Charts page not rendering data after loading

## [v1.17.8] - 2026-01-27

- Fix JSON field parsing for AI/Indicator logs
- Optimize AI/Indicator log loading with SQL UNION query

## [v1.17.7] - 2026-01-26

- Add pulse/glow notification effect for new AI and Indicator logs

## [v1.17.6] - 2026-01-26

- Add infinite loop scrolling to PnL carousel (Price is Right wheel effect)
- Fix number clipping in Projected PnL carousel
- Fix toggle overlap and add smooth vertical scrolling to PnL carousel
- Add auto-scrolling carousel for Projected PnL with expand/collapse toggle
- Add tasteful boxes around each Projected PnL timeframe for better grouping
- Add whitespace-nowrap and width constraints to prevent PnL text wrapping
- Further reduce Active trades column padding to free up space
- Reduce table column padding to prevent PnL text wrapping

## [v1.17.5] - 2026-01-26

- Add dual-currency (BTC/USD) display to bot PnL and Projected PnL columns

## [v1.17.4] - 2026-01-26

- Fix missing closing parenthesis in PnLChart.tsx ternary operator
- Add dual-currency display to PnL by day and by pair bar charts

## [v1.17.3] - 2026-01-26

- Increase news article thumbnail resolution by 50%

## [v1.17.2] - 2026-01-26

- Improve Portfolio table readability and reduce width
- Fix profit_btc calculation - compute dynamically from existing fields
- Fix linting warnings in PnLChart.tsx
- Add dual-currency (BTC/USD) display to Bots PnL chart with toggle

## [v1.17.1] - 2026-01-26

- Add chart panning constraints to Account Value chart

## [v1.17.0] - 2026-01-26

- Add Last Year to historical period selector

## [v1.16.0] - 2026-01-26

- Add WTD (Week To Date) and improve font consistency

## [v1.15.0] - 2026-01-26

- Reorganize realized PnL into logical groups

## [v1.14.0] - 2026-01-26

- Add selectable realized PnL periods with Last Month and Last Quarter

## [v1.13.0] - 2026-01-26

- Add MTD/QTD/YTD selector for realized PnL

## [v1.12.0] - 2026-01-26

- Add 4-week and YTD realized PnL tracking
- Add realized PnL stats (daily/weekly) to Positions page

## [v1.11.1] - 2026-01-26

- Fix: Handle nested condition groups in interval calculation

## [v1.11.0] - 2026-01-26

- Phase 3: Lazy fetching - only fetch timeframes for current trading phase
- Phase 2: Smart check scheduling based on indicator timeframes

## [v1.10.0] - 2026-01-26

- Phase 1: Smart candle caching with per-timeframe TTL

## [v1.9.9] - 2026-01-26

- Add image compression for news article thumbnails

## [v1.9.8] - 2026-01-26

- Add automated cleanup job for old failed orders

## [v1.9.7] - 2026-01-26

- Add automated cleanup job for failed condition logs

## [v1.9.6] - 2026-01-26

- Add detailed budget logging to indicator logs for GUI visibility

## [v1.9.5] - 2026-01-26

- Fix technical checks to evaluate conditions and execute trades

## [v1.9.4] - 2026-01-25

- Fix frontend N/A display for indicator condition details
- Fix AI indicator evaluation: pass product_id to analyze_signal
- Fix AI indicator evaluation: pass db and user_id to analyze_signal
- Fix syntax error in AIBotLogs.tsx (extra closing paren)
- Fix AI Bot Reasoning logs for indicator-based bots with AI indicators

## [v1.9.3] - 2026-01-25

- Add no-cache headers to positions API to prevent browser HTTP caching
- Fix stale cache showing incorrect positions/gains on page load

## [v1.9.2] - 2026-01-23

- Fix aggregate cache causing incorrect budget allocation after deposits
- Smart video muting: only mute on iOS devices
- Fix iPad video autoplay issue by starting videos muted

## [v1.9.1] - 2026-01-19

- Fix budget calculator to match order execution logic

## [v1.9.0] - 2026-01-19

- Add automatic paper trading account creation

## [v1.8.7] - 2026-01-19

- Improve Indicator Logs UI with better filter labels and stats
- Enable indicator logging for ALL evaluations, not just matches
- Stop tracking CLAUDE.md in git (add to .gitignore)
- Fix all TypeScript compilation errors

## [v1.8.6] - 2026-01-19

- Fix budget calculator: divide by max deals, not number of pairs
- Fix TypeScript linting errors: unused imports and type mismatches
- Fix bot config DCA budget validation math errors
- Fix trading router exchange client import

## [v1.8.5] - 2026-01-18

- Fix trading router import and disable sell when positions are open

## [v1.8.4] - 2026-01-18

- Add quick sell buttons to Portfolio page

## [v1.8.3] - 2026-01-18

- Fix TypeScript types for bidirectional trading and multi-currency balances

## [v1.8.2] - 2026-01-18

- Setup: Offer existing values as defaults when re-running

## [v1.8.1] - 2026-01-18

- Make setup.py safe to run multiple times (idempotent)

## [v1.8.0] - 2026-01-18

- Add migration to convert coin categorizations to global entries
- Fix setup.py to seed coin categorizations as global entries
- Add copy-to-account feature for bots

## [v1.7.3] - 2026-01-18

- Add smooth curved lines to chart (like 3Commas)

## [v1.7.2] - 2026-01-18

- Remove horizontal dashed current price lines from chart
- Remove rightOffset and barSpacing that were hiding data
- Add chart padding and margins to separate price lines from opposite axes
- Fix BTC y-axis to always show 8 decimal places
- Change BTC line color to solid orange (#ff8800)
- Fix chart default time range to 'all' instead of disabled '30d'

## [v1.7.1] - 2026-01-18

- Add account filter toggle to value chart - show selected account or all accounts

## [v1.7.0] - 2026-01-18

- Comprehensive macOS setup.py fixes for seamless installation

## [v1.6.3] - 2026-01-18

- Fix setup.py to properly install Homebrew and npm on macOS
- Fix account value snapshots to match portfolio display
- Fix account value chart to use authenticated API instance
- Fix account value chart authentication and paper trading toggle

## [v1.6.2] - 2026-01-17

- Complete paper trading snapshot implementation
- Fix account snapshot service SQLAlchemy async issues

## [v1.6.1] - 2026-01-17

- Update CLAUDE.md: Use systemctl for both backend and frontend services
- Add comprehensive plan verification document
- Complete bidirectional DCA grid bot implementation
- Final verification against implementation plan
- Phase 5: Add reservation display to Dashboard
- Add implementation summary and progress documentation
- Phase 3-4: Short order execution and bot validation
- Document per-account (per-CEX) reservation isolation
- Separate live and paper trading reservations
- Add asset conversion tracking for bidirectional bots
- Add bidirectional DCA grid bot foundation

## [v1.5.2] - 2026-01-16

- Fix import error: get_current_user from auth_dependencies

## [v1.5.1] - 2026-01-16

- Exclude paper trading accounts from account value chart by default

## [v1.5.0] - 2026-01-16

- Add account value history chart with daily snapshots

## [v1.4.0] - 2026-01-16

- Add ETH/USD price display next to BTC price in header

## [v1.3.1] - 2026-01-16

- Fix BTC/USD price display in header for paper trading

## [v1.3.0] - 2026-01-16

- Fix paper trading history isolation and update setup.py schema

## [v1.2.0] - 2026-01-14

- Restore AccountSwitcher dropdown, exclude paper trading from list
- Remove AccountSwitcher dropdown, keep only Paper Trading toggle
- Remove temporary debugging code
- Fix black screen: Add missing botsFetching destructuring
- CRITICAL FIX: Exclude paper trading accounts from get_coinbase_from_db
- Add temporary debug logging for bots page filtering issue
- Improve Bots page empty state message for account switching
- Fix: Reduce bot list refetch interval from 5s to 30s
- Add production-ready enhancements: rebalancing cooldown and exchange minimum validation
- Change paper trading toggle to orange when enabled
- Fix paper trading portfolio format to match frontend expectations
- Fix paper trading portfolio and balance queries
- Fix paper trading portfolio display in header
- Fix paper trading balances to show virtual balances
- Add Paper Trading balance management UI
- Fix import path for get_current_user in paper trading router
- Add paper trading functionality
- Update grid trading status documentation - ALL PHASES COMPLETE
- Phase 4: Complete Hybrid AI range mode
- Phase 7: Implement time-based grid rotation
- Phase 6: Implement volume-weighted grid levels
- Phase 5: Implement AI-Dynamic Grid optimization
- Add comprehensive grid trading implementation status document
- Fix unit test expectations for grid calculations
- Add strategies API endpoint and wire frontend to use it
- Phase 8: Enhanced frontend balance display with 3-column layout
- Phase 3: Dynamic breakout detection and grid rebalancing
- Phase 1-2: Grid order placement and neutral/long grid execution
- Phase 1: Implement GridTradingStrategy with core calculations
- Phase 0: Add capital reservation tracking for grid trading bots

## [v1.0.0] - 2026-01-13

- Show ALL quote currency balances (BTC, ETH, USD, USDC, USDT)
- Show reserved and available balances for all quote currencies
- Track BTC profit for all positions and show available balance
- Implement completed trades profit statistics on Positions page
- Fix backspace delete functionality for all numeric input fields

## [v0.134.2] - 2026-01-11

- Emphasize coin categorization is a critical safety feature

## [v0.134.1] - 2026-01-11

- Remove unused get_api_key_for_provider() fallback function

## [v0.134.0] - 2026-01-11

- Separate user and system AI API keys: users must configure their own

## [v0.133.13] - 2026-01-11

- Remove unused config variables: secret_key and ticker_interval

## [v0.133.12] - 2026-01-11

- Add missing video_articles table to setup.py database initialization

## [v0.133.11] - 2026-01-11

- Clarify AI Bot Quick Start is entirely GUI-based

## [v0.133.10] - 2026-01-11

- Remove auto-deployment comment from README

## [v0.133.9] - 2026-01-11

- Remove Recent Updates section from README

## [v0.133.8] - 2026-01-11

- Add update.py usage documentation to README

## [v0.133.7] - 2026-01-11

- Update README to accurately reflect setup ease and current capabilities

## [v0.133.6] - 2026-01-11

- Fix: Always monitor existing positions regardless of category filter

## [v0.133.5] - 2026-01-11

- Add category badges to pairs list and counts to category checkboxes

## [v0.133.4] - 2026-01-11

- Remove category permissions UI from Settings page
- Add bot-level category filtering for trading pairs
- Add dedicated MEME category for coin review
- Add auto-add new pairs option to bot configuration
- Reduce log noise from delisted pairs and fix port reference

## [v0.133.3] - 2026-01-09

- Fix portfolio conversion ImportError crash preventing sell orders

## [v0.133.2] - 2026-01-09

- Fix auto-buy BTC toggle not persisting on page refresh

## [v0.133.1] - 2026-01-09

- Make portfolio conversion per-account instead of global

## [v0.133.0] - 2026-01-09

- Restore Portfolio Conversion UI to Settings page

## [v0.132.0] - 2026-01-08

- Rename repository from GetRidOf3CommasBecauseTheyGoDownTooOften to ZenithGrid

## [v0.131.3] - 2026-01-08

- Clean up test files
- Add donation addresses to README

## [v0.131.2] - 2026-01-08

- Add donation addresses to LICENSE file

## [v0.131.1] - 2026-01-08

- Major refactoring: Modularize all large components and update licensing
- Fix setup.py: Add missing user_attempt_number column to positions table

## [v0.131.0] - 2026-01-08

- Major refactoring: Modularize all large components + fix auto-calculate budget

## [v0.130.1] - 2026-01-03

- Fix auto-buy USD conversion bugs

## [v0.130.0] - 2026-01-03

- Fix percentage placeholders appearing during portfolio refetch
- Fix loading screen when changing timeframes - use keepPreviousData
- Fix absurd projection calculations by using linear extrapolation
- Fix loading spinner appearing when changing timeframes
- Show full timeframe window in chart including zero-profit days
- Fix projections not updating when changing timeframes
- Prevent loading spinner when changing timeframes in Bots page
- Fix timeframe selector requiring double-click by adding explicit button type

## [v0.129.2] - 2026-01-03

- Fix auto-calculate safety order sizing bugs
- Archive all migration files - not needed for fresh installs
- Fix deal number migration to not assign numbers to failed positions

## [v0.129.1] - 2026-01-02

- Fix auto-calculate budget bug and UI deal number display
- Use Edit Order API for bid fallback instead of cancel-and-replace
- Implement Coinbase native Edit Order API for limit price updates

## [v0.129.0] - 2026-01-02

- Keep order type when enabling auto-calculate, compute optimal values
- Only auto-calculate base order size when toggle is enabled
- Auto-calculate base order size to fit budget with safety orders
- Use print() instead of logger for startup reconciliation messages
- Fix: Integrate startup reconciliation into main limit order monitor

## [v0.127.5] - 2026-01-02

- Add startup reconciliation for limit orders

## [v0.127.4] - 2026-01-02

- Fix base order sizing to reserve budget for safety orders

## [v0.127.3] - 2026-01-02

- Add rate limiting to Coinbase API calls to prevent 403 errors

## [v0.127.2] - 2026-01-02

- Add safety check: Prevent market order fallback below minimum profit target

## [v0.127.1] - 2026-01-02

- Fix: Round buy amounts to exchange increment to prevent profit loss on sell
- Fix model import: Setting -> Settings (plural)

## [v0.128.0] - 2026-01-01

- Add configurable cleanup for old decision logs

## [v0.127.0] - 2026-01-01

- Add unified decision logs (AI + Indicators)

## [v0.126.2] - 2026-01-01

- Fix all strategy parameter number inputs (including take profit)

## [v0.126.1] - 2026-01-01

- Fix number input fields allowing proper backspace/deletion

## [v0.126.0] - 2026-01-01

- Add clickable deal numbers with trade history popup

## [v0.125.0] - 2025-12-31

- Implement dual numbering system and 3Commas-style deal tracking

## [v0.124.1] - 2025-12-31

- Fix changelog cache not auto-refreshing when new tags created

## [v0.124.0] - 2025-12-31

- Add auto-buy BTC with stablecoins feature

## [v0.123.0] - 2025-12-31

- Add explicit auto-calculate toggle for DCA budget calculator

## [v0.122.2] - 2025-12-31

- Enforce exchange minimums in budget calculator with warnings

## [v0.122.1] - 2025-12-31

- Make order size fields read-only when budget calculator active

## [v0.122.0] - 2025-12-31

- Add DCA budget calculator with auto-sizing breakdown

## [v0.121.0] - 2025-12-31

- Make PnL projections configurable by chart timeframe

## [v0.120.0] - 2025-12-31

- Replace AI indicators with unified AI Spot Opinion system

## [v0.119.1] - 2025-12-31

- Fix Dashboard metrics to show accurate profit and win rate stats

## [v0.119.0] - 2025-12-26

- Frontend: Add real-time progress tracking for portfolio conversion
- Backend: Add real-time progress tracking for portfolio conversion

## [v0.118.0] - 2025-12-26

- Add detailed progress tracking to portfolio conversion
- Complete symmetric portfolio conversion logic + dust filtering

## [v0.117.0] - 2025-12-26

- Add rate limit delays to portfolio conversion (0.2s between orders)
- Add detailed error logging for Coinbase API failures
- Add error handling for Coinbase API failures in sell-portfolio endpoint
- Improve sell-portfolio-to-base: handle missing trading pairs via USD route
- Fix sell-portfolio-to-base endpoint - correct create_market_order call

## [v0.116.0] - 2025-12-25

- Enhance MissingOrderDetector to catch sell orders and stuck pending orders

## [v0.115.3] - 2025-12-25

- Fix critical duplicate limit order bug and position data inconsistencies

## [v0.115.2] - 2025-12-21

- Fix changelog Load More being slow - remove repeated git fetch

## [v0.115.1] - 2025-12-21

- Improve changelog loading performance

## [v0.115.0] - 2025-12-21

- Add About page with paginated changelog, fix stopped bots monitoring

## [v0.114.0] - 2025-12-18

- Add bidirectional chart synchronization for indicator panels

## [v0.113.4] - 2025-12-15

- Revert speculative bar spacing change - data is correct, label thinning is normal

## [v0.113.3] - 2025-12-15

- Adjust chart time scale spacing for better label visibility
- Add debug logging for PnL chart date range issue

## [v0.113.2] - 2025-12-15

- Fix PnL chart date range using string comparison

## [v0.113.1] - 2025-12-15

- Fix PnL chart not showing dates up to today

## [v0.113.0] - 2025-12-15

- Add >= and <= operators to phase condition selector

## [v0.112.16] - 2025-12-14

- Update cleanup documentation and fix setup.py service template
- Update cleanup script with comprehensive retention policies
- Add daily database cleanup script

## [v0.112.15] - 2025-12-14

- Add coin icon proxy to avoid CORS issues

## [v0.112.14] - 2025-12-14

- Fix recharts negative dimension warning by setting minimum chart height
- Fix greenlet SQLAlchemy error by eager loading Position.trades

## [v0.112.13] - 2025-12-14

- Add 14 days time range option

## [v0.112.12] - 2025-12-14

- Fix time range button logic - enable up to first covering timeframe

## [v0.112.11] - 2025-12-14

- Disable time range buttons that wouldn't show additional data

## [v0.112.10] - 2025-12-14

- Add 1 year time range filter to Bot Management PnL chart

## [v0.112.9] - 2025-12-14

- Fix AI coin review providers and model names

## [v0.112.8] - 2025-12-14

- Fix greenlet conflict by using sync SQLite for AI provider lookup

## [v0.112.7] - 2025-12-14

- Add AI provider selection for coin review

## [v0.112.6] - 2025-12-14

- Fix HTML entity encoding in og:image URLs (e.g., &amp; -> &)

## [v0.112.5] - 2025-12-14

- Add image proxy endpoint for cached thumbnails

## [v0.112.4] - 2025-12-14

- Add og:image fallback for feeds without thumbnails (Blockworks)

## [v0.112.3] - 2025-12-14

- Fix news loading performance by using URL thumbnails instead of base64

## [v0.112.2] - 2025-12-14

- Switch articles to client-side pagination for instant page changes

## [v0.112.1] - 2025-12-14

- Fix indicator logging: respect bot capacity and DCA slots

## [v0.112.0] - 2025-12-14

- Add pagination for news articles, remove video limit

## [v0.111.2] - 2025-12-14

- Fix: Use only closed candles for indicator calculations

## [v0.111.1] - 2025-12-13

- Skip entry indicator logging when position already exists

## [v0.111.0] - 2025-12-13

- Fix dropdown to float but start at button position
- Fix playlist dropdown to anchor below button instead of fixed position
- Extend news/video max age from 7 to 14 days

## [v0.110.0] - 2025-12-13

- Add new crypto news and YouTube sources

## [v0.109.5] - 2025-12-13

- Tone down pulse animation - subtler outline and fewer pulses

## [v0.109.4] - 2025-12-13

- Fix pulse animation using outline instead of box-shadow to avoid conflict with ring classes

## [v0.109.3] - 2025-12-13

- Reorganize MiniPlayer layout with stacked rows and enhance pulse effect

## [v0.109.2] - 2025-12-13

- Add pulsing red halo effect when clicking Find Playing button

## [v0.109.1] - 2025-12-13

- Fix time scrubber not updating on video autoplay
- Add db backup files to gitignore
- Add hover-to-scroll to News page 'Start from video' dropdown

## [v0.109.0] - 2025-12-13

- Fix VIDEO_CACHE_CHECK_MINUTES import and add MiniPlayer enhancements

## [v0.108.0] - 2025-12-13

- Add background content refresh and video database storage
- Fix video autoplay skipping every other video

## [v0.107.0] - 2025-12-13

- Add scroll-to-playing button for video list
- Add halo effect to currently playing video in News page
- Add database cleanup service creation to setup.py wizard

## [v0.106.2] - 2025-12-13

- Fix PnL chart to prevent zooming beyond data bounds

## [v0.106.1] - 2025-12-13

- Fix stopped bots to properly manage open positions

## [v0.106.0] - 2025-12-13

- Add database cleanup maintenance script with systemd timer

## [v0.105.2] - 2025-12-13

- Fix Active Deals showing empty due to failed position flood
- Increase throttling delays to allow API requests during bot monitoring
- Add throttling constants for t2.micro CPU optimization
- Add processing delays to reduce CPU burst on t2.micro
- Optimize API call frequency with increased cache TTLs

## [v0.105.1] - 2025-12-12

- Add percentage field validation against exchange minimums
- Add price_drop as visible DCA condition in indicator logs
- Fix: Remove redundant max_concurrent_deals division in calculate_base_order_size
- Fix: Respect split_budget_across_pairs toggle
- Fix budget_percentage: 0 means 0, 100 means 100
- Fix: budget_percentage=0 now means 100% (All) as UI indicates
- Fix MACD display: show 8 decimals, scientific notation for tiny values
- Fix USD-based bot form: dynamic currency labels
- Fix indicator precision: use 8 decimals for MACD values
- Fix indicator value display precision in logs
- Fix indicator logging and add higher timeframe support
- Add ONE_HOUR candle fetching for hourly MACD/RSI conditions
- Fix crossing detection for BB% and other indicators
- Skip logging DCA/Exit conditions for pairs without positions
- Fix crossing detection for indicator_based entry conditions
- Fix crossing detection for entry conditions (MACD Bot fix)

## [v0.105.0] - 2025-12-12

- Add daily trading pair monitor to sync delisted/new pairs
- Add deal age display to position cards

## [v0.104.1] - 2025-12-12

- Fix playlist double-advance bug: prevent nextVideo from being called twice
- Revert MiniPlayer to before background playback changes
- Fix YouTube player controls and background playback
- Keep YouTube video playing when tab loses focus

## [v0.104.0] - 2025-12-11

- Add bot creation fixes, optimistic updates, and schema sync
- Add npm dependency handling to update.py
- Upgrade all npm dependencies to latest major versions
- Update npm dependencies and CLAUDE.md environment detection

## [v0.103.2] - 2025-12-11

- Add rate limiting between order executions to prevent Coinbase 403 throttling

## [v0.103.1] - 2025-12-11

- Fix playlist auto-advance: subscribe to YouTube iframe events
- Increase video hover size to 6x (672x384px)
- Fix video hover: use overflow-visible and explicit size change
- Add hover-to-enlarge effect on mini player video

## [v0.103.0] - 2025-12-10

- Fix limit order UI: CoinbaseAdapter time_in_force and price step arrows
- Fix: Edit Limit Price now properly preselects current limit price
- Update setup.py schema for pending_orders GTD fields

## [v0.102.0] - 2025-12-10

- Add GTD (Good 'til Date) order type support for limit close orders

## [v0.101.0] - 2025-12-10

- Show Deal # and pair in limit close modal title
- Make depth chart rows dynamically fill available space
- Round mark price UP to valid precision for sell orders
- Add quick-select buttons for Bid, Mark, Ask prices in limit close modal
- Enhance limit close modal: clickable depth chart, extended slider range
- Highlight limit price in depth chart with light grey outline

## [v0.100.16] - 2025-12-10

- Add /api/market/btc-usd-price endpoint
- Add today's USD value for closed BTC positions (HODL tracker)
- Show USD profit value for closed BTC pair positions

## [v0.100.15] - 2025-12-09

- Add ESC key handler to LimitCloseModal
- Extend slider range when limit price is outside bid-ask
- Fix Coinbase orderbook API endpoint
- Fix: Add get_product_book to CoinbaseAdapter

## [v0.100.14] - 2025-12-09

- Add Level 2 order book depth chart to limit close modal
- Fix slider resetting: remove price reset from fetchTicker

## [v0.100.13] - 2025-12-09

- Fix slider resetting to mark on ticker updates

## [v0.100.12] - 2025-12-09

- Add tick marks on slider to show valid price levels

## [v0.100.11] - 2025-12-09

- Slider snaps to valid precision steps for each coin

## [v0.100.10] - 2025-12-09

- Add breakeven tick mark to limit close slider

## [v0.100.9] - 2025-12-09

- Improve visual loss indicators in limit close modal

## [v0.100.8] - 2025-12-09

- Add loss confirmation alert for limit close orders

## [v0.100.7] - 2025-12-09

- Fix: Handle whole number base_increment in get_base_precision()
- Fix crossing detection for indicator-based strategies
- Add database seeding for fresh installs

## [v0.100.6] - 2025-12-09

- Extract thumbnails from RSS description HTML as fallback
- Derive allowed article domains from database instead of hardcoded list
- Add Bitcoin Magazine and BeInCrypto to allowed article domains
- Replace Reddit sources with Bitcoin Magazine and BeInCrypto
- Fix: Correct Reddit source names in migration
- Fix: Add auth headers to sources API calls
- Fix: Replace get_async_db with get_db in sources_router

## [v0.100.5] - 2025-12-09

- Add user source subscription UI and migrate news to DB sources

## [v0.100.4] - 2025-12-09

- Add database-backed content sources with user subscriptions

## [v0.100.3] - 2025-12-09

- Sync setup.py with production schema

## [v0.100.2] - 2025-12-09

- Add 6 new crypto YouTube channels to video news

## [v0.100.1] - 2025-12-09

- Unify video playback: individual videos open in expanded modal

## [v0.100.0] - 2025-12-09

- Add play/pause controls to mini-player
- Refactor: Single morphing player that transforms between mini-bar and modal
- Fix: Collapse mini-player when full modal opens to prevent duplicate playback
- Fix: Remove duplicate video iframe from mini-player thumbnail area

## [v0.99.0] - 2025-12-09

- Feature: Add persistent mini-player for video playlist

## [v0.98.0] - 2025-12-09

- Add video player modal for Play All in Crypto News
- Add alias support to update.py completion
- Add bash completion script for update.py

## [v0.97.1] - 2025-12-09

- Feature: Add longer timeframes (2d, 3d, 1w, 2w, 1M)

## [v0.97.0] - 2025-12-09

- Fix: Verify profit at mark price before placing limit sell orders

## [v0.96.9] - 2025-12-09

- Add indicator condition logging for non-AI bots

## [v0.96.8] - 2025-12-09

- Fix AI indicator detection to prioritize type field over legacy indicator field

## [v0.96.7] - 2025-12-09

- Fix update_ai_bots_with_dca migration to detect already applied state
- Fix migration idempotency detection for table creation migrations

## [v0.96.5] - 2025-12-09

- Fix: AI min confluence score default from 65 to 40 (moderate preset)

## [v0.96.4] - 2025-12-09

- Add graceful shutdown to wait for in-flight orders before stopping

## [v0.96.3] - 2025-12-09

- UI: Hide Safety Orders/Take Profit for pattern-based entries

## [v0.96.2] - 2025-12-09

- Bull Flag: Use pattern-calculated TSL/TTP instead of percentage-based config

## [v0.96.1] - 2025-12-09

- Add toggleable Safety Orders option to bot form
- Fix: Bull flag params not reading migrated config values

## [v0.96.0] - 2025-12-09

- Fix: AI log only shows SELL for pairs with positions

## [v0.95.9] - 2025-12-09

- Fix: Condition exits now require Take Profit % as minimum

## [v0.95.8] - 2025-12-08

- Fix: Add 'equal' and 'not_equal' operators to phase condition evaluator

## [v0.95.7] - 2025-12-08

- Fix: Add ai_buy/ai_sell/bull_flag handler in phase_conditions

## [v0.95.6] - 2025-12-08

- Fix BB indicator key format mismatch (2.0 vs 2)

## [v0.95.5] - 2025-12-08

- Fix THREE_MINUTE timeframe detection and BB% lower band requirement

## [v0.95.4] - 2025-12-08

- Fix TypeError in should_sell() when take_profit_percentage is None

## [v0.95.3] - 2025-12-08

- Fix: Recalibrate AI confluence thresholds to match scoring reality

## [v0.95.2] - 2025-12-07

- Fix: Don't migrate blacklisted_coins user_id in multi-user migration

## [v0.95.1] - 2025-12-07

- Fix: Bot AI icon detection for grouped condition format

## [v0.95.0] - 2025-12-07

- Fix: Remove Position model properties that cause async greenlet errors
- Feature: Accurate DCA tick marks based on reference price setting
- UI: Show all DCA target levels as tick marks on position cards

## [v0.94.0] - 2025-12-07

- Feature: DCA target improvements

## [v0.93.0] - 2025-12-07

- Lint: Fix remaining lint errors (E712, F541, F841, E741)
- Lint: Remove unused imports (F401) - 14 errors fixed

## [v0.92.2] - 2025-12-07

- UI: Show time in changelog version dates

## [v0.92.1] - 2025-12-07

- Fix: Handle fixed_btc order type and show position ID in failed orders
- Backend: Use condition-level AI risk presets and handle grouped conditions
- UI: Add risk preset and AI provider selectors for AI Buy/Sell indicators
- Feature: Advanced condition builder with grouping and NOT support

## [v0.92.0] - 2025-12-07

- Fix: Allow full BTC precision (8 decimals) in order amount inputs
- Fix: Enforce max_safety_orders limit in indicator_based strategy
- UI: Add funds modal with slider for percentage of available balance
- Fix: Handle null profit in WebSocket order fill handler
- Fix: Apply candle gap-filling to all timeframes, not just THREE_MINUTE
- Fix: Show clear BUY/SELL/HOLD decisions in AI bot logs for indicator_based strategy
- Fix: Handle NaN values in ThreeCommasStyleForm number inputs
- Fix: Handle AI logging for indicator_based strategy
- Fix: Add AI logging to process_bot_pair for non-batch strategies
- Add Max Concurrent Deals field to ThreeCommasStyleForm
- UI: Make Safety Order Volume/Step Scale always visible
- Fix: Add missing db.commit() calls for scanner logs
- Fix: Handle None aggregate_value in debug print statements
- Fix condition type normalization for bot edit form
- Fix Strategy Parameters section for indicator_based bots
- Fix: Strip query params from JWT URI to fix 401 errors
- Fix: Add market_context parameter to IndicatorBasedStrategy.should_sell()
- Fix: Add **kwargs to IndicatorBasedStrategy.should_buy()
- Fix: Initialize candles variable before use in process_single_bot
- Fix: Move prepare_market_context to candle_utils
- Refactor: Replace pre-baked strategies with unified indicator-based bot builder

## [v0.91.0] - 2025-12-06

- Refactor: Extract indicator modals from DealChart.tsx
- Refactor: Extract types and utils from MarketSentimentCards.tsx
- Refactor: Remove duplicate CandleData interface from Portfolio.tsx
- Refactor: Extract DEX constants and ABIs to dedicated module
- Refactor: Extract portfolio utilities from accounts_router.py
- Refactor: Remove duplicate utilities from LightweightChartModal
- Refactor: Extract news utilities from News.tsx
- Refactor: Extract IndicatorSettingsModal from Charts.tsx
- Refactor: Extract candle utilities from multi_bot_monitor.py
- Refactor: Extract bot utilities from Bots.tsx
- Refactor: Extract DealChart component from Positions.tsx
- Refactor: Extract utilities and AISentimentIcon from Positions.tsx
- Refactor: Extract models, sources, and cache from news_router.py
- Refactor: Extract debt ceiling data from news_router.py
- Docs: Add housekeeping file splitting plan

## [v0.90.0] - 2025-12-06

- Enhance AI providers UI to use API data directly
- Add AI provider credentials UI to Settings page

## [v0.89.0] - 2025-12-06

- Wire up AI providers to use database credentials with .env fallback
- Add per-user AI provider credentials storage in database
- Add Groq AI provider support (14,400 RPD free tier)

## [v0.88.2] - 2025-12-06

- Fix: Store news images as base64 in database instead of filesystem

## [v0.88.1] - 2025-12-06

- Fix: Proxy /static route to backend for cached news images

## [v0.88.0] - 2025-12-06

- Feat: Database-backed news caching with local image storage

## [v0.87.10] - 2025-12-06

- Feat: Add update available indicator in header

## [v0.87.9] - 2025-12-06

- Fix: Expose version in root endpoint for reliable frontend access

## [v0.87.8] - 2025-12-06

- Fix: Use dynamic path resolution for git version detection

## [v0.87.7] - 2025-12-06

- Fix: Fetch app version from backend API instead of Vite build-time

## [v0.87.6] - 2025-12-06

- Fix: Extend price bar range to always show next DCA level

## [v0.87.5] - 2025-12-06

- Fix: Color version number instead of 'Installed:' label

## [v0.87.4] - 2025-12-06

- Color 'Installed:' label based on how far behind

## [v0.87.3] - 2025-12-06

- Fix: Show only next DCA tick on position bar

## [v0.87.2] - 2025-12-06

- Simplify changelog header to show Latest/Installed only

## [v0.87.1] - 2025-12-06

- Fix: Show DCA tick marks for AI bots with manual DCA targets

## [v0.87.0] - 2025-12-06

- Feat: Add 3Commas-style deal editing for open positions

## [v0.86.7] - 2025-12-06

- Fix changelog wording: use 'Installed' instead of 'Current version'

## [v0.86.6] - 2025-12-06

- Enhance changelog to show current version and unpulled updates

## [v0.86.5] - 2025-12-06

- Smart service restart detection in update.py

## [v0.86.4] - 2025-12-06

- Add --changelog flag to update.py

## [v0.86.3] - 2025-12-06

- Fix insufficient_funds calculation to use current position values

## [v0.86.2] - 2025-12-06

- Make order recording atomic to prevent missed trades
- Add missing order detector service to prevent untracked trades

## [v0.86.1] - 2025-12-06

- Fix: History page missing recently closed positions

## [v0.86.0] - 2025-12-06

- Fix: Profit target now uses bot config with sell-side fee adjustment
- Fix: Account for trading fees in base amount for BTC pairs
- Fix: product-precision endpoint URL in LimitCloseModal
- Add video playlist auto-play feature to News page
- Fix: Bull flag pullback detection now finds red candles within window
- Add --preview flag to update.py to view incoming changes

## [v0.85.1] - 2025-12-05

- Fix: History badge not persisting viewed state

## [v0.85.0] - 2025-12-05

- Fix budget percentage calculation for manual sizing mode

## [v0.84.6] - 2025-12-05

- Fix coin categorization showing all as approved + add --skip-pull flag

## [v0.84.5] - 2025-12-04

- Add idempotency checks to migrations

## [v0.84.4] - 2025-12-04

- Fix History badge to track closed/failed counts separately

## [v0.84.3] - 2025-12-04

- Fix migrations to use relative paths instead of hardcoded paths

## [v0.84.2] - 2025-12-04

- Skip service restart in update.py when already up to date

## [v0.84.1] - 2025-12-04

- Add user_id and user_deal_number columns to setup.py schema

## [v0.84.0] - 2025-12-04

- Add user-specific deal numbers for positions

## [v0.83.0] - 2025-12-04

- Add git check to setup.py for version display

## [v0.82.0] - 2025-12-04

- Auto-inject git version into app at build time
- Add version display to header

## [v0.81.0] - 2025-12-04

- Update: Add frontend service support to update.py
- Add update.py script for automated production updates
- Add EULA/risk disclaimer acceptance flow for users
- Add license agreement acceptance to setup wizard
- Fix: Persist failed orders seen count across sessions

## [v0.80.0] - 2025-12-04

- Setup: Make Gemini default AI provider, add PEM key format handling
- Fix: Rename limit order monitor method to match main.py call
- Refactor: Make coin categorization admin-only with global visibility
- Fix: Update bot routers and coin review service to get Coinbase client from database
- Fix: Update all routers to get Coinbase client from database
- Fix: Position router dependencies now get Coinbase client from database
- Fix: Update account_router to get exchange client from database
- Fix: Use _current_exchange to avoid property conflict
- Fix: Set exchange client per-bot in monitoring loop
- Fix: Guard against None order_monitor in start/stop
- Multi-user Coinbase credentials from database
- Add setup introduction with step overview and confirmation prompt
- Fix bcrypt import error in setup wizard
- Add multi-provider AI support for coin categorization
- Clarify system vs per-user AI API keys in setup wizard
- Protect git-tracked deployment scripts during cleanup
- Auto-restart setup with Python 3.11 after installation
- Add animated spinner for long-running operations
- Offer to install Homebrew on Mac if not present
- Auto-install Python 3.11 when version too old
- Require Python 3.10+ and pin exact dependency versions
- Use flexible version constraints in requirements.txt
- Add --cleanup flag to setup wizard
- Remove setup.sh wrapper - users run python3 setup.py directly
- Add --uninstall-services flag to setup wizard
- Add --services-only flag to setup wizard
- Improve setup wizard to auto-detect and install dependencies
- Add setup wizard for initial application configuration
- Store history badge count in database per user
- Add confirmation dialog for sign out button
- Add password change UI to Settings page
- Add public signup with comprehensive EULA and risk disclosure
- Add user filtering to all routers and frontend auth interceptors
- Add multi-user support with JWT authentication
- Fix: Set account_id when creating positions
- Fix: Clear stale position errors when market data fetch succeeds
- Add ONE_MINUTE option to bull flag scanner timeframe
- Clean up debug logging after verifying gap-fill works
- Switch gap-fill debug logging to print() for guaranteed visibility
- Add entry-point debug logging to gap-fill function
- Add always-on gap-fill debug logging with max_gap info
- Add detailed gap-fill debug logging
- Add info-level logging for candle gap-filling to debug THREE_MINUTE issues
- Add candle gap-filling for sparse BTC pairs like charting platforms
- Fix Coinbase API 400 error from exceeding 300 candle limit
- Fix THREE_MINUTE BB% conditions failing on low-volume pairs
- Add Polyform Noncommercial 1.0.0 license
- Feat: Close article modal with ESC key
- Feat: Use compound interest for PnL projections
- Fix: Extract video_id from YouTube Shorts URLs
- Fix: Video playback affecting multiple videos in News page
- Cleanup: Remove verbose debug print statements from candle caching
- Fix: Request 300 ONE_MINUTE candles upfront for THREE_MINUTE cache
- Debug: Add print statements for candle caching visibility
- Change cache debug to logger.info to be visible
- Add debug logging for candle cache hits/misses
- Update handoff doc - mark both issues as fixed
- Fix BB% THREE_MINUTE indicator not populating for AI bots
- Fix force-close 500 error and add BB% debug logging
- Add detailed rejection reasons to bull flag pattern detection

## [v0.79.0] - 2025-11-30

- Fix PnL charts to show all dates, including days with no trades
- Feature: Add pagination to History page

## [v0.78.3] - 2025-11-30

- Fix: Add account_id to order history API response

## [v0.78.2] - 2025-11-30

- Fix: Show loading indicator for projected PnL percentages

## [v0.78.1] - 2025-11-30

- Fix: Trust initial AI buy signal for DCA, don't let secondary AI block it
- Fix: AI bots require buy signal for DCA, price drop is safeguard
- Fix: DCA no longer requires signal_type=buy
- debug: Add detailed logging to DCA decision flow
- debug: Add DCA decision logging to diagnose why DCAs aren't executing
- Perf: Increase cache TTLs and skip dust balances for faster API
- Perf: Parallelize API calls in aggregate value calculations
- Fix: DCA Completed count showing 0 instead of actual count

## [v0.78.0] - 2025-11-30

- Add Win Rate column to Bots table
- Add batched concurrency to bull flag scanner for rate limiting
- Fix: Bull flag scanner now scans all approved coins (was limited to 50)
- Fix volume detection and bull flag pattern validation
- Revert: Re-enable redirect_slashes to fix 404 errors
- Fix: Increase refetch intervals to prevent constant reload loop
- Fix: Disable redirect_slashes to prevent 307 redirects
- Fix: Batch position price fetches to avoid Coinbase rate limits
- Fix: Use get_product() for volume detection in bull flag scanner
- Fix: Optimize list_bots endpoint - pre-fetch aggregate values and batch price requests
- Fix: Add batched price fetching to accounts_router to prevent rate limits
- Speed up portfolio loading with batched price fetching
- Fix portfolio pagination and add debugging logs
- Add scanner logs feature for bull flag strategy
- Fix: Add aggregate_value parameter to bull_flag should_buy
- Add volume confirmation to bull flag pattern detection
- Fix: Bull flag scanner get_candles API compatibility
- Fix: Frontend Active Trades display for bull_flag strategy
- Fix: Bot stats max_concurrent_positions and portfolio missing assets
- Fix: Render bull_flag strategy parameter groups in frontend
- Fix: Make product_id Optional in BotResponse for multi-pair strategies
- Fix circular import in bull_flag_scanner
- Add bull flag USD trading strategy with TSL/TTP

## [v0.77.0] - 2025-11-30

- Fix: Add account_id to API response schemas for multi-account filtering
- Extract market sentiment cards into reusable component
- Reorganize nav: group account-specific vs general pages
- Add account filtering to PnLChart and pnl-timeseries API
- Simplify account filtering after DB migration
- Fix account filtering: DEX accounts now show only their own data
- Make History and Dashboard pages account-specific
- Fix header Account Value to use account-specific portfolio
- Fix Portfolio CEX/DEX account switching regression
- Fix all TypeScript errors in frontend codebase
- Add coin icons to Settings page coin categories list
- Add real-time order fill notifications with audio and visual alerts
- Improve news caching: 15-min refresh, 7-day retention, merge strategy
- Add 15-minute auto-refresh for news articles and videos
- Fix debt ceiling display: show values under $1T in billions
- Add complete US debt ceiling history from 1939 to present
- Add political context and source links to debt ceiling history
- Move debt ceiling history to modal, rename Milestones to Projected Milestones
- Move debt ceiling history to backend API
- Add debt ceiling history section showing last 7 increases/suspensions
- Add debt milestone countdowns for $1T and $5T markers
- Show specific estimated date for BTC halving countdown
- Fix Max safety orders display for AI autonomous bots
- Move commercialization roadmap to separate file
- Add commercialization roadmap for Zenith Grid
- Remove brotli from Accept-Encoding (not installed)
- Add full browser headers to article fetcher to fix 403 errors
- Default to reader mode when opening articles, always show thumbnail
- Fix duplicate title in reader mode with fuzzy matching
- Enhance reader mode with markdown formatting support
- Fix paragraph preservation in reader mode article content
- Add Reader Mode for news articles
- Add article preview modal to News page
- Add prominent open-in-new-tab button for videos
- Add inline YouTube video playback to News page
- Move News link to between Dashboard and Bots in nav
- Fix news timestamps: add UTC timezone indicator (Z suffix)
- Add periodic refresh for news article timestamps
- Add cache files and db backup patterns to gitignore
- Fix US debt counter to always count up
- Add US National Debt counter and halving countdown format toggle
- Fix BTC halving countdown timer - use stable dependency
- Add Fear/Greed Index and BTC Halving countdown to News page
- Add video news section with YouTube crypto channels
- Add feedparser dependency for news aggregation
- Fix Dashboard bot cards: profit and deals display
- Add crypto news aggregation tab with 24-hour caching

## [v0.76.0] - 2025-11-29

- Fix: Summary PnL chart shows relative profit for time range
- Fix: Most profitable bot card respects time range filter
- Fix: PnL by pair chart respects time range filter
- Fix: PnL stat should sum profits within selected time range
- Fix: PnL stat also showing $0 on by_pair tab
- Fix: Closed trades count incorrectly showing days instead of trades
- Optimize startup: lazy load pages and defer non-critical API calls
- Fix Portfolio page showing different values than header
- Fix AI Reasoning modal missing initial buy log
- Fix Dashboard showing different Account Value than header
- Fix order validation to use correct aggregate BTC value from balance_breakdown
- Fix section numbering: Strategy Parameters shows as 6 for AI, 7 for others
- Add validation to block save when manual order values are below exchange minimum
- Fix NaN warning in strategy parameter inputs
- Frontend: Budget settings only show in AI mode, not Manual mode
- Frontend: Add Max Concurrent Positions to Bot Budget Allocation section
- Frontend: Move Budget Allocation into Strategy Parameters for AI bots
- Fix aggregate BTC calculation: use current prices, not cost basis
- Frontend: Reorganize AI bot settings with conditional budget display
- Manual order sizing: use aggregate value for percentage calculations
- Add Manual Order Sizing group to frontend display order
- Optimize portfolio API: parallel price fetches + fix balance breakdown
- Fix portfolio balance breakdown for legacy positions
- Add 3Commas-style manual order sizing override
- Add MINIMUM PERCENTAGE to AI prompts to prevent below-minimum orders
- Update Claude API link to billing page
- Fix position_status in AI bot logs to show actual status
- Increase AI review timeout to 3 minutes
- Update AI review to scan all Coinbase coins in batches
- Extend tracked coins to include USD and USDC markets
- Redesign BlacklistManager with single table and category dropdowns
- Fix route order: Move /categories before /{symbol} to prevent conflicts
- Revert trailing slashes - endpoint works without them
- Fix: Add trailing slashes to category API endpoints
- Add category trading permissions with toggle UI
- Add weekly AI coin review service
- Add APPROVED coin category with green badges
- Add color-coded blacklist badges: BORDERLINE (yellow), QUESTIONABLE (orange), BLACKLISTED (red)
- Fix blacklist API trailing slash redirect issue
- Add coin blacklist feature
- Add THREE_MINUTE* synthetic candle support via 1-min aggregation
- Fix: Use ONE_MINUTE candles (THREE_MINUTE not supported by Coinbase)
- Support multi-timeframe BB% and faster technical checks
- Add debug logging for BB% take profit condition evaluation
- Add configurable DCA drop settings for AI bots
- Fix broken take profit conditions and add BB% support for AI bots
- Fix volume filter to always analyze pairs with open positions
- Fix deprecated token pricing - don't show misleading values
- Add legacy token price mapping for deprecated tokens
- Fix CoinGecko price fetching for free tier limits
- Add CoinGecko price fetching for DEX token valuations
- Fix DEX portfolio to show all tokens regardless of USD pricing
- Add old GALA token address (v1) for migration compatibility
- Switch to PublicNode RPC endpoints
- Add rate limiting delays and switch to Ankr RPC
- Switch to Cloudflare Ethereum RPC for better rate limits
- Add cUSDC, GALA, MANA tokens to DEX wallet service
- Fix corrupted DAI contract address
- Fix DEX portfolio rendering with optional chaining
- Integrate account filtering across all main pages
- Add account-specific portfolio endpoint with DEX support
- Fix accounts dropdown menu visibility
- Remove unused legacy Trading/MACD parameters from Settings
- Remove legacy Coinbase API credentials section from Settings
- Phase 9: Complete UI account switching integration
- Update handoff document with implementation status
- Phases 6-8: Complete Arbitrage Strategy Implementation
- Phase 5: Account Management & Context Switching
- Fix web3.py v6+ compatibility: Update middleware import
- Phase 4: Complete DEX frontend UI integration
- Phase 3: Complete Uniswap V3 integration with swap execution
- Phase 3: Add DEX client skeleton for Ethereum + Uniswap V3
- Fix order reconciliation monitor to use exchange_client
- Fix settings attribute names in main.py
- Phase 2: Add DEX fields to database schema
- Refactor: Complete exchange abstraction layer (Phase 1)
- Add exchange abstraction layer (Phase 1 foundation)
- Fix MP line to use bot's min_profit_percentage instead of hardcoded 2%
- Implement DCA budget protection to prevent insufficient DCA funds
- Fix AI budget calculation to use per-position budget
- Add Grok AI provider support to client validation
- Skip logging technical-only HOLD checks to reduce UI noise
- Implement two-tier bot checking architecture for efficient monitoring
- Fix Bollinger Band % crossing threshold input and add 3m timeframe
- Add exchange minimum order size requirement to AI prompts
- Add PhaseConditionSelector UI handler to AI Autonomous custom sell conditions
- Fix import error: use IndicatorCalculator class instead of standalone functions
- Add custom technical sell conditions to AI Autonomous strategy
- Replace hardcoded USDC PnL with dynamic API calculations
- Add USDC PnL placeholder cards to match BTC/USD column layout
- Add separate USDC Balance Breakdown column
- Fix budget availability check - add actual BTC balance verification
- Fix Dashboard Edit button to properly navigate and open bot edit modal
- Reorder bot config sections: group all AI-related settings together
- Improve Risk Tolerance UX with Manual option and preset visibility
- Add Duration column to closed positions table
- Sort History page tables by most recent first
- Fix limit order price precision: use product-specific decimals
- Implement product minimum fetching from product_precision.json
- AI aware of product minimums: inform AI and validate before execution
- Fix orphaned positions: mark as failed instead of expunging
- Add hard constraint: DCA only on meaningful drops below cost basis
- Add AI failsafe: auto-sell profitable positions when AI analysis fails
- Remove strict mode - AI bots are now purely AI-directed
- Improve control mode description to clarify AI vs user control
- Add toggle switch for AI bot control mode with conditional parameter display
- Fix AI autonomous strategy parameter handling and reorganization
- Update CLAUDE.md with production notes
- Add unrealized PnL sorting to Holdings table
- Fix USD Balance Breakdown to show only USD-denominated assets
- CRITICAL FIX: DCA failures should not abort entire bot cycle
- Add adaptive limit order with bid fallback
- Fix budget calculation: divide by max_concurrent_deals for fair per-position budget
- Sort closed positions by closure date (most recent first)
- Simplify sell order precision handling to match buy orders
- Add automatic order reconciliation monitor
- Fix market order fill tracking to handle slow fills properly
- Add precision rounding to all sell orders and enable OrderMonitor
- Fix get_order() unwrapping and add precision to strategy limit sells
- Fix limit order precision - use product_precision.json instead of Coinbase API
- Add enhanced error logging for limit order failures
- Fix limit close order size precision
- Implement proper partial fill handling for limit close orders
- Fix History sorting: closed positions now sort by closed_at desc
- Update Phase 5 bug report with Bugs #6 and #7
- Fix Bug #7: AIAutonomousStrategy missing _prepare_market_context
- Add logging to debug Coinbase limit order response format
- Bug #6: Add error logging to limit-close endpoint
- Fix Vite proxy IPv6 issue - use 127.0.0.1 instead of localhost
- Fix syntax error in strategy signatures
- Fix all 5 bugs identified in Phase 5 investigation
- Phase 5: Bug investigation report (no fixes applied)
- Phase 4: Code cleanup - unused variables and imports
- Phase 3: Type hint improvements
- Add HouseKeeping 1.1 progress report
- Phase 2: Code style improvements (PEP 8 compliance)
- Phase 1: Code formatting and documentation improvements
- Fix PEP 8 indentation and spacing issues (E129, E131, E302)
- Update bug investigation - all clear to proceed
- Add detailed potential bugs investigation report
- Add comprehensive code quality analysis for HouseKeeping_1.1
- Add handoff summary section - refactoring complete and ready for merge
- Update verification doc with post-deployment fixes summary
- CRITICAL FIX v5: Remove OLD_BACKUP files from repository
- CRITICAL FIX v4: Correct dependency overrides in main.py
- CRITICAL FIX v3: Change empty path endpoints from "" to "/"
- CRITICAL FIX v2: Remove prefix parameter entirely from sub-routers
- Add router include verification to API signature document
- CRITICAL FIX: Add explicit empty prefix to all sub-routers
- Add deployment instructions for HouseKeeping_1.0 production testing
- HOUSEKEEPING: Refactoring Complete - 7 Major Files Under 500 Lines
- STEP 7: Refactor positions_router.py (804 → 6 modules)
- STEP 6: Refactor bots.py router (760 → 5 modules)
- STEP 5: Add extraction plan for multi_bot_monitor.py
- Add session summary (4/13 files complete)
- Update progress: STEP 4 complete (coinbase_unified_client.py)
- STEP 4.5: Refactor coinbase_unified_client.py into wrapper (~260 lines)
- STEP 4.4: Extract coinbase_api/order_api.py (~300 lines)
- STEP 4.3: Extract coinbase_api/market_data_api.py (~150 lines)
- STEP 4.2: Extract coinbase_api/account_balance_api.py (~300 lines)
- Add STEP 4 detailed status tracking
- STEP 4.1: Extract coinbase_api/auth.py (~220 lines)
- Update progress: STEP 3 complete (trading_engine_v2.py)
- Add detailed completion plan for STEPs 4-13
- STEP 3.6: Refactor trading_engine_v2.py into wrapper class (~180 lines)
- STEP 3.5: Extract signal_processor.py from trading_engine_v2.py (~325 lines)
- STEP 3.4: Extract sell_executor.py from trading_engine_v2.py (~235 lines)
- STEP 3.3: Extract buy_executor.py from trading_engine_v2.py (~330 lines)
- Add comprehensive housekeeping progress tracker
- Document STEP 3 completion plan for trading_engine_v2.py refactoring
- STEP 3.2: Extract order_logger.py from trading_engine_v2.py (119 lines)
- STEP 3.1: Extract position_manager.py from trading_engine_v2.py (99 lines)
- STEP 2.FINAL: Refactor main.py - split into 5 routers (1658 → 133 lines)
- STEP 2.5: Extract system_router.py from main.py (207 lines)
- STEP 2.4: Extract settings_router.py from main.py (159 lines)
- STEP 2.3: Extract market_data_router.py from main.py (196 lines)
- STEP 2.2: Extract account_router.py from main.py (371 lines)
- STEP 2.1: Extract positions_router.py from main.py (769 lines)
- STEP 1.9: Rename original ai_autonomous.py to _OLD_BACKUP.py
- STEP 1.8b: Create main __init__.py to wire all extracted modules together
- STEP 1.8a: Extract strategy_definition.py (230 lines) from ai_autonomous.py
- STEP 1.7: Extract trading_decisions.py module (buy/sell/DCA logic)
- STEP 1.6: Extract market_analysis.py module (market context, web search, caching)
- STEP 1.5: Extract Grok API provider module
- STEP 1.4: Extract Gemini API provider module
- STEP 1.3: Extract Claude API provider module
- STEP 1.2: Extract prompts.py module with all prompt templates
- STEP 1.1: Create ai_autonomous/ directory structure
- Add detailed refactoring plan with 13 steps and risk assessment
- Add HOUSEKEEPING.md documentation for refactoring work
- Fix Portfolio BTC Balance Breakdown calculation
- Add trade statistics columns to Bots table
- Phase 3.1: Add overall PnL to Holdings table
- Phase 2.3 (Part 2): Complete bot limit order close execution logic
- Phase 2.3 (Part 1): Add bot limit order close configuration
- Add AI bot API credit indicators
- Add market close slippage warnings
- Fix: Move Pydantic model definitions before endpoint usage
- Add budget utilization percentage to bot cards
- Add deployment notes for v1.5.0 database migration

## [v0.75.0] - 2025-11-23

- Add limit order monitoring background service
- Add limit order status display and edit/cancel UI
- Add limit close modal UI with bid/ask slider
- Add limit order position closing - backend implementation
- Fix Portfolio BTC Balance Breakdown calculations

## [v0.74.3] - 2025-11-22

- Add cryptocurrency icons to Positions page

## [v0.74.2] - 2025-11-22

- Add sub-badges to Closed and Failed tabs in History page
- Rewrite badge logic to use simple count delta
- Add 1ms to most recent timestamp to properly clear badge
- Fix badge clear to use most recent position timestamp
- Add debug logging for badge count calculation
- Fix History tab badge timer infinite loop

## [v0.74.1] - 2025-11-22

- Suppress React Router v7 future flag warnings
- Add 2% minimum drop requirement for DCA safety orders
- updated to ignore yet another naming convention for db backups :-/

## [v0.74.0] - 2025-11-22

- Add USD value display next to BTC volume in Positions page

## [v0.73.0] - 2025-11-22

- Fix closed positions main table timestamps to use local timezone
- Convert History page timestamps to local timezone

## [v0.72.0] - 2025-11-22

- Add URL-based routing with React Router
- Add BTC/USD price display to header with 2-minute updates
- Show AI reasoning from most recent buy decision onwards
- Add position_id filter to AI bot logs API endpoint
- Link AI decision logs to positions after position creation

## [v0.71.0] - 2025-11-22

- Fix session corruption in batch AI decision logging by expunging failed positions instead of rollback
- Fix duplicate timestamp error in P&L chart by deduplicating data points
- Fix SQLAlchemy async session corruption in AI decision logging
- Fix budget calculation bug preventing bots from scanning for new opportunities
- Fix aggregate BTC calculation to include positions from database

## [v0.70.0] - 2025-11-22

- Use portfolio breakdown for aggregate BTC calculation to include all positions (even those in open trades)
- Fix aggregate BTC calculation by forcing fresh account data + document BTC bot budget rules in CLAUDE.md
- Make aggregate BTC calculation logs visible by changing to logger.warning()
- Add CRITICAL budget calculation documentation to CLAUDE.md
- Fix budget calculation logging visibility - change INFO to WARNING level
- Add Force Run feature for bots
- Use bot's actual budget_percentage in logs instead of hardcoded 90%
- Fix budget calculation: aggregate should be total account BTC value, not just available balance
- Fix double-subtraction bug in budget calculation - available balance already excludes positions
- Remove caching from get_btc_balance() to always fetch fresh balance
- Add Python bytecode cache clearing to bot.sh start/restart commands
- Simplify calculate_aggregate_btc_value to return actual BTC balance
- Fix aggregate BTC calculation to include BTC + BTC pairs only
- Simplify aggregate BTC calculation to use actual BTC balance
- Temporarily disable aggregate BTC cache to debug balance calculation
- Add debug logging to aggregate BTC value calculation
- Fix Coinbase API rate limiting (429 errors) with caching and retries
- Add fallback to get_accounts() when portfolio endpoint returns 403
- Fix budget calculation and config refresh bugs
- Add fallback to get_accounts() when portfolio endpoint returns 403
- Add debugging for History page badge auto-clear timer
- Create backend/scripts folder for one-off helper scripts
- Add auto-clearing timer to History page notification badge
- Trigger immediate re-analysis after position closes
- Fix order fill race condition with retry mechanism
- Fix double budget division bug in trading engine
- Fix critical database session bug preventing batch trades
- Fix double budget division causing orders below Coinbase minimum
- Add debug prints to _get_confidence_threshold_for_action to diagnose threshold issue
- Add debug prints for Grok batch analysis
- Add debug prints to see signal_data in should_buy()
- Add debug prints for budget calculation and should_buy logic
- Add debug prints for result processing loop to find exact hang point
- Add detailed debug prints in process_bot and process_bot_batch to find hang location
- Add debug prints in bot processing loop to find where it hangs
- Add comprehensive debug prints throughout monitor loop
- Use print() instead of logger for debugging - logger not showing in journalctl
- Add debug logging to diagnose why monitor loop isn't running
- Handle 403 rate limit errors gracefully with budget fallback
- Remove debug prints - monitor loop now working correctly
- Add debug prints throughout monitor loop
- Add more debug prints in monitor_loop
- Add debug prints to diagnose monitor loop not starting
- Fix multi-bot monitor not starting - AI bots now trade
- Remove unused bot-level AI Analysis Interval field
- Allow AI Analysis Interval range of 1-1440 minutes instead of 5-120
- Add database backups and temporary test scripts to .gitignore
- Fix execute_buy() to use actual filled amounts from Coinbase
- Reduce sell amount to 99% to handle discrepancy between tracked and actual balances
- Adjust bar chart margins to prevent top-squishing
- Restructure layout to match 3Commas time filter and chart tabs
- Make chart height match sidebar cards height
- Fix chart disposal error when navigating away from Bots page
- Add 'Most profitable bot' card and active trades count
- Improve bar chart tooltips to match 3Commas style
- Restructure P&L chart with sidebar stats like 3Commas
- Fix Summary PnL chart not displaying after switching tabs
- Add daily P&L bar chart for 'PnL by day' tab
- Replace P&L by pair table with bar chart
- Fix P&L endpoint route order - move before {position_id} route
- Add 3Commas-style P&L chart with comprehensive analytics
- Add professional loading spinners to improve UX
- Fix budget allocation to use max_concurrent_deals instead of pair count
- Fix force-close position to use profit_quote instead of profit_btc
- Add automatic deployment system
- Test backend auto-restart
- Test auto-deployment system
- Add deployment script for pulling from git on EC2
- Add percentage gains to Portfolio Totals on Bots page
- Add budget-aware bot monitoring and insufficient funds indicator
- Add red badge to History tab showing new closed positions
- Make site mobile-friendly with responsive layouts
- Add projected PnL display to Bots page
- Update risk tolerance confidence thresholds
- Fix React controlled input warnings in Bots.tsx
- Fix bot stats 500 error and frontend format crash
- Add OpenAI library and document AI strategy dependencies
- Upgrade Anthropic SDK to 0.74.0 to fix AsyncClient initialization error
- Add adaptive AI evaluation intervals and risk-based confidence thresholds
- Pass position and action context to strategy for intelligent web search
- Add DCA arrows to position chart and synthetic candles for entry timing
- Fix bot-macos.sh to only kill server processes, not browser connections
- Create unified AI prompt templates and add bot PnL tracking
- Give AI full control over sell decisions for autonomous bots
- Fix trade type labels: show 'Take Profit' for sell orders instead of 'DCA'
- Add macOS-compatible bot manager script
- Extend AI log time window to include 30s after position close
- Add backfill script to link existing AI logs to positions
- Add expandable closed positions with trade details, duration, and AI reasoning history
- Add failed order tracking and fix portfolio accuracy
- Add batch price endpoint and optimize frontend price fetching
- Add 10 second timeout to Vite API proxy
- Revert to simple f-string formatting that worked for base orders
- Fix API connection by using Vite proxy instead of direct backend URL
- Configure backend to use port 8100, frontend stays on 5173
- Revert frontend to use backend on port 8000
- Update frontend to use backend port 8100
- Fix Coinbase precision - use fixed-width decimal formatting
- Fix limit_price precision and remove hardcoded dev paths
- Consolidate Coinbase API clients into unified implementation
- Apply precision formatting to legacy CoinbaseClient as well
- Fix PREVIEW_INVALID_QUOTE_SIZE_PRECISION error by applying proper precision formatting
- Add retry logic and error tracking for market data failures
- Fix DCA order precision to avoid Coinbase PREVIEW_INVALID_QUOTE_SIZE_PRECISION error
- Fix DCA order size calculation to use position's initial balance
- Update bot.sh to use systemctl for service management
- Fix sell order execution by properly handling Coinbase API response
- Add minimum order size validation warnings to bot creation modal
- Fix import error - use CoinbaseClient directly
- Add minimum order size validation
- Add detailed branch workflow and cleanup instructions
- Add comprehensive development roadmap
- Consolidate documentation into /docs folder
- Fix Coinbase quote size precision error
- Fix TypeScript linting errors
- Improve Coinbase error message extraction
- Add notes and error fields to PositionResponse schema
- Add position notes feature (like 3Commas)
- Add position error tracking and display (like 3Commas)
- Add detailed Coinbase error logging for failed orders
- Fix DCA not triggering due to missing current_price in batch mode
- Fix duplicate AI log entries for batch analysis
- Add comprehensive debug logging to track duplicate AI opinion source
- Fix REAL cause of duplicate AI opinions - double monitor loop start
- Document duplicate AI opinions race condition fix in HANDOFF.md
- Fix duplicate AI opinions race condition
- Extract API_BASE_URL to centralized config
- Add 3Commas-style manual vs automatic DCA tracking
- Document DCA greenlet fix and API rate limit optimization
- Fix greenlet error preventing DCA order evaluation
- Add close position confirmation modal with proper warnings
- Document pending frontend work and known issues in HANDOFF
- Wire up position action buttons with proper handlers
- Improve bot monitoring responsiveness and database stability
- Sell 99.99% to prevent precision/rounding rejections
- Fix critical bug: Require order_id for buy/sell trades
- Integrate order monitor into MultiBotMonitor
- Fix duplicate AI log entries for batch analysis
- Add AI sentiment indicators and DCA visualization, fix bugs
- Add ESC key handler to close bot config modal
- Only show 'All' buttons for markets with available pairs
- Hide unavailable markets instead of graying them out
- Implement 3Commas-style single-market constraint for pair selection
- Reorganize bot configuration form into numbered sections
- Add 3Commas-style pair selection and interval configuration
- Fix Dashboard BotCard profit display error
- Add comprehensive PnL stats broken down by USD/BTC
- Refactor charts: separate oscillator panes with synchronized time scales
- Improve chart indicators: add priceScaleId and MACD/RSI enhancements
- Fix duplicate Entry/Target labels when changing chart type
- Fix price axis disappearing when switching to Heikin-Ashi
- Re-add indicator rendering functionality
- Fix chart: remove stop loss line and use actual profit target from config
- Use actual profit target from bot config instead of hardcoded 2%
- Remove stop loss reference line from chart (not used in strategy)
- Implement full indicator rendering system for TradingView charts
- Fix chart not displaying: use correct 'time' field from API
- Fix chart NaN error by filtering invalid candle data
- Adjust sell confidence threshold to 65%
- Lower AI sell confidence threshold to 50%
- Raise AI confidence threshold to 80% for all trades
- Fix AI ambivalence by adding temperature=0 to all AI calls
- Add order monitoring service for limit orders
- Add limit order support to trading engine
- Add pending_orders_count to API and frontend (Part 3 - Final)
- Add safety_order_type configuration parameter (Part 2)
- Add pending_orders system for limit order tracking (Part 1)
- Fix averaging orders (Avg. O) display to match 3Commas logic
- Add lightweight chart modal option with full programmatic control
- Add position reference prices to chart modal header
- Prevent background page scroll when chart modal is open
- Fix TradingView widget cleanup error on modal close
- Fix TradingView widget initialization error
- Add TradingView chart integration to Active Deals page
- Feature: Add clickable sorting to table column headers
- UX: Add 3Commas-style overall stats panel and simplified filters
- UX: Add 3Commas-style column headers to deals table
- Fix: Display base currency correctly in Volume column
- UX: Remove redundant coin amount from Filled percentage line
- UX: Add smart collision detection for price bar labels
- UX: Redesign price bar to match 3Commas with vertical tick marks
- Fix: Close unclosed Active Deals Section div and fix ternary operator
- Fix: Remove duplicate JSX code causing TypeScript compilation errors
- Major UX: Transform deal cards to 3Commas-style horizontal layout
- Feature: Add 3Commas-style tick marks with labels on Price Movement bar
- Feature: Add 3Commas-style dynamic labels to Price Movement bar
- Fix: Dynamic range for Price Movement bar visualization
- Fix: Use get_current_price() for ticker endpoint
- Fix: Align chart P&L calculation with main position P&L display
- Fix: Resolve greenlet async error (xd2s) in AIBotLog database operations
- Fix: Resolve AIBotLog SQLAlchemy error (7s2a) by fixing context field duplication
- Lint: Fix final architectural errors (E402, F401)
- Lint: Fix all remaining linting errors (E712, F841, F821, E722)
- Lint: Apply Python best practices and fix linting errors
- Fix: Move formatPrice utility to top level to fix DealChart scope error
- Refactor: Migrate to StrategyTradingEngine and remove old TradingEngine
- cleanup: Remove unused price_monitor.py file
- Refactor: Extract middleware to separate module
- docs: Update HANDOFF.md with Step 2 (schema extraction) completion
- Refactor: Extract Pydantic schemas to centralized schemas module
- docs: Update HANDOFF.md with Phase 1 modularization progress
- Refactor: Extract shared indicator utilities to eliminate code duplication
- Restore full Positions.tsx with all features lost in merge
- Restore Gain/Loss metadata line to position charts
- Housekeeping: Clean up old files and improve gitignore
- Fix: Replace totalProfitBTC with totalProfitQuote in Dashboard
- Fix: Update Positions.tsx field names for multi-currency support
- Fix: Re-apply timezone-aware date formatting to Positions page after merge
- Complete bot balance isolation system and fix portfolio/timezone issues
- Add modular multi-quote currency support (BTC + USD) - Phase 1
- Move closed positions to separate History page
- Update price indicator label from 'Entry' to 'Avg Entry'
- Add visual price movement indicator to position cards
- Fix Current Profit showing 0% in compact position view
- Fix USD currency display in positions/deals
- Fix frontend display of USD prices in AI Bot Logs
- Fix USD price display formatting in AI logs
- Fix Grok model name and implement Claude batch analysis
- Use candle data for current price instead of unreliable ticker API
- Fix AI bot logging to only process pairs with valid market data
- Fix AI Bot price data collection for batch analysis
- Enhance DealChart with full Charts page functionality
- Add bot name display to position details
- Fix hardcoded currency symbols in position details
- Fix crypto price precision for AI analysis
- Fix KeyError when candles are empty
- Add Grok support + optimize batch analysis for position quota
- Add Grok AI support with batch analysis
- WIP: Add batch AI analysis for multi-pair bots
- Add per-bot check_interval with AI provider-specific defaults
- Add position-specific AI logs modal
- Fix API quota issues - increase monitor interval to 10min and fix middleware
- Fix price display in AI logs and add product_id to positions
- Fix critical trade execution bug - trades now execute successfully
- Add transaction rollback: positions only persist if trade succeeds
- Update handoff: Monitor likely not starting - key hypothesis identified
- Add comprehensive handoff document for trade execution bug investigation
- Add debug logging to trace trade execution failure
- Fix critical database transaction conflicts preventing trades
- Add product_id to AI bot logs API response
- Add profit calculation method option (cost_basis vs base_order)
- Fix product_id bug and implement parallel batch processing
- Fix division by zero error in AI autonomous strategy
- Fix AI logs to show AI's actual recommendation, not bot's action
- Change hold icon from Minus to CircleDot for better clarity
- Add trading pair to AI logs + UI improvements
- Fix AI autonomous bot analysis and reasoning logs
- Implement smart budget division by max concurrent deals
- Add max concurrent deals and AI provider display
- Update checklist: Mark AI features and 3Commas UI as complete
- Add AI provider API key fields to Settings config
- Add AI provider selection, dynamic trading pairs, and 3Commas-style UI
- Final session update: Mark all completed features in checklist
- Add AI bot reasoning logs and custom instructions
- Update checklist: mark clone bots and AI log infrastructure as complete
- Add Clone Bots and AI Reasoning Log features
- Fix: Stopped bots now continue managing existing positions
- Update checklist: mark trailing TP/SL as complete
- Add proper trailing take profit and trailing stop loss
- Add .claude/ and .pids/ to gitignore
- Update README with AI bot and all new features
- Add comprehensive handoff document for laptop migration
- Add AI Autonomous Trading Bot powered by Claude AI
- Update checklist: mark bot templates as complete
- Add bot templates system with default presets
- Update checklist: mark multi-pair bots and budget splitting as complete
- Add budget splitting option for multi-pair bots
- Add multi-pair bot UI - frontend implementation
- WIP: Multi-pair bots backend implementation
- Update checklist with recent completed features
- Fix bot Edit button not working on Dashboard
- Add real-time price updates to Deals page
- Add safety order price level visualization to deal charts
- Add Take Profit and Stop Loss lines to deal charts
- Update settings
- Add multi-pair bots to roadmap as critical 3Commas feature
- Update checklist with dashboard overhaul completion
- Overhaul Dashboard with 3Commas-style metrics and recent deals
- Add product_id tracking to positions for accurate chart display
- Implement 3Commas-style DCA bot platform with full deal management
- Add crossing above/below operators to all applicable indicators
- Refactor to true 3Commas-style phase-based conditions
- Add comprehensive user guide for conditional strategy builder
- Implement 3Commas-style conditional DCA strategy system
- Add Heikin-Ashi candle option to Charts page
- Implement advanced charting with TradingView-style indicators
- Fix chart error handling and port management
- Fix lightweight-charts v5 API - use correct method names
- Add comprehensive documentation
- Fix lightweight-charts v5 API compatibility
- Initial commit: ETH/BTC trading bot with TradingView-style charts
