# Checkpoint linear-merge design (T-checkpoint-linear-merge)

Design only. No code changes in either language. This document scopes the
remaining work on the shared candle-checkpoint merge Lua
(`backend-rs/src/stream/save_history.lua`, byte-identical to the copy
embedded in `backend/app/market_stream/checkpoint.py` as
`_SAVE_HISTORY_LUA`; verified identical, 2451 bytes, at
`origin/main@0c2c16613`).

## 1. Current algorithm and its cost

Two scripts cover every save, tried in order per series:

1. `_SAVE_INCREMENTAL_LUA` (Python) / `save_incremental.lua` (Rust): O(1)
   fast path. Caller-computed expectations (shape 1-5, window hash in the
   `KEYS[2]..':h'` side key, head/tail probes) are verified server-side with
   at most four single-candle `LINDEX` probes; anything unverifiable answers
   `-1` with zero writes and the caller heals the series with one legacy
   full-send. Steady closes cost O(changed) writes: 1 RPUSH append, or 1 LSET
   amend/resend. This is pinned by
   `backend/tests/market_stream/test_checkpoint_write_amp.py` (per-save
   write counts must stay bounded in changed candles, never window size).
2. `save_history.lua` legacy full-send: the heal path and the path for every
   shape the incremental script declines (cold series, hash mismatch,
   corrupt rows, backfills, stale replays, trim-heavy catches).

The legacy script's cost per call, with N stored rows, M unique starts,
K incoming payloads:

- `LRANGE` the full window: O(N) transfer.
- `cjson.decode` every stored row: O(N) parses, even when nothing changed.
- hash-map accumulate plus `table.sort` of starts: O(M log M).
- write phase: positional fast path rewrites only changed slots
  (O(changed) `LSET` + O(new) `RPUSH` + possible `LTRIM`), otherwise
  `DEL` + O(M) `RPUSH` full rewrite.

So the read/parse/sort prefix is O(N + M log M) on **every** fallback call
while the writes are already bounded. The incident that motivated the amp
guard (full rewrite per close per series on two writers, ~83k RPUSH/s,
Valkey saturated) is fixed for writes; the remaining quadratic-shaped cost
is the merge prefix on the fallback path, paid per heal, per cold series,
and per declined shape.

## 2. Rejected snapshot: what it tried and why it stays unmerged

`origin/archive/save-history-linear-merge-20261026`, tip `5792b50e8`
("wip: snapshot uncommitted work at orchestrator handoff"). Relevant slice:
`save_history.lua` +89/-26, `checkpoint.py` -75, new
`checkpoint_lua.py` +134, scheduler/registry churn. **Do not merge it.**
Two independent reasons:

1. **Unilateral wire-contract break on a shared script.** The snapshot moves
   incoming payloads from `ARGV[4..]` semantics to a new layout where
   `ARGV[3]` is latest-only and payloads start at `ARGV[4]`
   (`for i = 4, #ARGV`, `incoming_count = #ARGV - 3`), while both live
   callers (Python `checkpoint.py` full-send builder, Rust
   `checkpoint.rs`) still send the legacy layout
   (`capacity, ttl, latest-payload, *history`). The snapshot rewires the
   Python caller to the new layout but touches no Rust file, so landing it
   would corrupt every Rust-initiated merge. Its own docstring claims
   "Shared Lua source for the Python and Rust checkpoint history writers"
   while only one writer was moved. Any redesign must keep the exact
   legacy ARGV layout (`ARGV[1]=capacity, ARGV[2]=ttl, ARGV[3]=latest,
   ARGV[4..]=history`) and the exact return contract (total unique
   starts) or move both writers in the same release.
2. **WIP scope bleed.** The snapshot bundles scheduler changes, registry
   churn, and migration-plan edits with the Lua change; none of that is
   reviewed, and the linear path was never differentially pinned against
   the legacy behavior on the stale/corrupt/duplicate axes below.

The snapshot's core idea (two-pointer merge over sorted-unique inputs,
fall back to map+sort otherwise) is sound and is retained in section 3.
Its stale handling is also accidentally safe (linear path gated on
`incoming_sorted_unique = not stale`, so stale writers always take the
legacy path) — the redesign below keeps that property explicitly rather
than implicitly.

## 3. Linear-merge approach (same wire contract)

Keep `save_history.lua`'s signature, ARGV layout, KEYS layout, and return
value byte-for-byte. Change only the merge interior:

1. Single decode pass over stored rows, recording `stored_starts[i]`
   (`false` for malformed) and a `stored_sorted_unique` flag (false on any
   non-number start, any duplicate, any `start <= prev`).
2. Single decode pass over incoming (`ARGV[3..]`, latest included exactly
   as today), recording `incoming_starts` and an `incoming_sorted_unique`
   flag (false on any non-number start, any `start <= prev tail`, or when
   `stale` is true — stale writers keep the legacy map path with stored
   wins and the `prior.s` pin, unchanged).
3. Both flags true: two-pointer merge over the two sorted-unique arrays
   into `starts[]`/`merged_raws[]`, O(N + K), no table sort, no hash map.
   Equal starts take the incoming raw (matches legacy non-stale
   overwrite); the latest slot takes `ARGV[3]` exactly as today.
4. Either flag false: current map + `table.sort` path, untouched.
5. Capacity trim (`first = max(1, total - capacity + 1)`) and the
   positional/incremental write phase below it, untouched.

Memory stays O(N + K) Lua arrays, identical order of magnitude to today's
O(M) map; the win is removing the O(M log M) sort and the map hashing on
the common sorted case, plus fewer per-row branches in the decode loop.
Expected steady-state fallback cost: O(N + K) reads/parses, O(changed)
writes — writes already bounded by the amp guard.

## 4. Invariants the implementation must preserve

- **Sorted-unique stored window.** List positions are strictly increasing
  in `candle.s`; no duplicate starts; every row decodes to a table with a
  numeric `s`. Anything else forces the legacy path (never a partial
  linear merge over unverified order).
- **Stale-writer rules.** `stale = prior.s > incoming_latest.s`: stored
  rows win over same-start incoming; `by_start[prior.s] = prior_raw` is
  pinned; the checkpoint key (`KEYS[1]`) is NOT updated. Stale writers
  never take the linear path.
- **Latest pin.** Non-stale merges always store `ARGV[3]` at
  `incoming_latest.s`, regardless of what the stored window or the
  history payloads claim for that start.
- **Dedup direction.** Stored duplicates resolve in list order per the
  legacy map (later row wins) — but duplicates force the legacy path, so
  the linear path never has to define this. Incoming duplicates likewise
  force the legacy path (later ARGV wins there, as today).
- **Capacity trim from the head.** Retain `starts[first..total]`,
  `first = max(1, total - capacity + 1)`; trim removes oldest-first.
- **Checkpoint key + TTL.** `KEYS[1]` set to `ARGV[3]` with EX ttl iff not
  stale; `EXPIRE KEYS[2] ttl` always; return value is the total unique
  starts (pre-trim `total`), as today.
- **Shared-bytes rule.** The Python-embedded copy and
  `backend-rs/src/stream/save_history.lua` must remain byte-identical;
  the parity check is a byte comparison, not a behavior one.

## 5. Differential test plan on one fixture set

One JSON fixture set drives both languages; both harnesses run the legacy
script and the candidate script over every vector and require byte-identical
end state (list bytes in order, checkpoint key bytes or absence, TTL
presence, integer return). Vectors (append, resend, amend, catch-up,
stale replay, backfill hole, trim at/below/above capacity, capacity 1,
empty store, corrupt row mid-list, duplicate stored starts, duplicate
incoming starts, unsorted stored, unsorted incoming, non-numeric `s`,
missing `s`, incoming latest older than tail but newer than prior,
multi-candle catch-up crossing the trim boundary):

- Python: extend `test_checkpoint_write_amp.py`'s frozen-`OLD_LUA`
  pattern — add a `NEW_LUA` loader reading the candidate file (never
  hand-pasted) and assert identical state plus write-count bounds
  (`del == 0` on steady shapes, `rpush`/`lset` bounded by changed
  candles) on a real `redis-server` via the existing
  `real_market_stream_redis` fixture (unix socket, never default :6379).
- Rust: extend `backend-rs/tests/checkpoint_incremental.rs` with a
  legacy-vs-candidate differential over the same fixture JSON (checked
  in under `parity/golden/` so both languages read one file), same
  byte-identity assertions.
- Fuzz (bounded, seeded): random small windows/capacities/incoming with
  injected corruption/duplication/staleness, e.g. 2000 cases, legacy vs
  candidate byte-identity. Deterministic seed checked in.
- Gate: the amp guard stays (writes bounded by changed candles); add a
  read-side assertion where measurable (no `DEL` on steady shapes,
  fallback rate exposed via the existing fallback-shape telemetry).

## 6. Go/no-go: measure first

The win is ONLY on the fallback path (heals, cold series, declined
shapes). Steady closes already take the O(1) incremental path in both
writers, so if fallbacks are rare and cheap, this redesign buys nothing
and must not be implemented — the trader has bigger CPU fish (known:
ORM eager loads, indicator recompute). Measure before approving
implementation, using hooks that already exist:

1. **Fallback share of saves.** Rust: `CheckpointFlushSummary.fallback /
   evals` per flush (plus `forced_heals`, the `shape_*` counters, and the
   `eval_usecs` health ring). Python: the `_divert_reasons` buckets
   (`short_history`, `tail_mismatch`, `no_desc`, `shape_none`,
   `prior_none`, `prior_none_by_shape`) plus shape stats. Read over a
   full trading day, not a quiet hour; report the fallback fraction of
   all series-saves and which buckets dominate.
2. **EVAL cost on history keys** (`{history_prefix}:{product}:{timeframe}`
   via `CandleCheckpointStore.history_key`). Limits of the existing
   hooks, stated plainly: Rust `eval_usecs` records one amortized value
   per series (`batch_usec / batch_len`, `record_eval` in `checkpoint.rs`)
   with no kind label, so it canNOT be split fallback-vs-incremental and
   is not per-EVAL latency; server-side `INFO commandstats`
   (`cmdstat_eval`) is aggregate over every EVAL on the server, not
   history-key-specific or per-path CPU. Attainable plan in two stages:
   (a) read the fallback share from step 1 — if it is already tiny, stop
   here, no instrumentation needed (the win is bounded no matter what
   latency says); (b) only if the share is material, instrument first:
   label eval records by write kind (or add a dedicated
   fallback-latency vector) and sample `SLOWLOG GET` filtered to the
   history-key pattern across a full trading day, then compare
   fallback-EVAL p99 against the trader event-loop budget and fallback
   CPU as a share of Valkey server time.
3. **No-go rule.** Do NOT implement if fallbacks are a low single-digit
   share of saves (step 1 alone suffices for this call), or — after the
   stage-(b) instrumentation — if fallback-EVAL p99 sits inside the
   event-loop budget with headroom and fallback EVAL CPU is negligible
   next to the rest of Valkey time. The implementer fills the measured
   values into this section; the orchestrator and human own the final
   go/no-go on those numbers. Re-measure after any change to shape
   classification — a divert-bucket shift moves the win.

## 7. Rollout (Lua shared by both writers)

1. Land the candidate script bytes identically in both places in ONE
   commit (Rust file + Python-embedded copy; the byte-identity check is
   part of the gate). No caller changes: ARGV/KEYS/return contracts are
   unchanged by construction, so no coordinated caller deploy is needed —
   this is the hard lesson of the rejected snapshot.
2. Both writers' incremental fast paths are untouched; the new code only
   alters the fallback interior, so steady-state traffic sees zero
   behavior change and fallback traffic sees identical end state at
   lower merge cost.
3. Monitor post-deploy: fallback-shape telemetry rate (should be
   unchanged), Valkey `cmdstat` for `sort`-adjacent CPU (Lua sort time
   is CPU inside EVAL), p99 EVAL latency on the history keys, and the
   stale-heal rate (a spike means the linear gate is declining
   unexpectedly, not that data is wrong — declines heal via the legacy
   path).
4. Rollback: revert the single script commit in both copies (again
   identical bytes); no data migration, since list encoding is unchanged.
   Any window written by the candidate is readable by the legacy script
   (same encoding, same order guarantees).
