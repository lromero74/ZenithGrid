"""
Migration 122: Deal-exchange ledger — exact rational point values.

Committee Q6 (docs/planning/deal-exchange-rebalancing/DECISIONS.md):
migration 121 persisted every point value as NUMERIC(12,6), but slices
are rationals like 1/3 that no fixed decimal precision represents.
The stored rounding (1/3 -> 0.333333) silently broke the design's
exact conservation (a stored replay summed to 3.999999 against 4.00
of configured targets) and denied a zero-slot loan the lender's dust
should have funded exactly. The design of record (member-b §6,
SYNTHESIS §4) keeps dust in exact rational arithmetic — so the ledger
now persists it that way:

- deal_exchange_events.borrower_points_frac TEXT
- deal_exchange_legs.points_frac / dust_spent_frac / dust_created_frac TEXT

Each holds the canonical str(Fraction) ("num/den", or a plain integer)
of the SAME value the writer stored in the Numeric column. The *_frac
columns are the derivation's source in both stacks; the Numeric
columns remain as rounded display copies. Readers fall back to the
Numeric value when a *_frac column is NULL.

Backfill is value-preserving: an existing row's frac text is
Fraction(its stored Numeric) — the exact rational of the value already
on record. History is not rewritten and no stored value changes by a
single micro-point; only future writes gain exactness. (The feature
is dormant — flag off, no group ever enabled — so production tables
are expected empty; the backfill covers dev/test ledgers.)

Idempotent: safe_add_column + backfill only fills NULL frac columns.
"""

from decimal import Decimal
from fractions import Fraction

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column

_EVENT_COLUMNS = ("borrower_points",)
_LEG_COLUMNS = ("points", "dust_spent", "dust_created")


def _frac_text(value):
    """Canonical str(Fraction) of a stored Numeric value, exactly.

    Fraction(Decimal) is exact, so the backfilled rational IS the
    stored value — never a re-computation of the original plan.
    Non-Decimal driver values (SQLite may hand back int/float) go
    through str() first, the same coercion the engine's _frac uses.
    """
    if value is None:
        return None
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return str(Fraction(value))


def _backfill(cur, events_table, legs_table, placeholder):
    """Fill NULL *_frac columns from the stored Numeric values."""
    for column in _EVENT_COLUMNS:
        frac_column = f"{column}_frac"
        cur.execute(
            f"SELECT id, {column} FROM {events_table} WHERE {frac_column} IS NULL"
        )
        for row_id, value in cur.fetchall():
            cur.execute(
                f"UPDATE {events_table} SET {frac_column} = {placeholder} WHERE id = {placeholder}",
                (_frac_text(value), row_id),
            )
    for column in _LEG_COLUMNS:
        frac_column = f"{column}_frac"
        cur.execute(
            f"SELECT id, {column} FROM {legs_table} WHERE {frac_column} IS NULL"
        )
        for row_id, value in cur.fetchall():
            cur.execute(
                f"UPDATE {legs_table} SET {frac_column} = {placeholder} WHERE id = {placeholder}",
                (_frac_text(value), row_id),
            )


def run():
    conn = get_migration_connection()
    cur = conn.cursor()
    try:
        if is_postgres():
            events_table = "trading.deal_exchange_events"
            legs_table = "trading.deal_exchange_legs"
            placeholder = "%s"
        else:
            events_table = "deal_exchange_events"
            legs_table = "deal_exchange_legs"
            placeholder = "?"
        for column in _EVENT_COLUMNS:
            safe_add_column(conn, events_table, f"{column}_frac TEXT")
        for column in _LEG_COLUMNS:
            safe_add_column(conn, legs_table, f"{column}_frac TEXT")
        _backfill(cur, events_table, legs_table, placeholder)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    run()
