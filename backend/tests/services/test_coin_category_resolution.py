"""One authoritative blacklist resolution for every consumer (trading filter
and positions list). Before: each built its own map with "last row wins" over
an unordered query and a private category parser; the positions list also
ignored exchange scoping (v3.53.11)."""

import random
from types import SimpleNamespace as Row

import pytest

from app.services.coin_category_filter import category_from_reason, resolve_blacklist_entries


def _row(id, symbol, reason, user_id=None, exchange=None):
    return Row(id=id, symbol=symbol, reason=reason, user_id=user_id, exchange=exchange)


@pytest.mark.parametrize("reason,category", [
    ("[APPROVED] blue chip", "APPROVED"),
    ("[BORDERLINE] meh", "BORDERLINE"),
    ("[QUESTIONABLE] hmm", "QUESTIONABLE"),
    ("[MEME] dog", "MEME"),
    ("[BLACKLISTED] explicit", "BLACKLISTED"),
    ("[DELIST_RISK] thin book", "DELIST_RISK"),
    ("rug pull", "BLACKLISTED"),
    ("", "BLACKLISTED"),
    (None, "BLACKLISTED"),
])
def test_category_from_reason(reason, category):
    assert category_from_reason(reason) == category


def test_precedence_user_over_stamped_over_global_regardless_of_row_order():
    rows = [
        _row(1, "ETH", "[APPROVED] global"),
        _row(2, "ETH", "[DELIST_RISK] cb", exchange="coinbase"),
        _row(3, "ETH", "[MEME] mine", user_id=7),
        _row(4, "SOL", "[APPROVED] global"),
        _row(5, "SOL", "[DELIST_RISK] cb", exchange="coinbase"),
        _row(6, "ADA", "[APPROVED] old"),
        _row(9, "ADA", "[BORDERLINE] newer"),
    ]
    for seed in range(20):
        shuffled = rows[:]
        random.Random(seed).shuffle(shuffled)
        resolved = resolve_blacklist_entries(shuffled, "coinbase")
        assert resolved["ETH"].reason == "[MEME] mine"
        assert resolved["SOL"].reason == "[DELIST_RISK] cb"
        assert resolved["ADA"].reason == "[BORDERLINE] newer"


def test_rows_scoped_to_another_exchange_do_not_apply():
    rows = [_row(1, "ETH", "[APPROVED] global"), _row(2, "ETH", "[DELIST_RISK] bn", exchange="binance")]
    assert resolve_blacklist_entries(rows, "coinbase")["ETH"].reason == "[APPROVED] global"
    assert resolve_blacklist_entries(rows, "binance")["ETH"].reason == "[DELIST_RISK] bn"
    assert "ETH" not in resolve_blacklist_entries([rows[1]], "coinbase")
