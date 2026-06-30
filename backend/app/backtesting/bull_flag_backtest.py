"""
Perps bull-flag backtest engine.

Replays historical candles through the bull-flag detector and simulates
leveraged perpetual-futures deals with the SAME 2R / trailing exit math the live
engine uses (the pure helpers in trading_engine/trailing_stops.py). This is a
dedicated path because:
  - bull-flag is not a registered TradingStrategy (the generic backtest engine
    in app/backtesting/__init__.py only replays registered strategies), and
  - its exits are R-multiple/trailing (monitor-driven), not strategy.should_sell.

Leverage model (isolated margin, long-only — bull flag is a long setup):
  notional   = margin * leverage
  base       = notional / entry_price
  pnl_quote  = (exit_price - entry_price) / entry_price * notional  - fees
  fees       = notional * fee_pct/100 * 2   (entry + exit)
  liquidation_price ≈ entry * (1 - 1/leverage + maintenance_margin_pct/100)
                      (loss capped at the full margin)

Intrabar exit convention (conservative, to avoid overstating returns): each
candle is evaluated adverse-extreme-first. The candle LOW drives stop /
liquidation / TTP-trigger checks; the candle HIGH drives TTP activation and
trailing-up. If a bar could plausibly hit both a stop and a profit target, the
stop is taken. Same-bar TTP activation defers its trigger check to the low of
the SAME bar but not below it.
"""

import logging
import math
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, List

from app.strategies.bull_flag_scanner import detect_bull_flag_pattern
from app.trading_engine.trailing_stops import (
    step_update_trailing_stop_loss,
    step_update_trailing_take_profit,
)
from app.backtesting import (
    BacktestResult,
    BacktestPosition,
    BacktestTrade,
)

logger = logging.getLogger(__name__)


@dataclass
class DealResult:
    """Outcome of a single simulated perps deal."""
    exit_price: float
    exit_reason: str
    pnl_quote: float
    bars_held: int
    entry_price: float


def _ohlc(candle: Dict[str, Any]) -> tuple:
    """(low, high, close, timestamp) from a candle dict."""
    low = float(candle.get("low", candle.get("close", 0)))
    high = float(candle.get("high", candle.get("close", 0)))
    close = float(candle.get("close", 0))
    ts = int(float(candle.get("start", candle.get("time", 0))))
    return low, high, close, ts


def _new_deal_position(entry_price: float, stop_loss: float, take_profit_target: float) -> SimpleNamespace:
    """A position-like state object the pure TSL/TTP helpers can drive."""
    return SimpleNamespace(
        id=0,
        average_buy_price=entry_price,
        entry_stop_loss=stop_loss,
        entry_take_profit_target=take_profit_target,
        trailing_stop_loss_price=stop_loss,
        trailing_stop_loss_active=True,
        trailing_tp_active=False,
        highest_price_since_tp=None,
        highest_price_since_entry=entry_price,
        exit_reason=None,
    )


def simulate_perps_deal(
    entry_price: float,
    stop_loss: float,
    take_profit_target: float,
    candles_after: List[Dict[str, Any]],
    *,
    leverage: int,
    margin: float,
    fee_pct: float = 0.0,
    maintenance_margin_pct: float = 0.0,
) -> DealResult:
    """Simulate one long leveraged bull-flag deal over the candles after entry.

    Returns a DealResult. Reuses the live pure exit helpers for every threshold
    so the backtest cannot drift from production exit behavior.
    """
    if entry_price <= 0 or leverage <= 0 or margin <= 0:
        raise ValueError("entry_price, leverage and margin must be positive")
    if stop_loss >= entry_price:
        raise ValueError("long stop_loss must be below entry_price")

    notional = margin * leverage
    risk = entry_price - stop_loss
    # Isolated-margin liquidation: loss of the full margin = a 1/leverage adverse
    # move. The maintenance buffer pulls it slightly closer to entry.
    liq_price = entry_price * (1.0 - 1.0 / leverage + maintenance_margin_pct / 100.0)

    fees = notional * (fee_pct / 100.0) * 2.0

    pos = _new_deal_position(entry_price, stop_loss, take_profit_target)

    def _book(exit_price: float, reason: str, bars: int, liquidated: bool = False) -> DealResult:
        if liquidated:
            pnl = -margin - fees  # isolated: can't lose more than margin (+ fees)
        else:
            pnl = (exit_price - entry_price) / entry_price * notional - fees
            # Never worse than a full-margin loss under isolated margin.
            pnl = max(pnl, -margin - fees)
        return DealResult(
            exit_price=exit_price, exit_reason=reason,
            pnl_quote=pnl, bars_held=bars, entry_price=entry_price,
        )

    for idx, candle in enumerate(candles_after, start=1):
        low, high, close, _ = _ohlc(candle)

        # 1) Liquidation (adverse extreme) — checked every bar.
        if low <= liq_price:
            return _book(liq_price, "liquidation", idx, liquidated=True)

        if not pos.trailing_tp_active:
            # 2a) Stop (adverse): did the low cross the trailing stop?
            sold, _, _ = step_update_trailing_stop_loss(pos, low)
            if sold:
                return _book(pos.trailing_stop_loss_price, "trailing_stop_loss", idx)

            # 2b) Target (favorable): does the high activate TTP?
            step_update_trailing_take_profit(pos, high)
            if pos.trailing_tp_active:
                # Same-bar trigger check against the low (adverse).
                sold, _, _ = step_update_trailing_take_profit(pos, low)
                if sold:
                    return _book(pos.highest_price_since_tp - risk, "trailing_take_profit", idx)
            else:
                # 2c) Not at target — trail the stop up using the favorable high.
                step_update_trailing_stop_loss(pos, high)
        else:
            # 3) TTP already active: update peak (high), then check trigger (low).
            step_update_trailing_take_profit(pos, high)
            sold, _, _ = step_update_trailing_take_profit(pos, low)
            if sold:
                return _book(pos.highest_price_since_tp - risk, "trailing_take_profit", idx)

    # Open at end of data — mark to the last close.
    last_close = _ohlc(candles_after[-1])[2] if candles_after else entry_price
    return _book(last_close, "end_of_data", len(candles_after))


def _deal_margin(strategy_config: Dict[str, Any], cash: float) -> float:
    """Resolve per-deal margin from config (mirrors the live budget modes)."""
    mode = strategy_config.get("budget_mode", "fixed_usd_amount")
    if mode == "percentage":
        pct = float(strategy_config.get("budget_percentage", 5.0))
        return cash * pct / 100.0
    return float(strategy_config.get("fixed_usd_amount", 100.0))


async def run_bull_flag_backtest(
    strategy_config: Dict[str, Any],
    candles: List[Dict[str, Any]],
    product_id: str,
    initial_capital: float = 1000.0,
    leverage: int = 5,
    fee_pct: float = 0.0,
    maintenance_margin_pct: float = 0.0,
    lookback: int = 60,
) -> BacktestResult:
    """Replay candles, detecting bull flags and simulating leveraged 2R deals.

    Single position at a time (matches the per-deal simulation). Candles are
    oldest-first dicts with open/high/low/close/volume and a start/time field.
    """
    result = BacktestResult(initial_capital=initial_capital, final_capital=initial_capital)
    if not candles or len(candles) < 20:
        return result

    cash = initial_capital
    min_candles = max(20, strategy_config.get("min_pole_candles", 3)
                      + strategy_config.get("max_pullback_candles", 8) + 2)

    wins = 0
    losses = 0
    gross_profit = 0.0
    gross_loss = 0.0
    total_duration = 0

    i = min_candles
    n = len(candles)
    while i < n:
        window = candles[max(0, i - lookback):i + 1]
        pattern, _reason = detect_bull_flag_pattern(window, strategy_config)
        if not pattern:
            i += 1
            continue

        entry_price = float(pattern.get("entry_price") or _ohlc(candles[i])[2])
        stop_loss = float(pattern["stop_loss"])
        take_profit_target = float(pattern["take_profit_target"])
        if stop_loss >= entry_price:
            i += 1
            continue

        margin = min(cash, _deal_margin(strategy_config, cash))
        if margin <= 0:
            break

        opened_ts = _ohlc(candles[i])[3]
        deal = simulate_perps_deal(
            entry_price, stop_loss, take_profit_target,
            candles_after=candles[i + 1:],
            leverage=leverage, margin=margin, fee_pct=fee_pct,
            maintenance_margin_pct=maintenance_margin_pct,
        )

        cash += deal.pnl_quote
        profit_pct = (deal.pnl_quote / margin * 100.0) if margin > 0 else 0.0
        closed_ts = _ohlc(candles[min(i + deal.bars_held, n - 1)])[3]

        result.trades.append(BacktestTrade(
            product_id=product_id, side="buy", price=entry_price,
            quote_amount=margin, base_amount=(margin * leverage) / entry_price,
            timestamp=opened_ts, trade_type="initial",
        ))
        result.trades.append(BacktestTrade(
            product_id=product_id, side="sell", price=deal.exit_price,
            quote_amount=margin + deal.pnl_quote,
            base_amount=(margin * leverage) / entry_price,
            timestamp=closed_ts, trade_type="sell",
        ))
        result.positions.append(BacktestPosition(
            product_id=product_id, entry_price=entry_price,
            total_quote_spent=margin, base_amount=(margin * leverage) / entry_price,
            opened_at=opened_ts, closed_at=closed_ts, exit_price=deal.exit_price,
            profit_quote=deal.pnl_quote, profit_pct=profit_pct,
        ))

        if deal.pnl_quote >= 0:
            wins += 1
            gross_profit += deal.pnl_quote
        else:
            losses += 1
            gross_loss += abs(deal.pnl_quote)
        total_duration += deal.bars_held

        # Advance past the deal (no overlapping positions).
        i += max(1, deal.bars_held) + 1

    num_positions = len(result.positions)
    result.num_trades = num_positions
    result.num_wins = wins
    result.num_losses = losses
    result.win_rate = (wins / num_positions * 100.0) if num_positions else 0.0
    result.total_profit_quote = cash - initial_capital
    result.final_capital = cash
    result.total_return_pct = ((cash - initial_capital) / initial_capital * 100.0) if initial_capital else 0.0
    result.avg_trade_profit = (result.total_profit_quote / num_positions) if num_positions else 0.0
    result.avg_trade_duration_bars = (total_duration / num_positions) if num_positions else 0.0
    result.profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (
        math.inf if gross_profit > 0 else 0.0
    )
    return result
