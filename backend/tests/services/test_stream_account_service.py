"""Account eligibility must never borrow another account's streaming support."""
import pytest

from app.models import Account, User


@pytest.mark.asyncio
async def test_stream_eligibility_is_exact_account_scoped(db_session):
    from app.services.stream_account_service import stream_account_eligible
    users = [User(email=f'stream-scope-{i}@example.com', hashed_password='hash') for i in range(2)]
    db_session.add_all(users)
    await db_session.flush()
    accounts = [
        Account(user_id=users[0].id, name='Unsupported', type='cex', exchange='bybit'),
        Account(user_id=users[0].id, name='Same owner', type='cex', exchange='coinbase'),
        Account(user_id=users[1].id, name='Other owner', type='cex', exchange='coinbase'),
        Account(user_id=users[0].id, name='Paper', type='cex', exchange='paper', is_paper_trading=True),
        Account(user_id=users[0].id, name='Inactive', type='cex', exchange='coinbase', is_active=False),
        Account(user_id=users[0].id, name='Wallet', type='dex', exchange=None),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    eligibility = [await stream_account_eligible(db_session, a.id) for a in accounts]
    assert eligibility == [False, True, True, True, False, False]
    assert await stream_account_eligible(db_session, 999999) is False
    assert await stream_account_eligible(db_session, None) is False
