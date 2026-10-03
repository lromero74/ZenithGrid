"""
Add donations table and seed monthly goal setting.

Dialect-safe: the `donations` DDL branches on ``is_postgres()``. On SQLite a
literal ``id SERIAL PRIMARY KEY`` is *accepted* but produces a nullable,
non-autoincrementing pseudo-primary-key, so every inserted row silently got
``id = NULL`` — a data-integrity defect that no exception was ever raised to
report. On PostgreSQL the DDL below is byte-for-byte unchanged.
"""
import logging

from sqlalchemy import text

from migrations.db_utils import is_postgres

logger = logging.getLogger(__name__)

MIGRATION_NAME = "add_donations_table"

_DONATIONS_TABLE_SQL_PG = """
    CREATE TABLE IF NOT EXISTS donations (
        id SERIAL PRIMARY KEY,
        user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        amount DOUBLE PRECISION NOT NULL,
        currency VARCHAR(10) NOT NULL DEFAULT 'USD',
        payment_method VARCHAR(50) NOT NULL,
        tx_reference VARCHAR(255),
        donor_name VARCHAR(100),
        notes TEXT,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        confirmed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        donation_date TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
"""

_DONATIONS_TABLE_SQL_SQLITE = """
    CREATE TABLE IF NOT EXISTS donations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        amount DOUBLE PRECISION NOT NULL,
        currency VARCHAR(10) NOT NULL DEFAULT 'USD',
        payment_method VARCHAR(50) NOT NULL,
        tx_reference VARCHAR(255),
        donor_name VARCHAR(100),
        notes TEXT,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        confirmed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        donation_date TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
"""


async def run_migration(db):
    """Create donations table and seed donation_goal_monthly setting.

    Every statement below is already guarded by IF NOT EXISTS / ON CONFLICT
    DO NOTHING, so re-running is a no-op. Failures are deliberately NOT
    swallowed: a swallowed error previously logged "Created donations table"
    while having created nothing.
    """
    # Create donations table
    await db.execute(text(
        _DONATIONS_TABLE_SQL_PG if is_postgres() else _DONATIONS_TABLE_SQL_SQLITE
    ))
    await db.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_donations_user_id ON donations(user_id)"
    ))
    await db.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_donations_status ON donations(status)"
    ))
    await db.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_donations_donation_date ON donations(donation_date)"
    ))
    logger.info("Created donations table")

    # Seed monthly goal setting. `ON CONFLICT (key) DO NOTHING` is valid on
    # both PostgreSQL and SQLite (SQLite >= 3.24) given the UNIQUE key index,
    # so no dialect branch is needed here.
    await db.execute(text("""
        INSERT INTO settings (key, value, value_type, description)
        VALUES ('donation_goal_monthly', '100', 'float', 'Monthly donation goal in USD')
        ON CONFLICT (key) DO NOTHING
    """))
    logger.info("Seeded donation_goal_monthly setting")
