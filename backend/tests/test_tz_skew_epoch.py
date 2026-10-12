"""Host-timezone skew: naive-UTC datetimes must never go through ``.timestamp()``.

Prod runs with host local time America/Los_Angeles. ``utcnow()`` is a naive UTC
wall time, so ``utcnow().timestamp()`` is the true epoch + 7h (PDT) / 8h (PST).
"""
import ast
import calendar
import pathlib
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.utils.timeutil import utcnow

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "app"
TOLERANCE = 120  # seconds; far below the 7h/8h skew


def _set_tz(monkeypatch, name):
    monkeypatch.setenv("TZ", name)
    time.tzset()


@pytest.fixture
def tz_la(monkeypatch):
    _set_tz(monkeypatch, "America/Los_Angeles")
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture(params=["America/Los_Angeles", "Pacific/Auckland"])
def tz_any(request, monkeypatch):
    _set_tz(monkeypatch, request.param)
    yield request.param
    monkeypatch.undo()
    time.tzset()


class TestEpochHelpers:
    def test_utc_epoch_matches_timegm_summer_and_winter(self, tz_la):
        from app.utils.timeutil import utc_epoch
        for dt in (datetime(2026, 7, 4, 12, 0, 0), datetime(2026, 1, 15, 12, 0, 0)):  # PDT, PST
            assert utc_epoch(dt) == calendar.timegm(dt.timetuple())

    def test_utc_epoch_honours_aware(self, tz_la):
        from datetime import timezone
        from app.utils.timeutil import utc_epoch
        aware = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
        assert utc_epoch(aware) == calendar.timegm(aware.timetuple())

    def test_utcnow_epoch_tracks_wall_clock(self, tz_any):
        from app.utils.timeutil import utcnow_epoch
        assert abs(utcnow_epoch() - time.time()) < TOLERANCE


class TestPairProcessorFence:
    def test_rest_authorization_uses_last_closed_candle(self, tz_la, monkeypatch):
        from app.monitor import pair_processor
        captured = {}
        monkeypatch.setattr(
            pair_processor, "build_rest_entry_authorization_session",
            lambda authorizer, exchange, decision: captured.setdefault("d", decision),
        )
        now = int(time.time())
        forming = (now // 300) * 300
        candles = [{"start": forming - 600}, {"start": forming - 300}, {"start": forming}]
        monitor = MagicMock()
        monitor.exchange.supports_stable_order_identity = True
        bot = MagicMock(account_id=1, id=2, user_id=3)
        pair_processor._rest_entry_authorization(monitor, bot, "BTC-USD", {"FIVE_MINUTE": candles})
        assert captured["d"].candle_start == forming - 300


class TestBullFlagScannerWindows:
    @pytest.mark.asyncio
    async def test_volume_sma_window_is_true_epoch(self, tz_la):
        from app.strategies import bull_flag_scanner as bfs
        bfs._volume_sma_cache.clear()
        client = MagicMock()
        client.get_candles = AsyncMock(return_value=[])
        await bfs.calculate_volume_sma_50(client, "TZ-USD", force_refresh=True)
        kw = client.get_candles.call_args.kwargs
        assert abs(kw["end"] - time.time()) < TOLERANCE
        assert abs(kw["start"] - (time.time() - 55 * 86400)) < TOLERANCE

    @pytest.mark.asyncio
    async def test_pattern_window_is_true_epoch(self, tz_la):
        from app.strategies import bull_flag_scanner as bfs
        client = MagicMock()
        client.get_candles = AsyncMock(return_value=[])
        await bfs._scan_phase2_patterns(
            MagicMock(), client, {}, [{"product_id": "TZ-USD", "vol_ratio": 3.0}],
            "FIVE_MINUTE", 5, 0, None,
        )
        kw = client.get_candles.call_args.kwargs
        assert abs(kw["end"] - time.time()) < TOLERANCE
        assert abs(kw["start"] - (time.time() - 250 * 60)) < TOLERANCE


class TestAutoBuyPrune:
    def test_prunes_31_minute_old_order_only(self, tz_la):
        from app.services.monitors.auto_buy_monitor import AutoBuyMonitor, AutoBuyPendingOrder

        def order(age_min):
            return AutoBuyPendingOrder(
                order_id=f"o{age_min}", account_id=1, product_id="BTC-USD", side="BUY",
                size=1.0, price=1.0, placed_at=utcnow() - timedelta(minutes=age_min), spend_amount=1.0,
            )
        monitor = AutoBuyMonitor()
        monitor._pending_orders = {"old": order(31), "new": order(5)}
        result = monitor.cleanup_stale_entries({1})
        assert result["orders_pruned"] == 1
        assert set(monitor._pending_orders) == {"new"}


class TestDelistedPairWindow:
    @pytest.mark.asyncio
    async def test_stable_verification_window_is_true_epoch(self, tz_la):
        from app.services.monitors.delisted_pair_monitor import TradingPairMonitor
        monitor = TradingPairMonitor()
        monitor._exchange_client = MagicMock()
        monitor._exchange_client.get_candles = AsyncMock(return_value=[])
        await monitor._verify_stable_with_candles("USDC-USD")
        kw = monitor._exchange_client.get_candles.call_args.kwargs
        assert abs(kw["end"] - time.time()) < TOLERANCE
        assert abs((kw["end"] - kw["start"]) - 86400) <= 1


class TestMetricsWindow:
    @pytest.mark.asyncio
    async def test_btc_rsi_window_is_true_epoch(self, tz_la, monkeypatch):
        from app.services import market_metrics_service as mms
        seen = {}

        class Resp:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def json(self):
                return {"candles": []}

        class Session:
            def get(self, url, **kw):
                seen["url"] = url
                return Resp()

        async def fake_session():
            return Session()
        monkeypatch.setattr(mms, "get_shared_session", fake_session)
        with pytest.raises(Exception):
            await mms.fetch_btc_rsi()
        q = dict(p.split("=") for p in seen["url"].split("?")[1].split("&"))
        assert abs(int(q["end"]) - time.time()) < TOLERANCE

    def test_fng_timestamp_is_utc(self, tz_la):
        from datetime import timezone
        ts = 1_700_000_000
        # Same expression the service must use.
        assert datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None).isoformat() == "2023-11-14T22:13:20"


def _is_utcnow_call(node):
    return isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Name) and node.func.id == "utcnow")
        or (isinstance(node.func, ast.Attribute) and node.func.attr == "utcnow")
    )


def _offenders():
    found = []
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(), str(path))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == "timestamp" and any(_is_utcnow_call(n) for n in ast.walk(node.func.value)):
                found.append(f"{path.relative_to(APP_DIR)}:{node.lineno} utcnow().timestamp()")
            if node.func.attr == "fromtimestamp" and len(node.args) == 1 and not node.keywords:
                found.append(f"{path.relative_to(APP_DIR)}:{node.lineno} fromtimestamp() without tz")
    return found


def test_no_naive_utc_timestamp_calls_in_app():
    """Use utc_epoch()/utcnow_epoch(); naive .timestamp() is host-TZ dependent."""
    assert _offenders() == []
