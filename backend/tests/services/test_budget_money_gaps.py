"""Pins the money-path gaps the mutation audit found in budget_calculator.

Covers: the own-bot exclusion from reserved sums (two real bots), the exact
USD/USDC/USDT total, the exact-equality sufficiency boundary (USD and BTC), and
the shortfall figures in the insufficiency messages. Mocks only.
"""

from unittest.mock import MagicMock, patch

import pytest

from app.models import Account, Bot, User
from app.services.budget_calculator import (
    calculate_available_btc,
    validate_bidirectional_budget,
)


async def _account(db_session, email):
    user = User(email=email, hashed_password="hash", is_active=True)
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Budget", type="cex",
                      is_active=True, is_default=True)
    db_session.add(account)
    await db_session.flush()
    return user, account


def _bidi_bot(user, account, name):
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name,
        strategy_type="dca_grid", strategy_config={"enable_bidirectional": "true"},
        is_active=True, reserved_usd_for_longs=0.0, reserved_btc_for_shorts=0.0,
    )
    return bot


@pytest.mark.asyncio
async def test_own_bot_is_excluded_and_the_other_bot_still_counts(db_session):
    user, account = await _account(db_session, "own-excl@test.com")
    caller = _bidi_bot(user, account, "Caller")
    other = _bidi_bot(user, account, "Other")
    db_session.add_all([caller, other])
    await db_session.flush()
    reserved = {caller.id: 2.0, other.id: 3.0}

    with patch.object(Bot, "get_total_reserved_btc",
                      new=lambda self, price: reserved[self.id]):
        excluding_caller = await calculate_available_btc(
            db_session, 10.0, 50000.0, account_id=account.id, exclude_bot_id=caller.id)
        counting_all = await calculate_available_btc(
            db_session, 10.0, 50000.0, account_id=account.id)

    assert excluding_caller == pytest.approx(7.0)  # only the other bot's 3.0 reserved
    assert counting_all == pytest.approx(5.0)      # both bots reserved (2.0 + 3.0)


def _exchange(balances):
    """Live-shaped exchange mock: per-currency ABC balance methods.

    ``validate_bidirectional_budget`` fetches raw balances through
    ``get_usd/usdc/usdt/btc_balance`` (every live client requires an
    ``account_id`` on ``get_account()``, so the validator never calls it).
    """
    exchange = MagicMock()

    async def _get_account(account_id):
        return balances

    async def _usd():
        return balances.get("USD", 0.0)

    async def _usdc():
        return balances.get("USDC", 0.0)

    async def _usdt():
        return balances.get("USDT", 0.0)

    async def _btc():
        return balances.get("BTC", 0.0)

    exchange.get_account = _get_account
    exchange.get_usd_balance = _usd
    exchange.get_usdc_balance = _usdc
    exchange.get_usdt_balance = _usdt
    exchange.get_btc_balance = _btc
    return exchange


@pytest.mark.asyncio
async def test_usd_total_adds_usd_usdc_and_usdt_each_once(db_session):
    bot = MagicMock(account_id=1, id=1)
    with patch("app.services.exchange_service.get_exchange_client_for_account",
               return_value=_exchange({"USD": 100.0, "USDC": 200.0, "USDT": 400.0, "BTC": 1.0})), \
            patch("app.services.budget_calculator.calculate_available_usd") as usd, \
            patch("app.services.budget_calculator.calculate_available_btc", return_value=1.0):
        usd.return_value = 700.0
        await validate_bidirectional_budget(
            db_session, bot, required_usd=1.0, required_btc=0.0, current_btc_price=50000.0)
    assert usd.call_args.args[1] == pytest.approx(700.0)


@pytest.mark.asyncio
async def test_usd_exactly_sufficient_is_valid_one_cent_short_is_not(db_session):
    bot = MagicMock(account_id=1, id=1)

    async def _run(required):
        with patch("app.services.exchange_service.get_exchange_client_for_account",
                   return_value=_exchange({"USD": 0.0, "USDC": 0.0, "USDT": 0.0, "BTC": 0.0})), \
                patch("app.services.budget_calculator.calculate_available_usd", return_value=8000.0), \
                patch("app.services.budget_calculator.calculate_available_btc", return_value=1.0):
            return await validate_bidirectional_budget(
                db_session, bot, required_usd=required, required_btc=0.0, current_btc_price=1.0)

    assert (await _run(8000.0))[0] is True
    assert (await _run(8000.01))[0] is False


@pytest.mark.asyncio
async def test_btc_exactly_sufficient_is_valid_one_satoshi_short_is_not(db_session):
    bot = MagicMock(account_id=1, id=1)

    async def _run(required):
        with patch("app.services.exchange_service.get_exchange_client_for_account",
                   return_value=_exchange({"USD": 0.0, "USDC": 0.0, "USDT": 0.0, "BTC": 1.0})), \
                patch("app.services.budget_calculator.calculate_available_usd", return_value=0.0), \
                patch("app.services.budget_calculator.calculate_available_btc", return_value=0.8):
            return await validate_bidirectional_budget(
                db_session, bot, required_usd=0.0, required_btc=required, current_btc_price=1.0)

    assert (await _run(0.8))[0] is True
    assert (await _run(0.8 + 1e-8))[0] is False


@pytest.mark.asyncio
async def test_usd_shortfall_message_states_the_reserved_amount(db_session):
    bot = MagicMock(account_id=1, id=1)
    with patch("app.services.exchange_service.get_exchange_client_for_account",
               return_value=_exchange({"USD": 10000.0, "USDC": 0.0, "USDT": 0.0, "BTC": 1.0})), \
            patch("app.services.budget_calculator.calculate_available_usd", return_value=8000.0), \
            patch("app.services.budget_calculator.calculate_available_btc", return_value=1.0):
        ok, msg = await validate_bidirectional_budget(
            db_session, bot, required_usd=9000.0, required_btc=0.0, current_btc_price=1.0)
    assert ok is False
    assert "$2000.00 reserved by other bidirectional bots" in msg


@pytest.mark.asyncio
async def test_btc_shortfall_message_states_the_reserved_amount(db_session):
    bot = MagicMock(account_id=1, id=1)
    with patch("app.services.exchange_service.get_exchange_client_for_account",
               return_value=_exchange({"USD": 0.0, "USDC": 0.0, "USDT": 0.0, "BTC": 1.0})), \
            patch("app.services.budget_calculator.calculate_available_usd", return_value=0.0), \
            patch("app.services.budget_calculator.calculate_available_btc", return_value=0.8):
        ok, msg = await validate_bidirectional_budget(
            db_session, bot, required_usd=0.0, required_btc=0.9, current_btc_price=1.0)
    assert ok is False
    assert "(0.20000000 BTC reserved by other bidirectional bots)" in msg
