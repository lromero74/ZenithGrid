"""Q3 force-compliance: align participant bots' stored percentages with
their configured rebalancer targets (deal-exchange Step 2).

Design of record: docs/planning/deal-exchange-rebalancing/DECISIONS.md
Q3 (rulings win over SYNTHESIS.md where they diverge).

THE PRESCRIBED VALUE. For each participant bot the prescribed value is
the bot's OWN configured group target, ``bot_rebalancer_target_pct`` —
the slider value the new system treats as the bot's setting:

- SYNTHESIS §1: "Each bot in a rebalancing group keeps its
  user-configured allocation % (p_i, the rebalancer slider value)...
  Both are read-only to the exchange."
- SYNTHESIS §10 Q3 names the mechanism "reset-to-target per bot".
- DECISIONS Q3: forced compliance means "set the bots to what the new
  setting would be instead of trusting values the old rebalancer may
  have written" — the untrusted value is ``budget_percentage``, which
  the old adaptive pass overwrote with its computed effective % (the
  pollution Step 0 stopped). The target was never the pass's output.

The EQUAL-SHARE reset in Q3 is the OWNER APPLICATION of this mechanism
to Louis's own bots, not a different prescribed value: QUEUE item 12
records that his Paper Trading group's "configured targets were
already the equal share — the inequality lived entirely in the
engine-rewritten budget_percentage". Applying this mechanism to his
account therefore produces equal shares, because that is what his
targets already say. The mechanism deliberately does NOT recompute an
equal split of ``max_total_pct`` for an arbitrary account: DECISIONS Q3
preserves individual control going forward and unequal shares remain
allowed, so erasing a user's configured unequal targets would
contradict the ruling.

WHAT IT WRITES (apply mode only). For every participant bot of every
rebalancer group in the account: ``bot_rebalancer_target_pct`` is set
to the prescribed value (by construction the value already stored —
the assignment makes the both-fields compliance explicit) AND
``Bot.budget_percentage`` is set to that same value. This second write
is the ONE sanctioned exception to Step 0's "the pass never writes
budget_percentage": that rule binds background passes; this is a
deliberate, operator-invoked compliance action, the programmatic form
of the user-initiated writes that were always allowed.

PARTICIPANTS follow the codebase's existing definition (the exchange
pass, the adaptive pass, soft-block weights): bots of THIS account
with ``bot_rebalancer_enabled`` and a target > 0, whose strategy is
not an excluded type (grid / bull-flag, synthesis §9), and whose quote
currency has a group row in this account. Bots in other accounts,
rebalancer-disabled bots, excluded strategies, target-0 bots, and bots
whose currency has no group row are never read for writing and never
appear in the report. ``is_active`` and configured max-deals are
exchange-eligibility concerns, not membership: a paused participant's
polluted stored value is still pollution, so it is aligned too.

HARD RULES. Every query is scoped by ``account_id``. Open positions
are never touched — planes in flight (DECISIONS Q3): this changes
configuration only, and new deals go by the new hard numbers. The
deal-exchange ledger is never written: this is a config action, not an
exchange event. A second apply is a no-op reporting zero changes.

AUDIT. No repo admin-log table fits operator config actions, so the
audit record is a structured log line (one per run, listing each
changed bot's before/after) plus the returned report, which the CLI
entry point (scripts/force_rebalancer_compliance.py) prints in full.
"""

import logging
from typing import Any, Dict, List

from sqlalchemy import select

logger = logging.getLogger(__name__)

# Bot strategy types that never participate in the rebalancer
# (synthesis §9) — same exclusion as the deal-exchange pass.
_NON_PARTICIPANT_STRATEGIES = ("grid", "bull_flag")


async def force_rebalancer_compliance(
    db: Any, account_id: int, apply: bool = False
) -> Dict[str, Any]:
    """Bring one account's participant bots into Q3 compliance.

    With ``apply=False`` (the default) nothing is written: the report
    shows, per participant bot, the stored target/budget values and the
    prescribed values an apply run would set. With ``apply=True`` both
    fields are set to the prescribed value and committed, and the
    report is produced from the written values.

    Returns {"account_id", "applied", "participant_count",
    "changed_count", "changes": [per-bot before/after entries]}.
    Scoped strictly to ``account_id``.
    """
    from app.models import Bot, BotRebalancerGroup

    groups_q = await db.execute(
        select(BotRebalancerGroup).where(BotRebalancerGroup.account_id == account_id)
    )
    groups_by_currency = {g.base_currency: g for g in groups_q.scalars().all()}

    bots_q = await db.execute(
        select(Bot).where(
            Bot.account_id == account_id,
            Bot.bot_rebalancer_enabled.is_(True),
            Bot.bot_rebalancer_target_pct > 0,
        ).order_by(Bot.id)
    )
    participants: List[Any] = [
        bot for bot in bots_q.scalars().all()
        if getattr(bot, "strategy_type", None) not in _NON_PARTICIPANT_STRATEGIES
        and callable(getattr(bot, "get_quote_currency", None))
        and bot.get_quote_currency() in groups_by_currency
    ]

    changes: List[Dict[str, Any]] = []
    for bot in participants:
        currency = bot.get_quote_currency()
        prescribed = float(bot.bot_rebalancer_target_pct or 0.0)
        target_before = float(bot.bot_rebalancer_target_pct or 0.0)
        budget_before = float(bot.budget_percentage or 0.0)
        changed = target_before != prescribed or budget_before != prescribed
        if apply and changed:
            bot.bot_rebalancer_target_pct = prescribed
            bot.budget_percentage = prescribed
        changes.append({
            "bot_id": bot.id,
            "bot_name": bot.name,
            "group_id": groups_by_currency[currency].id,
            "base_currency": currency,
            "prescribed_pct": prescribed,
            "target_pct_before": target_before,
            "target_pct_after": prescribed,
            "budget_pct_before": budget_before,
            "budget_pct_after": prescribed,
            "changed": changed,
        })

    changed_entries = [entry for entry in changes if entry["changed"]]
    if apply and changed_entries:
        await db.commit()

    logger.info(
        "force_rebalancer_compliance account=%s applied=%s participants=%d changed=%d%s",
        account_id, apply, len(changes), len(changed_entries),
        "".join(
            f" [bot={entry['bot_id']} target {entry['target_pct_before']}->{entry['target_pct_after']}"
            f" budget {entry['budget_pct_before']}->{entry['budget_pct_after']}]"
            for entry in changed_entries
        ),
    )
    return {
        "account_id": account_id,
        "applied": bool(apply),
        "participant_count": len(changes),
        "changed_count": len(changed_entries),
        "changes": changes,
    }
