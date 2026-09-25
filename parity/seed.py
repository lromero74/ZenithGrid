"""Deterministic seed data for the parity suite.

Fixed ids, emails, and timestamps so both backends see byte-identical data.
Grows as routes are ported: add the rows a new scenario needs here.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

T0 = datetime(2026, 9, 1, 12, 0, 0)
PASSWORD = "Parity-Passw0rd!"

ADMIN_ID, USER_ID, INACTIVE_ID, OTHER_ID, BULK_REVOKED_ID, EXPIRED_MEMBER_ID = 1, 2, 3, 4, 5, 6
USER_ACCOUNT, ADMIN_ACCOUNT = 1, 2
USER_BOT, ADMIN_BOT, USER_BOT_NO_ACCOUNT = 10, 11, 12
FAR_FUTURE = datetime(2099, 1, 1)
PAST = datetime(2020, 1, 1)
REVOKED_JTI = "parity-revoked-jti"
SESSION_OK, SESSION_EXPIRED, SESSION_ENDED = (
    "00000000-0000-4000-8000-000000000001",
    "00000000-0000-4000-8000-000000000002",
    "00000000-0000-4000-8000-000000000003",
)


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
            (BULK_REVOKED_ID, "bulk@parity.test", False, True),
            (EXPIRED_MEMBER_ID, "expired@parity.test", False, True),
        ):
            db.add(User(
                id=uid, email=email, hashed_password=hashed, is_active=active,
                is_superuser=superuser, display_name=email.split("@")[0],
                email_verified=True, email_verified_at=T0, mfa_email_enabled=False,
                terms_accepted_at=T0, created_at=T0, updated_at=T0,
            ))
        await db.commit()
        from sqlalchemy import text

        stmts = [
            # Bulk revocation: every token issued before 2099 is dead for user 5.
            f"UPDATE auth.users SET tokens_valid_after = '{FAR_FUTURE}' WHERE id = {BULK_REVOKED_ID}",
            f"UPDATE auth.users SET last_login_at = '{T0}', last_seen_history_count = 7 WHERE id = {USER_ID}",
            # RBAC: user 2 -> 2 groups -> roles -> permissions (overlapping on purpose).
            "INSERT INTO auth.permissions (id, name, description) VALUES "
            "(1, 'bots:read', 'Read bots'), (2, 'bots:write', NULL), (3, 'reports:read', 'Reports'), "
            "(4, 'games:play', NULL), (5, 'social:chat', NULL)",
            f"INSERT INTO auth.roles (id, name, description, is_system, requires_mfa, created_at) VALUES "
            f"(1, 'trader', 'Trades', true, false, '{T0}'), (2, 'viewer', NULL, false, true, '{T0}')",
            f"INSERT INTO auth.groups (id, name, description, is_system, created_at) VALUES "
            f"(1, 'Traders', 'People who trade', true, '{T0}'), (2, 'Observers', NULL, false, '{T0}')",
            "INSERT INTO auth.role_permissions (role_id, permission_id) VALUES (1,1),(1,2),(1,3),(1,5),(2,1),(2,4)",
            "INSERT INTO auth.group_roles (group_id, role_id) VALUES (1,1),(2,2)",
            f"INSERT INTO auth.user_groups (user_id, group_id) VALUES ({USER_ID},1),({USER_ID},2),({OTHER_ID},2)",
            f"INSERT INTO auth.revoked_tokens (jti, user_id, revoked_at, expires_at) VALUES "
            f"('{REVOKED_JTI}', {USER_ID}, '{T0}', '{FAR_FUTURE}')",
            f"INSERT INTO auth.active_sessions (user_id, session_id, created_at, expires_at, is_active) VALUES "
            f"({USER_ID}, '{SESSION_OK}', '{T0}', '{FAR_FUTURE}', true), "
            f"({USER_ID}, '{SESSION_EXPIRED}', '{T0}', '{PAST}', true), "
            f"({USER_ID}, '{SESSION_ENDED}', '{T0}', '{FAR_FUTURE}', false)",
            # Chat: user 2 is in channels 1 (read up to T0) and 2 (never read);
            # channel 3 excludes user 2. Deleted and pre-T0 messages don't count.
            f"INSERT INTO social.chat_channels (id, type, name, created_by, created_at, updated_at) VALUES "
            f"(1, 'dm', NULL, {USER_ID}, '{T0}', '{T0}'), (2, 'group', 'Traders', {ADMIN_ID}, '{T0}', '{T0}'), "
            f"(3, 'group', 'Admins', {ADMIN_ID}, '{T0}', '{T0}'), (4, 'group', 'Quiet', {ADMIN_ID}, '{T0}', '{T0}')",
            f"INSERT INTO social.chat_channel_members (id, channel_id, user_id, role, last_read_at, joined_at) VALUES "
            f"(1, 1, {USER_ID}, 'member', '{T0}', '{T0}'), (2, 1, {OTHER_ID}, 'member', NULL, '{T0}'), "
            f"(3, 2, {USER_ID}, 'member', NULL, '{T0}'), (4, 3, {ADMIN_ID}, 'admin', NULL, '{T0}'), "
            f"(5, 4, {USER_ID}, 'member', NULL, '{T0}')",
            "INSERT INTO social.chat_messages (id, channel_id, sender_id, content, deleted_at, created_at) VALUES "
            f"(1, 1, {OTHER_ID}, 'old', NULL, '2026-08-31 12:00:00'), "
            f"(2, 1, {OTHER_ID}, 'new1', NULL, '2026-09-02 12:00:00'), "
            f"(3, 1, {OTHER_ID}, 'new2', NULL, '2026-09-03 12:00:00'), "
            f"(4, 1, {OTHER_ID}, 'gone', '2026-09-03 13:00:00', '2026-09-03 12:30:00'), "
            f"(5, 2, {ADMIN_ID}, 'a', NULL, '2026-09-02 09:00:00'), "
            f"(6, 2, {ADMIN_ID}, 'b', NULL, '2026-09-02 10:00:00'), "
            f"(7, 3, {ADMIN_ID}, 'secret', NULL, '2026-09-02 10:00:00')",
            "SELECT setval('social.chat_channels_id_seq', 100)",
            "SELECT setval('social.chat_channel_members_id_seq', 100)",
            "SELECT setval('social.chat_messages_id_seq', 100)",
            # Accounts (no exchange keys, ever: see safety.py) and sharing:
            # user 4 is an active shadow on user 2's account; user 6's
            # membership expired.
            f"INSERT INTO trading.accounts (id, user_id, name, type, is_default, is_active, exchange, "
            f"created_at, updated_at, is_paper_trading) VALUES "
            f"({USER_ACCOUNT}, {USER_ID}, 'User CB', 'cex', true, true, 'coinbase', '{T0}', '{T0}', false), "
            f"({ADMIN_ACCOUNT}, {ADMIN_ID}, 'Admin Paper', 'cex', true, true, 'paper', '{T0}', '{T0}', true)",
            f"INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, "
            f"joined_at, expires_at) VALUES "
            f"(1, {USER_ACCOUNT}, {OTHER_ID}, 'shadow', {USER_ID}, '{T0}', NULL), "
            f"(2, {USER_ACCOUNT}, {EXPIRED_MEMBER_ID}, 'manager', {USER_ID}, '{T0}', '{PAST}')",
            # Bots (created stopped: dev bots must never run).
            f"INSERT INTO trading.bots (id, user_id, name, account_id, exchange_type, strategy_type, "
            f"strategy_config, product_id, product_ids, is_active, created_at, updated_at) VALUES "
            f"({USER_BOT}, {USER_ID}, 'User DCA', {USER_ACCOUNT}, 'cex', 'indicator_based', '{{}}', "
            f"'ETH-USD', '[\"ETH-USD\", \"BTC-USD\"]', false, '{T0}', '{T0}'), "
            f"({ADMIN_BOT}, {ADMIN_ID}, 'Admin Grid', {ADMIN_ACCOUNT}, 'cex', 'grid', '{{}}', "
            f"'BTC-USD', '[\"BTC-USD\"]', false, '{T0}', '{T0}'), "
            f"({USER_BOT_NO_ACCOUNT}, {USER_ID}, 'Orphan', NULL, 'cex', 'indicator_based', '{{}}', "
            f"'SOL-USD', '[\"SOL-USD\"]', false, '{T0}', '{T0}')",
            # AI bot logs: mixed products/positions/times, JSON context, NULLs.
            "INSERT INTO system.ai_bot_logs (id, bot_id, position_id, timestamp, thinking, decision, "
            "confidence, current_price, position_status, product_id, context) VALUES "
            f"(1, {USER_BOT}, NULL, '2026-09-01 10:00:00', 'watching', 'hold', 55.5, 2500.25, 'none', "
            "'ETH-USD', '{\"rsi\": 41.2, \"notes\": [\"a\", \"b\"]}'), "
            f"(2, {USER_BOT}, 7, '2026-09-01 11:30:00.123456', 'entry', 'buy', 80, 2490.1, 'open', "
            "'ETH-USD', NULL), "
            f"(3, {USER_BOT}, NULL, '2026-09-02 09:15:00', 'btc view', 'hold', NULL, NULL, NULL, "
            "'BTC-USD', '{}'), "
            f"(4, {USER_BOT}, 7, '2026-09-03 08:00:00', 'exit', 'sell', 91.25, 2610, 'closed', 'ETH-USD', "
            "'{\"pnl\": 4.2}'), "
            f"(5, {ADMIN_BOT}, NULL, '2026-09-02 12:00:00', 'grid', 'hold', 1, 60000, NULL, 'BTC-USD', NULL)",
            "SELECT setval('trading.accounts_id_seq', 100)",
            "SELECT setval('auth.account_memberships_id_seq', 100)",
            "SELECT setval('trading.bots_id_seq', 100)",
            "SELECT setval('system.ai_bot_logs_id_seq', 100)",
            # Keep sequences ahead of the fixed ids.
            "SELECT setval('auth.users_id_seq', 100)",
            "SELECT setval('auth.groups_id_seq', 100)",
            "SELECT setval('auth.roles_id_seq', 100)",
            "SELECT setval('auth.permissions_id_seq', 100)",
        ]
        for stmt in stmts:
            await db.execute(text(stmt))
        await db.commit()
    await engine.dispose()


def populate(url: str) -> None:
    asyncio.run(_populate(url))


def token(user_id: int, email: str = "x@parity.test", session_id: str | None = None) -> str:
    """Access token minted by the Python backend's own helper."""
    from app.auth_routers.helpers import create_access_token

    return create_access_token(user_id, email, session_id)


def raw_token(claims: dict, secret: str | None = None) -> str:
    """Arbitrary claims, signed like the backend does (or with ``secret``)."""
    from jose import jwt

    from app.config import settings

    return jwt.encode(claims, secret or settings.jwt_secret_key, algorithm="HS256")
