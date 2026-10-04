"""
Regression tests for the transfer-sync gaps (2026-10): 10-page cap, silent page
failures, string date compare, and missing bank-funded / direct-deposit inflows.
"""

import pytest
from unittest.mock import AsyncMock

from app.coinbase_api.transaction_api import (
    TransferFetchError,
    _normalize_transaction,
    get_all_transfers,
    resolve_bank_funded_buys,
)


def _tx(txn_id, typ, amount, created_at, native=None, status="completed"):
    return {
        "id": txn_id, "type": typ,
        "amount": {"amount": amount, "currency": "USD"},
        "native_amount": {"amount": native if native is not None else amount, "currency": "USD"},
        "created_at": created_at, "status": status,
    }


class TestPaging:
    @pytest.mark.asyncio
    async def test_pages_past_ten_by_default(self):
        pages = []
        for i in range(25):
            nxt = {"next_uri": f"/n?starting_after=t{i}", "next_starting_after": f"t{i}"} if i < 24 else {}
            pages.append({"data": [_tx(f"t{i}", "fiat_deposit", "1", "2025-06-01T10:00:00Z")], "pagination": nxt})
        result = await get_all_transfers(AsyncMock(side_effect=pages), "w")
        assert len(result) == 25

    @pytest.mark.asyncio
    async def test_max_pages_hit_is_loud(self, caplog):
        req = AsyncMock(return_value={
            "data": [_tx("x", "fiat_deposit", "10", "2025-06-01T10:00:00Z")],
            "pagination": {"next_uri": "/v2/x?starting_after=x", "next_starting_after": "x"},
        })
        with caplog.at_level("ERROR"):
            with pytest.raises(TransferFetchError):
                await get_all_transfers(req, "w", max_pages=2)
        assert "safety" in caplog.text

    @pytest.mark.asyncio
    async def test_page_failure_is_logged_and_raised(self, caplog):
        page1 = {
            "data": [_tx("ok", "fiat_deposit", "100", "2025-06-01T10:00:00Z")],
            "pagination": {"next_uri": "/next", "next_starting_after": "ok"},
        }
        with caplog.at_level("ERROR"):
            with pytest.raises(TransferFetchError) as ei:
                await get_all_transfers(AsyncMock(side_effect=[page1, Exception("timeout")]), "w")
        assert [t["external_id"] for t in ei.value.partial] == ["ok"]
        assert "timeout" in caplog.text

    @pytest.mark.asyncio
    async def test_cutoff_compares_instants_not_strings(self):
        # 00:30+02:00 is 22:30Z the previous day: BEFORE the cutoff, though the
        # string sorts after "2025-06-01T00:00:00Z".
        req = AsyncMock(return_value={
            "data": [
                _tx("keep", "fiat_deposit", "5", "2025-06-01T01:00:00Z"),
                _tx("old", "fiat_deposit", "5", "2025-06-01T00:30:00+02:00"),
            ],
            "pagination": {"next_uri": "/n?starting_after=old", "next_starting_after": "old"},
        })
        result = await get_all_transfers(req, "w", since_iso="2025-06-01T00:00:00Z")
        assert [r["external_id"] for r in result] == ["keep"]
        assert req.call_count == 1

    @pytest.mark.asyncio
    async def test_cutoff_stops_even_on_non_transfer_rows(self):
        # Old fills (non-transfer) must still end paging; no endless walk to the beginning.
        req = AsyncMock(return_value={
            "data": [_tx("fill", "advanced_trade_fill", "1", "2020-01-01T00:00:00Z")],
            "pagination": {"next_uri": "/n?starting_after=fill", "next_starting_after": "fill"},
        })
        assert await get_all_transfers(req, "w", since_iso="2025-01-01T00:00:00Z") == []
        assert req.call_count == 1


class TestTypeRules:
    def test_direct_deposit_is_deposit(self):
        r = _normalize_transaction(_tx("d1", "direct_deposit", "200", "2026-07-01T00:00:00Z"))
        assert r["transfer_type"] == "deposit" and r["amount_usd"] == 200.0

    @pytest.mark.parametrize("typ", [
        "advanced_trade_fill", "trade", "sell", "subscription_rebate", "interest",
        "cardbuyback", "asset_migration",
    ])
    def test_non_cash_types_stay_excluded(self, typ):
        assert _normalize_transaction(_tx("x", typ, "5", "2026-07-01T00:00:00Z")) is None

    def test_buy_normalizes_to_signed_leg(self):
        credit = _normalize_transaction(_tx("b1", "buy", "25", "2026-09-16T05:46:32Z"))
        debit = _normalize_transaction(_tx("b2", "buy", "-25", "2026-09-16T05:46:30Z"))
        assert credit["transfer_type"] == "buy_leg" and credit["buy_sign"] == 1
        assert debit["buy_sign"] == -1 and debit["amount_usd"] == 25.0

    def test_buy_without_usd_native_is_ignored(self):
        txn = _tx("b3", "buy", "25", "2026-09-16T05:46:32Z")
        txn["native_amount"] = {"amount": "0.001", "currency": "BTC"}
        assert _normalize_transaction(txn) is None

    def test_unmatched_buy_is_bank_funded_deposit(self):
        out = resolve_bank_funded_buys([_normalize_transaction(_tx("b1", "buy", "25", "2026-09-16T05:46:32Z"))])
        assert len(out) == 1
        assert out[0]["transfer_type"] == "deposit"
        assert out[0]["amount_usd"] == 25.0 and out[0]["currency"] == "USD"
        assert out[0]["coinbase_type"] == "buy" and out[0]["external_id"] == "b1"

    def test_paired_usd_wallet_conversion_is_not_a_deposit(self):
        legs = [
            _normalize_transaction(_tx("usdc", "buy", "200", "2025-11-03T10:00:05Z")),
            _normalize_transaction(_tx("usd", "buy", "-200", "2025-11-03T10:00:00Z")),
        ]
        assert resolve_bank_funded_buys(legs) == []

    def test_pairing_is_one_to_one(self):
        legs = [
            _normalize_transaction(_tx("c1", "buy", "50", "2026-09-18T16:12:11Z")),
            _normalize_transaction(_tx("c2", "buy", "50", "2026-09-18T16:12:30Z")),
            _normalize_transaction(_tx("d1", "buy", "-50", "2026-09-18T16:12:00Z")),
        ]
        assert [t["external_id"] for t in resolve_bank_funded_buys(legs)] == ["c2"]

    def test_debit_far_in_time_does_not_match(self):
        legs = [
            _normalize_transaction(_tx("c1", "buy", "50", "2026-09-18T16:12:11Z")),
            _normalize_transaction(_tx("d1", "buy", "-50", "2026-09-10T16:12:00Z")),
        ]
        assert len(resolve_bank_funded_buys(legs)) == 1

    def test_non_buy_transfers_pass_through(self):
        dep = _normalize_transaction(_tx("f1", "fiat_deposit", "50", "2026-09-07T15:48:16Z"))
        assert resolve_bank_funded_buys([dep]) == [dep]
