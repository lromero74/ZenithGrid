"""Regression tests for the stable trade replay lookup index."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from app.models.trading import Trade


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "add_trade_order_id_position_index.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("trade_order_id_index", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


class TestTradeOrderIdIndex:
    def test_trade_model_indexes_order_id_before_position_id_for_replay_lookup(self):
        indexes = {
            index.name: tuple(column.name for column in index.columns)
            for index in Trade.__table__.indexes
        }

        assert indexes.get("ix_trades_order_id_position_id") == ("order_id", "position_id")

    def test_migration_upgrade_is_idempotent_for_trades_index(self):
        migration = _load_migration()
        engine = create_engine("sqlite://")
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS trading")
                connection.exec_driver_sql(
                    "CREATE TABLE trading.trades "
                    "(id integer primary key, order_id varchar, position_id integer)"
                )
                context = MigrationContext.configure(connection)
                with Operations.context(context):
                    migration.upgrade()
                    migration.upgrade()

                indexes = {
                    index["name"]: tuple(index["column_names"])
                    for index in inspect(connection).get_indexes("trades", schema="trading")
                }
                assert indexes.get("ix_trades_order_id_position_id") == ("order_id", "position_id")
        finally:
            engine.dispose()
