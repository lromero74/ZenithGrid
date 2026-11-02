"""
Guards that the from-scratch install schema is derived from the SQLAlchemy models
(via create_all), not a hand-maintained raw CREATE TABLE list that silently drifts.

setup.py::initialize_database used to carry ~1200 lines of raw SQLite DDL that could
fall out of sync with the models (no migration backfill on a fresh install). It now
runs Base.metadata.create_all() for BOTH backends. These tests pin that down.
"""
import pathlib

from sqlalchemy import create_engine, inspect

import app.models  # noqa: F401 - registers every table on Base.metadata
from app.database import Base

SCHEMA_MAP = {s: None for s in ("auth", "trading", "reporting", "social", "content", "system")}
SETUP_PY = pathlib.Path(__file__).resolve().parents[2] / "setup.py"


def _initialize_database_body() -> str:
    src = SETUP_PY.read_text()
    start = src.index("def initialize_database")
    end = src.index("\ndef ", start + 1)
    return src[start:end]


def test_create_all_on_sqlite_creates_every_model_table():
    """The exact thing setup.py does for a fresh SQLite install: create_all with the
    6 domain schemas flattened to None must produce every table the models define."""
    engine = create_engine("sqlite://", execution_options={"schema_translate_map": SCHEMA_MAP})
    try:
        Base.metadata.create_all(engine)
        created = set(inspect(engine).get_table_names())
        model_tables = {t.name for t in Base.metadata.sorted_tables}

        missing = model_tables - created
        assert not missing, f"create_all did not create model tables: {sorted(missing)}"
        assert len(created) >= 60, f"expected the full schema, only {len(created)} tables created"
        indexes = {
            index["name"]: tuple(index["column_names"])
            for index in inspect(engine).get_indexes("trades")
        }
        assert indexes.get("ix_trades_order_id_position_id") == ("order_id", "position_id")
    finally:
        engine.dispose()


def test_setup_uses_create_all_not_raw_ddl():
    """Regression guard: setup.py's DB init must derive the schema from the models
    (create_all), not a hand-maintained raw CREATE TABLE list (the drift hazard)."""
    body = _initialize_database_body()
    assert "create_all" in body, "initialize_database must use Base.metadata.create_all"
    assert "schema_translate_map" in body, "SQLite init must flatten domain schemas to None"
    raw = body.count("CREATE TABLE IF NOT EXISTS")
    assert raw == 0, f"setup.py still hand-maintains {raw} raw CREATE TABLE statements (will drift)"


def test_runtime_sqlite_engine_flattens_domain_schemas():
    """Runtime init_db must match setup.py for SQLite; otherwise a fresh install
    succeeds but backend startup fails trying to create auth.users in SQLite."""
    src = (SETUP_PY.parent / "backend" / "app" / "database.py").read_text()
    assert "schema_translate_map" in src
    assert "_sqlite_schema_translate_map" in src
