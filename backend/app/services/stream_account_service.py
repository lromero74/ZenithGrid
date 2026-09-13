"""Shared supported-account boundary for stream subscriptions and REST ownership."""
from sqlalchemy import and_, or_, select

from app.models import Account


def stream_account_filter():
    """Match active accounts supported by the Coinbase market-data stream."""
    return and_(
        Account.is_active.is_(True),
        Account.type == "cex",
        or_(Account.exchange == "coinbase", Account.is_paper_trading.is_(True)),
    )


async def stream_account_eligible(db, account_id: int | None) -> bool:
    """Check the exact account; another account's exchange cannot confer support."""
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        return False
    result = await db.execute(select(Account.id).where(Account.id == account_id, stream_account_filter()))
    return result.scalar_one_or_none() == account_id
