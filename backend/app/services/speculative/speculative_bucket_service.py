"""
Speculative Bucket Service.

Enforces an account-level hard cap on total cost-basis exposure across all
bots whose strategy_config["is_speculative"] == True. A user sets
Account.speculative_allocation_pct once (as a % of aggregate USD value);
every speculative bot on that account must opt into the shared bucket.

Cost-basis (not mark-to-market) accounting: a 2x winner does NOT expand
headroom for new bets — unrealized gains belong to the user but cannot
fund additional speculative entries. Otherwise the "5% of portfolio"
promise would silently break whenever a few winners happened.

Account-scoped: all queries filter by Account.id so a speculative bot on
user A's account cannot see or affect user B's bucket.

Mirrors the query shape in app.services.budget_calculator (bidirectional
bot reservations). See PRPs/high-risk-doubling-preset.md §Recommended
Design §1 for design rationale.
"""

import logging
from typing import Optional, Union

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.currency_utils import get_quote_currency as _shared_get_quote_currency
from app.models import Account, AIOpinionLog, Bot, Position

logger = logging.getLogger(__name__)


# Calibration alert thresholds (Phase F Task F2). Kept at module level
# so the monitor and tests reference the same constants.
CALIBRATION_MIN_CLOSED = 50
CALIBRATION_MIN_COMPONENT_FIRES = 30
CALIBRATION_MIN_DIVERGENCE_PP = 20.0

# Rebalance floor warning: require min_balance_usd to be at least this
# multiple of per_slot_budget_usd. One slot's worth plus a cushion for
# the next candidate entry and fees. If the rebalancer drops below this
# floor, speculative entries may fail with "insufficient free USD" even
# when the bucket itself shows headroom.
REBALANCE_FLOOR_SAFETY_MULTIPLE = 2.0


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _speculative_bot_filter():
    """SQL predicate for 'this bot is tagged speculative'.

    Mirrors the enable_bidirectional filter in budget_calculator.py —
    JSON field access via the ->> operator, which SQLAlchemy translates
    to PostgreSQL's ->> and SQLite's equivalent json_extract idiom.

    IMPORTANT: `is_speculative` must be stored as the JSON **string**
    "true" (not the JSON bool `true`). PostgreSQL's ->> on a bool returns
    'true' but SQLite's ->> returns 1 — so matching a bool across both
    backends would need an IN ('true', '1') predicate. Keeping the value
    as a string is simpler and matches the existing `enable_bidirectional`
    convention. The preset merge in bot_crud_router serializes it as
    a string for this reason.
    """
    return Bot.strategy_config.op("->>")("is_speculative") == "true"


def _get_quote_currency(product_id: Optional[str]) -> str:
    """Extract quote currency from a product ID (e.g. 'ETH-USD' -> 'USD', 'LINK-ETH' -> 'ETH').

    Delegates the split to the authoritative app.currency_utils helper;
    falls back to "USD" for missing/malformed input (that helper assumes
    a well-formed pair string).
    """
    if not product_id or "-" not in product_id:
        return "USD"
    return _shared_get_quote_currency(product_id).upper()


def _get_bot_quote_currencies(bot: Bot) -> set[str]:
    """Extract quote currencies for all configured trading pairs of a bot."""
    quotes: set[str] = set()
    pids = getattr(bot, "product_ids", None)
    if isinstance(pids, list) and pids:
        for pid in pids:
            if isinstance(pid, str) and "-" in pid:
                quotes.add(_get_quote_currency(pid))
        if quotes:
            return quotes

    pid = getattr(bot, "product_id", None)
    if isinstance(pid, str) and "-" in pid:
        quotes.add(_get_quote_currency(pid))
    if not quotes:
        quotes.add("USD")
    return quotes


def _position_cost_basis_usd(
    position: Position,
    quote_prices: Union[dict[str, float], float] = 0.0,
) -> float:
    """Convert a position's cost basis (quote currency) to USD.

    Quote currencies supported:
      - USD, USDC, USDT: treated as 1:1 with USD.
      - BTC: converted via quote_prices['BTC-USD'] (or quote_prices if passed as float).
      - ETH: converted via quote_prices['ETH-USD'].
      - Anything else: converted if a 'SYMBOL-USD' price is present in
        quote_prices, otherwise falls back to raw value and logs a warning.
    """
    total_quote = float(position.total_quote_spent or 0.0)
    if total_quote <= 0:
        return 0.0

    quote = _get_quote_currency(position.product_id)

    if quote in ("USD", "USDC", "USDT"):
        return total_quote

    # Normalize quote_prices to dict for lookup
    if isinstance(quote_prices, (int, float)):
        prices: dict[str, float] = {}
        if quote_prices > 0:
            prices["BTC-USD"] = float(quote_prices)
    elif isinstance(quote_prices, dict):
        prices = quote_prices
    else:
        prices = {}

    # Prefer direct SYMBOL-USD price if available
    price = prices.get(f"{quote}-USD")
    if price is not None and price > 0:
        return total_quote * price

    if quote == "BTC":
        logger.warning(
            "No BTC-USD price available for speculative cost-basis conversion on position %s",
            getattr(position, "id", "?"),
        )
        return total_quote

    if quote == "ETH":
        logger.warning(
            "No ETH-USD price available for speculative cost-basis conversion on position %s",
            getattr(position, "id", "?"),
        )
        return total_quote

    logger.warning(
        "Unsupported quote currency %r for speculative cost-basis conversion on position %s — "
        "returning raw value. Add %s-USD to quote_prices to fix.",
        quote, getattr(position, "id", "?"), quote,
    )
    return total_quote


def _build_quote_price_index(
    quote_prices: Optional[dict[str, float]] = None,
    *,
    btc_usd_price: float = 0.0,
    eth_usd_price: float = 0.0,
) -> dict[str, float]:
    """Build a quote-currency->USD price index from known prices."""
    prices: dict[str, float] = dict(quote_prices or {})
    if btc_usd_price and btc_usd_price > 0 and "BTC-USD" not in prices:
        prices["BTC-USD"] = btc_usd_price
    if eth_usd_price and eth_usd_price > 0 and "ETH-USD" not in prices:
        prices["ETH-USD"] = eth_usd_price
    return prices


async def _speculative_bots_for_account(
    db: AsyncSession, account_id: int, exclude_bot_id: Optional[int] = None,
) -> list[Bot]:
    query = (
        select(Bot)
        .join(Account, Bot.account_id == Account.id)
        .where(
            Bot.account_id == account_id,
            _speculative_bot_filter(),
        )
    )
    if exclude_bot_id is not None:
        query = query.where(Bot.id != exclude_bot_id)

    result = await db.execute(query)
    return list(result.scalars().all())


async def _realized_speculative_pnl_usd(
    db: AsyncSession, account_id: int,
) -> float:
    """Realized P&L of the account's closed speculative positions.

    A position counts when its own strategy_config_snapshot flags it
    speculative — the snapshot is the position's record of the bot config
    at open time (the Dashboard card used to sum this client-side over a
    capped 1,000-row fetch; the aggregate lives here now). The flag is the
    JSON string "true" per the storage convention documented on
    _speculative_bot_filter; the ->> idiom matches it on PostgreSQL and
    SQLite alike.
    """
    result = await db.execute(
        select(func.coalesce(func.sum(Position.profit_usd), 0.0)).where(
            Position.account_id == account_id,
            Position.status == "closed",
            Position.strategy_config_snapshot.op("->>")("is_speculative") == "true",
        )
    )
    return round(float(result.scalar_one()), 2)


async def _open_positions_for_bots(
    db: AsyncSession, bot_ids: list[int],
) -> list[Position]:
    if not bot_ids:
        return []
    result = await db.execute(
        select(Position).where(
            Position.bot_id.in_(bot_ids),
            Position.status == "open",
        )
    )
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def get_speculative_bucket_info(
    db: AsyncSession,
    account_id: int,
    aggregate_usd_value: float,
    btc_usd_price: float = 0.0,
    eth_usd_price: float = 0.0,
    quote_prices: Optional[dict[str, float]] = None,
) -> dict:
    """Return the user's full speculative bucket snapshot.

    Args:
        db: Async DB session.
        account_id: Account to scope all queries to.
        aggregate_usd_value: Total account value in USD (same denominator
            used by other budget math). Bucket size is
            speculative_allocation_pct × aggregate_usd_value.
        btc_usd_price: Current BTC/USD price — needed when speculative
            bots trade BTC-quoted pairs.
        eth_usd_price: Current ETH/USD price — needed when speculative
            bots trade ETH-quoted pairs.
        quote_prices: Optional dict mapping 'SYMBOL-USD' -> price for
            arbitrary quote currencies.

    Returns a dict shaped as documented in PRP §Recommended Design §1.
    Safe to call when no speculative bots exist; returns bucket info
    with zeros and no starving-floor warnings.
    """
    account_row = await db.execute(
        select(Account).where(Account.id == account_id)
    )
    account = account_row.scalars().first()
    bucket_pct = float(account.speculative_allocation_pct or 0.0) if account else 0.0
    bucket_usd = max(0.0, aggregate_usd_value * bucket_pct / 100.0)

    bots = await _speculative_bots_for_account(db, account_id)
    bot_ids = [b.id for b in bots]
    positions = await _open_positions_for_bots(db, bot_ids)

    prices = _build_quote_price_index(
        quote_prices=quote_prices,
        btc_usd_price=btc_usd_price,
        eth_usd_price=eth_usd_price,
    )

    active_quotes: set[str] = set()
    for bot in bots:
        active_quotes.update(_get_bot_quote_currencies(bot))
    for pos in positions:
        q = _get_quote_currency(pos.product_id)
        if q:
            active_quotes.add(q)
    if not active_quotes and len(bots) > 0:
        active_quotes.add("USD")

    # If quote prices were not provided by caller, attempt best-effort lookup
    if "BTC-USD" not in prices and "BTC" in active_quotes:
        try:
            from app.coinbase_api.public_endpoints import get_btc_usd_price
            p = await get_btc_usd_price()
            if p and p > 0:
                prices["BTC-USD"] = float(p)
        except Exception:
            pass

    if "ETH-USD" not in prices and "ETH" in active_quotes:
        try:
            from app.coinbase_api.public_endpoints import get_eth_usd_price
            p = await get_eth_usd_price()
            if p and p > 0:
                prices["ETH-USD"] = float(p)
        except Exception:
            pass

    deployed_cost_basis_usd = sum(
        _position_cost_basis_usd(p, prices) for p in positions
    )
    available_usd = max(0.0, bucket_usd - deployed_cost_basis_usd)

    # Step 1c (B1): group slot accounting counts each bot's deal-exchange
    # counting max (configured + net borrowed slots), not the raw config
    # max — a borrowed slot is a real slot in the bucket's accounting.
    from app.services.rebalance.deal_exchange_resolver import effective_counting_max
    max_concurrent_slots = 0
    for bot in bots:
        cfg = bot.strategy_config or {}
        max_concurrent_slots += await effective_counting_max(
            db, bot, int(cfg.get("max_concurrent_deals", 1) or 1),
        )

    remaining_slots = max(1, max_concurrent_slots - len(positions))
    per_slot_budget_usd = available_usd / remaining_slots if remaining_slots > 0 else 0.0

    warnings = _build_bucket_warnings(
        account=account,
        bucket_pct=bucket_pct,
        per_slot_budget_usd=per_slot_budget_usd,
        speculative_bot_count=len(bots),
        quote_currencies=active_quotes,
        quote_prices=prices,
    )

    return {
        "bucket_pct": bucket_pct,
        "bucket_usd": round(bucket_usd, 2),
        "deployed_cost_basis_usd": round(deployed_cost_basis_usd, 2),
        "available_usd": round(available_usd, 2),
        "active_bot_count": len(bots),
        "open_position_count": len(positions),
        "max_concurrent_slots": max_concurrent_slots,
        "per_slot_budget_usd": round(per_slot_budget_usd, 2),
        "realized_pnl_usd": await _realized_speculative_pnl_usd(db, account_id),
        "warnings": warnings,
    }


def _build_bucket_warnings(
    *, account: Optional[Account], bucket_pct: float,
    per_slot_budget_usd: float, speculative_bot_count: int = 0,
    quote_currencies: Optional[set[str]] = None,
    quote_prices: Optional[dict[str, float]] = None,
) -> list[dict]:
    """Surface cross-dependency issues between the speculative bucket and
    other account-level settings that can silently starve the bot.

    Returns a list of {code, message} dicts — empty when nothing's wrong.
    Codes are stable so the frontend can key on them without scraping
    the message text.
    """
    warnings: list[dict] = []
    if account is None or bucket_pct <= 0 or per_slot_budget_usd <= 0:
        return warnings

    # If the account has no speculative bots, there's nothing to starve.
    if speculative_bot_count <= 0:
        return warnings

    if not getattr(account, "rebalance_enabled", False):
        return warnings

    prices = quote_prices or {}
    quotes = set(quote_currencies or set())
    # Speculative bots are USD-biased by default. Check USD if no quotes or USD in quotes.
    check_usd = not quotes or "USD" in quotes
    check_btc = "BTC" in quotes
    check_eth = "ETH" in quotes
    check_usdc = "USDC" in quotes
    check_usdt = "USDT" in quotes

    # 1. USD reserve floor check
    if check_usd:
        non_usd_target = sum(
            float(getattr(account, f"rebalance_target_{c}_pct", 0.0) or 0.0)
            for c in ("btc", "eth", "usdc", "usdt")
        )
        rebalancer_can_drain_usd = non_usd_target > 0
        min_floor = float(getattr(account, "min_balance_usd", 0.0) or 0.0)
        required = per_slot_budget_usd * REBALANCE_FLOOR_SAFETY_MULTIPLE
        if rebalancer_can_drain_usd and min_floor < required:
            warnings.append({
                "code": "rebalance_floor_too_low",
                "message": (
                    f"Rebalance USD floor is ${min_floor:.0f} but per-slot budget is "
                    f"${per_slot_budget_usd:.0f} — raise min_balance_usd to at least "
                    f"${required:.0f} so the rebalancer doesn't drain cash between "
                    f"speculative entries."
                ),
            })

    # 2. BTC reserve floor check
    if check_btc:
        btc_price = prices.get("BTC-USD", 0.0)
        if btc_price and btc_price > 0:
            non_btc_target = sum(
                float(getattr(account, f"rebalance_target_{c}_pct", 0.0) or 0.0)
                for c in ("usd", "eth", "usdc", "usdt")
            )
            rebalancer_can_drain_btc = non_btc_target > 0
            min_floor_btc = float(getattr(account, "min_balance_btc", 0.0) or 0.0)
            required_btc = (per_slot_budget_usd * REBALANCE_FLOOR_SAFETY_MULTIPLE) / btc_price
            per_slot_btc = per_slot_budget_usd / btc_price
            if rebalancer_can_drain_btc and min_floor_btc < required_btc:
                warnings.append({
                    "code": "rebalance_floor_too_low_btc",
                    "message": (
                        f"Rebalance BTC floor is {min_floor_btc:.4f} BTC but per-slot budget is "
                        f"{per_slot_btc:.4f} BTC (${per_slot_budget_usd:.0f}) — raise min_balance_btc to at least "
                        f"{required_btc:.4f} BTC so the rebalancer doesn't drain BTC between "
                        f"speculative entries."
                    ),
                })

    # 3. ETH reserve floor check
    if check_eth:
        eth_price = prices.get("ETH-USD", 0.0)
        if eth_price and eth_price > 0:
            non_eth_target = sum(
                float(getattr(account, f"rebalance_target_{c}_pct", 0.0) or 0.0)
                for c in ("usd", "btc", "usdc", "usdt")
            )
            rebalancer_can_drain_eth = non_eth_target > 0
            min_floor_eth = float(getattr(account, "min_balance_eth", 0.0) or 0.0)
            required_eth = (per_slot_budget_usd * REBALANCE_FLOOR_SAFETY_MULTIPLE) / eth_price
            per_slot_eth = per_slot_budget_usd / eth_price
            if rebalancer_can_drain_eth and min_floor_eth < required_eth:
                warnings.append({
                    "code": "rebalance_floor_too_low_eth",
                    "message": (
                        f"Rebalance ETH floor is {min_floor_eth:.4f} ETH but per-slot budget is "
                        f"{per_slot_eth:.4f} ETH (${per_slot_budget_usd:.0f}) — raise min_balance_eth to at least "
                        f"{required_eth:.4f} ETH so the rebalancer doesn't drain ETH between "
                        f"speculative entries."
                    ),
                })

    # 4. USDC reserve floor check
    if check_usdc:
        non_usdc_target = sum(
            float(getattr(account, f"rebalance_target_{c}_pct", 0.0) or 0.0)
            for c in ("usd", "btc", "eth", "usdt")
        )
        rebalancer_can_drain_usdc = non_usdc_target > 0
        min_floor_usdc = float(getattr(account, "min_balance_usdc", 0.0) or 0.0)
        required_usdc = per_slot_budget_usd * REBALANCE_FLOOR_SAFETY_MULTIPLE
        if rebalancer_can_drain_usdc and min_floor_usdc < required_usdc:
            warnings.append({
                "code": "rebalance_floor_too_low_usdc",
                "message": (
                    f"Rebalance USDC floor is ${min_floor_usdc:.0f} USDC but per-slot budget is "
                    f"${per_slot_budget_usd:.0f} — raise min_balance_usdc to at least "
                    f"${required_usdc:.0f} USDC so the rebalancer doesn't drain USDC between "
                    f"speculative entries."
                ),
            })

    # 5. USDT reserve floor check
    if check_usdt:
        non_usdt_target = sum(
            float(getattr(account, f"rebalance_target_{c}_pct", 0.0) or 0.0)
            for c in ("usd", "btc", "eth", "usdc")
        )
        rebalancer_can_drain_usdt = non_usdt_target > 0
        min_floor_usdt = float(getattr(account, "min_balance_usdt", 0.0) or 0.0)
        required_usdt = per_slot_budget_usd * REBALANCE_FLOOR_SAFETY_MULTIPLE
        if rebalancer_can_drain_usdt and min_floor_usdt < required_usdt:
            warnings.append({
                "code": "rebalance_floor_too_low_usdt",
                "message": (
                    f"Rebalance USDT floor is ${min_floor_usdt:.0f} USDT but per-slot budget is "
                    f"${per_slot_budget_usd:.0f} — raise min_balance_usdt to at least "
                    f"${required_usdt:.0f} USDT so the rebalancer doesn't drain USDT between "
                    f"speculative entries."
                ),
            })

    return warnings


async def validate_speculative_entry(
    db: AsyncSession,
    bot: Bot,
    intended_cost_basis_usd: float,
    aggregate_usd_value: float,
    btc_usd_price: float = 0.0,
    eth_usd_price: float = 0.0,
    quote_prices: Optional[dict[str, float]] = None,
) -> tuple[bool, str]:
    """Gate a speculative-tagged bot's new-position attempt against the bucket.

    Returns (allowed, reason). Called from _run_new_position_preflight in
    signal_processor.buy_decision. Returns (False, ...) when:
    - The account has no bucket configured (speculative_allocation_pct == 0).
    - The intended cost basis would exceed bucket headroom.
    """
    if bot.account_id is None:
        return False, "Speculative bot has no account_id — cannot validate bucket"

    info = await get_speculative_bucket_info(
        db, bot.account_id, aggregate_usd_value,
        btc_usd_price=btc_usd_price,
        eth_usd_price=eth_usd_price,
        quote_prices=quote_prices,
    )

    if info["bucket_pct"] <= 0:
        return False, (
            "Speculative bucket not configured for this account — "
            "set Account.speculative_allocation_pct before running speculative bots"
        )

    if intended_cost_basis_usd <= 0:
        # Nothing to deploy — trivially allowed. Let the real budget check
        # downstream decide if the actual order size is viable.
        return True, ""

    if intended_cost_basis_usd > info["available_usd"]:
        return False, (
            f"Speculative bucket full: need ${intended_cost_basis_usd:.2f} but only "
            f"${info['available_usd']:.2f} available "
            f"(${info['deployed_cost_basis_usd']:.2f} of ${info['bucket_usd']:.2f} already deployed "
            f"across {info['open_position_count']} open positions on "
            f"{info['active_bot_count']} speculative bots)"
        )

    return True, ""


# ---------------------------------------------------------------------------
# Phase F — calibration analysis
# ---------------------------------------------------------------------------


def _parse_components(raw) -> list:
    """Normalize the speculative_components payload to a list of tuples.

    The scorer persists `[(name, fired, contribution), ...]`. PostgreSQL JSONB
    round-trips that as list-of-lists. SQLite's TEXT column (see migration
    083) may round-trip as a JSON string. Be lenient in both directions.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        # SQLite TEXT path — parse on read.
        import json as _json
        try:
            raw = _json.loads(raw)
        except Exception:
            return []
    if not isinstance(raw, list):
        return []
    return raw


async def analyze_speculative_calibration(
    db: AsyncSession, user_id: int,
) -> Optional[dict]:
    """Return a recalibration-analysis dict, or None if the user does not yet
    have enough closed speculative-bot data to warrant an alert.

    All three thresholds must hold simultaneously:
    - At least CALIBRATION_MIN_CLOSED closed positions from is_speculative
      bots owned by `user_id`, with a non-null doubling_probability_score
      in the matching ai_opinion_log row.
    - At least one component with CALIBRATION_MIN_COMPONENT_FIRES fires
      across those rows.
    - Top-scoring component's win rate minus bottom-scoring component's
      win rate >= CALIBRATION_MIN_DIVERGENCE_PP percentage points
      (only components with >= CALIBRATION_MIN_COMPONENT_FIRES fires
      are eligible for the top/bottom pick).

    Output shape is documented in PRPs/high-risk-doubling-preset.md §Task F2.
    """
    stmt = (
        select(AIOpinionLog, Position)
        .join(Position, AIOpinionLog.position_id == Position.id)
        .join(Bot, AIOpinionLog.bot_id == Bot.id)
        .where(
            AIOpinionLog.user_id == user_id,
            AIOpinionLog.doubling_probability_score.isnot(None),
            Position.status == "closed",
            _speculative_bot_filter(),
        )
    )
    rows = (await db.execute(stmt)).all()

    total_closed = len(rows)
    if total_closed < CALIBRATION_MIN_CLOSED:
        return None

    wins = sum(
        1 for _, pos in rows
        if (pos.profit_percentage or 0.0) > 0
    )
    losses = total_closed - wins
    overall_win_rate_pct = (wins / total_closed) * 100.0 if total_closed else 0.0

    overall_realized_pnl_usd = sum(
        float(getattr(pos, "profit_usd", None) or 0.0)
        for _, pos in rows
    )

    # Tally fires and wins per component. A component "fired" on a row if its
    # tuple in AIOpinionLog.speculative_components has fired=True. Wins are
    # counted by joining back to Position.profit_percentage > 0.
    component_fires: dict = {}
    component_wins: dict = {}
    for log_row, pos in rows:
        components = _parse_components(log_row.speculative_components)
        is_win = (pos.profit_percentage or 0.0) > 0
        for entry in components:
            if not entry or len(entry) < 2:
                continue
            name = entry[0]
            fired = bool(entry[1])
            if not fired:
                continue
            component_fires[name] = component_fires.get(name, 0) + 1
            if is_win:
                component_wins[name] = component_wins.get(name, 0) + 1

    if not component_fires:
        return None

    # Check "at least one component fired at least CALIBRATION_MIN_COMPONENT_FIRES times".
    if max(component_fires.values()) < CALIBRATION_MIN_COMPONENT_FIRES:
        return None

    components_list = []
    for name, fires in component_fires.items():
        win_rate = (component_wins.get(name, 0) / fires) * 100.0 if fires else 0.0
        components_list.append({
            "name": name,
            "fires": fires,
            "win_rate_pct": round(win_rate, 2),
        })
    components_list.sort(key=lambda c: c["win_rate_pct"], reverse=True)

    # Divergence is computed only across components with enough fires to
    # be statistically meaningful. A noisy component that fired 3 times
    # at 100% win rate should not trip the alert.
    eligible = [c for c in components_list
                if c["fires"] >= CALIBRATION_MIN_COMPONENT_FIRES]
    if len(eligible) < 2:
        # Only one component has enough fires — can't compute divergence.
        # Treat the analysis as not yet actionable.
        return None

    top = eligible[0]
    bottom = eligible[-1]
    divergence_pp = top["win_rate_pct"] - bottom["win_rate_pct"]
    if divergence_pp < CALIBRATION_MIN_DIVERGENCE_PP:
        return None

    return {
        "total_closed": total_closed,
        "wins": wins,
        "losses": losses,
        "overall_win_rate_pct": round(overall_win_rate_pct, 2),
        "overall_realized_pnl_usd": round(overall_realized_pnl_usd, 2),
        "components": components_list,
        "top_component": top["name"],
        "top_win_rate_pct": top["win_rate_pct"],
        "bottom_component": bottom["name"],
        "bottom_win_rate_pct": bottom["win_rate_pct"],
        "divergence_pp": round(divergence_pp, 2),
    }
