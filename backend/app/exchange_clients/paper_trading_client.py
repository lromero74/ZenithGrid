"""
Paper Trading Exchange Client

Simulates order execution for paper trading accounts without hitting real exchanges.
Uses real market data for price feeds but fakes order fills and balance updates.
"""

from app.utils.timeutil import utcnow
import json
import logging
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional

from sqlalchemy import select

# Paper-balance locking lives in paper_balance_locking, which is also where the
# dialect split is decided and explained: balance_write_lock() takes the
# process-local lock ONLY on SQLite, while lock_account_row() (the real
# SELECT ... FOR UPDATE, and the only thing that serialises paper-balance
# writers across OS processes) is used on the WRITE paths only. Reads go
# through read_account_row(), a plain SELECT with no row lock.
#
# There is no re-export shim here: the router and the tests import from
# paper_balance_locking directly, so the web and trader processes still share
# one implementation of "take the lock" without a second copy of the names.
from app.exchange_clients.paper_balance_locking import (
    active_guarded_write,
    balance_lock_target,
    balance_write_lock,
    bound_balance_session,
    default_session_maker,
    guarded_balance_write,
    lock_account_row,
    read_account_row,
    read_balances,
    reload_balances,
)

from app.coinbase_api.public_request_health import CALLER_PAPER, with_caller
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

# Shared across every paper client (several exist per process) so one delisted
# pair warns once per window, not once per client. Keyed by (kind, product_id).
_WARN_STATE: Dict[tuple, list] = {}

# Per-task toggle for VWAP-based fill simulation.
# Each asyncio.Task in multi_bot_monitor gets its own copy via ContextVar,
# so concurrent bots on the same paper account don't race.
simulate_slippage_ctx: ContextVar[bool] = ContextVar('simulate_slippage', default=False)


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
        # Per-pair warning state is process-wide (_WARN_STATE), keyed by
        # (kind, product_id). It holds market-data identifiers and counters only,
        # never account data.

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
        """Bind paper balance work to the current trading task."""
        token = bound_balance_session.set(db)
        try:
            yield
        finally:
            bound_balance_session.reset(token)

    def _lock_target(self):
        """Dialect probe target for ``balance_write_lock``."""
        return balance_lock_target(self._session_maker)

    async def _read_balances(self):
        """READ path: plain SELECT, no lock of any kind."""
        fresh = await read_balances(self.account_id, self._session_maker)
        if fresh:
            self.balances = fresh

    async def _reload_balances(self):
        """WRITE path: re-read paper_balances under the row lock.

        Call inside ``balance_write_lock``. See ``reload_balances`` for why
        the row lock, and which session it is taken on.

        Inside a ``guarded_balance_write`` block this reads through the
        guard's session, the one whose transaction will commit the mutated
        blob -- so the lock is still held at the write. Outside one (the
        legacy shape) it opens its own short-lived session, which CLOSES and
        therefore releases the lock before the write; that is why every
        write path must be wrapped in the guard.
        """
        guard = active_guarded_write.get()
        if guard is not None:
            fresh = await guard.read_balances()
        else:
            fresh = await reload_balances(self.account_id, self._session_maker)
        if fresh:
            self.balances = fresh

    async def _save_balances(self):
        """Stage the current balances on the row the read was taken under.

        Inside a ``guarded_balance_write`` block the guard's session already
        holds the row lock, so this is a flush on the transaction that will
        commit: nothing to re-lock and nothing to write blind. The block's
        exit commits (unbound path) or leaves the commit to the trading
        transaction (bound path).
        """
        guard = active_guarded_write.get()
        if guard is not None:
            await guard.write_balances(self.balances)
            return

        bound_db = bound_balance_session.get()
        if bound_db is not None:
            account = await read_account_row(bound_db, self.account_id)
            if account:
                account.paper_balances = json.dumps(self.balances)
                await bound_db.flush()
            return

        sm = self._session_maker or default_session_maker()
        async with sm() as db:
            account = await lock_account_row(db, self.account_id)
            if account:
                account.paper_balances = json.dumps(self.balances)
                await db.commit()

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

    def _warn_throttled(self, product_id: str, message: str, kind: str = "price") -> None:
        """Log a repeated-failure WARNING at most once per pair per window.

        Suppressed repeats go to DEBUG with no counter spam; when the
        window lapses the next WARNING carries how many were suppressed.
        Price and candle failures keep separate windows (kind).
        """
        now = time.monotonic()
        key = (kind, product_id)
        entry = _WARN_STATE.get(key)
        if entry is None or now - entry[0] >= PRICE_WARN_THROTTLE_SECONDS:
            suppressed = entry[1] if entry else 0
            suffix = f" ({suppressed} further failures suppressed)" if suppressed else ""
            logger.warning("%s%s", message, suffix)
            _WARN_STATE[key] = [now, 0]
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
            from app.coinbase_api import public_endpoints
            price = await public_endpoints.get_current_price(product_id)
        except Exception as e:
            self._warn_throttled(product_id, f"Public API price fetch failed for {product_id}: {e}")
            _note_price_outcome(product_id, error=e)
            return None
        _WARN_STATE.pop(("price", product_id), None)
        _note_price_outcome(product_id, price=price)
        return price

    async def get_all_balances(self) -> Dict[str, float]:
        """Get all virtual balances (plain re-read from DB, no row lock).

        READ path: no lock at all. See ``_read_balances``.
        """
        await self._read_balances()
        return self.balances.copy()

    @with_caller(CALLER_PAPER)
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

        # Serialize all balance mutations for this account: re-read fresh
        # balances under the row lock → check → modify → save. The dialect
        # split (process-local lock on SQLite only, nothing extra on a
        # row-lock dialect) lives in balance_write_lock; guarded_balance_write
        # keeps that row lock held from the read through the commit on THIS
        # task's single session, which is the whole point on the unbound path.
        async with balance_write_lock(self._lock_target(), self.account_id):
            async with guarded_balance_write(self.account_id, self._session_maker):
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

    @with_caller(CALLER_PAPER)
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

    @with_caller(CALLER_PAPER)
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

    @with_caller(CALLER_PAPER)
    async def get_btc_usd_price(self) -> float:
        """Get BTC/USD price from real exchange."""
        if self.real_client:
            return await self.real_client.get_btc_usd_price()

        try:
            from app.coinbase_api import public_endpoints
            return await public_endpoints.get_btc_usd_price()
        except Exception as e:
            logger.warning(f"Public API BTC-USD price fetch failed: {e}")
            return 0.0

    @with_caller(CALLER_PAPER)
    async def get_eth_usd_price(self) -> float:
        """Get ETH/USD price from real exchange."""
        if self.real_client:
            return await self.real_client.get_eth_usd_price()

        try:
            from app.coinbase_api import public_endpoints
            return await public_endpoints.get_eth_usd_price()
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
        """Get virtual accounts (returns single paper trading account).

        READ path: ``force_fresh`` re-reads with a plain SELECT, no row lock.
        """
        if force_fresh:
            await self._read_balances()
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
        """Get balance for specific currency (plain re-read, no row lock)."""
        await self._read_balances()
        balance = self.balances.get(currency.upper(), 0.0)
        return {
            "currency": currency.upper(),
            "available": str(balance),
            "hold": "0.00"
        }

    async def adjust_balance(self, currency: str, amount: float):
        """Add or subtract from a paper trading balance (for position reconciliation)."""
        async with balance_write_lock(self._lock_target(), self.account_id):
            async with guarded_balance_write(self.account_id, self._session_maker):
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

    @with_caller(CALLER_PAPER)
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

        from app.coinbase_api.public_endpoints import bulk_prices_for_products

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
            from app.coinbase_api.public_endpoints import bulk_prices_for_products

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

    @with_caller(CALLER_PAPER)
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

    @with_caller(CALLER_PAPER)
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
            from app.coinbase_api import public_endpoints
            return await public_endpoints.get_product_stats(product_id)
        except Exception as e:
            logger.warning(f"Public API stats fetch failed for {product_id}: {e}")
            return {}

    @with_caller(CALLER_PAPER)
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
            from app.coinbase_api import public_endpoints, public_market_data
            candles = await public_endpoints.get_candles(product_id, start, end, granularity)
            # Coinbase returns newest-first; reverse to chronological (oldest-first)
            # to match CoinbaseAdapter.get_candles() behavior
            candles.reverse()
            return candles
        except Exception as e:
            self._warn_throttled(product_id, f"Public API candles fetch failed for {product_id}: {e}", kind="candles")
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
        async with balance_write_lock(self._lock_target(), self.account_id):
            async with guarded_balance_write(self.account_id, self._session_maker):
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
                self.balances[to_currency] = (
                    self.balances.get(to_currency, 0.0) + amount
                )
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
