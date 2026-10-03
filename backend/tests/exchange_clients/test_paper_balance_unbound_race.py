"""The UNBOUND paper-balance write path must not lose an update.

The defect
----------
``PaperTradingClient``'s three write paths that run with NO bound trading
session -- ``adjust_balance``, ``convert_currency`` and ``place_order`` --
did the read-modify-write like this:

    _reload_balances()   -> opens a FRESH session, SELECT ... FOR UPDATE,
                             reads the blob, then the session CLOSES, which
                             COMMITS and RELEASES the row lock
    ...mutate self.balances (a value computed from that earlier read)...
    _save_balances()     -> opens a SECOND session, re-locks, and
                             blind-writes self.balances

The row lock therefore protected nothing: it was released and re-taken
around a value that was computed before the release. A web deposit
(``PROCESS_ROLE=web``, ``deposit_to_paper_account``) that commits inside
that window is silently overwritten. This is a REGRESSION in guard strength
against aa0e1d6a, which at least serialised in-process.

The fix: on the unbound path the reload, the mutation and the save happen
inside ONE session whose transaction holds the row lock from the read
through the write to the commit.

Why these tests are not the ones already in the suite
-----------------------------------------------------
``test_paper_balance_row_lock.py`` proves the row lock BLOCKS. Blocking is
not the same as not losing an update -- the same file's own writer_a /
writer_b pair has to re-read after unblocking to get the arithmetic right,
and the production code under test does not. Every test here asserts the
PROPERTY ("both deltas survive"), not the mechanism, so it fails on the
pre-fix code by losing a delta rather than by erroring.

DETERMINISM: the interleaving is placed with an explicit rendezvous. The
client's reload wrapper publishes a "reloaded" event and then yields the
event loop, so the racing deposit starts -- and has ample time to finish --
while the client is provably parked between its read and its write. On the
pre-fix code the deposit commits in that window and the client's blind write
then discards it. On the fixed code the client's transaction still holds the
row lock there, so the deposit is still blocked when the client writes.
The wait is a bounded yield, not a correctness claim: a sleep of 0.25s is
far longer than a local two-statement PostgreSQL round trip takes, and the
fixed path simply spends it blocked on the lock.
"""

import asyncio
import json

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.exchange_clients import paper_balance_locking, paper_trading_client
from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.models import Account, User
from app.utils.timeutil import utcnow

# How long the client's reload wrapper yields the loop so a racing writer can
# get all the way to its COMMIT. Local PostgreSQL does this in single-digit
# milliseconds; 0.25s is slack for a loaded box, and on the fixed path it is
# simply time spent blocked on the row lock the client is holding.
RIVAL_WINDOW_SECONDS = 0.25


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pg_only(async_engine):
    """Skip unless the test DB is real PostgreSQL.

    SQLite has no row-level locking at all (one database-wide write lock), so
    it cannot exhibit -- or rule out -- a lost update of the shape under test.
    """
    dialect = async_engine.dialect.name
    if dialect not in ("postgresql", "postgres"):
        pytest.skip(
            "a lost update across sessions needs real SELECT ... FOR UPDATE; "
            f"the test DB is {dialect!r}, which has no row-level locking. Run "
            "with TEST_DATABASE_URL=postgresql+asyncpg://... to exercise this "
            "path."
        )


async def _make_funded_account(db, *, balances=None):
    user = User(
        email="unbound-race@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db.add(user)
    await db.flush()
    account = Account(
        user_id=user.id,
        name="Unbound Race",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances=json.dumps(balances or {"USD": 100.0, "USDC": 0.0, "BTC": 1.0}),
    )
    db.add(account)
    await db.commit()
    return user, account


@pytest.fixture
def per_call_session_maker(async_engine):
    """One DB session per caller, as FastAPI's per-request ``get_db`` gives."""
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)


async def _stored(db, account):
    fresh = await db.get(Account, account.id)
    await db.refresh(fresh)
    return json.loads(fresh.paper_balances)


class _StubPriceClient:
    """Paper fills need a price; none of this is about the price."""

    async def get_current_price(self, product_id):
        return 0.05


async def _deposit(session_maker, user, currency, amount):
    """The OTHER writer: the web process's deposit endpoint, on its own session."""
    from app.routers.paper_trading_router import deposit_to_paper_account

    async with session_maker() as db:
        result = await deposit_to_paper_account(
            currency, amount, current_user=user, db=db
        )
        assert result["success"] is True
        return result


def _park_after_reload(client, reloaded):
    """Make the client's read-modify-write window observable and generous.

    Wraps ``_reload_balances`` so that the moment the fresh blob has been read,
    ``reloaded`` is published and the loop is yielded long enough for a rival
    writer to reach its own COMMIT. This is the window the pre-fix code left
    unguarded; on the fixed code the same window is still inside the
    transaction that holds the row lock.
    """
    real_reload = client._reload_balances

    async def _reload_and_yield():
        fresh = await real_reload()
        reloaded.set()
        await asyncio.sleep(RIVAL_WINDOW_SECONDS)
        return fresh

    client._reload_balances = _reload_and_yield


# ---------------------------------------------------------------------------
# 1. adjust_balance, unbound, racing a web deposit
# ---------------------------------------------------------------------------


class TestUnboundAdjustBalanceRacingDeposit:
    @pytest.mark.asyncio
    async def test_both_deltas_survive(
        self, async_engine, db_session, per_call_session_maker
    ):
        """100 USD, +25 from the trader and +50 from a web deposit -> 175.

        Both writes are read-modify-write on the same JSON blob, from two
        separate sessions, exactly as the two production processes do it.
        """
        _pg_only(async_engine)
        user, account = await _make_funded_account(db_session)

        client = PaperTradingClient(
            account,
            session_maker=per_call_session_maker,
            real_client=_StubPriceClient(),
        )
        reloaded = asyncio.Event()

        async def trader():
            _park_after_reload(client, reloaded)
            await client.adjust_balance("USD", 25.0)

        task_trader = asyncio.create_task(trader())
        await asyncio.wait_for(reloaded.wait(), timeout=10)
        await asyncio.wait_for(
            _deposit(per_call_session_maker, user, "USD", 50.0), timeout=10
        )
        await asyncio.wait_for(task_trader, timeout=10)

        balances = await _stored(db_session, account)
        assert balances["USD"] == 175.0, (
            "lost update: the trader's +25 and the web deposit's +50 did not "
            f"both survive (persisted USD {balances['USD']!r}, expected 175.0; "
            "the deposit's write was overwritten by a value computed before "
            "the row lock was released)"
        )


# ---------------------------------------------------------------------------
# 2. convert_currency, unbound, racing a web deposit
# ---------------------------------------------------------------------------


class TestUnboundConvertCurrencyRacingDeposit:
    @pytest.mark.asyncio
    async def test_both_deltas_survive(
        self, async_engine, db_session, per_call_session_maker
    ):
        """Convert 40 USD -> USDC while a web deposit of +50 USD lands.

        The conversion moves value between two currencies in the same blob,
        and the deposit adds a third currency's worth -- so a blind write of
        the pre-read blob loses the deposit, and a blind write of the
        post-conversion blob loses nothing but is still unguarded.
        """
        _pg_only(async_engine)
        user, account = await _make_funded_account(db_session)

        client = PaperTradingClient(
            account,
            session_maker=per_call_session_maker,
            real_client=_StubPriceClient(),
        )
        reloaded = asyncio.Event()

        async def trader():
            _park_after_reload(client, reloaded)
            result = await client.convert_currency("USD", "USDC", 40.0)
            assert result["success"] is True

        task_trader = asyncio.create_task(trader())
        await asyncio.wait_for(reloaded.wait(), timeout=10)
        await asyncio.wait_for(
            _deposit(per_call_session_maker, user, "USD", 50.0), timeout=10
        )
        await asyncio.wait_for(task_trader, timeout=10)

        balances = await _stored(db_session, account)
        # 100 - 40 + 50 = 110 USD, and 40 USDC converted.
        assert balances["USD"] == 110.0, (
            "lost update on the unbound convert_currency path: the deposit "
            f"did not survive (persisted USD {balances['USD']!r}, expected "
            "110.0 = 100 - 40 + 50)"
        )
        assert balances["USDC"] == 40.0


# ---------------------------------------------------------------------------
# 3. place_order outside use_db_session must take the guarded path
# ---------------------------------------------------------------------------


class _SessionCountingSessionMaker:
    """A session maker that records the identity of every session it opens."""

    def __init__(self, inner):
        self._inner = inner
        self.opened = []

    def __call__(self, *args, **kwargs):
        session = self._inner(*args, **kwargs)
        self.opened.append(session)
        return session

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestPlaceOrderOutsideUseDbSessionUsesOneSession:
    @pytest.mark.asyncio
    async def test_single_session_holds_the_lock_from_read_to_commit(
        self, async_engine, db_session, per_call_session_maker, monkeypatch
    ):
        """place_order with no bound session: one session, read -> write -> commit.

        ``_reload_balances`` and ``_save_balances`` used to run on two
        DIFFERENT sessions, with the row lock released in between. Asserted by
        identity, not by timing: the session that took ``SELECT ... FOR
        UPDATE`` must be the same session whose transaction commits, and it
        must be the only session the call opens.
        """
        _pg_only(async_engine)
        user, account = await _make_funded_account(db_session)

        counting = _SessionCountingSessionMaker(per_call_session_maker)
        client = PaperTradingClient(
            account, session_maker=counting, real_client=_StubPriceClient()
        )

        locked_sessions = []
        committed_sessions = []
        real_lock = paper_balance_locking.lock_account_row
        real_commit = AsyncSession.commit

        async def spy_lock(db, account_id):
            locked_sessions.append(db)
            return await real_lock(db, account_id)

        async def spy_commit(self):
            committed_sessions.append(self)
            return await real_commit(self)

        monkeypatch.setattr(paper_balance_locking, "lock_account_row", spy_lock)
        monkeypatch.setattr(AsyncSession, "commit", spy_commit)

        result = await asyncio.wait_for(
            client.place_order(
                product_id="ETH-BTC", side="buy", order_type="market", size=1.0
            ),
            timeout=15,
        )
        assert result["success"] is True

        opened = counting.opened
        assert len(opened) == 1, (
            "place_order outside use_db_session opened "
            f"{len(opened)} sessions; the unguarded read-modify-write is "
            "back (or the path needs more than one transaction), which "
            "releases the row lock between the read and the write"
        )
        assert locked_sessions, "place_order took no SELECT ... FOR UPDATE at all"
        assert committed_sessions, "place_order never committed"
        assert locked_sessions[0] is opened[0], (
            "the row lock was taken on a session other than the one that "
            "committed the mutated blob"
        )
        assert committed_sessions[-1] is opened[0], (
            "the mutated blob was committed by a session other than the one "
            "that held the row lock"
        )

    @pytest.mark.asyncio
    async def test_order_racing_a_deposit_keeps_both(
        self, async_engine, db_session, per_call_session_maker
    ):
        """A paper buy racing a web deposit must land both, not overwrite."""
        _pg_only(async_engine)
        user, account = await _make_funded_account(db_session)

        client = PaperTradingClient(
            account,
            session_maker=per_call_session_maker,
            real_client=_StubPriceClient(),
        )
        reloaded = asyncio.Event()

        async def trader():
            _park_after_reload(client, reloaded)
            result = await client.place_order(
                product_id="ETH-BTC", side="buy", order_type="market", size=1.0
            )
            assert result["success"] is True

        task_trader = asyncio.create_task(trader())
        await asyncio.wait_for(reloaded.wait(), timeout=10)
        await asyncio.wait_for(
            _deposit(per_call_session_maker, user, "USD", 50.0), timeout=10
        )
        await asyncio.wait_for(task_trader, timeout=10)

        # The order buys ETH with BTC, so the two writers touch DIFFERENT
        # currencies of the same blob -- which is what makes a lost update
        # here a total loss of the order rather than a wrong total.
        balances = await _stored(db_session, account)
        assert balances["USD"] == 150.0, (
            "lost update on the unbound place_order path: the deposit did not "
            f"survive (persisted USD {balances['USD']!r}, expected 150.0 = "
            "100 + 50)"
        )
        assert balances["BTC"] == pytest.approx(0.95), (
            "lost update on the unbound place_order path: the order's own "
            f"spend did not survive (persisted BTC {balances['BTC']!r}, "
            "expected 0.95 = 1.0 - 0.05 at the stub price)"
        )
        assert balances["ETH"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 4. The BOUND save must not depend on call order
# ---------------------------------------------------------------------------


class TestBoundSaveIsOrderIndependent:
    @pytest.mark.asyncio
    async def test_bound_save_uses_the_shared_account_select_helper(
        self, db_session, per_call_session_maker, monkeypatch
    ):
        """``_save_balances`` on the bound session goes through the shared helper.

        It used to hand-roll ``select(Account).where(...)`` with NO
        ``populate_existing``, which is correct only because the reload always
        ran first. When the session's identity map already holds a STALE
        Account (the reload ran in a different session, or another writer
        committed since), that plain SELECT returns the stale instance and the
        write is computed from it. The shared account-select helper refreshes
        the row, so the result no longer depends on what ran before.
        """
        _user, account = await _make_funded_account(db_session)

        used = []
        real_read_account_row = paper_balance_locking.read_account_row

        async def spy(db, account_id):
            used.append(account_id)
            return await real_read_account_row(db, account_id)

        monkeypatch.setattr(
            paper_trading_client, "read_account_row", spy, raising=True
        )

        client = PaperTradingClient(
            account, session_maker=per_call_session_maker,
            real_client=_StubPriceClient(),
        )

        async with per_call_session_maker() as stale_session:
            # Put a STALE copy of the row in this session's identity map.
            stale = await real_read_account_row(stale_session, account.id)
            assert stale is not None
            assert json.loads(stale.paper_balances)["USD"] == 100.0

            # Another session commits a different value.
            async with per_call_session_maker() as writer:
                row = await real_read_account_row(writer, account.id)
                row.paper_balances = json.dumps({"USD": 175.0, "USDC": 0.0, "BTC": 1.0})
                await writer.commit()

            # The client's own view is the fresh one, as _reload_balances would
            # have produced; the save must not resurrect the stale 100.0.
            client.balances = {"USD": 200.0, "USDC": 0.0, "BTC": 1.0}
            with client.use_db_session(stale_session):
                await client._save_balances()
                await stale_session.commit()

        assert account.id in used, (
            "the bound _save_balances hand-rolled its own Account SELECT "
            "instead of the shared account-select helper, so correctness "
            "depends on the reload having run first in this session"
        )

        balances = await _stored(db_session, account)
        assert balances["USD"] == 200.0, (
            f"bound save persisted {balances['USD']!r}, expected the client's "
            "200.0"
        )
