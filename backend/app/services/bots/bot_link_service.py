"""Manual-only bot sync across accounts: clone (link), sync, compare, unlink.

Config-only contract: strategy, parameters, trading pairs, and budget
settings propagate through explicit endpoints. These NEVER sync and are never
touched by sync: positions, open deals, orders, trade history, P&L, the
enabled/paused (is_active) state, reserved balances, webhook secrets,
wallet private keys, and all runtime fields (soft-ceiling values, check
timestamps, running-time tracking). Sync never starts, stops, or otherwise
affects trading.
"""

import copy as _copy
import uuid
from typing import Dict, Iterable, List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account, Bot, BotProduct, User
from app.services.bots.bot_access import bot_write_filter
from app.services.link_groups import detach_lone_survivor
from app.services.reports.report_link_service import (
    validate_sync_scope,
    ensure_live_ack_for_account_ids,
    json_safe,
    unique_copied_name,
)
from app.utils.timeutil import utcnow


# Single source of truth for what bot sync copies AND what drift compare
# checks. Everything runtime, financial, secret, or trading-state is absent.
BOT_SYNC_FIELDS = (
    "description",
    "strategy_type",
    "strategy_config",
    "product_id",
    "product_ids",
    "split_budget_across_pairs",
    "budget_percentage",
    "exchange_type",
    "market_type",
    "chain_id",
    "dex_router",
    "rpc_url",
    "wallet_address",
    "check_interval_seconds",
    "bot_rebalancer_enabled",
    "bot_rebalancer_target_pct",
)


def _pair_quote(pair: str) -> Optional[str]:
    return pair.rsplit("-", 1)[-1].upper() if "-" in pair else None


# strategy_config keys the budget calculator derives from the account
# aggregate x budget_percentage (DCABudgetConfigForm writes them whenever
# its inputs change; the engine recomputes them at runtime under
# auto_calculate_order_sizes). They are per-account outputs, not user
# config: linked twins on different accounts legitimately store
# different values, so drift compare must not flag them.
DERIVED_SIZING_KEYS = ("base_order_size", "safety_order_size", "base_order_type")


def normalized_strategy_config(config) -> dict:
    """strategy_config with derived sizing keys dropped when auto-calc is on.

    With auto_calculate_order_sizes off the stored sizes are user
    config and compare normally. Non-dict configs normalize to {}.
    """
    if not isinstance(config, dict):
        return {}
    if not config.get("auto_calculate_order_sizes"):
        return dict(config)
    return {k: v for k, v in config.items() if k not in DERIVED_SIZING_KEYS}


def canonical_bot_pairs(
    bot: Bot,
    junction_products: Sequence[str] = (),
    *,
    strict: bool = False,
) -> set:
    """The bot's selected trading-pair set; product_ids is authoritative.

    Junction rows are a stored mirror of the selection. Rows beyond the
    selected set (stored-but-unchecked pairs, e.g. auto-added rows the
    form never checked) are not config and never count as drift.
    Legacy bots with no selected list fall back to their junction rows,
    quote-matched against product_id like ``Bot.get_trading_pairs``.
    With ``strict``, a non-string product_ids entry raises ValueError
    (the apply path cannot store it); previews stay tolerant.
    """
    selected = []
    raw = getattr(bot, "product_ids", None)
    if isinstance(raw, (list, tuple)):
        for pid in raw:
            if pid is None or pid == "":
                continue
            if not isinstance(pid, str):
                if strict:
                    raise ValueError("unstorable trading pair")
                continue
            selected.append(pid)
    if selected:
        return set(selected)
    junction = {p for p in junction_products if p}
    anchor = getattr(bot, "product_id", None)
    if junction:
        if anchor:
            matching = {p for p in junction if _pair_quote(p) == _pair_quote(anchor)}
            return matching or {anchor}
        return junction
    return {anchor} if anchor else set()


def compare_bot_config(
    a: Bot,
    b: Bot,
    products_a: Sequence[str] = (),
    products_b: Sequence[str] = (),
) -> bool:
    """Pure compare of the synced bot config (ignores runtime/trading state)."""
    for f in BOT_SYNC_FIELDS:
        if f == "product_ids":
            continue  # compared as the canonical selected set below
        if f == "budget_percentage" and (
            getattr(a, "bot_rebalancer_enabled", False)
            and getattr(b, "bot_rebalancer_enabled", False)
        ):
            continue  # live rebalancer output, not config (anchor is target_pct)
        if f == "strategy_config":
            if normalized_strategy_config(getattr(a, f)) != normalized_strategy_config(
                getattr(b, f)
            ):
                return False
            continue
        if getattr(a, f) != getattr(b, f):
            return False
    return canonical_bot_pairs(a, products_a) == canonical_bot_pairs(b, products_b)


async def clone_bot_to_account(
    db: AsyncSession,
    source_bot: Bot,
    target_account: Account,
    write_uid: int,
    link: bool = False,
) -> Bot:
    """Create a config twin of source_bot on target_account (stopped, zero balances).

    Mirrors the single-bot clone semantics: no positions/orders/history, no
    reserved capital, stays stopped, fresh webhook token when the source used
    webhooks (never shares the secret), wallet private key never copied.
    With link=True the twin shares source_bot's link_group_id (created when
    missing) for later manual sync.
    """
    if link and not source_bot.link_group_id:
        source_bot.link_group_id = uuid.uuid4().hex
        await db.flush()

    existing_res = await db.execute(
        select(Bot.name).where(Bot.user_id == write_uid)
    )
    copied_name = unique_copied_name(source_bot.name, set(existing_res.scalars().all()))

    import secrets as _secrets

    cloned_webhook = None
    if getattr(source_bot, "webhook_token", None):
        cloned_webhook = _secrets.token_urlsafe(32)

    new_bot = Bot(
        name=copied_name,
        description=source_bot.description,
        user_id=write_uid,
        account_id=target_account.id,
        strategy_type=source_bot.strategy_type,
        strategy_config=_copy.deepcopy(source_bot.strategy_config)
        if isinstance(source_bot.strategy_config, dict) else {},
        product_id=source_bot.product_id,
        product_ids=list(source_bot.product_ids) if source_bot.product_ids else [],
        split_budget_across_pairs=source_bot.split_budget_across_pairs,
        budget_percentage=source_bot.budget_percentage,
        exchange_type=source_bot.exchange_type,
        market_type=getattr(source_bot, "market_type", None) or "spot",
        chain_id=getattr(source_bot, "chain_id", None),
        dex_router=getattr(source_bot, "dex_router", None),
        rpc_url=getattr(source_bot, "rpc_url", None),
        wallet_address=getattr(source_bot, "wallet_address", None),
        check_interval_seconds=source_bot.check_interval_seconds,
        bot_rebalancer_enabled=bool(getattr(source_bot, "bot_rebalancer_enabled", False)),
        bot_rebalancer_target_pct=float(
            getattr(source_bot, "bot_rebalancer_target_pct", 0.0) or 0.0
        ),
        webhook_token=cloned_webhook,
        reserved_btc_balance=0.0,
        reserved_usd_balance=0.0,
        reserved_usd_for_longs=0.0,
        reserved_btc_for_shorts=0.0,
        is_active=False,
        seasonality_paused=False,
        created_at=utcnow(),
        updated_at=utcnow(),
        link_group_id=source_bot.link_group_id if link else None,
    )
    db.add(new_bot)
    await db.flush()

    pair_list = list(source_bot.product_ids) if source_bot.product_ids else []
    if not pair_list and source_bot.product_id:
        pair_list = [source_bot.product_id]
    for pid in pair_list:
        if pid:
            db.add(BotProduct(bot_id=new_bot.id, product_id=pid))
    if pair_list:
        await db.flush()
    return new_bot


async def sync_bot_config(
    db: AsyncSession,
    source_bot: Bot,
    target_bot_ids: Optional[Iterable[int]] = None,
    scope: str = "all",
) -> List[Bot]:
    """Manual config sync from source_bot to linked siblings. Never trades.

    Copies BOT_SYNC_FIELDS and reconciles BotProduct rows. Never touches
    is_active, reserved balances, positions, orders, P&L, secrets, or runtime
    fields. Scope is "all" (default) or "definition" — identical for bots,
    since the config has no separate item set that syncs apart from it;
    "items" raises ValueError. Returns the updated siblings.
    """
    if scope == "items":
        raise ValueError("Bots have no items to sync: scope must be 'all' or 'definition'")
    validate_sync_scope(scope)
    if not source_bot.link_group_id:
        return []
    res = await db.execute(
        select(Bot).where(
            Bot.link_group_id == source_bot.link_group_id,
            Bot.user_id == source_bot.user_id,
            Bot.id != source_bot.id,
        )
    )
    siblings = list(res.scalars().all())
    if target_bot_ids is not None:
        wanted = set(target_bot_ids)
        siblings = [s for s in siblings if s.id in wanted]
    if not siblings:
        return []

    async def _junction_pairs(bot_id: int) -> set:
        res = await db.execute(
            select(BotProduct.product_id).where(
                BotProduct.bot_id == bot_id,
                BotProduct.deselected.is_(False),
            )
        )
        return {row[0] for row in res.fetchall()}

    async def _reconcile_junction(bot_id: int, wanted_pairs: set) -> None:
        # Rows beyond the wanted set are marked deselected, never
        # deleted: the row is the deselection memory that stops the
        # pair monitor resurrecting the pair as "new" after a heal.
        res = await db.execute(
            select(BotProduct).where(BotProduct.bot_id == bot_id)
        )
        rows = {row.product_id: row for row in res.scalars().all()}
        for pid, row in rows.items():
            row.deselected = pid not in wanted_pairs
        for pid in sorted(wanted_pairs - set(rows)):
            db.add(BotProduct(bot_id=bot_id, product_id=pid))

    wanted_pairs = canonical_bot_pairs(
        source_bot, await _junction_pairs(source_bot.id), strict=True
    )
    # A rebalancer-managed budget is recomputed from the synced anchor
    # (bot_rebalancer_target_pct); copying the live value only churns.
    source_budget_managed = bool(
        getattr(source_bot, "bot_rebalancer_enabled", False)
    )

    now = utcnow()
    for sib in siblings:
        for f in BOT_SYNC_FIELDS:
            if f == "budget_percentage" and source_budget_managed:
                continue
            value = getattr(source_bot, f)
            setattr(sib, f, _copy.deepcopy(value) if isinstance(value, (dict, list)) else value)
        sib.updated_at = now
        await _reconcile_junction(sib.id, wanted_pairs)
    # Heal the source's stored mirror too: junction rows beyond its own
    # selected set would otherwise keep reading as drift forever.
    await _reconcile_junction(source_bot.id, wanted_pairs)
    await db.flush()
    return siblings


async def unlink_bot(db: AsyncSession, bot: Bot) -> None:
    """Detach a bot from its link group (siblings are untouched)."""
    old_group = bot.link_group_id
    bot.link_group_id = None
    await db.flush()
    await detach_lone_survivor(db, Bot, old_group, bot.user_id)


async def bots_in_sync_map(
    db: AsyncSession, bots: Sequence[Bot],
) -> Dict[int, bool]:
    """Map each bot ID to whether it matches every linked sibling.

    Compares the synced config (BOT_SYNC_FIELDS + trading-pair set), ignoring
    positions, orders, P&L, enabled state, and runtime fields. Ungrouped bots
    are trivially in sync. Siblings and their products are batch-loaded (two
    queries total), scoped to the same owner via (user_id, link_group_id).
    """
    result: Dict[int, bool] = {b.id: True for b in bots if not b.link_group_id}
    grouped = [b for b in bots if b.link_group_id]
    if not grouped:
        return result
    pairs = {(b.user_id, b.link_group_id) for b in grouped}
    user_ids = {u for u, _ in pairs}
    group_ids = {grp for _, grp in pairs}
    sib_res = await db.execute(
        select(Bot).where(
            Bot.user_id.in_(user_ids),
            Bot.link_group_id.in_(group_ids),
        )
    )
    all_bots = list(sib_res.scalars().all())
    by_group: Dict[tuple, List[Bot]] = {}
    for row in all_bots:
        by_group.setdefault((row.user_id, row.link_group_id), []).append(row)
    prod_res = await db.execute(
        select(BotProduct.bot_id, BotProduct.product_id).where(
            BotProduct.bot_id.in_([b.id for b in all_bots]),
            BotProduct.deselected.is_(False),
        )
    )
    products_by_bot: Dict[int, List[str]] = {}
    for bot_id, product_id in prod_res.fetchall():
        products_by_bot.setdefault(bot_id, []).append(product_id)

    def _key(bot: Bot) -> tuple:
        parts = []
        for f in BOT_SYNC_FIELDS:
            if f == "product_ids":
                parts.append(tuple(sorted(canonical_bot_pairs(
                    bot, products_by_bot.get(bot.id, [])))))
            elif f == "budget_percentage" and getattr(
                bot, "bot_rebalancer_enabled", False
            ):
                parts.append(None)  # live rebalancer output, not config
            elif f == "strategy_config":
                v = normalized_strategy_config(getattr(bot, f))
                parts.append(tuple(sorted(v.items())))
            else:
                v = getattr(bot, f)
                parts.append(
                    tuple(sorted(v.items())) if isinstance(v, dict)
                    else tuple(v) if isinstance(v, list)
                    else v
                )
        return tuple(parts)

    for bot in grouped:
        others = [s for s in by_group.get((bot.user_id, bot.link_group_id), []) if s.id != bot.id]
        own_key = _key(bot)
        result[bot.id] = all(_key(sib) == own_key for sib in others)
    return result


async def resolve_bot_sync_targets(
    db: AsyncSession,
    current_user: User,
    source_bot: Bot,
    target_bot_id: Optional[int] = None,
    target_account_id: Optional[int] = None,
    acknowledge_live_risk: bool = False,
) -> List[Bot]:
    """Resolve + authorize sync targets for a bot manual sync.

    Default (no target given): every sibling in the source's link group.
    A target_bot_id must name a sibling the user may write; a
    target_account_id must host exactly one writable sibling. Sync toward a
    non-paper (live) account requires acknowledge_live_risk=True.
    """
    if not source_bot.link_group_id:
        raise HTTPException(status_code=400, detail="Bot is not linked to any group")
    write_filter = await bot_write_filter(db, current_user.id)

    siblings_res = await db.execute(
        select(Bot).where(
            Bot.link_group_id == source_bot.link_group_id,
            Bot.user_id == source_bot.user_id,
            Bot.id != source_bot.id,
            write_filter,
        )
    )
    siblings = list(siblings_res.scalars().all())

    if target_bot_id is not None:
        chosen = [s for s in siblings if s.id == target_bot_id]
        if not chosen:
            raise HTTPException(
                status_code=404, detail="Target bot not found in this link group or not writable",
            )
        targets = chosen
    elif target_account_id is not None:
        chosen = [s for s in siblings if s.account_id == target_account_id]
        if not chosen:
            raise HTTPException(
                status_code=404, detail="No linked bot on the target account",
            )
        if len(chosen) > 1:
            raise HTTPException(
                status_code=400, detail="Multiple linked bots on target account — pick target_bot_id",
            )
        targets = chosen
    else:
        targets = siblings

    writable_ids = {s.id for s in siblings}
    for t in targets:
        if t.id not in writable_ids:
            raise HTTPException(status_code=403, detail="Insufficient access to target bot")
    await ensure_live_ack_for_account_ids(
        db, [t.account_id for t in targets], acknowledge_live_risk,
    )
    return targets


def bot_sync_diff(
    source_bot: Bot,
    sibling_bot: Bot,
    source_products: Sequence[str] = (),
    sibling_products: Sequence[str] = (),
    scope: str = "all",
    sibling_account_name: Optional[str] = None,
) -> dict:
    """Pure preview of what ``sync_bot_config(source -> sibling)`` would change.

    Compares exactly what sync copies (BOT_SYNC_FIELDS plus the trading-pair
    set — never a second allowlist). Scope is "all" (default) or
    "definition", which behave identically: the bot config has no separate
    item set, so trading pairs ride with the definition. "items" raises
    ValueError. Performs no I/O. ``in_sync`` is True when the sync would
    change nothing. Each entry also carries the sibling's identity
    (``sibling_account_id`` / ``sibling_account_name``) so hover text can
    label both ends of every field diff; pass ``sibling_account_name`` from
    the endpoint (resolved against Account rows), otherwise it falls back
    to ``Account <id>``.
    """
    if scope == "items":
        raise ValueError("Bots have no items to sync: scope must be 'all' or 'definition'")
    validate_sync_scope(scope)
    source_pairs = canonical_bot_pairs(source_bot, source_products)
    sibling_pairs = canonical_bot_pairs(sibling_bot, sibling_products)
    field_diffs = []
    for f in BOT_SYNC_FIELDS:
        if f == "budget_percentage" and getattr(
            source_bot, "bot_rebalancer_enabled", False
        ):
            continue  # post-sync the sibling is rebalancer-managed too
        if f == "product_ids":
            new, old = sorted(source_pairs), sorted(sibling_pairs)
        elif f == "strategy_config":
            new = normalized_strategy_config(getattr(source_bot, f))
            old = normalized_strategy_config(getattr(sibling_bot, f))
        else:
            new, old = getattr(source_bot, f), getattr(sibling_bot, f)
        if old != new:
            field_diffs.append(
                {"field": f, "source": json_safe(new), "target": json_safe(old)}
            )
    added_pairs = sorted(source_pairs - sibling_pairs)
    removed_pairs = sorted(sibling_pairs - source_pairs)
    in_sync = not (field_diffs or added_pairs or removed_pairs)
    if sibling_account_name is None:
        sibling_account_name = f"Account {sibling_bot.account_id}"
    return {
        "in_sync": in_sync,
        "field_diffs": field_diffs,
        "added_pairs": added_pairs,
        "removed_pairs": removed_pairs,
        "sibling_account_id": sibling_bot.account_id,
        "sibling_account_name": sibling_account_name,
    }
