"""Deal-exchange counting resolver (Step 1c): the ONE effective-max read.

Every deal-count cap in the engine must count against the same number:
configured max + net borrowed slots, where the net comes from the ONE
derivation (``deal_exchange.derive_state``) replaying the group's scoped
ledger (``deal_exchange_db.load_exchange_events``). No parallel slot
computation exists anywhere else.

Scope rules (mirroring the exchange pass's participation boundary):
- Only bots in a group with ``deal_exchange_enabled`` (and the group
  itself enabled) participate. Flag off, missing group, non-participant
  bot, and grid / bull-flag bots (never exchange participants, synthesis
  §9) all resolve to the configured max unchanged — they can never hold
  borrowed slots.
- The group row is read through ``rebalancer_gates.get_bot_rebalancer_group``
  (the codebase's existing 60s TTL cache for per-cycle group reads), so
  the common flag-off path costs no ledger read at all. Only a bot in a
  flagged-on group pays the ledger load, and that load is always fresh
  (the counting decision must see the latest give-back).
- COUNTING ONLY: this module's outputs feed admission/count comparisons.
  Sizing never reads here (traps T1/T2 in the design's consumer trace):
  per-position divisors keep the pre-exchange configured basis, which
  ``calculate_soft_ceiling`` exposes separately as ``ctx.sizing_max_deals``.
"""

import logging
from fractions import Fraction
from typing import Optional

from app.services.rebalance.deal_exchange import DerivedState, Participant, derive_state
from app.services.rebalance.deal_exchange_db import load_exchange_events

logger = logging.getLogger(__name__)

# Bot strategy types that never participate in the exchange (synthesis §9) —
# same set the exchange pass uses.
_NON_PARTICIPANT_STRATEGIES = ("grid", "bull_flag")


def _is_participant(bot) -> bool:
    """Cheap local participation pre-checks (no DB): mirrors the pass."""
    if getattr(bot, "account_id", None) is None:
        return False
    if not getattr(bot, "bot_rebalancer_enabled", False):
        return False
    try:
        target = float(getattr(bot, "bot_rebalancer_target_pct", 0) or 0)
    except (TypeError, ValueError):
        return False
    if target <= 0:
        return False
    if getattr(bot, "strategy_type", None) in _NON_PARTICIPANT_STRATEGIES:
        return False
    return callable(getattr(bot, "get_quote_currency", None))


class _LedgerReadFailed(Exception):
    """The ledger load/derivation failed for a bot in a FLAGGED group.

    Raised only after the flagged-group determination succeeded, so
    callers can distinguish "not an exchange participant" (None) from
    "participant whose ledger could not be read" (this).
    """


async def _load_state(db, bot) -> Optional[DerivedState]:
    """Derived state, None for non-participants; raises _LedgerReadFailed.

    The group determination failing (or the bot not participating) is a
    non-participant outcome: None, fail-soft with a warning. Once the bot
    is known to be in a flagged (deal_exchange_enabled) group, a ledger
    load/derivation failure raises _LedgerReadFailed instead — what the
    caller does with that is its own fail-mode decision.
    """
    if not _is_participant(bot):
        return None
    from app.services.rebalance.rebalancer_gates import get_bot_rebalancer_group
    from app.trading_engine.soft_ceiling_config import get_configured_max_concurrent_deals

    try:
        group = await get_bot_rebalancer_group(db, bot.account_id, bot.get_quote_currency())
    except Exception as exc:
        logger.warning(
            "Deal-exchange resolver fell back to configured values for bot %s: %s",
            getattr(bot, "id", None), exc,
        )
        return None
    if group is None or not getattr(group, "enabled", True):
        return None
    # Strict True, matching the pass driver's `.is_(True)` query: the
    # column is a real Boolean, and anything else (a stub/mock group in
    # unrelated tests, a truthy non-bool) is NOT a flagged group — the
    # fail-closed path below must only trigger for genuine participants.
    if getattr(group, "deal_exchange_enabled", False) is not True:
        return None
    try:
        participant = Participant(
            bot_id=bot.id,
            target_pct=Fraction(str(float(bot.bot_rebalancer_target_pct))),
            max_deals=get_configured_max_concurrent_deals(bot.strategy_config or {}),
            open_deals=0,  # open counts do not affect the slot derivation
        )
    except Exception as exc:
        # Participant construction reads the bot's own config columns,
        # not the ledger: a bot whose config cannot be parsed is a
        # pre-existing data problem, handled fail-soft as before. Only
        # the ledger load/derivation below fails closed.
        logger.warning(
            "Deal-exchange resolver fell back to configured values for bot %s: %s",
            getattr(bot, "id", None), exc,
        )
        return None
    try:
        events = await load_exchange_events(db, bot.account_id, group.id)
        return derive_state(events, [participant])[bot.id]
    except Exception as exc:
        raise _LedgerReadFailed(str(exc)) from exc


async def load_bot_derived_state(db, bot) -> Optional[DerivedState]:
    """The bot's derived exchange state, or None when it does not participate.

    None covers every non-participant case (flag off, no group, excluded
    strategy, rebalancer off / zero target): callers treat None as "no
    exchange effect" and fall back to configured values. The derivation
    is fed ONLY this bot as a participant — derive_state accumulates net
    slots from every ledger event regardless of the participant list, so
    the bot's own net is exact without loading the group's other bots.

    A flagged-group ledger failure also returns None here (the overweight
    gates that read through this helper keep their pre-existing soft
    behavior); the COUNTING path (``effective_counting_max``) is the one
    that fails closed on that failure — see its docstring.
    """
    try:
        return await _load_state(db, bot)
    except _LedgerReadFailed as exc:
        logger.warning(
            "Deal-exchange resolver fell back to configured values for bot %s: %s",
            getattr(bot, "id", None), exc,
        )
        return None


async def effective_counting_max(db, bot, configured_max: int) -> int:
    """Effective max deals FOR COUNTING: configured + net borrowed slots.

    Returns ``configured_max`` unchanged for every non-participant case.
    A lender's net is negative, so its counting max drops by the slots it
    surrendered; a borrower's rises by the slots it holds. Floored at 0
    (a bot that lent every slot admits nothing new until a give-back).

    FAIL-CLOSED on a flagged-group ledger failure (coordinator decision,
    GPT review fix 2 — this REVERSES Step 1c's fail-soft-to-configured
    reading): if the bot is in a deal_exchange_enabled group and the
    ledger load/derivation raises, return 0 and log at ERROR. Failing
    soft to the configured max would resurrect a lender's lent slots and
    over-admit; 0 pauses new admissions only — open deals and sizing
    (which never reads here) are untouched. Bots not in flagged groups
    never consult the ledger and are unaffected.
    """
    try:
        state = await _load_state(db, bot)
    except _LedgerReadFailed as exc:
        logger.error(
            "Deal-exchange counting FAIL-CLOSED for bot %s: ledger read "
            "failed for a deal_exchange_enabled group, returning 0: %s",
            getattr(bot, "id", None), exc,
        )
        return 0
    if state is None:
        return int(configured_max)
    return max(0, int(configured_max) + state.net_borrowed_slots)
