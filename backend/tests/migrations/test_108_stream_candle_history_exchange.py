"""Tests for backend/migrations/108_stream_candle_history_exchange.py index cleanup.

Regression guard (C-083): migration 108 drops secondary indexes so the only
index left on trading.stream_candle_history is the PK. Prod carried a legacy
schema-prefixed index ``ix_trading_stream_candle_history_updated_at`` alongside
the plain ``ix_stream_candle_history_updated_at``; dropping only one leaves a
stray index behind, so the upgrade SQL must drop BOTH names, schema-qualified
and idempotent (IF EXISTS, second run is a no-op).

These tests run without a live PostgreSQL: they assert on the upgrade SQL the
migration actually executes.
"""

import importlib.util
import os
import re
import sys

_MIGRATIONS_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "migrations")
)
_MIGRATION_PATH = os.path.join(
    _MIGRATIONS_DIR, "108_stream_candle_history_exchange.py"
)


def _load_migration():
    """Load 108_stream_candle_history_exchange as a module at runtime.

    Same importlib pattern as the other tests/migrations/test_*.py files:
    register the real backend/migrations/db_utils as ``migrations.db_utils``
    first so the migration's ``from migrations.db_utils import ...`` resolves.
    """
    real_db_utils_path = os.path.join(_MIGRATIONS_DIR, "db_utils.py")
    if "migrations.db_utils" not in sys.modules:
        db_spec = importlib.util.spec_from_file_location(
            "migrations.db_utils", real_db_utils_path
        )
        if db_spec is None:
            raise ImportError(f"db_utils not found at: {real_db_utils_path}")
        db_mod = importlib.util.module_from_spec(db_spec)
        sys.modules["migrations.db_utils"] = db_mod
        db_spec.loader.exec_module(db_mod)

    spec = importlib.util.spec_from_file_location(
        "migration_108", _MIGRATION_PATH
    )
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MIGRATION = _load_migration()

# Every secondary index name that must be gone after the upgrade runs: both
# updated_at variants (plain + legacy schema-prefixed) and the series_start
# index the migration already dropped.
EXPECTED_DROPPED_INDEXES = frozenset(
    {
        "trading.ix_stream_candle_history_updated_at",
        "trading.ix_trading_stream_candle_history_updated_at",
        "trading.ix_stream_candle_history_series_start",
    }
)


def _drop_targets(sql):
    """Return the index targets of every DROP INDEX statement in ``sql``."""
    return re.findall(
        r"DROP\s+INDEX\s+(?:IF\s+EXISTS\s+)?([A-Za-z0-9_.]+)",
        sql,
        re.IGNORECASE,
    )


def test_pg_upgrade_drops_both_updated_at_index_names():
    """Both updated_at index names (plain + legacy) are dropped."""
    targets = _drop_targets(_MIGRATION.PG_UPGRADE_SQL)
    assert "trading.ix_stream_candle_history_updated_at" in targets
    assert "trading.ix_trading_stream_candle_history_updated_at" in targets


def test_pg_upgrade_drop_list_matches_expected_set():
    """The DROP list is exactly the known legacy set — no missing, no stray."""
    assert frozenset(_drop_targets(_MIGRATION.PG_UPGRADE_SQL)) == (
        EXPECTED_DROPPED_INDEXES
    )


def test_pg_upgrade_drops_are_schema_qualified_and_idempotent():
    """Every DROP INDEX is schema-qualified with IF EXISTS (safe re-run)."""
    drops = re.findall(
        r"DROP\s+INDEX\s+(IF\s+EXISTS\s+)?([A-Za-z0-9_.]+)",
        _MIGRATION.PG_UPGRADE_SQL,
        re.IGNORECASE,
    )
    assert drops, "PG_UPGRADE_SQL must contain DROP INDEX statements"
    for if_exists, target in drops:
        assert if_exists, f"DROP INDEX {target} is missing IF EXISTS"
        assert target.startswith("trading."), (
            f"DROP INDEX {target} is not schema-qualified"
        )
