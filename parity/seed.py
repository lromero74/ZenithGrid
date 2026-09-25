"""Deterministic seed data for the parity suite.

Fixed ids, emails, and timestamps so both backends see byte-identical data.
Grows as routes are ported: add the rows a new scenario needs here.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

T0 = datetime(2026, 9, 1, 12, 0, 0)
PASSWORD = "Parity-Passw0rd!"

ADMIN_ID, USER_ID, INACTIVE_ID, OTHER_ID = 1, 2, 3, 4


async def _populate(url: str) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.models import User
    from app.services.auth_helpers import hash_password

    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": "auth,trading,reporting,social,content,system,public"}},
    )
    hashed = hash_password(PASSWORD)
    async with AsyncSession(engine) as db:
        for uid, email, superuser, active in (
            (ADMIN_ID, "admin@parity.test", True, True),
            (USER_ID, "user@parity.test", False, True),
            (INACTIVE_ID, "inactive@parity.test", False, False),
            (OTHER_ID, "other@parity.test", False, True),
        ):
            db.add(User(
                id=uid, email=email, hashed_password=hashed, is_active=active,
                is_superuser=superuser, display_name=email.split("@")[0],
                email_verified=True, email_verified_at=T0, mfa_email_enabled=False,
                terms_accepted_at=T0, created_at=T0, updated_at=T0,
            ))
        await db.commit()
        # Keep sequences ahead of the fixed ids.
        from sqlalchemy import text

        await db.execute(text("SELECT setval('auth.users_id_seq', 100)"))
        await db.commit()
    await engine.dispose()


def populate(url: str) -> None:
    asyncio.run(_populate(url))


def token(user_id: int, email: str, session_id: str | None = None) -> str:
    """Access token minted by the Python backend's own helper."""
    from app.auth_routers.helpers import create_access_token

    return create_access_token(user_id, email, session_id)
