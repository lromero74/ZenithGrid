"""
Backtesting Router

Endpoints for running backtests and retrieving results.
"""

import logging
from typing import Any, Dict, List, Optional

import math

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import User
from app.auth.dependencies import require_permission, Perm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/backtesting", tags=["backtesting"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class BacktestRequest(BaseModel):
    """Request to run a backtest."""
    strategy_type: str
    strategy_config: Dict[str, Any]
    product_id: str
    start_ts: int  # Unix timestamp (seconds)
    end_ts: int  # Unix timestamp (seconds)
    granularity: str = "FIVE_MINUTE"  # Candle interval
    initial_capital: float = Field(1000.0, gt=0)  # gt 0 — 0 would divide-by-zero in the engine
    fee_pct: float = Field(0.0, ge=0, le=100)
    account_id: Optional[int] = None  # For account-scoped data fetching


class BacktestResponse(BaseModel):
    """Backtest result response."""
    status: str
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Shared data prep
# ---------------------------------------------------------------------------

async def _prepare_backtest_inputs(
    db: AsyncSession,
    current_user: User,
    strategy_type: str,
    account_id: Optional[int],
    product_id: str,
    start_ts: int,
    end_ts: int,
    granularity: str,
    validate_strategy: bool = True,
) -> tuple:
    """Validate the strategy, resolve the account, and fetch+sort historical candles.

    Shared by /run and /optimize so the validation + account-scoped data fetch has a
    single source of truth. Returns (account_id, candles); raises HTTPException on any
    validation or fetch failure. ``validate_strategy=False`` skips the registry check
    for non-registered strategies (e.g. the monitor-driven bull_flag scanner).
    """
    from app.services.exchange_service import get_exchange_client_for_account

    if validate_strategy:
        from app.strategies import StrategyRegistry
        try:
            StrategyRegistry.get_definition(strategy_type)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Unknown strategy: {strategy_type}")

    # Determine which account to use for fetching candles (account-scoped).
    if account_id is None:
        from app.models import Account
        result = await db.execute(
            select(Account).where(
                Account.user_id == current_user.id,
                Account.is_active.is_(True),
                Account.type == "cex",
            ).order_by(Account.is_default.desc(), Account.created_at).limit(1)
        )
        account = result.scalars().first()
        if not account:
            raise HTTPException(status_code=400, detail="No active CEX account to fetch historical data")
        account_id = account.id
    else:
        # A caller-supplied account_id must belong to the caller — otherwise
        # get_exchange_client_for_account would build a client from another
        # user's decrypted API credentials. 404 (not 403) so account IDs can't
        # be probed for existence.
        from app.models import Account
        owned = await db.execute(
            select(Account.id).where(
                Account.id == account_id,
                Account.user_id == current_user.id,
            )
        )
        if owned.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Account not found")

    exchange = await get_exchange_client_for_account(db, account_id)
    if not exchange:
        raise HTTPException(status_code=400, detail="Could not create exchange client for account")

    try:
        candles = await exchange.get_candles(product_id, start_ts, end_ts, granularity)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch candles: {e}")

    if not candles or len(candles) < 20:
        raise HTTPException(
            status_code=400,
            detail=f"Insufficient candle data: got {len(candles) if candles else 0} candles (minimum 20 required)",
        )

    # Sort candles oldest-first (exchanges often return newest-first)
    candles.sort(key=lambda c: int(float(c.get("start", c.get("time", 0)))))
    return account_id, candles


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/run", response_model=BacktestResponse)
async def run_backtest(
    request: BacktestRequest,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> BacktestResponse:
    """Run a backtest synchronously.

    Fetches historical candles from the exchange, replays them through
    the specified strategy, and returns the performance report.
    """
    from app.backtesting import run_backtest as _run_backtest

    account_id, candles = await _prepare_backtest_inputs(
        db, current_user, request.strategy_type, request.account_id,
        request.product_id, request.start_ts, request.end_ts, request.granularity,
    )

    # Run the backtest
    try:
        result = await _run_backtest(
            strategy_type=request.strategy_type,
            strategy_config=request.strategy_config,
            candles=candles,
            product_id=request.product_id,
            initial_capital=request.initial_capital,
            fee_pct=request.fee_pct,
            user_id=current_user.id,
            account_id=account_id,
        )
    except Exception as e:
        logger.error(f"Backtest failed: {e}", exc_info=True)
        return BacktestResponse(status="error", error=str(e))

    return BacktestResponse(status="ok", result=result.to_dict())


class BullFlagPerpsBacktestRequest(BaseModel):
    """Request to backtest the bull-flag 2R setup on leveraged perps."""
    strategy_config: Dict[str, Any] = Field(default_factory=dict)
    product_id: str
    start_ts: int
    end_ts: int
    granularity: str = "FIVE_MINUTE"
    initial_capital: float = Field(1000.0, gt=0)
    leverage: int = Field(5, ge=1, le=10)
    fee_pct: float = Field(0.0, ge=0, le=100)
    maintenance_margin_pct: float = Field(0.0, ge=0, le=100)
    account_id: Optional[int] = None


@router.post("/run-bull-flag-perps", response_model=BacktestResponse)
async def run_bull_flag_perps_backtest(
    request: BullFlagPerpsBacktestRequest,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> BacktestResponse:
    """Backtest the bull-flag 2R setup on leveraged perpetual futures.

    Replays candles through the bull-flag detector and simulates leveraged deals
    with the same trailing 2R exit math the live engine uses. ``product_id`` is the
    market whose candles are fetched (e.g. ``BTC-USD`` as a price proxy for
    ``BTC-PERP``); ``leverage`` applies the perps return multiplier.
    """
    from app.backtesting.bull_flag_backtest import run_bull_flag_backtest

    account_id, candles = await _prepare_backtest_inputs(
        db, current_user, "bull_flag", request.account_id,
        request.product_id, request.start_ts, request.end_ts, request.granularity,
        validate_strategy=False,
    )

    try:
        result = await run_bull_flag_backtest(
            strategy_config=request.strategy_config,
            candles=candles,
            product_id=request.product_id,
            initial_capital=request.initial_capital,
            leverage=request.leverage,
            fee_pct=request.fee_pct,
            maintenance_margin_pct=request.maintenance_margin_pct,
        )
    except Exception as e:
        logger.error(f"Bull-flag perps backtest failed: {e}", exc_info=True)
        return BacktestResponse(status="error", error=str(e))

    return BacktestResponse(status="ok", result=result.to_dict())


class OptimizeRequest(BaseModel):
    """Request to run a parameter-sweep optimization over backtests."""
    strategy_type: str
    strategy_config: Dict[str, Any]
    parameter_ranges: Dict[str, List[Any]]
    product_id: str
    start_ts: int  # Unix timestamp (seconds)
    end_ts: int  # Unix timestamp (seconds)
    granularity: str = "FIVE_MINUTE"
    initial_capital: float = Field(1000.0, gt=0)
    fee_pct: float = Field(0.0, ge=0, le=100)
    fitness_metric: str = "total_return_pct"
    top_n: int = Field(5, ge=1, le=50)
    account_id: Optional[int] = None  # For account-scoped data fetching


# A parameter sweep runs one full backtest per combination synchronously; cap the
# Cartesian product so a request can't pin a CPU for minutes (resource-exhaustion).
MAX_OPTIMIZE_COMBINATIONS = 500


@router.post("/optimize", response_model=BacktestResponse)
async def optimize_strategy(
    request: OptimizeRequest,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> BacktestResponse:
    """Run a strategy parameter sweep synchronously.

    Generates every combination from ``parameter_ranges``, backtests each over the
    fetched candles, and returns the configurations ranked by ``fitness_metric``.
    """
    from app.backtesting.optimizer import run_optimization

    # Guard the synchronous Cartesian sweep against resource exhaustion.
    combinations = math.prod(len(v) for v in request.parameter_ranges.values()) \
        if request.parameter_ranges else 1
    if combinations > MAX_OPTIMIZE_COMBINATIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Parameter sweep too large: {combinations} combinations exceeds the "
                f"{MAX_OPTIMIZE_COMBINATIONS} limit. Narrow the parameter ranges."
            ),
        )

    account_id, candles = await _prepare_backtest_inputs(
        db, current_user, request.strategy_type, request.account_id,
        request.product_id, request.start_ts, request.end_ts, request.granularity,
    )

    try:
        report = await run_optimization(
            strategy_type=request.strategy_type,
            strategy_config=request.strategy_config,
            parameter_ranges=request.parameter_ranges,
            candles=candles,
            product_id=request.product_id,
            initial_capital=request.initial_capital,
            fee_pct=request.fee_pct,
            fitness_metric=request.fitness_metric,
            top_n=request.top_n,
            user_id=current_user.id,
            account_id=account_id,
        )
    except Exception as e:
        logger.error(f"Optimization failed: {e}", exc_info=True)
        return BacktestResponse(status="error", error=str(e))

    return BacktestResponse(status="ok", result=report.to_dict())
