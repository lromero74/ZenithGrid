"""
Order operations for Coinbase API
Handles order creation, management, and trading helpers
"""

import logging
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from app.precision import format_base_amount_for_api
from app import product_precision as _product_precision
from app.product_precision import format_quote_amount_for_product, format_base_amount_for_product
from app.exchange_clients.order_identity import validate_client_order_id

logger = logging.getLogger(__name__)


def _resolve_client_order_id(client_order_id: Optional[str]) -> str:
    if client_order_id is None:
        return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"
    return validate_client_order_id(client_order_id)


async def create_market_order(
    request_func: Callable,
    product_id: str,
    side: str,  # "BUY" or "SELL"
    size: Optional[str] = None,  # Amount of base currency (e.g., ETH)
    funds: Optional[str] = None,  # Amount of quote currency (e.g., BTC) to spend
    client_order_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Create a market order

    Args:
        request_func: Authenticated request function
        product_id: Trading pair (e.g., "ETH-BTC", "AAVE-BTC")
        side: "BUY" or "SELL"
        size: Amount of base currency to buy/sell
        funds: Amount of quote currency to spend (for buy orders)

    Note: Use either size OR funds, not both
    """
    order_config: Dict[str, Dict] = {"market_market_ioc": {}}

    if size:
        # Format base amount with product-specific precision
        formatted_size = format_base_amount_for_product(float(size), product_id)
        order_config["market_market_ioc"]["base_size"] = formatted_size
    elif funds:
        # Fail closed: fetch real precision first so quote_size never goes
        # out with a guessed fallback (prod: PREVIEW_INVALID_QUOTE_SIZE_PRECISION
        # on USDC pairs formatted at the 8-decimal fallback).
        if not await _product_precision.ensure_product_precision(product_id):
            raise ValueError(
                f"Unknown precision for {product_id}: refusing to submit funds order"
            )
        # Format quote amount with product-specific precision
        # Uses precision lookup table from Coinbase API to ensure exact requirements
        formatted_funds = format_quote_amount_for_product(float(funds), product_id)
        order_config["market_market_ioc"]["quote_size"] = formatted_funds
    else:
        raise ValueError("Must specify either size or funds")

    data = {
        "client_order_id": _resolve_client_order_id(client_order_id),
        "product_id": product_id,
        "side": side,
        "order_configuration": order_config,
    }

    result = await request_func("POST", "/api/v3/brokerage/orders", data=data)
    return result


async def create_limit_order(
    request_func: Callable,
    product_id: str,
    side: str,  # "BUY" or "SELL"
    limit_price: float,  # Target price
    size: Optional[str] = None,  # Amount of base currency (e.g., ETH)
    funds: Optional[str] = None,  # Amount of quote currency (e.g., BTC) to spend
    time_in_force: str = "gtc",  # "gtc" (Good 'til Cancelled) or "gtd" (Good 'til Date)
    end_time: Optional[datetime] = None,  # Required for GTD orders
    post_only: bool = False,  # True = maker-only (Coinbase rejects if it would cross)
    client_order_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Create a limit order with configurable time-in-force

    Args:
        request_func: Authenticated request function
        product_id: Trading pair (e.g., "ETH-BTC", "AAVE-BTC")
        side: "BUY" or "SELL"
        limit_price: Target price for the order
        size: Amount of base currency to buy/sell
        funds: Amount of quote currency to spend (for buy orders)
        time_in_force: "gtc" (Good 'til Cancelled) or "gtd" (Good 'til Date)
        end_time: DateTime when GTD order expires (required if time_in_force="gtd")

    Note: Use either size OR funds, not both
    """
    # Format limit price with PRODUCT-SPECIFIC precision (uses product_precision.json)
    # This ensures correct decimal places for each trading pair (e.g., SOL-BTC needs 7 decimals)
    formatted_limit_price = format_quote_amount_for_product(limit_price, product_id)

    # Build order configuration based on time_in_force
    if time_in_force == "gtd":
        if not end_time:
            raise ValueError("end_time is required for GTD orders")
        # Format end_time as ISO 8601 UTC timestamp
        end_time_str = end_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        order_config = {
            "limit_limit_gtd": {
                "limit_price": formatted_limit_price,
                "end_time": end_time_str,
                "post_only": post_only
            }
        }
        config_key = "limit_limit_gtd"
    else:
        # Default to GTC
        order_config = {
            "limit_limit_gtc": {
                "limit_price": formatted_limit_price,
                "post_only": post_only
            }
        }
        config_key = "limit_limit_gtc"

    if size:
        # Format base amount with PRODUCT-SPECIFIC precision
        formatted_size = format_base_amount_for_product(float(size), product_id)
        order_config[config_key]["base_size"] = formatted_size
    elif funds:
        # For limit orders with funds, we calculate base size from limit price
        base_size = float(funds) / limit_price
        # Format with PRODUCT-SPECIFIC precision
        formatted_base_size = format_base_amount_for_product(base_size, product_id)
        order_config[config_key]["base_size"] = formatted_base_size
    else:
        raise ValueError("Must specify either size or funds")

    data = {
        "client_order_id": _resolve_client_order_id(client_order_id),
        "product_id": product_id,
        "side": side,
        "order_configuration": order_config,
    }

    result = await request_func("POST", "/api/v3/brokerage/orders", data=data)
    return result


async def get_order(request_func: Callable, auth_type: str, order_id: str) -> Dict[str, Any]:
    """
    Get order details

    Args:
        request_func: Authenticated request function
        auth_type: Either "cdp" or "hmac"
        order_id: Coinbase order ID

    Returns:
        Order details including status
    """
    result = await request_func("GET", f"/api/v3/brokerage/orders/historical/{order_id}")

    # Both CDP and HMAC return order details nested in "order" key
    if "order" in result:
        return result.get("order", {})
    return result


async def cancel_order(request_func: Callable, order_id: str) -> Dict[str, Any]:
    """
    Cancel an open order

    Args:
        request_func: Authenticated request function
        order_id: Coinbase order ID

    Returns:
        Cancellation result
    """
    data = {"order_ids": [order_id]}
    result = await request_func("POST", "/api/v3/brokerage/orders/batch_cancel", data=data)
    return result


async def edit_order(
    request_func: Callable, order_id: str, price: Optional[str] = None, size: Optional[str] = None
) -> Dict[str, Any]:
    """
    Edit an existing order's price or size using Coinbase's native Edit Order API.

    Only works for limit orders with time_in_force = GTC (good-till-cancelled).

    Queue position behavior:
    - Loses position if increasing size or changing price
    - Keeps position if only decreasing size

    Args:
        request_func: Authenticated request function
        order_id: Coinbase order ID to edit
        price: New limit price (optional)
        size: New order size (optional)

    Returns:
        Dict with edited order details

    Raises:
        ValueError: If neither price nor size is provided
    """
    if not price and not size:
        raise ValueError("Must specify either price or size to edit")

    data = {"order_id": order_id}

    if price:
        data["price"] = str(price)
    if size:
        data["size"] = str(size)

    result = await request_func("POST", "/api/v3/brokerage/orders/edit", data=data)
    return result


async def edit_order_preview(
    request_func: Callable, order_id: str, price: Optional[str] = None, size: Optional[str] = None
) -> Dict[str, Any]:
    """
    Preview the results of editing an order before actually editing it.

    Args:
        request_func: Authenticated request function
        order_id: Coinbase order ID to preview editing
        price: New limit price (optional)
        size: New order size (optional)

    Returns:
        Dict with preview details including slippage, fees, etc.

    Raises:
        ValueError: If neither price nor size is provided
    """
    if not price and not size:
        raise ValueError("Must specify either price or size to preview")

    data = {"order_id": order_id}

    if price:
        data["price"] = str(price)
    if size:
        data["size"] = str(size)

    result = await request_func("POST", "/api/v3/brokerage/orders/edit_preview", data=data)
    return result


async def list_orders(
    request_func: Callable, product_id: Optional[str] = None, order_status: Optional[List[str]] = None, limit: int = 100
) -> List[Dict[str, Any]]:
    """
    List orders with optional filtering

    Args:
        request_func: Authenticated request function
        product_id: Filter by trading pair
        order_status: Filter by status (e.g., ["OPEN", "FILLED"])
        limit: Max number of orders to return

    Returns:
        List of order details
    """
    params = {"limit": limit}
    if product_id:
        params["product_id"] = product_id
    if order_status:
        params["order_status"] = order_status

    result = await request_func("GET", "/api/v3/brokerage/orders/historical/batch", params=params)
    return result.get("orders", [])


# ===== Bracket / Stop Orders (Perpetual Futures) =====


async def create_bracket_order(
    request_func: Callable,
    product_id: str,
    side: str,  # "BUY" or "SELL"
    base_size: str,
    limit_price: Optional[str] = None,  # None for market entry
    tp_price: Optional[str] = None,  # Take profit limit price
    sl_price: Optional[str] = None,  # Stop loss trigger price
    leverage: Optional[str] = None,
    margin_type: Optional[str] = None,  # "CROSS" or "ISOLATED"
) -> Dict[str, Any]:
    """
    Create an order with attached bracket (TP + SL) for perpetual futures.

    Market entry with attached take-profit and stop-loss orders that are placed
    atomically on the exchange.

    Args:
        request_func: Authenticated request function
        product_id: Perpetual product (e.g., "BTC-PERP-INTX")
        side: "BUY" (long) or "SELL" (short)
        base_size: Position size in base currency
        limit_price: Limit price for entry (None = market order)
        tp_price: Take profit limit price
        sl_price: Stop loss trigger price
        leverage: Leverage multiplier (e.g., "3")
        margin_type: "CROSS" or "ISOLATED"

    Returns:
        Order response with order_id and attached order IDs
    """
    # Build entry order configuration
    if limit_price:
        order_config = {
            "limit_limit_gtc": {
                "base_size": base_size,
                "limit_price": limit_price,
                "post_only": False,
            }
        }
    else:
        order_config = {
            "market_market_ioc": {
                "base_size": base_size,
            }
        }

    data: Dict[str, Any] = {
        "client_order_id": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
        "product_id": product_id,
        "side": side,
        "order_configuration": order_config,
    }

    # Add leverage and margin for perps
    if leverage:
        data["leverage"] = leverage
    if margin_type:
        data["margin_type"] = margin_type

    # Attach bracket TP/SL
    if tp_price or sl_price:
        bracket_config: Dict[str, str] = {}
        if tp_price:
            bracket_config["limit_price"] = tp_price
        if sl_price:
            bracket_config["stop_trigger_price"] = sl_price

        data["attached_order_configuration"] = {
            "trigger_bracket_gtc": bracket_config,
        }

    result = await request_func("POST", "/api/v3/brokerage/orders", data=data)
    return result


async def create_stop_limit_order(
    request_func: Callable,
    product_id: str,
    side: str,
    base_size: str,
    stop_price: str,
    limit_price: str,
) -> Dict[str, Any]:
    """
    Create a standalone stop-limit order (for adjusting TP/SL after entry).

    Args:
        request_func: Authenticated request function
        product_id: Trading pair (e.g., "BTC-PERP-INTX")
        side: "BUY" or "SELL"
        base_size: Size in base currency
        stop_price: Trigger price
        limit_price: Limit price after trigger

    Returns:
        Order response
    """
    order_config = {
        "stop_limit_stop_limit_gtc": {
            "base_size": base_size,
            "limit_price": limit_price,
            "stop_price": stop_price,
        }
    }

    data = {
        "client_order_id": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
        "product_id": product_id,
        "side": side,
        "order_configuration": order_config,
    }

    result = await request_func("POST", "/api/v3/brokerage/orders", data=data)
    return result


# ===== Convenience Trading Methods =====


async def buy_eth_with_btc(request_func: Callable, btc_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
    """
    Buy crypto with specified amount of BTC

    Args:
        request_func: Authenticated request function
        btc_amount: Amount of BTC to spend
        product_id: Trading pair (e.g., "ETH-BTC", "AAVE-BTC")

    Returns:
        Order response
    """
    return await create_market_order(request_func, product_id=product_id, side="BUY", funds=f"{btc_amount:.8f}")


async def sell_eth_for_btc(request_func: Callable, eth_amount: float, product_id: str = "ETH-BTC") -> Dict[str, Any]:
    """
    Sell crypto for BTC

    Args:
        request_func: Authenticated request function
        eth_amount: Amount of crypto to sell
        product_id: Trading pair (e.g., "ETH-BTC", "AAVE-BTC")

    Returns:
        Order response
    """
    # Extract base currency from product_id (e.g., "ETH" from "ETH-BTC")
    base_currency = product_id.split("-")[0] if "-" in product_id else "ETH"

    return await create_market_order(
        request_func, product_id=product_id, side="SELL", size=format_base_amount_for_api(eth_amount, base_currency)
    )


async def buy_with_usd(request_func: Callable, usd_amount: float, product_id: str) -> Dict[str, Any]:
    """
    Buy crypto with specified amount of USD

    Args:
        request_func: Authenticated request function
        usd_amount: Amount of USD to spend
        product_id: Trading pair (e.g., "ADA-USD", "ETH-USD")

    Returns:
        Order response
    """
    return await create_market_order(request_func, product_id=product_id, side="BUY", funds=f"{usd_amount:.2f}")


async def sell_for_usd(request_func: Callable, base_amount: float, product_id: str) -> Dict[str, Any]:
    """
    Sell crypto for USD

    Args:
        request_func: Authenticated request function
        base_amount: Amount of base currency to sell (e.g., ETH, ADA)
        product_id: Trading pair (e.g., "ADA-USD", "ETH-USD")

    Returns:
        Order response
    """
    # Extract base currency from product_id
    base_currency = product_id.split("-")[0] if "-" in product_id else "ETH"

    return await create_market_order(
        request_func, product_id=product_id, side="SELL", size=format_base_amount_for_api(base_amount, base_currency)
    )
