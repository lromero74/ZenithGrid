"""
Paper Trading Exchange Client

Simulates order execution for paper trading accounts without hitting real exchanges.
Uses real market data for price feeds but fakes order fills and balance updates.
"""

import asyncio
from app.utils.timeutil import utcnow
import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional

from sqlalchemy import select

from app.exchange_clients.base import ExchangeClient
from app.exchange_clients.order_identity import validate_client_order_id
from app.models import Account
from app.trading_engine.book_depth_guard import (
    calculate_vwap_from_asks,
    calculate_vwap_from_bids,
)

logger = logging.getLogger(__name__)

# P1d: repeated price-fetch failures (delisted pairs) warn at most once per
# pair per window; repeats in between go to DEBUG. 15 minutes.
PRICE_WARN_THROTTLE_SECONDS = 900

# Process-wide per-account locks to serialize paper balance operations.
# The app can run trading work on multiple event loops/threads. asyncio.Lock is
# loop-bound, so it does not protect the shared SQLite account row across loops.
#
# THIS LOCK IS A FALLBACK ONLY, NOT THE REAL GUARD. It is process-local: a
# threading.Lock cannot span two OS processes, and production runs the two
# writers of Account.paper_balances in two processes -- PROCESS_ROLE=web
# (paper deposit/withdraw routes) and PROCESS_ROLE=trader (PaperTradingClient
# order fills). Cross-process serialization comes from the database row lock in
# lock_account_row(); this lock covers the same-process case and the SQLite
# case, where SELECT ... FOR UPDATE does not exist.
_account_balance_locks: Dict[int, threading.Lock] = {}
_account_balance_locks_guard = threading.Lock()

# Dialects that implement real SELECT ... FOR UPDATE row locks. SQLite is
# deliberately absent: it has no row-level locking at all (a single
# database-wide write lock instead), so a row lock is meaningless there and we
# fall back to the process-local lock above.
_ROW_LOCK_DIALECTS = frozenset({"postgresql", "postgres", "mysql", "mariadb"})

# Per-task toggle for VWAP-based fill simulation.
# Each asyncio.Task in multi_bot_monitor gets its own copy via ContextVar,
# so concurrent bots on the same paper account don't race.
simulate_slippage_ctx: ContextVar[bool] = ContextVar('simulate_slippage', default=False)
_bound_balance_session_ctx: ContextVar[Any] = ContextVar('paper_balance_session', default=None)


def _get_account_lock(account_id: int) -> threading.Lock:
    """Return (or create) the process-wide lock for a paper account."""
    with _account_balance_locks_guard:
        if account_id not in _account_balance_locks:
            _account_balance_locks[account_id] = threading.Lock()
        return _account_balance_locks[account_id]


@asynccontextmanager
async def _account_balance_lock(account_id: int):
    """Acquire the process-wide account lock without blocking the event loop."""
    lock = _get_account_lock(account_id)
    while not lock.acquire(blocking=False):
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        lock.release()


def _dialect_supports_row_lock(db) -> bool:
    """True when this session's dialect implements SELECT ... FOR UPDATE.

    Explicit dialect decision, not feature-sniffing: SQLite has no row-level
    locking, so on SQLite the caller keeps only the process-local
    ``_account_balance_lock`` (correct within one process, which is all a
    single-process dev/test deployment needs).

    Resolves the dialect via ATTRIBUTE access (``db.bind``) rather than the
    ``db.get_bind()`` CALL: on an AsyncMock session ``get_bind()`` builds a
    coroutine that nobody awaits, emitting ``RuntimeWarning: coroutine ... was
    never awaited`` (the repo has a ZERO-WARNINGS rule). The ``isinstance(str)``
    guard also means a mocked/odd bind degrades to "no row lock" instead of
    trusting a Mock's attribute to be a dialect name.
    """
    bind = getattr(db, "bind", None)
    if bind is None:
        bind = getattr(getattr(db, "sync_session", None), "bind", None)
    name = getattr(getattr(bind, "dialect", None), "name", None)
    if not isinstance(name, str):
        return False
    return name in _ROW_LOCK_DIALECTS


async def lock_account_row(db, account_id: int):
    """SELECT an Account row for update, or plain SELECT on SQLite.

    This is the ONLY thing that serializes paper-balance writers across OS
    processes: production splits them (PROCESS_ROLE=web serves the paper
    deposit/withdraw routes, PROCESS_ROLE=trader fills paper orders), and a
    threading.Lock cannot span processes.

    ``populate_existing`` is REQUIRED, not decorative. Callers have usually
    already SELECTed this Account (the router resolves the id that keys the
    lock), so the row sits in the session's identity map with a stale
    ``paper_balances``. Without populate_existing, SQLAlchemy returns that same
    stale instance without refreshing its columns -- silently reintroducing the
    lost update the row lock exists to prevent.

    Lock lifetime: the lock is held by the surrounding transaction, i.e. until
    the caller commits or rolls back the session it passes in. Callers MUST
    therefore take this lock inside the same transaction that later writes the
    mutated balances -- a lock released before the write protects nothing. When
    the caller passes a task-bound trading session, the lock is held on THAT
    session and lives until that session's own transaction commits.
    """
    stmt = select(Account).where(Account.id == account_id)
    if _dialect_supports_row_lock(db):
        stmt = stmt.with_for_update()
    # Order matters: apply populate_existing after with_for_update so the
    # identity-map refresh is not dropped from the statement.
    stmt = stmt.execution_options(populate_existing=True)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


def _note_price_outcome(product_id: str, *, price: Optional[float] = None, error: Optional[Exception] = None) -> None:
    """Feed the shared dead-product tracker (P1d round 3) from the high-rate
    price path. A returned price is proof of life (clears); a 404-class
    failure strikes once per observation window; anything else is neutral.
    Lazily imported (same pattern as the public_market_data import in
    get_price) so exchange_clients never depends on market_stream at module
    load. Silent by design — the round-1 throttle owns all logging here."""
    try:
        from app.market_stream import repair_coordination
        tracker = repair_coordination.dead_product_tracker
    except Exception:
        return
    if error is None:
        if price:
            tracker.note_success(product_id)
    else:
        tracker.note_observation(product_id, error, now_timestamp=time.time())


class PaperTradingClient(ExchangeClient):
    """
    Simulated exchange client for paper trading.

    Inherits from ExchangeClient base class and overrides order methods
    to simulate execution without hitting real exchanges.
    """

    @property
    def supports_stable_order_identity(self) -> bool:
        return True

    def __init__(
        self,
        account: Account,
        db=None,
        real_client: Optional[ExchangeClient] = None,
        session_maker=None,
    ):
        """
        Initialize paper trading client.

        Args:
            account: Paper trading account
            db: Deprecated for implicit use. Order execution can bind the
                current trading session via use_db_session() so paper balance
                updates are committed atomically with the position/trade.
            real_client: Optional real exchange client for price data (uses Coinbase if not provided)
            session_maker: Async session maker for DB operations. When injected
                (e.g., secondary loop's session_maker), DB calls use the correct
                connection pool and avoid "Queue is bound to a different event loop".
        """
        if not account.is_paper_trading:
            raise ValueError("PaperTradingClient requires a paper trading account")

        self.account = account
        self.account_id = account.id
        self.real_client = real_client  # For fetching real prices
        self._session_maker = session_maker  # None → falls back to global async_session_maker
        self._order_cache: Dict[str, Dict[str, Any]] = {}
        # Per-pair warning throttle for repeated price-fetch failures
        # (P1d: delisted pairs must not log a WARNING on every tick).
        # Instance-level, so state never crosses accounts (each client
        # serves exactly one account): product_id -> [last warned
        # monotonic seconds, suppressed-since count].
        self._warn_state: Dict[str, list] = {}

        # Load virtual balances
        if account.paper_balances:
            self.balances = json.loads(account.paper_balances)
        else:
            # Default balances
            self.balances = {
                "BTC": 1.0,
                "ETH": 10.0,
                "USD": 100000.0,
                "USDC": 0.0,
                "USDT": 0.0
            }
            account.paper_balances = json.dumps(self.balances)

        logger.info(f"Initialized paper trading client for account {account.id}")

    @contextmanager
    def use_db_session(self, db) -> Iterator[None]:
        """Bind paper balance writes to the current trading task."""
        token = _bound_balance_session_ctx.set(db)
        try:
            yield
        finally:
            _bound_balance_session_ctx.reset(token)

    async def _reload_balances(self):
        """Re-read paper_balances from the database for the current account.

        Must be called inside the per-account lock so we never operate on a
        stale in-memory snapshot.

        The read is taken under a real database row lock (see
        ``lock_account_row``), because in production the other writer of this
        column lives in a DIFFERENT OS process (web deposit/withdraw routes vs.
        trader order fills) where the process-local lock cannot reach.

        Uses the task-bound trading session during order execution; otherwise
        uses a fresh session to avoid cross-context session reuse. Either way
        the row lock lives in that session's transaction: for the bound session
        it is held until the trading transaction commits (so the balance, the
        position and the trade commit as one unit under the lock); for the
        fresh session it is held until that session's work completes.
        """
        bound_db = _bound_balance_session_ctx.get()
        if bound_db is not None:
            # Row lock taken on the BOUND session and deliberately not released
            # here: it must survive until that session's transaction commits,
            # which is what makes the fill atomic against the web process.
            fresh = await lock_account_row(bound_db, self.account_id)
            if fresh and fresh.paper_balances:
                self.balances = json.loads(fresh.paper_balances)
            return

        from app.database import async_session_maker as _default_sm
        sm = self._session_maker or _default_sm
        async with sm() as db:
            fresh = await lock_account_row(db, self.account_id)
            if fresh and fresh.paper_balances:
                self.balances = json.loads(fresh.paper_balances)

    async def _save_balances(self):
        """Save current balances to database with retry for SQLite lock contention.

        Uses the task-bound trading session during order execution so balance,
        position, and trade changes share one SQLite writer. Standalone calls
        use a fresh session with exponential backoff + jitter.
        """
        bound_db = _bound_balance_session_ctx.get()
        if bound_db is not None:
            result = await bound_db.execute(
                select(Account).where(Account.id == self.account_id)
            )
            account = result.scalar_one_or_none()
            if account:
                account.paper_balances = json.dumps(self.balances)
                await bound_db.flush()
            return

        import random
        from app.database import async_session_maker as _default_sm
        sm = self._session_maker or _default_sm
        max_attempts = 10
        for attempt in range(max_attempts):
            try:
                async with sm() as db:
                    account = await lock_account_row(db, self.account_id)
                    if account:
                        account.paper_balances = json.dumps(self.balances)
                        await db.commit()
                return
            except Exception as e:
                err_str = str(e).lower()
                if ("database is locked" in err_str or "not persistent" in err_str) and attempt < max_attempts - 1:
                    delay = min(3.0, 0.25 * (2 ** attempt)) + random.uniform(0, 0.25)
                    logger.warning(
                        f"Paper balance save failed (attempt {attempt + 1}/{max_attempts},"
                        f" retry in {delay:.2f}s): {e}"
                    )
                    await asyncio.sleep(delay)
                else:
                    raise

    async def _calculate_vwap_fill_price(
        self,
        product_id: str,
        side: str,
        mid_price: float,
        size: Optional[float] = None,
        funds: Optional[float] = None,
    ) -> float:
        """Walk the order book to compute a VWAP fill price.

        Returns mid_price as fallback if the book is empty or fetch fails.
        """
        try:
            book = await self.real_client.get_product_book(product_id)
            pricebook = book.get("pricebook", {})

            if side == "buy":
                asks = pricebook.get("asks", [])
                if not asks:
                    return mid_price
                if funds:
                    vwap, _, filled = calculate_vwap_from_asks(asks, funds)
                elif size:
                    # Estimate funds needed then walk asks
                    estimated_funds = size * mid_price * 1.1  # 10% headroom
                    vwap, _, filled = calculate_vwap_from_asks(asks, estimated_funds)
                    if not filled or vwap <= 0:
                        return mid_price
                    # For size-based buys, we need a VWAP for a specific base amount.
                    # Walk asks by base amount using bids logic on reversed perspective:
                    # treat ask levels as "available base" and compute cost.
                    remaining = size
                    total_quote = 0.0
                    total_base = 0.0
                    for level in asks:
                        price = float(level["price"])
                        level_size = float(level["size"])
                        if price <= 0 or level_size <= 0:
                            continue
                        fill = min(remaining, level_size)
                        total_quote += fill * price
                        total_base += fill
                        remaining -= fill
                        if remaining <= 1e-12:
                            break
                    if total_base > 0:
                        vwap = total_quote / total_base
                    else:
                        return mid_price
                else:
                    return mid_price
            else:  # sell
                bids = pricebook.get("bids", [])
                if not bids or not size:
                    return mid_price
                vwap, _, filled = calculate_vwap_from_bids(bids, size)

            if vwap <= 0:
                return mid_price
            return vwap

        except Exception as e:
            logger.warning(f"Slippage simulation book fetch failed for {product_id}: {e}")
            return mid_price

    def _warn_throttled(self, product_id: str, message: str) -> None:
        """Log a repeated-failure WARNING at most once per pair per window.

        Suppressed repeats go to DEBUG with no counter spam; when the
        window lapses the next WARNING carries how many were suppressed.
        """
        now = time.monotonic()
        entry = self._warn_state.get(product_id)
        if entry is None or now - entry[0] >= PRICE_WARN_THROTTLE_SECONDS:
            suppressed = entry[1] if entry else 0
            suffix = f" ({suppressed} further failures suppressed)" if suppressed else ""
            logger.warning("%s%s", message, suffix)
            self._warn_state[product_id] = [now, 0]
        else:
            entry[1] += 1
            logger.debug("%s (warning suppressed: rate-limited)", message)

    async def get_price(self, product_id: str) -> Optional[float]:
        """
        Get current market price from real exchange.

        Paper trading uses real price data for realistic simulation.
        Falls back to the public (no-auth) Coinbase API when no real_client.
        """
        if self.real_client:
            try:
                price = await self.real_client.get_current_price(product_id)
            except Exception as error:
                _note_price_outcome(product_id, error=error)
                raise
            _note_price_outcome(product_id, price=price)
            return price

        try:
            from app.coinbase_api import public_market_data
            price = await public_market_data.get_current_price(product_id)
        except Exception as e:
            self._warn_throttled(product_id, f"Public API price fetch failed for {product_id}: {e}")
            _note_price_outcome(product_id, error=e)
            return None
        self._warn_state.pop(product_id, None)
        _note_price_outcome(product_id, price=price)
        return price

    async def get_all_balances(self) -> Dict[str, float]:
        """Get all virtual balances (re-reads from DB for consistency)."""
        async with _account_balance_lock(self.account.id):
            await self._reload_balances()
        return self.balances.copy()

    async def place_order(
        self,
        product_id: str,
        side: str,
        order_type: str,
        size: Optional[float] = None,
        price: Optional[float] = None,
        funds: Optional[float] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Simulate order placement and immediate fill.

        Paper trading orders are filled instantly at current market price.

        Args:
            product_id: Trading pair (e.g., "ETH-BTC")
            side: "buy" or "sell"
            order_type: "market" or "limit" (both treated as market for paper trading)
            size: Amount of base currency
            price: Limit price (ignored for paper trading)
            funds: Amount of quote currency to spend (for market buys)

        Returns:
            Fake order response with simulated fill
        """
        base_currency, quote_currency = product_id.split("-")

        # Get current market price OUTSIDE the lock (slow network call)
        current_price = await self.get_price(product_id)
        if not current_price:
            raise Exception(f"Could not get price for {product_id}")

        # Determine fill price: VWAP from order book if slippage simulation
        # is enabled, otherwise use mid-price (current_price).
        fill_price = current_price
        if simulate_slippage_ctx.get(False) and self.real_client:
            fill_price = await self._calculate_vwap_fill_price(
                product_id, side, current_price, size=size, funds=funds,
            )

        # Serialize all balance mutations for this account.
        # Inside the lock: re-read fresh balances → check → modify → save.
        async with _account_balance_lock(self.account.id):
            await self._reload_balances()

            # Calculate order size
            if side == "buy":
                if funds:
                    # Market buy with funds
                    actual_size = funds / fill_price
                    actual_funds = funds
                elif size:
                    # Buy specific size
                    actual_size = size
                    actual_funds = size * fill_price
                else:
                    raise ValueError("Must specify either size or funds for buy order")

                # Check sufficient quote currency
                available_quote = self.balances.get(quote_currency, 0.0)
                if available_quote < actual_funds:
                    raise Exception(
                        f"Insufficient {quote_currency} balance. "
                        f"Available: {available_quote}, Required: {actual_funds}"
                    )

                # Execute simulated buy
                self.balances[quote_currency] -= actual_funds
                self.balances[base_currency] = self.balances.get(base_currency, 0.0) + actual_size

            else:  # sell
                if not size:
                    raise ValueError("Must specify size for sell order")

                actual_size = size
                actual_funds = size * fill_price

                # Check sufficient base currency
                available_base = self.balances.get(base_currency, 0.0)
                if available_base < actual_size:
                    raise Exception(
                        f"Insufficient {base_currency} balance. "
                        f"Available: {available_base}, Required: {actual_size}"
                    )

                # Execute simulated sell
                self.balances[base_currency] -= actual_size
                self.balances[quote_currency] = self.balances.get(quote_currency, 0.0) + actual_funds

            # Save updated balances
            await self._save_balances()

        # Generate fake order ID
        order_id = f"paper-{uuid.uuid4()}"

        # Log the simulated trade
        if fill_price != current_price:
            slip_pct = ((fill_price - current_price) / current_price) * 100
            logger.info(
                f"Paper slippage: mid={current_price:.8f}, VWAP={fill_price:.8f}, "
                f"slip={slip_pct:+.4f}% | {side.upper()} {actual_size:.8f} {base_currency}"
            )
        logger.info(
            f"Paper trade executed: {side.upper()} {actual_size:.8f} {base_currency} "
            f"at {fill_price:.8f} {quote_currency} (order_id: {order_id})"
        )

        # Build order response (matches Coinbase format)
        order_data = {
            "order_id": order_id,
            "success": True,
            "product_id": product_id,
            "side": side,
            "type": "market",  # Paper trading always treats as market
            "size": str(actual_size),
            "price": str(fill_price),
            "funds": str(actual_funds),
            "status": "filled",
            "filled_size": str(actual_size),
            "filled_value": str(actual_funds),
            "average_filled_price": str(fill_price),
            "total_fees": "0",
            "created_time": utcnow().isoformat(),
            "done_time": utcnow().isoformat(),
            "done_reason": "filled",
            "paper_trading": True,
        }

        # Cache for get_order() lookups (keep last 100 orders)
        self._order_cache[order_id] = order_data
        if len(self._order_cache) > 100:
            oldest = next(iter(self._order_cache))
            del self._order_cache[oldest]

        return order_data

    async def cancel_order(self, order_id: str) -> Dict[str, Any]:
        """
        Simulate order cancellation.

        Paper trading orders are filled instantly, so cancellation
        always returns failure (order already filled).
        """
        logger.info(f"Paper trading: Cancel requested for {order_id} (already filled)")
        return {
            "success": False,
            "error": "Paper trading orders fill instantly and cannot be cancelled",
        }

    async def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        """
        Get order details with fill data for paper orders.

        Returns cached fill data from when the order was placed.
        If the order was placed in a previous session (cache lost
        on restart), returns a minimal response — the order
        reconciliation monitor will flag it for manual review.
        """
        if not order_id.startswith("paper-"):
            return None

        # Return cached order data with full fill info
        cached = self._order_cache.get(order_id)
        if cached:
            return cached

        # Order was placed in a previous session (cache lost on restart)
        # Return status=filled but zero fill amounts so the executor
        # records it and the reconciliation monitor can fix it later
        logger.warning(
            f"Paper order {order_id} not in cache (placed before "
            f"restart?) — returning zero fill amounts"
        )
        return {
            "order_id": order_id,
            "status": "filled",
            "filled_size": "0",
            "filled_value": "0",
            "average_filled_price": "0",
            "total_fees": "0",
            "paper_trading": True,
        }

    async def get_products(self, bypass_cache: bool = False) -> List[Dict[str, Any]]:
        """Get available trading pairs from real exchange."""
        if self.real_client:
            return await self.real_client.list_products(bypass_cache=bypass_cache)

        try:
            from app.coinbase_api import public_market_data
            return await public_market_data.list_products(bypass_cache=bypass_cache)
        except Exception as e:
            logger.warning(f"Public API product list fetch failed: {e}")
            return []

    async def get_product_book(self, product_id: str, limit: int = 25) -> Dict[str, Any]:
        """Get product book (Level 2 depth) — delegates to real_client if available."""
        if self.real_client:
            return await self.real_client.get_product_book(product_id, limit=limit)

        return {"pricebook": {"bids": [], "asks": []}}

    async def get_order_book(self, product_id: str, level: int = 2) -> Dict[str, Any]:
        """Get order book — no public endpoint available, return empty."""
        if self.real_client:
            return await self.real_client.get_order_book(product_id, level)

        return {"bids": [], "asks": []}

    async def get_recent_trades(
        self,
        product_id: str,
        limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Get recent trades — no public endpoint available, return empty."""
        if self.real_client:
            return await self.real_client.get_recent_trades(product_id, limit)

        return []

    async def get_btc_usd_price(self) -> float:
        """Get BTC/USD price from real exchange."""
        if self.real_client:
            return await self.real_client.get_btc_usd_price()

        try:
            from app.coinbase_api import public_market_data
            return await public_market_data.get_btc_usd_price()
        except Exception as e:
            logger.warning(f"Public API BTC-USD price fetch failed: {e}")
            return 0.0

    async def get_eth_usd_price(self) -> float:
        """Get ETH/USD price from real exchange."""
        if self.real_client:
            return await self.real_client.get_eth_usd_price()

        try:
            from app.coinbase_api import public_market_data
            return await public_market_data.get_eth_usd_price()
        except Exception as e:
            logger.warning(f"Public API ETH-USD price fetch failed: {e}")
            return 0.0

    def is_paper_trading(self) -> bool:
        """Returns True to indicate this is a paper trading client."""
        return True

    # ========================================
    # MISSING ABSTRACT METHOD IMPLEMENTATIONS
    # ========================================

    async def get_accounts(self, force_fresh: bool = False) -> List[Dict[str, Any]]:
        """Get virtual accounts (returns single paper trading account)."""
        if force_fresh:
            async with _account_balance_lock(self.account.id):
                await self._reload_balances()
        accounts = []
        for currency, balance in self.balances.items():
            if balance > 0:
                accounts.append({
                    "uuid": f"paper-{currency.lower()}",
                    "currency": currency,
                    "available_balance": {
                        "value": str(balance),
                        "currency": currency
                    }
                })
        return accounts

    async def get_account(self, account_id: str = None) -> Dict[str, float]:
        """
        Get account balances.

        Returns:
            Dict mapping currency to balance (e.g., {"BTC": 1.0, "USD": 100000.0})
        """
        return self.balances.copy()

    async def get_btc_balance(self) -> float:
        """Get BTC balance."""
        return self.balances.get("BTC", 0.0)

    async def get_eth_balance(self) -> float:
        """Get ETH balance."""
        return self.balances.get("ETH", 0.0)

    async def get_usd_balance(self) -> float:
        """Get USD balance (USD only, not stablecoins)."""
        return self.balances.get("USD", 0.0)

    async def get_usdc_balance(self) -> float:
        """Get USDC balance."""
        return self.balances.get("USDC", 0.0)

    async def get_usdt_balance(self) -> float:
        """Get USDT balance."""
        return self.balances.get("USDT", 0.0)

    async def get_balance(self, currency: str) -> Dict[str, Any]:
        """Get balance for specific currency (reloads from DB for freshness)."""
        async with _account_balance_lock(self.account.id):
            await self._reload_balances()
        balance = self.balances.get(currency.upper(), 0.0)
        return {
            "currency": currency.upper(),
            "available": str(balance),
            "hold": "0.00"
        }

    async def adjust_balance(self, currency: str, amount: float):
        """Add or subtract from a paper trading balance (for position reconciliation)."""
        async with _account_balance_lock(self.account.id):
            await self._reload_balances()
            currency = currency.upper()
            self.balances[currency] = self.balances.get(currency, 0.0) + amount
            await self._save_balances()

    async def invalidate_balance_cache(self):
        """No-op for paper trading (balances always up-to-date in memory)."""
        pass

    # Currencies that are already denominated in the quote (no conversion needed)
    _FIAT_AND_STABLES = {"USD", "USDC", "USDT"}
    # Minimum balance to bother pricing (skip dust from partial fills)
    _DUST_THRESHOLD = 1e-4

    @staticmethod
    def _is_known_unresolvable(currency: str) -> bool:
        """Return True if the daily pair-sync has flagged this coin as having no tradeable pair."""
        try:
            # local import: breaks cycle with app.services.monitors.delisted_pair_monitor — do NOT lift to top-level
            from app.services.monitors.delisted_pair_monitor import _unresolvable_paper_coins
            return currency in _unresolvable_paper_coins
        except ImportError:
            return False

    def _priceable_balances(self, exclude: set) -> Dict[str, float]:
        """Balances above dust, excluding fiat/stables and any caller-given currencies.

        Also drops coins already flagged unresolvable (no tradeable pair) —
        no point including them in a bulk price request.
        """
        return {
            currency: balance
            for currency, balance in self.balances.items()
            if currency not in exclude
            and currency not in self._FIAT_AND_STABLES
            and balance >= self._DUST_THRESHOLD
            and not self._is_known_unresolvable(currency)
        }

    async def _bulk_price_total(
        self,
        priceable: Dict[str, float],
        primary_quote: str,
        fallback_quote: str,
        fallback_rate: float,
        fallback_multiply: bool,
    ) -> float:
        """Value ``priceable`` balances against ``primary_quote``, two-hop
        falling back through ``fallback_quote`` for anything the primary bulk
        fetch doesn't cover.

        Exactly two bulk price fetches total, regardless of how many
        currencies are being priced — never one network call per currency.
        Coins missing from BOTH bulk fetches (e.g. genuinely delisted dust)
        are valued at 0 rather than falling back to a serial per-coin fetch,
        which is what made this scale badly in the first place.
        """
        if not priceable:
            return 0.0

        from app.coinbase_api.public_market_data import bulk_prices_for_products

        total = 0.0
        primary_map = await bulk_prices_for_products(
            [f"{currency}-{primary_quote}" for currency in priceable]
        )

        missing = [
            currency for currency in priceable
            if f"{currency}-{primary_quote}" not in primary_map
        ]
        fallback_map: Dict[str, float] = {}
        if missing and fallback_rate and fallback_rate > 0:
            fallback_map = await bulk_prices_for_products(
                [f"{currency}-{fallback_quote}" for currency in missing]
            )

        for currency, balance in priceable.items():
            primary_price = primary_map.get(f"{currency}-{primary_quote}")
            if primary_price:
                total += balance * primary_price
                continue
            fallback_price = fallback_map.get(f"{currency}-{fallback_quote}")
            if fallback_price and fallback_rate and fallback_rate > 0:
                total += (
                    balance * fallback_price * fallback_rate
                    if fallback_multiply
                    else balance * fallback_price / fallback_rate
                )

        return total

    async def calculate_aggregate_btc_value(self, bypass_cache: bool = False) -> float:
        """
        Calculate total portfolio value in BTC.

        Prices all non-BTC balances in TWO batched fetches (BTC pairs, then a
        USD-pair fallback for anything the first fetch missed) instead of one
        network call per currency — cached for AGGREGATE_VALUE_CACHE_TTL like
        the real-Coinbase equivalent (account_balance_api.
        calculate_aggregate_btc_value).
        """
        from app.cache import api_cache
        from app.constants import AGGREGATE_VALUE_CACHE_TTL

        cache_key = f"aggregate_btc_{self.account_id}"
        if not bypass_cache:
            cached = await api_cache.get(cache_key)
            if cached is not None:
                return cached

        total_btc = self.balances.get("BTC", 0.0)

        btc_usd = 0.0
        try:
            btc_usd = await self.get_btc_usd_price()
        except Exception as e:
            logger.warning(f"Failed to get BTC-USD price for aggregate calculation: {e}")

        usd_balance = (
            await self.get_usd_balance()
            + await self.get_usdc_balance()
            + await self.get_usdt_balance()
        )
        if usd_balance > 0 and btc_usd and btc_usd > 0:
            total_btc += usd_balance / btc_usd

        priceable = self._priceable_balances(exclude={"BTC"})
        total_btc += await self._bulk_price_total(
            priceable, primary_quote="BTC", fallback_quote="USD",
            fallback_rate=btc_usd, fallback_multiply=False,
        )

        await api_cache.set(cache_key, total_btc, ttl_seconds=AGGREGATE_VALUE_CACHE_TTL)
        return total_btc

    async def calculate_aggregate_usd_value(self) -> float:
        """
        Calculate total portfolio value in USD.

        Prices all non-fiat balances in TWO batched fetches (USD pairs, then
        a BTC-pair fallback for anything the first fetch missed) instead of
        one network call per currency — cached for AGGREGATE_VALUE_CACHE_TTL
        like the real-Coinbase equivalent (account_balance_api.
        calculate_aggregate_usd_value). Regression: on a paper account with
        267 distinct balances accrued over its trade history, the old serial
        loop took ~80 seconds for one call to this method alone.
        """
        from app.cache import api_cache
        from app.constants import AGGREGATE_VALUE_CACHE_TTL

        cache_key = f"aggregate_usd_{self.account_id}"
        cached = await api_cache.get(cache_key)
        if cached is not None:
            return cached

        total_usd = (
            await self.get_usd_balance()
            + await self.get_usdc_balance()
            + await self.get_usdt_balance()
        )

        btc_usd = 0.0
        try:
            btc_usd = await self.get_btc_usd_price()
        except Exception as e:
            logger.warning(f"Failed to get BTC-USD price for aggregate calculation: {e}")

        priceable = self._priceable_balances(exclude=set())
        total_usd += await self._bulk_price_total(
            priceable, primary_quote="USD", fallback_quote="BTC",
            fallback_rate=btc_usd, fallback_multiply=True,
        )

        await api_cache.set(cache_key, total_usd, ttl_seconds=AGGREGATE_VALUE_CACHE_TTL)
        return total_usd

    async def calculate_market_budget(
        self, quote_currency: str, bypass_cache: bool = False
    ) -> float:
        """Calculate value for a specific quote currency (budget allocation).

        Returns the balance for that currency plus the current value of
        open positions in that currency's pairs (queried from the DB).
        Uses a fresh session to avoid greenlet_spawn errors.
        """
        total = self.balances.get(quote_currency, 0.0)

        # Add value of open positions in this quote currency's pairs
        from app.database import async_session_maker as _default_sm
        from app.models import Position
        sm = self._session_maker or _default_sm
        async with sm() as db:
            result = await db.execute(
                select(Position).where(
                    Position.account_id == self.account_id,
                    Position.status == "open",
                    Position.product_id.like(f"%-{quote_currency}"),
                )
            )
            positions = result.scalars().all()

        priced_positions = [pos for pos in positions if pos.total_base_acquired]
        if priced_positions:
            # Batch the price lookup instead of one get_current_price() call
            # per position — with many open positions (demo/paper accounts
            # accumulate these fast) the serial version turned a bots-page
            # load into 10+ seconds. Mirrors the real-Coinbase path's
            # calculate_market_budget in app.coinbase_api.account_balance_api.
            from app.coinbase_api.public_market_data import bulk_prices_for_products

            unique_products = list({pos.product_id for pos in priced_positions if pos.product_id})
            price_map = await bulk_prices_for_products(unique_products)

            missing = [pid for pid in unique_products if pid not in price_map]
            for product_id in missing:
                try:
                    price = await self.get_current_price(product_id)
                    if price:
                        price_map[product_id] = price
                except Exception:
                    logger.debug("Paper budget price fetch failed for %s", product_id, exc_info=True)

            for pos in priced_positions:
                amount = pos.total_base_acquired
                price = price_map.get(pos.product_id)
                if price:
                    total += amount * price
                elif pos.average_buy_price:
                    total += amount * pos.average_buy_price

        return total

    async def list_products(self, bypass_cache: bool = False) -> List[Dict[str, Any]]:
        """List available trading pairs from real exchange."""
        return await self.get_products(bypass_cache=bypass_cache)

    async def get_product(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get product details from real exchange."""
        if self.real_client:
            return await self.real_client.get_product(product_id)

        try:
            from app.coinbase_api import public_market_data
            return await public_market_data.get_product(product_id)
        except Exception as e:
            logger.warning(f"Public API product fetch failed for {product_id}: {e}")
            return {}

    async def get_ticker(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get ticker data from real exchange."""
        if self.real_client:
            return await self.real_client.get_ticker(product_id)

        try:
            from app.coinbase_api import public_market_data
            return await public_market_data.get_ticker(product_id)
        except Exception as e:
            logger.warning(f"Public API ticker fetch failed for {product_id}: {e}")
            return {}

    async def get_current_price(self, product_id: str = "ETH-BTC") -> float:
        """Get current price from real exchange."""
        return await self.get_price(product_id)

    async def get_product_stats(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get 24hr stats from real exchange."""
        if self.real_client:
            return await self.real_client.get_product_stats(product_id)

        try:
            from app.coinbase_api import public_market_data
            return await public_market_data.get_product_stats(product_id)
        except Exception as e:
            logger.warning(f"Public API stats fetch failed for {product_id}: {e}")
            return {}

    async def get_candles(
        self,
        product_id: str,
        start: int,
        end: int,
        granularity: str,
    ) -> List[Dict[str, Any]]:
        """Get candle data from real exchange."""
        if self.real_client:
            return await self.real_client.get_candles(product_id, start, end, granularity)

        try:
            from app.coinbase_api import public_market_data
            candles = await public_market_data.get_candles(product_id, start, end, granularity)
            # Coinbase returns newest-first; reverse to chronological (oldest-first)
            # to match CoinbaseAdapter.get_candles() behavior
            candles.reverse()
            return candles
        except Exception as e:
            logger.warning(f"Public API candles fetch failed for {product_id}: {e}")
            # Feed the shared dead-product tracker before swallowing: without this a
            # delisted pair's candle failures never reach the repair/warmup parking.
            _note_price_outcome(product_id, error=e)
            if isinstance(e, public_market_data.PublicProductNotFoundError):
                # A delisted product must NOT look like an empty window: the repair loop
                # reads [] as "quiet but alive" and clears the product's dead-pair strikes
                # every cycle, so it would never be parked. Real-account clients already
                # raise here; only unknown failures keep the empty-list fallback.
                raise
            return []

    async def create_market_order(
        self,
        product_id: str,
        side: str,
        size: Optional[str] = None,
        funds: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create market order (wrapper around place_order).

        Returns response in the standard envelope format expected
        by buy_executor and sell_executor:
        {"success": True, "success_response": {"order_id": ...}, ...}
        """
        size_float = float(size) if size else None
        funds_float = float(funds) if funds else None

        if client_order_id is None:
            raw = await self.place_order(
                product_id=product_id,
                side=side.lower(),
                order_type="market",
                size=size_float,
                funds=funds_float,
            )
        else:
            stable_id = validate_client_order_id(client_order_id)
            stable_order_id = f"paper-{stable_id}"
            raw = await self.place_order(
                product_id=product_id,
                side=side.lower(),
                order_type="market",
                size=size_float,
                funds=funds_float,
            )
            self._order_cache.pop(raw["order_id"], None)
            raw = {**raw, "order_id": stable_order_id, "client_order_id": stable_id}
            self._order_cache[stable_order_id] = raw

        # Wrap in standard envelope for trading engine compatibility
        return {
            "success": True,
            "success_response": {"order_id": raw["order_id"]},
            "order_id": raw["order_id"],
            "filled_size": raw.get("filled_size", "0"),
            "filled_value": raw.get("filled_value", "0"),
            "average_filled_price": raw.get("price", "0"),
            "paper_trading": True,
        }

    async def create_limit_order(
        self,
        product_id: str,
        side: str,
        limit_price: float,
        size: Optional[str] = None,
        funds: Optional[str] = None,
        post_only: bool = False,  # accepted for interface parity; maker-only only meaningful on Coinbase
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Create limit order (paper trading treats as market order).

        Note: Paper trading executes immediately at current price,
        not at the limit price.
        """
        logger.info(f"Paper trading: Limit order requested at {limit_price}, executing as market")
        return await self.create_market_order(
            product_id, side, size, funds, client_order_id=client_order_id,
        )

    async def list_orders(
        self,
        product_id: Optional[str] = None,
        order_status: Optional[List[str]] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """List orders (paper trading orders are all immediately filled)."""
        # Paper trading orders fill instantly, so no open orders exist
        return []

    async def buy_eth_with_btc(self, btc_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Buy ETH with BTC."""
        return await self.create_market_order(
            product_id=product_id,
            side="buy",
            funds=str(btc_amount)
        )

    async def sell_eth_for_btc(self, eth_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Sell ETH for BTC."""
        return await self.create_market_order(
            product_id=product_id,
            side="sell",
            size=str(eth_amount)
        )

    async def buy_with_usd(self, usd_amount: float, product_id: str) -> Dict[str, Any]:
        """Buy crypto with USD."""
        return await self.create_market_order(
            product_id=product_id,
            side="buy",
            funds=str(usd_amount)
        )

    async def sell_for_usd(self, base_amount: float, product_id: str) -> Dict[str, Any]:
        """Sell crypto for USD."""
        return await self.create_market_order(
            product_id=product_id,
            side="sell",
            size=str(base_amount)
        )

    async def convert_currency(
        self, from_currency: str, to_currency: str, amount: float
    ) -> Dict[str, Any]:
        """Simulate USD↔USDC 1:1 conversion for paper trading."""
        async with _account_balance_lock(self.account.id):
            await self._reload_balances()

            available = self.balances.get(from_currency, 0.0)
            if available < amount:
                return {
                    "error_response": {
                        "message": (
                            f"Insufficient {from_currency} balance. "
                            f"Available: {available}, Required: {amount}"
                        )
                    }
                }

            self.balances[from_currency] = available - amount
            self.balances[to_currency] = self.balances.get(to_currency, 0.0) + amount
            await self._save_balances()

        order_id = f"paper-convert-{uuid.uuid4()}"
        logger.info(
            f"Paper convert: {amount} {from_currency} → {to_currency} "
            f"(order_id: {order_id})"
        )
        return {
            "success": True,
            "success_response": {"order_id": order_id},
            "order_id": order_id,
            "paper_trading": True,
        }

    def get_exchange_type(self) -> str:
        """Return exchange type."""
        return "cex"  # Paper trading simulates CEX behavior

    async def test_connection(self) -> bool:
        """Test connection (always succeeds for paper trading)."""
        return True
