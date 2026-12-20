"""
Migration 121: Deal-exchange rebalancing ledger (dormant, flag off).

Creates the append-only exchange ledger from
docs/planning/deal-exchange-rebalancing/ (SYNTHESIS §8):

- trading.deal_exchange_events — one row per borrow EVENT (kind
  "borrow" / "giveback_reversal"), account-scoped, with lender legs in
  the child table. Dust moves inside legs, never as its own event kind.
- trading.deal_exchange_legs — one row per lender leg of an event.
- bot_rebalancer_groups.deal_exchange_enabled — per-group feature
  flag, NOT NULL DEFAULT FALSE. Nothing reads the ledger while the
  flag is off; an old binary ignores both, so a mixed-version window
  degrades to today's behavior, never to a half-exchange.

Numbering: 120 is RESERVED by the unmerged trade-hold branch
(migration 120, append-only coverage vintages) — this migration takes
121 so the two branches can merge in either order without collision.

Idempotent: CREATE TABLE IF NOT EXISTS + safe_add_column.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    conn = get_migration_connection()
    cur = conn.cursor()
    try:
        if is_postgres():
            _run_postgres(cur, conn)
        else:
            _run_sqlite(cur, conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def _run_postgres(cur, conn):
    safe_add_column(
        conn, "trading.bot_rebalancer_groups",
        "deal_exchange_enabled BOOLEAN NOT NULL DEFAULT FALSE",
    )

    cur.execute("""
        CREATE TABLE IF NOT EXISTS trading.deal_exchange_events (
            id                  BIGSERIAL PRIMARY KEY,
            account_id          INTEGER NOT NULL
                REFERENCES trading.accounts(id) ON DELETE CASCADE,
            group_id            INTEGER NOT NULL
                REFERENCES trading.bot_rebalancer_groups(id) ON DELETE RESTRICT,
            cycle_key           VARCHAR(128) NOT NULL,
            kind                VARCHAR(32) NOT NULL,
            borrower_bot_id     INTEGER NOT NULL
                REFERENCES trading.bots(id) ON DELETE RESTRICT,
            borrower_points     NUMERIC(12,6) NOT NULL,
            dust_after          NUMERIC(12,6),
            payload             JSONB,
            reverses_event_id   BIGINT
                REFERENCES trading.deal_exchange_events(id) ON DELETE RESTRICT,
            created_at          TIMESTAMP NOT NULL DEFAULT NOW()
        )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS ix_deal_exchange_events_account_group_created "
        "ON trading.deal_exchange_events(account_id, group_id, created_at)"
    )
    cur.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_deal_exchange_events_cycle_key "
        "ON trading.deal_exchange_events(account_id, group_id, cycle_key)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS ix_deal_exchange_events_reverses "
        "ON trading.deal_exchange_events(reverses_event_id)"
    )

    cur.execute("""
        CREATE TABLE IF NOT EXISTS trading.deal_exchange_legs (
            id              BIGSERIAL PRIMARY KEY,
            event_id        BIGINT NOT NULL
                REFERENCES trading.deal_exchange_events(id) ON DELETE CASCADE,
            lender_bot_id   INTEGER NOT NULL
                REFERENCES trading.bots(id) ON DELETE RESTRICT,
            slots           INTEGER NOT NULL,
            points          NUMERIC(12,6) NOT NULL,
            dust_spent      NUMERIC(12,6) NOT NULL DEFAULT 0,
            dust_created    NUMERIC(12,6) NOT NULL DEFAULT 0,
            created_at      TIMESTAMP NOT NULL DEFAULT NOW()
        )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS ix_deal_exchange_legs_event "
        "ON trading.deal_exchange_legs(event_id)"
    )

    app_role = "zenithgrid_app"
    for table in ("deal_exchange_events", "deal_exchange_legs"):
        cur.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON trading.{table} TO {app_role}"
        )
        cur.execute(
            f"GRANT USAGE, SELECT ON SEQUENCE trading.{table}_id_seq TO {app_role}"
        )


def _run_sqlite(cur, conn):
    safe_add_column(
        conn, "bot_rebalancer_groups",
        "deal_exchange_enabled BOOLEAN NOT NULL DEFAULT 0",
    )

    cur.execute("""
        CREATE TABLE IF NOT EXISTS deal_exchange_events (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id          INTEGER NOT NULL,
            group_id            INTEGER NOT NULL,
            cycle_key           VARCHAR(128) NOT NULL,
            kind                VARCHAR(32) NOT NULL,
            borrower_bot_id     INTEGER NOT NULL,
            borrower_points     NUMERIC(12,6) NOT NULL,
            dust_after          NUMERIC(12,6),
            payload             JSON,
            reverses_event_id   INTEGER,
            created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS ix_deal_exchange_events_account_group_created "
        "ON deal_exchange_events(account_id, group_id, created_at)"
    )
    cur.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_deal_exchange_events_cycle_key "
        "ON deal_exchange_events(account_id, group_id, cycle_key)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS ix_deal_exchange_events_reverses "
        "ON deal_exchange_events(reverses_event_id)"
    )

    cur.execute("""
        CREATE TABLE IF NOT EXISTS deal_exchange_legs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id        INTEGER NOT NULL,
            lender_bot_id   INTEGER NOT NULL,
            slots           INTEGER NOT NULL,
            points          NUMERIC(12,6) NOT NULL,
            dust_spent      NUMERIC(12,6) NOT NULL DEFAULT 0,
            dust_created    NUMERIC(12,6) NOT NULL DEFAULT 0,
            created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS ix_deal_exchange_legs_event "
        "ON deal_exchange_legs(event_id)"
    )


if __name__ == "__main__":
    run()
