"""Open-position warnings derived from the cached Coinbase product catalog."""

from collections import OrderedDict
from unittest.mock import AsyncMock

import httpx

import pytest

from app.coinbase_api import public_market_data
from app.models import Account, Position, User
from app.position_routers import untradable_positions_router
from app.position_routers.untradable_positions_router import get_untradable_positions
from app.utils.timeutil import utcnow
pytestmark = pytest.mark.usefixtures("offline_public_api")


@pytest.fixture(autouse=True)
def _clear_absent_product_verdict_cache():
    with untradable_positions_router._catalog_absent_cache_lock:
        untradable_positions_router._catalog_absent_product_verdicts.clear()
    yield
    with untradable_positions_router._catalog_absent_cache_lock:
        untradable_positions_router._catalog_absent_product_verdicts.clear()


async def _user(db, email):
    user = User(email=email, hashed_password="hashed", is_active=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _account(db, owner, name, exchange="coinbase", account_type="cex"):
    account = Account(user_id=owner.id, name=name, type=account_type, exchange=exchange,
                      is_active=True, is_default=True)
    db.add(account)
    await db.flush()
    return account


async def _position(db, owner, account, product_id, status="open"):
    position = Position(
        bot_id=None, user_id=owner.id, account_id=account.id, product_id=product_id,
        status=status, opened_at=utcnow(), initial_quote_balance=1000.0,
        max_quote_allowed=250.0, total_quote_spent=100.0,
        total_base_acquired=1.0, average_buy_price=1.0,
    )
    db.add(position)
    await db.flush()
    return position


def _rows(result):
    return {row["position_id"]: row for row in result}


@pytest.mark.asyncio
async def test_untradable_positions_flags_missing_disabled_and_non_online_products(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_catalog@example.com")
    account = await _account(db_session, owner, "Coinbase")
    absent = await _position(db_session, owner, account, "GRT-BTC")
    disabled = await _position(db_session, owner, account, "COMP-BTC")
    offline = await _position(db_session, owner, account, "IOTX-USD")
    online = await _position(db_session, owner, account, "BTC-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[
            {"product_id": "COMP-BTC", "status": "online", "trading_disabled": True},
            {"product_id": "IOTX-USD", "status": "delisted", "trading_disabled": False},
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.get_product",
        AsyncMock(side_effect=RuntimeError("product proven retired")),
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.is_product_dead",
        lambda product_id: "not_found" if product_id == "GRT-BTC" else None,
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {absent.id, disabled.id, offline.id}
    assert result[absent.id]["reason"]
    assert "trading_disabled" in result[disabled.id]["reason"]
    assert "delisted" in result[offline.id]["reason"]
    assert online.id not in result


@pytest.mark.asyncio
async def test_untradable_positions_kind_distinguishes_dead_from_paused(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_kind@example.com")
    account = await _account(db_session, owner, "Coinbase")
    dead = await _position(db_session, owner, account, "GRT-BTC")
    offline = await _position(db_session, owner, account, "IOTX-USD")
    disabled = await _position(db_session, owner, account, "COMP-BTC")
    online = await _position(db_session, owner, account, "BTC-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[
            {"product_id": "IOTX-USD", "status": "offline"},
            {"product_id": "COMP-BTC", "status": "online", "trading_disabled": True},
            {"product_id": "BTC-USD", "status": "online"},
        ]),
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.get_product",
        AsyncMock(side_effect=RuntimeError("product proven retired")),
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.is_product_dead",
        lambda product_id: "not_found" if product_id == "GRT-BTC" else None,
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert result[dead.id]["kind"] == "dead"
    assert result[offline.id]["kind"] == "paused"
    assert result[disabled.id]["kind"] == "paused"
    assert online.id not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog", [[], None])
async def test_untradable_positions_empty_catalog_fails_open(db_session, monkeypatch, catalog):
    owner = await _user(db_session, f"untradable_empty_{catalog is None}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=catalog),
    )

    result = await get_untradable_positions(db=db_session, current_user=owner)

    assert result == []
    assert position.id not in _rows(result)


@pytest.mark.asyncio
async def test_untradable_positions_catalog_failure_fails_open(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_failure@example.com")
    account = await _account(db_session, owner, "Coinbase")
    await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(side_effect=RuntimeError("catalog unavailable")),
    )

    assert await get_untradable_positions(db=db_session, current_user=owner) == []


@pytest.mark.asyncio
async def test_untradable_positions_only_flags_open_coinbase_accounts_and_owned_accounts(
    db_session, monkeypatch,
):
    owner = await _user(db_session, "untradable_scope_owner@example.com")
    other_user = await _user(db_session, "untradable_scope_other@example.com")
    coinbase = await _account(db_session, owner, "Coinbase")
    bybit = await _account(db_session, owner, "Bybit", exchange="bybit")
    other_coinbase = await _account(db_session, other_user, "Other Coinbase")
    own_open = await _position(db_session, owner, coinbase, "GRT-BTC")
    dex_open = await _position(db_session, owner, bybit, "GRT-BTC")
    other_open = await _position(db_session, other_user, other_coinbase, "GRT-BTC")
    closed = await _position(db_session, owner, coinbase, "GRT-BTC", status="closed")
    cancelled = await _position(db_session, owner, coinbase, "GRT-BTC", status="cancelled")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {own_open.id}
    assert dex_open.id not in result
    assert other_open.id not in result
    assert closed.id not in result
    assert cancelled.id not in result


@pytest.mark.asyncio
async def test_untradable_positions_recognizes_only_coinbase_cex_and_paper_venues(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_venues@example.com")
    cex_null = await _account(db_session, owner, "Paper CEX null", exchange=None)
    cex_paper = await _account(db_session, owner, "Paper CEX", exchange="paper")
    cex_coinbase = await _account(db_session, owner, "Coinbase CEX")
    dex_null = await _account(db_session, owner, "DEX", exchange=None, account_type="dex")
    cex_bybit = await _account(db_session, owner, "Bybit CEX", exchange="bybit")
    positions = [
        await _position(db_session, owner, cex_null, "NULL-USD"),
        await _position(db_session, owner, cex_paper, "PAPER-USD"),
        await _position(db_session, owner, cex_coinbase, "COINBASE-USD"),
        await _position(db_session, owner, dex_null, "DEX-USD"),
        await _position(db_session, owner, cex_bybit, "BYBIT-USD"),
    ]
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {positions[0].id, positions[1].id, positions[2].id}


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["cancel_only", "view_only", "trading_disabled"])
async def test_untradable_positions_flags_sell_blocking_flags(db_session, monkeypatch, flag):
    owner = await _user(db_session, f"untradable_blocking_{flag}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "BLOCKED-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BLOCKED-USD", "status": "online", flag: True}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert position.id in result
    assert flag in result[position.id]["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["limit_only", "post_only", "auction_mode"])
async def test_untradable_positions_does_not_flag_sellable_restricted_modes(db_session, monkeypatch, flag):
    owner = await _user(db_session, f"untradable_sellable_{flag}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "SELLABLE-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "SELLABLE-USD", "status": "online", flag: True}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert position.id not in result


@pytest.mark.asyncio
async def test_untradable_positions_fails_open_when_absent_product_is_live(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_stale_catalog@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    public_market_data.clear_product_dead("GRT-BTC")
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(return_value={"product_id": "GRT-BTC", "status": "online"})
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.get_product", get_product,
    )

    result = await get_untradable_positions(db=db_session, current_user=owner)

    assert result == []
    get_product.assert_awaited_once_with("GRT-BTC")
    assert position.status == "open"
    public_market_data.clear_product_dead("GRT-BTC")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    httpx.TimeoutException("lookup timed out"),
    httpx.HTTPStatusError(
        "429 rate limited", request=httpx.Request("GET", "https://coinbase.test/product"),
        response=httpx.Response(429),
    ),
    httpx.HTTPStatusError(
        "503 unavailable", request=httpx.Request("GET", "https://coinbase.test/product"),
        response=httpx.Response(503),
    ),
])
async def test_untradable_positions_does_not_flag_absent_product_without_dead_proof(
    db_session, monkeypatch, failure,
):
    failure_id = str(failure.response.status_code) if isinstance(failure, httpx.HTTPStatusError) else "timeout"
    owner = await _user(db_session, f"untradable_no_proof_{failure_id}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(side_effect=failure)
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.get_product", get_product,
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.is_product_dead",
        lambda _product_id: None,
    )

    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    get_product.assert_awaited_once_with("GRT-BTC")


@pytest.mark.asyncio
async def test_untradable_positions_resolves_cached_dead_proof_without_product_request(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_dedupe@example.com")
    account = await _account(db_session, owner, "Coinbase")
    first = await _position(db_session, owner, account, "GRT-BTC")
    second = await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(side_effect=RuntimeError("proof recorded by shared classifier"))
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.get_product", get_product,
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.is_product_dead",
        lambda _product_id: "not_found",
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {first.id, second.id}
    get_product.assert_not_awaited()


@pytest.mark.asyncio
async def test_untradable_positions_caps_absent_product_verification(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_cap@example.com")
    account = await _account(db_session, owner, "Coinbase")
    positions = [
        await _position(db_session, owner, account, f"PAIR-{index}-USD") for index in range(21)
    ]
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(side_effect=RuntimeError("no proof"))
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.get_product", get_product,
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.public_market_data.is_product_dead",
        lambda _product_id: None,
    )

    result = await get_untradable_positions(db=db_session, current_user=owner)

    assert result == []
    assert get_product.await_count == 20
    assert positions[20].product_id == "PAIR-20-USD"


@pytest.mark.asyncio
async def test_untradable_positions_verifies_uncached_ids_after_cached_prefix(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_cached_prefix@example.com")
    account = await _account(db_session, owner, "Coinbase")
    positions = [
        await _position(db_session, owner, account, f"PREFIX-{index}-USD") for index in range(25)
    ]
    await db_session.commit()
    clock = [100.0]
    monkeypatch.setattr(untradable_positions_router, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        untradable_positions_router,
        "_catalog_absent_product_verdicts",
        OrderedDict((f"PREFIX-{index}-USD", ("alive", 400.0)) for index in range(20)),
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(return_value={"status": "online"})
    monkeypatch.setattr(public_market_data, "get_product", get_product)
    monkeypatch.setattr(public_market_data, "is_product_dead", lambda _pid: None)

    result = await get_untradable_positions(db=db_session, current_user=owner)

    assert result == []
    assert {call.args[0] for call in get_product.await_args_list} == {
        f"PREFIX-{index}-USD" for index in range(20, 25)
    }
    assert len(positions) == 25


@pytest.mark.asyncio
async def test_untradable_positions_new_verification_budget_rotates_across_polls(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_rotation@example.com")
    account = await _account(db_session, owner, "Coinbase")
    for index in range(45):
        await _position(db_session, owner, account, f"ROTATE-{index}-USD")
    await db_session.commit()
    clock = [100.0]
    monkeypatch.setattr(untradable_positions_router, "monotonic", lambda: clock[0])
    monkeypatch.setattr(untradable_positions_router, "_catalog_absent_product_verdicts", OrderedDict())
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(return_value={"status": "online"})
    monkeypatch.setattr(public_market_data, "get_product", get_product)
    monkeypatch.setattr(public_market_data, "is_product_dead", lambda _pid: None)

    for expected_calls in (20, 40, 45, 45):
        assert await get_untradable_positions(db=db_session, current_user=owner) == []
        assert get_product.await_count == expected_calls


@pytest.mark.asyncio
async def test_untradable_positions_checks_dead_proof_after_new_verification_cap(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_dead_after_cap@example.com")
    account = await _account(db_session, owner, "Coinbase")
    for index in range(20):
        await _position(db_session, owner, account, f"NEW-{index}-USD")
    for index in range(20):
        await _position(db_session, owner, account, f"CACHED-{index}-USD")
    dead = await _position(db_session, owner, account, "RETIRED-USD")
    await db_session.commit()
    clock = [100.0]
    monkeypatch.setattr(untradable_positions_router, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        untradable_positions_router,
        "_catalog_absent_product_verdicts",
        OrderedDict((f"CACHED-{index}-USD", ("alive", 400.0)) for index in range(20)),
    )
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(return_value={"status": "online"})
    monkeypatch.setattr(public_market_data, "get_product", get_product)
    monkeypatch.setattr(
        public_market_data, "is_product_dead",
        lambda product_id: "not_found" if product_id == "RETIRED-USD" else None,
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert dead.id in result
    assert {call.args[0] for call in get_product.await_args_list} == {
        f"NEW-{index}-USD" for index in range(20)
    }


@pytest.mark.asyncio
async def test_untradable_positions_dead_product_poll_reuses_negative_cache(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_dead_poll@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "DEAD-CACHE-USD")
    await db_session.commit()
    public_market_data.clear_product_dead("DEAD-CACHE-USD")
    monkeypatch.setattr(untradable_positions_router, "_catalog_absent_product_verdicts", OrderedDict())
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    physical_request = AsyncMock(side_effect=httpx.HTTPStatusError(
        "retired", request=httpx.Request("GET", "https://coinbase.test/product/DEAD-CACHE-USD"),
        response=httpx.Response(
            404, json={"error": "NOT_FOUND", "message": "Product DEAD-CACHE-USD not supported"},
        ),
    ))
    monkeypatch.setattr(public_market_data, "_public_request", physical_request)

    try:
        first = _rows(await get_untradable_positions(db=db_session, current_user=owner))
        second = _rows(await get_untradable_positions(db=db_session, current_user=owner))
        assert position.id in first and position.id in second
        assert physical_request.await_count == 1
    finally:
        public_market_data.clear_product_dead("DEAD-CACHE-USD")


@pytest.mark.asyncio
async def test_untradable_positions_absent_alive_result_is_cached_for_300s(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_alive_ttl@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "LIVE-USD")
    await db_session.commit()
    clock = [100.0]
    monkeypatch.setattr(untradable_positions_router, "monotonic", lambda: clock[0], raising=False)
    monkeypatch.setattr(untradable_positions_router, "_catalog_absent_product_verdicts", OrderedDict())
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(return_value={"product_id": "LIVE-USD", "status": "online"})
    monkeypatch.setattr(public_market_data, "get_product", get_product)
    monkeypatch.setattr(public_market_data, "is_product_dead", lambda _pid: None)

    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    assert get_product.await_count == 1
    clock[0] += 301
    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    assert get_product.await_count == 2
    assert position.status == "open"


@pytest.mark.asyncio
async def test_untradable_positions_nonproof_failure_cache_expires_within_60s(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_unknown_ttl@example.com")
    account = await _account(db_session, owner, "Coinbase")
    await _position(db_session, owner, account, "UNKNOWN-USD")
    await db_session.commit()
    clock = [500.0]
    monkeypatch.setattr(untradable_positions_router, "monotonic", lambda: clock[0], raising=False)
    monkeypatch.setattr(untradable_positions_router, "_catalog_absent_product_verdicts", OrderedDict())
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )
    get_product = AsyncMock(side_effect=httpx.TimeoutException("timeout"))
    monkeypatch.setattr(public_market_data, "get_product", get_product)
    monkeypatch.setattr(public_market_data, "is_product_dead", lambda _pid: None)

    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    clock[0] += 30
    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    assert get_product.await_count == 1
    clock[0] += 31
    assert await get_untradable_positions(db=db_session, current_user=owner) == []
    assert get_product.await_count == 2
