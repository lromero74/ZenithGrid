"""
Tests for backend/app/product_precision.py

Covers:
- get_precision_data (loading and caching)
- get_quote_precision (for different product types)
- get_base_precision
- format_quote_amount_for_product
- format_base_amount_for_product

Note: These tests are for the product_precision module (product-specific precision
using JSON lookup), NOT the generic precision.py module (already tested in test_precision.py).
"""

import json
import pytest
from unittest.mock import patch, mock_open

import app.product_precision as pp


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_cache():
    """Reset the module-level cache before each test."""
    pp._PRECISION_CACHE = None
    yield
    pp._PRECISION_CACHE = None


SAMPLE_PRECISION_DATA = {
    "DASH-BTC": {
        "quote_increment": "0.000001",
        "quote_decimals": 6,
        "base_increment": "0.001"
    },
    "ETH-USD": {
        "quote_increment": "0.01",
        "quote_decimals": 2,
        "base_increment": "0.00000001"
    },
    "XLM-BTC": {
        "quote_increment": "0.00000001",
        "quote_decimals": 8,
        "base_increment": "1"
    },
}


# ---------------------------------------------------------------------------
# get_precision_data
# ---------------------------------------------------------------------------


class TestGetPrecisionData:
    """Tests for get_precision_data()."""

    def test_loads_from_json_file(self):
        """Happy path: loads data from JSON file."""
        mock_json = json.dumps(SAMPLE_PRECISION_DATA)
        with patch("builtins.open", mock_open(read_data=mock_json)):
            with patch("os.path.exists", return_value=True):
                data = pp.get_precision_data()
                assert "DASH-BTC" in data
                assert data["DASH-BTC"]["quote_decimals"] == 6

    def test_caches_data_after_first_load(self):
        """Happy path: second call returns cached data without re-reading file."""
        mock_json = json.dumps(SAMPLE_PRECISION_DATA)
        with patch("builtins.open", mock_open(read_data=mock_json)):
            with patch("os.path.exists", return_value=True):
                data1 = pp.get_precision_data()

        # Second call should use cache even without file mock
        data2 = pp.get_precision_data()
        assert data1 is data2

    def test_missing_file_returns_empty_dict(self):
        """Edge case: missing JSON file returns empty dict."""
        with patch("os.path.exists", return_value=False):
            data = pp.get_precision_data()
            assert data == {}


class TestGetPrecisionDataSeedFallback:
    """Runtime product_precision.json is gitignored; product_precision.seed.json is the
    tracked baseline. Loader must prefer the runtime file when present and fall back
    to the seed so fresh clones aren't empty."""

    def test_runtime_exists_preferred_over_seed(self, tmp_path, monkeypatch):
        runtime = tmp_path / "product_precision.json"
        seed = tmp_path / "product_precision.seed.json"
        runtime.write_text(json.dumps({"RUNTIME-USD": {"quote_increment": "0.01",
                                                       "quote_decimals": 2,
                                                       "base_increment": "0.001"}}))
        seed.write_text(json.dumps({"SEED-USD": {"quote_increment": "0.01",
                                                 "quote_decimals": 2,
                                                 "base_increment": "0.001"}}))
        monkeypatch.setattr(pp, "__file__", str(tmp_path / "product_precision.py"))
        data = pp.get_precision_data()
        assert "RUNTIME-USD" in data
        assert "SEED-USD" not in data

    def test_runtime_missing_falls_back_to_seed(self, tmp_path, monkeypatch):
        seed = tmp_path / "product_precision.seed.json"
        seed.write_text(json.dumps({"SEED-USD": {"quote_increment": "0.01",
                                                 "quote_decimals": 2,
                                                 "base_increment": "0.001"}}))
        monkeypatch.setattr(pp, "__file__", str(tmp_path / "product_precision.py"))
        data = pp.get_precision_data()
        assert "SEED-USD" in data

    def test_both_missing_returns_empty_dict(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pp, "__file__", str(tmp_path / "product_precision.py"))
        data = pp.get_precision_data()
        assert data == {}


# ---------------------------------------------------------------------------
# get_quote_precision
# ---------------------------------------------------------------------------


class TestGetQuotePrecision:
    """Tests for get_quote_precision()."""

    def test_usd_always_returns_2(self):
        """Happy path: USD pairs always return 2 decimal places."""
        # Don't even need precision data for USD
        with patch("os.path.exists", return_value=False):
            assert pp.get_quote_precision("BTC-USD") == 2
            assert pp.get_quote_precision("ETH-USD") == 2
            assert pp.get_quote_precision("DOGE-USD") == 2

    def test_known_product_from_data(self):
        """Happy path: known product returns precision from data."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        assert pp.get_quote_precision("DASH-BTC") == 6

    def test_unknown_btc_pair_defaults_to_6(self):
        """Edge case: unknown BTC pair defaults to 6."""
        pp._PRECISION_CACHE = {}
        assert pp.get_quote_precision("NEWCOIN-BTC") == 6

    def test_unknown_other_currency_defaults_to_8(self):
        """Edge case: unknown non-USD/non-BTC pair defaults to 8."""
        pp._PRECISION_CACHE = {}
        assert pp.get_quote_precision("BTC-ETH") == 8

    def test_no_hyphen_in_product_id(self):
        """Edge case: product_id without hyphen uses BTC fallback for quote currency."""
        pp._PRECISION_CACHE = {}
        # No hyphen -> quote_currency defaults to "BTC" -> returns 6
        assert pp.get_quote_precision("BTCUSD") == 6


# ---------------------------------------------------------------------------
# get_base_precision
# ---------------------------------------------------------------------------


class TestGetBasePrecision:
    """Tests for get_base_precision()."""

    def test_known_product_with_decimal(self):
        """Happy path: base_increment with decimals."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        # DASH-BTC: base_increment="0.001" -> 3 decimal places
        assert pp.get_base_precision("DASH-BTC") == 3

    def test_known_product_whole_numbers(self):
        """Happy path: base_increment="1" -> 0 decimal places."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        assert pp.get_base_precision("XLM-BTC") == 0

    def test_known_product_many_decimals(self):
        """Happy path: base_increment with many decimals."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        # ETH-USD: base_increment="0.00000001" -> 8 decimal places
        assert pp.get_base_precision("ETH-USD") == 8

    def test_unknown_product_defaults_to_8(self):
        """Edge case: unknown product defaults to 8."""
        pp._PRECISION_CACHE = {}
        assert pp.get_base_precision("UNKNOWN-USD") == 8

    def test_trailing_zeros_stripped(self):
        """Edge case: trailing zeros in base_increment are stripped."""
        pp._PRECISION_CACHE = {"TEST-USD": {"base_increment": "0.01000"}}
        assert pp.get_base_precision("TEST-USD") == 2

    def test_empty_base_increment_defaults_to_8(self):
        """Edge case: empty base_increment string defaults to 8."""
        pp._PRECISION_CACHE = {"TEST-USD": {"base_increment": ""}}
        assert pp.get_base_precision("TEST-USD") == 8


# ---------------------------------------------------------------------------
# format_quote_amount_for_product
# ---------------------------------------------------------------------------


class TestFormatQuoteAmountForProduct:
    """Tests for format_quote_amount_for_product()."""

    def test_btc_pair_rounds_to_precision(self):
        """Happy path: BTC pair floors to quote precision (ROUND_DOWN, never up)."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        # DASH-BTC: quote_decimals=6 → 0.00010174 floors to 0.000101
        result = pp.format_quote_amount_for_product(0.00010174, "DASH-BTC")
        assert result == "0.000101"

    def test_usd_pair_rounds_to_2(self):
        """Happy path: USD pair floors to 2 decimals without extra padding."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        result = pp.format_quote_amount_for_product(10.5678, "ETH-USD")
        assert result == "10.56"

    def test_gno_usd_floors_to_cent_increment(self):
        """Regression: Coinbase rejects USD quote_size values with excess decimals."""
        pp._PRECISION_CACHE = {"GNO-USD": {"quote_increment": "0.01", "quote_decimals": 2}}
        result = pp.format_quote_amount_for_product(1.0145356322304402, "GNO-USD")
        assert result == "1.01"

    def test_zero_amount(self):
        """Edge case: zero amount formatted correctly."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        result = pp.format_quote_amount_for_product(0.0, "ETH-USD")
        assert result == "0.00"

    def test_very_small_amount(self):
        """Edge case: very small BTC amount."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        result = pp.format_quote_amount_for_product(0.000001, "DASH-BTC")
        assert result == "0.000001"


# ---------------------------------------------------------------------------
# format_base_amount_for_product
# ---------------------------------------------------------------------------


class TestFormatBaseAmountForProduct:
    """Tests for format_base_amount_for_product()."""

    def test_decimal_precision(self):
        """Happy path: floors with correct base precision (ROUND_DOWN, never up)."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        # DASH-BTC: base_increment="0.001" -> 3 decimals → 1.23456 floors to 1.234
        result = pp.format_base_amount_for_product(1.23456, "DASH-BTC")
        assert result == "1.23400000"

    def test_whole_numbers_only(self):
        """Happy path: base_increment=1 floors to whole numbers (never up)."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        # XLM-BTC: base_increment="1" -> 0 decimals → 42.789 floors to 42
        result = pp.format_base_amount_for_product(42.789, "XLM-BTC")
        assert result == "42.00000000"

    def test_unknown_product_8_decimals(self):
        """Edge case: unknown product uses 8 decimal precision (floored)."""
        pp._PRECISION_CACHE = {}
        result = pp.format_base_amount_for_product(1.123456789, "UNKNOWN-USD")
        assert result == "1.12345678"

    def test_zero_amount(self):
        """Edge case: zero amount."""
        pp._PRECISION_CACHE = SAMPLE_PRECISION_DATA
        result = pp.format_base_amount_for_product(0.0, "DASH-BTC")
        assert result == "0.00000000"


# ---------------------------------------------------------------------------
# ensure_product_precision
# ---------------------------------------------------------------------------


class TestEnsureProductPrecision:
    """Tests for ensure_product_precision().

    The function does a lazy local import inside the async call:
        from app.coinbase_api.public_market_data import get_product as _fetch_product
    So we patch the source: app.coinbase_api.public_market_data.get_product
    """

    @pytest.mark.asyncio
    async def test_noop_when_product_already_known(self):
        """Happy path: already-cached product causes no API call."""
        pp._PRECISION_CACHE = dict(SAMPLE_PRECISION_DATA)
        with patch("app.coinbase_api.public_market_data.get_product") as mock_fetch:
            await pp.ensure_product_precision("DASH-BTC")
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetches_and_caches_unknown_product(self):
        """Happy path: unknown product is fetched and added to in-memory cache."""
        from unittest.mock import AsyncMock
        pp._PRECISION_CACHE = {}
        api_response = {"base_increment": "0.01", "quote_increment": "0.000001"}

        with patch("app.coinbase_api.public_market_data.get_product", AsyncMock(return_value=api_response)):
            with patch("builtins.open", mock_open()):
                await pp.ensure_product_precision("NEWCOIN-USD")

        assert "NEWCOIN-USD" in pp._PRECISION_CACHE
        entry = pp._PRECISION_CACHE["NEWCOIN-USD"]
        assert entry["base_increment"] == "0.01"
        assert entry["quote_increment"] == "0.000001"
        assert entry["quote_decimals"] == 6

    @pytest.mark.asyncio
    async def test_handles_fetch_error_gracefully(self):
        """Failure case: API exception is caught — no crash, cache unchanged."""
        from unittest.mock import AsyncMock
        pp._PRECISION_CACHE = {}

        with patch(
            "app.coinbase_api.public_market_data.get_product",
            AsyncMock(side_effect=Exception("network error")),
        ):
            await pp.ensure_product_precision("FAIL-USD")  # must not raise

        assert "FAIL-USD" not in pp._PRECISION_CACHE

    @pytest.mark.asyncio
    async def test_skips_entry_when_base_increment_missing(self):
        """Edge case: empty base_increment in API response → no cache entry added."""
        from unittest.mock import AsyncMock
        pp._PRECISION_CACHE = {}

        with patch(
            "app.coinbase_api.public_market_data.get_product",
            AsyncMock(return_value={"base_increment": "", "quote_increment": "0.01"}),
        ):
            await pp.ensure_product_precision("NOBASE-USD")

        assert "NOBASE-USD" not in pp._PRECISION_CACHE

    @pytest.mark.asyncio
    async def test_integer_base_increment_yields_zero_decimals(self):
        """Edge case: base_increment='1' → quote_decimals computed from quote_increment."""
        from unittest.mock import AsyncMock
        pp._PRECISION_CACHE = {}

        with patch(
            "app.coinbase_api.public_market_data.get_product",
            AsyncMock(return_value={"base_increment": "1", "quote_increment": "0.01"}),
        ):
            with patch("builtins.open", mock_open()):
                await pp.ensure_product_precision("BOBBOB-USD")

        assert "BOBBOB-USD" in pp._PRECISION_CACHE
        assert pp._PRECISION_CACHE["BOBBOB-USD"]["base_increment"] == "1"
        assert pp._PRECISION_CACHE["BOBBOB-USD"]["quote_decimals"] == 2


class TestFormatAmountRoundsDown:
    """Sweep #5: formatters must quantize DOWN, never up — rounding a size up can
    exceed the wallet balance and trigger INSUFFICIENT_FUND / invalid-precision rejects."""

    def test_base_amount_rounds_down_not_up(self):
        """0.00010174 at 6 dp: banker's round() → 0.000102 (UP); ROUND_DOWN → 0.000101."""
        pp._PRECISION_CACHE = {"TEST-BTC": {"base_increment": "0.000001"}}
        assert pp.format_base_amount_for_product(0.00010174, "TEST-BTC") == "0.00010100"

    def test_quote_amount_rounds_down_not_up(self):
        pp._PRECISION_CACHE = {"TEST-BTC": {"quote_decimals": 6}}
        assert pp.format_quote_amount_for_product(0.00010174, "TEST-BTC") == "0.000101"

    def test_exact_value_unchanged(self):
        pp._PRECISION_CACHE = {"TEST-BTC": {"base_increment": "0.000001"}}
        assert pp.format_base_amount_for_product(0.000101, "TEST-BTC") == "0.00010100"

    def test_shorter_value_padded(self):
        pp._PRECISION_CACHE = {"TEST-BTC": {"base_increment": "0.000001"}}
        assert pp.format_base_amount_for_product(0.0001, "TEST-BTC") == "0.00010000"


class TestFloorToPrecision:
    """floor_to_precision() — the single pre-submit flooring implementation."""

    def test_floors_never_rounds_up(self):
        from app.product_precision import floor_to_precision
        assert floor_to_precision(0.123456789, 8) == pytest.approx(0.12345678)
        assert floor_to_precision(1.999999999, 8) == pytest.approx(1.99999999)

    def test_zero_precision_floors_to_whole_units(self):
        from app.product_precision import floor_to_precision
        assert floor_to_precision(5.99, 0) == 5.0

    def test_exact_value_unchanged(self):
        from app.product_precision import floor_to_precision
        assert floor_to_precision(0.5, 8) == pytest.approx(0.5)

    def test_float_sum_just_below_a_lot_keeps_the_lot(self):
        """0.086 + 0.235 is stored as 0.32099999999999995; flooring that to 0.320 dropped
        a whole lot and stranded 0.001 NMR as an open dust deal (#1182). Same for AIOZ."""
        from app.product_precision import floor_to_precision
        assert floor_to_precision(0.086 + 0.235, 3) == pytest.approx(0.321)
        assert floor_to_precision(0.1 + 0.2, 1) == pytest.approx(0.3)
        assert floor_to_precision(10.1 - 0.0000000000001, 1) == pytest.approx(10.1)

    def test_real_shortfall_still_floors(self):
        from app.product_precision import floor_to_precision
        assert floor_to_precision(0.32099, 3) == pytest.approx(0.320)
        assert floor_to_precision(0.0999, 1) == 0.0


class TestStablecoinQuoteFallback:
    """Unknown stablecoin quotes must fall back to 2 decimals, not 8.

    Prod 2026-09-16..10-01: 125 failed deals with
    PREVIEW_INVALID_QUOTE_SIZE_PRECISION, all on USDC-quoted pairs whose
    quote_size was formatted at the 8-decimal fallback.
    """

    def test_unknown_usdc_pair_defaults_to_two(self):
        pp._PRECISION_CACHE = {}
        assert pp.get_quote_precision("SOME-NEW-COIN-USDC") == 2

    def test_unknown_usdt_eurc_pairs_default_to_two(self):
        pp._PRECISION_CACHE = {}
        assert pp.get_quote_precision("SOME-NEW-COIN-USDT") == 2
        assert pp.get_quote_precision("SOME-NEW-COIN-EURC") == 2

    def test_btc_and_exotic_fallbacks_unchanged(self):
        pp._PRECISION_CACHE = {}
        assert pp.get_quote_precision("SOME-NEW-COIN-BTC") == 6
        assert pp.get_quote_precision("SOME-NEW-COIN-ETH") == 8


class TestEnsureReturnsKnown:
    """ensure_product_precision reports whether precision is known after."""

    @pytest.mark.asyncio
    async def test_true_when_already_known(self):
        pp._PRECISION_CACHE = dict(SAMPLE_PRECISION_DATA)
        assert await pp.ensure_product_precision("DASH-BTC") is True

    @pytest.mark.asyncio
    async def test_true_after_fetch(self):
        from unittest.mock import AsyncMock
        pp._PRECISION_CACHE = {}
        api_response = {"base_increment": "1", "quote_increment": "0.01"}
        with patch(
            "app.coinbase_api.public_market_data.get_product",
            AsyncMock(return_value=api_response),
        ):
            with patch("builtins.open", mock_open()):
                assert await pp.ensure_product_precision("NEW2-USD") is True

    @pytest.mark.asyncio
    async def test_false_when_fetch_fails(self):
        from unittest.mock import AsyncMock
        pp._PRECISION_CACHE = {}
        with patch(
            "app.coinbase_api.public_market_data.get_product",
            AsyncMock(side_effect=Exception("network error")),
        ):
            assert await pp.ensure_product_precision("FAIL2-USD") is False
