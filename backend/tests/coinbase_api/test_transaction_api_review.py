"""Review defects in resolve_bank_funded_buys: wallet identity, unparseable timestamps, None amounts."""

import pytest
from unittest.mock import AsyncMock

from app.coinbase_api.transaction_api import (
    _normalize_transaction,
    get_all_transfers,
    resolve_bank_funded_buys,
)


def _tx(txn_id, amount, ts):
    return {
        "id": txn_id, "type": "buy",
        "amount": {"amount": amount, "currency": "USD"},
        "native_amount": {"amount": amount, "currency": "USD"},
        "created_at": ts, "status": "completed",
    }


def _leg(txn_id, amount, ts, wallet):
    leg = _normalize_transaction(_tx(txn_id, amount, ts))
    leg["wallet_uuid"] = wallet
    return leg


def test_credit_after_debit_wins_equidistant_tie():
    # realbuy 10s before the debit, conversion credit 10s after: the conversion pairs.
    legs = [
        _leg("realbuy", "100", "2026-09-01T05:00:00Z", "W1"),
        _leg("convA", "-100", "2026-09-01T05:00:10Z", "W2"),
        _leg("convB", "100", "2026-09-01T05:00:20Z", "W3"),
    ]
    assert [t["external_id"] for t in resolve_bank_funded_buys(legs)] == ["realbuy"]


def test_same_wallet_legs_never_pair():
    legs = [
        _leg("convA", "-100", "2026-09-01T05:00:10Z", "W2"),
        _leg("convB", "100", "2026-09-01T05:00:20Z", "W2"),
    ]
    assert [t["external_id"] for t in resolve_bank_funded_buys(legs)] == ["convB"]


@pytest.mark.asyncio
async def test_get_all_transfers_tags_wallet_uuid():
    req = AsyncMock(return_value={"data": [_tx("b", "5", "2026-09-01T00:00:00Z")], "pagination": {}})
    res = await get_all_transfers(req, "wallet-9")
    assert res[0]["wallet_uuid"] == "wallet-9"


def test_nearest_in_time_debit_wins():
    legs = [
        _leg("c", "50", "2026-09-01T05:00:30Z", "W1"),
        _leg("far", "-50", "2026-09-01T05:00:00Z", "W2"),
        _leg("near", "-50", "2026-09-01T05:00:29Z", "W3"),
        _leg("c2", "50", "2026-09-01T05:00:01Z", "W1"),
    ]
    # c pairs with near (nearest), c2 pairs with far: no deposits
    assert resolve_bank_funded_buys(legs) == []


@pytest.mark.parametrize("bad_ts", ["", "garbage"])
def test_unparseable_timestamp_is_unresolved_not_deposit(bad_ts, caplog):
    unresolved = []
    legs = [_leg("c", "25", bad_ts, "W1"), _leg("d", "-25", "2026-09-01T05:00:00Z", "W2")]
    with caplog.at_level("ERROR"):
        out = resolve_bank_funded_buys(legs, unresolved)
    assert out == []
    assert unresolved == ["c"]
    assert "unresolved" in caplog.text.lower()


def test_bad_timestamp_on_debit_is_reported_and_not_paired():
    unresolved = []
    legs = [_leg("c", "25", "2026-09-01T05:00:00Z", "W1"), _leg("d", "-25", "", "W2")]
    out = resolve_bank_funded_buys(legs, unresolved)
    assert unresolved == ["d"]
    assert [t["external_id"] for t in out] == ["c"]


def test_none_amount_usd_does_not_crash():
    unresolved = []
    legs = [_leg("c", "25", "2026-09-01T05:00:00Z", "W1"), _leg("d", "-25", "2026-09-01T05:00:01Z", "W2")]
    legs[0]["amount_usd"] = None
    out = resolve_bank_funded_buys(legs, unresolved)
    assert out == [] and unresolved == ["c"]
