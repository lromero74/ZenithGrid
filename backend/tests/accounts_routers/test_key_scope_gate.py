"""Router-level key-scope gate: live coinbase accounts reject withdraw-capable keys.

Create AND key-update paths probe the key-permissions endpoint; paper accounts
and non-coinbase exchanges are unaffected.
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.models import Account, User


# Test-only probe credentials — never real keys.
TEST_KEY_NAME = "organizations/test-org/apiKeys/test-key-id"
TEST_PRIVATE_KEY = "-----BEGIN EC PRIVATE KEY-----\nTEST\n-----END EC PRIVATE KEY-----\n"


@pytest.fixture
async def test_user(db_session):
    user = User(
        id=1, email="scope@test.com",
        hashed_password="hashed", is_active=True, is_superuser=True,
    )
    db_session.add(user)
    await db_session.flush()
    return user


@pytest.fixture
async def live_coinbase_account(db_session, test_user):
    account = Account(
        id=1, user_id=test_user.id, name="Live Coinbase",
        type="cex", exchange="coinbase", is_default=True, is_active=True,
        is_paper_trading=False,
        api_key_name="old-test-key-name",
        api_private_key="old-test-private-key",
        created_at=utcnow(), updated_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    return account


@pytest.fixture
async def paper_account(db_session, test_user):
    account = Account(
        id=2, user_id=test_user.id, name="Paper",
        type="cex", exchange="coinbase", is_default=False, is_active=True,
        is_paper_trading=True,
        api_key_name="paper-test-key-name",
        api_private_key="paper-test-private-key",
        created_at=utcnow(), updated_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    return account


def _live_create_data(**overrides):
    from app.schemas.accounts import AccountCreate
    fields = {
        "name": "Friend Live", "type": "cex", "exchange": "coinbase",
        "api_key_name": TEST_KEY_NAME, "api_private_key": TEST_PRIVATE_KEY,
    }
    fields.update(overrides)
    return AccountCreate(**fields)


class TestCreateScopeGate:
    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.create_exchange_account", new_callable=AsyncMock)
    async def test_live_rejects_withdraw_capable(self, mock_create, mock_scope, db_session, test_user):
        mock_scope.return_value = "withdraw_capable"
        from app.accounts_routers.accounts_mutation_router import create_account
        with pytest.raises(HTTPException) as exc_info:
            await create_account(
                account_data=_live_create_data(), db=db_session, current_user=test_user,
            )
        assert exc_info.value.status_code == 400
        assert "trade-only" in exc_info.value.detail
        mock_create.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.create_exchange_account", new_callable=AsyncMock)
    async def test_live_trade_only_proceeds(self, mock_create, mock_scope, db_session, test_user):
        mock_scope.return_value = "trade_only"
        mock_create.return_value = Account(
            id=5, user_id=test_user.id, name="Friend Live",
            type="cex", exchange="coinbase", is_default=False, is_active=True,
            created_at=utcnow(), updated_at=utcnow(),
        )
        from app.accounts_routers.accounts_mutation_router import create_account
        result = await create_account(
            account_data=_live_create_data(), db=db_session, current_user=test_user,
        )
        assert result.name == "Friend Live"
        mock_create.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.create_exchange_account", new_callable=AsyncMock)
    async def test_live_invalid_scope_rejected(self, mock_create, mock_scope, db_session, test_user):
        mock_scope.return_value = "invalid"
        from app.accounts_routers.accounts_mutation_router import create_account
        with pytest.raises(HTTPException) as exc_info:
            await create_account(
                account_data=_live_create_data(), db=db_session, current_user=test_user,
            )
        assert exc_info.value.status_code == 400
        mock_create.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.create_exchange_account", new_callable=AsyncMock)
    async def test_non_coinbase_skips_probe(self, mock_create, mock_scope, db_session, test_user):
        mock_create.return_value = Account(
            id=6, user_id=test_user.id, name="ByBit",
            type="cex", exchange="bybit", is_default=False, is_active=True,
            created_at=utcnow(), updated_at=utcnow(),
        )
        from app.accounts_routers.accounts_mutation_router import create_account
        await create_account(
            account_data=_live_create_data(exchange="bybit"), db=db_session, current_user=test_user,
        )
        mock_scope.assert_not_called()
        mock_create.assert_called_once()


class TestUpdateScopeGate:
    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.clear_exchange_client_cache")
    @patch("app.accounts_routers.accounts_mutation_router.encrypt_value", side_effect=lambda v: f"enc:{v}")
    async def test_live_key_rotation_rejects_withdraw_capable(
        self, mock_encrypt, mock_clear, mock_scope, db_session, test_user, live_coinbase_account,
    ):
        mock_scope.return_value = "withdraw_capable"
        from app.accounts_routers.accounts_mutation_router import update_account
        from app.schemas.accounts import AccountUpdate
        with pytest.raises(HTTPException) as exc_info:
            await update_account(
                account_id=live_coinbase_account.id,
                account_data=AccountUpdate(api_key_name=TEST_KEY_NAME, api_private_key=TEST_PRIVATE_KEY),
                db=db_session, current_user=test_user,
            )
        assert exc_info.value.status_code == 400
        assert "trade-only" in exc_info.value.detail
        await db_session.refresh(live_coinbase_account)
        assert live_coinbase_account.api_private_key == "old-test-private-key"

    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.clear_exchange_client_cache")
    @patch("app.accounts_routers.accounts_mutation_router.encrypt_value", side_effect=lambda v: f"enc:{v}")
    async def test_live_key_rotation_trade_only_proceeds(
        self, mock_encrypt, mock_clear, mock_scope, db_session, test_user, live_coinbase_account,
    ):
        mock_scope.return_value = "trade_only"
        from app.accounts_routers.accounts_mutation_router import update_account
        from app.schemas.accounts import AccountUpdate
        result = await update_account(
            account_id=live_coinbase_account.id,
            account_data=AccountUpdate(api_key_name=TEST_KEY_NAME, api_private_key=TEST_PRIVATE_KEY),
            db=db_session, current_user=test_user,
        )
        assert result.id == live_coinbase_account.id
        mock_scope.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.clear_exchange_client_cache")
    @patch("app.accounts_routers.accounts_mutation_router.encrypt_value", side_effect=lambda v: f"enc:{v}")
    async def test_paper_key_rotation_unaffected(
        self, mock_encrypt, mock_clear, mock_scope, db_session, test_user, paper_account,
    ):
        from app.accounts_routers.accounts_mutation_router import update_account
        from app.schemas.accounts import AccountUpdate
        result = await update_account(
            account_id=paper_account.id,
            account_data=AccountUpdate(api_key_name=TEST_KEY_NAME, api_private_key=TEST_PRIVATE_KEY),
            db=db_session, current_user=test_user,
        )
        assert result.id == paper_account.id
        mock_scope.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.accounts_routers.accounts_mutation_router.validate_key_scope", new_callable=AsyncMock)
    @patch("app.accounts_routers.accounts_mutation_router.clear_exchange_client_cache")
    @patch("app.accounts_routers.accounts_mutation_router.encrypt_value", side_effect=lambda v: f"enc:{v}")
    async def test_non_credential_update_skips_probe(
        self, mock_encrypt, mock_clear, mock_scope, db_session, test_user, live_coinbase_account,
    ):
        from app.accounts_routers.accounts_mutation_router import update_account
        from app.schemas.accounts import AccountUpdate
        result = await update_account(
            account_id=live_coinbase_account.id,
            account_data=AccountUpdate(name="Renamed"),
            db=db_session, current_user=test_user,
        )
        assert result.name == "Renamed"
        mock_scope.assert_not_called()
