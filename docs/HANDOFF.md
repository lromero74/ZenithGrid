# v5 worktree handoff

## Update 2027-01-02 (v5.2.4: report scheduler unstuck + paper deposit header refresh)

Reports: gathered report_data carried the balance_as_of snapshot
datetime into the JSON Report column; every scheduled generation
failed at flush from 2026-12-24 on, next_run_at never advanced, and
all 14 enabled schedules wedged (weekly due Dec 24, monthly/semi due
Jan 1, every account). Fixed with an ISO string at the gather source
plus a recursive _json_safe_report_data guard at the single storage
site in report_scheduler; regression test persists a datetime-bearing
gather through generate_report_for_schedule. Paper trading:
deposit/withdraw/reset now invalidate the account-value-summary
cache (backend) and the account-value-summary query (frontend), so
the header balance reflects the change immediately. Shipped as
v5.2.4 (zgctl; trader restarted, warmup verified). Within ~25 min of
deploy the scheduler caught up every wedged schedule: the paper
Weekly Report (schedule 40) generated and sent 2027-01-02 07:29 UTC,
next due Mon Jan 4 06:00 UTC; all 14 enabled schedules advanced.
Note the failed manual run Louis saw just before deploy (report 715)
was the old build hitting the same bug.


## Update 2027-01-02 (one-spare standby, shipping as v5.2.3)

Borrowers keep one spare slot standing by: hand-back now requires
>=2 spare (allowance hovers at open+1, no borrow/give-back flap —
live v5.2.2 behaviour showed a give-back at 06:23 chased by a
re-borrow at 06:30). Bots list denominator becomes the effective
allowance with a "+N borrowed · 30 default" / "-N lent · 30 default"
line, per Louis's requested format (35/36, +6 borrowed, 30 default).


## Update 2027-01-02 (idle borrowed slots hand back, shipping as v5.2.2)

plan_giveback's trigger now keys on the effective allowance
(configured + net borrowed) instead of the configured max alone: a
borrower with open deals below its borrowed allowance hands one idle
slot back to its lender per pass cycle (LIFO, dust unwind unchanged),
and the freed slot can be lent onward in the same cycle because
give-backs run before borrows. A bot that handed back may not
re-borrow in the same cycle. This removes the starvation case where
borrowed allowance sat unused on one bot while another sat at its cap
with no lender spare. Pass + engine tests cover the needy/lender-
tapped-out case, handback with no needy bot, and same-cycle onward
lending. Python-only (trader pass); no Rust or frontend change.
Shipped as v5.2.2 (merge 914c92ca4, zgctl deploy; trader restarted).
Live proof minutes after deploy: giveback_reversal events for bots
146 (RSI RUNNING, 39 open vs 42 allowed) and 149 (MACD) — idle slots
settling toward used counts one per cycle. Note: select_tests also
showed test_wtd_mtd_qtd_ytd_are_cumulative failing on untouched main
— a test bug, not an endpoint bug (it asserted YTD >= daily, but
signed PnL makes YTD smaller than today when yesterday lost money);
fixed on main by asserting exact per-period fixture sums.


## Update 2027-01-01 (deal-exchange display fix, shipping as v5.2.1)

Prod check: Paper Trading (account 3) USDC group has deal_exchange_enabled=true
in the DB with 52 ledger events — the rebalancer toggle only *looked* off
because the deployed Rust (rust-0.9.91) predates the deal-exchange GET
fields and the frontend defaults a missing field to off. On this branch:
Rust save_rebalancer now parses/writes deal_exchange_enabled (update +
insert, parity scenario added mirroring the dynamic-max one); the bot list
gains deal_exchange_net_slots/effective_max_deals (Python, from
load_bot_derived_state, account-scoped test incl. same-user second
account); BotListItem shows "+N borrowed · M allowed" / "−N lent · M
allowed" under the configured Active trades count. Targeted Python (94)
and frontend (44) tests, cargo check/test, flake8, tsc all green;
Shipped 2027-01-01 as v5.2.1 + rust-0.9.95 (merge 2719d270a): frontend
activated, zgctl deployed the Python web (trader untouched, warmup
survived), ship-rust activated rust-0.9.95 after the full gates
(select_tests incl. 3186 parity, live parity 224/224). Verified live:
Rust GET rebalancer reports deal_exchange_enabled=true for the paper
USDC group, and the Python bot list reports net/allowed 146:+12/42,
147:−18/12, 148:0/30, 149:+6/36 — matching the ledger replay.

## Update 2026-12-23 (v5.2.0: polished War table picker)

War solo has a Classic/Polished table toggle (Classic default, rooms and
race stay Classic). The polished side mounts the SharedGames v1.10.1
embed, resumes mid-deal games, and reports through the outcome contract.
Three review rounds (NO-GO → fix → GO → hardening → final GO). Frontend
only — no backend restart, no warmup.

## Update 2026-12-20 (v5.1.0: shared-games v1.9.0 outcome contract in War and Spades)

SharedGames v1.9.0 (generic MatchResult outcome contract, reviewed in the
shared-games-contract agent room) is integrated on the ZenithGrid side:
War and Spades build the engine's canonical match result at game end
(appId zenithgrid) and record the local score through the existing
high-score sync, at-most-once per deal, via one shared helper
(`frontend/src/pages/games/utils/engineOutcome.ts`, tested). Spades ties
now report draw instead of loss. Subagent adversarial review: first pass
NO-GO (team-win misclassified as draw), fixed with teammate-aware
placement, re-review GO. Release commit follows on main as v5.1.0.

## Update 2026-12-20 (price-gate cancellation defect — fixed on main, enters the re-cut)

An external read-only review of PR #144 (merged head `4fc94c739`)
found a cancellation defect in the Rust price gate
(`backend-rs/src/account_client.rs`, `price_gate::shared`). The
in-flight map entry was removed only by the CREATOR after its own
await settled. If the creator was cancelled mid-fetch (request
dropped / timed out), the entry stayed in the map forever, pinning
the shared fetch future — and the `OwnedSemaphorePermit` inside
it — so the fetch was never polled again and its permit never
released: four abandoned distinct lookups exhausted all 4 permits
and stalled every unrelated price indefinitely. Second flaw: if a
FOLLOWER drove the fetch to completion after the creator was
cancelled, the settled result (errors included) stayed in the map
and was served to later callers past the price cache's TTL.

Fix (this PR, branch `fix/price-gate-cancellation`, based on
origin/main `4fc94c739`): the creator now holds the entry through
an `EntryCleanup` Drop guard, so the entry is removed when the
creator's call settles OR when it is dropped, however it ends. A
cancelled creator drops the last map reference to the shared
future, so the fetch future is dropped and its permit released; a
result's lifetime is the price cache's TTL again, whoever
completed the fetch, and errors live only in the designed 404
negative cache. One documented corner widens: a caller arriving
after the creator dropped, while a follower still drives the
orphaned fetch, starts a second fetch for that product instead of
joining it — the semaphore and pacer still bound upstream cost.
The #144 contract is otherwise unchanged (single-flight, max 4
in flight, >=200ms pacing, global 60s fail-fast 429 cooldown).

Tests (fake/blocking transports only, no Coinbase traffic), all
red on `4fc94c739` and green after the fix: (1) four blocked
fetches with all creators aborted, then an unrelated fifth lookup
completes and an abandoned product refetches; (2) a follower
survives creator cancellation, receives the result, and the entry
is released (fresh lookup refetches); (3) a follower-completed
error is not retained (fresh lookup refetches), and at the
`public_mid_price_via` level a follower-completed price is not
served past the price-cache TTL. Full Rust lib suite: 476 passed,
0 failed; clippy `-D warnings` and `cargo fmt --check` clean;
symbol registry `--verify` current. The selector's PG-backed Rust
integration targets fail at harness setup on this VM (no
PostgreSQL 16, `initdb` cannot start a throwaway cluster) —
verified byte-identical on pristine origin/main (`--test
trader_state_loaders`: 12 failed / 0 passed both trees), so that
leg is environmental, not this change.

**Release coordination:** the v5.0.22 / rust-0.9.94 tags point at
`6ec7432fd`, which predates both PR #144 and this fix. Nothing has
deployed. The parent has decided the release re-cuts from main on
resume, so this merge enters the cut automatically.

## Update 2026-12-20 (Rust exchange-feed fallback pacing — NOT in the v5.0.22 cut)

A committee check of the decision-29 fallback (PR #90 Python,
PR #143 Rust) confirmed the reviewer's static-risk concern on the
Rust side only. Python's fallback is bounded end to end
(`api_cache.get_or_fetch` single-flight + `public_market_data`
pacer: max 4 physical requests in flight, 200ms minimum emission
interval, process-global 60s cooldown on 429 with one retry;
verified by fake-transport exercise: 30 missing symbols = 30 paced
calls, 3 overlapping refreshes of the same 10 = 10 calls, a 429
delays even unrelated symbols). Rust's `public_mid_price` had the
caches (60s price / 300s negative, same as Python) but NO pacing,
NO in-flight dedup, and NO 429 cooldown: a fake-transport exercise
showed 30 missing symbols = 30 simultaneous sends, the same
product requested 3x concurrently = 3 sends, two overlapping
portfolio refreshes over 6 missing = 12 sends, and a 429 followed
by an immediate second send.

Fix (this PR, branch `fix/rust-public-price-pacing`, based on
origin/main `6ec7432fd`): a process-global price gate inside
`backend-rs/src/account_client.rs` (`price_gate`) now sits under
`public_mid_price_via`'s cache-miss path, mirroring Python:
single-flight per product, max 4 physical fetches in flight,
emissions paced >=200ms apart, and a 429 stamps a process-global
60s cooldown during which new fetches fail fast with NO upstream
send. One deliberate divergence, recorded in the module docs:
Python sleeps out the cooldown inside the request and retries
once; Rust fails fast (the fallback already treats a fetch error
as "unpriced"), so call-volume protection is identical and only
the latency shape differs. `price_altcoins_usd`'s `join_all` is
unchanged — the gate below it bounds physical calls, exactly as
Python's unbounded `asyncio.gather` sits over its pacer. The
`exchange::Transport` trait's `send` gained a `+ Send` future
bound (load-bearing for the shared fetch; no `dyn Transport`
exists). Tests are fake-transport only (no live Coinbase calls):
429 cooldown blocks same- and other-product fetches with zero
extra sends, concurrent same-product misses share one fetch,
an 8-product fan-out stays <=4 in flight and paced, and two
overlapping `price_altcoins_usd` refreshes over 6 missing
products make 6 sends total. Full Rust lib suite: 472 passed,
0 failed (run with TMPDIR on a roomy filesystem — with the shared
/tmp tmpfs full, 31 unrelated file-fixture tests fail identically
on pristine main; that is the /tmp-full artifact, not this
change). Clippy `-D warnings` and `cargo fmt --check` clean
(both also re-run green inside `select_tests.py --run`, whose
selector picks the Rust suite for this diff; its PG-backed
integration tests cannot run on this VM at all — no PostgreSQL 16
is installed (`initdb not found` at harness setup) — and fail
identically on pristine main, verified on
`--test account_portfolio_http`). Symbol registry `--verify`:
current.

**Release coordination:** this fix is NOT in the v5.0.22 /
rust-0.9.94 cut described in the next section (the cut predates
it). Nothing has deployed; whether the train re-cuts to include
it is the coordinator's call.

## Update 2026-12-20 (v5.0.22 / rust-0.9.94 close-out train — release cut)

Release **v5.0.22** (Rust **rust-0.9.94**) cut from main
`71681525a`. This train closes out the v5.0.21 rollout:

- **PR #139** (merged): the DetachedInstanceError fix — the
  rebalancer group cache now holds immutable snapshots instead of
  live ORM rows. It was held out of v5.0.21 because the Rust
  activator's version-equality check requires the Python and Rust
  versions to advance together; it ships in this combined cut.
- **PR #143** (merged): the Rust portfolio route now carries
  PR #90's price labeling (`price_source` per holding,
  `fallback_priced_symbols` top-level) AND the decision-29
  exchange-feed fallback pricing itself — both were missing in
  Rust, which is what failed rust-0.9.93's activation smoke
  (220/224) and auto-rolled production back to rust-0.9.91.
- **PR #142** (merged; supersedes PRs #92 and #132, both closed):
  the Phase 0 stack — append-only snapshot vintages (migration
  120) plus Rust latest-capture semantics, with the
  `LATEST_CAPTURE_IDS` fragment scoped per call site after
  synthetic-data measurement (unscoped, a narrow read's cost grew
  with total table size; scoped, it is flat), and the expense/goal
  parity cases trimmed at `15b08e6a9` restored.
- **PR #141** (merged): bot deletion is refused up front, in both
  stacks, when the bot has deal-exchange ledger history
  (borrower or lender, even fully reversed).
- **PR #138** (merged earlier): migration 122 (exact-fraction
  `*_frac` columns) and the frac-writing code. v5.0.21 was cut
  before it, so this is the first release that carries it:
  migration 122 runs in this train, before any frac-writing
  binary serves traffic.

Deploy path (zgctl refuses migration releases, so the supervised
manual sequence): pg_dump + restore-verify -> stop web+trader ->
host checkout of v5.0.22 -> `update.py --migrate-only
--no-backup` (applies migrations 120 and 122; verify the
append-only snapshot schema and the `*_frac` columns) -> frontend
activate -> `zgctl restart web trader --yes` -> both health
roles report v5.0.22 -> seed `~/.zenithgrid/zgctl-deploy.json`
-> activate rust-0.9.94 (its smoke includes the portfolio route)
-> bench + `docs/rust_perf/rust-0.9.94.json` via docs PR ->
verify the trader journal's DetachedInstanceError /
shadow-evaluation failure lines stop growing. Gate 4 (full
parity suite, serial, ship-rust's exact invocation, no waivers)
must be green on this release SHA before the deploy starts. The
staged rust-0.9.92 binaries remain DO NOT ACTIVATE; rust-0.9.93
was never activated (smoke failure) and is superseded by
rust-0.9.94.

## Update 2026-12-20 (snapshot-vintage stack rebased over #107: parity cases restored, latest-capture query scoped)

PR #132's stack (PR #92's migration 120 + Python append-only snapshot
vintages, plus the Rust latest-capture mirror) is rebased onto main
`adb689460` (post-#107) as branch `fix/vintage-latest-capture-rebased`,
superseding PR #132; #92/#132 stay open for the coordinator to close.
Rebase conflicts were in the Python half only (Rust merged clean):
`report_data_service` (H2's account-less early return now returns the
vintage triple `(0.0, None, None)`), `goal_snapshot_service` (latest-
per-account values kept, H1's no-cross-account-total rule kept — the
pre-#107 total fallback was NOT restored), `reports_generation_router`
(both the vintage delegate and #107's `account_id`-scoped annual-return
helper kept), one stale mock stub dropped from `test_reports_router`
(the H2 early return makes it dead code), HANDOFF kept both sides.
Verified during the rebase: the F4 average-balance read is unfiltered
by vintage on BOTH Python and Rust (the old rebase warning's claim
that Python dedupes before averaging does not match the code), so it
was left identical on both sides.

Parity: the expense-coverage case trimmed in `15b08e6a9` is restored
verbatim and passes; the goal-trend case is restored as an
`assert_same` check with its exact-value assertion documented as
unreachable over HTTP — the trend route runs on the read-only session,
so both backends 500 identically on the backfill insert (Rust mirrors
by design). Full vintage file: 6 passed.

Query cost, settled by measurement (synthetic snapshots, prod
indexes): the unscoped `LATEST_CAPTURE_IDS` fragment seq-scanned the
whole table on every narrow read (43,800 rows: 634 buffers; 584,400
rows: 15,880 buffers / 696 ms). The fragment is now scoped per call
site to the outer query's user/account/date window in both Rust files
(13-23 buffers, ~0.2-1.6 ms, flat with table size); result sets
verified identical (counts and sums) on the synthetic data before the
change shipped. Migration 120 still must not run anywhere until this
stack merges.

## Update 2026-12-19 (Phase 0 pair completed on this branch: Rust latest-capture fix stacked)

PR #92's branch now carries BOTH halves of the Phase 0 vintage pair.
The Python half (this branch's original work) makes snapshot captures
append-only and reads the latest capture (max id) per (account, day);
the stacked commit `fix(rust): latest-capture semantics for snapshot
vintages` makes the Rust reads do the same. Before that fix the Rust
side SUMmed every same-day capture (expense-coverage balance in
`reports.rs` `user_trading_metrics`, goal-snapshot backfill sums, and
the `system.rs` account-value history/latest aggregates), so once
migration 120 lands, a re-captured day would be double-counted in
Rust-served reads. Parity coverage: `parity/test_snapshot_vintages.py`
(repeated same-day captures across two accounts AND two users, exact
deduped totals asserted on the account-value history/latest reads;
the two reports.rs sites share the same filter — the file's
docstring records why they cannot be isolated over HTTP on this
branch). The stack also brings `parity/schema.sql` to migration
120's post-state (the harness DB still carried the pre-migration
unique constraint, so it could not hold two same-day captures at
all). Migration 120 must not run anywhere until this branch — both
halves together — has merged.

Rebase warning: when this branch rebases over the F1–F7 reports.rs
port (PR #107), the `user_trading_metrics` hunk must be re-applied
onto the ported file — in the ported version the snapshot SUM is the
F4 average-balance SUM over the lookback, where duplicate vintages
would double-weight a day; the Python side there dedupes before
averaging.

## Update 2026-12-20 (Rust portfolio price labeling ported — PR open, not merged)

The rust-0.9.93 activation failed its live-parity smoke (220/224): all 4
diffs were `GET /api/accounts/{id}/portfolio` on paper accounts. Python
(PR #90, decision 29) returns a per-holding `price_source` plus a
top-level `fallback_priced_symbols`; the Rust route emitted neither, and
the decision-29 exchange-feed fallback PRICING itself was also missing
in Rust (bulk-missing symbols were valued at $0 with no feed lookup).
This PR (branch `fix/rust-portfolio-price-source`) ports the full Python
semantics in `backend-rs/src/routes/account_portfolio.rs`:
`price_altcoins_usd` now returns (prices, sources, fallback_priced) and
prices still-missing symbols concurrently via the existing cached
`account_client::public_mid_price` (the Rust `get_current_price`);
`assemble_paper_holdings` labels BTC "exchange", stables "bulk",
altcoins from the source map, and emits `fallback_priced_symbols`. The
aggregate route's paper-only path shares `paper_portfolio`, matching
Python (its `_get_paper_portfolio` uses the same builder; the owned-merge
path drops the labels on both sides, unchanged). Coverage: new Rust unit
tests with Python-verified vectors (red first: 6 compile errors against
the old signatures) plus a parity case in
`parity/test_account_portfolio_ro.py` seeding Python's in-process
api_cache with a bulk-missing symbol — the Rust subprocess has no
seedable price cache, so the parity case pins Python's exact labeled
body and Rust's offline 500 shape (see the test's comment); live
equivalence rides the fedora smoke on the next activation. NOT merged,
tagged, or deployed — the coordinator integrates it into the v5.0.22 /
rust-0.9.94 close-out train.

## Update 2026-12-20 (bot delete vs deal-exchange ledger: clean 409 before side effects, both stacks)

External review finding: migration 121's ledger RESTRICT-references
bots as borrower (`deal_exchange_events.borrower_bot_id`) and lender
(`deal_exchange_legs.lender_bot_id`), and those rows survive give-back
reversals (the ledger is append-only). Both delete paths attempted
side effects BEFORE the database could reject the delete: Python
(`bot_crud_router.delete_bot`) cancelled resting exchange orders
(best-effort) and released bidirectional reservations, then hit the
FK at commit; Rust (`routes/bots.rs` `delete_bot`) ran its
bidirectional release update before the DELETE statement. A user
deleting a bot with any exchange history got cancelled orders and
then a failure. Fix (this PR): both stacks run a scoped history
check (any event naming the bot as borrower, any leg naming it as
lender, any state including reversed) right after the open-positions
check and before any side effect, returning 409 "Cannot delete bot
with deal-exchange history. Bots that have borrowed or lent deals
cannot be deleted." Bots with no history delete exactly as before.
Tests: Python unit (borrower / lender-only / reversed-only → 409,
the exchange-cancel mock asserted never awaited, the bot row intact;
red-first — all three failed pre-fix) and parity
(`test_bots_detail.py`: borrower and lender deletes under a live
borrow, borrower delete under a fully reversed borrow → identical
409 and unchanged bot tables on both stacks). No deploy: rides the
next train. The production ledger is empty (no group has ever been
enabled), so there is no live exposure.

## Update 2026-12-20 (URGENT: trader DetachedInstanceError on rebalancer-group cache — fixed, patch release follows)

Production v5.0.21's trader threw `DetachedInstanceError` on
`BotRebalancerGroup` every cycle (Fedora trader log, 13:05 UTC):
`bot_runner` → `effective_counting_max` →
`deal_exchange_resolver.py:88`. Root cause:
`rebalancer_gates.get_bot_rebalancer_group` cached the LIVE ORM row
for 60s; the populating session is per-cycle and short-lived, so the
cached row was detached and expired by the next read — and the
resolver reads `group.enabled` outside its try block, BEFORE the
`deal_exchange_enabled` check, so groups with the exchange OFF crashed
identically. Fix (this PR): the cache now stores an immutable scalar
snapshot (`BotRebalancerGroupSnapshot`, every scalar column copied
while the row is session-bound); all four cache consumers (resolver,
bull-flag, scanner gates, adaptive pass) only ever read scalar fields.
The one write-through consumer — the adaptive pass's dynamic-max
stamp — now stamps the live row loaded in its own session instead of
the cached object. Regression tests populate the cache in one session,
roll it back and close it, then read through the resolver in a second
session (flag off AND flag on with a live borrow). If the v5.0.21
train is idle when this merges, it ships immediately as patch
**v5.0.22** via zgctl; otherwise it rides the next train — either way
the trader-log error count is the verification signal. The shadow
failure growth GPT noted alongside (22837→23185) IS this same defect:
the trader journal's shadow-evaluation failures carry the identical
`BotRebalancerGroup ... is not bound to a Session` line (the shadow
evaluator reads through the same cache) — no separate triage needed.
**Outcome: PR #139 merged Dec 20 (`1357f44f9`), CI green. The
v5.0.22 deploy was HELD: the v5.0.21 train is mid-rollout (Python
live, rust-0.9.93 activation still owed), and the Rust activate
script's version-equality check would fail against a Python v5.0.22,
stranding the 0.9.93 activation. Ship v5.0.22 immediately AFTER
rust-0.9.93 activates (or fold the fix into the next cut); baseline
at hold time: 1,828 DetachedInstanceError lines in the trader
journal.**

## Update 2026-12-20 (v5.0.21 / rust-0.9.93 release cut — ship chain in flight)

Release **v5.0.21** (Rust **rust-0.9.93**) cut from main
`f40ec47c4` (merge of PR #107). This is the train that supersedes
the held v5.0.20: it carries everything merged since — PR #90
($0-pricing fallback), PR #91 (Phase 1 F1–F7 coverage, Python),
PR #94's Python half (maintenance-window endpoint + `kind`),
PR #107 (Rust reports.rs F1–F7 port), PR #119 (news split),
PR #121 + #126 (protective exits on invalid-indicator cycles,
both stacks), PR #122 (Rust mirrors: `partial`/`errors`,
`budget_data_available`), PR #124 (Rust stable-channel mirror,
QUEUE item 14), PR #127 (strategy_decisions golden regen + Rust
M1 mirror), PR #130 (soft-ceiling disabled-path coercion),
PR #133 (Rust pnl-timeseries `range_stats`), and the complete
deal-exchange build (PRs #104–#137; per-group flag still OFF).
`parity/route_ledger.json` is current at 417 routes. Phase 1 was
verified independent of migration 120 (PR #91 merged and passed
full CI on the pre-120 schema; migration 120 changes no columns),
so PR #92 stays unmerged and migration 120 does NOT run in this
train — it lands later with the supervised Phase-0 sequence,
together with PR #132 (Rust latest-capture vintage semantics,
stacked on #92, its parity green except the pre-existing
`test_list_expenses` F1–F7 absence on that base). The staged
rust-0.9.92 binaries remain DO NOT ACTIVATE. Remaining in this
chain, in order: ship-rust gates incl. gate 4 (full parity, serial,
test-user-owned checkout, no waivers) on the release SHA → zgctl
deploy of v5.0.21 (stale-version verify exit precedent applies)
→ confirm `/api/system/maintenance-window` answers JSON →
activate rust-0.9.93 → bench + `docs/rust_perf/rust-0.9.93.json`
via docs PR → browser verification by the parent agent.

## Update 2026-12-19 (golden fixture drift resolved: strategy_decisions regenerated + Rust M1 mirror)

`parity/golden/strategy_decisions.json` was stale on main: regenerating
it produced 4,521,554 bytes against the committed 4,522,272 (first
semantic diffs in `bidirectional_amount` / `base_order`), failing
`parity/test_golden_fixtures.py::test_strategy_decisions_fixture_is_current_and_hash_seed_independent`
and blocking the ship chain's gate-4 full-parity run. Root cause,
bisect-proven: regeneration reproduces the committed bytes exactly at
PR #104's merge (`63eedabee`) and flips at PR #109's merge
(`7ac0c23f1`, cq-python-m1-budget). PR #109's M1 fix removed the
strategy config's `budget_percentage` derivation (stale copy +
invented 10.0 default) from `_calculate_bidirectional_order_amount`:
the budget total is now resolved by the caller from the Bot row
(`Bot.get_reserved_balance`) and passed in as `bot_total_budget`,
failing closed at 0.0 when unresolved. The change was intended and
reviewed; the fixture simply was not regenerated (that PR's CI never
selected the golden fixtures), and PR #121 deliberately did not
regenerate it inside a stop-loss fix. Resolution here — regenerate,
do NOT revert:

- `parity/golden/gen_strategy_decisions.py`: the generator now
  simulates the production caller. `caller_bot_total_budget()` resolves
  the total exactly as `Bot.get_reserved_balance` does (aggregate x
  budget_percentage / 100 when positive, else the legacy reserved
  balances — 0 for a harness bot) and the bidirectional/base_order
  cases record it in their inputs. 24 new unresolved-budget cases
  (aggregate present, no kwarg) pin the fail-closed 0.0.
- Review evidence: across the 240 pre-existing bidirectional cases,
  every config carrying a real budget_percentage reproduces its old
  expected amount EXACTLY through the new path (212/212) — the sizing
  math never changed. The only expected-value changes are the
  intended M1 ones: 28 bidirectional + 18 base_order cases whose old
  values rested on the invented 10% default for percentage-less
  configs now fail closed.
- `backend-rs/src/engine/strategy/entry.rs`: the Rust M1 mirror owed
  since PR #109 — `calculate_bidirectional_order_amount` reads
  `bot_total_budget` from the inputs and fails closed at 0.0 when it
  is absent/null/non-positive, instead of deriving the total from
  the config copy with a 10.0 default. The inputs map flows through
  `check_base_order_conditions` exactly as Python's kwargs do.
- Gates: `parity/test_golden_fixtures.py` strategy_decisions test
  green (fixture current + hash-seed independent); cargo
  `golden_strategy_decisions` 16/16, `strategy_intent_dispatch`
  14/14, `trader_decision_slice` 11/11; fmt/clippy clean. (The
  stream_* golden tests fail in the local sandbox on pristine main
  too — their generators exit non-zero in this environment; CI is
  the arbiter for those, they are untouched here.)
- Addendum (Dec 20): `parity/route_ledger.json` regenerated on this
  PR's tree (ship chain, local parity run with `--write-ledger`, 13
  ledger tests passed): 417 routes / 416 api_routes. The one added
  route is `GET /api/bots/rebalancer/ledger` (deal-exchange step 1d,
  PR #131; `rust: true`, covered) — the regeneration PR #107's ledger
  update predated. No routes removed, no other entries changed. This
  closes the last two red tests on this PR
  (`test_committed_ledger_is_current`,
  `test_retires_with_does_not_change_existing_counts_or_nginx_map`).
## Update 2026-12-19 (F1–F7 Rust reports port + route ledger regeneration — in PR, not merged)

The Rust reports route now mirrors Python's Phase 1 F1–F7 expense
coverage semantics (PR #91's `backend/app/services/expense_service.py`
is the source of truth). This change is on branch
`fix/reports-rs-f1f7-parity` as an open PR; it is NOT merged, tagged,
or deployed, and production still runs the pre-port Rust binary.

What landed in the PR:

- `backend-rs/src/routes/reports.rs`: the coverage waterfall no
  longer zero-clamps or "blocks" — negative income flows through
  (`income_after_tax`, `shortfall`, `income_earmarked` can be
  negative, exactly as Python); a savings target with a capital gap
  now gates items below it with a `gated_by_savings_gap` marker
  while their own income-basis verdicts still run (F2); savings
  reservations are balance-basis facts clamped at >= 0 regardless
  of uncovered expenses above (F1/F6); one status vocabulary
  (funded/partial/uncovered) applies at every numeric balance,
  across the zero boundary (F5); the coverage result discloses its
  balance basis as `account_balance` (F4). No Rust caller supplies
  settled payments, so the F3 "paid" branch has no input on this
  route; the payment-adjusted basis is the raw balance.
- Projected income for the list-expenses route is now the
  realized-profit run-rate from closed-position history
  (`total_profit / 30 * period_days`), never balance x growth rate,
  and the annual return is derived from the same history relative
  to the AVERAGE snapshot balance over the lookback, never a point
  balance or the old compound annualization (F4).
- The coverage function takes an optional balance: the
  list-expenses route passes its numeric balance; the goal-snapshot
  backfill passes none, keeping the income-fallback path the Python
  snapshot services use.
- `parity/route_ledger.json` regenerated with the suite's own
  `--write-ledger` mechanism: 416 routes (was 415), adding
  `GET /api/system/maintenance-window` (Python-only, `rust: false`,
  from PR #94). Not hand-edited. Addendum (Dec 20, ship chain):
  PR #127 merged into this branch and the ledger was regenerated
  again on the combined tree — 417 routes, adding
  `GET /api/bots/rebalancer/ledger` (deal-exchange step 1d,
  PR #131; `rust: true`, covered); current main through PR #137
  merged in. This PR is the ship chain's next merge to main.
- Gates on the PR branch: `parity/test_reports.py` and
  `parity/test_ledger.py` green; cargo fmt, clippy (`-D warnings`),
  and cargo test green; `scripts/select_tests.py --run` green.

What remains in the ship chain (unchanged from the rust-0.9.92
section below and `docs/planning/QUEUE.md` item 2):

1. Merge this PR, then cut the NEXT rust tag from the fixed main —
   never activate the rust-0.9.92 binaries (they embody the old
   math). Rebuild via `deployment/rust/ship-rust.sh` gates 1–3, 5–6.
2. Re-run gate 4 (full parity suite, route (b): serial run in a
   test-user-owned checkout with a free `/tmp`) on the tagged SHA;
   require 0 failures.
3. Deploy the Python side of v5.0.20 first (zgctl), because the
   activation script requires the Rust and Python `/api/health`
   versions to match; then upload and activate the new Rust release
   with `deployment/rust/activate-rust-release.sh`.
4. Run `bench_routes.py` on the production host for the new tag and
   commit `docs/rust_perf/<tag>.json` plus the regenerated
   `docs/RUST_PERF.md` (the PR #70 bench-branch pattern).

## Update 2026-12-20 (deal-exchange Q6 in this PR: exact rational dust persistence — the pre-enablement precision ruling)

An external reviewer reproduced a precision case against the
merged build and asked the committee to decide it before any group
is enabled. A (target 1, max 3, open 3) borrows from B (2, 3, 2):
B surrenders 2/3 pts, holds 1/3 dust. C (1, 3, 3), at cap, should
then borrow against that dust alone — the zero-slot loan SYNTHESIS
§4 adopts explicitly. As persisted, every point value was rounded
into NUMERIC(12,6): B's dust read 333333/1000000 < 1/3, C's plan
returned None, and the stored replay broke conservation
(Σ eff + Σ dust = 3.999999 ≠ 4). Reproduced exactly (pass appended
1 event instead of 2) before deciding.

**Ruling (DECISIONS.md Q6): exact rational persistence.** The
committee weighed canonical rounded state (rejected: the 6dp
column was a storage accident, not a design decision; it breaks
the member-b §6 exact-rational mandate in both directions —
rounded-up dust would also mint cover from nothing — and leaks
micro-points through give-back shortfall arithmetic) and an
epsilon tolerance (rejected: it makes dust_created negative at
the cover boundary, minting up to ε per cycle, and leaves the
conservation identity broken). Implementation in this PR:

- Migration 122: `borrower_points_frac` (events) + `points_frac`,
  `dust_spent_frac`, `dust_created_frac` (legs), TEXT, canonical
  str(Fraction). Backfill is value-preserving (frac = Fraction of
  the stored Numeric); only NULL frac columns are filled.
- Single writer (`_append_event`) stores both copies from the
  same Fraction; a write-time invariant test pins
  numeric == _dec(Fraction(frac)) per field. Numeric columns are
  now display copies only; `_dec` is documented as such.
- Python loader prefers *_frac, falls back to the Numeric value
  for pre-122 rows (a stored 0.333333 still derives as
  333333/1000000 — history is never silently "corrected").
- Both ledger GETs (Python router + Rust) serve the exact value,
  float only at the response edge, so the audit panel reconciles
  with derived figures.
- Rust mirror: derive_exchange_states now runs on a reduced i128
  rational (gcd cross-cancellation before multiplying, checked
  ops, parse/overflow failure fails soft to the existing nulls
  path). Unit tests cover exact thirds derivation, the legacy
  fallback, and adversarial 17-significant-digit targets with
  coprime denominators.
- GPT's scenario is a regression test at four levels: the pass
  test (events == 2, dust spent exactly, conservation == 4), the
  DB writer/loader fidelity + legacy-fallback tests, the Rust
  unit tests, and a frac-seeded parity scenario
  (test_rebalancer_get_deal_exchange_thirds_exact /
  test_rebalancer_ledger_thirds_exact).

Non-changes, deliberate: event-level `dust_after` stays NULL (no
frac twin — per-lender dust lives in the legs); payload snapshots
unchanged (already exact str(Fraction) strings). Deploy order is
load-bearing: migration 122 lands before frac-writing binaries
(repo protocol already stops writers, migrates, then deploys);
rollback to a 121-era binary is safe via the fallback. Named
pre-existing gap, NOT fixed here: the SYNTHESIS §4 dust
write-down on config edit exists nowhere in deal_exchange*.py
and remains owed. The group flag is still OFF; nothing was
deployed; no group was enabled.

## Update 2026-12-20 (deal-exchange Step 1f in this PR: the flag toggle — the deal-exchange build is COMPLETE)

The final slice of the deal-exchange build. Steps 0, 1a, 1b,
1c, the external-review fixes, 1d, 1e, the pass-test flake fix,
step 2, and this step 1f are all merged; the build commissioned
Dec 19, 2026 is complete. The group flag has stayed OFF
throughout — nothing is deployed, and two acts remain
owner-directed and outside the build: flagging a first group
on, and running the step-2 force-compliance tool against a
real account.

What landed:
- Backend: `BotRebalancerSaveRequest` gains
  `deal_exchange_enabled: Optional[bool] = None`, and
  `save_rebalancer` assigns it only when the payload carries
  it (`if payload.deal_exchange_enabled is not None`) — the
  exact absent-vs-explicit pattern of `adaptive_enabled` and
  the dynamic-max fields. Absent leaves the stored flag
  unchanged in both stored states; explicit true sets it;
  explicit false clears it; the rebalancer GET reflects the
  saved value. No Rust change: the rebalancer PUT is
  Python-served by design (see the step-1d entry).
- Frontend: the read-only mode strip from step 1e is now a
  real switch (`DealExchangeToggle`, `role="switch"`, labelled
  per group currency) in the DealExchange component file —
  `BotBudgetRebalancer.tsx` stays under the 1,200-line ratchet
  (1,198) because all new UI lives in the component file. The
  toggle rides the normal Save payload like every other group
  field.
- Downstream invariant: the save path needs nothing extra for
  mutual exclusion — the adaptive pass returns immediately for
  a flagged group, the exchange pass runs only for flagged
  groups, and the counting resolver requires the flag strictly
  true, so a group saved with both toggles on is safe (adaptive
  simply never runs on it). No new trading behavior.

Tests (red first: the new backend test failed pre-fix — a PUT
carrying the flag left the stored flag False, the field was
silently dropped): absent-on-fresh stays off, true sets and
GET reflects, omitted preserves a stored True, false clears,
cross-account save carrying the flag is refused; frontend
payload tests pin the toggle (flagged save sends true,
toggle-off sends false, an unflagged group toggled on from the
panel saves true), replacing the step-1e test that pinned the
flag's absence from payloads.

Gate evidence: integrated-tree targeted suites (both
rebalancer router suites, the deal-exchange router suite, the
rebalance service directory, file sizes) 340 passed, 0 failed;
frontend `tsc --noEmit` clean and the four BotBudgetRebalancer
vitest suites 40 passed; flake8 clean; symbol registry
unchanged (no app functions added or renamed).

## Update 2026-12-20 (deal-exchange Step 2 in this PR: Q3 force-compliance mechanism, built and tested only)

The last build-order slice of the deal-exchange build. The
mechanism was NEVER run against production — tests run on the
SQLite test DB only, and running it against any real account
remains a separate owner-directed act.

What landed:
- `backend/app/services/rebalance/force_compliance.py`:
  `force_rebalancer_compliance(db, account_id, apply=False)`
  brings every rebalancer PARTICIPANT bot of the given account
  (the codebase's existing participant definition: account-scoped,
  rebalancer enabled, target > 0, strategy not grid/bull_flag,
  quote currency has a group row in that account) into
  compliance: it sets both `bot_rebalancer_target_pct` and
  `Bot.budget_percentage` to the bot's prescribed value. Setting
  `budget_percentage` here is the one sanctioned exception to
  step 0's rule — a deliberate operator-invoked compliance
  action, not a background pass. Open positions are never
  touched (planes in flight); the exchange ledger is never
  written (this is a config action, not an exchange event).
- PRESCRIBED VALUE = each bot's own stored rebalancer target
  ("reset-to-target per bot", SYNTHESIS §10's name for the Q3
  mechanism) — NOT an equal split of the group max. The record
  is explicit: DECISIONS.md Q3 defines forced compliance as
  setting bots to what the new setting would be instead of
  trusting values the old rebalancer may have written (the
  untrusted value was always `budget_percentage`, the old
  adaptive pass's output); SYNTHESIS §1 keeps each bot's
  user-configured allocation; and queue item 12 settles Louis's
  case — his group's configured targets were already the equal
  share, the inequality lived entirely in the engine-rewritten
  `budget_percentage`. An equal-split recompute would erase
  configured unequal targets, contradicting Q3's "individual
  control preserved going forward". A regression test pins a
  50/10 split staying 50/10.
- Entry point: `scripts/force_rebalancer_compliance.py` (the
  `scripts/purge_account.py` precedent — operator action, thin
  CLI over the service). `account_id` is a required positional
  (no all-accounts default); dry-run report by default; `--yes`
  applies and prints the same report from the written values.
- Audit: no repo admin-log table fits operator config actions,
  so the service emits one structured log line per run
  (account, applied flag, counts, per-changed-bot before/after)
  and returns the full per-bot report. No new table/migration.
- Tests (8, TDD): participants aligned (both fields), unequal
  targets preserved, non-participants untouched (disabled /
  grid / bull_flag / zero target / no-group currency),
  other-account bot untouched, second apply a no-op
  (changed_count 0), dry-run writes nothing (verified by
  re-reading stored values), zero ledger rows and an open
  position byte-identical after apply, audit log content.

Gate evidence: integrated-tree targeted suites (rebalance
directory incl. the new file, both rebalancer router suites,
registry) 322 passed, 0 failed; flake8 clean; registry
regenerated + verified.

BUILD STATUS: steps 0, 1a, 1b, 1c, 1d, 1e and 2 are all
merged or in this PR; the external-review (GPT) fixes are in
PR #129 and the pass-test flake fix in PR #135. The one
remaining slice is step 1f (the flag-toggle backend slice —
the rebalancer PUT does not yet accept deal_exchange_enabled,
so no group can be flagged on through the UI yet). Nothing in
the build is deployed; it rides a later release train (which
also owns the step-1d route-ledger regeneration). Running
force-compliance against Louis's account and flagging a first
group on are both owner-directed acts that come after.

## Update 2026-12-20 (deal-exchange: MissingGreenlet flake in the step-1b pass test fixed in this PR)

Test-only fix. `test_deal_exchange_pass.py`'s `_events()` helper
queried `DealExchangeEvent` with no eager loading, then tests
asserted synchronously on `event.legs` — a default-lazy
relationship. It passed only by an identity-map accident (the
query usually returned the instance the pass had just created,
whose legs were still in memory); under xdist load the instance
came back fresh and the lazy load raised MissingGreenlet
(flaked twice: a local combined run and a CI full-suite run;
deterministically reproduced by expunging the session before
re-querying). The helper now uses
`selectinload(DealExchangeEvent.legs)` — the same pattern
production `deal_exchange_db.load_exchange_events` already
uses; the pass code was never defective. No assertion was
weakened. Evidence: 5 consecutive `-n auto` full-file runs
green (16 passed each), rebalance directory 295 passed.

## Update 2026-12-20 (deal-exchange Step 1e in this PR: slot-first tick UI + group audit panel)

Sixth slice of the deal-exchange build (synthesis §9 is the UI
spec; member-c §4 the field shapes). Frontend only — no Python,
no Rust. Still dormant: no group is flagged on, and unflagged
groups render exactly as before (verified by test: the ledger
endpoint is never called for them).

What landed (all in the existing BotBudgetRebalancer surface):
- Slot-first block per bot in flagged groups
  (`DealExchangeBotLines.tsx`): configured % and configured max
  shown read-only; `{open} open / {effective} allowed`; a signed
  chip when net slots != 0 (`+2 deals borrowed` / `-2 deals
  lent`, text + sign, never colour-only). The row headline % and
  the slider tick marker use the server-derived
  `deal_exchange_effective_pct`; the adaptive live tick is
  suppressed for flagged groups (the engines never co-own a
  group, mirroring the backend mutual exclusion from step 1b).
- Effective % WITH its derivation, e.g. `Effective 16.4% =
  10 configured + 6.4 pts gained - 0 pts surrendered - Dust:
  0 pts` — dust is displayed beside the derivation, not added
  into it, because `derive_state` defines effective % = target
  + gained - surrendered (dust enters group conservation, not
  the bot's own %). Every displayed figure is recomputable from
  the displayed inputs.
- Relationship lines derived client-side by replaying the
  group's COMPLETE ledger from the 1d endpoint (borrow legs
  add, give-back legs subtract — the same replay as
  `derive_state`): `borrowed 2 slots from NightOwl` / `lent 2
  slots to Alpha`. Pages load at limit=200 until `total` is
  covered; if history exceeds 1000 events or a page comes back
  short, lines are omitted rather than shown from a partial
  replay. No server change was needed.
- Group audit panel (`DealExchangeAuditPanel.tsx`): newest-first
  events, page size 25 with Load-more (`{fetched} of {total}
  events loaded`), kind, borrower, cycle key, timestamp,
  borrower points, dust after, `Reverses event #N` linkage, and
  per-leg lender / slots / points / dust spent / dust created.
  Caveat: the endpoint has no currency filter and the
  rebalancer GET exposes no group id, so the panel pages the
  account ledger and matches rows to the group by
  `base_currency` client-side; a page can contribute zero rows
  to a quiet group while Load-more remains available.
- Nullability: any null derived figure renders `Deal exchange
  figures not computable` / `Effective % not computable` with a
  `-` headline and no slider marker — never 0, never the
  configured value.
- FLAG TOGGLE FINDING: the Python-pinned PUT does NOT accept
  `deal_exchange_enabled` (`BotRebalancerSaveRequest` has no such
  field; `save_rebalancer` never assigns it), so per the slice's
  scope rule no backend change was made here: flagged groups
  show a read-only `Deal exchange` badge + mode strip, and a
  test pins that Save payloads never contain the flag. The
  toggle is a small backend slice (schema field + assignment +
  UI wiring) — queued below as step 1f. Flagging a group on in
  production remains an owner-directed act regardless.
- NOT done, coordinator concurred: member-c §4.2's suggested
  soft-block label rename (`runs {n}` -> `soft-block runs {n}`)
  — existing tests pin the current strings and the rename was
  outside this slice's scope list; it stays a separate call.

Gate evidence: tsc clean; eslint clean on touched files;
touched-area vitest 48 tests passed on the worker tree and 35
passed on the integrated tree (deal-exchange suite + main
rebalancer suite + fileSizes ratchet — the worker's split kept
BotBudgetRebalancer.tsx at 1196 lines, under the 1200 cap,
rather than raising it). Full frontend suite on the worker
tree: 2784 passed / 2 failed, of which one was the ratchet
(fixed by the split) and one (`PnLChart.softBlock`) reproduced
identically on pristine origin/main — pre-existing, not this
slice.

Remaining in queue item 12: step 1f (flag-toggle backend
slice), step 2 (Q3 force-compliance mechanism, built/tested
only). Nothing in steps 0-1e is deployed yet; the build rides
a later release train, and the route-ledger regeneration from
step 1d is part of that train's work.

## Update 2026-12-19 (ship chain: Rust port of pnl-timeseries `range_stats` — in PR, not merged)

`GET /api/positions/pnl-timeseries` is Rust-served in production.
PR #108 (wave 2, step 6) added a `range_stats` block to the Python
response (`pnl_service.build_range_stats`, scoped by the `range_key`
query param: 7d/14d/30d/3m/6m/1y/all), but the Rust handler never
emitted it — the last unowned divergence blocking the ship chain's
parity gate (all five `test_pnl_timeseries` cases differed by
exactly this one key and nothing else; verified by JSON-walking the
CI diff bodies). This PR ports it in
`backend-rs/src/routes/positions.rs`: `pnl_range_cutoff`,
`empty_range_stats`, and `build_range_stats` mirror the Python
functions over the already-built summary rows (whose profit fields
are the rounded per-position values — the same rows Python
aggregates), and all three response shapes (no accessible accounts,
no positions, main) now carry the block. PnLChart's client-side
fallback (`PnLChart.stats.ts`) can be removed in a follow-up once
the ported binary is live; QUEUE item 6 step 6 records the same.
## Update 2026-12-20 (deal-exchange Step 1d in this PR: rebalancer GET exchange fields in both stacks + ledger GET endpoint)

Fifth slice of the deal-exchange build (design of record:
`docs/planning/deal-exchange-rebalancing/`; member-c §3.2/§4
pinned the field shapes). Still dormant: no group is flagged on.

What landed:
- GET /api/bots/rebalancer gains, per group,
  `deal_exchange_enabled`, and per bot: `configured_max_deals`,
  `effective_max_deals` (configured + net borrowed slots,
  floored at 0), `deal_exchange_net_slots` (signed),
  `deal_exchange_points_gained`,
  `deal_exchange_points_surrendered`,
  `deal_exchange_dust_balance`, and `deal_exchange_effective_pct`
  (shown with its derivation inputs, per synthesis §9). Python
  derives through the ONE `derive_state` (via
  `deal_exchange_db.load_derived_state`); no second derivation.
  No group / no activity is the identity (net 0, effective =
  configured, dust 0). If a group's derivation raises, the GET
  still serves with every derived figure null ("not
  computable", §9) — the DISPLAY path fails soft to null; the
  ADMISSION counting path remains fail-closed per the GPT-fix
  reversal in PR #129. Different surfaces, different fail modes,
  deliberately.
- Rust mirror (`backend-rs/src/routes/bots.rs`):
  `derive_exchange_states` replays the full ledger exactly like
  `derive_state` (borrows add, giveback_reversal subtracts what
  its legs record, unknown kinds ignored). Exactness: the
  numeric(12,6) ledger columns are cast ::text in SQL and parsed
  into rust_decimal::Decimal, so Rust sums are exact decimal
  arithmetic equal to Python's Fraction replay of the same
  stored values; targets go through Python-repr float formatting
  like the counting resolver. No float math in the derivation.
- CI also caught a Rust-mirror gap left by step 1c:
  `calculate_soft_ceiling`'s disabled branch in the Rust port
  still returned the RAW config value after 1c changed Python
  to `int(config max or 1)`. The ship chain fixed the port
  independently in PR #130 (same semantics: falsy -> 1, then
  `py_int`); this PR's duplicate fix was dropped in the merge
  with main in favor of PR #130's version.
- New endpoint GET /api/bots/rebalancer/ledger (paginated,
  newest first, optional group filter): events with their legs,
  account-scoped through the same account-access check as the
  rebalancer GET (inaccessible account -> 404; the group join is
  account-matched so a poison row cannot leak across accounts —
  pinned by tests on both the Python side and the parity suite).
  SERVING DECISION: born DUAL-STACK (Python + Rust together),
  not Python-pinned. It is a pure read with no Python-process
  state and no permission gate beyond the rebalancer GET's own
  account check, so the reason the PUT stays pinned (the missing
  BOTS_WRITE gate in Rust) does not apply, and member-c §3.2(2)
  allows either classification when conscious.
  CAVEAT for the ship chain: the nginx map is generated from
  `parity/route_ledger.json`, which can only be regenerated by
  probing a built Rust server (`pytest parity --write-ledger`) —
  impossible on the build VM (no cargo). Until that regen lands,
  the new route defaults to the Python upstream in production,
  which is safe because both stacks serve the identical shape;
  the regen is also where the known stale-ledger failures get
  resolved. `open_deals` and `exchange_relationships` from
  member-c §4 were deliberately NOT added here — they belong to
  step 1e, which now has this ledger endpoint to source
  relationships from.

Gate evidence: integrated-tree targeted suites (new router
tests 11 incl. the 44/6/10 worked example, give-back identity,
over-cover dust, derivation-failure nulls, ledger pagination /
group filter / cross-account poison row; existing rebalancer
router tests; rebalance services; symbol registry; deployment
pin tests) 475 passed, 0 failed. flake8 clean; registry
regenerated + verified. Rust compile/fmt/clippy and the parity
suite's Rust side ride this PR's CI (no cargo on the build VM);
the new parity file `parity/test_deal_exchange_rebalancer.py`
seeds the worked example plus an admin-account group and a
poison row and asserts both sides.

Next slices (queue item 12): 1e the slot-first tick UI + ledger
audit panel (consumes the ledger endpoint above); step 2 (Q3
force-compliance mechanism) after that. Flagging a first group
on in production remains a separate owner-directed act.

## Update 2026-12-19 (update hold: Rust mirror of the stable-channel cap — QUEUE item 14 landed, pending merge)

The Rust mirror owed by item 14 is built on branch
`fix/update-hold-rust-mirror`, mirroring the Python semantics in
`backend/app/routers/system_router.py` exactly (DECISIONS.md §3/§5):

- `backend-rs/src/version.rs`: `read_release_channel()` runs
  `git show origin/main:deployment/release-channel.json` inside
  `latest_release_tag()`'s existing 30s-TTL computation (no new lock
  domain, no per-request network). Three states — Absent (git-level
  failure, nothing verified earlier → legacy newest-tag), Broken
  (read succeeded, content invalid → offer nothing, latest =
  current, warning logged), Ok (valid pointer → cap). The cap is
  EXACT-match (`cap_latest_tag`): only the pointer's named app tag
  may be offered, and only when the install has fetched it; never a
  greatest-at-or-below fallback. Read-failure policy: the last
  verified Ok/Broken state is retained in-process
  (`channel_sticky`) after a first verified read; before first
  sight, Absent → legacy (documented residual risk).
- `backend-rs/src/routes/system.rs`: the changelog-rebuild fetch
  gains the explicit refspec
  `+refs/heads/main:refs/remotes/origin/main`, and both changelog
  `latest_tag` sites now go through `effective_latest_tag()`, so
  root and changelog agree. The changelog version LIST still shows
  all tags — only the offer is capped.
- Tests: the Python `TestReleaseChannel` case table is ported to
  `version.rs` unit tests (pure cap/classifier functions over
  (tags, channel-state) inputs, plus real temp-git-repo read tests
  for the retention policy), including the held-version-skip
  regression and both retain-on-read-failure tests. Red-first:
  `latest_tag_applies_channel_cap` failed against the uncapped code
  (got v5.0.20, expected v5.0.19).
- Gates on this branch: `cargo fmt` clean on touched files;
  `cargo clippy --all-targets -- -D warnings` clean; lib suite
  462 passed / 0 failed (version module 21/21, incl. all 15 ported
  channel cases). Integration targets: the PG-backed HTTP targets
  that fail as root (initdb refuses root) pass when run as the
  unprivileged parity user; `golden_signal_sell` has 2 failures
  that reproduce identically on pristine origin/main (verified by
  stash + rebuild), i.e. pre-existing and unrelated.
  `trader_runtime_dispatch` / `trader_state_loaders` showed
  PG-cluster-start failures in the batch run and a clean sequential
  rerun was cut off by a VM restart; the full parity suite on the
  release SHA (gate 4) remains the coordinator's check. QUEUE item
  14 is landed-pending-merge; QUEUE.md itself is updated by the
  coordinator at merge. No CHANGELOG entry (maintainer cuts it at
  release).
## Update 2026-12-19 (wave-1 Rust parity mirrors: bot-stats budget markers + aggregate partial/errors)

The Dec 19 code-quality wave-1 Python changes (commit `3769cf224`,
PR #101: fail-open reporting surfaces mark unknown instead of
healthy) changed responses on two Rust-served routes without Rust
mirrors; the reports-port PR's full-parity CI caught them as the
only 9 failures in an otherwise green run (9 failed / 3159 passed).
Both mirrors are now landed in `backend-rs`:

- **Bot stats** (`GET /api/bots/{id}/stats`,
  `backend-rs/src/routes/bots.rs`): the response now always carries
  `budget_data_available`. When no budget can be computed (no
  exchange client for the bot's account — live/no-account bots, or a
  failed paper aggregate), the budget fields are UNKNOWN, mirroring
  Python's endpoint fallback: `budget_utilization_percentage: null`,
  `insufficient_funds: null`, `budget_data_available: false`. Only a
  resolved paper aggregate reaches the shared
  `calculate_budget_utilization`, whose own unavailable result keeps
  the concrete `0.0`/`false` values with
  `budget_data_available: false`, and whose success result reports
  `budget_data_available: true`. (The one pre-existing
  `budget_data_available` mention in bots.rs was in the list/detail
  `bot_response` path, which is why the stats route never emitted it.)
- **Aggregate value** (`GET /api/account/aggregate-value`,
  `backend-rs/src/routes/accounts.rs`): the no-client payload
  (`empty_aggregate_response`) now carries `partial: true` and
  `errors: {"client": "no exchange client available"}`, and
  `build_aggregate_response` mirrors Python's `_safe_call` markers:
  every failed sub-call (quote discovery, per-quote market budgets,
  BTC/USD aggregates, BTC/ETH prices) keeps its `0.0` fallback value
  but is named in `errors` (`quote_discovery`,
  `market_values.<QUOTE>`, `aggregate_btc_value`,
  `aggregate_usd_value`, `btc_usd_price`, `eth_usd_price`) with
  `partial: true`; a clean run returns `partial: false`,
  `errors: {}`.

Verified locally: the two affected parity files
(`parity/test_bots_detail.py`, `parity/test_exchange_reads.py`) went
from exactly those 9 failures (250 passed) to fully green; cargo
fmt/clippy/test gates pass on the final SHA (see the commit/PR for
the run record). No Python files changed. These mirrors were the
last known blockers between the reports port and a green gate-4
full-parity run; gate 4 itself is re-run separately by the
coordinator on the integrated SHA.
## Update 2026-12-19 (ship chain: Rust mirror of the step-1c soft-ceiling disabled-path coercion — main's golden_signal_buy fixed)

PR #128 (deal-exchange step 1c) changed the Python disabled branch
of `calculate_soft_ceiling` (`signal_processor/_shared.py`) from
returning the raw `max_concurrent_deals` config value to
`int(config.get("max_concurrent_deals", 1) or 1)`, and regenerated
`parity/golden/signal_buy.json` from the new Python. The Rust port
(`backend-rs/src/engine/signal/soft_ceiling.rs`) still mirrored the
old raw return, so `cargo test --test golden_signal_buy` failed on
main itself (4 mismatches: disabled_str / disabled_null /
disabled_float / disabled_bool) — proven byte-identical on pristine
origin/main before this change; it surfaced in the ship chain when
PR #122's CI selected the Rust golden tests.

This PR updates the Rust disabled branch to the new Python
semantics: a falsy raw value (missing, null, 0, "") takes the `1`
fallback first, the rest is `py_int`-coerced (string "5" → 5,
2.5 → 2, true → 1). Step 1c's counting resolver stays at the
Python boundary (the golden harness models the no-DB path, which
returns this configured value unchanged). Gates on the fix SHA:
golden_signal_buy 17/17 locally (was 16/17 on main), cargo fmt
clean, clippy `-D warnings` clean.
## Update 2026-12-20 (deal-exchange: external-review (GPT) fixes for steps 1b + 1c in this PR)

Two findings from an external read-only review of PRs #125/#128,
both fixed here TDD red-first (red logs in the coordinator's gate
logs). The group flag stays off; nothing here changes behavior
for any bot outside a flagged group.

Finding 1 (step 1b, `deal_exchange_pass.py`):
- (a) The append path returned `already_done` for EVERY
  IntegrityError, so an unrelated failure (e.g. an FK failure
  during a concurrent bot deletion) was falsely logged as a
  recorded cycle. A new `_is_cycle_key_conflict` helper now
  identifies ONLY the `uq_deal_exchange_events_cycle_key` unique
  conflict (PostgreSQL: constraint name via driver diag/attrs or
  message; SQLite: "UNIQUE constraint failed" naming the
  cycle_key column). Only that conflict maps to `already_done`;
  every other IntegrityError is rolled back and RE-RAISED.
  Tests pin both paths, including a genuine raced SQLite conflict.
- (b) The pass replayed each plan's exact Fractions while the
  writer stored per-field Numeric(12,6)-rounded values, so the
  pass's derived state could disagree with a derivation over the
  persisted rows. The replay now rebuilds each event from the
  STORED row via the existing `_to_ledger_event` converter in
  `deal_exchange_db.py` — stored values are the single source.
  A replay-equality test with a non-terminating slice (10/3)
  failed before (40/3 vs 13333333/1000000) and passes now.

Finding 2 (step 1c, `_shared.calculate_soft_ceiling` +
`deal_exchange_resolver.py`):
- A fully lent lender (configured 1, 0 open, 1 lent) has counting
  max 0, but `soft_ceiling_max` clamped it back to 1, so the bot
  could still admit a deal. The counting pipeline now preserves
  zero: the counting call site bypasses the >=1 clamp when the
  counting user max is 0, the no-budget early return honors a
  zero counting max, and the value is re-asserted after the
  dynamic-cap and hysteresis steps. `soft_ceiling_max` itself is
  unchanged (its floor of 1 is correct for sizing), and
  `ctx.sizing_max_deals` for the fully lent bot stays exactly the
  pre-exchange value in every variant. Admission test: the
  preflight blocks the fully lent bot at (0/0).
- RESOLVER REVERSAL: step 1c's HANDOFF recorded the resolver as
  fail-soft to configured values on a ledger-read error. That
  fallback can resurrect a lender's lent slots, so it is REVERSED
  here (coordinator decision on the reviewer's question): for a
  bot in a deal_exchange_enabled group, a ledger load/derivation
  failure now returns counting max 0 with an ERROR log
  (fail-closed — new admissions pause; open deals and sizing are
  untouched). Implementation: the resolver split into `_load_state`
  (raises `_LedgerReadFailed` only after flagged-group membership
  is established; non-participant outcomes still return None) —
  `effective_counting_max` fails closed, while
  `load_bot_derived_state` keeps its soft None for the overweight
  gates, which are not admission counting. Tests pin fail-closed
  for lender and borrower, and that flag-off bots are unaffected.

Gate evidence: combined targeted suites (rebalance +
trading_engine + the two monitor deal-exchange files) 1,109
passed, 0 failed, on the integrated tree; per-worker red->green
logs preserved in the deploy workspace gate-logs. flake8 clean;
symbol registry regenerated and verified (both workers' new
symbols); function cap respected (run_deal_exchange_pass 218).
Remaining build: step 1d (Rust mirror + ledger GET endpoint,
in flight), 1e (UI), step 2 (Q3 force-compliance mechanism).


## Update 2026-12-19 (deal-exchange Step 1c in this PR: effective-max counting resolver at every cap site + overweight-gate remedy)

Fourth slice of the deal-exchange rebalancing build (design of
record: `docs/planning/deal-exchange-rebalancing/` — DECISIONS.md
governs; consumer-trace items B1/B2 and traps T1/T2 are this
slice's spec). Still dormant in production: no group is flagged
on, and for every bot without open loans the resolver returns
exactly the configured max, so behavior is unchanged until the
exchange is switched on for a group.

What landed:
- The resolver (`backend/app/services/rebalance/deal_exchange_resolver.py`):
  `effective_counting_max(db, bot, configured_max)` = configured
  max + net borrowed slots from `derive_state` (the ONE
  derivation, fed by the scoped ledger read) for exchange
  participants in flagged groups; configured unchanged otherwise
  (flag off, no group, non-participant, grid/bull-flag). A
  lender's net is negative, so its counting max drops by the
  slots it surrendered. The group row is read through the
  existing 60s TTL rebalancer-gates cache (flag-off bots pay no
  ledger read); flagged groups get a fresh ledger load per cap
  check deliberately — a counting read must see the latest
  give-back. The resolver fails soft to configured values with a
  warning log if its read errors (a counting read must never
  break a trading cycle; the writing pass stays fail-closed).
- Counting sites wired (consumer-trace B1 / adversarial-on-c
  Attack 2): the soft-ceiling funnel in `signal_processor/_shared.py`
  now returns the counting max while the sizing twin is computed
  in the same pass and carried on `TradeContext.sizing_max_deals`
  (the ceiling-off early return, the dynamic-cap clamp — counting
  applies the stored read-side cap so the sizing recompute runs
  once — and the rebalancer-gated hysteresis anchor all use the
  counting value); `buy_decision.py` admission consumes the
  counting return while the persisted `bot.soft_ceiling_effective_max`
  now stores the SIZING value; the `signal_processor` preflight
  passes counting to the buy decision while its budget divisor
  and the persisted column use sizing; `batch_analyzer.py`
  resolves counting for capacity and a separate sizing field for
  `min_per_position` and the SPLIT divisor; `bot_runner.py`,
  `shadow_evaluator.py`, and `bull_flag_processor.py` (count
  gate + opportunities slicing; bull-flag bots are
  non-participants so they resolve to configured) use the
  resolver; `bot_stats_service.calculate_budget_utilization`
  takes an optional counting max that gates only WHETHER the
  insufficient-funds verdict is evaluated (divisor stays
  configured); `speculative_bucket_service` sums counting maxes
  for its slot count. Two checklist entries needed no change,
  with evidence: the monitor preflight's other max read feeds a
  wall-clock task timeout, not a deal-count cap; and the adaptive
  pass's own soft-ceiling clamp only ever serves
  non-participants (mutual exclusion), for whom counting ==
  configured.
- Sizing never reads the resolver (trap T1) and the SPLIT-mode
  per-position divisor is bit-identical with and without a
  borrowed slot (trap T2, guarded by test): divisors read the
  sizing twin / persisted sizing column only.
- Overweight-gate remedy (B2) at both sites, sharing one basis
  in `rebalancer_gates.py`: allowance = configured % + net
  borrowed slots × configured slice (`bot_overweight_allowance_pct`);
  the measured actual % is untouched (raise the limit, never
  corrupt the measurement). Exemption
  (`borrowed_slot_exempt_actual_pct`): when a bot holds borrowed
  slots and open count exceeds configured max, the actual % is
  recomputed over only the oldest configured-max positions —
  the excess newest positions are the borrowed-slot ones and
  are exempt. The bull-flag gate site now uses the same shared
  configured basis (it previously compared on target-only,
  the divergence the tracer flagged); bull-flag bots are
  non-participants (net always 0), so there the remedy is the
  basis unification.

Adjudicated readings (coordinator-confirmed): (1) bot_stats —
counting gates the verdict only, divisor configured (the
narrowest reading satisfying both the trace's "Stays" and
Attack 2's listing). (2) Speculative bucket — its per-slot
budget figure is advisory (a rebalance-floor warning threshold
and a status field), not order sizing, so the counting wiring
stands as the site list directed. (3) Exemption identity —
no schema field marks borrowed-slot positions; "newest beyond
configured max" is the operationalization (post-1c those
positions could only have been admitted via borrowed slots);
a recorded marker is a future schema question if ever needed.
(4) Hysteresis anchor fallback — when no in-memory anchor
exists it falls back to the persisted column, which now holds
the sizing value while the anchor holds counting; that rare
fallback is conservative (never exceeds the sizing basis) and
self-corrects on the next committed anchor.

Gate evidence: 31 new tests (resolver 11, funnel counting 6,
counting sites 8, gates 6); rebalance directory 288 passed;
touched files' existing suites 1,352 passed / 13 skipped /
3 xfailed, zero failures; coordinator re-ran the guard set
(file sizes, import graph, rebalance, new counting/gate tests:
315 passed). flake8 clean; function cap respected; registry
current; no new deferred-import cycles.

Fixup (Dec 20): the signal_buy golden fixture was regenerated
after the funnel change; the generator's duck-typed context now
mirrors `TradeContext.sizing_max_deals`, and its dynamic-ceiling
stub now persists the cap like the real `apply_dynamic_ceiling`
(the counting path applies the stored cap read-side, so the
recompute runs once), so the fixture diff is only the four
ceiling-off int normalizations. The remaining CI parity failures
on this PR are the pre-existing main-borne divergences
classified on PR #123 (PR #101 fail-open fields, Python-only
range_stats, the F1-F7 reports divergence, the stale route
ledger, latest_version) plus the strategy-decisions fixture
independently recorded stale on main; none are in this slice's
diff (the first CI run's golden fast-fail had masked them).

Next slices (queue item 12): 1d Rust mirror + parity (the GET
rebalancer response gains the exchange fields in both stacks
together, plus a consciously classified ledger GET endpoint);
1e the slot-first tick UI + ledger audit panel. Step 2 (Q3
force-compliance mechanism) after Step 1. Flagging a first
group on in production is a separate owner-directed act.

## Update 2026-12-19 (Rust port: indicators_valid guard + protective-exit evaluation)

The Rust signal engine now mirrors post-#121 Python semantics for the
M2 indicators_valid fail-fast guard (branch `fix/rust-indicators-valid-port`,
base `b9f594d3d`):

- `backend-rs/src/engine/signal/market_context.rs`: a timeframe that
  calculates cleanly is marked `{tf}_indicators_valid = true`; a
  calculation fault marks it `false` and fabricates NO BB/price values
  for that timeframe (keys assigned before the fault stay, mirroring
  Python's sequential try block). Too-few-candles timeframes still get
  neutral defaults and no validity marker.
- `backend-rs/src/engine/strategy/exits.rs`: `should_sell`'s
  direction-aware profit + trailing-extreme tracking extracted to
  `profit_and_track` (shared), and `should_sell_protective` added —
  speculative max-hold, pattern TSL/TTP and percentage trailing/fixed
  stops only, with `take_profit_signal` forced off.
- `backend-rs/src/engine/signal/sell_decision.rs`: `invalid_timeframes`
  (keys ending `_indicators_valid` with value exactly `false`, sorted),
  `resolve_sell_decision_with_market_context` (force sells exempt; on an
  invalid cycle the full evaluation is skipped — a protective result is
  honored, otherwise Python's exact skip reason; a strategy with no
  protective evaluation gets the plain M2 skip), and
  `decide_sell_with_market_context`, which on an invalid cycle does not
  run the full `should_sell` at all, only `should_sell_protective`.
  The existing `resolve_sell_decision` / `decide_sell` are the
  empty-context cases, unchanged for their current callers.
- `backend-rs/tests/golden_signal_sell.rs`: new
  `invalid_indicators_protective_exits_like_python` test mirroring the
  Python PR #121 regression cases (crossed fixed stop, crossed trailing
  stop, crossed pattern TSL, speculative max-hold all sell on invalid
  indicators; an indicator-only minimum-mode TP exit stays skipped on
  invalid and fires on valid; plain skip reason; force-sell exemption).

Gates: red first on the pristine base — `cargo test --test
golden_signal_sell` failed exactly `build_market_context_matches_python`
(12 mismatches) and `prepare_market_context_matches_python` (4
mismatches). After the port: the whole `golden_signal_sell` target is
green (19 passed), `cargo fmt --check` clean, `cargo clippy
--all-targets -- -D warnings` clean. Full `cargo test --no-fail-fast`:
883 passed, 73 failed — every failure is a PostgreSQL throwaway-cluster
start failure (`initdb` cannot start in this sandbox), proven
pre-existing by re-running a failing target on the pristine base
(identical failure); `golden_strategy_decisions` passes on both the
pristine base and this tree (16 passed), so the separately known-stale
`strategy_decisions.json` fixture is untouched. The parity suite was
not run (coordinator runs it on the release SHA).

This unblocks PR #119's Rust leg and the ship chain's cargo-test gate
(PR #122's merge gate was blocked on the same golden failure).
## Update 2026-12-19 (deal-exchange Step 1b in this PR: the exchange pass runs on the group tick — still dormant, no group flagged on)

Third slice of the deal-exchange rebalancing build (design of
record: `docs/planning/deal-exchange-rebalancing/`, DECISIONS.md
governs). The pass is wired and live in the trader's tick, but no
group has `deal_exchange_enabled` set, so production behavior is
unchanged until a group is deliberately flagged on.

What landed:
- `backend/app/services/rebalance/deal_exchange_pass.py` —
  `run_deal_exchange_pass(db, exchange, account_id, base_currency,
  cycle_id=None)` returning a status dict (completed / skipped /
  already_done). Per cycle, for one exchange-enabled group:
  participants are the group's rebalancer-enabled, active bots
  with target > 0 and configured max >= 1 (grid and bull-flag bots
  stay out), open counts from the same `get_active_positions` the
  adaptive pass uses, and the group row read by a direct
  account+currency-scoped query (never the rebalancer-gates TTL
  cache — the flag decides whether ledger rows get written, so it
  must never act on a stale cached row).
- Fail-closed eligibility (design prerequisite): the exchange
  market aggregate must be known and positive AND every
  participant's `Bot.get_reserved_balance` must be present AND the
  summed reserved total must be > 0 — otherwise nothing is
  written, the skip is logged with its reason, and the pass
  returns `skipped`.
- Order inside a cycle: give-backs first (one per borrower per
  cycle, newest open borrow, via the engine's `plan_giveback`),
  then borrows via `plan_borrow` with derived state recomputed
  after every appended event, hard-bounded by total configured
  group slots. Every event carries a payload snapshot of the
  cycle inputs (open counts, per-bot reserved, reserved
  aggregate, ledger length as the derived-state version, derived
  state). `events.dust_after` stays NULL — per-lender dust lives
  in legs + derivation (commented in the pass).
- Idempotency: cycle_key is `<cycle_id>:<seq>:<kind>:<borrower>`,
  with the driver passing `cycle_id = "tick-<unix_time // 300>"`
  (the adaptive throttle window). A pre-check for existing keys
  with the cycle prefix plus an IntegrityError catch on flush
  both map a re-run to `already_done` — never a duplicate, never
  a tick crash.
- Driver wiring (`adaptive_budgets.py`): the due-pass scan now
  selects enabled groups with `adaptive_enabled OR
  deal_exchange_enabled`; an exchange-enabled group runs the
  exchange pass INSTEAD of the adaptive pass (mutual exclusion),
  and `run_adaptive_budget_pass` returns 0 immediately for
  exchange groups so the per-bot path can't apply adaptive
  treatment either. Disabled groups run neither pass — open
  loans freeze while a group is disabled (commented in both
  files).
- `derive_state` now ignores unknown event kinds instead of
  raising (forward-compatibility for future ledger kinds).

Adjudicated reading (coordinator-confirmed, pinned by the pass
tests): borrow CANDIDACY at pass level requires open_deals >=
configured max, in addition to the engine's own effective-cap
rule. Without it, a lender that just lent down to its open count
(effective allowance == open) instantly re-borrows from another
lender in the same pass — circular slot shuffling that nets the
group nothing and contradicts the design's worked example (one
borrow event). Louis's model is that a bot borrows when it is
maxed out; a bot below its configured max has its own slots and
does not borrow. The pure engine is unchanged; the gate is a
pass-level candidacy filter. If the committee record is ever
read the other way, this one filter is the line to revisit.

Gate evidence: 11 new pass tests (borrow execution matching the
engine plan exactly, give-back reversal, repeat borrows until
cover exhausted, cycle idempotency, both fail-closed branches,
mutual exclusion, two-account scoping, disabled-group freeze,
unknown-kind derivation); full rebalance directory 277 passed,
zero warnings; flake8 clean; symbol registry current. The
selector backend leg and the parity leg are the coordinator's
integration gates (the parity leg cannot run on the build VM —
no cargo toolchain there); this PR changes no route or response
shape.

Next slices (queue item 12): 1c the effective-max counting
resolver at every cap site on the adversarial-on-c Attack 2 list
+ the overweight-gate remedy at both gate sites; 1d Rust mirror
+ parity (GET rebalancer fields land in both stacks together);
1e the slot-first tick UI + ledger audit panel. Step 2 (Q3
force-compliance mechanism) after Step 1. Flagging a first group
on in production is a separate owner-directed act, not part of
the build.

## Update 2026-12-19 (deal-exchange Step 1a in this PR: ledger migration 121 + models + pure exchange engine + derivation — dormant, flag off)

Second slice of the deal-exchange rebalancing build (design of
record: `docs/planning/deal-exchange-rebalancing/`, DECISIONS.md
governs). Nothing is wired to any tick, route, or UI in this PR;
the group flag `deal_exchange_enabled` lands DEFAULT FALSE and
nothing reads the ledger yet.

What landed:
- Migration 121 (`backend/migrations/121_deal_exchange_ledger.py`):
  append-only `trading.deal_exchange_events` (one row per borrow
  EVENT, account-scoped, unique (account_id, group_id, cycle_key))
  + `trading.deal_exchange_legs` (one row per lender leg; dust moves
  inside legs, never as its own event kind), plus
  `bot_rebalancer_groups.deal_exchange_enabled`. Number 120 stays
  reserved for the unmerged trade-hold branch so the two merge in
  either order. Idempotent; FK ondelete per repo policy (account
  CASCADE, group/borrower/lender/reverses RESTRICT, leg→event
  CASCADE — bot deletion is blocked while loans reference it).
- Models `DealExchangeEvent` / `DealExchangeLeg`
  (`backend/app/models/trading_activity.py`) + the flag on
  `BotRebalancerGroup`; `parity/schema.sql` updated to match (the
  parity-schema-columns test caught the omission in gate review —
  fixed in this PR); symbol registry regenerated.
- Pure engine `backend/app/services/rebalance/deal_exchange.py`
  (no DB, no I/O, exact Fraction arithmetic): `Participant`,
  `slice_points` (configured % / configured max), `plan_borrow`
  (one slot; borrower eligible only at its effective cap — demand
  assumed per ruling Q4; BEST-FIT lender selection per Q1: least
  waste single lender, else least-waste combination; a leg's cover
  contribution spends the lender's dust first), `plan_giveback`
  (one slot per call; trigger open < configured max while holding
  borrowed slots; LIFO across events, largest-points leg first;
  dust unwinds by BALANCE arithmetic from the current balance, any
  shortfall reducing restored points), and `derive_state` — the ONE
  derivation of net borrowed slots, points gained/surrendered, dust
  balance, and effective % (configured + gained − surrendered) per
  bot. `deal_exchange_db.py` is the thin account+group-scoped read
  that feeds it.

Adjudicated reading (coordinator-confirmed, pinned by tests): the
derivation REPLAYS the full append-only ledger (borrows positive,
reversal entries negative, legs recording what was actually
restored) rather than filtering to unreversed rows — a pure
open-rows filter provably breaks the design's own give-back dust
rule when a lender's dust is spent by a later event before an
earlier event reverses (it would drive dust negative and lose the
shortfall-reduced restoration). With zero shortfall the two are
arithmetically identical. "Open" is the derivation's OUTPUT, not a
row filter; the DB read still loads strictly account+group scoped.

Gate evidence: 32 new tests (engine + DB read) incl. the design's
worked example (A borrows → B lends 2 slots best-fit, effective
44/6/10) and a 400-step randomized conservation property test —
sum(effective %) + sum(dust) == sum(configured %) exactly, after
every step. Full rebalance directory 266 passed. Critical-path
selector backend leg: 9717 passed, 4 failed — two proven
pre-existing environmental failures (public-market-data pool
shutdown; public-request caller counts — both reproduce on pristine
main), one pre-existing defect from PR #106 (its
test_gen_bot_strategy_data.py is not declared in test_paths.toml;
flagged for that stream, untouched here), and the parity-schema
omission above, fixed in this PR (schema test + 59 collateral tests
green after the fix). The selector's parity leg cannot complete on
the build VM: every Rust-dependent test errors at setup with
FileNotFoundError 'cargo' (no Rust toolchain on the VM; 104
non-Rust tests passed). This PR changes no route and no response
shape — the rebalancer GET builds its response from an explicit
field list, so the new flag column does not leak; field surfacing
is Step 1d, in both stacks together. The migration's Postgres
branch follows migration 076's proven pattern and was smoke-tested
on SQLite (applies, idempotent); it has not yet run against
Postgres — the ship chain's supervised migration sequence is where
that happens, before any deploy.

Next slices (queue item 12): 1b the exchange pass on the existing
group tick (borrow/give-back execution against the ledger,
eligibility from scoped inputs only, fail closed on a
missing/non-positive reserved aggregate, minimal lifecycle
settlement — bot deletion blocked by FK RESTRICT; group
disable/delete and config-edit settlement still to design into the
pass; settle the event-level `dust_after` column's use there, and
make derive_state ignore unknown future event kinds); 1c the
effective-max counting resolver at every cap site + overweight-gate
remedy; 1d Rust mirror + parity; 1e slot-first tick UI + audit
panel. Step 2 (Q3 force-compliance mechanism) after Step 1.

## Update 2026-12-19 (protective-exit regression fix: M2 guard narrowed, Python)

An external read-only review of PR #111 (finding M2) caught an
overshoot in the fail-fast guard, confirmed by re-reading the code:
`_resolve_sell_decision` skipped `strategy.should_sell()` entirely
when ANY timeframe's indicators were invalid — but `should_sell()`
is also where the price-based protective exits live
(`_check_pattern_exit` TSL/TTP and `_check_percentage_exit`'s
trailing/fixed stops, `indicator_based.py`). Those checks read only
price + position fields, so a persistent indicator fault (bad
config, a timeframe that chronically throws) silently disabled
stop-losses for as long as the fault lasted. No independent live
path covers standard indicator-bot spot positions.

Fix (this PR): on an invalid-indicator cycle the resolver now runs
the strategy's protective-only evaluation when its class provides
one — `IndicatorBasedStrategy.should_sell_protective` runs the
speculative max-hold (time-based), the pattern exit and the
percentage exit (with `take_profit_signal` forced off, so
condition-based minimum-mode TP stays skipped) and honors a
breached stop. Strategies without that method keep the plain M2
skip; force (webhook/external) sells remain exempt as before.
M2's intent is preserved: no fabricated indicator values, and
indicator-driven exits still fail fast on invalid data.
`should_sell`'s direction-aware profit + trailing-extreme tracking
was extracted to `_profit_and_track`, shared by both evaluations.

Tests (red first): four regressions in
`backend/tests/trading_engine/test_signal_processor.py`
(`TestResolveSellDecisionProtectiveExitsOnInvalidIndicators`) —
invalid timeframe + crossed fixed stop, crossed trailing stop,
crossed pattern TSL, and a reached speculative max-hold all sell
again — plus controls: an indicator-only exit (minimum-mode TP
conditions) stays skipped on invalid indicators and fires on valid
ones, and the valid-cycle fixed-stop path is unchanged. No deploy:
the fix merges to main and rides the ship chain's train.

**Rust parity note (ship chain owns, do NOT fix here):**
`backend-rs/src/engine/signal/sell_decision.rs` has no
`indicators_valid` guard at all — the M2 change is Python-only, so
Rust still runs the full sell evaluation on a faulted cycle (the
opposite divergence). Port the guard AND this protective-only
evaluation together when the Rust side is next touched, so the two
stacks land on the same semantics.

## Update 2026-12-19 (records audit: deal-exchange build commissioned + step 0 merged; PR #90 merged; protective-exit fix in flight; migration-120 SUM blocker)

A records audit (Dec 19, 2026, ~16:00 PST) checked this file and
`docs/planning/QUEUE.md` against the GitHub PR record (#90–#119).
The corrections below supersede the named older sections, which
are kept as history; the queue carries the same corrections
in place.

- **Deal-exchange rebalancing: the build IS commissioned.** Louis
  gave his blanket go on Dec 19, 2026. Step 0 (stop the adaptive
  pass's writes into `Bot.budget_percentage`) merged as PR #104;
  steps 1–2 (the exchange, then the Q3 force-compliance mechanics)
  are building under a coordinator; no deploy yet. This supersedes
  "no build authorized" / "build awaits his start signal" in the
  two deal-exchange sections below and in queue item 12 (now
  corrected). The Q3 equal-share reset was attempted standalone
  and stopped with no writes (the live adaptive pass would have
  overwritten it); Louis directed it to land as part of the build
  after step 0.
- **PR #90 ($0-pricing fallback) is MERGED** (Dec 19, 2026), not
  open — the "Open PRs" list in the planning-corpus section below
  is stale on this point. Its deploy rides the frozen Python
  train (queue item 3).
- **The code-quality fix order was APPROVED** (Louis's Dec 19
  blanket go) — supersedes "awaits Louis's approval" in the
  planning-corpus section below. Wave 1 merged as PRs #100–#103;
  wave 2 merged PRs #105, #106, #108–#113, #115–#117; PR #119
  (Python L2 news split) is open. The full local backend/frontend
  suites are still owed when the shared build box is idle (queue
  item 6).
- **Bench correction:** the rust-0.9.91 bench is DONE
  (`docs/rust_perf/rust-0.9.91.json`, PR #96) — the
  planning-corpus section below says both benches are owed. Only
  the NEXT Rust release's bench is owed (queue item 5).
- **Protective-exit fix IN FLIGHT:** PR #111's fail-fast guard
  also skips the price-based protective exits (fixed/trailing
  stops) inside `should_sell()` when any timeframe's indicators
  are invalid — a crossed stop can go unhonored while a fault
  persists (external review finding, verified Dec 19). A fix is
  building as its own PR (none opened yet as of this audit): the
  price-based stops are evaluated even when indicators are
  invalid; indicator-driven exits still skip the cycle. It merges
  to main under the full gates and rides the ship train.
- **Ship chain state:** PR #107 (Rust reports.rs F1–F7 port +
  route-ledger regen) is OPEN and in flight. Two further blockers
  ride with it: the PR #101 Rust mirrors (`partial`/`errors` in
  the accounts route, `budget_data_available` bot-stats fields)
  are owed, and a migration-120 blocker — the Rust reports/system
  routes SUM all same-day balance vintages where Python reads the
  latest capture; that fix must land BEFORE migration 120 runs
  (queue items 1–2). Python deploy, Rust activation, and the
  next-release bench are still ahead.
- **Production is unchanged by any of the above:** frontend
  v5.0.20 live; Python web/trader v5.0.19; Rust rust-0.9.91 live,
  rust-0.9.92 built/staged but NOT activated (queue item 2).

## Update 2026-12-19 (update hold: external-review verification — points 1 and 3 confirmed landed in PR #114; Rust mirror tracked as queue item 14)

The three late adversarial points from the external (GPT) review of
the update-hold build were verified against origin/main
`efdc063c1`. Point 1 (cap fallback: a pointer promoting v5.0.21
past HELD v5.0.20 must never let an install be offered v5.0.20):
FIXED in PR #114 — `effective_latest_tag` offers only the exact
promoted tag (`backend/app/routers/system_router.py`), with the
regression test
`test_channel_skipping_a_held_version_never_offers_it`; the flawed
at-or-below expectation GPT cited at `ac6044a2a`
(`test_system_router.py:1063-1067` on that build) does not stand
on main, and the channel/tag test classes are green (18 passed).
Point 2 (the same gap on the other surfaces): the installer is
FIXED in PR #114 — exact-match cap plus prerelease/draft exclusion
in `installer/engine.py`,
`test_update_check_pointer_skipping_held_release_offers_nothing`,
49 installer tests green. The Rust mirror is NOT on main:
`docs/planning/update-hold/DECISIONS.md` §5 recorded it as built,
which was wrong; this PR corrects that entry, and the requirement
is now tracked as queue item 14 with the full semantics the
mirror must inherit. Point 3 (read-failure policy): DECIDED and
recorded in DECISIONS.md §3 — after a first verified channel
read, a later git-level failure retains the verified state
instead of reverting to newest-tag behavior — and implemented in
Python with both retain-on-read-failure tests green. Process
note: PR #117's docs commit dropped PR #114's HANDOFF section
and queue item 13; both are restored by this PR (item 13 with the
"both backends" wording corrected). Docs-only change; no code,
no deploy, no release-state change.

## Update 2026-12-19 (update hold: stable-channel pointer — Python/installer/zgctl landed, Rust mirror follows)

A tagged-but-uncleared release is no longer the update offer.
`deployment/release-channel.json` on main names the newest PROMOTED
release (`{"app": "v5.0.19", "installer": "installer-v5.0.18",
"updated_at": "2026-12-19"}`); v5.0.20 is deliberately NOT promoted
(its Rust half failed the parity gate). Landed here: the Python
check offers ONLY the pointer's exact promoted tag, and only when
fetched (`read_release_channel` / `effective_latest_tag` in
`backend/app/routers/system_router.py`; three-state read — absent →
legacy newest tag, broken pointer → offer nothing, and after a first
verified read a later git-level failure retains the verified state),
the desktop
installer excludes prerelease/draft releases and caps at the
pointer's installer version, and zgctl's stale guard is asymmetric
(refuses only tags BELOW the channel; deploying an unpromoted
candidate for verification warns but proceeds). The Rust mirror
(`backend-rs/src/version.rs` cap + changelog sites) lands in the
immediately following PR. Full record:
`docs/planning/update-hold/DECISIONS.md`; queue item 13. No
production deploy — the mechanism rides the next release train, and
promoting that train (one commit advancing the pointer) is what
closes the v5.0.20 window fleet-wide. Interim: a prerelease Release
object (id 489493880) on the v5.0.20 tag carries a DO NOT INSTALL
notice — delete or retitle it when v5.0.20 is promoted or superseded.

(Restored verbatim by the verification PR above after PR #117's
docs commit dropped this section; the "immediately following PR"
for the Rust mirror did not land — it is queue item 14 now.)

## Update 2026-12-19 (CI note: Rust golden failures on the L2 PR are the M2 mirror gap)

**CI note on this PR:** the Rust golden tests
`build_market_context_matches_python` /
`prepare_market_context_matches_python` fail — a pre-existing
divergence from PR #111 (Python M2), whose
`{timeframe}_indicators_valid` markers the Rust mirror does not
yet emit. This PR is the first since #111 whose selector set
runs the Rust leg (it regenerates news_static.rs). The L2 diff
itself is news-data only; its backend selector set passed in
full (4,516 tests). Unblocking needs the Rust stream to port
the markers + sell-gate skip (QUEUE item 6 follow-up, next to
the range_stats port).

**Resolution (Dec 19, ship chain):** the port landed as PR #126
(indicators_valid guard + protective-exit evaluation in the Rust
signal engine; `golden_signal_sell` green on main). This PR was
then rebased onto current main by the ship chain, preserving
QUEUE items 13/14 and both update-hold HANDOFF sections
alongside the L2 sections below (the pre-rebase branch had
dropped them, the PR #117 clobber pattern); a base-to-head
heading check confirmed no HANDOFF/QUEUE heading disappeared.

## Update 2026-12-19 (code-quality wave 2: Python L2 — news_sources split; wave 2 complete)

The 1,329-line `news_data/news_sources.py` is split by source
family: `news_categories.py` (NEWS_CATEGORIES), `news_sources.py`
(NEWS_SOURCES only, 902 lines), `video_sources.py`
(VIDEO_SOURCES). Data verified identical (12 / 110 / 43, key
order preserved); consumers import from the owning modules, no
re-export shims; the file-size exemption for the old module is
retired. The generated `backend-rs/src/routes/news_static.rs`
was regenerated via `scripts/gen_news_static.py` — header
comment only, data blob byte-identical. With this, every
step-6/step-7 wave-2 finding is merged or explicitly deferred
in QUEUE item 6 (rebalancer_gates M1 site, M4 function splits,
Rust-owned R-7/R-9–R-12 + range_stats port, FE L3 watch list).

## Update 2026-12-19 (code-quality wave 2: FE L1 — USD display routes through formatUsd)

Plain 2-decimal USD rendering now goes through the shared
`formatUsd` (`utils/numberFormat.ts`) instead of ad-hoc
`$x.toFixed(2)` strings — grouped thousands and `-$` negatives
everywhere it applies (Dashboard, BotListItem, PerpsBacktest,
OverallStatsPanel, AddFundsModal, GoalTrendChart tooltip,
softBlock, AICostDashboard's ≥$1 tier, useValidation messages,
projectedRate's default). Deliberately kept as separate format
domains: compact axis scales, trillion/billion displays,
0-decimal goal targets, sub-cent AI-cost tiers, and the
BTC/quote formatters in positionUtils.

## Update 2026-12-19 (code-quality wave 2: FE M7 + M8 — zero-ceiling guards, tap targets)

`BotBudgetRebalancer` divided by `group.max_total_pct`
unguarded; a zero-ceiling group now renders its total bar and
live marker at 0 via a `pctOfMax` helper instead of
Infinity/NaN (finding M7, with a component test). Phone-width
icon actions in Reports (mobile cards + pagination), PropGuard
refresh, and the USDebtCard history button now have ≥40px hit
areas and `aria-label`s (finding M8).

## Update 2026-12-19 (code-quality wave 2: FE M6 — one expense-row display)

`ExpenseItemsEditor`'s read-only row re-implemented the expense
row rendering inline and had drifted from `SortableExpenseRow`
(it lacked the savings Blocked waterfall branch and the
monthly-contribution line). The display now lives in one
presentational component, `ExpenseRowDisplay`
(`SortableExpenseRow.tsx`), rendered by both paths, with render
tests pinning the shared contract.

## Update 2026-12-19 (code-quality wave 2: FE M5 + L2 — DCA budget dedup, zero-budget null)

`calculateDCABudget` now takes its ladder total from
`botUtils.getDCAMultiplier` (one implementation; findings M5)
and returns `null` when the total budget is zero, matching
`calculateSoftCeiling`'s not-computable contract (finding L2).
The bot form's auto-calc effect skips its config write on null
(it previously wrote exchange-minimum order sizes into
zero-budget configs) and the breakdown panel shows a
set-a-budget note instead. One latent divergence fixed along the
way: for an unknown `safety_order_type` the old loop scaled the
0.5 coefficient; the multiplier (and the backend it mirrors)
uses `1 + n * 0.5` unscaled — the form now follows the backend.

## Update 2026-12-19 (code-quality wave 2: Python L1 — MT5 stale equity is visible)

The MT5 bridge client's equity reads
(`calculate_aggregate_usd_value`, `get_equity`) returned the last
known equity on any bridge failure with no marker, so stale was
indistinguishable from live (finding L1). The float contract
stays (callers budget and guard against it), but failures now
log at ERROR and the client tracks freshness: every live read is
stamped, and the new `equity_staleness()` accessor returns
`{is_stale, last_fresh_at, age_seconds}`. A never-read client
reports stale. Local test note: files that construct real httpx
clients need the sandbox proxy variables unset, including
`no_proxy`/`NO_PROXY` (httpx parses the bracketed IPv6 entry).

## Update 2026-12-19 (code-quality wave 2: Python M2 — indicator failure fails fast)

`_calculate_market_context_with_indicators`
(`signal_processor/_shared.py`) caught per-timeframe calculation
exceptions and synthesised neutral Bollinger values (bb_percent
50, bands = current price), converting a data/calculation fault
into "market is neutral" inputs for sell decisions (finding M2).
The timeframe now gets `{timeframe}_indicators_valid = False`
and its BB keys stay absent (a clean calculation marks it True),
and `_resolve_sell_decision` skips the strategy sell evaluation
for the cycle when any timeframe is invalid. Force
(webhook/external) sells are exempt. The insufficient-candles
defaults path is unchanged — a deliberate data-availability
default, not a calculation fault.

## Update 2026-12-19 (code-quality wave 2: Python M3 — reports-router tests un-masked)

The two expense-coverage tests in
`backend/tests/routers/test_reports_router.py` patched both units
under test (`_get_user_trading_metrics` and
`compute_expense_coverage`) and could only fail on envelope shape
(finding M3). Now: the dict-envelope test stays as the one
envelope test (stubbing is its subject), the second masked test
is deleted, and `TestListExpenseItemsRealCoverageNumbers` runs
the real waterfall + metrics + realized-profit run-rate against
seeded data and asserts the numbers — an account-less goal's
$1,200 rent fully uncovered (0%, full shortfall), and a scoped
goal whose account realized $300/30d half-covering a $600 rent
(50%, $300 shortfall, 36.5% F4 annual return), with a same-user
paper account's $900 seeded so any cross-account leak moves every
asserted number. (Wave 1's PR had already added the real
balance-scoping class; this completes the numbers half of M3.)

## Update 2026-12-19 (code-quality wave 2: Python M1 — bidirectional budget authority)

`indicator_based.py`'s bidirectional sizing derived the bot's
total budget from the strategy config's `budget_percentage` copy
with a hard-coded 10.0 default — a second derivation of the number
`Bot.get_reserved_balance` owns (finding M1). The total now
arrives as the `bot_total_budget` kwarg, resolved by the caller
from the Bot row; the config value is never consulted, and an
aggregate value with no resolved (or a non-positive) budget fails
closed at 0. The long/short split percentages stay config (they
are strategy parameters with no Bot-row counterpart). Caller
trace, recorded honestly: no production caller passes the
`aggregate_btc_value`/`aggregate_usd_value` kwargs the branch keys
on today (buy_decision passes `aggregate_value`, which the branch
does not read), so the budget branch is exercised only in tests
and live bidirectional sizing uses the balance-based fallback —
this change does not alter live sizing. Wiring the aggregate
through is a trading-behavior decision, queued in item 6.

## Update 2026-12-19 (code-quality wave 2: step 6 backend-owned aggregates, FE M1/M2/M3)

The three client-computed aggregates from the code-quality
review now live in the backend. (1) Dashboard profit/win rate:
the page reads the existing `/positions/completed/stats` SQL
aggregate (the same numbers the Positions page shows; manual
closes excluded by that endpoint's design, BTC total includes
converted USD-pair profit) instead of summing a 1,000-row fetch;
the closed fetch remains only for recent deals, at 100 rows.
(2) Speculative realized P&L: `GET /accounts/{id}/speculative-bucket`
returns `realized_pnl_usd`, a SQL sum over the account's closed
positions whose `strategy_config_snapshot` flags them speculative
(`speculative_bucket_service._realized_speculative_pnl_usd`); the
card renders it verbatim. (3) PnL range stats:
`GET /positions/pnl-timeseries?range_key=7d|14d|30d|3m|6m|1y|all`
returns `range_stats` (totals, by_pair, most_profitable_bot,
closed count) derived from the same per-position rows as the
all-time aggregates; the 1y key works (the old client filter had
no 1y case and showed an empty range). PnLChart prefers
`range_stats`; its client computation survives only as the
fallback for responses without it — production serves this route
from Rust, which has not ported `range_stats` yet (follow-up in
the queue) — and moved with the shared types into
`PnLChart.stats.ts`, taking PnLChart.tsx from the 1,200-line cap
to 1,119 lines. All aggregates are account-scoped with
two-account / two-user bleed tests.

## Update 2026-12-19 (code-quality wave 2: R-6 catalog guard + drift fix)

`bot_strategy_data.json` and `template_strategy_defaults.json`
(Rust routes) were hand-maintained copies of the Python strategy
registry (finding R-6). They are now generated:
`scripts/gen_bot_strategy_data.py` builds both from the sources of
truth (each registered strategy constructed with `{}`, so
`validate_config` setdefaults are the defaults;
`StrategyDefinition.parameters` reduced to the six served fields;
`RISK_PRESETS` verbatim), and
`backend/tests/test_gen_bot_strategy_data.py` fails when either
file goes stale (the PR #93 news-catalog pattern). Regeneration
found real drift: `parameters.indicator_based` was missing the
three thin-book exit parameters Python declares
(`thin_book_exit_mode`, `thin_book_ladder_steps`,
`thin_book_ladder_step_pct`), so the Rust-served strategy form
lacked them; the regenerated file adds exactly those. Defaults,
presets, and the template file were already byte-identical.
Regenerate after any strategy default/parameter/preset change:
`backend/venv/bin/python scripts/gen_bot_strategy_data.py`
(`--check` verifies freshness).

## Update 2026-12-19 (code-quality wave 2: step 6 + step 7 in flight; this PR = step 7, Frontend L4)

Louis approved the FINDINGS.md fix order (blanket go, Dec 19).
Wave 1 (steps 2-5) merged as PRs #100-#103. Wave 2 covers step 6
(backend-owned aggregates) and the step 7 hygiene batch as a
series of small gated PRs; no deploys in either wave.

This PR (step 7, Frontend L4 - dead code): deleted the dead
duplicate blacklist-liquidation hook module
(`frontend/src/hooks/useBlacklistLiquidationSettings.ts`; the live
implementation of that setting is the manual one in
`usePortfolioManagement.ts`, untouched), the unused
`frontend/src/components/shared/coinIdMap.ts` table, and the two
unreferenced helpers `convertLegacyConditions` /
`flattenExpression` in `advancedConditionHelpers.ts`. Zero
references verified by exhaustive grep (symbols, module paths,
dynamic imports) before deletion. Local gates: `tsc --noEmit`
clean, eslint clean on the edited file, targeted vitest green
(DCASafetyOrderRows, DCABudgetConfigForm.helpers, fileSizes).
Full local suites deferred for box load (CI is the gate), as in
wave 1. Remaining wave-2 items and deliberate deferrals are
tracked in docs/planning/QUEUE.md item 6.

## Update 2026-12-19 (code-quality fix order step 2: Python C2 + C1 — fail-closed on the live buy path)

Louis approved the code-quality review fix order Dec 19. Step 2
(Python Critical C2, then C1 in
`docs/planning/code-quality-review-2026-12-19/FINDINGS.md`) is done
in this PR:

- **C2 — reserved-balance fallback removed**
  (`backend/app/trading_engine/signal_processor/_shared.py`,
  `_calculate_budget`): when `bot.get_reserved_balance(...)` returns
  ≤ 0 the buy path previously fell back to
  `trading_client.get_quote_balance(product_id)` — the bot's ENTIRE
  portfolio quote balance — as its budget. Now reserved ≤ 0 fails
  closed: `quote_balance = 0.0`, `ctx.budget_note` names the cause
  ("no reserved balance … deal blocked"), and a `BUDGET BLOCKER`
  warning is logged (same idiom as the pair-pool-exhausted blocker).
  The now-unused `trading_client` unpack in that function was
  removed (flake8 F841).
- **C1 — degraded budget never cached**
  (`backend/app/coinbase_api/account_balance_api.py`,
  `calculate_market_budget`): a positions-query failure still
  returns the balance-only value for that call, but it is now
  flagged PARTIAL, logged as such, and NOT written to the
  per-account aggregate cache — the next call retries the full
  computation instead of serving the understated total for the
  full TTL.

Tests (TDD, written failing first): 2 new C2 tests in
`backend/tests/trading_engine/test_same_pair_budget.py` (legacy
zero-reserved bot and zero-aggregate percentage bot both get 0.0
and `get_quote_balance` is never called) and 2 new C1 tests in
`backend/tests/coinbase_api/test_account_balance_api.py`
(positions failure → nothing cached under the aggregate key; next
call recomputes balance + positions and caches the complete
result).

Gate evidence: targeted files 92 passed. `scripts/select_tests.py
--run` on the final SHA: parity selection 4 passed; backend
selection 4530 passed, 3 failed — all 3 proven environmental, none
in touched files: `test_public_market_data_pool` and
`test_public_request_caller_counts` fail on httpx parsing the
sandbox's bracketed-IPv6 `NO_PROXY` (InvalidURL) and pass with the
proxy env vars unset; `test_multi_bot_monitor` timeout test is
timing-sensitive under box load and passes in isolation. All 3
pass together with proxy vars unset. The 1 warning in the run is
the urllib3 SOCKS DependencyWarning from the sandbox proxy env.
Full-suite local gate was NOT re-run separately (the selector run
above is the gate; box load was high with parallel suites).
No deploy: code fix only, ships with the next tagged release.
## Update 2026-12-19 (code-quality fix step 4: goal/coverage callers account-scoped — Python H1 + H2, bulk-delete server scoping)

Fix-order step 4 from `docs/planning/code-quality-review-2026-12-19/FINDINGS.md` (High #5, #6, and the server half of Frontend High #4), under the product call: an account-less goal must never silently receive blended cross-account totals — "unknown" beats a wrong blended number.

- **H1 (`backend/app/services/goal_snapshot_service.py`):** `capture_goal_snapshots` no longer builds cross-account totals or a pooled (account_id=None) profit entry. Account-less balance/profit/both goals get NO snapshot row (left unassigned) instead of the summed real+paper total; a scoped goal whose account has no snapshot today reads its own 0.0, never the total. `backfill_goal_snapshots` applies the same rule (account-less non-expense goals return 0). Expenses goals are exempt in capture: their values derive from the goal's own expense items, not account totals.
- **H2 (`backend/app/services/reports/report_data_service.py`, `backend/app/routers/reports_generation_router.py`):** `get_user_trading_metrics` with no account_id now returns `(0.0, None)` instead of the user_id-only blended balance; `get_annual_return_pct` gained an `account_id` parameter (threaded through the router delegate `_get_user_annual_return_pct`) and returns 0.0 when unscoped. The live expenses endpoint (`list_expense_items`) therefore feeds `account_balance=None` ("no balance context") and 0.0 projected income into `compute_expense_coverage` for account-less goals, and the goal account's own balance/run-rate when scoped.
- **Bulk-delete server scoping (`backend/app/reports_routers/history_router.py`):** `bulk_delete_reports` was already user-scoped; it now also accepts an optional `account_id` and, when carried, restricts the delete to that account. IDs belonging to another user or account are not deletable (regression tests in `test_reports_crud_router.py::TestBulkDeleteAccountScoping`, calling the real endpoint).
- **Tests that encoded the pooling defect were updated and say so in their docstrings:** `test_paper_only_user_global_goal_includes_paper_values` (now asserts no snapshot), `test_metrics_without_account_id_uses_all_accounts` (rewritten as `test_metrics_without_account_id_returns_no_blended_balance`), `test_trading_metrics_no_data`, and the unscoped calls in `test_trading_metrics_returns_tuple` / negative-profit / annual-return tests (now pass account_id). New real-unit tests (no mocking of the units under test, per M3) cover account-less capture/backfill, scoped annual return excluding a second account, the real coverage path for scoped vs account-less goals, and cross-account/cross-user bulk delete.
- Not in this batch: Rust `reports.rs` parity for these Python semantics, M3's broader test un-masking. (The frontend selection-clearing half of Frontend H1 landed separately in PR #100.)
## Update 2026-12-19 (code-quality fix order step 3: frontend cross-account guards H1/H2/H3 — DONE, frontend only)

Fix-order step 3 of `docs/planning/code-quality-review-2026-12-19/FINDINGS.md`
(High #4, #7, #8; reviewer memo `member-frontend.md` H1–H3) is fixed on the
frontend side:

- **H1 (Reports bulk delete):** `frontend/src/pages/Reports.tsx` — the
  report multi-selection (`selectedReportIds`) was cleared only on history
  page change, so it survived an account switch and the bulk bar stayed
  live over the new account's history while `bulkDeleteReports` sent the
  previous account's raw IDs. The clear effect is now keyed on
  `selectedAccount?.id` as well as `historyPage`. NOTE for the backend
  sibling: `bulkDeleteReports` still posts the raw ID list to the reports
  bulk-delete endpoint unscoped — server-side account scoping of that
  endpoint is the Python half of this finding, not done here.
- **H2 (bots/portfolio placeholder leak):** `useBotsData.ts` (bots query)
  and `useAccountPortfolio.ts` (non-live flavor) used
  `placeholderData: keepPreviousData` unguarded, rendering account A's
  bots/portfolio under account B's name after a switch. Both now use a
  placeholder function that keeps previous data only when the previous
  query key's account matches the current one (same-account timeframe
  changes in `useBotsData` still keep previous data) — the
  `useAccountValueSummary.ts` guard pattern, applied at the query level
  because the portfolio payload carries no `account_id`.
- **H3 (DepthChart stale book):** `frontend/src/components/trading/DepthChart.tsx`
  (inside `LimitCloseModal`) — book state is now cleared on `productId`
  change, a cleanup-flipped generation/cancelled guard drops out-of-order
  responses, and an in-flight flag prevents overlapping 3s polls.

Tests (all new tests failed before the fix, pass after): new
`Reports.accountSelection.test.tsx` and `DepthChart.test.tsx`; new cases in
`useBotsData.test.ts` (account switch drops previous bots; timeframe change
keeps them) and `useAccountPortfolio.test.tsx` (account switch exposes no
previous portfolio). Gate evidence: targeted vitest files for every touched
file plus consumers (`useChartsData`, `limitCloseModalMobile`,
`useAccountValueSummary`, `fileSizes` — Reports.tsx stays at its 1456-line
ratchet) all green, `tsc --noEmit` clean. The full frontend suite was NOT
run locally (shared box under load from parallel suites); GitHub CI on the
PR is the full-suite gate. No backend files, no deploy.
## Update 2026-12-19 (code-quality fix step 5: fail-open reporting surfaces — Python H3/H4 + Frontend M4)

Louis approved the Dec 19 code-quality review fix order; this batch is
step 5 ("unknown" must never be presented as a healthy concrete number):

- **H3 (High #9)** — `GET /bots/{id}/stats`
  (`backend/app/bot_routers/bot_crud_router.py`): a budget-calculation
  exception no longer substitutes `insufficient_funds=False` /
  `budget_utilization_percentage=0.0`. `BotStats`
  (`backend/app/bot_routers/schemas.py`) now carries
  `budget_data_available` (mirroring the existing `BotResponse` field):
  on failure the two budget fields are `null` and
  `budget_data_available=False`. Frontend consumers are null-safe
  (`BotListItem` hides the utilisation chip for null and only shows the
  insufficient-funds badge when the flag is true).
- **H4 (High #10)** — aggregate portfolio
  (`backend/app/accounts_routers/account_router.py`): `_safe_call`
  keeps its 0.0 fallback values for compatibility, but every failure is
  now recorded per field; the response adds `partial: bool` and
  `errors: {field: message}` (fields: `market_values.<QUOTE>`,
  `aggregate_btc_value`, `aggregate_usd_value`, `btc_usd_price`,
  `eth_usd_price`, `quote_discovery`). The no-client empty response is
  marked `partial` with a `client` error. **RUST FOLLOW-UP (not in
  this batch, no Rust files touched): the Rust aggregate route
  `backend-rs/src/routes/accounts.rs` deliberately mirrors the Python
  `_safe_call` behaviour — port the same `partial`/`errors` markers
  there in the ship chain.**
- **M4 (Medium #17)** — `frontend/src/components/shared/PropGuardStatus.tsx`:
  the fabricated default drawdown limits (4.5% / 9.0%) are gone. When
  the backend omits a limit the widget renders "limit not loaded" with
  a neutral colour and no scaled bar. The 30s poll also gained a
  minimal generation guard so out-of-order responses cannot overwrite
  newer state.

Tests (TDD, failing first): new backend tests in
`backend/tests/routers/test_bot_crud_router.py` (forced budget
exception → unknown markers) and
`backend/tests/accounts_routers/test_account_router.py` (partial
failure names failed sub-calls; clean run has `partial=False`,
`errors={}`), plus a PropGuardStatus vitest case for omitted limits.
Targeted backend classes and the PropGuard vitest file pass;
`tsc --noEmit` clean. Full suites were deferred while the shared VM
was under load from parallel batches; CI on the PR is the full-suite
gate.

## Update 2026-12-19 (deal-exchange rebalancing: Louis ruled on all five questions — design FINAL, build awaits his start signal)

Louis ruled on the deal-exchange rebalancing committee's five open
questions (voice call, Dec 19). The rulings of record are
`docs/planning/deal-exchange-rebalancing/DECISIONS.md`; the
synthesis (`SYNTHESIS.md`, same folder) carries a rulings addendum
at its top and is otherwise unedited. Outcome: Q1 best-fit lender
selection (committee recommendation accepted); Q2 1:1 deal counts,
shares fall out (accepted); Q3 legacy `budget_percentage`
pollution — Louis OVERRULED the audit-and-preserve recommendation
and directed forced compliance, settled in final form the same
day: his own bots reset to equal shares immediately (a separate
action he directed on the call, directed-and-in-flight outside the
build, while everything is paper), users keep individual
percentage control going forward, any percentage change follows
the planes-in-flight principle (open deals are planes in flight;
new deals go by the new hard numbers), and forced compliance
stands as the build-time mechanism for other/polluted values; Q4
demand evidence — Louis OVERRULED the committee: no evidence gate,
demand is assumed the moment a bot reaches its cap and the borrow
fires then if a lender is available; Q5 lend strength
(Light/Medium/Heavy) RETIRED with the percent engine (accepted in
full). Design is FINAL — all five rulings complete, no revisit
flags open. **No build is commissioned** — it starts on Louis's
explicit start signal; committee step 0 (stop the adaptive pass's
writes into `Bot.budget_percentage`) is part of the build scope.
Queue item 12 carries the current state.

## Update 2026-12-19 (rust-0.9.92 built but NOT activated: gate 4 parity run completed, 4 failures, 2 real)

State: production is v5.0.20 frontend + Python web still reporting v5.0.19 + Rust rust-0.9.91 (`current` on the prod host unchanged). PR #94's Rust release rust-0.9.92 (commit 4112cc1f3, same commit as v5.0.20) is built and staged off-host but was NOT uploaded or activated, because ship-rust gate 4 (full parity suite green on the release SHA) is not satisfied.

Parity outcome (route (b): serial run, `cd parity && ../backend/venv/bin/python3 -m pytest -q`, non-root test user, PG16 parity cluster): 4 failed, 3164 passed in 42:06. Classification:

- `parity/test_reports.py::test_list_expenses` — REAL, deterministic (fails identically in isolation). The Rust coverage waterfall in `backend-rs/src/routes/reports.rs` still uses the pre-F1–F7 math: it zero-clamps `income_after_tax`/`shortfall`/`income_earmarked` where the Python waterfall (Phase 1, PR #91) now flows negative values through (this scenario: Python −35.7 / 2135.7 / −9.34 vs Rust 0.0 / 2100.0 / 0.0). The Rust reports port must be brought to the F1–F7 semantics before any Rust release from this line can pass gate 4.
- `parity/test_ledger.py` (2 tests) — REAL, small: committed `parity/route_ledger.json` is stale by one route, `GET /api/system/maintenance-window` (added by PR #94 without regenerating the ledger). Generated 416 routes vs committed 415; the route is Python-only (`rust: false`), so no Rust routing or nginx-map impact. Fix: `pytest parity --write-ledger`, commit the result.
- `parity/test_cycle_intents.py::test_rust_bin_rebuilds_on_source_change` — ENVIRONMENTAL: `os.utime` PermissionError when the checkout is owned by a different uid than the test user. Run parity from a checkout owned by the test user.

Fixture diagnosis (the error that masked this run's first attempt): the `pair` fixture chain dies in the `database` fixture when the parity Postgres cluster cannot start. Observed cause: `/tmp` (512M tmpfs) full — `pg_ctl` FATAL "could not write lock file /tmp/.s.PGSQL.55432.lock: No space left on device", the space held by a leftover apt state directory from an interrupted system `apt-get update`. Freeing `/tmp` made `parity/test_untradable_positions.py` pass 4/4; the error was never a code regression.

Second blocker, found while preparing activation: `deployment/rust/activate-rust-release.sh` refuses unless the Rust `/api/health` version equals the Python web version. Python web reports v5.0.19; the rust-0.9.92 binary reports v5.0.20. Deploy the Python side of v5.0.20 first (the normal zgctl step for the tag), then activate Rust.

Bench: `docs/rust_perf/rust-0.9.91.json` is now recorded (135 routes, measured on the prod host while rust-0.9.91 was the live release) and `docs/RUST_PERF.md` regenerated. No rust-0.9.92 bench exists: the bench measures the live release, and 0.9.92 is not live.

Warmup (stream health, no trader restart happened): 1765/1802 series ready (gap 0) before, 1787/1806 ready (gap 0) after; warmup is progressing on its own.

Next steps for a fresh agent (repo resources only):
1. Port the F1–F7 coverage semantics to `backend-rs/src/routes/reports.rs` (mirror `backend/app/services/expense_service.py` as merged in PR #91), with parity scenarios as the spec; regenerate `parity/route_ledger.json` in the same change.
2. Cut the next rust tag from the fixed main (the 0.9.92 binaries embody the old math; do not activate them). Rebuild via `deployment/rust/ship-rust.sh` gates 1–3, 5–6.
3. Re-run gate 4 route (b) in a test-user-owned checkout with a free `/tmp`; require 0 failures.
4. Deploy Python v5.0.20 (zgctl) if not already live, then upload + activate the new Rust release with `deployment/rust/activate-rust-release.sh`, run `bench_routes.py` on the host for the new tag, and commit `docs/rust_perf/<tag>.json` + regenerated `docs/RUST_PERF.md` on a bench branch (PR #70 pattern).
## Update 2026-12-19 (deal-exchange rebalancing design complete; awaiting Louis's rulings, no build authorized)

Louis commissioned a redesign of bot-group rebalancing (voice call,
Dec 19): percent-first targeting is replaced in the design by a
**deal-slot exchange** — a maxed bot borrows deal slots from group
members, effective % is derived from deals gained/given and never
written back, configured % and max deals are read-only to the
rebalancer, and the exchange contributes nothing to sizing (per-deal
size keeps floating with account value). The committee (3 members +
consumer trace + adversarial cross-review) is DONE; the design of
record is `docs/planning/deal-exchange-rebalancing/SYNTHESIS.md`
(memos and adversarial record alongside it), and the queue carries
it as item 12. **No build is authorized** — next step is Louis
ruling on the synthesis's five open questions, each with a committee
recommendation (cover rule / lender selection; unequal per-deal
sizes; legacy `budget_percentage` audit; demand evidence and
pacing; lend-strength retirement).

Two findings from the archaeology stand independent of the design's
fate: (1) today's adaptive pass **writes its computed % into
`Bot.budget_percentage`**, a user-edited config column — a
config-mutation defect (write sites and surviving forms in
`member-a.md`'s addendum); stopping those writes is step 0 of any
build here. (2) Production bots may already carry adaptive-written
values in that column and the users' originals are unrecoverable —
the synthesis escalates an audit-and-disclose path rather than any
guessed restoration.

## Update 2026-12-19 (planning corpus in-repo; v5.0.20 frontend live, Python train held)

**Continuity contract (standing rule, Louis, Dec 19, 2026): this
file is updated on EVERY push.** Whoever pushes work to this repo
updates HANDOFF.md in the same PR (or a same-batch docs PR), and
writes it self-contained for an agent with only GitHub access —
no load-bearing references to any local workspace, scratch dir,
or staged artifact; machine-local artifacts are disposable, and
the from-repo path (tag + repo tooling + repo runbook) is the
record. A push without a HANDOFF update leaves the next agent a
stale map.

Production: frontend `v5.0.20` is live (PR #94: "Trading paused" vs
"No longer tradable" kinds, Coinbase maintenance surfacing, MW
action disabling; frontend built locally and activated
restart-free, verified via /build-info.json). Python web and
trader still run the v5.0.19 code: every Python change merged
since (Phase 1 waterfall F1–F7 in PR #91, PR #94's Python half) is
deliberately NOT deployed, because the Python train is frozen as
one train behind Phase 0 (below). Rust `rust-0.9.92` is tagged on
the release commit; a built set is staged on the build VM
(disposable — the tag is the artifact of record, and the set
rebuilds any time with `deployment/rust/ship-rust.sh rust-0.9.92`
from a clean checkout at the tag) but NOT activated: ship-rust
gate 4 (full parity suite green on the release SHA, fail-closed)
is unsatisfied, and the finishing recipe is in
docs/planning/QUEUE.md item 2. Until it activates, the PR #94
badge fix is not visible live (the untradable-positions route is
Rust-served; the frontend defaults a missing `kind` to "dead").

The planning corpus now lives in the repo at docs/planning/ —
the live queue (docs/planning/QUEUE.md, canonical), the
trade-hold design of record (decisions 1–34 FINAL;
docs/planning/trade-hold/), the Dec 19 code-quality review, the
security/DR plans, and the desktop build options. Trade-hold
Phase 1 (waterfall F1–F7, Python) merged as PR #91. Phase 0 is
PR #92, gated and unmerged BY DESIGN: it carries migration 120
(append-only balance vintages) and ships only via the supervised
manual migration sequence in docs/DEPLOYMENT.md, after Rust
parity for reports.rs (Rust builds run on Louis's Mac; no cargo
on the build VM).

Open PRs: #81 (dependency hygiene; its gate has never had a clean
run — merge only on a real solo green selector run), #90
($0-pricing fallback; gated and CI-green, blocked behind the
Python train), #92 (Phase 0; above). PR #93 merged (news-catalog
generator recreated under scripts/ with a byte-identity freshness
guard). Warmup reached 100.0% of candles on its own as the Dec 19
Coinbase maintenance window ended (complete still false: one gap
series; trader never restarted); bench records for rust-0.9.91
and rust-0.9.92 are owed. The code-quality review's proposed fix
order awaits Louis's approval before any fix work starts
(docs/planning/code-quality-review-2026-12-19/FINDINGS.md).

## Update 2026-12-16 (sync agreement + deselection memory, v5.0.13 prep)

v5.0.10 deployed live Dec 16 ~05:50 PT (both roles v5.0.10; warmup
draining, one 429 in the final sample). Post-deploy verification found
three sync defects. Root causes: (1) preview/badge disagreement was the
stale Rust binary (rust-web predates the v5.0.9 Rust sync routes;
ship-rust aborted on a cargo fmt gate) — badge is Python-routed
(ledger-pinned), preview/apply are Rust-routed, so preview compared
junction sets while the badge used the canonical selected set; closes
via the rust ship plus parity tests. (2) Badge flap: auto-calculated
order sizes (base_order_size/safety_order_size/base_order_type, written
per account by the budget calculator) were compared as raw config;
comparison now normalizes derived sizing keys when
auto_calculate_order_sizes is on, in Python and Rust. (3) Pair
re-promotion: the pair monitor treated every available-but-unselected
pair as new; bot_products now carries a deselected flag (migration
119) — sync heals and bot edits mark rows deselected instead of
deleting them, and auto-add skips deselected pairs. Deploy
prerequisites for this batch: migration 119 (idempotent add-column;
run off-prod update path per DEPLOYMENT.md, or it rides the normal
migrate step), ship-rust for the Rust tag, no frontend build
(frontend_release unchanged). Re-verify: push re-preview immediately
clean, badges stable across 2+ rebalancer passes, deselected pairs
stay unchecked after monitor passes, preview==badge both directions.

## Update 2026-12-16 (Rust ship unblocked, v5.0.12 + rust-0.9.89)

v5.0.10 deployed (both roles) but ship-rust aborted at `cargo fmt --check`
on rust-0.9.88 (6 rustfmt diffs in 4 sync-route files), so the Rust web
binary still predates the v5.0.9 Rust sync routes and zgctl withheld its
Deployed stamp (state file still v5.0.2). This release: rustfmt applied
(formatting only), one clippy collapsible-if fix the newer toolchain
requires, the select_tests rust suite now runs ship-rust's fmt+clippy
gates ahead of cargo test (CI previously ran cargo test only, which is
how the fmt diffs shipped), and zgctl's stale-process check now exempts
deploy="rust" services (execute() never restarts them, so their MainPID
cannot change and the stamp was withheld forever on backend-rs changes).
Ship sequence: `bash deployment/rust/ship-rust.sh rust-0.9.89` from a
clean checkout at the tag, then `zgctl deploy v5.0.12 --yes` (clears the
stamp). No frontend paths changed in this release; frontend_release stays v5.0.11.
The host may combine the v5.0.11 frontend build with this Rust ship in one
`zgctl deploy v5.0.12 --yes` (frontend build for the deployed tag first).
Deploy signal v2 (`ops/deploy-status-signal`) still unmerged.

## Update 2026-12-16 (sync modal resize fix, v5.0.11 prep)

Sync confirmation modal resizing fixed: the dialog shell auto-sized to
content, the preview box collapsed to its loading line on every fetch,
and inline `fetchPreview` arrows at the call sites re-ran the preview
effect on every parent re-render (price/bot polling), so a multi-line
diff repeatedly grew and shrank the modal and moved Push Config. Fix:
fixed-height shell (`h-[min(90dvh,44rem)]`) with an internal scroll
body, pinned footer, fixed-height preview scroll region (`h-44`), and
the preview fetch routed through a ref so it keys only on
open/bot/scope (Bots call site also stabilized with `useCallback`;
Reports.tsx is file-size-ratcheted, so its call sites rely on the ref
guard alone). Applied to bot, goal, and schedule
sync dialogs; stability tests in `BotSyncModalStability.test.tsx` and
`ReportSyncModalStability.test.tsx` (including a 16-line diff arriving
after loading vs a one-line in-sync result). Presentation only; preview
and diff semantics unchanged. Parallel batches in flight at prep time:
rust fmt (rust-0.9.89) and sync-defect fixes; renumber if they land
first.

## Update 2026-12-16 (header geometry fix, v5.0.10 prep)

v5.0.8 is live (deployed Dec 15 evening). Tonight's batches landed v5.0.3
(cross-account linked-bot sync siblings), v5.0.4 (header overflow + chart
labels), v5.0.5 + rust-0.9.87 (git-describe hardening), v5.0.6 (installer
Defender exclusion; installer branch reconciled and deleted), v5.0.7 (header
version legibility + chart label clustering), v5.0.8 (Linux Nuitka serialize
for installer CI), v5.0.9 + rust-0.9.88 (sync residual: selected pair set is
authoritative, rebalancer budget drift no longer re-flags the badge). This
header geometry fix (version stacked under the tagline, brand capped, right
cluster shrinks through the account switcher, decorative dollar icon
removed; width budget encoded in
`frontend/src/test/headerResponsiveLayout.test.ts`) renumbered to v5.0.10
after PR #64 landed first. A streak-repair refresh fix is also in flight.
Deploy signal v2 (`ops/deploy-status-signal`) is still unmerged, so
fedora-deploy statuses remain absent and warmup close-out comes through
Louis/host. Branches: main, release/v3.x, fix/zgctl-stale-guard,
fix/header-version-placement.

## Update 2026-12-15 (Batch 1a)

v5.0.0 was cut and v5.0.1 is live on the backend (the frontend is still the
v5.0.0 build; v5.0.1 was backend-only). Batch 1a post-v5 cleanup is complete:
release-line guidance updated to v5-on-main, the CI/select_tests default base
flipped to `main`, and `v5` added to `scripts/check_purpose.py` LINE_ENUM.
Next: Batch 1b, the `git describe` hardening in Python and Rust together.
`release/v3.x` retirement stays later; keep tag `v3.70.22` for rollback
checkout (checkout + `zgctl.py restart web trader --yes`, never
`zgctl deploy v3.70.22`).

## HANDOFF 2026-12-14 (Claude to Codex): read this first, then docs/DECISIONS.md

Louis ran you until your tokens ran out (2026-12-13 ~03:00 PT). Claude ran v5 until 2026-12-14 ~10:00 PT with Louis as CEO only
(Claude decided, acted and reported after; keep updates short). **docs/DECISIONS.md is the full log (newest first) with every decision, the
reason, the status scoreboard and the priority queue.** This page is the one-page summary. Older text below is history; where it differs, this wins.

**Live now (verify, do not trust this page):** Rust `rust-0.9.86` (324 of 415 routes on Rust); frontend `frontend-v5.0.0-rc.7`
(`frontend/dist -> releases/v5.0.0-rc.7`); Python web and trader still the `v3.70.22` checkout on the host. All accounts are paper (zero
live trading is intentional: preserve it). Prod host: `ssh 100.124.187.80` (Tailscale IP; `fedora.local` flaps). Its network is a 5G hotspot, so
multi-minute internet outages are normal; services recover on their own (a 2026-12-13 outage did).

**Shipped by Claude since you left** (CHANGELOG has user-facing text): Rust unlink, sync-preview, sync-to-linked (bots, goals, schedules), bot
link-to-account, transfers and session-termination permission gates, 60 s Python-delegation timeout, paced Coinbase probes; frontend rc.7
(Budget Percentage input accepts two decimals); `panic-sell-status` and `conversion-status` routes pinned to Python in the ledger (Rust's task store is empty, so
polling a real panic-sell task would have 404'd); nginx `/assets/` cache header fixed (no `always`, 300 s) after Cloudflare cached a 404 as immutable for a year.
Cloudflare edge TTL was also lowered by hand to 5 minutes.

**On feature/v5 but NOT in production (Python only, needs the Python release below):** link-group lone-survivor cleanup scoped by owner
(`services/link_groups.py`), goal-sync flush fix, transfers `occurred_at` as `NaiveUtcDatetime`, sessions terminate de-duplication, container
guard changes (deployment/zenithgrid-container-guard.sh; the host symlinks it, do not move it), DeFi portfolio cache (`app/utils/swr_cache.py`,
timing log, price-miss cache), and the read-only MCP server `mcp_server/` (phase 1, not connected to anything).

**NEXT STEP, not started: cut `v5.0.0`.** Analysis: docs/PYTHON_RELEASE_PATH.md. Plan (decision 2026-12-14 08:30): (1) release commit on feature/v5 with CHANGELOG `[v5.0.0]` and
docs/architecture/index.json version; it must carry NO other tag (git describe returns the alphabetically first tag on a commit, and the tip carries `rust-*`, which would make
the app report `rust-0.9.8x` and make zgctl refuse); run `python3 scripts/check_version_consistency.py --expected v5.0.0`; (2) fast-forward `main` to it (plain push; main only forbids force-push and deletion); (3) tag
`v5.0.0` (needs admin bypass of the tag ruleset); (4) build `frontend/releases/v5.0.0` FROM the tag in a clean worktree and upload it; (5) on the host `python3 deployment/zgctl.py deploy v5.0.0`
(dry run, then `--yes`; restarts web and trader, one quote warmup, no migration so no DB backup needed) and track warmup until it plateaus (`scripts/watch_warmup.py`); (6) verify both `/api/health` roles
say `v5.0.0`, `/build-info.json` matches, and exercise a changed route. Rollback: checkout `v3.70.22` on the host + `zgctl.py restart web trader --yes`; NEVER `zgctl deploy v3.70.22` (it would activate the v3 frontend and revert the UI).
Do not overlap it with a Rust activation. Afterwards: update the text that still says "prod ships v3 tags from release/v3.x" (CLAUDE.md, AGENTS.md, docs/DEPLOYMENT.md, docs/CI_CD.md, .claude/commands/shipit.md), flip the CI/select_tests default base to main, add `v5` to scripts/check_purpose.py LINE_ENUM, ship the `git describe` hardening (`--match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'`) in Python and Rust together, retire release/v3.x later (keep tag v3.70.22).

**Queue after that (see the scoreboard in DECISIONS.md):** (a) **MCP and user API keys** (Louis's request): MCP P1 read-only server is built and merged; next is the key system (scoped, revocable, hashed, audit-logged, identical in Python and Rust, one security design consult first),
then MCP P2/P3 on top; add an `mcp` suite to scripts/select_tests.py and CI; connecting it to Louis's Claude Desktop needs his go-ahead. (b) **Cross-owner link/sync rule** (Louis): a sync is a push by the caller and may write a sibling only if the caller has active write access to the sibling's account (manager to managed works, the reverse is refused unless granted both ways);
needs both backends; do not push wallet/RPC fields across owners; the unlink lone-survivor helper must stop counting per owner. (c) Slice 3: unpin 8 report goal/schedule routes. (d) DeFi portfolio: measure with the new timing log, then bounded-parallel balance reads, web3 timeouts, release the DB connection before I/O, the ETH/BTC price lookup bug. (e) Remaining pinned routes: propguard reset, PUT /api/bots/rebalancer, PATCH position settings stay pinned (trading-adjacent, need sign-off); docs/RUST_ROUTE_CLASSIFICATION.md lists all 91 remaining routes by tier.
Parked: Windows/Nuitka CI (the branch `fix/installer-venv-selfref` is deliberately kept, NOT folded into v5); the iPhone landscape gap.

**Release procedure for Rust (worked every time once the traps were known):** `deployment/rust/ship-rust.sh rust-X.Y.Z` from a detached worktree at the tag with `backend/venv` symlinked, a clean tree and a free `PARITY_PG_PORT`/`PARITY_PG_DIR` (check `lsof`); ~65 min of parity, then build, upload, activate, live smoke, prune, benchmark; then merge `origin/bench/<tag>` into feature/v5 with `--no-ff`, delete that branch, stop your parity cluster, remove the worktree.
Traps: (1) the live smoke makes real Coinbase calls; never rerun it repeatedly (429s throttled the stream and dented warmup for an hour). It now retries Coinbase-probing routes once; if it still flakes, read the Rust journal for `HTTP 429` and wait. (2) "Rust backend failed its health check" can be a slow Rust start (S3 brand read); check `readlink ~/ZenithGrid-rs/current` and `curl 127.0.0.1:8200/api/health` before rolling back. (3) Never `curl` a frontend asset URL that may 404 (cached by Cloudflare). (4) Workers never commit; reviews are done by the orchestrator: rerun the gates and your own mutants. (5) Never create a `v4.*` tag. (6) Commits touching secret-looking test fixtures trip gitleaks: build fakes at runtime.
Python tests: run pytest from `backend/` without `-p no:cacheprovider`; `python3 scripts/select_tests.py --base origin/feature/v5 --only backend --run` is the critical-path gate. `scripts/symbol_registry.py --write` after adding Python functions.

**Housekeeping state:** remote branches: main, feature/v5, release/v3.x, fix/installer-venv-selfref (dependabot PRs #48 to #54 closed: v5 carries them). Local old-history branches (backup/*, docs/*, merge/*, prep/*, release/v3.x-stale-20261030, ...) are still to prune. No worker, cluster, ship worktree or background job is left running from Claude. Claude's own private notes are not visible to you; everything you need is in docs/DECISIONS.md and this page.

Local branch `feature/v5` explores improvements from the v4 trunk. See the worktree's
ignored PURPOSE.md for measurements and test evidence. Frontend RC6 (d5b9c8516) is live.
On RC5 the iPhone reported 430×873 before switching to 932×371 with both offsets
zero. RC6 watches the initial eight seconds for that transition and retries once.
Check the launch and current dimensions under About before rotation. Native
iPhone recovery is still unconfirmed.
Installer builds need Windows CI.
The dependency ports include #48 through #54. SQLx still resolves rsa via optional MySQL in
the lockfile. It was absent from the selected PostgreSQL build on macOS and Linux. The v3.70.22 backend and database remain in place. Verify the frontend tag and SHA in /build-info.json independently of backend health.

Keep Coinbase demand bounded. Charts now skips hidden and overlapping polls and backs off
on 429 and 5xx responses. The cooldown applies to one mounted chart. The latest candle summary uses the existing history. A failed refresh keeps the last matching data visible with a warning. Before wider rollout, replay
concurrent clients against a mocked paginated candle service and measure aggregate requests
alongside simulated trader warmup. Check Python and Rust stochastic windows separately
before treating chart values as signals.

## Rust and chart checkpoints

- `beb3db061` corrects chart sample alignment, reuses timestamp formatters and slows polling after errors.
- `e6d8b90a1` shares identical in-flight public candle requests across four chart consumers in one browser context. Completed results and account-specific overlays stay outside the shared map.
- `f938819d5` awaits Rust cooldown feedback before releasing a backfill slot. Indexed lookups replace history scans on duplicate replay and gap baseline selection.
- The Rust native chart history reader lives in `backend-rs/src/stream/backfill/native_history.rs`.
  It requires permit and feedback callbacks, limits a 1,000-row read to four pages and stops on a 429.
  Python reference cases live in `TestFetchNativeCandlesPaged`. Run the Rust cases with
  `cargo test --lib native_history` in `backend-rs`.

The reader has no HTTP route yet. Before wiring it, assign a coordinated chart request budget
that preserves trader capacity. Verify per-page permits under simultaneous warmup and chart
reads, coalesce identical cache misses, and cover native gap fill, synthetic intervals,
response shape and errors with route parity tests. Keep the route ledger unchanged until then.
The ledger at the branch base counts 312 verified routes and 93 portable routes left.

## Linked report responses

Rust goal list, plain create, and update responses include the link group,
same-owner linked account IDs, and whether linked definitions and expense
items match. Account-filtered lists keep their account's expense totals.
Schedules report the same link metadata and compare their goal links and
recipients while ignoring run timestamps. Schedule writes persist the AI
provider fallback preference. Single goal and schedule deletes return an empty
`deleted_linked_ids` list.

The linked report routes stay pinned to Python. Goal creation with
`link_account_ids`, linked deletion, and standalone link and sync actions
still need Rust implementations. Before porting linked deletion, address the
Python singleton cleanup for goals and schedules. It looks up group IDs
without filtering by owner, so a collision can clear another owner's link.

## AI provider status

Rust reads the persisted AI drift monitor snapshot for the status endpoint.
Credential flags remain scoped to the signed-in user. The handler reads
settings and returns the stored status without contacting providers.

## Rust parity follow-up

The first full comparison exposed 26 differences. Check provider status, bot list
and detail, the voice catalog, and position settings together. Rust now recommends
a budget after a safety-order edit. Only an explicit resize applies the change.
Bot metadata uses the authorized owner and link group. An ownerless bot cannot
expose sibling account IDs. Before changing Python, review its handling of two
legacy ownerless rows sharing a link group. No new Rust traffic is enabled.
