"""
Single authoritative resolver for "the authenticated user's real Coinbase client".

Consolidates three previously divergent copies (position_routers/dependencies,
settings_router, system_router) that had drifted on account scoping:
two of them did not exclude paper-trading accounts — and because signup creates
a credential-less paper account with is_default=True, the `is_default.desc()`
ordering selected the paper account first and 503'd real users.

Scoping rules (CLAUDE.md rule 12):
- Paper accounts are ALWAYS excluded — they carry no real API credentials and
  can never yield a live CoinbaseClient.
- ``include_shared`` controls whether active memberships (shared accounts)
  are considered. Read-only surfaces (system status/dashboard) pass True;
  order-placing and credential-editing surfaces pass False (owner only).
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.encryption import decrypt_value, is_encrypted
from app.exchange_clients.factory import (
    CoinbaseCredentials,
    ExchangeClientConfig,
    create_exchange_client,
)
from app.models import Account
from app.services.account.account_access import accessible_accounts_filter


async def resolve_user_coinbase_client(
    db: AsyncSession,
    user_id: int,
    *,
    include_shared: bool,
) -> CoinbaseClient:
    """Resolve the user's active, real (non-paper) CEX account to a CoinbaseClient.

    Raises HTTPException 503 when no suitable account exists, credentials are
    missing, or the client cannot be constructed.
    """
    owner_clause = (
        accessible_accounts_filter(user_id) if include_shared
        else Account.user_id == user_id
    )
    result = await db.execute(
        select(Account).where(
            owner_clause,
            Account.type == "cex",
            Account.is_active.is_(True),
            Account.is_paper_trading.is_not(True),
        ).order_by(Account.is_default.desc(), Account.created_at).limit(1)
    )
    account = result.scalar_one_or_none()

    if not account:
        raise HTTPException(
            status_code=503,
            detail="No Coinbase account configured. Please add your API credentials in Settings."
        )

    if not account.api_key_name or not account.api_private_key:
        raise HTTPException(
            status_code=503,
            detail="Coinbase account missing API credentials. Please update in Settings."
        )

    # Decrypt private key if encrypted
    private_key = account.api_private_key
    if private_key and is_encrypted(private_key):
        private_key = decrypt_value(private_key)

    client = create_exchange_client(ExchangeClientConfig(
        exchange_type="cex",
        coinbase=CoinbaseCredentials(
            key_name=account.api_key_name,
            private_key=private_key,
            account_id=account.id,  # scope cache/positions to this account
        ),
    ))

    if not client:
        raise HTTPException(
            status_code=503,
            detail="Failed to create Coinbase client. Please check your API credentials."
        )

    return client
