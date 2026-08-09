"""Authenticated Coinbase Advanced Trade WebSocket subscription support."""

from collections.abc import Awaitable, Callable

from sqlalchemy import select

from app.database import async_session_maker
from app.encryption import decrypt_value, is_encrypted
from app.models import Account


async def load_stream_market_data_credentials() -> tuple[str, str] | None:
    """Return one active real Coinbase CDP credential pair for public-feed authentication."""
    async with async_session_maker() as db:
        result = await db.execute(
            select(Account)
            .where(
                Account.is_active.is_(True),
                Account.type == "cex",
                Account.exchange == "coinbase",
                Account.is_paper_trading.is_(False),
                Account.api_key_name.is_not(None),
                Account.api_private_key.is_not(None),
            )
            .order_by(Account.id)
            .limit(1)
        )
        account = result.scalar_one_or_none()
    if account is None:
        return None
    key_name = account.api_key_name
    if is_encrypted(key_name):
        key_name = decrypt_value(key_name)
    private_key = account.api_private_key
    if is_encrypted(private_key):
        private_key = decrypt_value(private_key)
    return key_name, private_key


class CoinbaseWebSocketJwtProvider:
    """Mint a fresh subscription JWT from the configured Coinbase CDP credential."""

    def __init__(
        self,
        *,
        credential_loader: Callable[[], Awaitable[tuple[str, str] | None]] = load_stream_market_data_credentials,
        jwt_builder: Callable[[str, str], str] | None = None,
    ) -> None:
        if jwt_builder is None:
            from coinbase import jwt_generator

            jwt_builder = jwt_generator.build_ws_jwt
        self.credential_loader = credential_loader
        self.jwt_builder = jwt_builder

    async def __call__(self) -> str:
        credentials = await self.credential_loader()
        if credentials is None:
            raise RuntimeError("authenticated Coinbase stream requires an active real Coinbase account credential")
        key_name, private_key = credentials
        return self.jwt_builder(key_name, private_key)
