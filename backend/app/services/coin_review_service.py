"""
Weekly Coin Review Service

Uses AI API (Claude, Gemini, OpenAI, or Grok) to analyze tracked coins and update their status/reasons.
Runs as a background task inside the backend on a weekly schedule.
"""

import asyncio
from app.utils.timeutil import utcnow
import json
import logging
from typing import Dict, List, Any

from sqlalchemy import func, select

from app.config import settings
from app.database import async_session_maker as _default_session_maker, init_db
from app.models import Account, BlacklistedCoin, Settings
from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.services.delist_risk.prior_category import parse_prior_category, replace_trailing_prior
from app.encryption import decrypt_value, is_encrypted
from app.exchange_clients.factory import create_exchange_client, ExchangeClientConfig, CoinbaseCredentials

from app.services.settings_service import (
    VALID_AI_PROVIDERS,
    DEFAULT_AI_PROVIDER,
    AI_REVIEW_PROVIDER_KEY,
    get_ai_review_provider,
)

logger = logging.getLogger(__name__)

# Durable record of the last successful categorization run, shown on the
# Coin Categorization card (datetime + which AI ran it). Success-only: a
# failed run leaves the prior record (or nothing) in place.
COIN_REVIEW_LAST_COMPLETED_KEY = "coin_review_last_completed_at"
COIN_REVIEW_LAST_PROVIDER_KEY = "coin_review_last_provider"


async def get_ai_review_provider_from_db() -> str:
    """Get configured AI provider for coin review from database.

    Uses sync SQLAlchemy engine to avoid greenlet conflicts with FastAPI.
    """
    from sqlalchemy import text
    from app.database import get_sync_engine

    try:
        with get_sync_engine().connect() as conn:
            result = conn.execute(
                text("SELECT value FROM settings WHERE key = :key"),
                {"key": AI_REVIEW_PROVIDER_KEY}
            )
            row = result.fetchone()

        if row and row[0] and row[0].lower() in VALID_AI_PROVIDERS:
            return row[0].lower()
    except Exception:
        logger.warning("Failed to read AI review provider from DB, falling back to defaults", exc_info=True)

    # Fall back to config setting, then default
    config_provider = getattr(settings, 'system_ai_provider', '').lower()
    if config_provider in VALID_AI_PROVIDERS:
        return config_provider

    return DEFAULT_AI_PROVIDER


# Review history table would be nice but for now we'll just log
COIN_REVIEW_PROMPT = """You are a cryptocurrency analyst evaluating coins for a trading bot.

Analyze each coin and categorize it into one of FIVE categories:
- APPROVED: Legitimate projects with strong fundamentals, active development, clear utility
- BORDERLINE: Projects with concerns but not outright bad -
  declining relevance, slow development, etc.
- QUESTIONABLE: Projects with significant red flags -
  unclear utility, heavy selling pressure, overshadowed by competitors
- MEME: Meme coins and tokens with primarily community-driven value,
  high volatility, speculative (DOGE, SHIB, PEPE, WIF, etc.)
- BLACKLISTED: Projects with serious issues - SEC problems, abandoned, security vulnerabilities, scams, rugpulls

For each coin, provide:
1. A category (APPROVED, BORDERLINE, QUESTIONABLE, MEME, or BLACKLISTED)
2. A brief reason (max 60 chars) explaining the categorization

Consider factors like:
- Development activity and roadmap progress
- Regulatory status and legal issues
- Security history (hacks, 51% attacks)
- Real utility vs hype/meme status
- Market position vs competitors
- Team credibility and project longevity
- Tokenomics and unlock schedules

IMPORTANT: Categorize speculative-but-real meme coins as MEME (e.g. DOGE, SHIB, PEPE, WIF).
If a meme coin is ALSO a proven rugpull, abandoned, or dead project, categorize it as BLACKLISTED —
the meme origin does not protect it from being blacklisted.
Reserve BLACKLISTED for truly problematic projects (scams, abandoned, security issues, proven rugpulls).

Here are the coins to analyze (available on Coinbase across BTC, USD, and USDC markets):
{coins_list}

Respond with ONLY valid JSON in this exact format:
{{
  "ETH": {{"category": "APPROVED", "reason": "#2 crypto, massive ecosystem, DeFi foundation"}},
  "DOGE": {{"category": "MEME", "reason": "Original meme coin, community-driven"}},
  ...
}}

Include ALL coins from the list. Be concise but specific in reasons."""


async def get_coinbase_client_from_db(session_maker=None) -> CoinbaseClient:
    """Get Coinbase client from the first active CEX account in the database."""
    sm = session_maker or _default_session_maker
    async with sm() as session:
        # Only consider accounts that actually carry credentials -- this is a
        # global product-list fetch, so any credentialed CEX account works,
        # but an account row without a key can't build a client. Filtering
        # here (rather than just ordering by is_default) prevents picking a
        # default-but-credential-less account and failing, when a non-default
        # account with real credentials exists (prod regression: "AI Review"
        # 500'd with many default keyless accounts + one real non-default one).
        result = await session.execute(
            select(Account).where(
                Account.type == "cex",
                Account.is_active.is_(True),
                Account.api_key_name.isnot(None),
                Account.api_key_name != "",
                Account.api_private_key.isnot(None),
                Account.api_private_key != "",
            ).order_by(Account.is_default.desc(), Account.created_at)
            .limit(1)
        )
        account = result.scalar_one_or_none()

        if not account:
            raise RuntimeError("No Coinbase account configured with valid credentials")

        private_key = account.api_private_key
        if private_key and is_encrypted(private_key):
            private_key = decrypt_value(private_key)

        return create_exchange_client(ExchangeClientConfig(
            exchange_type="cex",
            coinbase=CoinbaseCredentials(
                key_name=account.api_key_name,
                private_key=private_key,
                account_id=account.id,  # scope cache/positions to this account
            ),
        ))


async def get_tracked_coins(session_maker=None) -> List[str]:
    """Get all unique coin symbols available on Coinbase across BTC, USD, USDC markets."""
    client = await get_coinbase_client_from_db(session_maker=session_maker)
    products = await client.list_products()

    symbols = set()
    quote_currencies = ["USD", "USDC", "BTC"]

    for product in products:
        product_id = product.get("product_id", "")
        status = product.get("status", "")

        # Only include online/active products
        if status != "online":
            continue

        # Only include USD, USDC, and BTC pairs
        for quote in quote_currencies:
            if product_id.endswith(f"-{quote}"):
                base = product.get("base_currency_id", "")
                # Skip BTC itself on BTC market
                if base != "BTC" or quote != "BTC":
                    symbols.add(base)
                break

    return sorted(symbols)


def _parse_ai_response(response_text: str) -> Dict[str, Dict[str, str]]:
    """Parse AI response, handling markdown code blocks."""
    response_text = response_text.strip()

    # Remove markdown if present
    if response_text.startswith("```"):
        response_text = response_text.split("```")[1]
        if response_text.startswith("json"):
            response_text = response_text[4:]
        response_text = response_text.strip()

    return json.loads(response_text)


async def _call_claude(prompt: str) -> str:
    """Call Claude API."""
    from anthropic import AsyncAnthropic

    api_key = settings.anthropic_api_key
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY not configured")

    client = AsyncAnthropic(api_key=api_key)
    response = await client.messages.create(
        model="claude-sonnet-4-5-20250929",
        max_tokens=8192,
        temperature=0,
        messages=[{"role": "user", "content": prompt}]
    )

    logger.info(f"  Claude tokens: {response.usage.input_tokens} in, {response.usage.output_tokens} out")
    return response.content[0].text


async def _call_openai(prompt: str) -> str:
    """Call OpenAI API."""
    from openai import AsyncOpenAI

    api_key = settings.openai_api_key
    if not api_key:
        raise ValueError("OPENAI_API_KEY not configured")

    client = AsyncOpenAI(api_key=api_key)
    response = await client.chat.completions.create(
        model="gpt-4o",
        max_tokens=8192,
        temperature=0,
        messages=[{"role": "user", "content": prompt}]
    )

    usage = response.usage
    if usage:
        logger.info(f"  OpenAI tokens: {usage.prompt_tokens} in, {usage.completion_tokens} out")
    return response.choices[0].message.content or ""


async def _call_gemini(prompt: str) -> str:
    """Call Google Gemini API."""
    from app.utils.gemini_client import GeminiModel

    api_key = settings.gemini_api_key
    if not api_key:
        raise ValueError("GEMINI_API_KEY not configured")

    model = GeminiModel(api_key, "gemini-2.0-flash")
    response = await asyncio.to_thread(
        model.generate_content,
        prompt,
        generation_config={"temperature": 0, "max_output_tokens": 8192},
    )

    return response.text


async def _call_grok(prompt: str) -> str:
    """Call x.AI Grok API (OpenAI-compatible)."""
    from openai import AsyncOpenAI

    api_key = settings.grok_api_key
    if not api_key:
        raise ValueError("GROK_API_KEY not configured")

    client = AsyncOpenAI(
        api_key=api_key,
        base_url="https://api.x.ai/v1"
    )
    response = await client.chat.completions.create(
        model="grok-3",
        max_tokens=8192,
        temperature=0,
        messages=[{"role": "user", "content": prompt}]
    )

    usage = response.usage
    if usage:
        logger.info(f"  Grok tokens: {usage.prompt_tokens} in, {usage.completion_tokens} out")
    return response.choices[0].message.content or ""


async def _call_muse(prompt: str) -> str:
    """Call Meta Muse API (OpenAI-compatible Model API at api.meta.ai).

    Key from the Meta developer console (dev.meta.ai → API keys); model
    overridable via MUSE_MODEL env. Same chat-completions shape as OpenAI.
    """
    from openai import AsyncOpenAI

    api_key = settings.muse_api_key
    if not api_key:
        raise ValueError("MUSE_API_KEY not configured")

    client = AsyncOpenAI(
        api_key=api_key,
        base_url="https://api.meta.ai/v1",
    )
    response = await client.chat.completions.create(
        model=settings.muse_model,
        max_tokens=8192,
        temperature=0,
        messages=[{"role": "user", "content": prompt}]
    )

    usage = response.usage
    if usage:
        logger.info(f"  Muse tokens: {usage.prompt_tokens} in, {usage.completion_tokens} out")
    return response.choices[0].message.content or ""


async def _resolve_ai_call_func():
    """Resolve (provider_name, call_func) for the configured AI provider.
    Single source of truth for the provider dispatch."""
    provider = await get_ai_review_provider_from_db()
    provider_funcs = {
        "claude": _call_claude,
        "openai": _call_openai,
        "chatgpt": _call_openai,  # Alias
        "gemini": _call_gemini,
        "grok": _call_grok,
        "muse": _call_muse,
    }
    call_func = provider_funcs.get(provider)
    if not call_func:
        raise ValueError(f"Unknown AI provider: {provider}. Valid options: claude, openai, gemini, grok, muse")
    return provider, call_func


DELIST_REVIEW_PROMPT = """You are assessing whether cryptocurrencies are at risk of being DELISTED from \
Coinbase. Today is {as_of_date}. Each coin below already shows WEAK Coinbase liquidity/volume metrics \
(the trigger). Re-check each coin's FUNDAMENTALS and decide whether it is genuinely at risk of a \
Coinbase delisting. Check ALL of these axes, not just liquidity:

1. Fundamentals — development activity, roadmap progress, team, known problems, abandoned/dying signs.
2. Regulatory / compliance — SEC actions or lawsuits, sanctions exposure, privacy-coin crackdowns, \
securities-designation risk, or loss of licenses that would force an exchange to drop the asset.
3. Token migration / swap / redenomination — if the project migrated to a new ticker or contract \
(e.g. MATIC→POL, ANT→ARAGON-style swaps), the OLD ticker dies on purpose: that is "yes" for the old \
symbol even though the project itself is healthy. Say so in the reason.
4. Pair-level wind-down — the flag reasons may note restricted book modes, a sole remaining book, or \
an odd book status. A coin losing non-USD pairs while the USD book thins is further along the path \
than a coin with many healthy pairs.
5. ALREADY DELISTED — some coins below are flagged precisely because their USD book is GONE from \
the current catalog ("no longer listed on Coinbase"). Cross-check against delisting news you know \
(delisting announcements, completed removals, project-declared chain shutdowns or ticker migrations \
where the old symbol dies on purpose). A coin that has actually been delisted is worse than \
at-risk: say so with "delisted": "yes" even when "risk" would otherwise be moot.

Freshness rule: your training data has a knowledge cutoff and goes stale on listings news. The \
liquidity/book metrics beside each coin are CURRENT (as of {as_of_date}) — weigh them ABOVE your \
memory. If you are unsure about a coin's current status, say "no" rather than guessing "yes".

Coins (with the liquidity concern that flagged them):
{candidates_block}

Respond with ONLY valid JSON in this exact format:
{{
  "SYM": {{"risk": "yes", "delisted": "no", "reason": "abandoned repo, no updates 12mo, thin volume"}},
  "SYM2": {{"risk": "no", "delisted": "no", "reason": "healthy L2, active dev; volume dip looks temporary"}},
  "SYM3": {{"risk": "yes", "delisted": "yes", "reason": "delisting completed Jan 2026, per announcement"}}
}}
- "risk": "yes" if genuinely at delist risk (weak fundamentals confirming the liquidity concern);
  "no" if fundamentally healthy despite thin recent volume.
- "delisted": "yes" ONLY if the coin has actually been delisted from Coinbase already
  (catalog absence confirmed by news of a completed removal/migration/shutdown); else "no".
  When unsure, "no" — an unconfirmed guess must never blacklist a tradeable coin.
- reason: max 70 chars. Include ALL coins from the list."""


async def ai_review_delist_candidates(candidates: Dict[str, List[str]]) -> Dict[str, Dict[str, object]]:
    """AI fundamentals re-review of metric-flagged delist candidates.

    candidates: {SYM: [metric reason strings]}. Only call with metric-flagged
    coins (AI cost). Returns {SYM: {"risk": bool, "reason": str}}. Empty in →
    empty out (no AI call).
    """
    if not candidates:
        return {}
    _, call_func = await _resolve_ai_call_func()
    block = "\n".join(f"- {sym}: {'; '.join(reasons)}" for sym, reasons in candidates.items())
    prompt = DELIST_REVIEW_PROMPT.format(
        candidates_block=block,
        as_of_date=utcnow().date().isoformat(),
    )
    response_text = await call_func(prompt)
    raw = _parse_ai_response(response_text)
    out: Dict[str, Dict[str, object]] = {}
    for sym, v in raw.items():
        risk = str(v.get("risk", "")).strip().lower() in ("yes", "true", "1")
        # Absent "delisted" defaults to False: an old/cached response shape
        # must never blacklist a tradeable coin.
        delisted = str(v.get("delisted", "")).strip().lower() in ("yes", "true", "1")
        out[sym.upper()] = {"risk": risk, "delisted": delisted, "reason": str(v.get("reason", ""))[:70]}
    return out


async def call_ai_for_review(coins: List[str], batch_size: int = 50) -> Dict[str, Dict[str, str]]:
    """Call configured AI provider to analyze coins in batches."""
    provider, call_func = await _resolve_ai_call_func()
    logger.info(f"Using AI provider: {provider}")
    all_analysis = {}

    # Process in batches
    total_batches = (len(coins) + batch_size - 1) // batch_size
    logger.info(f"Processing {len(coins)} coins in {total_batches} batches of {batch_size}...")

    for i in range(0, len(coins), batch_size):
        batch = coins[i:i + batch_size]
        batch_num = (i // batch_size) + 1

        coins_list = ", ".join(batch)
        prompt = COIN_REVIEW_PROMPT.format(coins_list=coins_list)

        logger.info(f"Batch {batch_num}/{total_batches}: Reviewing {len(batch)} coins...")

        response_text = await call_func(prompt)
        batch_analysis = _parse_ai_response(response_text)
        all_analysis.update(batch_analysis)

        logger.info(f"  Batch {batch_num}: Got {len(batch_analysis)} results")

        # Small delay between batches to avoid rate limits
        if i + batch_size < len(coins):
            await asyncio.sleep(1)

    logger.info(f"Total analysis: {len(all_analysis)} coins")
    return all_analysis


async def update_coin_statuses(analysis: Dict[str, Dict[str, str]], session_maker=None) -> Dict[str, int]:
    """Update blacklisted_coins table with Claude's analysis."""
    sm = session_maker or _default_session_maker
    stats = {"added": 0, "updated": 0, "unchanged": 0, "prior_refreshed": 0}

    category_prefix = {
        "APPROVED": "[APPROVED]",
        "BORDERLINE": "[BORDERLINE]",
        "QUESTIONABLE": "[QUESTIONABLE]",
        "MEME": "[MEME]",
        "BLACKLISTED": "",  # No prefix for blacklisted
    }

    async with sm() as db:
        # Pre-fetch all existing global BlacklistedCoin entries in one query
        # instead of O(N) individual SELECT per symbol
        all_symbols = [s.upper() for s in analysis.keys()]
        prefetch_query = select(BlacklistedCoin).where(
            func.upper(BlacklistedCoin.symbol).in_(all_symbols),
            BlacklistedCoin.user_id.is_(None)
        )
        prefetch_result = await db.execute(prefetch_query)
        existing_by_symbol = {
            coin.symbol.upper(): coin for coin in prefetch_result.scalars().all()
        }

        for symbol, data in analysis.items():
            category = data.get("category", "BLACKLISTED").upper()
            if category not in category_prefix:
                # Fail closed: an invented/unknown label must never be stored
                # as unprefixed mystery text (downstream readers treat that
                # as a human note). Unknown = do not trade.
                logger.warning(f"Unknown AI category '{category}' for {symbol}; storing as BLACKLISTED")
                category = "BLACKLISTED"
            reason = data.get("reason", "No reason provided")

            # Build full reason with prefix
            prefix = category_prefix.get(category, "")
            full_reason = f"{prefix} {reason}".strip() if prefix else reason

            existing = existing_by_symbol.get(symbol.upper())

            # Precedence: DELIST_RISK is auto-managed by the delist classifier
            # (liquidity risk). The general fundamentals review must not clobber
            # it — leave it for the classifier to clear when the coin recovers.
            # BLACKLISTED is also protected — a human manually blacklisted a coin
            # (rugpull, scam, delisting announced, etc.) and the AI review must
            # never downgrade it to a lesser category. (Regression: OMNI was
            # manually blacklisted, then the weekly AI review re-categorized it
            # as APPROVED, overwriting the blacklist.)
            if existing and (existing.reason or "").startswith("[DELIST_RISK]"):
                # Only the stored prior ('(was X)') is refreshed so a recovery
                # restores the freshly reviewed label. Blacklisting stays a
                # human/classifier decision, never a prior.
                if category != "BLACKLISTED":
                    refreshed = replace_trailing_prior(existing.reason, category)
                    if (refreshed is not None and refreshed != existing.reason
                            and parse_prior_category(existing.reason) != "NONE"):
                        existing.reason = refreshed
                        stats["prior_refreshed"] += 1
                        logger.info(f"  Refreshed delist-risk prior for {symbol}: {category}")
                        continue
                stats["unchanged"] += 1
                continue

            if existing and (existing.reason or "").startswith("[BLACKLISTED]"):
                stats["unchanged"] += 1
                continue

            # A NULL reason is also a human blacklist — the UI stores null when
            # a user blacklists a coin with no reason text (BlacklistManager
            # changeCoinCategory: newCategory === 'BLACKLISTED' && !reason
            # → null). The AI review must not overwrite these either.
            if existing and not existing.reason:
                stats["unchanged"] += 1
                continue

            if existing:
                if existing.reason != full_reason:
                    existing.reason = full_reason
                    stats["updated"] += 1
                    logger.info(f"  Updated {symbol}: {full_reason}")
                else:
                    stats["unchanged"] += 1
            else:
                # Create global entry (user_id=None)
                entry = BlacklistedCoin(symbol=symbol.upper(), reason=full_reason, user_id=None)
                db.add(entry)
                stats["added"] += 1
                logger.info(f"  Added {symbol}: {full_reason}")

        await db.commit()

    return stats


async def run_coin_review_once(session_maker=None):
    """
    Run a coin review if enough time has passed since the last one.
    Called by APScheduler every 7 days.
    Skips if a review ran within the last 6 days (guards against duplicate runs
    after a restart).
    """
    try:
        last_review = await _get_last_review_timestamp(session_maker=session_maker)
        if last_review:
            age_seconds = (utcnow() - last_review).total_seconds()
            if age_seconds < 6 * 24 * 3600:  # < 6 days
                logger.info(
                    f"Coin review: last ran {age_seconds / 3600:.0f}h ago, skipping"
                )
                return

        logger.info("Coin review: starting weekly review")
        result = await run_weekly_review(session_maker=session_maker)
        if result["status"] == "success":
            logger.info(
                f"Coin review complete: {result['coins_analyzed']} coins, "
                f"{result['categories']}"
            )
        else:
            logger.warning(
                f"Coin review finished with status: {result['status']} — "
                f"{result.get('message', '')}"
            )
    except Exception as e:
        logger.error(f"Coin review error: {e}", exc_info=True)


async def _get_last_review_timestamp(session_maker=None):
    """Get the timestamp of the most recent global coin review entry."""
    sm = session_maker or _default_session_maker
    try:
        async with sm() as db:
            result = await db.execute(
                select(BlacklistedCoin.created_at)
                .where(BlacklistedCoin.user_id.is_(None))
                .order_by(BlacklistedCoin.created_at.desc())
                .limit(1)
            )
            row = result.scalar_one_or_none()
            return row
    except Exception:
        logger.warning("Failed to query last review timestamp, assuming no prior reviews", exc_info=True)
        return None


async def _record_review_completion(db, provider: str, completed_at) -> None:
    """Upsert the last-success record (never raises — bookkeeping only)."""
    for key, value, vtype in (
        (COIN_REVIEW_LAST_COMPLETED_KEY, completed_at.isoformat(), "datetime"),
        (COIN_REVIEW_LAST_PROVIDER_KEY, provider, "string"),
    ):
        result = await db.execute(select(Settings).where(Settings.key == key))
        row = result.scalars().first()
        if row is None:
            db.add(Settings(key=key, value=value, value_type=vtype))
        else:
            row.value = value
            row.value_type = vtype


async def run_weekly_review(standalone: bool = False, session_maker=None) -> Dict[str, Any]:
    """
    Main entry point for weekly coin review.

    Args:
        standalone: If True, initializes the DB (for CLI usage).
                    When called from the backend scheduler, DB is already init'd.

    Returns dict with review results.
    """
    start_time = utcnow()
    logger.info("=" * 60)
    logger.info(f"Starting weekly coin review at {start_time.isoformat()}")
    logger.info("=" * 60)

    try:
        if standalone:
            await init_db()

        # Get tracked coins
        coins = await get_tracked_coins(session_maker=session_maker)
        logger.info(f"Found {len(coins)} tracked coins: {', '.join(coins)}")

        if not coins:
            logger.warning("No tracked coins found!")
            return {"status": "error", "message": "No tracked coins found"}

        # Call AI provider for analysis
        analysis = await call_ai_for_review(coins)
        logger.info(f"Received analysis for {len(analysis)} coins")

        # Update database
        stats = await update_coin_statuses(analysis, session_maker=session_maker)

        # Summary
        end_time = utcnow()
        duration = (end_time - start_time).total_seconds()

        # Count by category
        category_counts = {"APPROVED": 0, "BORDERLINE": 0, "QUESTIONABLE": 0, "MEME": 0, "BLACKLISTED": 0}
        for symbol, data in analysis.items():
            category = data.get("category", "BLACKLISTED").upper()
            if category in category_counts:
                category_counts[category] += 1

        logger.info("=" * 60)
        logger.info("Weekly Coin Review Complete!")
        logger.info(f"  Duration: {duration:.1f}s")
        logger.info(f"  Coins analyzed: {len(analysis)}")
        logger.info(f"  Added: {stats['added']}, Updated: {stats['updated']}, Unchanged: {stats['unchanged']}")
        logger.info(f"  Categories: {category_counts}")
        logger.info("=" * 60)

        # Durable last-success record for the UI card. Bookkeeping only —
        # never fail a good review over it.
        try:
            sm = session_maker or _default_session_maker
            async with sm() as db:
                provider = await get_ai_review_provider(db)
                await _record_review_completion(db, provider, end_time)
                await db.commit()
        except Exception:
            logger.warning("Coin review: could not record completion", exc_info=True)

        return {
            "status": "success",
            "timestamp": end_time.isoformat(),
            "duration_seconds": duration,
            "coins_analyzed": len(analysis),
            "stats": stats,
            "categories": category_counts,
            "analysis": analysis,
        }

    except Exception as e:
        logger.error(f"Weekly coin review failed: {e}", exc_info=True)
        return {
            "status": "error",
            "message": str(e),
            "timestamp": utcnow().isoformat(),
        }


# CLI entry point
if __name__ == "__main__":
    import sys

    # Set up logging for CLI
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)]
    )

    result = asyncio.run(run_weekly_review(standalone=True))

    if result["status"] == "error":
        print(f"\nError: {result.get('message', 'Unknown error')}")
        sys.exit(1)
    else:
        print(f"\nReview complete! Categories: {result['categories']}")
        sys.exit(0)
