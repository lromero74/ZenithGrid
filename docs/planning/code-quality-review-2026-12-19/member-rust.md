# Code Quality Review — Reviewer 2: Rust Backend (`backend-rs/`)

- **Scope:** `backend-rs/` only, findings-only. No code changes, no test-suite runs; light greps and file reads only.
- **Revision read:** `origin/main` tip `bf04ef75b`. Working tree was at `0d84fd7a9`; the only `backend-rs` delta between the two is a one-line doc-comment path fix in `backend-rs/src/routes/news_static.rs:3` (verified by `git diff`), so all line citations below are valid at `bf04ef75b`.
- **Findings count by severity:** Critical 2 · High 2 · Medium 3 · Low 5 · **Total 12**

---

## Critical

### R-1. Coverage waterfall: Rust still zeroes expenses below a gapped savings target (pre-F2 behaviour); Python gates with a marker only
- **Evidence (Rust):** `backend-rs/src/routes/reports.rs:1076` sets `state.blocked = true` when a savings target has a capital gap; `backend-rs/src/routes/reports.rs:1142-1153` (`apply_expense_entry`) then forces every later expense to `status: "blocked"`, `coverage_pct: 0.0`, and does not consume income or compute its own verdict.
- **Evidence (Python, authoritative):** `backend/app/services/expense_service.py:722-727` — F2(b): "gated, not zeroed — the income-basis verdict below still runs exactly as if the gate were not there; the gate is a marker" (`entry["gated_by_savings_gap"] = state.gate_source_name`). The string `gated_by_savings_gap` does not exist anywhere in `backend-rs/src/routes/reports.rs` (grep: no matches for `gated_by`/`settled`).
- **Why it matters:** `GET /api/reports/goals/{goal_id}/expenses` is Rust-served in production (`parity/route_ledger.json`: that route is `rust: true, covered: true`). Any goal with an underfunded savings target above an expense shows that expense as blocked/0% from Rust where Python shows its real covered/partial verdict and percentage. This is exactly the F1–F7 waterfall behaviour Python fixed in commit `d9bd35db8` ("Trade-hold Phase 1: waterfall fixes F1-F7 (Python)"); the Rust port predates it and was never re-ported.
- **Fix direction:** Port the F2 gate-marker semantics into `apply_expense_entry`/`apply_savings_target_entry` and add differential scenarios for a gapped-target-above-expense goal.

### R-2. Projected income on the Rust expenses route uses the pre-F4 formula Python explicitly removed (balance × growth rate)
- **Evidence (Rust):** `backend-rs/src/routes/reports.rs:4741-4745` (`list_expense_items`): `projected_monthly = account_balance * monthly_rate` where `monthly_rate = monthly_growth_rate(annual_return_pct)` (`reports.rs:2944-2949`).
- **Evidence (Python, authoritative):** `backend/app/routers/reports_generation_router.py:344-355` — F4: "projected income is the realized-profit run-rate from the income flow's own history — never account_balance x growth rate, which made income proportional to the balance vintage (S7 Grid B inversion)", via `get_realized_profit_run_rate(...)`.
- **Why it matters:** Same live Rust route as R-1. Every coverage number on that page (income_after_tax, coverage_pct, shortfall, all per-item verdicts) is computed from a projected-income figure Python deliberately abolished; the two backends return materially different reports for identical data, and Rust's figure moves with balance vintage rather than realized income.
- **Fix direction:** Port `get_realized_profit_run_rate` (or call the shared derivation) for `list_expense_items` and pin it with a differential scenario.

## High

### R-3. F1/F6: Rust zeroes a savings target's reservation when an expense above is uncovered or a prior gap exists; Python treats the reservation as a balance-basis fact
- **Evidence (Rust):** `backend-rs/src/routes/reports.rs:1017-1021`: `dynamic_reserved = 0.0 if state.blocked || state.has_uncovered_expense_above`, else `cap_req.min(state.remaining_balance)` (also unclamped below: a negative `remaining_balance` yields a negative reservation).
- **Evidence (Python):** `backend/app/services/expense_service.py:599-612` — F1 + F6: in the balance path, `dynamic_reserved = min(cap_req, max(0.0, state.remaining_balance))` "regardless of uncovered expenses above or a prior gate"; the zeroing survives only in the no-balance-context fallback.
- **Why it matters:** On the live Rust expenses route, one uncovered expense silently wipes every later savings target's reservation, `capital_gap`, and earmarked income — the report understates reserved capital exactly in the stressed scenarios the waterfall exists to describe.
- **Fix direction:** Split the Rust reservation computation into balance-context vs income-fallback branches mirroring Python's, with the `max(0.0, …)` clamp.

### R-4. F5: Rust has no "no balance context" state — `account_balance` is a bare `f64` and status vocabulary branches on `> 0.0`
- **Evidence (Rust):** `backend-rs/src/routes/reports.rs:1183-1192` — `compute_expense_coverage(..., account_balance: f64, ...)`; `reports.rs:1194` income rate is 0 unless `account_balance > 0.0`; `reports.rs:1065` savings status takes the capital-reservation branch only `else if account_balance > 0.0`, otherwise falling into the income-fallback vocabulary. The snapshot backfill passes a literal `0.0` balance (`reports.rs:6085-6094`, in `backfill_expense_snapshots`, `reports.rs:5978`).
- **Evidence (Python):** `backend/app/services/expense_service.py:370-377` — `account_balance: Optional[float] = None`; `expense_service.py:657-676` — F5: any numeric balance (0, 1, or negative alike) takes the capital-reservation path with one status vocabulary; `None` alone selects the income fallback. Python's snapshot backfill passes `account_balance=None` explicitly with the comment "F5: goal snapshots have no balance context (income fallback)" (`backend/app/services/goal_snapshot_service.py:585-589`).
- **Why it matters:** Rust conflates "balance is exactly 0 (or negative)" with "no balance context": a goal whose account balance is 0 gets legacy income-fallback statuses from Rust and capital-reservation statuses from Python. The equivalence in the snapshot path is accidental (0.0 happens to land in Rust's fallback branch), not structural.
- **Fix direction:** Change the Rust signature to `Option<f64>` and branch on `is_some()` exactly as Python branches on `is not None`.

## Medium

### R-5. F3 settled payments are absent from the Rust waterfall (latent today, structural)
- **Evidence (Rust):** No `settled` handling anywhere in `backend-rs/src/routes/reports.rs` (grep: no matches); the signature at `reports.rs:1183-1192` has no settled-payments parameter, and the coverage result object built at `reports.rs:1255-1272` has no F4 `account_balance` (payment-adjusted basis) key — the handler at `reports.rs:4864` instead inserts the unadjusted balance into a summary map.
- **Evidence (Python):** `backend/app/services/expense_service.py:378` (`settled_payments` parameter), `:586-598` (settled savings target: status `"paid"`, reserves no capital, earmarks no income), `:709-720` (settled expense: status `"paid"`, debited only against its own allocation), `:787-790` (F4 summary `account_balance` = adjusted balance).
- **Why it matters / honesty note:** Verified by grep that no Python caller passes `settled_payments` yet (only the service definition and its internal uses exist), so this is not user-visible today. But the Phase 0 append-only-vintages work is designed to feed exactly this parameter; when a caller lands, the Rust-served route will silently ignore settled payments and re-price neighbours. The drift is structural, not hypothetical.
- **Fix direction:** Add the settled-payments input and `"paid"` handling to the Rust port before any Python caller starts passing it.

### R-6. Hand-probed JSON catalogs in Rust with no generator or freshness test — the pre-#84 news pattern, still open
- **Evidence:** `backend-rs/src/routes/bots.rs:155-160` loads `include_str!("bot_strategy_data.json")` under the comment "Probed Python registry data (constructor defaults, declared parameter bounds, risk presets)"; `backend-rs/src/routes/templates.rs:93` loads `template_strategy_defaults.json` the same way. A grep for `bot_strategy_data|template_strategy_defaults` across `backend/tests/`, `parity/`, and `backend-rs/tests/` returns no freshness/generator test for either file, and there is no generator script for them under `scripts/`.
- **Contrast (the fixed instance):** the news catalog now has both a generator (`scripts/gen_news_static.py`) and a byte-identity freshness test (`backend/tests/test_gen_news_static.py`, both at `bf04ef75b`); the precision table has a loud drift test (`backend-rs/src/precision_table.rs:1-9`).
- **Why it matters:** Strategy defaults and parameter bounds are exactly the kind of Python-side data that changes in ordinary feature work; nothing fails when it does, so the Rust-served bot/template routes will silently serve stale defaults — the PR #76/#84 incident shape. **UNVERIFIED:** whether the two JSON files' contents have already drifted from current Python registry data (a full content diff was out of scope for this pass).
- **Fix direction:** Give both files the news treatment: a generator from the Python sources plus a byte-identity freshness test.

### R-7. File-size ratchet: 17 source files in `backend-rs/src` exceed the ~1,200-line cap; worst is 5.1×
- **Evidence (`wc -l`, `backend-rs/src` only, 151 files):** `routes/reports.rs` 6,125 · `routes/bots.rs` 4,953 · `routes/accounts.rs` 4,196 · `routes/positions.rs` 4,164 · `stream/checkpoint.rs` 2,950 · `exchange.rs` 2,540 · `routes/mfa.rs` 2,090 · `routes/admin.rs` 2,008 · `routes/system.rs` 2,005 · `routes/news.rs` 1,987 · `routes/auth_ext.rs` 1,982 · `stream/service.rs` 1,934 · `stream/pipeline.rs` 1,892 · `routes/account_portfolio.rs` 1,811, plus 3 more over 1,200 (17 total over cap).
- **Why it matters:** The cap exists so a port file stays reviewable against its Python counterpart; at 6,125 lines, `reports.rs` alone holds the waterfall, schedule timing, goals, expenses, snapshots, and PDF paths, which is how the R-1/R-2 drift hid in plain sight. (The `reports/sync_to_linked.rs` submodule split at 815 lines shows the decomposition pattern already in use.)
- **Fix direction:** Split the worst offenders along their existing section banners (waterfall, schedules, snapshots) into submodules, as was done for `sync_to_linked`.

## Low

### R-8. F2(a): Rust partial-coverage percentages are not capped at 99.9 and can display a rounded-up 100.0%
- **Evidence (Rust):** `backend-rs/src/routes/reports.rs:1070` — `py_round(dynamic_reserved / cap_req * 100.0, 1)` uncapped for a `partial` savings target; same shape for the income-fallback partial at `reports.rs:1089-1092`.
- **Evidence (Python):** `backend/app/services/expense_service.py:664` and `:686` — `min(round(..., 1), 99.9)` with the F2(a) comment "a gapped target never displays a rounded-up 100.0%".
- **Why it matters:** A target can render as "partial, 100.0%" from Rust and "partial, 99.9%" from Python — a small but user-visible contradiction in a financial report.
- **Fix direction:** Apply the same 99.9 cap at both Rust partial sites.

### R-9. `expect("validated")` panic-on-invariant is pervasive on request paths
- **Evidence:** Production (non-test) `.expect(` counts: `routes/reports.rs` 134, `routes/bots.rs` 82, `routes/positions.rs` 68, `routes/chat.rs` 32, `routes/admin.rs` 30 — overwhelmingly `field.expect("validated")` after an `Errors::finish()?` gate (e.g. `reports.rs:3102`, `bots.rs:1611-1618`, `positions.rs:55`).
- **Verified sound today:** the contract holds — `backend-rs/src/jbody.rs:50-56` (`Errors::finish` returns `Err` iff any error was recorded, and the field extractors return `Some` exactly when they recorded none).
- **Why it matters:** The safety is an unwritten cross-function contract, not a type. Any future extractor that returns `None` without recording an error turns a 422 into a handler panic (and Rust has no panic-catching response layer — see R-10), on financial routes.
- **Fix direction:** Encode the post-validation state in the type (a `Validated<T>` wrapper) or convert the remaining `expect`s to `ApiError` returns.

### R-10. Bundled-JSON `panic!` inside `LazyLock` initializers on request paths
- **Evidence:** `backend-rs/src/routes/analytics.rs:47-52` (`panic!("bundled strategy definitions corrupt")`), `backend-rs/src/routes/bots.rs:155-160` (`panic!("bundled bot strategy data corrupt")`), `backend-rs/src/routes/templates.rs:93-97` (same pattern). No `CatchPanic`/panic-recovery layer exists in `backend-rs/src/lib.rs` or `backend-rs/src/main.rs` (grep: no matches).
- **Why it matters:** A corrupt bundled file would not fail at startup; it would panic on the first request to those routes, per request, with no structured 500 — fail-fast at the wrong boundary. Probability is low (files are compile-time `include_str!`), impact is a hard-to-diagnose outage of the bots/templates/strategies routes.
- **Fix direction:** Parse the bundled JSON once at startup and refuse to boot on failure, or fall back to an `ApiError` instead of `panic!`.

### R-11. Security headers: committee observation is NOT confirmed for the main Rust API — one genuine exception (trader health router)
- **Python sets:** `backend/app/main.py:161-166` — `SECURITY_HEADERS = {X-Content-Type-Options: nosniff, X-Frame-Options: DENY, Referrer-Policy: strict-origin-when-cross-origin}`, applied by `SecurityHeadersMiddleware` on every response.
- **Rust sets the same three, on the whole API router:** `backend-rs/src/routes/mod.rs:132-136` (`SECURITY_HEADERS` constant, identical names/values), applied by the `security_headers` middleware layered over the entire merged router at `mod.rs:105`, including the 404/405 fallbacks (`mod.rs:117-130`). The production nginx config relies on the app for these on `/api/` (`deployment/rust/nginx-zenithgrid-fedora.conf:40-50`: the `/api/` location sets no `add_header` of its own and the server-level block sets only HSTS/Permissions-Policy/CSP) — and the Rust middleware does provide them. **The committee observation appears stale for all `routes::router()` routes.**
- **Exception (the actual finding):** `backend-rs/src/trader_runtime.rs:290-297` — `trader_health_router` serves `GET /health` with no header layer at all. Exposure is limited: the trader binary binds `127.0.0.1:8201` by default (`backend-rs/src/bin/zenith_trader.rs:57-61`) and no nginx location proxies it in `deployment/rust/nginx-zenithgrid-fedora.conf`. Severity low, informational.
- **Fix direction:** Either layer `security_headers` onto the health router for uniformity, or record it as a deliberate loopback-only exception.

### R-12. Rust registers reports handlers that production never routes to it (pinned to Python) — dead-in-prod code sharing live code paths
- **Evidence:** `parity/route_ledger.json:3183` (`GET /api/reports/goals`: `rust: false, pinned: true`) and `:3353` (`GET /api/reports/schedules`: `rust: false, pinned: true`); the nginx map is generated from this ledger (`deployment/rust/nginx-zenithgrid-fedora.conf:10-14`), and `backend-rs/src/routes/mod.rs:108-115` documents that nginx never forwards unported prefixes to Rust. Yet `backend-rs/src/routes/reports.rs` registers and maintains full goal/schedule handlers (router merges `reports::router()` unconditionally, `mod.rs:80`).
- **Why it matters:** Not a user-facing defect — the pinning is deliberate (ledger tests enforce it). The risk is maintenance illusion: reviewers and parity work may treat the Rust goal/schedule handlers as live, while the genuinely live surface is the expenses/trend routes that share the same 6,125-line file and the drifted waterfall (R-1/R-2).
- **Fix direction:** Annotate the pinned handlers in `reports.rs` as Python-pinned/not-production-routed, mirroring the ledger vocabulary.

---

## Checked and clean

- **News catalog (the known PR #76/#84 instance): FIXED and guarded.** `backend-rs/src/routes/news_static.rs` is a generated blob ("DO NOT EDIT", header cites the Python sources); at `bf04ef75b` the generator lives at `scripts/gen_news_static.py` and `backend/tests/test_gen_news_static.py` asserts byte-identity with the generator output plus field-by-field equality with `NEWS_CATEGORIES`, `NEWS_SOURCES`, `VIDEO_SOURCES`, `TTS_VOICES`, and `DEBT_CEILING_HISTORY`. (Test not run — findings-only pass; verified by reading.)
- **Security headers on the main Rust API:** present and identical to Python (see R-11). The one shared nuance: a public-rate-limit 429 short-circuits before the header layer in Rust (`backend-rs/src/lib.rs:52-55` outer layer; `backend-rs/src/public_rate_limit.rs:141-143`) — but Python has the identical ordering (`backend/app/middleware/public_rate_limit.py:65-72` returns the 429 from a middleware added after/outside `SecurityHeadersMiddleware`), so this is parity, not a Rust gap.
- **Product precision table:** generated snapshot with a loud drift test (`backend-rs/src/precision_table.rs:1-9`, `precision_table_matches_python_seed`); unknown products fall back to ported `product_precision.py` rules. No drift pattern found.
- **Soft-ceiling / sizing math:** `backend-rs/src/engine/signal/soft_ceiling.rs:1-19` is an explicit port of `soft_ceiling_config.py` + `calculate_soft_ceiling`, reuses `sizing::get_total_multiplier` instead of duplicating it, and is pinned by golden tests (`tests/golden_signal_buy.rs` against `parity/golden/signal_buy.json`). No divergence found in the constants read.
- **Default expense categories:** Rust's hand-duplicated list (`reports.rs:4675-4689`) is currently identical, name-for-name and in order, to Python's `DEFAULT_EXPENSE_CATEGORIES` (`expense_service.py:25-29`). It has no freshness test, so it is a (small) standing drift risk, but no current divergence — noted here rather than as a finding.
- **Error swallowing on financial paths:** the conspicuous `.ok()` discards are documented Python-parity degradations, not silent Rust inventions — e.g. `backend-rs/src/routes/accounts.rs:1245` (product catalog for the aggregate route; the surrounding comment at `:1230-1244` documents mirroring Python's `_safe_call` semantics, failures cache nothing) and `backend-rs/src/routes/market_data.rs:218` (per-product price `.ok()` inside the batch-prices port). The reports waterfall itself propagates normalization errors as 500s rather than fabricating 0.0 (`reports.rs:808-818`, with an explicit comment to that effect).
- **Account scoping in reports:** Rust report queries are user-scoped with membership checks (`reports.rs:2673`, `:2702`, `:2912` — owner-or-member account resolution and `user_id = $1 AND ($2 IS NULL OR account_id = $2)`). No missing-`account_id` financial query was found in the sections read.
- **Route ledger hygiene:** the ledger is machine-checked against the Python route table and the nginx map (`parity/test_ledger.py:28-46,129-144` — every ported route needs a parity scenario, committed ledger must be current, no Python route may disappear). A naive text extraction of axum `.route(...)` calls vs the ledger produced apparent mismatches, but the extraction cannot see chained `get(...).post(...).delete(...)` MethodRouters, so that result is **UNVERIFIED** and no dead-route finding is claimed from it beyond R-12.
- **Date/time `unwrap()`s in reports:** the dozens of `.unwrap()`s in `reports.rs` are on provably-infallible constructions (`and_hms_opt(0,0,0)`, `with_day(1)`, `date()` round-trips), mirroring Python's non-optional datetime construction — not user-input-reachable panics.

## Method / limits

Read-only greps and file reads against the local clone; no tests were run and no live endpoints were probed, so runtime behaviour (e.g. actual response headers in production) is asserted from code and committed config only. The F1–F7 comparison is against the Python code at the same revision, which already contains the Phase 1 fixes (commit `d9bd35db8`).
