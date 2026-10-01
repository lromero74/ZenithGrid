# ZenithGrid Logging Plan

Phased logging strategy: laptop-dev → single prod host → multi-tenant → Schwab-scale.
Evidence paths below are relative to repo root. No prod changes in this doc — plan only.

## 1. Current state (as found on `main`)

| Event class | Producer | Destination today | Rotation / retention today |
|---|---|---|---|
| HTTP access + uvicorn errors | `backend/log_config.json` (uvicorn `DefaultFormatter`/`AccessFormatter`, NOT JSON) | stdout/stderr → journald | journald defaults only; **no logrotate, no size caps in repo** |
| App logs (`logging.getLogger(__name__)` in 100+ modules) | `backend/app/**` (no `dictConfig`/`basicConfig` for app loggers; only uvicorn loggers configured) | propagate → stderr → journald | same as above (unbounded except by journald) |
| Real-money audit trail (JSONL, one line per live fill, `subsystem` contextvar) | `backend/app/services/realmoney_audit.py` | `backend/logs/real_money_trades.log` **+** propagates to journald | `RotatingFileHandler` 10 MB × 10 (≈110 MB max); currently 1.2 MB. **Not in S3** |
| Order/decision audit | `backend/app/trading_engine/order_logger.py` → `OrderHistory`, `AIBotLog` rows | Postgres (live DB) | `cleanup_jobs.py`: failed orders deleted after 24 h; `AIBotLog`/`IndicatorLog` after `decision_log_retention_days` (default **14 d**); AI opinion logs 90 d; **successful orders kept indefinitely in live DB** |
| Rust strangler (`tracing::info/warn/error`, ~10+ call sites in `stream/service.rs`) | `backend-rs/src/**` via `tracing_subscriber::fmt` + `EnvFilter` (default `info`), plain-text, stdout | journald | journald defaults only |
| systemd units (`deployment/*.service`, `deployment/fedora/*`, `deployment/rust/*`) | trader/web/stream/rs units | No `StandardOutput=`/`StandardError=` overrides → journald default | none configured |
| DB backups | `scripts/prod-db-backup.sh` → S3 `REDACTED-BACKUP-BUCKET` | S3: daily 14 d, weekly 60 d, WAL 15 d | **covers Postgres only — no log files shipped to S3** |
| Warmup / stream health | Valkey + `scripts/watch_warmup.py`, `check_stream_resources.py` | Valkey (metrics plane, not logs) | ephemeral — correct separation, keep it |

### What's actively wrong or fragile today

1. **No rotation policy for 95% of log volume.** Only `real_money_trades.log` rotates. Everything else is stdout→journald with whatever the host default is (`SystemMaxUse`/`MaxRetentionSec` untouched). A stuck debug loop can fill `/var/log/journal` until the host degrades. No `logrotate`, no `journald.conf` drop-in, no size caps in repo.
2. **`cleanup_jobs.py` vs 7-year retention conflict (latent, not yet biting).** `OrderHistory` successes are kept "indefinitely" in the *live* DB, but durability there is only S3 daily (14 d) + weekly (60 d) + WAL (15 d). There is **no 7-year archive path** for trading records, and the 14-day default `decision_log_retention_days` will happily delete `AIBotLog` rows a tax auditor might want. Nothing enforces the split between "live DB (small, fast)" and "immutable archive (7 yr)".
3. **No per-request correlation IDs.** `backend/app/middleware/` has `datetime_timezone`, `intrusion_detect`, `public_rate_limit` — no request-ID middleware, no `X-Request-ID` anywhere, no `correlation`/`request_id` in logs. Multi-hop debugging (web → trader → exchange) is manual timestamp-matching today.
4.. **Unstructured logs.** Python uses `DefaultFormatter` text; Rust uses non-JSON `fmt()`. No `trace_id`/`tenant_id`/`bot_id` fields. Aggregation later will require a parse-everything migration.
5. **Audit trail is single-copy local.** `real_money_trades.log` lives on one disk, rotates away after ~110 MB, never ships to S3. A disk loss or rotation event destroys the only copy of fills older than the window. (Mitigated: same events exist as `OrderHistory` rows in Postgres, which *is* backed up.)
6. **PII-adjacent logging, low severity.** User emails in auth logs (`auth_routers/*`: "Password reset for user: x@y"). No API keys/secrets/private keys found in log statements — the one secret-adjacent log is `main.py` warning that `JWT_SECRET_KEY` is unset (logs presence, not value — fine). `backend-rs --check-env` prints key names + lengths only (good pattern).

## 2. Overhead discipline (applies at every phase)

- **Levels per env:** dev `DEBUG`, prod `INFO` default; `WARNING`+ for `market_stream/`, `price_feeds/` chatter. Rust: `RUST_LOG=info`, `warn` for hot stream modules (`.../stream/service.rs`).
- **Structured JSON from phase (b) on:** one `trace_id` (+ `tenant_id` from phase (c)) on every line; Python `python-json-logger` or stdlib `logging.Formatter` emitting JSON; Rust `tracing_subscriber::fmt().json()`.
- **Sampling on hot paths:** stream/tick handlers log at most 1/N (e.g. errors always, warns sampled 1:100, infos 1:1000) with a dropped-count counter in Valkey.
- **Bans inside hot loops:** no per-candle/per-tick `logger.info`; no logging inside order-submit retry loops except final outcome; no `exc_info` on expected rejections (rate-limit, sub-minimum size).
- **Async/non-blocking writes:** never block trading on a log write. Keep `RotatingFileHandler` (it's synchronous but local-fast) for the audit file; ship-to-remote via a background sidecar (journald → forwarder), never inline HTTP from the trader. `record_order`'s swallow-and-debug-fallback pattern stays.
- **Separate volume + retention:** file audit logs on their own mount (or at minimum own directory with quotas) so log growth can't starve Postgres/Valkey.

## 3. Retention policy

| Class | Keep | Where | Notes |
|---|---|---|---|
| Trading records (fills, `OrderHistory` successes, `real_money_trades.log` lines) | **7 yr** | append-only S3 archive (WORM/object-lock) + queryable export | live DB keeps 90 d hot; nightly job moves older rows to archive |
| Auth + admin actions (logins, password resets, settings changes, revocations) | **1–2 yr** | S3 archive (standard, versioned) | includes `revoked_tokens`, admin router actions |
| Debug/ops logs (journald, access logs) | **30–90 d** | local journald (30 d cap) + S3 standard 90 d | downsampled after 30 d (errors kept, access dropped) |
| Metrics / stream health / warmup state | downsampled: raw 7 d → 1-min 90 d → 1-h 1 yr | Valkey (raw) → S3/TSDB (downsampled) | never in the log pipeline |

## 4. Legal notes (NOT legal advice — confirm with counsel)

- Trading records: retain 7 yr, **tamper-evident** (hash-chained JSONL or S3 Object Lock, write-once), **non-deletion** (exemptjanj `cleanup_jobs.py` from touching archived classes; see split below).
- Auth/admin logs (1–2 yr) support breach investigation and access accounting.
- Breach evidence: preserve relevant slices on legal hold (suspend rotation/deletion for named prefixes) on notice.
- Secrets/PII: never log API keys, secrets, passphrases, private keys, full tokens, or request bodies containing credentials. Emails only in auth-audit class, not debug logs.
- This section states engineering intent, not a legal opinion. Get counsel to sign off before phase (c).

## 5. Phased rollout checklist

### (a) Laptop clone-and-run
- [x] stdout-readable defaults (already true: uvicorn text format)
- [x] `LOG_LEVEL` env honored by `backend/app/main.py` (`DEBUG` local, `INFO` laptop) — 5-line change
  - Evidence: `backend/app/logging_config.py::configure_logging` (LOG_LEVEL/LOG_FORMAT knobs; bare
    default leaves the root logger untouched so prod behavior is unchanged; `bot.sh` laptop start sets
    `LOG_LEVEL=INFO`; invalid values fall back with one warning); wired at `backend/app/main.py` import;
    covered by `backend/tests/test_logging_config.py` (28 passed, incl. TestConfigureLogging).
- [x] Document `journalctl --user -u <unit>` / `docker logs` tail commands in README
  - Evidence: `README.md` "### Logs" (laptop `./bot.sh logs`, `journalctl --user -u zenithgrid-local -f`,
    prod `journalctl -u zenithgrid-web.service`, generic `docker logs -f`, LOG_LEVEL/LOG_FORMAT knobs).

### (b) Single prod host (do first — fixes the "actively wrong" list)
- [ ] `journald.conf` drop-in: `SystemMaxUse=2G`, `MaxRetentionSec=30day` (+ alert at 80%)
- [ ] Ship `backend/logs/*.log` to S3 (extend `prod-db-backup.sh` or a daily timer; e.g. `aws s3 sync backend/logs s3://<bucket>/logs/%Y-%m-%d/`)
- [x] Add `X-Request-ID` middleware (generate → propagate → include in access + error logs)
  - Evidence: `backend/app/middleware/request_id.py` (pure ASGI, untrusted header gated to
    `[A-Za-z0-9._-]{1,64}` else UUID4, raw never logged, final id echoed, trace_id via contextvar);
    covered by `backend/tests/middleware/test_request_id.py` (valid/malicious/secret-leak/
    concurrency/WS-passthrough tests).
- [x] Switch app + Rust logs to JSON with `trace_id` (keep human-readable for laptop via `LOG_FORMAT=text`)
  - Evidence (Python side only): `JsonFormatter`/`TextFormatter` + `TraceIdFilter` in
    `backend/app/logging_config.py`, `LOG_FORMAT=text|json`; Rust JSON explicitly a later slice.
- [ ] Set `RUST_LOG` per unit file; cap stream-module verbosity

### (c) Multi-tenant
- [ ] `tenant_id` on every log line + per-tenant `trace_id` propagation (web → trader → Rust)
- [ ] **Immutable append-only trade/audit trail:** hash-chained JSONL → S3 Object Lock; `OrderHistory` successes archived nightly, never deleted
- [ ] **Resolve the cleanup conflict:** split `cleanup_jobs.py` into (i) *hot-prune* (failed orders 24 h, AI/indicator logs 14 d, opinions 90 d — live DB only) and (ii) *archive-then-prune* (successes > 90 d copied to S3 WORM before any delete; deletes forbidden until archive ACK). Add a guard: any `delete(OrderHistory)` where `status != 'failed'` requires the archive-ACK flag.
- [ ] Per-tenant log scoping for support (filter by `tenant_id`, no cross-tenant leakage)

### (d) Schwab-scale (centralized, sampled, cost-controlled)
- [ ] Centralized aggregation (journald → OpenSearch/Loki/S3-Athena; pick one, not three)
- [ ] Sampling on hot paths + drop counters; perf profiling hooks (periodic pprof/GPU-style flame slices, not per-request spans on hot paths)
- [ ] Async shippers only; backpressure drops (with counters), never blocks trading
- [ ] Cost control: 30 d hot → 90 d warm → 7 yr cold (Glacier) lifecycle; dashboard $/GB/month per class; quarterly sampling-rate review

## Open doubts
- Actual journald caps on the prod host were not inspected (no prod access from here) — confirm `SystemMaxUse`/`MaxRetentionSec` on the box.
- Whether `decision_log_retention_days = 14` is operator-set or just the default — check live `settings` table before changing.
- Aggregation backend at phase (d) is deliberately unpicked; needs a costed choice when volume is known.
