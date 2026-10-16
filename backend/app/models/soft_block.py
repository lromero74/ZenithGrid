"""Trading models: per-account soft-block-losers switch."""

from app.utils.timeutil import utcnow

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
)

from app.database import Base


class SoftBlockConfig(Base):
    """Per-account soft-block-losers switch.

    When enabled with n > 0, the engine refuses NEW positions on the bottom-n
    pairs by 30-day realized USD PnL for that account (DCA/adds to open
    positions are exempt). account_id is the primary key: one row per
    account, strictly scoped — never per-user, never global.
    """

    __tablename__ = "soft_block_config"
    __table_args__ = {'schema': 'trading'}

    account_id = Column(Integer, ForeignKey("trading.accounts.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, default=False, nullable=False)
    n = Column(Integer, default=0, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
