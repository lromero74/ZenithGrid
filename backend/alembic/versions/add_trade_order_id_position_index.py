"""index stable trade replay lookups by order and position

Revision ID: trade_order_id_position_index
Revises: add_dex_fields
Create Date: 2026-11-01

"""
from alembic import op


revision = "trade_order_id_position_index"
down_revision = "add_dex_fields"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_trades_order_id_position_id",
        "trades",
        ["order_id", "position_id"],
        schema="trading",
        if_not_exists=True,
    )


def downgrade():
    op.drop_index(
        "ix_trades_order_id_position_id",
        table_name="trades",
        schema="trading",
    )
