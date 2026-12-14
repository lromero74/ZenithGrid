<!-- Read-only analysis by a Sonnet worker, 2026-12-14, reviewed by the orchestrator. Live measurement was not possible from the analysis; items marked HYPOTHESIS need timing logs (fix P0) to confirm. -->

# GET /api/accounts/{id}/portfolio latency for DEX account 2 (Python path)

Analyst: read-only worker. Worktree read: `.claude/worktrees/v5` at `89d92ac60` (feature/v5).
All paths below are relative to that worktree. No network call, no server, no cargo, no edit was made.
Legend: VERIFIED-BY-CODE = I read the lines cited. HYPOTHESIS = consistent with code, magnitude needs a measurement.

Version caveat: `backend/requirements.txt:25` pins `web3==8.0.0`. The only web3 on this Mac
(`/Users/louis/RomeroTechSolutions/zenith-grid/backend/venv`) is 7.6.0. Every web3 number below (30 s timeout,
5 retries, 0.125 s backoff) is read from 7.6.0 and is UNVERIFIED for 8.0.0 on the prod host.

---------------------------------------------------------------------------------------------------

## 1. Summary (ranked)

1. VERIFIED-BY-CODE: `get_dex_portfolio` has NO result cache and no single-flight. Every call, from every caller, runs the whole
   pipeline cold (RPC + CoinGecko + Coinbase). The "25 s cache" in the CEX path does not exist for DEX; `force_fresh` is ignored.
2. VERIFIED-BY-CODE (structure; magnitude HYPOTHESIS): the on-chain leg is a strictly serial loop over the 12 hardcoded chain-1 tokens
   (`dex_wallet_service.py:388-396`): per token 3 sync `eth_call`s (balanceOf, decimals, symbol; run in the default thread pool, `:326-338`)
   plus `asyncio.sleep(0.2)`. That is 13 serial RPC round trips plus 2.4 s of pure sleeping, so a floor of about `13*r + 2.4 s` (r = RPC latency per call).
3. VERIFIED-BY-CODE (structure; magnitude HYPOTHESIS): the price leg is a serial CoinGecko request per HELD token with a
   0.5 s sleep after each (`:224-253`), 10 s timeout each, no retry. The missing-price token (GALA v1, `0x15D4...`) is
   NEVER negative-cached (`:241-242`), so it costs one extra CoinGecko round trip on every call. A 429 does `break` (`:243-245`)
   and the remaining tokens silently get price 0 (cUSDC has no fallback, `:481-496`).
4. VERIFIED-BY-CODE: web3's HTTP defaults make the tail unbounded relative to any UI limit: 30 s timeout per request, 5 attempts
   on timeout/HTTP error with 0.125*2^i back-off (1.875 s per failing call), `eth_call` and `eth_getBalance` are in the retry allowlist.
   One RPC provider hiccup = 2.4 s per token (fast 429s) up to 152 s per token (hangs). The ~35 s "under load" sample fits the 429 case (section 3 E).
5. VERIFIED-BY-CODE: two independent UI callers hit the same slow function for a selected DEX account: the global header
   `account-value-summary` (falls to `get_portfolio_for_account`, `account_value_summary_service.py:104-105`, 60 s poll) and the
   portfolio query (Portfolio / Bots / Charts pages). Each runs the full pipeline concurrently; only the CoinGecko price cache (60 s) is shared.
6. HYPOTHESIS: the 26.7 -> 13.7 -> 11.1 s pattern is what the code produces if call 1 had cold prices and calls 2-3 fell inside the 60 s
   price TTL: the ~11 s floor is then the serial RPC loop (about r = 0.6 s/call) and the ~13-15 s delta is CoinGecko for the cached tokens.
   Needs the timing log in section 5 to confirm.
7. NOT SUPPORTED by code: lock contention with the trader loop or the stream. The route runs in the `web` process (:8100, one uvicorn
   worker, `deployment/fedora/run-web.sh:9`), the trader is a separate process (:8101). The route's only shared resources are the
   web process default thread pool, one web write-pool DB connection (held idle-in-transaction for the whole request), the Coinbase public-request pacing
   (cold ETH/BTC price only), and the host's CoinGecko IP rate limit (also used by delist-risk, season, market-metrics).
8. UI effect: Portfolio page shows a spinner for the full duration on first load/refocus (live flavour: `staleTime 0`, refetch on
   mount and window focus); the route's `authFetch` has NO client timeout (the 45 s limit is the axios instance only, see 2.5). Rust's delegate caps at 60 s and returns 502 beyond that.

---------------------------------------------------------------------------------------------------

## 2. Traced call graph (file:line)

### 2.1 Entry

- `nginx` -> Rust :8200 route `GET /api/accounts/{account_id}/portfolio`
  `backend-rs/src/routes/account_portfolio.rs:71-157`. Does a DB access check (`:98-110`), paper -> Rust (`:119`), then
  `if account.account_type != "cex"` -> `delegate_to_python(...)` (`:131-135`). No cache is consulted before delegating (the Rust
  25 s/120 s cache is only on the Coinbase CEX path, `:143-151`).
- `backend-rs/src/delegate.rs:97-155`: reqwest POST-through to `http://127.0.0.1:8100`, per-request timeout 60 s
  (`:41`, `:124-127`), transport/timeout -> 502 (`:129-134`). No retry.
- Python: `backend/app/accounts_routers/accounts_query_router.py:445-473` `get_account_portfolio` -> `get_portfolio_for_account` (`:461`).
  `portfolio_aggregate_service` is NOT on this path (it serves the user-level `/api/account/portfolio`, CEX-only, `portfolio_aggregate_service.py:280-330`).
- `backend/app/services/account/account_service.py:173-212`: one `select(Account)` (`:188`) -> `account.type != "cex"` ->
  `get_dex_portfolio(account, db, get_coinbase_for_account)` (`:212`). The `db` session stays open (and its connection checked out) until the request ends.

### 2.2 `get_dex_portfolio` (`backend/app/services/portfolio_fetch_service.py:148-226`)

Phase A, Coinbase prices for ETH/BTC (`:164-189`):
- select a CEX account of the same user, `order_by(is_default desc, created_at).limit(1)` (`:167-175`). The `limit(1)` happens BEFORE the
  credential check (`:177`); if that first row has no keys (e.g. a paper/default account) -> `ValueError` -> prices silently set to 0.0 (`:183-189`).
- `get_coinbase_for_account` (`exchange_service.py:78-116`) builds a NEW `CoinbaseClient` per call (decrypts keys, no client cache).
- `get_current_price("ETH-USD")` and `get_btc_usd_price()` (`coinbase_unified_client.py:299-336`) -> CDP path ->
  `public_endpoints.get_current_price` (`public_endpoints.py:292-338`): `api_cache.get_or_fetch("price_ETH-USD", ..., PRICE_CACHE_TTL=60)`
  (`constants.py:125`). Cold: one paced public request each (`public_market_data.py:59` 0.2 s pacing; a 429 sleeps
  `PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS = 60` at `:875`). Warm: about 0 ms.

Phase B, wallet balances (`:192-197`) -> `dex_wallet_service.get_wallet_portfolio` (`dex_wallet_service.py:356-414`):
- `get_native_balance` (`:286-306`): 1 `eth_getBalance` via `run_in_executor(None, ...)` (default pool).
- token loop `for symbol, addr in tokens.items()` (`:388`), `tokens = TOKEN_ADDRESSES[1]` = 12 entries (`:98-111`: WETH, USDC, USDT, DAI, WBTC,
  LINK, UNI, AAVE, cUSDC, GALA, GALAv1, MANA). Per token, sequentially:
  `get_token_balance` (`:308-354`) runs 3 `eth_call`s concurrently in the executor (`:326-338`, gather), and then `await asyncio.sleep(0.2)` (`:394`).
  Zero-balance tokens still pay all three calls (decimals/symbol are fetched before the `raw_balance == 0` test, `:336-341`).
- Errors are swallowed: any exception in `get_token_balance` returns `None` (`:352-354`), indistinguishable from a zero balance. A failed token is silently missing from the response.
- Web3: `Web3(Web3.HTTPProvider(url))` with no `request_kwargs`, no retry config (`:271`). URL precedence rpc_url > `settings.ethereum_rpc_url` > publicnode (`:262-267`).
  In web3 7.6.0 (venv): `DEFAULT_HTTP_TIMEOUT = 30.0` (`web3/_utils/http.py:1`), `ExceptionRetryConfiguration(retries=5, backoff_factor=0.125)`
  with errors `(ConnectionError, requests.HTTPError, requests.Timeout)` (`web3/providers/rpc/rpc.py` `exception_retry_configuration`,
  `_make_request`; `rpc/utils.py`), `eth_call` and `eth_getBalance` allowlisted. `requests.Session` objects are cached per (thread id, endpoint)
  (`web3/_utils/http_session_manager.py:62-70`), so each pool thread pays its own TCP/TLS handshake on first use.

Phase C, prices and formatting (`:203-207`) -> `format_portfolio_for_api` (`dex_wallet_service.py:416-540`):
- `fetch_token_prices(chain, held_addresses)` (`:446`, defined `:178-255`):
  - cache: module global `_price_cache` keyed by lowercase address only (no chain id), TTL 60 s (`:31-32`, check `:209-217`), timestamp = `now` taken
    BEFORE the loop (`:205`), so effective TTL shrinks by the time spent fetching. Only written when CoinGecko returns data (`:234-239`).
  - loop (`:224-253`): one GET per uncached address, `ClientTimeout(total=10)` (`:231`), no retry; HTTP 200 + empty body -> `logger.warning("No price data returned for {addr}")`
    (`:241-242`, this is the log line Louis saw; NOT cached); 429 -> `break` (`:243-245`); other status/exception -> log and continue; and always `await asyncio.sleep(0.5)` (`:253`).
  - docstring `:185` says "free tier only allows 1 token per request, so sequential". UNVERIFIED (I did not read CoinGecko docs: not allowed to call price APIs).
- Valuation fallbacks (`:478-496`): CoinGecko price > 0, else USDC/USDT/DAI -> 1.0, WETH -> eth price, WBTC -> btc price, else `token_usd = 0`.
  cUSDC, GALA, MANA, LINK, UNI, AAVE are valued at 0 whenever the CoinGecko leg fails or is rate-limited. The portfolio total therefore flaps with CoinGecko health.
- `DEPRECATED_TOKENS` (`:62-69`) marks GALA v1 `0x15D4...` as deprecated, "show $0", yet the code still calls CoinGecko for it on every request.

### 2.3 Other callers of the same function

- `GET /api/accounts/{id}/account-value-summary` -> `get_account_value_summary` (`account_value_summary_service.py:39-118`): DEX goes through the `else` branch
  (`:104-105`) = full `get_dex_portfolio`; result cached under `account_value_summary_{account_id}` for 60 s (`:30`, `:35`, `:117`) with `api_cache.get` then compute
  (no single-flight, so concurrent misses each run the full pipeline). Frontend: `App.tsx:122`, `Dashboard.tsx:63`, `useAccountValueSummary.ts:13-24` (60 s poll, axios 45 s).
- Daily snapshot job `account_snapshot_service.py:169-171` (`get_dex_portfolio`) and tests only.

### 2.4 Caches, keys, TTLs (answer to "is there a per-account cache")

| Cache | Key | Includes account_id | TTL | Used by DEX portfolio route? |
|---|---|---|---|---|
| `api_cache` `portfolio_acct_{id}` | account id | yes | 25 s | NO (CEX only, `portfolio_fetch_service.py:39-55,143`) |
| `portfolio_cache` (disk) `acct_{id}` | account id | yes | 120 s max age (`cache.py:278`) | NO (CEX only) |
| `_price_cache` (dex_wallet_service) | token address (lowercase) | n/a (market data, not account data) | 60 s from fetch START | yes, but only positive hits; no chain id in key; no negative entries |
| `api_cache` `account_value_summary_{id}` | account id | yes | 60 s | only the header summary route, not the portfolio route |
| Coinbase `price_ETH-USD`, `price_BTC-USD` | product | n/a | 60 s | yes (Phase A) |

Cold-cache cost for the portfolio route is therefore the cost of EVERY call (no result cache). It is populated by nothing but the price cache.

### 2.5 What the UI does with the route

- Hook `frontend/src/hooks/useAccountPortfolio.ts:15-53`: `authFetch('/api/accounts/{id}/portfolio[?force_fresh=true]')`; poll every 60 s (`:37`).
  `authFetch` (`frontend/src/services/api/client.ts:122-170`) is plain `fetch` with NO AbortSignal/timeout. The 45 s limit is `client.ts:5` (axios `api`), which covers
  `account-value-summary` but NOT this route. Hence the real ceilings are Rust's 60 s delegate (`delegate.rs:41`), nginx `proxy_read_timeout 300s`
  (`deployment/rust/nginx-zenithgrid-fedora.conf:47`), and Cloudflare's own edge limit (external knowledge, ~100 s, not verified here).
- Consumers: `Portfolio.tsx:76-79` (`{ live: true }`: `staleTime 0`, `refetchOnMount`, `refetchOnWindowFocus`, so every tab refocus triggers a full 11-27 s fetch; only `isLoading`
  spinner until the first success, `Portfolio.tsx:241` error path), `useBotsData.ts:35` and `useChartsData.ts:35` (non-live flavour, 60 s poll, `staleTime 30 s`).
  The hook comment says the non-live flavour is the "cheap cached" one; for DEX it is not cheap (no backend cache).
- React Query default `retry: 1` (`main.tsx:19`): a failed/502 fetch is retried once, i.e. a second slow request.
- DB: the `get_db` session (`database.py:288-290`) autobegins on the first `select` (`account_service.py:188`) and holds a pool connection for the whole 10-38 s
  (`expire_on_commit=False`, `database.py:72`; `idle_in_transaction_session_timeout` is 15 min, `database.py:23`, so nothing kills it). Web write pool is about 17 connections at pg_max=100 (`server_resources.py:25-30,162-166`).

---------------------------------------------------------------------------------------------------

## 3. Arithmetic: where 10-38 s comes from

Definitions (all constants from the code above):
- `r` = wall time of one RPC step per token (the 3 parallel `eth_call`s resolve together, about one round trip + node time + possible new TLS handshake). Native balance = 1 more step.
- Tokens on chain 1 = 12 (`dex_wallet_service.py:98-111`); fixed sleeps = 12 x 0.2 = 2.4 s.
- `H` = held (non-zero) tokens whose price is not in the 60 s cache. GALA v1 is always in `H` (never cached). `c` = CoinGecko round trip. Sleep 0.5 s after each.
- `K` = Coinbase leg (0 warm; about 0.2-1 s cold; +60 s if a public 429 cooldown hits, `public_market_data.py:866-875`).

Formula (healthy path):  `T = K + (13 r + 2.4) + H (c + 0.5) + about 0.1`

| Scenario | r | H, c | RPC leg | Price leg | Total |
|---|---|---|---|---|---|
| A fast RPC, cold prices | 0.15 | H=4, c=0.7 | 4.4 s | 4.8 s | about 9 s |
| A' same, prices warm (only GALA v1) | 0.15 | H=1, c=0.7 | 4.4 s | 1.2 s | about 6 s |
| B mid | 0.45 | H=4, c=1.0 | 8.3 s | 6.0 s | about 14.5 s (matches 13.7) |
| B' mid RPC, warm prices | 0.60 | H=1, c=1.0 | 10.2 s | 1.5 s | about 11.8 s (matches 11.1) |
| C slow RPC / slow CoinGecko | 0.9 | H=4, c=1.5 | 14.1 s | 8.0 s | about 22 s |
| D = B + one CoinGecko 10 s timeout | 0.45 | H=4, one c=10 | 8.3 s | 15.5 s | about 24 s (compare 26.7) |
| E RPC returns fast HTTP 429/5xx, back-off | per call 5 attempts x 0.1 s + (0.125+0.25+0.5+1.0 = 1.875 s) = about 2.4 s | | 13 x 2.4 + 2.4 = about 34 s (and affected tokens are DROPPED, `:352-354`) | + H(c+0.5) about 6 s | about 35-40 s (matches the ~35 s "under load") |
| F RPC hangs (timeout) | 5 x 30 s + 1.875 = 152 s per failing step | | up to 13 x 152 s = about 1,980 s theoretical | | Rust cuts at 60 s -> 502; browser fetch has no limit |

Reading of the three consecutive samples (26.7, 13.7, 11.1): consistent with scenario B (cold prices) followed by B' (warm prices), i.e. a RPC floor of about 10-11 s
(r about 0.6 s) and a CoinGecko increment of 13-15 s when the price cache is cold. If the three calls were NOT within 60 s of each other this decomposition is wrong. HYPOTHESIS.

How one missing-price token costs: GALA v1 returns HTTP 200 `{}` -> one GET (about c, up to 10 s timeout), `logger.warning`, no cache write, then `sleep(0.5)`. Zero retries.
Cost per request = about c + 0.5 s (0.6-2 s typical, 10.5 s worst), repeated on every call forever. Negative-cached for: 0 s.

Steady-state poll interaction: header summary TTL = 60 s = poll interval, price TTL = 60 s measured from the START of the price phase (`:205`);
the two pollers and the page poll land at about the TTL boundary, so poll-driven calls are frequently price-cold. HYPOTHESIS (depends on exact poll phase).

Thread pool: `run_in_executor(None, ...)` uses the loop's default executor (min(32, cpu+4) threads; 3 per token step). Cancelled gathers do not stop the threads
(a failing token leaves up to 2 siblings running for their own timeout). The same default pool serves `portfolio_cache.get/save` via `asyncio.to_thread` (`cache.py:290,320`) for every CEX
portfolio request, so a degraded RPC can slow unrelated routes. HYPOTHESIS (needs pool depth measurement).

---------------------------------------------------------------------------------------------------

## 4. Proposed fixes, in priority order

Rules honored: account_id in every account-data cache key (rule 12, section 4.1 key design); price/market caches are shared by design (token prices are not
account data); one authoritative implementation per calc (rule 13: no second valuation path, change `format_portfolio_for_api`/`fetch_token_prices` in place); symbol registry checked
(`_fetch_dex_portfolio_live`, `_dex_cache_key` are free; `get_eth_usd_price` / `get_btc_usd_price` already exist in `public_endpoints.py:346/341`, reuse them; no `gather_bounded`
exists, so inline `asyncio.Semaphore` like `transfer_sync_service.py:142`); test first.

### P0 (ships with P1, tiny): timing log so before/after is measured
File: `portfolio_fetch_service.py::get_dex_portfolio`, `dex_wallet_service.py::{get_wallet_portfolio,fetch_token_prices}`. One INFO line per request with `time.monotonic()` phase
durations: `account_id`, `coinbase_ms`, `rpc_ms`, `rpc_nonzero`, `rpc_failed`, `prices_ms`, `cg_requests`, `cg_status_counts`, `cache_hits`. Never log wallet or rpc_url.
Test: `caplog` assertion that one line is emitted, contains `account_id`, and does not contain the wallet/rpc strings.

### P1 (biggest user-visible win): result cache + single-flight + stale-while-revalidate for the DEX portfolio
Files/functions: `portfolio_fetch_service.py::get_dex_portfolio` (split into a thin DB part and a pure-network `_fetch_dex_portfolio_live(chain_id, wallet, rpc_url, account_id, name)`),
reuse `api_cache.get_or_fetch` (`cache.py:130`, single-flight) and `portfolio_cache` (`cache.py:260`). `account_value_summary_service.py` needs no code change, it calls the same function and benefits.
- Key: `portfolio_dex_acct_{account.id}:{chain_id}:{wallet_lower}:{sha256(rpc_url)[:8]}` (self-invalidating when the wallet/chain/RPC is edited; essential because
  `PUT/DELETE /api/accounts/{id}` is Rust-owned in the ledger (`backend-rs/src/routes/accounts.rs:56-58`) and cannot clear Python's in-memory cache). Never put the raw `rpc_url` in a key or log: it can carry a provider API key.
  Disk key `dex_acct_{id}` (not `acct_{id}`, so Rust's CEX disk reader `account_portfolio.rs:147` can never read it); store the fingerprint inside the payload and verify on read.
- TTL: 30 s in memory; stale-while-revalidate window 5-10 min (balances/prices on a DEX wallet move slowly; return the cached payload with `as_of` + `is_stale`, refresh in one background task).
  `force_fresh=true` should bypass the cache but still go through single-flight and the deadline (P4). Decision for Louis: acceptable staleness for the "live" Portfolio page.
- The fetch function must not capture the request `db` session (the shielded fetch can outlive the request, `cache.py:161-166`): pass primitives. This depends on P5 (public ETH/BTC price).
- Background refresh task: keep a strong reference (pattern in `cache.py:__init__` `_background_tasks`), log and swallow exceptions, one in flight per key.
Tests (new `backend/tests/services/test_dex_portfolio_cache.py`):
 1. second call within TTL performs zero RPC/CoinGecko calls (fake dex service with call counters);
 2. 10 concurrent cold calls -> exactly 1 live fetch (single-flight);
 3. SWR: stale entry returned immediately while exactly one refresh runs; refresh failure keeps the stale entry and does not raise;
 4. NO BLEED (rule 12): DEX account A (user U, wallet WA), DEX account B (same user, wallet WB), DEX account C (other user, wallet WC) with a fake client returning wallet-specific holdings:
    each response carries its own `account_id`/`wallet_address`/holdings; after changing A's `wallet_address` the next call is a miss (new key) and never returns WA's payload;
    the account-value-summary route for A never returns B's totals;
 5. a slow fake client (`await asyncio.sleep(2)` per call, fake clock) -> first call slow, second call under 50 ms.
Risk: stale value shown up to TTL+window (mitigated by `as_of`/`is_stale`); cache poisoning by a partial result (P4 must not cache a result flagged partial, or cache it for a very short TTL).
Rust: none needed; Rust delegates non-CEX accounts verbatim (`account_portfolio.rs:131-135`, `delegate.rs:97-155`), added JSON fields (`as_of`, `is_stale`) pass through. Parity suite has no DEX case by design (`parity/test_account_portfolio_ro.py:128`).

### P2: make the RPC leg parallel, bounded and cheaper
File: `dex_wallet_service.py::{get_wallet_portfolio,get_token_balance}` (and static metadata in `TOKEN_ADDRESSES` consumers).
- Phase 1: `balanceOf` only, for all tokens, with `asyncio.gather` under `asyncio.Semaphore(6)` (keep below the default executor size; do not fan out 36 calls at once, public RPCs rate-limit).
- Phase 2: `decimals`/`symbol` only for non-zero balances, or take them from a static metadata table (these 12 tokens are known; do not trust on-chain `symbol()` for display).
  Expected calls per request: 37 -> 13 + 2 x (non-zero tokens).
- Drop the unconditional `asyncio.sleep(0.2)` (replace with the semaphore; keep a small jitter only if the provider needs it).
- Surface failures: return `(balance | None, errors)`; on RPC failure mark the portfolio `partial=True` with the failed symbols, never treat a failure as a zero balance (`:352-354` today). Fail-fast principle.
Expected effect: RPC leg from `13 r + 2.4` to about `3 r` (about 1.5-3 s at r 0.5).
Tests: fake `get_token_balance` with `await asyncio.sleep(0.2)` x 12 -> total below 1.0 s and max in-flight <= 6; zero-balance tokens trigger no decimals/symbol calls; an exception in 1 of 12 tokens yields `partial=True` plus the other 11 tokens (not a silent drop).
Note: `backend/tests/services/test_dex_wallet_service.py:261` patches the whole `asyncio` module inside `dex_wallet_service`; it must be rewritten to patch only `asyncio.sleep`, or `gather`/`Semaphore` become MagicMocks.
Optional P2b (bigger, separate task): Multicall3 `aggregate3` for all 12 balances + native in ONE `eth_call` (about 1-2 RTT total). Needs ABI + address verification per chain (UNVERIFIED here) and a fake-RPC test.

### P3: price leg: stop paying for known-dead tokens, negative cache, bounded concurrency, 429 handling, last-known price
File: `dex_wallet_service.py::{fetch_token_prices,format_portfolio_for_api}`.
- Skip CoinGecko entirely for addresses in `DEPRECATED_TOKENS` (price is defined as 0, `:62-69`). Saves one request per call, deterministically.
- Negative cache: on HTTP 200 with empty data store `(None, now)` for e.g. 1 h (compare `NEGATIVE_CACHE_TTL = 300`, `constants.py:126`); key `(chain_id, address)` (today address only, `:31`).
- Run the uncached lookups concurrently with `Semaphore(2)` and a total deadline (e.g. 6 s), timeout 4 s per request (today 10 s each, serial, plus 0.5 s sleep each). Keep it polite to the free API (keyless, shared host IP with delist-risk/season/market-metrics, `coingecko_supply.py:22`, `season_detector.py:201,254`).
- On 429: set a module cooldown (e.g. 60-120 s) during which no CoinGecko call is made and the LAST KNOWN price (kept up to e.g. 24 h, flagged `price_stale`) is used instead of 0. Today a 429 turns cUSDC/GALA/MANA/LINK/UNI/AAVE into $0 and the total flaps.
- Option for Louis (policy decision): price tokens that have a Coinbase USD product via the cached bulk path `bulk_prices_for_products` (`public_endpoints.py:237-282`, already used for paper accounts, `paper_valuation_service.py:35-60`), keyed by an explicit address -> product table (NOT on-chain `symbol()`, and NOT for GALA v1), CoinGecko only for the rest (cUSDC). Removes most CoinGecko traffic. Needs a decision on source of truth for DEX token prices (rule 13).
Tests: 429 on the first request -> later requests in the cooldown make no HTTP call and return the stale price with `price_stale`, not 0; empty `{}` -> second call within TTL makes no HTTP call for that token, after TTL one call; deprecated token -> never an HTTP call; 4 uncached tokens with a fake session whose `get` sleeps 1 s -> wall about 2 s at concurrency 2 (not 4.5 s); a hung session -> returns inside the deadline.

### P4: bounded timeouts and an overall deadline (stop the unbounded tail)
Files: `dex_wallet_service.py::_get_web3`, `get_wallet_portfolio`; `portfolio_fetch_service.py::get_dex_portfolio`.
- `Web3.HTTPProvider(url, request_kwargs={"timeout": 5}, exception_retry_configuration=ExceptionRetryConfiguration(errors=(ConnectionError, HTTPError, Timeout), retries=2, backoff_factor=0.1))`
  (API shape read from web3 7.6.0; MUST be re-checked against 8.0.0). Worst case per failing call drops from 152 s to about 10 s.
- Wrap the live fetch in `asyncio.wait_for(..., 15)`; on timeout return what has been gathered with `partial=True` (never cache a partial for long).
Tests: fake provider that hangs -> `get_wallet_portfolio` returns within the deadline with `partial=True`; assert the provider is constructed with the timeout/retry kwargs (unit test on `_get_web3`).
Risk: shorter timeouts raise the partial rate on a slow public RPC; P1 (stale value) hides that from the UI.

### P5: release the DB connection before network I/O; stop depending on a CEX account for public prices
Files: `account_service.py::get_portfolio_for_account` and `portfolio_fetch_service.py::get_dex_portfolio`.
- After reading the account row (and any other DB data), `await db.commit()` (read-only, `expire_on_commit=False`) so the connection returns to the pool before the 10-38 s of I/O. Test: assert the session is not in a transaction before the fake network call.
- Replace the CEX-account lookup + new client + decrypt (`:164-189`) with `public_endpoints.get_eth_usd_price()/get_btc_usd_price()` (`:346/341`, cached 60 s, no credentials). Removes the `limit(1)`-before-credentials bug that can silently price ETH at 0, and makes P1's fetch session-free.
Test: DEX account of a user whose first CEX account lacks keys still gets non-zero ETH price (fake public price).

### P6: also bound other DEX callers
`account_value_summary_service.py:104-105` (use the P1 cache; no extra code) and `account_snapshot_service.py:171` (daily; benefits automatically).
Collateral findings worth a ticket: web3/requests exception text can embed the RPC URL (provider API key) and is logged at `dex_wallet_service.py:305,353,406` and `portfolio_fetch_service.py:200` (HYPOTHESIS: only matters if account 2 uses a keyed `rpc_url`);
two token tables exist (`dex_constants.py:14-20` vs `dex_wallet_service.py:97-128`) which is a rule-13 drift risk.

### Rust parity summary
Only Python changes are needed. Rust delegates every non-CEX account verbatim (`account_portfolio.rs:131-135`, `delegate.rs`), so no dual implementation exists to keep in step.
Do not give Rust a DEX path now (no EVM/alloy crate in `backend-rs/Cargo.toml`, no DEX parity case, `parity/test_account_portfolio_ro.py:128`). If DEX ever moves to Rust, it must reproduce P1-P4 semantics and add a live parity case.
One Rust-adjacent fact: the 60 s delegate timeout (`delegate.rs:41`) is the effective ceiling for this route and returns 502; after P1-P4 it should never be reached.

---------------------------------------------------------------------------------------------------

## 5. What I could not determine, and the least intrusive measurements

Not determinable from code alone:
- Which tokens account 2 actually holds (H), its `chain_id` (assumed 1: cUSDC and GALA v1 addresses exist only in the chain-1 table), whether it has a custom `rpc_url` (keyed provider?) or uses `settings.ethereum_rpc_url`/publicnode.
- The real per-call RPC latency r and how often the RPC returns 429/5xx; CoinGecko latency c and 429 frequency from the prod host's IP.
- Whether prod runs web3 8.0.0 with the same timeout/retry defaults as 7.6.0.
- Default executor size on fedora and whether other work queues behind it; whether the web pool ever shows `idle in transaction` from this route.
- Poll phase between header summary and portfolio queries (price-cache hit rate in steady state).

Cheapest measurements (none calls an exchange, RPC or price API from the analysis; all are reads of data the system already produces):
1. Existing per-route percentiles: superuser `GET /api/performance/summary` (`system_router.py:272-277`, `performance_metrics.py`) gives p50/p95/max for `GET /api/accounts/{account_id}/portfolio` and `.../account-value-summary`. Also each response already has `Server-Timing: app;dur=` (`main.py:194-205`): read it in browser devtools for the 26.7/13.7/11.1 s calls.
2. Existing INFO/WARN logs for one request window (check `date` on the host first and only read entries newer than the request): `journalctl --user -u zenithgrid-web --since "<t0>"` filtered for
   `CoinGecko price for`, `Using cached price for`, `No price data returned`, `CoinGecko rate limit hit`, `Error fetching token`, `Error fetching price`. Timestamp gaps give `c`, the held token list (H), and the 429 rate. No code change.
3. nginx `$request_time` / `$upstream_response_time` for the route if the fedora log format has them (read-only).
4. Read-only SQL: `SELECT id, type, chain_id, (rpc_url IS NOT NULL) AS custom_rpc, is_active FROM trading.accounts WHERE id = 2;` (do not select `rpc_url` or the wallet) and
   `SELECT pid, state, now()-xact_start FROM pg_stat_activity WHERE application_name LIKE 'zenithgrid-web%' AND state='idle in transaction';` while a portfolio request is in flight (confirms the held connection).
5. The P0 timing log, then compare before/after.
6. Host facts: `python3 -c "import os;print(min(32, os.cpu_count()+4))"` and `pip show web3` inside the zenith-box venv (version check only).
