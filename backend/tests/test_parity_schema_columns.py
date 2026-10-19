"""Guard: parity/schema.sql must contain every SQLAlchemy model table/column.

``parity/schema.sql`` is a schema-only ``pg_dump`` of the live production
database, and the parity suite builds its throwaway Postgres clusters from it
(``parity/pgcluster.py``). When a migration adds a column (e.g.
``backend/migrations/112_blacklist_liquidation_toggle.py`` added
``trading.accounts.auto_liquidate_blacklisted``; migrations 109/110 added the
rebalancer dynamic-max columns) but the dump is not refreshed, parity tests
fail at INSERT/SELECT time with "column ... does not exist" — far from the
change that caused it.

This test parses the ``CREATE TABLE`` statements in ``parity/schema.sql`` and
asserts every table and column defined in ``backend/app/models`` is present,
so schema drift is caught by the normal test gates instead of at parity-run
time. It checks presence only; types/defaults are owned by the migrations and
the refreshed prod dump.
"""

import re
from pathlib import Path

from app.models import Base

_SCHEMA_SQL = Path(__file__).resolve().parents[2] / "parity" / "schema.sql"

_TABLE_RE = re.compile(r"^CREATE TABLE (\w+)\.(\w+) \($")


def _parse_schema_tables(text: str) -> dict:
    """Return {(schema, table): {column names}} from a pg_dump schema-only file."""
    tables = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _TABLE_RE.match(lines[i])
        if not m:
            i += 1
            continue
        key = (m.group(1), m.group(2))
        cols = set()
        j = i + 1
        while j < len(lines) and lines[j] != ");":
            line = lines[j].strip()
            # pg_dump quotes reserved-word identifiers: "timestamp" timestamp without time zone
            cm = re.match(r'^(?:"(\w+)"|(\w+))\s+\S', line)
            if cm and not line.startswith(
                ("PRIMARY KEY", "UNIQUE", "FOREIGN KEY", "CHECK", "CONSTRAINT")
            ):
                cols.add(cm.group(1) or cm.group(2))
            j += 1
        tables[key] = cols
        i = j + 1
    return tables


def test_every_model_column_exists_in_parity_schema_sql():
    schema_tables = _parse_schema_tables(_SCHEMA_SQL.read_text())
    assert schema_tables, "parity/schema.sql produced no parsed tables — parser/dump broken"
    missing_tables = []
    missing_columns = []
    for table in Base.metadata.sorted_tables:
        key = (table.schema or "public", table.name)
        sql_cols = schema_tables.get(key)
        if sql_cols is None:
            missing_tables.append(f"{key[0]}.{key[1]}")
            continue
        for column in table.columns:
            if column.name not in sql_cols:
                missing_columns.append(f"{key[0]}.{key[1]}.{column.name}")
    assert not missing_tables, (
        "Tables defined in backend/app/models but missing from parity/schema.sql "
        f"(refresh the prod dump or add them): {sorted(missing_tables)}"
    )
    assert not missing_columns, (
        "Columns defined in backend/app/models but missing from parity/schema.sql "
        f"(refresh the prod dump or add the migration's columns): {sorted(missing_columns)}"
    )
