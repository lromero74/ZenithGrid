"""
Coinbase Adapter

Wraps the existing CoinbaseClient to implement the ExchangeClient interface.
This adapter pattern allows us to use the established CoinbaseClient implementation
without modification while providing the standard interface expected by trading strategies.

All methods simply delegate to the underlying CoinbaseClient instance.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.exchange_clients.base import ExchangeClient


class CoinbaseAdapter(ExchangeClient):
    """
    Adapter that wraps CoinbaseClient to implement the ExchangeClient interface.

    This class uses the Adapter design pattern to make the existing CoinbaseClient
    compatible with the new ExchangeClient abstraction without requiring changes
    to the original CoinbaseClient implementation.

    Usage:
        coinbase = CoinbaseClient(key_name="...", private_key="...")
        exchange = CoinbaseAdapter(coinbase)
        # Now 'exchange' can be used anywhere an ExchangeClient is expected
    """

    @property
    def supports_stable_order_identity(self) -> bool:
        return True

    def __init__(self, coinbase_client: CoinbaseClient):
        """
        Initialize the adapter with a CoinbaseClient instance.

        Args:
            coinbase_client: Configured CoinbaseClient instance
        """
        self._client = coinbase_client

    # ========================================
    # ACCOUNT & BALANCE METHODS
    # ========================================

    async def get_accounts(self, force_fresh: bool = False) -> List[Dict[str, Any]]:
        """Get all Coinbase accounts."""
        return await self._client.get_accounts(force_fresh=force_fresh)

    async def get_account(self, account_id: str) -> Dict[str, Any]:
        """Get details for a specific account."""
        return await self._client.get_account(account_id)

    async def get_btc_balance(self) -> float:
        """Get available BTC balance."""
        return await self._client.get_btc_balance()

    async def get_eth_balance(self) -> float:
        """Get available ETH balance."""
        return await self._client.get_eth_balance()

    async def get_usd_balance(self) -> float:
        """Get available USD balance."""
        return await self._client.get_usd_balance()

    async def get_usdc_balance(self) -> float:
        """Get available USDC balance."""
        return await self._client.get_usdc_balance()

    async def get_usdt_balance(self) -> float:
        """Get available USDT balance."""
        return await self._client.get_usdt_balance()

    async def get_balance(self, currency: str, force_fresh: bool = False) -> Dict[str, Any]:
        """
        Get balance for a specific currency.

        Args:
            currency: Currency code (e.g., "USD", "BTC", "USDC", "USDT")
            force_fresh: If True, bypass cache and fetch fresh data from exchange

        Returns:
            Dictionary with balance information
        """
        accounts = await self._client.get_accounts(force_fresh=force_fresh)

        # Find the account for the requested currency
        for account in accounts:
            if account.get('currency') == currency:
                available_value = account.get('available_balance', {}).get('value', '0')
                hold_value = account.get('hold', {}).get('value', '0')

                return {
                    'currency': currency,
                    'available': available_value,
                    'hold': hold_value
                }

        # If currency account not found, return zero balance
        return {
            'currency': currency,
            'available': '0',
            'hold': '0'
        }

    async def invalidate_balance_cache(self):
        """Invalidate cached balance data."""
        await self._client.invalidate_balance_cache()

    async def calculate_aggregate_btc_value(self, bypass_cache: bool = False) -> float:
        """Calculate total portfolio value in BTC."""
        return await self._client.calculate_aggregate_btc_value(bypass_cache=bypass_cache)

    async def calculate_aggregate_usd_value(self) -> float:
        """Calculate total portfolio value in USD."""
        return await self._client.calculate_aggregate_usd_value()

    async def calculate_market_budget(
        self, quote_currency: str, bypass_cache: bool = False
    ) -> float:
        """Calculate aggregate value for a specific quote currency."""
        return await self._client.calculate_market_budget(
            quote_currency, bypass_cache=bypass_cache
        )

    # ========================================
    # MARKET DATA METHODS
    # ========================================

    async def list_products(self, bypass_cache: bool = False) -> List[Dict[str, Any]]:
        """List all available trading pairs."""
        return await self._client.list_products(bypass_cache=bypass_cache)

    async def get_product(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get details for a specific trading pair."""
        return await self._client.get_product(product_id)

    async def get_ticker(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get real-time ticker data."""
        return await self._client.get_ticker(product_id)

    async def get_current_price(self, product_id: str = "ETH-BTC") -> float:
        """Get current market price."""
        return await self._client.get_current_price(product_id)

    async def get_btc_usd_price(self) -> float:
        """Get current BTC-USD price."""
        return await self._client.get_btc_usd_price()

    async def get_eth_usd_price(self) -> float:
        """Get current ETH-USD price."""
        return await self._client.get_eth_usd_price()

    async def get_product_stats(self, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Get 24-hour statistics."""
        return await self._client.get_product_stats(product_id)

    async def get_candles(
        self,
        product_id: str,
        start: int,
        end: int,
        granularity: str,
    ) -> List[Dict[str, Any]]:
        """Get historical OHLCV candle data (returns oldest-first)."""
        candles = await self._client.get_candles(
            product_id=product_id,
            start=start,
            end=end,
            granularity=granularity,
        )
        # Coinbase returns newest-first; reverse to chronological (oldest-first)
        candles.reverse()
        return candles

    async def get_product_book(self, product_id: str, limit: int = 50) -> Dict[str, Any]:
        """Get order book (Level 2) for a product."""
        return await self._client.get_product_book(product_id, limit=limit)

    # ========================================
    # ORDER EXECUTION METHODS
    # ========================================

    async def create_market_order(
        self,
        product_id: str,
        side: str,
        size: Optional[str] = None,
        funds: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create and execute a market order."""
        kwargs = {"client_order_id": client_order_id} if client_order_id is not None else {}
        return await self._client.create_market_order(
            product_id=product_id,
            side=side,
            size=size,
            funds=funds,
            **kwargs,
        )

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
        """Create a limit order. post_only=True is maker-only (Coinbase rejects a cross)."""
        kwargs = {"client_order_id": client_order_id} if client_order_id is not None else {}
        return await self._client.create_limit_order(
            product_id=product_id,
            side=side,
            limit_price=limit_price,
            size=size,
            funds=funds,
            time_in_force=time_in_force,
            end_time=end_time,
            post_only=post_only,
            **kwargs,
        )

    async def get_order(self, order_id: str) -> Dict[str, Any]:
        """Get status and details of an order."""
        return await self._client.get_order(order_id)

    async def cancel_order(self, order_id: str) -> Dict[str, Any]:
        """Cancel a pending order."""
        return await self._client.cancel_order(order_id)

    async def cancel_orders(self, order_ids: List[str]) -> Dict[str, Any]:
        """Cancel multiple orders in a single batch API call."""
        return await self._client.cancel_orders(order_ids)

    async def get_transaction_summary(self) -> Dict[str, Any]:
        """Fetch the account's 30-day volume + maker/taker fee tier."""
        return await self._client.get_transaction_summary()

    async def edit_order(
        self, order_id: str, price: Optional[str] = None, size: Optional[str] = None
    ) -> Dict[str, Any]:
        """Edit an existing order's price or size."""
        return await self._client.edit_order(order_id=order_id, price=price, size=size)

    async def edit_order_preview(
        self, order_id: str, price: Optional[str] = None, size: Optional[str] = None
    ) -> Dict[str, Any]:
        """Preview the results of editing an order."""
        return await self._client.edit_order_preview(order_id=order_id, price=price, size=size)

    async def list_orders(
        self,
        product_id: Optional[str] = None,
        order_status: Optional[List[str]] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """List orders, optionally filtered."""
        return await self._client.list_orders(
            product_id=product_id,
            order_status=order_status,
            limit=limit,
        )

    # ========================================
    # CONVENIENCE TRADING METHODS
    # ========================================

    async def buy_eth_with_btc(self, btc_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Buy ETH using BTC."""
        return await self._client.buy_eth_with_btc(btc_amount, product_id)

    async def sell_eth_for_btc(self, eth_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
        """Sell ETH for BTC."""
        return await self._client.sell_eth_for_btc(eth_amount, product_id)

    async def buy_with_usd(self, usd_amount: float, product_id: str) -> Dict[str, Any]:
        """Buy crypto with USD."""
        return await self._client.buy_with_usd(usd_amount, product_id)

    async def sell_for_usd(self, base_amount: float, product_id: str) -> Dict[str, Any]:
        """Sell crypto for USD."""
        return await self._client.sell_for_usd(base_amount, product_id)

    async def convert_currency(
        self, from_currency: str, to_currency: str, amount: float
    ) -> Dict[str, Any]:
        """Convert between USD and USDC (1:1 via Coinbase convert endpoint)."""
        return await self._client.convert_currency(from_currency, to_currency, amount)

    # ========================================
    # EXCHANGE METADATA
    # ========================================

    def get_exchange_type(self) -> str:
        """Return 'cex' for Coinbase (centralized exchange)."""
        return "cex"

    async def test_connection(self) -> bool:
        """Test connectivity to Coinbase."""
        return await self._client.test_connection()

    # ========================================
    # ADDITIONAL COINBASE-SPECIFIC METHODS
    # ========================================
    # These are not part of ExchangeClient interface but may be needed
    # for backward compatibility with existing code

    async def get_deposit_withdrawals(
        self, account_uuid: str, since: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """Fetch deposit/withdrawal transactions (pass-through method)."""
        return await self._client.get_deposit_withdrawals(account_uuid, since=since)

    async def get_portfolios(self) -> List[Dict[str, Any]]:
        """Get Coinbase portfolios (pass-through method)."""
        return await self._client.get_portfolios()

    async def get_portfolio_breakdown(self, portfolio_uuid: Optional[str] = None) -> dict:
        """Get portfolio breakdown (pass-through method)."""
        return await self._client.get_portfolio_breakdown(portfolio_uuid)
