"""add durable stream candle history window

Revision ID: add_stream_candle_history
Revises: add_dex_fields
Create Date: 2026-09-29

Durable per-series window of closed streaming candles keyed on
(product_id, timeframe, start) so a restart reloads warmed lookbacks
instead of re-fetching them through the bounded REST budget.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'add_stream_candle_history'
down_revision = 'add_dex_fields'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'stream_candle_history',
        sa.Column('product_id', sa.String(), nullable=False),
        sa.Column('timeframe', sa.String(), nullable=False),
        sa.Column('start', sa.BigInteger(), nullable=False),
        sa.Column('open', sa.Numeric(), nullable=False),
        sa.Column('high', sa.Numeric(), nullable=False),
        sa.Column('low', sa.Numeric(), nullable=False),
        sa.Column('close', sa.Numeric(), nullable=False),
        sa.Column('volume', sa.Numeric(), nullable=False),
        sa.Column('trade_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_synthetic', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('synthetic_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('synthetic_total', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('product_id', 'timeframe', 'start'),
        schema='trading',
    )
    op.create_index(
        'ix_stream_candle_history_series_start',
        'stream_candle_history',
        ['product_id', 'timeframe', 'start'],
        schema='trading',
    )
    op.create_index(
        'ix_stream_candle_history_updated_at',
        'stream_candle_history',
        ['updated_at'],
        schema='trading',
    )


def downgrade():
    op.drop_index(
        'ix_stream_candle_history_updated_at',
        table_name='stream_candle_history',
        schema='trading',
    )
    op.drop_index(
        'ix_stream_candle_history_series_start',
        table_name='stream_candle_history',
        schema='trading',
    )
    op.drop_table('stream_candle_history', schema='trading')
