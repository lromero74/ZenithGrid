"""get_dex_portfolio: result cache, single-flight, stale-while-revalidate, timing log.

Every collaborator is an in-process fake (no RPC, CoinGecko or Coinbase). Time is a
fake monotonic clock injected into app.utils.swr_cache.
"""

import asyncio
import logging
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.cache import api_cache
from app.services import portfolio_fetch_service as pfs
from app.services.portfolio_fetch_service import get_dex_portfolio
from app.utils import swr_cache

RPC_SECRET = "https://eth-mainnet.example.org/v2/SECRETAPIKEY123"
WALLET_A = "0xAAAA000000000000000000000000000000000001"
WALLET_B = "0xBBBB000000000000000000000000000000000002"


class FakeClock:
    def __init__(self):
        self.now = 5000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeDex:
    """Stands in for dex_wallet_service: wallet-specific holdings, call counters, optional gate."""

    def __init__(self):
        self.balance_calls = []
        self.format_calls = 0
        self.gate = None
        self.fail_balance_on = set()
        self.error_on = set()

    async def get_wallet_portfolio(self, chain_id, wallet_address, rpc_url, include_tokens):
        self.balance_calls.append((chain_id, wallet_address, rpc_url))
        n = len(self.balance_calls)
        if self.gate is not None:
            await self.gate.wait()
        if n in self.fail_balance_on:
            raise RuntimeError(f"rpc exploded at {rpc_url}")
        # holdings derive from the wallet so any cross-account bleed is visible
        marker = Decimal(len(wallet_address)) + Decimal(n)
        tokens = [SimpleNamespace(symbol=f"T{wallet_address[-2:]}", address="0x" + "1" * 40, balance=marker)]
        return SimpleNamespace(
            chain_id=chain_id,
            wallet_address=wallet_address,
            native_balance=Decimal("1.5"),
            token_balances=tokens,
            error="RPC connection failed" if n in self.error_on else None,
        )

    async def format_portfolio_for_api(self, portfolio, eth_usd_price=0, btc_usd_price=0):
        self.format_calls += 1
        holdings = [{"asset": t.symbol, "usd_value": float(t.balance)} for t in portfolio.token_balances]
        return {
            "total_usd_value": sum(h["usd_value"] for h in holdings),
            "total_btc_value": 0.5,
            "btc_usd_price": btc_usd_price,
            "holdings": holdings,
            "holdings_count": len(holdings),
            "chain_id": portfolio.chain_id,
            "wallet_address": portfolio.wallet_address,
            "is_dex": True,
        }


def make_account(account_id, user_id=10, wallet=WALLET_A, chain_id=1, rpc_url=RPC_SECRET, name=None):
    return SimpleNamespace(
        id=account_id, user_id=user_id, name=name or f"DEX {account_id}",
        chain_id=chain_id, wallet_address=wallet, rpc_url=rpc_url,
    )


def make_db(cex_account=None):
    """A db whose price-account lookup returns cex_account (or nothing)."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = cex_account
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.fixture(autouse=True)
async def _isolate(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(swr_cache, "_monotonic", clock)
    await api_cache.delete_prefix("portfolio_dex:")
    swr_cache._refresh_tasks.clear()
    yield clock
    await _drain()
    await api_cache.delete_prefix("portfolio_dex:")
    swr_cache._refresh_tasks.clear()


async def _drain():
    tasks = list(swr_cache._refresh_tasks.values())
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=5)  # bounded: a parked refresh must not hang teardown
        for task in pending:
            task.cancel()
        await asyncio.sleep(0)


@pytest.fixture
async def dex():
    fake = FakeDex()
    with patch.object(pfs, "dex_wallet_service", fake):
        yield fake
        # a background refresh started by the last call must finish while the fake is
        # still patched in (otherwise it would reach the real service)
        await _drain()


async def _call(account, db=None, coinbase_func=None):
    return await get_dex_portfolio(
        account, db if db is not None else make_db(), coinbase_func or AsyncMock(side_effect=Exception("no cex")),
    )


class TestResultCache:
    async def test_second_call_within_ttl_uses_cache_without_any_fetcher_or_db(self, dex):
        account = make_account(9101)
        db = make_db()
        first = await _call(account, db)
        db_calls_after_first = db.execute.await_count
        second = await _call(account, db)

        assert len(dex.balance_calls) == 1
        assert dex.format_calls == 1
        assert db.execute.await_count == db_calls_after_first  # hit never touches the DB
        assert second == first

    async def test_response_shape_and_key_order_are_unchanged(self, dex):
        account = make_account(9102, name="My wallet")
        result = await _call(account)
        assert list(result) == [
            "total_usd_value", "total_btc_value", "btc_usd_price", "holdings", "holdings_count",
            "chain_id", "wallet_address", "is_dex",
            "account_id", "account_name", "account_type", "pnl", "balance_breakdown",
        ]
        assert result["account_id"] == 9102
        assert result["account_name"] == "My wallet"
        assert result["account_type"] == "dex"
        assert result["pnl"] == {
            "today": {"usd": 0.0, "btc": 0.0, "eth": 0.0},
            "all_time": {"usd": 0.0, "btc": 0.0, "eth": 0.0},
        }
        assert result["balance_breakdown"] == {
            "eth": {"total": 1.5, "reserved_by_bots": 0.0, "in_open_positions": 0.0, "free": 1.5}
        }

    async def test_cached_hit_is_byte_identical_and_callers_cannot_corrupt_the_cache(self, dex):
        account = make_account(9103)
        first = await _call(account)
        snapshot = repr(first)
        first["holdings"].append({"asset": "TAMPER"})
        first["balance_breakdown"]["eth"]["total"] = -1
        second = await _call(account)
        third = await _call(account)
        assert repr(second) == snapshot
        assert repr(third) == snapshot

    async def test_account_name_is_taken_from_the_live_account_on_a_hit(self, dex):
        account = make_account(9104, name="Before")
        await _call(account)
        account.name = "After"
        assert (await _call(account))["account_name"] == "After"
        assert len(dex.balance_calls) == 1


class TestSingleFlight:
    async def test_concurrent_cold_callers_cause_exactly_one_fetch(self, dex):
        dex.gate = asyncio.Event()
        account = make_account(9110)
        tasks = [asyncio.ensure_future(_call(account)) for _ in range(5)]
        await asyncio.sleep(0.01)
        dex.gate.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        assert len(dex.balance_calls) == 1
        assert dex.format_calls == 1
        assert all(r == results[0] for r in results)
        # followers must not share one mutable object
        assert len({id(r["holdings"]) for r in results}) == 5


class TestStaleWhileRevalidate:
    async def test_stale_served_instantly_while_one_refresh_runs(self, dex, _isolate):
        clock = _isolate
        account = make_account(9120)
        old = await _call(account)
        clock.advance(pfs.DEX_PORTFOLIO_FRESH_SECONDS + 1)

        dex.gate = asyncio.Event()
        try:
            served = [await _call(account) for _ in range(3)]
            assert all(s == old for s in served)
            await asyncio.sleep(0.01)
            assert len(dex.balance_calls) == 2  # initial + ONE refresh for three stale callers
        finally:
            dex.gate.set()  # a failed assertion must not leave the refresh parked (teardown would hang)
        await _drain()
        fresh = await _call(account)
        assert fresh != old  # refreshed holdings now served
        assert len(dex.balance_calls) == 2

    async def test_refresh_failure_keeps_last_good_value_and_never_caches_the_error(self, dex, _isolate, caplog):
        clock = _isolate
        account = make_account(9121)
        good = await _call(account)
        dex.fail_balance_on = {2}
        clock.advance(pfs.DEX_PORTFOLIO_FRESH_SECONDS + 1)

        with caplog.at_level(logging.INFO):
            assert await _call(account) == good
            await _drain()

        assert RPC_SECRET not in caplog.text and "SECRETAPIKEY123" not in caplog.text
        assert await _call(account) == good  # still the last good value
        await _drain()
        # the failed refresh did not poison the cache: the next refresh succeeds
        assert len(dex.balance_calls) == 3
        assert await _call(account) != good

    async def test_wallet_error_result_is_never_cached_and_does_not_replace_a_good_value(self, dex, _isolate):
        clock = _isolate
        account = make_account(9122)
        dex.error_on = {1}
        cold_error = await _call(account)
        assert cold_error["account_type"] == "dex"  # today's behavior: an error result is still returned
        again = await _call(account)
        assert len(dex.balance_calls) == 2  # ...but it was not cached

        good = again
        dex.error_on = {3}
        clock.advance(pfs.DEX_PORTFOLIO_FRESH_SECONDS + 1)
        assert await _call(account) == good
        await _drain()
        assert await _call(account) == good  # the errored refresh did not replace it


class TestAccountScoping:
    async def test_accounts_never_share_entries(self, dex):
        a = make_account(9130, user_id=10, wallet=WALLET_A, name="A")
        b = make_account(9131, user_id=10, wallet=WALLET_B, name="B")  # same user, other wallet
        c = make_account(9132, user_id=77, wallet=WALLET_A, name="C")  # other user, SAME wallet and rpc as A

        ra, rb, rc = await _call(a), await _call(b), await _call(c)
        assert len(dex.balance_calls) == 3
        assert (ra["account_id"], rb["account_id"], rc["account_id"]) == (9130, 9131, 9132)
        assert (ra["account_name"], rb["account_name"], rc["account_name"]) == ("A", "B", "C")
        assert rb["wallet_address"] == WALLET_B
        assert ra["wallet_address"] == rc["wallet_address"] == WALLET_A

        # second round: all three served from their own entries, no new fetch
        assert (await _call(a))["account_id"] == 9130
        assert (await _call(b))["account_id"] == 9131
        assert (await _call(c))["account_id"] == 9132
        assert len(dex.balance_calls) == 3

    async def test_same_wallet_different_account_id_is_a_miss(self, dex):
        await _call(make_account(9133, wallet=WALLET_A))
        await _call(make_account(9134, wallet=WALLET_A))
        assert len(dex.balance_calls) == 2

    async def test_wallet_change_invalidates_the_entry(self, dex):
        account = make_account(9140, wallet=WALLET_A)
        first = await _call(account)
        account.wallet_address = WALLET_B
        second = await _call(account)
        assert len(dex.balance_calls) == 2
        assert second["wallet_address"] == WALLET_B
        assert first["wallet_address"] == WALLET_A

    async def test_rpc_url_change_invalidates_the_entry(self, dex):
        account = make_account(9141, rpc_url=RPC_SECRET)
        await _call(account)
        account.rpc_url = "https://other-node.example.org/v2/DIFFERENTKEY"
        await _call(account)
        assert len(dex.balance_calls) == 2
        account.rpc_url = None
        await _call(account)
        assert len(dex.balance_calls) == 3

    async def test_chain_change_invalidates_the_entry(self, dex):
        account = make_account(9142, chain_id=1)
        await _call(account)
        account.chain_id = 137
        await _call(account)
        assert len(dex.balance_calls) == 2

    def test_cache_key_never_contains_the_raw_rpc_url(self):
        key = pfs._dex_cache_key(9143, 1, WALLET_A, RPC_SECRET)
        assert "SECRETAPIKEY123" not in key and "eth-mainnet" not in key
        assert key.startswith("portfolio_dex:9143:1:")


class TestPriceClientResolution:
    async def test_eth_and_btc_prices_come_from_the_users_cex_client_and_are_cached_with_the_result(self, dex):
        cex = SimpleNamespace(api_key_name="k", api_private_key="p")
        coinbase = AsyncMock()
        coinbase.get_current_price.return_value = 3500.0
        coinbase.get_btc_usd_price.return_value = 100000.0
        get_client = AsyncMock(return_value=coinbase)
        account = make_account(9150)
        db = make_db(cex)

        first = await _call(account, db, get_client)
        second = await _call(account, db, get_client)
        assert first["btc_usd_price"] == 100000.0
        assert second == first
        assert coinbase.get_current_price.await_count == 1
        assert coinbase.get_btc_usd_price.await_count == 1

    async def test_missing_cex_credentials_report_prices_as_zero_like_before(self, dex):
        cex = SimpleNamespace(api_key_name=None, api_private_key=None)
        result = await _call(make_account(9151), make_db(cex), AsyncMock())
        assert result["btc_usd_price"] == 0.0


class TestTimingLog:
    @staticmethod
    def _timing_lines(caplog):
        return [r.getMessage() for r in caplog.records if r.getMessage().startswith("dex_portfolio_timing")]

    async def test_one_line_per_request_with_stage_timings_and_no_secrets(self, dex, caplog):
        account = make_account(9160)
        with caplog.at_level(logging.INFO):
            await _call(account)
            miss_lines = self._timing_lines(caplog)
            caplog.clear()
            await _call(account)
            hit_lines = self._timing_lines(caplog)

        assert len(miss_lines) == 1
        line = miss_lines[0]
        for field in ("account_id=9160", "cache=miss", "total_ms=", "coinbase_ms=", "balance_ms=", "price_ms=",
                      "tokens=1"):
            assert field in line, (field, line)
        assert len(hit_lines) == 1
        assert "cache=hit" in hit_lines[0] and "account_id=9160" in hit_lines[0]
        assert "balance_ms=" not in hit_lines[0]  # no live fetch, no stage timings to report

    async def test_stale_request_and_its_background_refresh_each_log_a_line(self, dex, _isolate, caplog):
        clock = _isolate
        account = make_account(9161)
        await _call(account)
        clock.advance(pfs.DEX_PORTFOLIO_FRESH_SECONDS + 1)
        with caplog.at_level(logging.INFO):
            await _call(account)
            await _drain()
            lines = self._timing_lines(caplog)
        assert sorted("cache=stale" in ln or "cache=refresh" in ln for ln in lines) == [True, True]
        refresh = [ln for ln in lines if "cache=refresh" in ln]
        assert len(refresh) == 1 and "balance_ms=" in refresh[0] and "price_ms=" in refresh[0]

    async def test_no_wallet_rpc_url_or_secret_appears_anywhere_in_the_logs(self, dex, _isolate, caplog):
        clock = _isolate
        account = make_account(9162)
        with caplog.at_level(logging.DEBUG):
            await _call(account)
            dex.fail_balance_on = {2}
            clock.advance(pfs.DEX_PORTFOLIO_FRESH_SECONDS + 1)
            await _call(account)
            await _drain()
            await _call(account)
        for secret in (RPC_SECRET, "SECRETAPIKEY123", WALLET_A, WALLET_A.lower()):
            assert secret not in caplog.text, secret


class TestIncompleteWalletReads:
    @pytest.mark.parametrize("failure", ["native", "token", "price", "client", "ok"])
    async def test_incomplete_reads_are_not_cached(self, failure, monkeypatch):
        import importlib
        wallet = importlib.import_module("app.services.dex_wallet_service")
        service = pfs.dex_wallet_service
        monkeypatch.setattr(wallet, "TOKEN_ADDRESSES", {1: {"TEST": WALLET_B}})
        monkeypatch.setattr(service, "_get_web3", MagicMock(side_effect=RuntimeError("offline")))
        if failure != "native":
            monkeypatch.setattr(service, "get_native_balance", AsyncMock(return_value=Decimal("0")))
        if failure != "token":
            monkeypatch.setattr(service, "get_token_balance", AsyncMock(return_value=None))
        formatter = AsyncMock(return_value={"holdings": [], "total_usd_value": 0})
        monkeypatch.setattr(service, "format_portfolio_for_api", formatter)
        coinbase = AsyncMock()
        coinbase.get_current_price.return_value = 3500.0
        coinbase.get_btc_usd_price.return_value = 100000.0
        if failure == "price":
            coinbase.get_current_price.side_effect = RuntimeError("offline")
        client = AsyncMock(return_value=coinbase)
        if failure == "client":
            client.side_effect = RuntimeError("offline")
        db = make_db(SimpleNamespace(api_key_name="k", api_private_key="p"))
        account = make_account(9180)
        for _ in range(2):
            await _call(account, db, client)
        assert formatter.await_count == (1 if failure == "ok" else 2)
