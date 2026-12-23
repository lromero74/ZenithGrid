# Database and migrations

## Database & Migrations

- **Production DB**: PostgreSQL 16 on fedora.local inside `zenith-box` (`127.0.0.1:5433`, db `zenithgrid`, role `zenithgrid_app`), restored 2026-11-21 from the final Lightsail dump; the old stale copy is kept as `zenithgrid_stale_20261121` until dropped. Tables live in named schemas (`auth`, `trading`, `reporting`, `social`, `content`, `system`); the app sets `search_path` itself in `app/database.py`. Full backups now come from the laptop pull (`~/bin/pull-backups.sh`: uncompressed `pg_dump -Fd`, rsync deltas only, over Tailscale every 6h). The S3 path (`zenithgrid-db-backup.service`/`.timer`, WAL archiving) is **DISABLED since 2026-11-28 and the bucket was wiped** — do not re-enable without revisiting the backup story; see [docs/DB_BACKUPS.md](../DB_BACKUPS.md).
- **WAL firehose (2026-11-28, measured ~336 KB/s ≈ 29 GB/day):** `trading.stream_candle_history` absorbs ~23M updates and `system.indicator_logs` churns insert+delete (~3.8 GB) — 25M+ writes in <22h of uptime. Ephemeral tick state should live in Redis, not Postgres; batch indicator writes. This write rate is also why full `pg_dump -Fc` pulls cost ~0.9 GB each: prefer the delta method above and investigate the writers. (`backend/trading.db` is the SQLite **dev** default only.)
- **Two init paths** (both must stay in sync):
  - `database.py`: `Base.metadata.create_all()` (runtime init)
  - `setup.py`: raw SQL (fresh installs)
- **Migrations**: `backend/migrations/` — auto-discovered by `update.py`
- Migrations MUST be idempotent (catch "duplicate column name")
- Use `os.path.dirname(__file__)` for DB paths (not hardcoded) — portability for other users
- **Always back up before migrating**, always stop services first

### Foreign-key delete policy & account purge

Hard financial-record FKs use **RESTRICT**: `trades.position_id`,
`positions.account_id`, `positions.bot_id`, `pending_orders.position_id`,
`pending_orders.bot_id`. A parent (`account`/`position`/`bot`) delete must never
silently cascade away financial history. Analysis-/audit-link FKs are **SET NULL**
(keep the row, just unlinked): `signals.position_id`, **both** `order_history`
links (`bot_id` and `position_id` — an audit row outlives the bot/position it
referenced), and `ai_opinion_log.{account_id,bot_id,position_id}`. Derived data
(`account_value_snapshots.account_id`) is **CASCADE**. *(Status: enforced as of
v3.2.x — every FK declares its `ondelete` explicitly in the models, `setup.py`
matches, and the introspection guard `backend/tests/test_fk_delete_policies.py`
fails if a new FK omits/misdeclares its policy. The live PostgreSQL schema is
aligned by the idempotent migration `backend/migrations/set_fk_delete_policies.py`,
which also one-time-cleans the pre-enforcement orphan rows.)*

Because of RESTRICT, you can't just `DELETE FROM accounts`/`positions` to wipe an
account — children must go first, in FK-safe order. That order lives in ONE place:
`app.services.account.account_purge.purge_account_history(db, account_id)` (single source
of truth; deletes trades → signals → pending_orders → order_history →
ai_opinion_log → snapshots → positions, in one transaction; preserves the account
+ bots). Run it via `scripts/purge_account.py <id>` (dry-run) / `--yes` (delete).
It does NOT sell holdings — liquidate first if you want the wallet flat. Always
`pg_dump -Fc` before purging prod.

## Migration rules for production

- Two init paths must stay in sync: `database.py` (`create_all`) and `setup.py` (raw SQL). Migrations live in
  `backend/migrations/`, must be idempotent, and are run with
  `backend/venv/bin/python3 update.py --yes` ONLY off prod. **Never run plain `update.py --yes` on
  production** (it git-pulls `main`): after a `pg_dump`, stop every writer, then use
  `--migrate-only --no-backup` with PostgreSQL alone running. Never migrate against a running application.
