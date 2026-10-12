"""
Bull Flag Scanner Module

Utilities for detecting volume spikes and bull flag patterns on USD trading pairs.
Used by the BullFlagStrategy to find entry opportunities.
"""

import asyncio
from app.utils.timeutil import utc_epoch, utcnow, utcnow_epoch
import logging
import random
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BlacklistedCoin, ScannerLog

logger = logging.getLogger(__name__)

# Cache for volume SMA to avoid repeated API calls
_volume_sma_cache: Dict[str, Tuple[float, datetime]] = {}
VOLUME_SMA_CACHE_HOURS = 4


async def get_tradeable_usd_coins(
    db: AsyncSession,
    user_id: Optional[int] = None,
    allowed_categories: Optional[List[str]] = None,
) -> List[str]:
    """
    Get USD pairs for coins in allowed categories.

    Queries the BlacklistedCoin table for coins in allowed categories,
    then builds product_ids like "{symbol}-USD".

    Args:
        db: Database session
        user_id: If provided, include both global entries (user_id IS NULL)
                 and this user's entries. If None, only global entries.
        allowed_categories: Bot-level category allowlist. Falls back to Settings
                            when omitted for legacy callers.

    Returns:
        List of product IDs (e.g., ["ETH-USD", "SOL-USD", ...])
    """
    # Import here to avoid circular import
    from app.services.settings_service import get_allowed_categories

    # Bot-level categories are authoritative; Settings remains the legacy fallback.
    allowed = allowed_categories if allowed_categories is not None else await get_allowed_categories(db)
    allowed = [str(category).upper() for category in allowed]
    logger.debug(f"Allowed categories: {allowed}")

    if not allowed:
        logger.warning("No allowed categories configured, defaulting to APPROVED")
        allowed = ["APPROVED"]

    # Load the scoped symbol universe, then use the monitor's authoritative
    # category filter so per-user rows correctly override global categories.
    if user_id is not None:
        ownership_filter = or_(BlacklistedCoin.user_id.is_(None), BlacklistedCoin.user_id == user_id)
        query = select(BlacklistedCoin.symbol).where(ownership_filter)
    else:
        query = select(BlacklistedCoin.symbol).where(BlacklistedCoin.user_id.is_(None))
    result = await db.execute(query)
    symbols = list(dict.fromkeys(row[0] for row in result.fetchall()))

    product_ids = [f"{symbol}-USD" for symbol in symbols]
    from app.services.coin_category_filter import filter_pairs_by_allowed_categories
    product_ids = await filter_pairs_by_allowed_categories(
        db, product_ids, allowed, user_id=user_id,
    )
    logger.info(f"Found {len(product_ids)} tradeable USD coins in categories {allowed}")

    return product_ids


async def calculate_volume_sma_50(
    exchange_client: Any,
    product_id: str,
    force_refresh: bool = False
) -> Optional[float]:
    """
    Calculate 50-day SMA of daily volume for a product.

    Uses caching to avoid repeated API calls. Cache expires after 4 hours.

    Args:
        exchange_client: Coinbase client instance
        product_id: Trading pair (e.g., "ETH-USD")
        force_refresh: Force cache refresh

    Returns:
        50-day average daily volume, or None if unable to calculate
    """
    # Check cache
    cache_key = product_id
    if not force_refresh and cache_key in _volume_sma_cache:
        cached_value, cached_time = _volume_sma_cache[cache_key]
        cache_age = utcnow() - cached_time
        if cache_age < timedelta(hours=VOLUME_SMA_CACHE_HOURS):
            return cached_value

    try:
        # Fetch 55 days of daily candles (extra buffer for calculation)
        # Calculate start/end timestamps (Coinbase API requires these, not limit)
        end_time = int(utcnow_epoch())
        start_time = int(utc_epoch(utcnow() - timedelta(days=55)))
        candles = await exchange_client.get_candles(
            product_id=product_id,
            granularity="ONE_DAY",
            start=start_time,
            end=end_time
        )

        if not candles or len(candles) < 50:
            logger.warning(f"Insufficient candle data for {product_id}: {len(candles) if candles else 0} candles")
            return None

        # Extract volumes (candle format: [timestamp, low, high, open, close, volume])
        volumes = []
        for candle in candles[:50]:  # Use most recent 50 days
            if isinstance(candle, dict):
                volume = float(candle.get("volume", 0))
            else:
                # Assume list format [timestamp, low, high, open, close, volume]
                volume = float(candle[5]) if len(candle) > 5 else 0
            volumes.append(volume)

        if not volumes:
            return None

        # Calculate SMA
        avg_volume = sum(volumes) / len(volumes)

        # Cache the result
        _volume_sma_cache[cache_key] = (avg_volume, utcnow())

        logger.debug(f"{product_id} 50-day avg volume: {avg_volume:.2f}")
        return avg_volume

    except Exception as e:
        logger.error(f"Error calculating volume SMA for {product_id}: {e}")
        return None


async def detect_volume_spike(
    exchange_client: Any,
    product_id: str,
    multiplier: float = 5.0
) -> Tuple[bool, float, float]:
    """
    Check if current 24h volume >= multiplier * 50-day average volume.

    Args:
        exchange_client: Coinbase client instance
        product_id: Trading pair (e.g., "ETH-USD")
        multiplier: Volume spike threshold (default 5x)

    Returns:
        Tuple of (is_spike, current_volume, avg_volume)
    """
    try:
        # Get 50-day average
        avg_volume = await calculate_volume_sma_50(exchange_client, product_id)
        if avg_volume is None or avg_volume <= 0:
            return (False, 0.0, 0.0)

        # Get current 24h volume from product endpoint (ticker doesn't have volume)
        product = await exchange_client.get_product(product_id)
        if not product:
            return (False, 0.0, avg_volume)

        current_volume = float(product.get("volume_24h", 0) or product.get("volume", 0))

        # Check for spike
        threshold = avg_volume * multiplier
        is_spike = current_volume >= threshold

        if is_spike:
            logger.info(
                f"Volume spike detected for {product_id}: "
                f"{current_volume:.2f} >= {threshold:.2f} ({multiplier}x avg)"
            )

        return (is_spike, current_volume, avg_volume)

    except Exception as e:
        logger.error(f"Error detecting volume spike for {product_id}: {e}")
        return (False, 0.0, 0.0)


def detect_bull_flag_pattern(
    candles: List[Dict[str, Any]],
    config: Dict[str, Any]
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Detect bull flag pattern in candle data.

    Algorithm:
    1. Find the POLE: Series of up candles with significant gain
    2. Find the FLAG: Pullback with minimum red candles
    3. Find CONFIRMATION: First green candle after pullback
    4. Validate retracement is within acceptable range
    4.5. Validate VOLUME CONFIRMATION: pullback (sell) volume must be lower than
         pole (buy) volume - indicates weak selling pressure during pullback
    5. Calculate stop_loss (pullback low) and take_profit_target (2x risk)
    6. REJECT if take_profit_target > pole_high

    Args:
        candles: List of candle dicts, most recent first. Each has:
                 open, high, low, close, volume, timestamp
        config: Strategy configuration with:
                - min_pole_candles: Minimum candles in pole (default 3)
                - min_pole_gain_pct: Minimum % gain in pole (default 3.0)
                - min_pullback_candles: Minimum red candles in pullback (default 2)
                - max_pullback_candles: Maximum pullback length (default 8)
                - pullback_retracement_max: Max % of pole retraced (default 50.0)
                - reward_risk_ratio: TTP target multiplier (default 2.0)

    Returns:
        Tuple of (pattern_dict, rejection_reason):
        - On success: (pattern_dict, None)
        - On failure: (None, "specific rejection reason")
    """
    # Extract config with defaults
    min_pole_candles = config.get("min_pole_candles", 3)
    min_pole_gain_pct = config.get("min_pole_gain_pct", 3.0)
    min_pullback_candles = config.get("min_pullback_candles", 2)
    max_pullback_candles = config.get("max_pullback_candles", 8)
    pullback_retracement_max = config.get("pullback_retracement_max", 50.0)
    reward_risk_ratio = config.get("reward_risk_ratio", 2.0)

    if not candles or len(candles) < (min_pole_candles + min_pullback_candles + 1):
        needed = min_pole_candles + min_pullback_candles + 1
        have = len(candles) if candles else 0
        return (None, f"Not enough candles: {have} < {needed}")

    # Ensure candles are in chronological order (oldest first for analysis)
    # API usually returns newest first, so we may need to reverse
    if len(candles) > 1:
        first_ts = _get_candle_timestamp(candles[0])
        last_ts = _get_candle_timestamp(candles[-1])
        if first_ts > last_ts:
            candles = list(reversed(candles))

    # Step 1: Look for CONFIRMATION candle (most recent green candle)
    confirmation, reject = _find_confirmation(candles, min_pullback_candles, min_pole_candles)
    if reject:
        return (None, reject)
    confirmation_idx, confirmation_candle, entry_price = confirmation

    # Step 2: Find FLAG (pullback) - red candles before confirmation
    flag, reject = _find_pullback(
        candles, confirmation_idx, min_pullback_candles, max_pullback_candles
    )
    if reject:
        return (None, reject)
    red_count, pullback_low, pullback_end_idx, pullback_avg_volume = flag

    # Step 3: Find POLE before pullback
    pole, reject = _find_pole(candles, pullback_end_idx, min_pole_candles, min_pole_gain_pct)
    if reject:
        return (None, reject)
    pole_high, pole_low, pole_gain_pct, pole_candle_count, pole_avg_volume = pole

    # Step 4: Validate retracement
    pole_range = pole_high - pole_low
    if pole_range <= 0:
        return (None, "Invalid pole_range <= 0")

    retracement = ((pole_high - pullback_low) / pole_range) * 100
    if retracement > pullback_retracement_max:
        return (None, f"Retracement too deep: {retracement:.2f}% > {pullback_retracement_max}% max")

    # Step 4.5: Validate volume confirmation - pullback (sell) volume should be lower than pole (buy) volume
    # This indicates weak selling pressure during pullback, a healthy bull flag characteristic
    if pole_avg_volume > 0 and pullback_avg_volume >= pole_avg_volume:
        return (
            None,
            f"Volume confirmation failed: pullback_avg_vol"
            f" {pullback_avg_volume:.0f} >= pole_avg_vol"
            f" {pole_avg_volume:.0f}"
        )

    # Step 5: Calculate stop loss and take profit target
    stop_loss = pullback_low
    risk = entry_price - stop_loss

    if risk <= 0:
        return (None, f"Invalid risk: entry {entry_price:.4f} <= stop_loss {stop_loss:.4f}")

    take_profit_target = entry_price + (risk * reward_risk_ratio)

    # Note: Bull flags are continuation patterns - we EXPECT price to break above pole_high
    # So we do NOT reject patterns where take_profit_target > pole_high
    # That's actually the whole point of trading a bull flag!

    # Calculate volume ratio for logging
    volume_ratio = pole_avg_volume / pullback_avg_volume if pullback_avg_volume > 0 else float('inf')

    # Pattern is valid - return pattern data
    pattern = {
        "entry_price": entry_price,
        "stop_loss": stop_loss,
        "take_profit_target": take_profit_target,
        "pole_high": pole_high,
        "pole_low": pole_low,
        "pole_gain_pct": pole_gain_pct,
        "pole_candle_count": pole_candle_count,
        "pole_avg_volume": pole_avg_volume,
        "pullback_low": pullback_low,
        "pullback_candles": red_count,
        "pullback_avg_volume": pullback_avg_volume,
        "volume_ratio": volume_ratio,  # pole_volume / pullback_volume (higher = better)
        "retracement_pct": retracement,
        "risk": risk,
        "reward": take_profit_target - entry_price,
        "risk_reward_ratio": reward_risk_ratio,
        "confirmation_timestamp": _get_candle_timestamp(confirmation_candle),
        "pattern_valid": True,
    }

    logger.info(
        f"Bull flag pattern detected: entry={entry_price:.4f}, "
        f"SL={stop_loss:.4f}, TP={take_profit_target:.4f}, "
        f"pole_gain={pole_gain_pct:.2f}%, retracement={retracement:.2f}%, "
        f"volume_ratio={volume_ratio:.2f}x (pole/pullback)"
    )

    return (pattern, None)  # Success: pattern dict, no rejection reason


def _get_ohlc(candle):
    """Extract (open, high, low, close) from candle (dict or list format)."""
    if isinstance(candle, dict):
        return (
            float(candle.get("open", 0)),
            float(candle.get("high", 0)),
            float(candle.get("low", 0)),
            float(candle.get("close", 0))
        )
    else:
        # List format: [timestamp, low, high, open, close, volume]
        return (float(candle[3]), float(candle[2]), float(candle[1]), float(candle[4]))


def _get_volume(candle):
    """Extract volume from candle (dict or list format)."""
    if isinstance(candle, dict):
        return float(candle.get("volume", 0))
    else:
        # List format: [timestamp, low, high, open, close, volume]
        return float(candle[5]) if len(candle) > 5 else 0


def _is_green(candle):
    open_price, _, _, close_price = _get_ohlc(candle)
    return close_price > open_price


def _is_red(candle):
    open_price, _, _, close_price = _get_ohlc(candle)
    return close_price < open_price


def _find_confirmation(candles, min_pullback_candles, min_pole_candles):
    """Step 1: most recent green candle with room for flag+pole before it.

    Returns ((idx, candle, entry_price), None) or (None, rejection_reason).
    """
    n = len(candles)
    confirmation_idx = None
    for i in range(n - 1, -1, -1):
        if _is_green(candles[i]):
            confirmation_idx = i
            break

    if confirmation_idx is None:
        return None, "No green confirmation candle found in recent history"
    if confirmation_idx < min_pullback_candles + min_pole_candles:
        min_before = min_pullback_candles + min_pole_candles
        return None, (
            f"Confirmation at idx {confirmation_idx} too early,"
            f" need {min_before} candles before it"
        )

    confirmation_candle = candles[confirmation_idx]
    _, _, _, entry_price = _get_ohlc(confirmation_candle)
    return (confirmation_idx, confirmation_candle, entry_price), None


def _find_pullback(candles, confirmation_idx, min_pullback_candles, max_pullback_candles):
    """Step 2: red-candle pullback window before the confirmation candle.

    More flexible: allows for dojis or small green bounces within the pullback
    zone. Returns ((red_count, pullback_low, pullback_end_idx, avg_volume), None)
    or (None, rejection_reason).
    """
    pullback_window_start = confirmation_idx - 1
    pullback_window_end = max(0, confirmation_idx - max_pullback_candles - 2)  # Extra buffer for flexibility

    red_count = 0
    pullback_low = float("inf")
    pullback_high = 0.0
    pullback_total_volume = 0.0  # Track sell/red volume during pullback
    first_red_idx = None
    last_red_idx = None

    # Scan backwards through the pullback window
    for i in range(pullback_window_start, pullback_window_end - 1, -1):
        candle = candles[i]
        open_price, high, low, close_price = _get_ohlc(candle)

        if _is_red(candle):
            red_count += 1
            pullback_total_volume += _get_volume(candle)
            pullback_low = min(pullback_low, low)
            pullback_high = max(pullback_high, high)
            if first_red_idx is None:
                first_red_idx = i
            last_red_idx = i
        else:
            # Allow non-red candles within the pullback if we've found red ones
            # But also track their range as part of pullback zone
            if first_red_idx is not None:
                pullback_low = min(pullback_low, low)
                pullback_high = max(pullback_high, high)

        # Stop if we've found enough red candles and hit a clearly bullish candle
        # (strong green that's not just a small bounce)
        if red_count >= min_pullback_candles:
            # Check if this is a strong reversal (pole-like) candle
            if _is_green(candle):
                gain_pct = ((close_price - open_price) / open_price * 100) if open_price > 0 else 0
                if gain_pct > 1.0:  # Strong green candle, likely start of pole
                    break

    if red_count < min_pullback_candles:
        return None, f"Insufficient pullback: {red_count} red candles < {min_pullback_candles} min"

    # Check total pullback window isn't too long
    if first_red_idx is not None and last_red_idx is not None:
        pullback_span = first_red_idx - last_red_idx + 1
        if pullback_span > max_pullback_candles:
            return None, f"Pullback too spread out: {pullback_span} candle span > {max_pullback_candles} max"

    pullback_end_idx = last_red_idx - 1 if last_red_idx is not None else pullback_window_start - red_count
    pullback_avg_volume = pullback_total_volume / red_count if red_count > 0 else 0
    return (red_count, pullback_low, pullback_end_idx, pullback_avg_volume), None


def _find_pole(candles, pullback_end_idx, min_pole_candles, min_pole_gain_pct):
    """Step 3: upward-trending pole before the pullback.

    Returns ((pole_high, pole_low, gain_pct, candle_count, avg_volume), None)
    or (None, rejection_reason).
    """
    pole_high = 0.0
    pole_low = float("inf")
    pole_candle_count = 0
    pole_total_volume = 0.0  # Track buy/green volume during pole

    for i in range(pullback_end_idx, -1, -1):
        candle = candles[i]
        _, high, low, close_price = _get_ohlc(candle)

        # Pole should be upward trending
        if _is_green(candle) or (i > 0 and close_price > _get_ohlc(candles[i - 1])[3]):
            pole_high = max(pole_high, high)
            pole_low = min(pole_low, low)
            pole_candle_count += 1
            pole_total_volume += _get_volume(candle)  # Accumulate buy volume
        else:
            # End of pole trend
            break

    if pole_candle_count < min_pole_candles:
        return None, f"Insufficient pole: {pole_candle_count} candles < {min_pole_candles} min"

    pole_avg_volume = pole_total_volume / pole_candle_count if pole_candle_count > 0 else 0

    # Calculate pole gain
    if pole_low <= 0:
        return None, "Invalid pole_low <= 0"
    pole_gain_pct = ((pole_high - pole_low) / pole_low) * 100

    if pole_gain_pct < min_pole_gain_pct:
        return None, f"Insufficient pole gain: {pole_gain_pct:.2f}% < {min_pole_gain_pct}% min"

    return (pole_high, pole_low, pole_gain_pct, pole_candle_count, pole_avg_volume), None


def _get_candle_timestamp(candle: Any) -> int:
    """Extract timestamp from candle (dict or list format)."""
    if isinstance(candle, dict):
        ts = candle.get("start") or candle.get("timestamp") or candle.get("time")
        return int(ts) if ts else 0
    else:
        return int(candle[0]) if candle else 0


def clear_volume_cache():
    """Clear the volume SMA cache (useful for testing)."""
    global _volume_sma_cache
    _volume_sma_cache = {}


async def log_scanner_decision(
    db: AsyncSession,
    bot_id: int,
    product_id: str,
    scan_type: str,
    decision: str,
    reason: str,
    current_price: Optional[float] = None,
    volume_ratio: Optional[float] = None,
    pattern_data: Optional[Dict[str, Any]] = None
):
    """
    Log a scanner decision to the database.

    Args:
        db: Database session
        bot_id: Bot ID making the decision
        product_id: Trading pair being scanned
        scan_type: Type of scan (volume_check, pattern_check, entry_signal)
        decision: Decision made (passed, rejected, triggered, hold)
        reason: Human-readable explanation
        current_price: Current price (optional)
        volume_ratio: Volume ratio vs average (optional)
        pattern_data: Pattern detection data (optional)
    """
    try:
        log_entry = ScannerLog(
            bot_id=bot_id,
            product_id=product_id,
            scan_type=scan_type,
            decision=decision,
            reason=reason,
            current_price=current_price,
            volume_ratio=volume_ratio,
            pattern_data=pattern_data,
        )
        db.add(log_entry)
        # Don't commit here - let caller handle transaction
    except Exception as e:
        logger.error(f"Error logging scanner decision: {e}")


async def scan_for_bull_flag_opportunities(
    db: AsyncSession,
    exchange_client: Any,
    config: Dict[str, Any],
    max_coins: int = 200,
    bot_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Scan allowed USD coins for bull flag opportunities.

    This is the main entry point for the bull flag scanner.
    Uses two-phase batched concurrency for efficient API usage:
    - Phase 1: Parallel volume checks (10 concurrent, 0.1s between batches)
    - Phase 2: Parallel pattern checks only for coins that passed volume

    Args:
        db: Database session
        exchange_client: Coinbase client instance
        config: Strategy configuration
        max_coins: Maximum coins to scan (default 200 to cover all approved)
        bot_id: Bot ID for logging scanner decisions (optional)
        user_id: User ID for scoping blacklist/category queries (optional)

    Returns:
        List of opportunities with product_id and pattern data
    """
    # Get tradeable coins from allowed categories (scoped to user)
    configured_categories = config.get("allowed_categories") or None
    normalized_categories = (
        [str(category).upper() for category in configured_categories]
        if configured_categories else None
    )
    product_ids = await get_tradeable_usd_coins(
        db,
        user_id=user_id,
        allowed_categories=normalized_categories,
    )
    if not product_ids:
        logger.warning("No tradeable USD coins found")
        return []

    total_available = len(product_ids)

    # If we need to limit, shuffle first so different coins get priority each scan
    if len(product_ids) > max_coins:
        random.shuffle(product_ids)
        product_ids = product_ids[:max_coins]
        logger.info(f"Limiting scan to {max_coins} of {total_available} available coins (shuffled)")

    volume_multiplier = config.get("volume_multiplier", 5.0)
    timeframe = config.get("timeframe", "FIFTEEN_MINUTE")

    # Rate limiting config (stay well under Coinbase's 10 req/sec)
    batch_size = config.get("scan_batch_size", 10)  # Concurrent requests per batch
    batch_delay = config.get("scan_batch_delay", 0.15)  # Seconds between batches

    logger.info(f"Scanning {len(product_ids)} USD coins for bull flag patterns (batch_size={batch_size})...")

    volume_passed = await _scan_phase1_volume(
        db, exchange_client, product_ids, volume_multiplier,
        batch_size, batch_delay, bot_id,
    )
    if not volume_passed:
        return []

    return await _scan_phase2_patterns(
        db, exchange_client, config, volume_passed, timeframe,
        batch_size, batch_delay, bot_id,
    )


async def _scan_phase1_volume(
    db: AsyncSession,
    exchange_client: Any,
    product_ids: List[str],
    volume_multiplier: float,
    batch_size: int,
    batch_delay: float,
    bot_id: Optional[int],
) -> List[Dict[str, Any]]:
    """Phase 1: batched parallel volume-spike checks across all candidates."""
    async def check_volume(product_id: str) -> Optional[Dict[str, Any]]:
        """Check volume for a single coin. Returns data if spike detected."""
        try:
            is_spike, current_vol, avg_vol = await detect_volume_spike(
                exchange_client, product_id, volume_multiplier
            )
            vol_ratio = current_vol / avg_vol if avg_vol > 0 else 0

            if is_spike:
                return {
                    "product_id": product_id,
                    "current_vol": current_vol,
                    "avg_vol": avg_vol,
                    "vol_ratio": vol_ratio,
                }
            else:
                # Log rejection (sample only to avoid log spam)
                if bot_id and hash(product_id) % 10 == 0:
                    await log_scanner_decision(
                        db=db,
                        bot_id=bot_id,
                        product_id=product_id,
                        scan_type="volume_check",
                        decision="rejected",
                        reason=(
                            f"Volume {current_vol:.0f} below"
                            f" {volume_multiplier}x threshold"
                            f" ({avg_vol * volume_multiplier:.0f})."
                            f" Ratio: {vol_ratio:.2f}x"
                        ),
                        volume_ratio=vol_ratio,
                    )
                return None
        except Exception as e:
            logger.debug(f"Volume check error for {product_id}: {e}")
            return None

    # Process volume checks in batches
    volume_passed = []
    for i in range(0, len(product_ids), batch_size):
        batch = product_ids[i:i + batch_size]
        results = await asyncio.gather(*[check_volume(pid) for pid in batch])
        volume_passed.extend([r for r in results if r is not None])

        # Small delay between batches to avoid rate limiting
        if i + batch_size < len(product_ids):
            await asyncio.sleep(batch_delay)

    logger.info(f"Phase 1 complete: {len(volume_passed)} of {len(product_ids)} coins passed volume check")

    # Log volume spike passes
    for vp in volume_passed:
        if bot_id:
            await log_scanner_decision(
                db=db,
                bot_id=bot_id,
                product_id=vp["product_id"],
                scan_type="volume_check",
                decision="passed",
                reason=(
                    f"Volume spike detected:"
                    f" {vp['current_vol']:.0f} >="
                    f" {volume_multiplier}x avg"
                    f" ({vp['avg_vol']:.0f})."
                    f" Ratio: {vp['vol_ratio']:.2f}x"
                ),
                volume_ratio=vp["vol_ratio"],
            )

    return volume_passed


async def _scan_phase2_patterns(
    db: AsyncSession,
    exchange_client: Any,
    config: Dict[str, Any],
    volume_passed: List[Dict[str, Any]],
    timeframe: str,
    batch_size: int,
    batch_delay: float,
    bot_id: Optional[int],
) -> List[Dict[str, Any]]:
    """Phase 2: batched parallel pattern checks for volume-passed coins."""
    opportunities: List[Dict[str, Any]] = []
    granularity_minutes = {
        "ONE_MINUTE": 1, "FIVE_MINUTE": 5, "FIFTEEN_MINUTE": 15,
        "THIRTY_MINUTE": 30, "ONE_HOUR": 60, "TWO_HOUR": 120,
        "SIX_HOUR": 360, "ONE_DAY": 1440
    }
    minutes = granularity_minutes.get(timeframe, 15)
    lookback_minutes = minutes * 50  # 50 candles worth

    async def check_pattern(vol_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Check pattern for a single coin. Returns opportunity if pattern found."""
        product_id = vol_data["product_id"]
        vol_ratio = vol_data["vol_ratio"]

        try:
            pattern_end_time = int(utcnow_epoch())
            pattern_start_time = int(utc_epoch(utcnow() - timedelta(minutes=lookback_minutes)))
            candles = await exchange_client.get_candles(
                product_id=product_id,
                granularity=timeframe,
                start=pattern_start_time,
                end=pattern_end_time
            )

            if not candles:
                if bot_id:
                    await log_scanner_decision(
                        db=db,
                        bot_id=bot_id,
                        product_id=product_id,
                        scan_type="pattern_check",
                        decision="rejected",
                        reason="No candle data available for pattern analysis",
                        volume_ratio=vol_ratio,
                    )
                return None

            # Get current price for logging
            current_price = None
            if (
                not isinstance(candles[0], dict)
                or candles[0].get("start", 0) < candles[-1].get("start", 0)
            ):
                last_candle = candles[-1]
            else:
                last_candle = candles[0]
            if isinstance(last_candle, dict):
                current_price = float(last_candle.get("close", 0))
            elif len(last_candle) > 4:
                current_price = float(last_candle[4])

            # Detect pattern - returns (pattern, rejection_reason) tuple
            pattern, rejection_reason = detect_bull_flag_pattern(candles, config)

            if pattern:
                # Log entry signal
                if bot_id:
                    await log_scanner_decision(
                        db=db,
                        bot_id=bot_id,
                        product_id=product_id,
                        scan_type="entry_signal",
                        decision="triggered",
                        reason=(
                            f"Bull flag pattern detected! Entry: ${pattern['entry_price']:.4f}, "
                            f"SL: ${pattern['stop_loss']:.4f}, TP: ${pattern['take_profit_target']:.4f}, "
                            f"R:R={pattern['risk_reward_ratio']:.1f}x, Pole gain: {pattern['pole_gain_pct']:.1f}%, "
                            f"Retracement: {pattern['retracement_pct']:.1f}%"
                        ),
                        current_price=current_price,
                        volume_ratio=vol_ratio,
                        pattern_data=pattern,
                    )
                return {
                    "product_id": product_id,
                    "pattern": pattern,
                    "current_volume": vol_data["current_vol"],
                    "avg_volume": vol_data["avg_vol"],
                    "volume_multiplier": vol_ratio,
                }
            else:
                if bot_id:
                    await log_scanner_decision(
                        db=db,
                        bot_id=bot_id,
                        product_id=product_id,
                        scan_type="pattern_check",
                        decision="rejected",
                        reason=rejection_reason or "Unknown rejection reason",
                        current_price=current_price,
                        volume_ratio=vol_ratio,
                    )
                return None

        except Exception as e:
            logger.error(f"Error checking pattern for {product_id}: {e}")
            if bot_id:
                await log_scanner_decision(
                    db=db,
                    bot_id=bot_id,
                    product_id=product_id,
                    scan_type="error",
                    decision="rejected",
                    reason=f"Scanner error: {str(e)}",
                )
            return None

    # Process pattern checks in batches
    for i in range(0, len(volume_passed), batch_size):
        batch = volume_passed[i:i + batch_size]
        results = await asyncio.gather(*[check_pattern(vd) for vd in batch])
        opportunities.extend([r for r in results if r is not None])

        # Small delay between batches
        if i + batch_size < len(volume_passed):
            await asyncio.sleep(batch_delay)

    logger.info(f"Phase 2 complete: Found {len(opportunities)} bull flag opportunities")
    return opportunities
