"""Regression test: soft-block config PUT round-trips through the real router.

Save via PUT /api/positions/soft-block-config, then GET the by_pair state:
the stored {enabled, n} must be reflected. Guards the "config does not
persist" class of failures at the HTTP layer.
"""

import pytest
from httpx import ASGITransport, AsyncClient

from app.models import Account, User


@pytest.fixture
def app(mock_db_session):
    from app.database import get_db
    from app.main import app as real_app

    real_app.dependency_overrides[get_db] = mock_db_session
    yield real_app
    real_app.dependency_overrides.clear()


@pytest.fixture
async def owner_setup(db_session):
    user = User(email="sbcfg@example.com", hashed_password="x", is_active=True)
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="SB", type="cex", is_active=True)
    db_session.add(account)
    await db_session.flush()
    await db_session.commit()
    return {"user": user, "account": account}


async def test_put_then_get_reflects_config(app, db_session, owner_setup):
    from app.auth.dependencies import get_current_user

    user = owner_setup["user"]
    account = owner_setup["account"]

    async def _fake_user():
        return user

    app.dependency_overrides[get_current_user] = _fake_user
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            put = await client.put(
                f"/api/positions/soft-block-config?account_id={account.id}",
                json={"enabled": True, "n": 3},
            )
            assert put.status_code == 200, put.text
            body = put.json()
            assert body["enabled"] is True
            assert body["n"] == 3

            get = await client.get(
                f"/api/positions/realized-pnl?account_id={account.id}&by_pair=1"
            )
            assert get.status_code == 200, get.text
            state = get.json()
            assert state["enabled"] is True
            assert state["n"] == 3
    finally:
        app.dependency_overrides.pop(get_current_user, None)
