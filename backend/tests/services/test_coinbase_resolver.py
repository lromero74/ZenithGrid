"""
Tests for backend/app/services/coinbase_resolver.py

The single authoritative "resolve the user's real Coinbase client" used by
the position, settings, and system routers (consolidates three previously
drifted copies). Key behaviors under test:
- paper accounts are ALWAYS excluded (they have no real API credentials and
  are typically is_default=True, so including them shadowed the real account)
- include_shared toggles membership-account visibility
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from app.models import Account, User
from app.models.sharing import AccountMembership


async def _make_user(db, email):
    user = User(email=email, hashed_password="hashed", is_active=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _make_account(db, user, name, *, is_paper=False, is_default=False,
                        key="key-name", secret="private-key"):
    account = Account(
        user_id=user.id, name=name, type="cex", exchange="coinbase",
        is_active=True, is_default=is_default, is_paper_trading=is_paper,
        api_key_name=None if is_paper else key,
        api_private_key=None if is_paper else secret,
    )
    db.add(account)
    await db.flush()
    return account


class TestResolveUserCoinbaseClient:
    """Tests for resolve_user_coinbase_client()"""

    @pytest.mark.asyncio
    @patch("app.services.coinbase_resolver.create_exchange_client")
    @patch("app.services.coinbase_resolver.is_encrypted", return_value=False)
    async def test_paper_default_does_not_shadow_real_account(
        self, mock_is_enc, mock_create, db_session,
    ):
        """The drift bug: a default paper account must never be selected over
        the user's real account (paper has no creds → previously 503'd)."""
        from app.services.coinbase_resolver import resolve_user_coinbase_client

        mock_create.return_value = MagicMock()
        user = await _make_user(db_session, "paperdefault@example.com")
        await _make_account(db_session, user, "Paper", is_paper=True, is_default=True)
        real = await _make_account(db_session, user, "Real", is_default=False)

        client = await resolve_user_coinbase_client(db_session, user.id, include_shared=False)
        assert client is mock_create.return_value
        # The client must be scoped to the REAL account, not the paper one
        cfg = mock_create.call_args[0][0]
        assert cfg.coinbase.account_id == real.id

    @pytest.mark.asyncio
    async def test_paper_only_user_raises_503(self, db_session):
        """A paper-only user has no real Coinbase account → 503."""
        from app.services.coinbase_resolver import resolve_user_coinbase_client

        user = await _make_user(db_session, "paperonly@example.com")
        await _make_account(db_session, user, "Paper", is_paper=True, is_default=True)

        with pytest.raises(HTTPException) as exc_info:
            await resolve_user_coinbase_client(db_session, user.id, include_shared=False)
        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    @patch("app.services.coinbase_resolver.create_exchange_client")
    @patch("app.services.coinbase_resolver.is_encrypted", return_value=False)
    async def test_shared_account_visible_only_with_flag(
        self, mock_is_enc, mock_create, db_session,
    ):
        """include_shared=True resolves a membership account; False does not."""
        from app.services.coinbase_resolver import resolve_user_coinbase_client

        mock_create.return_value = MagicMock()
        owner = await _make_user(db_session, "owner-resolver@example.com")
        member = await _make_user(db_session, "member-resolver@example.com")
        shared = await _make_account(db_session, owner, "Owner Real")
        db_session.add(AccountMembership(
            account_id=shared.id, user_id=member.id, role="observer",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()

        client = await resolve_user_coinbase_client(db_session, member.id, include_shared=True)
        assert client is mock_create.return_value
        assert mock_create.call_args[0][0].coinbase.account_id == shared.id

        with pytest.raises(HTTPException) as exc_info:
            await resolve_user_coinbase_client(db_session, member.id, include_shared=False)
        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    async def test_other_users_account_never_leaks_without_membership(self, db_session):
        """Security: another user's account is invisible even with include_shared."""
        from app.services.coinbase_resolver import resolve_user_coinbase_client

        owner = await _make_user(db_session, "owner2-resolver@example.com")
        stranger = await _make_user(db_session, "stranger-resolver@example.com")
        await _make_account(db_session, owner, "Owner Real")

        with pytest.raises(HTTPException) as exc_info:
            await resolve_user_coinbase_client(db_session, stranger.id, include_shared=True)
        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    async def test_missing_credentials_raises_503(self, db_session):
        """A real account with no API creds → 503 with credentials message."""
        from app.services.coinbase_resolver import resolve_user_coinbase_client

        user = await _make_user(db_session, "nocreds-resolver@example.com")
        await _make_account(db_session, user, "Real NoCreds", key=None, secret=None)

        with pytest.raises(HTTPException) as exc_info:
            await resolve_user_coinbase_client(db_session, user.id, include_shared=False)
        assert exc_info.value.status_code == 503
        assert "credentials" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    @patch("app.services.coinbase_resolver.create_exchange_client")
    @patch("app.services.coinbase_resolver.decrypt_value", return_value="decrypted-key")
    @patch("app.services.coinbase_resolver.is_encrypted", return_value=True)
    async def test_encrypted_key_is_decrypted(
        self, mock_is_enc, mock_decrypt, mock_create, db_session,
    ):
        """Encrypted private keys are decrypted before client construction."""
        from app.services.coinbase_resolver import resolve_user_coinbase_client

        mock_create.return_value = MagicMock()
        user = await _make_user(db_session, "enc-resolver@example.com")
        await _make_account(db_session, user, "Enc", secret="gAAAAA_blob")

        await resolve_user_coinbase_client(db_session, user.id, include_shared=False)
        assert mock_create.call_args[0][0].coinbase.private_key == "decrypted-key"


class TestRouterDelegation:
    """Each router's get_coinbase must delegate with its decided scoping flags."""

    @pytest.mark.asyncio
    async def test_position_dependency_is_owner_only(self, db_session):
        from app.position_routers import dependencies as dep

        user = await _make_user(db_session, "flags-pos@example.com")
        with patch(
            "app.position_routers.dependencies.resolve_user_coinbase_client"
        ) as mock_resolve:
            await dep.get_coinbase(db=db_session, current_user=user)
        mock_resolve.assert_awaited_once_with(db_session, user.id, include_shared=False)

    @pytest.mark.asyncio
    async def test_settings_dependency_is_owner_only(self, db_session):
        # settings_router reuses the shared position-routers dependency, so
        # the resolver must be patched where it is looked up, not where the
        # alias is imported.
        from app.routers import settings_router

        user = await _make_user(db_session, "flags-settings@example.com")
        with patch(
            "app.position_routers.dependencies.resolve_user_coinbase_client"
        ) as mock_resolve:
            await settings_router.get_coinbase(db=db_session, current_user=user)
        mock_resolve.assert_awaited_once_with(db_session, user.id, include_shared=False)

    @pytest.mark.asyncio
    async def test_system_dependency_includes_shared(self, db_session):
        from app.routers import system_router

        user = await _make_user(db_session, "flags-system@example.com")
        with patch(
            "app.routers.system_router.resolve_user_coinbase_client"
        ) as mock_resolve:
            await system_router.get_coinbase(db=db_session, current_user=user)
        mock_resolve.assert_awaited_once_with(db_session, user.id, include_shared=True)
