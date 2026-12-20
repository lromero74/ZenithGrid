"""
Scannable-pair resolution mixin for MultiBotMonitor.

Extracted from multi_bot_monitor.py: narrowing a bot's configured pairs to
what should actually be scanned this cycle (delisted/stable/category filters,
stopped-bot and rebalancer/overweight gates) plus the wide-bot fair slice.
"""

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    BOT_PAIR_SLICE_MAX,
    KNOWN_DEAD_PAIR_COOLDOWN_SECONDS,
    KNOWN_DEAD_REST_FAILURE_THRESHOLD,
)
from app.models import Bot
from app.monitor.pair_filters import get_available_trading_products
from app.services.coin_category_filter import filter_pairs_by_allowed_categories, get_account_exchange
from app.services.rebalance.rebalance_monitor import (
    get_account_gate_data as _get_account_gate_data,
    quote_is_overweight as _quote_is_overweight,
)
from app.services.rebalance.rebalancer_gates import (
    bot_overweight_actual_pct,
    clear_gated,
    clear_overweight,
    get_bot_rebalancer_group,
    mark_gated,
    mark_overweight,
)

logger = logging.getLogger(__name__)


async def _exchange_gate_adjustment(monitor, db, bot, actual_pct):
    """Deal-exchange (Step 1c, B2) adjustment for the bot-overweight gate.

    Returns (allowed_pct, actual_pct): the allowance is the shared
    helper's — configured % plus the derived % of net borrowed slots
    (net slots x configured slice) — so a borrower may deploy up to the
    raised allowance, and after give-back the net returns to 0 and the
    allowance falls back exactly. Positions opened under
    currently-borrowed slots are exempt: when the bot holds borrowed
    slots and its open count exceeds the configured max, the returned
    measurement excludes those excess positions.
    """
    from app.services.rebalance.deal_exchange_resolver import load_bot_derived_state
    from app.services.rebalance.rebalancer_gates import (
        borrowed_slot_exempt_actual_pct,
        bot_overweight_allowance_pct,
    )

    dx_state = await load_bot_derived_state(db, bot)
    net_slots = dx_state.net_borrowed_slots if dx_state else 0
    allowed_pct = bot_overweight_allowance_pct(bot, net_slots)
    if net_slots > 0 and actual_pct is not None:
        from app.trading_engine.position_manager import get_active_positions
        from app.trading_engine.soft_ceiling_config import (
            get_configured_max_concurrent_deals,
        )

        open_positions = await get_active_positions(db, bot)
        exempt_pct = await borrowed_slot_exempt_actual_pct(
            monitor.exchange, bot, open_positions,
            get_configured_max_concurrent_deals(bot.strategy_config or {}),
            net_slots,
        )
        if exempt_pct is not None:
            actual_pct = exempt_pct
    return allowed_pct, actual_pct


class ScannablePairsMixin:
    """Pair-narrowing/gating methods shared into MultiBotMonitor."""

    def _rank_new_entry_pairs(self, new_pairs: List[str]) -> List[str]:
        """Order new-entry pairs so healthier markets are scanned first.

        Pairs with higher recent empty-candle scores are pushed toward the end
        of the fair-slice queue, which reduces wasted work on repeatedly thin
        markets while still letting every pair get its turn.
        """
        quality_cache = getattr(self, "_pair_quality_cache", {}) or {}
        indexed_pairs = list(enumerate(new_pairs))

        def _quality_key(item: tuple[int, str]) -> tuple[float, int]:
            original_index, product_id = item
            quality = quality_cache.get(product_id, {}) or {}
            score = float(quality.get("score", 0.0) or 0.0)
            return (score, original_index)

        indexed_pairs.sort(key=_quality_key)
        return [pair for _index, pair in indexed_pairs]

    def _slice_new_entry_pairs(
        self,
        bot_id: int,
        trading_pairs: List[str],
        pairs_with_positions: set,
        max_new_pairs: int = BOT_PAIR_SLICE_MAX,
        priority_pairs: Optional[List[str]] = None,
    ) -> Tuple[List[str], Dict[str, Any]]:
        """Return open-position pairs plus a rotating slice of new-entry pairs.

        Wide scanner bots can have hundreds of configured products. This keeps
        each monitor pass bounded while preserving risk-management checks for
        pairs that already have open positions.
        """
        if max_new_pairs <= 0:
            max_new_pairs = 1

        open_pairs = [p for p in trading_pairs if p in pairs_with_positions]
        priority_pairs = list(dict.fromkeys(
            p for p in (priority_pairs or [])
            if p in trading_pairs and p not in pairs_with_positions
        ))
        priority_pair_set = set(priority_pairs)
        new_pairs = [
            p for p in trading_pairs
            if p not in pairs_with_positions and p not in priority_pair_set
        ]
        ranked_new_pairs = self._rank_new_entry_pairs(new_pairs)
        total_new_pairs = priority_pairs + ranked_new_pairs

        if len(total_new_pairs) <= max_new_pairs:
            self._bot_pair_scan_cursor[bot_id] = 0
            result = open_pairs + total_new_pairs
            return result, {
                "pairs_total": len(trading_pairs),
                "open_position_pairs": len(open_pairs),
                "new_pairs_total": len(total_new_pairs),
                "new_pairs_processed": len(total_new_pairs),
                "pairs_processed": len(result),
                "pairs_deferred": 0,
                "cursor_next": 0,
                "priority_pairs_processed": len(priority_pairs),
                "priority_pairs_remaining": [],
            }

        if priority_pairs and ranked_new_pairs and max_new_pairs == 1:
            if bot_id in self._timeout_retry_only_last_cycle:
                prioritized_count = 0
                self._timeout_retry_only_last_cycle.discard(bot_id)
            else:
                prioritized_count = 1
                self._timeout_retry_only_last_cycle.add(bot_id)
        elif priority_pairs and ranked_new_pairs:
            prioritized_count = min(len(priority_pairs), max_new_pairs - 1)
            self._timeout_retry_only_last_cycle.discard(bot_id)
        else:
            prioritized_count = min(len(priority_pairs), max_new_pairs)
            self._timeout_retry_only_last_cycle.discard(bot_id)
        selected_priority_pairs = priority_pairs[:prioritized_count]
        regular_capacity = max_new_pairs - prioritized_count
        current_cursor = self._bot_pair_scan_cursor.get(bot_id, 0) % max(1, len(ranked_new_pairs))
        if regular_capacity > 0 and ranked_new_pairs:
            end = min(current_cursor + regular_capacity, len(ranked_new_pairs))
            selected_regular_pairs = ranked_new_pairs[current_cursor:end]
            cursor_next = 0 if end >= len(ranked_new_pairs) else end
        else:
            selected_regular_pairs = []
            cursor_next = current_cursor if ranked_new_pairs else 0
        self._bot_pair_scan_cursor[bot_id] = cursor_next

        remaining_priority_pairs = priority_pairs[prioritized_count:]
        selected_new_pairs = list(selected_priority_pairs) + list(selected_regular_pairs)
        result = open_pairs + selected_new_pairs
        return result, {
            "pairs_total": len(trading_pairs),
            "open_position_pairs": len(open_pairs),
            "new_pairs_total": len(total_new_pairs),
            "new_pairs_processed": len(selected_new_pairs),
            "pairs_processed": len(result),
            "pairs_deferred": len(total_new_pairs) - len(selected_new_pairs),
            "cursor_next": cursor_next,
            "priority_pairs_processed": len(selected_priority_pairs),
            "priority_pairs_remaining": remaining_priority_pairs,
        }

    def _note_rest_failure(self, product_id: str, hard: bool = False) -> None:
        """Record one consecutive 400/empty REST failure for a product.

        Fed by _record_pair_quality(empty=True) plus the unfillable-error arm
        of the candle-fetch except path, so every observed REST failure funnels
        through here exactly once. Transient errors (transport, 429, generic
        400s) never reach this method. At the threshold the pair is marked
        dead with a fresh cooldown. ``hard`` = the exchange said the product
        does not exist (unfillable 400/404); a hard mark also suppresses candle
        fetches, a soft (empty-only) mark only excludes new-entry scans.
        State is in-memory only: a restart
        re-detects within a few cycles, so nothing can get stuck excluded.
        """
        if not product_id:
            return
        failures = getattr(self, "_known_dead_rest_failures", None)
        if failures is None:
            failures = self._known_dead_rest_failures = {}
        count = failures.get(product_id, 0) + 1
        failures[product_id] = count
        if hard:
            hard_marks = getattr(self, "_known_dead_hard", None)
            if hard_marks is None:
                hard_marks = self._known_dead_hard = set()
            hard_marks.add(product_id)
        if count >= KNOWN_DEAD_REST_FAILURE_THRESHOLD:
            until = getattr(self, "_known_dead_pair_until", None)
            if until is None:
                until = self._known_dead_pair_until = {}
            now = time.monotonic()
            # Log only on a new mark (or a re-mark after a re-probe), not on
            # every repeated failure while the mark is already active — held
            # dead pairs keep failing every cycle and must not spam the log.
            if until.get(product_id, 0) <= now:
                logger.warning(
                    "  Marked %s known-dead after %d consecutive REST failures"
                    " (cooldown %ds)",
                    product_id, count, KNOWN_DEAD_PAIR_COOLDOWN_SECONDS,
                )
            until[product_id] = now + KNOWN_DEAD_PAIR_COOLDOWN_SECONDS

    def _is_hard_dead_pair(self, product_id: str) -> bool:
        """Known-dead AND marked for a hard (product-not-found) reason."""
        return product_id in (getattr(self, "_known_dead_hard", None) or ()) and self._is_known_dead_pair(product_id)

    def _note_rest_success(self, product_id: str) -> None:
        """Record one successful REST observation: any sign of life wins.

        Resets the consecutive-failure count and clears the dead mark, so a
        relisted product or a recovered feed is scannable immediately.
        """
        if not product_id:
            return
        failures = getattr(self, "_known_dead_rest_failures", None)
        if failures is not None:
            failures.pop(product_id, None)
        until = getattr(self, "_known_dead_pair_until", None)
        if until is not None and until.pop(product_id, None) is not None:
            logger.info("  Cleared known-dead mark for %s after successful fetch", product_id)
        hard_marks = getattr(self, "_known_dead_hard", None)
        if hard_marks is not None:
            hard_marks.discard(product_id)

    def _is_known_dead_pair(self, product_id: str) -> bool:
        """Whether a product is currently excluded as known-dead.

        An expired cooldown consumes itself (returns False) so the pair is let
        through for a single re-probe; that pass's outcome then decides —
        failure re-marks with a fresh cooldown, success clears.
        """
        if not product_id:
            return False
        until = getattr(self, "_known_dead_pair_until", None) or {}
        expiry = until.get(product_id)
        if expiry is None:
            return False
        if time.monotonic() >= expiry:
            until.pop(product_id, None)
            hard_marks = getattr(self, "_known_dead_hard", None)
            if hard_marks is not None:
                hard_marks.discard(product_id)
            return False
        return True

    def _record_timed_out_pair(self, bot_id: int, product_id: str) -> None:
        """Remember a timed-out pair so the next cycle retries it first."""
        if not product_id:
            return
        queue = self._timed_out_pair_priority.setdefault(bot_id, [])
        if product_id not in queue:
            queue.append(product_id)

    def _pop_timed_out_pairs(self, bot_id: int) -> List[str]:
        """Return and clear the timed-out pair priority queue for one bot."""
        queue = self._timed_out_pair_priority.pop(bot_id, [])
        return list(queue)

    def _push_timed_out_pairs(self, bot_id: int, product_ids: List[str]) -> None:
        """Restore unprocessed timed-out pairs back into the priority queue."""
        if not product_ids:
            return
        queue = self._timed_out_pair_priority.setdefault(bot_id, [])
        for product_id in product_ids:
            if product_id and product_id not in queue:
                queue.append(product_id)

    async def _resolve_scannable_pairs(
        self, db: AsyncSession, bot: Bot, trading_pairs: list, pairs_with_positions: set,
    ) -> Tuple[list, Optional[Dict[str, Any]]]:
        """Narrow a bot's trading pairs to those that should be scanned this
        cycle: drop delisted/stable/disallowed pairs (keeping pairs with open
        positions), then apply the stopped-bot and rebalancer/overweight gates.

        Returns (trading_pairs, early_result); when early_result is not None the
        caller returns it immediately (nothing to scan).
        """
        # Skip configured products Coinbase no longer lists before reaching candle
        # fetches. Existing positions are preserved so they can still be managed.
        # An empty listing means UNKNOWN, not confirmed-empty: the cache layer
        # returns None when cold and the live fetch returns set() on every
        # failure path (no account, no client, exception) — a genuinely empty
        # exchange listing never happens. Fail closed per bot: only pairs with
        # open positions still need scanning, so dead pairs never burn the
        # full candle-miss + fallback path every cycle.
        available_products = await get_available_trading_products(db)
        if not available_products:
            held_pairs = [p for p in trading_pairs if p in pairs_with_positions]
            if not held_pairs:
                logger.warning(
                    "  Skipping %s scan: product listing unknown and no open positions",
                    bot.name,
                )
                return [], {"action": "skip", "reason": "Unknown product listing with no open positions"}
            if len(held_pairs) != len(trading_pairs):
                logger.warning(
                    "  Product listing unknown — scanning only %d pair(s) with open positions for %s",
                    len(held_pairs), bot.name,
                )
            trading_pairs = held_pairs
        else:
            before_count = len(trading_pairs)
            trading_pairs = [
                p for p in trading_pairs
                if p in available_products or p in pairs_with_positions
            ]
            skipped = before_count - len(trading_pairs)
            if skipped:
                logger.warning(
                    "  Skipped %d unavailable/delisted configured pair(s) for %s",
                    skipped, bot.name,
                )
            if not trading_pairs:
                logger.info("  No listed trading pairs to scan after availability filter")
                return trading_pairs, {"action": "skip", "reason": "No listed trading pairs to scan"}
            # Fail closed for KNOWN-dead pairs: a listed product whose REST
            # candles failed N consecutive times (400/empty) stays out of the
            # scan until its cooldown expires (single re-probe) or a fetch
            # succeeds. Pairs with open positions are always kept so risk
            # management never goes blind.
            before_count = len(trading_pairs)
            trading_pairs = [
                p for p in trading_pairs
                if p in pairs_with_positions or not self._is_known_dead_pair(p)
            ]
            skipped = before_count - len(trading_pairs)
            if skipped:
                logger.warning(
                    "  Skipped %d known-dead pair(s) for %s (cooldown; re-probe on expiry)",
                    skipped, bot.name,
                )
            if not trading_pairs:
                logger.info("  No scannable trading pairs left after known-dead filter")
                return trading_pairs, {"action": "skip", "reason": "No scannable trading pairs to scan"}

        # Filter out stable/pegged pairs if bot config says to skip them
        skip_stable = bot.strategy_config.get("skip_stable_pairs", True) if bot.strategy_config else True
        if skip_stable:
            from app.services.monitors.delisted_pair_monitor import is_stable_pair
            before_count = len(trading_pairs)
            trading_pairs = [
                p for p in trading_pairs
                if not is_stable_pair(p) or p in pairs_with_positions
            ]
            skipped = before_count - len(trading_pairs)
            if skipped:
                logger.info(f"  Skipped {skipped} stable/pegged pairs")

        # Filter pairs by allowed categories (bot-level control)
        # BUT always include pairs with existing positions
        allowed_categories = bot.strategy_config.get("allowed_categories") if bot.strategy_config else None
        if allowed_categories:
            filtered_pairs = await filter_pairs_by_allowed_categories(
                db, trading_pairs, allowed_categories, user_id=bot.user_id,
                exchange=await get_account_exchange(db, bot.account_id),
            )
            # Add back any pairs with open positions (must monitor existing positions!)
            trading_pairs = list(set(filtered_pairs) | pairs_with_positions)
            logger.debug(f"After category filter: {len(trading_pairs)} trading pairs: {trading_pairs}")
            if pairs_with_positions - set(filtered_pairs):
                extra = len(pairs_with_positions - set(filtered_pairs))
                logger.info(
                    f"  Including {extra} pairs with open positions"
                    " despite category filter"
                )

        logger.info(
            f"Processing bot: {bot.name} with {len(trading_pairs)} pair(s): {trading_pairs} ({bot.strategy_type})"
        )

        # If bot is stopped, filter to only pairs with open positions (for DCA/exit)
        if not bot.is_active:
            trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
            logger.info(f"  ⏸️  Bot is STOPPED - filtered to {len(trading_pairs)} pairs with open positions")
            if len(trading_pairs) == 0:
                logger.info("  ℹ️  No open positions to manage - skipping analysis")
                return trading_pairs, {"action": "skip", "reason": "Bot stopped with no open positions"}

        # Rebalancer gate: if the account is rebalancing and this bot's quote
        # currency is overweight, block new base orders by restricting to pairs
        # with existing positions only (DCA safety orders + take-profits still run).
        # Grid bots are exempt — their entry range is planned at creation time.
        if (bot.strategy_type != "grid"
                and bot.account_id is not None
                and trading_pairs):
            # Extract quote currency from the first trading pair (e.g. "BTC-USDC" → "USDC")
            _first_pair = trading_pairs[0] if trading_pairs else ""
            _parts = _first_pair.split("-")
            _quote_cur = _parts[1] if len(_parts) == 2 else None
            # Only act when fresh allocation data is available from the rebalancer.
            # If the cache has expired (e.g., between check intervals), leave the
            # gated state unchanged rather than failing open and dropping the badge.
            _gate_data = _get_account_gate_data(bot.account_id) if _quote_cur else None
            if _gate_data is not None and _quote_cur:
                if _quote_is_overweight(bot.account_id, _quote_cur):
                    before = len(trading_pairs)
                    trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
                    mark_gated(bot.id)
                    if len(trading_pairs) < before:
                        logger.info(
                            f"  ⏸ Rebalancer gate: {bot.name} — {_quote_cur} is overweight, "
                            f"blocking new base orders ({before - len(trading_pairs)} pair(s) held back)"
                        )
                        # Write a scanner log entry so the user can see gate activity
                        from app.models import ScannerLog
                        db.add(ScannerLog(
                            bot_id=bot.id,
                            product_id=_quote_cur,
                            scan_type="rebalancer_gate",
                            decision="blocked",
                            reason=f"{_quote_cur} overweight — new base orders blocked until rebalanced",
                        ))
                        await db.flush()
                    if not trading_pairs:
                        return trading_pairs, {
                            "action": "skip",
                            "reason": "Rebalancer gate: no open positions to manage",
                        }
                else:
                    # Fresh data says not overweight — clear the gate
                    clear_gated(bot.id)

        # Bot-level rebalancer overweight gate
        # Blocks new base orders when this bot's actual deployed capital exceeds
        # its target allocation + tolerance.  Grid bots and bots with no target are exempt.
        if (bot.bot_rebalancer_enabled
                and bot.strategy_type != "grid"
                and bot.bot_rebalancer_target_pct > 0
                and bot.account_id is not None):
            _group = await get_bot_rebalancer_group(
                db, bot.account_id, bot.get_quote_currency()
            )
            _tolerance = _group.overweight_tolerance_pct if _group else 5.0
            # Utilization is set by process_bot from open positions / reserved.
            # None = unknown (API blip / no reserved) → soft fail-open for this
            # cycle: do not mark overweight permanently; leave pairs unscanned
            # for new-base gate only when util is known and overweight.
            _budget_util = getattr(bot, "_monitor_budget_utilization", None)
            _actual_pct = bot_overweight_actual_pct(bot, _budget_util)
            # Step 1c (B2): allowance + borrowed-slot exemption from the
            # shared deal-exchange gate adjustment (see helper below).
            _allowed_pct, _actual_pct = await _exchange_gate_adjustment(
                self, db, bot, _actual_pct,
            )
            if _actual_pct is None:
                logger.warning(
                    f"  ⚠ Bot rebalancer: {bot.name} — utilization unknown, "
                    f"soft fail-open (not blocking new base orders this cycle)"
                )
            else:
                if _actual_pct > _allowed_pct + _tolerance:
                    mark_overweight(bot.id)
                    trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
                    logger.info(
                        f"  ⏸ Bot rebalancer: {bot.name} is overweight "
                        f"({_actual_pct:.1f}% > live budget {_allowed_pct:.1f}%"
                        f" (target {bot.bot_rebalancer_target_pct:.1f}%)"
                        f" + tolerance {_tolerance:.1f}%), blocking new base orders"
                    )
                    if not trading_pairs:
                        return trading_pairs, {
                            "action": "skip",
                            "reason": "Bot rebalancer: overweight — awaiting position wind-down",
                        }
                else:
                    clear_overweight(bot.id)

        return trading_pairs, None
