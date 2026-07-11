"""
Portfolio aggregation — account balances, multi-account merge, portfolio assembly.
"""

import asyncio
import logging
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.exceptions import ExchangeUnavailableError, NotFoundError
from app.cache import api_cache, portfolio_cache
from app.models import Account, Bot, PendingOrder, Position, User
from app.services.account.account_access import (
    accessible_accounts_filter,
    owned_account_ids,
)
from app.services.exchange_service import get_exchange_client_for_account
from app.services.portfolio_calculations import (
    BalanceBreakdownParams,
    _compute_balance_breakdown,
    compute_untracked_usd,
)
from app.services.portfolio_fetch_service import _get_paper_portfolio, get_cex_portfolio
from app.services.portfolio_service import available_from_wallet, get_user_paper_account

logger = logging.getLogger(__name__)


async def get_account_balances(
    db: AsyncSession, current_user: User, account_id: int = None,
) -> dict:
    """
    Get account balances with capital reservation tracking.

    Returns balances from exchange, reserved capital in open positions
    and pending orders, and available balance for new bots.
    """
    import json

    if account_id:
        # Pinned: any accessible account (spouse viewing shared account OK)
        account_result = await db.execute(
            select(Account).where(Account.id == account_id, accessible_accounts_filter(current_user.id))
        )
        account = account_result.scalar_one_or_none()
        if not account:
            raise NotFoundError("Account not found")
    else:
        # Default = owned CEX only (never a membership-shared account)
        account_result = await db.execute(
            select(Account).where(
                Account.user_id == current_user.id,
                Account.type == "cex",
                Account.is_active.is_(True),
            ).order_by(Account.is_default.desc(), Account.created_at)
            .limit(1)
        )
        account = account_result.scalar_one_or_none()
        if not account:
            raise NotFoundError("No active account found")

    if account.is_paper_trading:
        if account.paper_balances:
            balances = json.loads(account.paper_balances)
        else:
            balances = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}

        btc_balance = balances.get("BTC", 0.0)
        eth_balance = balances.get("ETH", 0.0)
        usd_balance = balances.get("USD", 0.0)
        usdc_balance = balances.get("USDC", 0.0)
        usdt_balance = balances.get("USDT", 0.0)

        from app.coinbase_api.public_market_data import (
            get_btc_usd_price as get_public_btc_price,
            get_current_price as get_public_price,
        )
        current_price = await get_public_price("ETH-BTC")
        btc_usd_price = await get_public_btc_price()
    else:
        # MUST use THIS account's client — never the user's default CEX.
        # get_coinbase_from_db(user_id) returns the first/default account and
        # would pair the wrong wallet with this account's reserved positions.
        coinbase = await get_exchange_client_for_account(db, account.id)
        if coinbase is None:
            raise ExchangeUnavailableError(
                f"No exchange client for account {account.id}"
            )
        # Independent balance/price reads — fan out to cut ~7 serial RTTs to ~1.
        (
            btc_balance,
            eth_balance,
            usd_balance,
            usdc_balance,
            usdt_balance,
            current_price,
            btc_usd_price,
        ) = await asyncio.gather(
            coinbase.get_btc_balance(),
            coinbase.get_eth_balance(),
            coinbase.get_usd_balance(),
            coinbase.get_usdc_balance(),
            coinbase.get_usdt_balance(),
            coinbase.get_current_price(),
            coinbase.get_btc_usd_price(),
        )

    # Reserved capital in open positions (by quote currency)
    positions_result = await db.execute(
        select(Position).where(
            Position.status == "open",
            Position.account_id == account.id
        )
    )
    open_positions = positions_result.scalars().all()

    reserved_in_positions = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}
    for pos in open_positions:
        if pos.product_id and "-" in pos.product_id:
            quote_currency = pos.product_id.split("-")[1]
            if quote_currency in reserved_in_positions and pos.total_quote_spent:
                reserved_in_positions[quote_currency] += pos.total_quote_spent

    # Reserved capital in pending orders
    bots_result = await db.execute(
        select(Bot).where(Bot.account_id == account.id)
    )
    account_bots = bots_result.scalars().all()
    bot_ids = [bot.id for bot in account_bots]

    if bot_ids:
        pending_result = await db.execute(
            select(PendingOrder).where(
                PendingOrder.status == "pending",
                PendingOrder.bot_id.in_(bot_ids)
            )
        )
        pending_orders = pending_result.scalars().all()
    else:
        pending_orders = []

    reserved_in_pending_orders = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}
    for order in pending_orders:
        if order.side == "BUY" and order.product_id and "-" in order.product_id:
            quote_currency = order.product_id.split("-")[1]
            if quote_currency in reserved_in_pending_orders and order.reserved_amount_quote:
                reserved_in_pending_orders[quote_currency] += order.reserved_amount_quote
        elif order.side == "SELL" and order.product_id and "-" in order.product_id:
            base_currency = order.product_id.split("-")[0]
            if base_currency in reserved_in_pending_orders and order.reserved_amount_base:
                reserved_in_pending_orders[base_currency] += order.reserved_amount_base

    # Available = wallet minus pending-order earmarks only. Open positions already
    # spent their quote out of the wallet, so they must NOT be subtracted again
    # (see available_from_wallet). reserved_in_positions is still returned below for
    # the informational "In Pos." column.
    available_btc = available_from_wallet(btc_balance, reserved_in_pending_orders["BTC"])
    available_eth = available_from_wallet(eth_balance, reserved_in_pending_orders["ETH"])
    available_usd = available_from_wallet(usd_balance, reserved_in_pending_orders["USD"])
    available_usdc = available_from_wallet(usdc_balance, reserved_in_pending_orders["USDC"])
    available_usdt = available_from_wallet(usdt_balance, reserved_in_pending_orders["USDT"])

    total_btc_value = btc_balance + (eth_balance * current_price)
    total_usd_value = (total_btc_value * btc_usd_price) + usd_balance + usdc_balance + usdt_balance

    # USD value of wallet coins not backed by an open position (and not already a
    # row in the Balances table). Surfacing this lets the panel reconcile —
    # otherwise Account Value silently exceeds cost-basis "In Pos." + Available.
    # Cache-only: never call get_cex_portfolio here (that was a nested exchange
    # pull on cold cache and undid the balance gather win). Missing cache → 0
    # with untracked_usd_available=False so the UI does not treat 0 as definitive.
    untracked_usd = 0.0
    untracked_usd_available = False
    if not account.is_paper_trading and account.type == "cex":
        try:
            portfolio = await api_cache.get(f"portfolio_acct_{account.id}")
            if portfolio is None:
                portfolio = await portfolio_cache.get(f"acct_{account.id}")
            if portfolio is not None:
                untracked_usd = compute_untracked_usd(portfolio.get("holdings", []))
                untracked_usd_available = True
        except Exception:
            logger.debug("untracked_usd computation failed", exc_info=True)

    return {
        "btc": btc_balance, "eth": eth_balance, "usd": usd_balance,
        "usdc": usdc_balance, "usdt": usdt_balance,
        "reserved_in_positions": reserved_in_positions,
        "reserved_in_pending_orders": reserved_in_pending_orders,
        "available_btc": available_btc, "available_eth": available_eth,
        "available_usd": available_usd, "available_usdc": available_usdc,
        "available_usdt": available_usdt,
        "eth_value_in_btc": eth_balance * current_price,
        "total_btc_value": total_btc_value,
        "current_eth_btc_price": current_price,
        "btc_usd_price": btc_usd_price,
        "total_usd_value": total_usd_value,
        "untracked_usd": untracked_usd,
        "untracked_usd_available": untracked_usd_available,
    }


def _merge_account_portfolios(parts: list) -> dict:
    """Merge per-account portfolio dicts into one user-level view.

    Holdings are summed by asset; totals and PnL are summed. Each part must
    already be account-scoped (from ``get_cex_portfolio`` / paper helpers).
    """
    by_asset: dict = {}
    total_usd = 0.0
    total_btc = 0.0
    btc_usd_price = 0.0
    pnl_today = {"usd": 0.0, "btc": 0.0, "usdc": 0.0}
    pnl_all = {"usd": 0.0, "btc": 0.0, "usdc": 0.0}
    account_ids: list = []

    for part in parts:
        aid = part.get("account_id")
        if aid is not None:
            account_ids.append(aid)
        total_usd += float(part.get("total_usd_value") or 0.0)
        total_btc += float(part.get("total_btc_value") or 0.0)
        if part.get("btc_usd_price"):
            btc_usd_price = float(part["btc_usd_price"])
        for side, dest in (
            ("today", pnl_today),
            ("all_time", pnl_all),
        ):
            src = (part.get("pnl") or {}).get(side) or {}
            for k in dest:
                dest[k] += float(src.get(k) or 0.0)
        for h in part.get("holdings") or []:
            asset = h.get("asset") or ""
            if not asset:
                continue
            if asset not in by_asset:
                by_asset[asset] = {
                    "asset": asset,
                    "total_balance": 0.0,
                    "available": 0.0,
                    "in_positions": 0.0,
                    "hold": 0.0,
                    "usd_value": 0.0,
                    "btc_value": 0.0,
                    "current_price_usd": float(h.get("current_price_usd") or 0.0),
                    "unrealized_pnl_usd": 0.0,
                    "unrealized_pnl_percentage": 0.0,
                    "percentage": 0.0,
                }
            row = by_asset[asset]
            for key in (
                "total_balance", "available", "in_positions", "hold",
                "usd_value", "btc_value", "unrealized_pnl_usd",
            ):
                # accept legacy "total" alias from partial fixtures
                src = h.get(key)
                if src is None and key == "total_balance":
                    src = h.get("total")
                row[key] = float(row.get(key) or 0.0) + float(src or 0.0)
            if h.get("current_price_usd"):
                row["current_price_usd"] = float(h["current_price_usd"])

    holdings = list(by_asset.values())
    for h in holdings:
        h["percentage"] = (h["usd_value"] / total_usd * 100.0) if total_usd > 0 else 0.0
        cost = float(h.get("usd_value") or 0.0) - float(h.get("unrealized_pnl_usd") or 0.0)
        if cost > 0 and h.get("unrealized_pnl_usd"):
            h["unrealized_pnl_percentage"] = (
                float(h["unrealized_pnl_usd"]) / cost * 100.0
            )
    holdings.sort(key=lambda x: x["usd_value"], reverse=True)

    return {
        "total_usd_value": total_usd,
        "total_btc_value": total_btc,
        "btc_usd_price": btc_usd_price,
        "holdings": holdings,
        "holdings_count": len(holdings),
        "pnl": {"today": pnl_today, "all_time": pnl_all},
        "scope": "owned_accounts",
        "account_ids": account_ids,
        "is_paper_trading": False,
    }


async def get_account_portfolio_data(
    db: AsyncSession, current_user: User, force_fresh: bool = False,
) -> dict:
    """User-level portfolio: merge **owned** live CEX accounts only.

    Shared memberships (spouse observe/manage) are access grants — they must
    not be summed into “my wealth.” Shared accounts are viewed on their own
    account page. Multi-account ownership under one user still merges.
    """
    from app.services.exchange_service import get_coinbase_for_account

    # Cache keyed by user_id — owned-only merge is personal wealth.
    cache_key = f"portfolio_user_{current_user.id}"

    if not force_fresh:
        cached = await api_cache.get(cache_key)
        if cached is not None:
            logger.debug("Using cached portfolio response")
            return cached

        persistent = await portfolio_cache.get(f"user_{current_user.id}")
        if persistent is not None:
            await api_cache.set(cache_key, persistent, 60)
            logger.info("Serving persistent portfolio cache while fresh data loads")
            return persistent

    # Owned accounts only — never membership-shared accounts
    owner_account_ids = await owned_account_ids(db, current_user.id)
    live_accounts: list = []
    paper_accounts: list = []
    if owner_account_ids:
        acc_result = await db.execute(
            select(Account).where(
                Account.id.in_(owner_account_ids),
                Account.is_active.is_(True),
            )
        )
        for acc in acc_result.scalars().all():
            if acc.is_paper_trading:
                paper_accounts.append(acc)
            elif acc.type == "cex":
                live_accounts.append(acc)

    # Paper-only users (no live CEX of their own)
    if not live_accounts:
        paper_account = paper_accounts[0] if paper_accounts else await get_user_paper_account(
            db, current_user.id,
        )
        if paper_account and paper_account.user_id == current_user.id:
            client = await get_exchange_client_for_account(db, paper_account.id)
            if client and hasattr(client, "balances"):
                btc_usd_price = 0.0
                try:
                    btc_usd_price = await client.get_btc_usd_price()
                except Exception:
                    logger.warning(
                        "Paper portfolio: BTC/USD price lookup failed", exc_info=True,
                    )
                result = await _get_paper_portfolio(client, btc_usd_price)
                result["scope"] = "paper_only"
                result["account_ids"] = [paper_account.id]
                await api_cache.set(cache_key, result, 60)
                await portfolio_cache.save(f"user_{current_user.id}", result)
                return result
        empty = {
            "holdings": [], "holdings_count": 0,
            "total_usd_value": 0, "total_btc_value": 0,
            "btc_usd_price": 0, "is_paper_trading": True,
            "scope": "empty", "account_ids": [],
        }
        return empty

    # Merge each owned live CEX account's own portfolio.
    # A=1: use the request session (no concurrency hazard).
    # A>1: isolated sessions per account so gather never shares AsyncSession.
    parts: list = []
    if len(live_accounts) == 1:
        acc = live_accounts[0]
        try:
            parts.append(await get_cex_portfolio(
                acc, db, get_coinbase_for_account, force_fresh=force_fresh,
            ))
        except Exception:
            logger.warning(
                "User portfolio: skip account %s (%s)", acc.id, acc.name, exc_info=True,
            )
    else:
        from app.database import async_session_maker

        async def _fetch_one(acc: Account):
            async with async_session_maker() as session:
                return await get_cex_portfolio(
                    acc, session, get_coinbase_for_account, force_fresh=force_fresh,
                )

        gathered = await asyncio.gather(
            *(_fetch_one(acc) for acc in live_accounts),
            return_exceptions=True,
        )
        for acc, part in zip(live_accounts, gathered):
            if isinstance(part, BaseException):
                logger.warning(
                    "User portfolio: skip account %s (%s): %s",
                    acc.id, acc.name, part, exc_info=part,
                )
            else:
                parts.append(part)

    if not parts:
        raise ExchangeUnavailableError(
            "No Coinbase portfolio data available for owned accounts."
        )

    result = _merge_account_portfolios(parts)
    # Balance breakdown: owned accounts only
    open_pos = (
        await db.execute(
            select(Position).where(
                Position.status == "open",
                Position.account_id.in_(owner_account_ids),
            )
        )
    ).scalars().all()
    all_bots = (
        await db.execute(
            select(Bot).where(Bot.account_id.in_(owner_account_ids))
        )
    ).scalars().all()
    actual_btc = sum(
        float(h.get("total_balance") or 0.0)
        for h in result["holdings"] if h.get("asset") == "BTC"
    )
    actual_usd = sum(
        float(h.get("total_balance") or 0.0)
        for h in result["holdings"] if h.get("asset") == "USD"
    )
    actual_usdc = sum(
        float(h.get("total_balance") or 0.0)
        for h in result["holdings"] if h.get("asset") == "USDC"
    )
    breakdown_prices = {
        h["asset"]: float(h.get("current_price_usd") or 0.0)
        for h in result["holdings"]
        if h.get("asset")
    }
    result["balance_breakdown"] = _compute_balance_breakdown(BalanceBreakdownParams(
        account_bots=list(all_bots),
        open_positions=list(open_pos),
        actual_btc=actual_btc,
        actual_usd=actual_usd,
        actual_usdc=actual_usdc,
        total_reserved_btc=sum(b.reserved_btc_balance or 0.0 for b in all_bots),
        total_reserved_usd=sum(b.reserved_usd_balance or 0.0 for b in all_bots),
        breakdown_prices=breakdown_prices,
        btc_usd_price=result["btc_usd_price"],
    ))

    logger.info(
        "Portfolio summary (owned merge): %s account(s) -> %s holdings ($%.2f total)",
        len(parts), result["holdings_count"], result["total_usd_value"],
    )

    await api_cache.set(cache_key, result, 60)
    await portfolio_cache.save(f"user_{current_user.id}", result)
    return result
