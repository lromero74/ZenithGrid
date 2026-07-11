"""
Position Router Dependencies

Shared dependency functions for all position router modules.
"""

from fastapi import Depends

from sqlalchemy.ext.asyncio import AsyncSession

from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.database import get_db
from app.models import User
from app.auth.dependencies import get_current_user
from app.services.coinbase_resolver import resolve_user_coinbase_client


async def get_coinbase(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CoinbaseClient:
    """Coinbase client for the user's own active real CEX account.

    Owner-only (no shared accounts): these endpoints place/manage live orders.
    """
    return await resolve_user_coinbase_client(db, current_user.id, include_shared=False)
