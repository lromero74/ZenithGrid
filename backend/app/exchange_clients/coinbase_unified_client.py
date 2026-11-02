"""
Unified Coinbase Advanced Trade API Client (Refactored)

Wrapper class that coordinates all Coinbase API modules.
Maintains backward compatibility with existing code.
"""

import asyncio
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.coinbase_api import auth
from app.coinbase_api import account_balance_api
from app.coinbase_api import public_endpoints
from app.coinbase_api import public_market_data
from app.coinbase_api import order_api
from app.coinbase_api import perpetuals_api
from app.coinbase_api import convert_api
from app.coinbase_api import transaction_api

from app.exceptions import ExchangeUnavailableError

logger = logging.getLogger(__name__)

# Minimum interval between requests per client (150ms = ~6.6 req/sec)
_MIN_REQUEST_INTERVAL = 0.15


class CircuitBreaker:
    """Simple circuit breaker for API resilience.

    CLOSED  → normal operation
    OPEN    → rejecting requests (too many consecutive failures)
    HALF_OPEN → allow one probe request after recovery timeout
    """

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"

    def __init__(self, failure_threshold: int = 5, recovery_timeout: float = 60.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.state = self.CLOSED
        self._failure_count = 0
        self._last_failure_time = 0.0

    def record_success(self):
        self._failure_count = 0
        self.state = self.CLOSED

    def record_failure(self):
        self._failure_count += 1
        self._last_failure_time = time.time()
        if self._failure_count >= self.failure_threshold:
            self.state = self.OPEN
            logger.warning(
                f"Circuit breaker OPEN after {self._failure_count} consecutive failures"
            )

    def can_execute(self) -> bool:
        if self.state == self.CLOSED:
            return True
        if self.state == self.OPEN:
            if time.time() - self._last_failure_time >= self.recovery_timeout:
                self.state = self.HALF_OPEN
                logger.info("Circuit breaker HALF_OPEN — allowing probe request")
                return True
            return False
        return True  # HALF_OPEN — allow one probe


class CoinbaseClient:
    """
    Unified Coinbase Advanced Trade API Client

    Supports both CDP (JWT) and HMAC authentication methods.
    Auto-detects which method to use based on provided credentials.
    """

    BASE_URL = "https://api.coinbase.com"

    def __init__(
        self,
        # CDP/JWT auth params
        key_name: Optional[str] = None,
        private_key: Optional[str] = None,
        key_file_path: Optional[str] = None,
        # HMAC auth params
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        # Multi-user scoping
        account_id: Optional[int] = None,
    ):
        """
        Initialize Coinbase client with auto-detection of auth method

        Auth method priority:
        1. CDP via key_name + private_key
        2. CDP via key_file_path
        3. HMAC via api_key + api_secret
        4. Fallback to settings

        Args:
            key_name: CDP API key name (from JSON file's 'name' field)
            private_key: CDP EC private key PEM string (from JSON file's 'privateKey' field)
            key_file_path: Path to cdp_api_key.json file
            api_key: HMAC API key
            api_secret: HMAC API secret
        """
        # Auto-detect authentication method
        if key_name and private_key:
            # CDP auth with explicit credentials
            self.auth_type = "cdp"
            self.key_name = key_name
            self.private_key = private_key
            logger.info("Using CDP authentication (explicit credentials)")
        elif key_file_path:
            # CDP auth from file
            self.auth_type = "cdp"
            self.key_name, self.private_key = auth.load_cdp_credentials_from_file(key_file_path)
            logger.info(f"Using CDP authentication (loaded from {key_file_path})")
        elif api_key and api_secret:
            # HMAC auth with explicit credentials
            self.auth_type = "hmac"
            self.api_key = api_key
            self.api_secret = api_secret
            logger.info("Using HMAC authentication (explicit credentials)")
        else:
            # Fallback to settings
            from app.config import settings

            if (
                hasattr(settings, "coinbase_cdp_key_name")
                and settings.coinbase_cdp_key_name
                and hasattr(settings, "coinbase_cdp_private_key")
                and settings.coinbase_cdp_private_key
            ):
                # CDP from settings
                self.auth_type = "cdp"
                self.key_name = settings.coinbase_cdp_key_name
                self.private_key = settings.coinbase_cdp_private_key
                logger.info("Using CDP authentication (from settings)")
            else:
                # HMAC from settings
                self.auth_type = "hmac"
                self.api_key = settings.coinbase_api_key
                self.api_secret = settings.coinbase_api_secret
                logger.info("Using HMAC authentication (from settings)")

        # Store account_id for per-user cache scoping
        self.account_id = account_id

        # Per-instance rate limiter (each user's API credentials have independent rate limits)
        # threading.Lock is used (not asyncio.Lock) so the client is safe to use from any
        # event loop — asyncio.Lock binds to the first loop that calls acquire().
        self._last_request_time = 0.0
        self._rate_limit_lock = threading.Lock()
        self._circuit_breaker = CircuitBreaker()

    async def _request(
        self, method: str, endpoint: str, params: Optional[Dict[str, Any]] = None, data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Make authenticated request with per-instance rate limiting and circuit breaker."""

        # Circuit breaker check
        if not self._circuit_breaker.can_execute():
            raise ExchangeUnavailableError(
                "Circuit breaker open — Coinbase API unavailable, retrying shortly"
            )

        # Rate limiting: ensure minimum interval between requests for this client.
        # The critical section (float reads/writes) is microseconds — threading.Lock
        # is safe here. The actual sleep uses await asyncio.sleep() which is loop-agnostic.
        with self._rate_limit_lock:
            now = time.time()
            wait = max(0.0, _MIN_REQUEST_INTERVAL - (now - self._last_request_time))
            # Reserve the slot atomically — future acquirers will see the updated time.
            self._last_request_time = now + wait

        if wait > 0.0:
            await asyncio.sleep(wait)

        try:
            result = await auth.authenticated_request(
                method,
                endpoint,
                self.auth_type,
                key_name=getattr(self, "key_name", None),
                private_key=getattr(self, "private_key", None),
                api_key=getattr(self, "api_key", None),
                api_secret=getattr(self, "api_secret", None),
                params=params,
                data=data,
            )
            self._circuit_breaker.record_success()
            return result
        except ExchangeUnavailableError:
            self._circuit_breaker.record_failure()
            raise
        except Exception as e:
            # Only count connection/network errors, not business logic errors
            err_msg = str(e).lower()
            if any(kw in err_msg for kw in ("timeout", "connection", "unavailable", "503", "502")):
                self._circuit_breaker.record_failure()
            raise

    # ===== Account & Balance Methods =====

    async def get_accounts(self, force_fresh: bool = False) -> List[Dict[str, Any]]:
        """Get all accounts (cached to reduce API calls unless force_fresh=True)"""
        return await account_balance_api.get_accounts(self._request, force_fresh, account_id=self.account_id)

    async def get_account(self, account_id: str) -> Dict[str, Any]:
        """Get specific account details"""
        return await account_balance_api.get_account(self._request, account_id)

    async def get_key_permissions(self) -> Dict[str, Any]:
        """Get this API key's permission flags (can_view / can_trade / can_transfer)"""
        return await account_balance_api.get_key_permissions(self._request)

    async def get_portfolios(self) -> List[Dict[str, Any]]:
        """Get list of all portfolios"""
        return await account_balance_api.get_portfolios(self._request)

    async def get_portfolio_breakdown(self, portfolio_uuid: Optional[str] = None) -> dict:
        """Get portfolio breakdown with all spot positions"""
        return await account_balance_api.get_portfolio_breakdown(self._request, portfolio_uuid)

    async def get_btc_balance(self) -> float:
        """Get BTC balance"""
        return await account_balance_api.get_btc_balance(self._request, self.auth_type, account_id=self.account_id)

    async def get_eth_balance(self) -> float:
        """Get ETH balance"""
        return await account_balance_api.get_eth_balance(self._request, self.auth_type, account_id=self.account_id)

    async def get_usd_balance(self) -> float:
        """Get USD balance"""
        return await account_balance_api.get_usd_balance(self._request, account_id=self.account_id)

    async def get_usdc_balance(self) -> float:
        """Get USDC balance"""
        return await account_balance_api.get_usdc_balance(self._request, account_id=self.account_id)

    async def get_usdt_balance(self) -> float:
        """Get USDT balance"""
        return await account_balance_api.get_usdt_balance(self._request, account_id=self.account_id)

    async def invalidate_balance_cache(self):
        """Invalidate balance cache (call after trades)"""
        await account_balance_api.invalidate_balance_cache(account_id=self.account_id)

    async def calculate_aggregate_btc_value(self, bypass_cache: bool = False) -> float:
        """
        Calculate total BTC value of entire account (available BTC + liquidation value of all positions)

        Args:
            bypass_cache: If True, skip cache and force fresh calculation (use for critical operations)
        """
        return await account_balance_api.calculate_aggregate_btc_value(
            self._request, self.auth_type, self.get_current_price, bypass_cache=bypass_cache,
            account_id=self.account_id
        )

    async def calculate_aggregate_usd_value(self) -> float:
        """Calculate aggregate USD value of entire portfolio"""
        return await account_balance_api.calculate_aggregate_usd_value(
            self._request, self.get_btc_usd_price, self.get_current_price,
            account_id=self.account_id
        )

    async def calculate_market_budget(
        self, quote_currency: str, bypass_cache: bool = False
    ) -> float:
        """Calculate aggregate value for a specific quote currency (budget allocation)"""
        return await account_balance_api.calculate_market_budget(
            self._request, quote_currency, self.get_current_price,
            bypass_cache=bypass_cache, account_id=self.account_id
        )

    # ===== Product & Market Data Methods =====

    async def list_products(self, bypass_cache: bool = False) -> List[Dict[str, Any]]:
        """Get all available products/trading pairs"""
        return await public_market_data.list_products(bypass_cache=bypass_cache)

    async def get_product(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get product details"""
        return await public_market_data.get_product(product_id)

    async def get_ticker(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get current ticker/price for a product"""
        return await public_market_data.get_ticker(product_id)

    async def get_current_price(self, product_id: str = "ETH-BTC") -> float:
        """Get current price (cached for 10s to reduce API spam).

        CDP uses the public mid-price; HMAC keeps the legacy last-trade
        ``price`` field from the authenticated ticker.
        """
        if self.auth_type == "hmac":
            return await self._hmac_current_price(product_id)
        return await public_market_data.get_current_price(product_id)

    async def _hmac_current_price(self, product_id: str) -> float:
        """Legacy HMAC price read: last-trade price field, never 0.0."""
        from app.constants import get_usd_equivalent_pair_price

        stable_price = get_usd_equivalent_pair_price(product_id)
        if stable_price is not None:
            return stable_price
        ticker = await self._request("GET", f"/api/v3/brokerage/products/{product_id}/ticker")
        if "price" not in ticker or not ticker.get("price"):
            logger.error(f"Ticker response for {product_id} missing price! Response: {ticker}")
        price = float(ticker.get("price", "0"))
        if price == 0.0:
            logger.warning(f"Price is 0.0 for {product_id}. Ticker response: {ticker}")
        if price <= 0:
            raise ValueError(
                f"Invalid/missing price for {product_id} (got {price}); refusing to return 0.0"
            )
        return price

    async def get_btc_usd_price(self) -> float:
        """Get current BTC/USD price"""
        return await self.get_current_price("BTC-USD")

    async def get_eth_usd_price(self) -> float:
        """Get current ETH/USD price"""
        return await self.get_current_price("ETH-USD")

    async def get_product_stats(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get 24-hour stats for a product"""
        return await public_endpoints.get_product_stats(product_id)

    async def get_candles(
        self, product_id: str, start: int, end: int, granularity: str = "FIVE_MINUTE"
    ) -> List[Dict[str, Any]]:
        """Get historical candles/OHLCV data"""
        return await public_endpoints.get_candles(product_id, start, end, granularity)

    async def get_product_book(self, product_id: str, limit: int = 50) -> Dict[str, Any]:
        """Get order book (Level 2) for a product"""
        return await public_endpoints.get_product_book(product_id, limit=limit)

    # ===== Order Methods =====

    def _audit_order(self, result, *, side, product_id, order_type,
                     size=None, funds=None, limit_price=None):
        """Record a real-money order to the audit trail (never raises)."""
        try:
            from app.services.realmoney_audit import record_order
            record_order(
                account_id=self.account_id, side=side, product_id=product_id,
                order_type=order_type, size=size, funds=funds,
                limit_price=limit_price, result=result,
            )
        except Exception:
            logger.debug("real-money audit failed for %s %s", side, product_id,
                         exc_info=True)
        return result

    async def create_market_order(
        self,
        product_id: str,
        side: str,
        size: Optional[str] = None,
        funds: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a market order"""
        kwargs = {"client_order_id": client_order_id} if client_order_id is not None else {}
        result = await order_api.create_market_order(
            self._request, product_id, side, size, funds, **kwargs,
        )
        return self._audit_order(result, side=side, product_id=product_id,
                                 order_type="market", size=size, funds=funds)

    async def create_limit_order(
        self,
        product_id: str,
        side: str,
        limit_price: float,
        size: Optional[str] = None,
        funds: Optional[str] = None,
        time_in_force: str = "gtc",
        end_time: Optional[datetime] = None,
        post_only: bool = False,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a limit order with configurable time-in-force (GTC or GTD).

        post_only=True makes it maker-only (Coinbase rejects if it would cross).
        """
        kwargs = {"client_order_id": client_order_id} if client_order_id is not None else {}
        result = await order_api.create_limit_order(
            self._request, product_id, side, limit_price, size, funds, time_in_force, end_time,
            post_only=post_only,
            **kwargs,
        )
        return self._audit_order(result, side=side, product_id=product_id,
                                 order_type="limit", size=size, funds=funds,
                                 limit_price=limit_price)

    async def get_order(self, order_id: str) -> Dict[str, Any]:
        """Get order details"""
        return await order_api.get_order(self._request, self.auth_type, order_id)

    async def cancel_order(self, order_id: str) -> Dict[str, Any]:
        """Cancel an open order"""
        return await order_api.cancel_order(self._request, order_id)

    async def cancel_orders(self, order_ids: List[str]) -> Dict[str, Any]:
        """Cancel multiple orders in a single batch API call."""
        if not order_ids:
            return {"results": []}
        data = {"order_ids": order_ids}
        return await self._request("POST", "/api/v3/brokerage/orders/batch_cancel", data=data)

    async def get_transaction_summary(self) -> Dict[str, Any]:
        """Fetch the account's fee summary: trailing 30-day volume and current
        maker/taker fee tier (Coinbase Advanced Trade `transaction_summary`).

        The tier recalculates hourly on Coinbase's side, so callers should cache.
        """
        return await self._request("GET", "/api/v3/brokerage/transaction_summary")

    async def edit_order(
        self, order_id: str, price: Optional[str] = None, size: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Edit an existing order's price or size.

        Only works for limit orders with time_in_force = GTC (good-till-cancelled).

        Queue position behavior:
        - Loses position if increasing size or changing price
        - Keeps position if only decreasing size

        Args:
            order_id: The order ID to edit
            price: New limit price (optional)
            size: New order size (optional)

        Returns:
            Dict with edited order details
        """
        return await order_api.edit_order(self._request, order_id, price, size)

    async def edit_order_preview(
        self, order_id: str, price: Optional[str] = None, size: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Preview the results of editing an order before actually editing it.

        Args:
            order_id: The order ID to preview editing
            price: New limit price (optional)
            size: New order size (optional)

        Returns:
            Dict with preview details including slippage, fees, etc.
        """
        return await order_api.edit_order_preview(self._request, order_id, price, size)

    async def list_orders(
        self, product_id: Optional[str] = None, order_status: Optional[List[str]] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        """List orders with optional filtering"""
        return await order_api.list_orders(self._request, product_id, order_status, limit)

    # ===== Convenience Trading Methods =====

    async def buy_eth_with_btc(self, btc_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Buy crypto with specified amount of BTC"""
        result = await order_api.buy_eth_with_btc(self._request, btc_amount, product_id)
        return self._audit_order(result, side="BUY", product_id=product_id,
                                 order_type="market", funds=btc_amount)

    async def sell_eth_for_btc(self, eth_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Sell crypto for BTC"""
        result = await order_api.sell_eth_for_btc(self._request, eth_amount, product_id)
        return self._audit_order(result, side="SELL", product_id=product_id,
                                 order_type="market", size=eth_amount)

    async def buy_with_usd(self, usd_amount: float, product_id: str) -> Dict[str, Any]:
        """Buy crypto with specified amount of USD"""
        result = await order_api.buy_with_usd(self._request, usd_amount, product_id)
        return self._audit_order(result, side="BUY", product_id=product_id,
                                 order_type="market", funds=usd_amount)

    async def sell_for_usd(self, base_amount: float, product_id: str) -> Dict[str, Any]:
        """Sell crypto for USD"""
        result = await order_api.sell_for_usd(self._request, base_amount, product_id)
        return self._audit_order(result, side="SELL", product_id=product_id,
                                 order_type="market", size=base_amount)

    async def convert_currency(
        self, from_currency: str, to_currency: str, amount: float
    ) -> Dict[str, Any]:
        """Convert between USD and USDC using the 1:1 convert endpoint.

        Uses a two-step flow: create quote → commit trade.
        Returns standardized {"success_response": {"order_id": ...}} format.
        """
        # Look up Coinbase account UUIDs for both currencies
        accounts = await self.get_accounts()
        from_uuid = None
        to_uuid = None
        for acct in accounts:
            if acct.get("currency") == from_currency:
                from_uuid = acct.get("uuid")
            if acct.get("currency") == to_currency:
                to_uuid = acct.get("uuid")
            if from_uuid and to_uuid:
                break

        if not from_uuid or not to_uuid:
            missing = from_currency if not from_uuid else to_currency
            return {
                "error_response": {
                    "message": f"Could not find Coinbase account for {missing}"
                }
            }

        # Step 1: Create convert quote
        quote = await convert_api.create_convert_quote(
            self._request, from_uuid, to_uuid, str(amount)
        )

        trade = quote.get("trade", {})
        trade_id = trade.get("id")
        if not trade_id:
            error_msg = quote.get("error", quote.get("message", str(quote)))
            return {"error_response": {"message": f"Convert quote failed: {error_msg}"}}

        # Step 2: Commit the trade
        result = await convert_api.commit_convert_trade(
            self._request, trade_id, from_uuid, to_uuid
        )

        committed_trade = result.get("trade", {})
        committed_id = committed_trade.get("id", trade_id)

        logger.info(
            f"Convert {amount} {from_currency} → {to_currency} "
            f"(trade_id: {committed_id})"
        )

        return {"success_response": {"order_id": committed_id}}

    # ===== Perpetual Futures (INTX) Methods =====

    async def get_perps_portfolio_summary(self, portfolio_uuid: str) -> Dict[str, Any]:
        """Get perpetuals portfolio summary (margin, balances, positions)"""
        return await perpetuals_api.get_perps_portfolio_summary(self._request, portfolio_uuid)

    async def list_perps_positions(self, portfolio_uuid: str) -> List[Dict[str, Any]]:
        """List all open perpetual futures positions"""
        return await perpetuals_api.list_perps_positions(self._request, portfolio_uuid)

    async def get_perps_position(self, portfolio_uuid: str, symbol: str) -> Dict[str, Any]:
        """Get a specific perpetual futures position"""
        return await perpetuals_api.get_perps_position(self._request, portfolio_uuid, symbol)

    async def get_perps_balances(self, portfolio_uuid: str) -> Dict[str, Any]:
        """Get perpetuals portfolio balances"""
        return await perpetuals_api.get_perps_portfolio_balances(self._request, portfolio_uuid)

    async def list_perps_products(self) -> List[Dict[str, Any]]:
        """List available INTX perpetual products (e.g., BTC-PERP-INTX)"""
        return await perpetuals_api.list_perpetual_products(self._request)

    async def create_perps_order(
        self,
        product_id: str,
        side: str,
        base_size: str,
        leverage: Optional[str] = None,
        margin_type: Optional[str] = None,
        tp_price: Optional[str] = None,
        sl_price: Optional[str] = None,
        limit_price: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Create a perpetual futures order with optional bracket TP/SL.

        Args:
            product_id: e.g., "BTC-PERP-INTX"
            side: "BUY" (long) or "SELL" (short)
            base_size: Position size in base currency
            leverage: Leverage multiplier (e.g., "3")
            margin_type: "CROSS" or "ISOLATED"
            tp_price: Take profit limit price
            sl_price: Stop loss trigger price
            limit_price: Entry limit price (None = market)
        """
        return await order_api.create_bracket_order(
            self._request,
            product_id=product_id,
            side=side,
            base_size=base_size,
            limit_price=limit_price,
            tp_price=tp_price,
            sl_price=sl_price,
            leverage=leverage,
            margin_type=margin_type,
        )

    async def close_perps_position(
        self, product_id: str, base_size: str, side: str
    ) -> Dict[str, Any]:
        """
        Close a perpetual futures position with a market order.

        Args:
            product_id: e.g., "BTC-PERP-INTX"
            base_size: Size to close
            side: Opposite side of position ("SELL" to close long, "BUY" to close short)
        """
        return await order_api.create_market_order(
            self._request, product_id=product_id, side=side, size=base_size
        )

    # ===== Deposit/Withdrawal Tracking =====

    async def get_deposit_withdrawals(
        self, account_uuid: str, since: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """
        Fetch deposit and withdrawal transactions for a Coinbase account.

        Args:
            account_uuid: Coinbase account UUID (from get_accounts())
            since: Only fetch transactions after this date

        Returns:
            List of normalized transfer dicts
        """
        since_iso = since.isoformat() if since else None
        return await transaction_api.get_all_transfers(
            self._request, account_uuid, since_iso=since_iso
        )

    # ===== Connection Test =====

    async def test_connection(self) -> bool:
        """Test if API connection works"""
        return await account_balance_api.test_connection(self._request)
