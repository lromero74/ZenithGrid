"""
Indicator Calculator for Condition-Based Strategies

Calculates all technical indicators from candle data and returns
a standardized dictionary that the ConditionEvaluator can use.

Supports:
- RSI (Relative Strength Index)
- MACD (Moving Average Convergence Divergence)
- SMA (Simple Moving Average)
- EMA (Exponential Moving Average)
- Bollinger Bands
- Stochastic Oscillator
- Volume
- VWAP (Volume-Weighted Average Price)
"""

import math
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Set, Tuple

from app.constants import PREV_CANDLE_CACHE_MAX_ENTRIES

# Per-process LRU of prior-closed-candle indicator values (market data only, no account data).
# Key = (caller key e.g. (product, timeframe), required set, last-closed-candle start/close,
# prior-closed-candle start/close): it changes at every candle close, so a stale entry can never
# stand in for a newer candle (unlike the old previous-evaluation snapshot).
_prev_cache: "OrderedDict[tuple, Dict[str, float]]" = OrderedDict()
_prev_cache_lock = threading.Lock()


def clear_prev_candle_cache() -> None:
    with _prev_cache_lock:
        _prev_cache.clear()


def prev_candle_cache_size() -> int:
    with _prev_cache_lock:
        return len(_prev_cache)


def _prev_cache_get(key: tuple) -> Optional[Dict[str, float]]:
    with _prev_cache_lock:
        value = _prev_cache.get(key)
        if value is not None:
            _prev_cache.move_to_end(key)
        return value


def _prev_cache_put(key: tuple, value: Dict[str, float]) -> None:
    with _prev_cache_lock:
        _prev_cache[key] = value
        _prev_cache.move_to_end(key)
        while len(_prev_cache) > PREV_CANDLE_CACHE_MAX_ENTRIES:
            _prev_cache.popitem(last=False)


class IndicatorCalculator:
    """
    Calculates technical indicators from candle data

    Returns standardized dictionary with keys like:
    - "price": current price
    - "rsi_14": RSI with period 14
    - "macd_12_26_9": MACD line
    - "sma_20": SMA with period 20
    etc.
    """

    def __init__(self):
        """Initialize the calculator"""
        pass

    @staticmethod
    def _require_valid_period(period: Any, indicator: str) -> None:
        """Raise ValueError unless ``period`` is a positive integer.

        Negative periods silently produce garbage through Python slicing
        (``prices[-period:]`` with ``period <= 0``), and zero raises a bare
        ZeroDivisionError far from the cause. Fail loud here instead.
        """
        if isinstance(period, bool) or not isinstance(period, int) or period <= 0:
            raise ValueError(f"{indicator}: invalid period {period!r} (must be a positive integer)")

    def calculate_all_indicators(
        self, candles: List[Dict[str, Any]], required_indicators: Set[str],
        calculate_previous: bool = False, previous_indicators_cache: Dict[str, float] = None,
        prev_cache_key: Optional[Tuple[Any, ...]] = None,
    ) -> Dict[str, float]:
        """
        Calculate all required indicators from candle data

        IMPORTANT: Indicators are calculated using CLOSED candles only.
        The last candle in the list is assumed to be incomplete (current candle)
        and is excluded from indicator calculations to avoid false signals.

        Args:
            candles: List of candle dictionaries with OHLCV data
            required_indicators: Set of indicator keys needed (e.g., {"rsi_14", "macd_12_26_9"})
            calculate_previous: If True, also calculate indicators for previous candle
                               (for crossing detection - prev_ prefix added to keys)

        Returns:
            Dictionary of indicator values (includes prev_* keys if calculate_previous=True)
            - "current" values are from the last CLOSED candle (candles[-2])
            - "prev_*" values are from the second-to-last CLOSED candle (candles[-3])
        """
        if not candles:
            return {}

        indicators = {}

        # Always include live price from current (incomplete) candle for position calculations
        indicators["price"] = float(candles[-1]["close"])
        indicators["volume"] = float(candles[-1]["volume"])

        # Use only CLOSED candles for indicator calculations
        # The last candle (candles[-1]) is incomplete/current, so exclude it
        closed_candles = candles[:-1] if len(candles) > 1 else candles

        if len(closed_candles) < 2:
            # Not enough closed candles for meaningful indicator calculation
            return indicators

        # Extract price arrays from CLOSED candles only — single pass for all four
        closes, highs, lows, volumes = [], [], [], []
        for c in closed_candles:
            closes.append(float(c["close"]))
            highs.append(float(c["high"]))
            lows.append(float(c["low"]))
            volumes.append(float(c["volume"]))

        # Calculate indicators based on what's required
        for indicator_key in required_indicators:
            if indicator_key.startswith("rsi_"):
                period = int(indicator_key.split("_")[1])
                value = self.calculate_rsi(closes, period)
                if value is not None:
                    indicators[indicator_key] = value

            elif indicator_key.startswith("macd_"):
                parts = indicator_key.split("_")
                if len(parts) >= 4:
                    fast = int(parts[1])
                    slow = int(parts[2])
                    signal_period = int(parts[3])
                    macd_line, signal_line, histogram = self.calculate_macd(closes, fast, slow, signal_period)
                    if macd_line is not None:
                        indicators[f"macd_{fast}_{slow}_{signal_period}"] = macd_line
                        indicators[f"macd_signal_{fast}_{slow}_{signal_period}"] = signal_line
                        indicators[f"macd_histogram_{fast}_{slow}_{signal_period}"] = histogram

            elif indicator_key.startswith("sma_"):
                period = int(indicator_key.split("_")[1])
                value = self.calculate_sma(closes, period)
                if value is not None:
                    indicators[indicator_key] = value

            elif indicator_key.startswith("ema_"):
                period = int(indicator_key.split("_")[1])
                value = self.calculate_ema(closes, period)
                if value is not None:
                    indicators[indicator_key] = value

            elif indicator_key.startswith("bb_"):
                # bb_upper_20_2, bb_middle_20_2, bb_lower_20_2
                parts = indicator_key.split("_")
                if len(parts) >= 4:
                    # parts[1] is upper/middle/lower — ignored, all bands are returned
                    period = int(parts[2])
                    std_dev_str = parts[3]  # Keep original format for key (avoids 2.0 vs 2 mismatch)
                    std_dev = float(std_dev_str)
                    upper, middle, lower = self.calculate_bollinger_bands(closes, period, std_dev)
                    if upper is not None:
                        indicators[f"bb_upper_{period}_{std_dev_str}"] = upper
                        indicators[f"bb_middle_{period}_{std_dev_str}"] = middle
                        indicators[f"bb_lower_{period}_{std_dev_str}"] = lower

            elif indicator_key.startswith("stoch_"):
                # stoch_k_14_3, stoch_d_14_3
                parts = indicator_key.split("_")
                if len(parts) >= 4:
                    # parts[1] is k or d — ignored, both lines are returned
                    k_period = int(parts[2])
                    d_period = int(parts[3])
                    k_value, d_value = self.calculate_stochastic(highs, lows, closes, k_period, d_period)
                    if k_value is not None:
                        indicators[f"stoch_k_{k_period}_{d_period}"] = k_value
                        indicators[f"stoch_d_{k_period}_{d_period}"] = d_value

            elif indicator_key.startswith("volume_rsi_"):
                period = int(indicator_key.split("_")[2])
                value = self.calculate_rsi(volumes, period)
                if value is not None:
                    indicators[indicator_key] = value

            elif indicator_key.startswith("atr_"):
                period = int(indicator_key.split("_")[1])
                value = self.calculate_atr(highs, lows, closes, period)
                if value is not None:
                    indicators[indicator_key] = value

            elif indicator_key.startswith("efficiency_ratio_"):
                period = int(indicator_key.split("_")[2])
                value = self.calculate_efficiency_ratio(closes, period)
                if value is not None:
                    indicators[indicator_key] = value

            elif indicator_key == "vwap":
                value = self.calculate_vwap(highs, lows, closes, volumes)
                if value is not None:
                    indicators["vwap"] = value

            elif indicator_key == "gap_fill_pct":
                # Count synthetic/filler candles as a percentage
                # For aggregated candles, use _synthetic_count/_synthetic_total
                # For base candles, use _synthetic flag
                syn_count = 0
                total_count = 0
                for c in closed_candles:
                    sc = c.get("_synthetic_count", 0)
                    st = c.get("_synthetic_total", 0)
                    if sc > 0 and st > 0:
                        syn_count += sc
                        total_count += st
                    else:
                        total_count += 1
                        if c.get("_synthetic"):
                            syn_count += 1
                if total_count > 0:
                    indicators["gap_fill_pct"] = (syn_count / total_count) * 100
                else:
                    indicators["gap_fill_pct"] = 0.0

        # Calculate indicators for the previous CLOSED candle (for crossing detection)
        # We need at least 4 candles total: 3 closed + 1 incomplete
        # This gives us 2 closed candles to compare (current closed vs previous closed)
        if calculate_previous and len(candles) > 3:
            # Prior-closed-candle values, cached per candle close when the caller supplies a key.
            # NEVER derived from the previous evaluation's snapshot (see previous_indicators_cache).
            cache_key = None
            if prev_cache_key is not None:
                last, before = candles[-2], candles[-3]
                cache_key = (
                    prev_cache_key, frozenset(required_indicators),
                    str(last.get("start")), last.get("close"),
                    str(before.get("start")), before.get("close"),
                )
            prev_indicators = _prev_cache_get(cache_key) if cache_key is not None else None
            if prev_indicators is None:
                # Recursively calculate indicators using candles[:-1]; this gives indicators
                # from the SECOND-to-last closed candle.
                prev_indicators = self.calculate_all_indicators(
                    candles[:-1], required_indicators, calculate_previous=False
                )
                if cache_key is not None:
                    _prev_cache_put(cache_key, prev_indicators)
            # Add prev_ prefix to all keys (including price for BB% crossing detection)
            for key, value in prev_indicators.items():
                indicators[f"prev_{key}"] = value

        return indicators

    def calculate_atr(
        self,
        highs: List[float],
        lows: List[float],
        closes: List[float],
        period: int = 14,
    ) -> float | None:
        """Wilder Average True Range. Delegates to the shared spacing helper."""
        self._require_valid_period(period, "atr")
        from app.strategies.safety_order_spacing import calculate_atr
        return calculate_atr(highs, lows, closes, period)

    def calculate_efficiency_ratio(self, closes: List[float], period: int = 14) -> float | None:
        """Kaufman Efficiency Ratio from closes only: net change over path length.

        ER = |close[-1] - close[-period-1]| / sum(|close[i] - close[i-1]|).
        1.0 = straight trend, 0.0 = pure chop. A flat series (zero path
        length) is defined as 0.0, never NaN.
        """
        self._require_valid_period(period, "efficiency_ratio")
        if len(closes) < period + 1:
            return None
        window = closes[-(period + 1):]
        net_change = abs(window[-1] - window[0])
        path_length = sum(abs(window[i] - window[i - 1]) for i in range(1, len(window)))
        if path_length == 0:
            return 0.0
        return net_change / path_length

    def calculate_rsi(self, prices: List[float], period: int = 14) -> float | None:
        """Calculate RSI (Relative Strength Index)"""
        self._require_valid_period(period, "rsi")
        if len(prices) < period + 1:
            return None

        # Calculate price changes
        changes = [prices[i] - prices[i - 1] for i in range(1, len(prices))]

        gains = [change if change > 0 else 0 for change in changes]
        losses = [-change if change < 0 else 0 for change in changes]

        # Initial average gain/loss
        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period

        # Smooth using Wilder's method
        for i in range(period, len(gains)):
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period

        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))
        return rsi

    def calculate_sma(self, prices: List[float], period: int) -> float | None:
        """Calculate SMA (Simple Moving Average)"""
        self._require_valid_period(period, "sma")
        if len(prices) < period:
            return None
        return sum(prices[-period:]) / period

    def calculate_ema(self, prices: List[float], period: int) -> float | None:
        """Calculate EMA (Exponential Moving Average)"""
        self._require_valid_period(period, "ema")
        if len(prices) < period:
            return None

        multiplier = 2 / (period + 1)

        # Start with SMA for initial value
        ema = sum(prices[:period]) / period

        # Calculate EMA for remaining values
        for price in prices[period:]:
            ema = (price - ema) * multiplier + ema

        return ema

    def calculate_macd(
        self, prices: List[float], fast_period: int = 12, slow_period: int = 26, signal_period: int = 9
    ) -> tuple[float | None, float | None, float | None]:
        """
        Calculate MACD (Moving Average Convergence Divergence)

        Returns:
            (macd_line, signal_line, histogram)
        """
        self._require_valid_period(fast_period, "macd.fast_period")
        self._require_valid_period(slow_period, "macd.slow_period")
        self._require_valid_period(signal_period, "macd.signal_period")
        if len(prices) < slow_period + signal_period:
            return None, None, None

        # Calculate fast and slow EMAs
        fast_ema = self.calculate_ema(prices, fast_period)
        slow_ema = self.calculate_ema(prices, slow_period)

        if fast_ema is None or slow_ema is None:
            return None, None, None

        macd_line = fast_ema - slow_ema

        # Build MACD history incrementally in O(n) using EMA recurrence
        fast_multiplier = 2 / (fast_period + 1)
        slow_multiplier = 2 / (slow_period + 1)

        # Seed EMAs from SMA of initial periods
        inc_fast_ema = sum(prices[:fast_period]) / fast_period
        inc_slow_ema = sum(prices[:slow_period]) / slow_period

        # Walk fast EMA forward to slow_period start point
        for price in prices[fast_period:slow_period]:
            inc_fast_ema = (price - inc_fast_ema) * fast_multiplier + inc_fast_ema

        # Now walk both EMAs forward together, collecting MACD values
        macd_values = [inc_fast_ema - inc_slow_ema]
        for price in prices[slow_period:]:
            inc_fast_ema = (price - inc_fast_ema) * fast_multiplier + inc_fast_ema
            inc_slow_ema = (price - inc_slow_ema) * slow_multiplier + inc_slow_ema
            macd_values.append(inc_fast_ema - inc_slow_ema)

        # Signal line is EMA of MACD line
        if len(macd_values) < signal_period:
            return macd_line, None, None

        signal_line = self.calculate_ema(macd_values, signal_period)

        if signal_line is None:
            return macd_line, None, None

        histogram = macd_line - signal_line

        return macd_line, signal_line, histogram

    def calculate_bollinger_bands(
        self, prices: List[float], period: int = 20, std_dev: float = 2.0
    ) -> tuple[float | None, float | None, float | None]:
        """
        Calculate Bollinger Bands

        Returns:
            (upper_band, middle_band, lower_band)
        """
        self._require_valid_period(period, "bollinger")
        if len(prices) < period:
            return None, None, None

        middle_band = self.calculate_sma(prices, period)

        if middle_band is None:
            return None, None, None

        # Calculate standard deviation
        recent_prices = prices[-period:]
        variance = sum((p - middle_band) ** 2 for p in recent_prices) / period
        std = math.sqrt(variance)

        upper_band = middle_band + (std_dev * std)
        lower_band = middle_band - (std_dev * std)

        return upper_band, middle_band, lower_band

    def calculate_stochastic(
        self, highs: List[float], lows: List[float], closes: List[float], k_period: int = 14, d_period: int = 3
    ) -> tuple[float | None, float | None]:
        """
        Calculate Stochastic Oscillator

        Returns:
            (k_value, d_value)
        """
        self._require_valid_period(k_period, "stochastic.k_period")
        self._require_valid_period(d_period, "stochastic.d_period")
        if len(closes) < k_period:
            return None, None

        # Calculate %K
        recent_highs = highs[-k_period:]
        recent_lows = lows[-k_period:]
        current_close = closes[-1]

        highest_high = max(recent_highs)
        lowest_low = min(recent_lows)

        if highest_high == lowest_low:
            k_value = 50.0
        else:
            k_value = ((current_close - lowest_low) / (highest_high - lowest_low)) * 100

        # Calculate %D (SMA of %K)
        # Need to calculate K for last d_period candles
        # E13: Stop one iteration early and reuse the already-computed k_value for the last entry
        k_values = []
        loop_end = len(closes) - 1  # Stop before last (we already have k_value for it)
        for i in range(max(k_period, len(closes) - d_period), loop_end):
            if i < k_period:
                continue
            period_highs = highs[i - k_period:i]
            period_lows = lows[i - k_period:i]
            period_close = closes[i]

            h_high = max(period_highs)
            l_low = min(period_lows)

            if h_high == l_low:
                k_values.append(50.0)
            else:
                k_val = ((period_close - l_low) / (h_high - l_low)) * 100
                k_values.append(k_val)

        # Append the already-computed k_value for the current candle
        k_values.append(k_value)

        if len(k_values) < d_period:
            return k_value, None

        d_value = sum(k_values[-d_period:]) / d_period

        return k_value, d_value

    def calculate_vwap(
        self, highs: List[float], lows: List[float], closes: List[float], volumes: List[float]
    ) -> float | None:
        """
        Calculate VWAP (Volume-Weighted Average Price) over all provided candles.

        VWAP = sum(typical_price * volume) / sum(volume)
        Typical price = (high + low + close) / 3
        """
        if not highs or len(highs) != len(volumes) or not any(v > 0 for v in volumes):
            return None

        cumulative_tp_vol = 0.0
        cumulative_vol = 0.0
        for h, l, c, v in zip(highs, lows, closes, volumes):
            cumulative_tp_vol += ((h + l + c) / 3.0) * v
            cumulative_vol += v

        return cumulative_tp_vol / cumulative_vol if cumulative_vol > 0 else None

    def extract_required_indicators(self, conditions_config: Dict[str, Any]) -> Set[str]:
        """
        Extract which indicators need to be calculated from conditions config

        Args:
            conditions_config: Dictionary containing condition groups

        Returns:
            Set of indicator keys needed
        """
        required = set()

        def process_group(group: Dict[str, Any]):
            # Process conditions
            for condition in group.get("conditions", []):
                required.add(self._get_indicator_key(condition))

                # If comparing to another indicator
                if condition.get("value_type") == "indicator":
                    compare_condition = {
                        "indicator": condition.get("compare_indicator"),
                        "indicator_params": condition.get("compare_indicator_params", {}),
                    }
                    required.add(self._get_indicator_key(compare_condition))

            # Process sub-groups recursively
            for sub_group in group.get("sub_groups", []):
                process_group(sub_group)

        # Process buy and sell conditions
        if "buy_conditions" in conditions_config:
            process_group(conditions_config["buy_conditions"])
        if "sell_conditions" in conditions_config:
            process_group(conditions_config["sell_conditions"])

        return required

    def _get_indicator_key(self, condition: Dict[str, Any]) -> str:
        """Generate indicator key from condition"""
        indicator = condition.get("indicator")
        params = condition.get("indicator_params", {})

        if indicator == "price":
            return "price"
        elif indicator == "volume":
            return "volume"
        elif indicator == "volume_rsi":
            period = params.get("period", 14)
            return f"volume_rsi_{period}"
        elif indicator == "rsi":
            period = params.get("period", 14)
            return f"rsi_{period}"
        elif indicator in ["macd", "macd_signal", "macd_histogram"]:
            fast = params.get("fast_period", 12)
            slow = params.get("slow_period", 26)
            signal = params.get("signal_period", 9)
            return f"macd_{fast}_{slow}_{signal}"
        elif indicator == "sma":
            period = params.get("period", 20)
            return f"sma_{period}"
        elif indicator == "ema":
            period = params.get("period", 20)
            return f"ema_{period}"
        elif indicator in ["bollinger_upper", "bollinger_middle", "bollinger_lower"]:
            period = params.get("period", 20)
            std_dev = params.get("std_dev", 2)
            return f"bb_upper_{period}_{std_dev}"  # Will calculate all 3 bands
        elif indicator in ["stochastic_k", "stochastic_d"]:
            k_period = params.get("k_period", 14)
            d_period = params.get("d_period", 3)
            return f"stoch_k_{k_period}_{d_period}"  # Will calculate both K and D

        return "unknown"
