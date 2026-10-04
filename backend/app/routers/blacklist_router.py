"""
Blacklist Router

Handles coin blacklist management:
- List all blacklisted coins
- Add coins to blacklist
- Remove coins from blacklist
- Update blacklist entry reasons
- Category trading settings (which categories can trade)
"""

import json
import logging
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import BlacklistedCoin, Settings, User, Account, AccountMembership
from app.auth.dependencies import (
    get_current_user,
    require_permission,
    require_superuser,
    Perm,
)
from app.constants import VALID_CATEGORIES
from app.services.delist_risk.collapse_signals import COLLAPSE_BLOCK_SCORE
from app.services.delist_risk.collapse_store import get_collapse_risks
from app.services.coin_category_filter import category_from_reason, resolve_blacklist_entries
from app.services.settings_service import (
    ALLOWED_CATEGORIES_KEY,
    AI_REVIEW_PROVIDER_KEY,
    VALID_AI_PROVIDERS,
    get_allowed_categories,
    get_configured_ai_providers,
    get_ai_review_provider,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/blacklist", tags=["blacklist"])


# Pydantic schemas for blacklist operations
class BlacklistEntry(BaseModel):
    """Response model for a blacklisted coin"""

    id: int
    symbol: str
    reason: Optional[str] = None
    created_at: str
    is_global: bool = False  # True if this is an AI-generated global entry
    user_override_category: Optional[str] = None  # Non-null if current user has an override

    model_config = ConfigDict(from_attributes=True)


class BlacklistAddRequest(BaseModel):
    """Request model for adding coins to blacklist"""

    symbols: List[str]  # Can add multiple at once
    reason: Optional[str] = None  # Optional reason (same for all if bulk adding)


class BlacklistAddSingleRequest(BaseModel):
    """Request model for adding a single coin with specific reason"""

    symbol: str
    reason: Optional[str] = None


class BlacklistUpdateRequest(BaseModel):
    """Request model for updating a blacklist entry's reason"""

    reason: Optional[str] = None


# ============================================================================
# Category Trading Settings (MUST be before /{symbol} routes to avoid conflicts)
# ============================================================================

class UserOverrideRequest(BaseModel):
    """Request model for creating/updating a per-user category override"""
    category: str  # APPROVED, BORDERLINE, QUESTIONABLE, BLACKLISTED
    reason: Optional[str] = None


class UserOverrideResponse(BaseModel):
    """Response model for a user override"""
    symbol: str
    category: str
    reason: Optional[str] = None


class CategorySettingsRequest(BaseModel):
    """Request model for updating allowed categories"""
    allowed_categories: List[str]


class CategorySettingsResponse(BaseModel):
    """Response model for category settings"""
    allowed_categories: List[str]
    all_categories: List[str] = VALID_CATEGORIES


class CollapseRiskEntry(BaseModel):
    score: int
    signals: List[str]
    reasons: List[str]
    blocking: bool  # score >= block_score: no NEW deals for this coin


class CollapseRiskResponse(BaseModel):
    block_score: int
    coins: Dict[str, CollapseRiskEntry]


@router.get("/collapse-risk", response_model=CollapseRiskResponse)
async def get_collapse_risk(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Daily per-coin collapse-risk scores (flagged coins only; empty when stale)."""
    risks = await get_collapse_risks(db)
    return CollapseRiskResponse(
        block_score=COLLAPSE_BLOCK_SCORE,
        coins={s: CollapseRiskEntry(score=r.score, signals=r.signals, reasons=r.reasons, blocking=r.blocking)
               for s, r in risks.items()},
    )


@router.get("/categories", response_model=CategorySettingsResponse)
async def get_category_settings(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Get current category trading settings.

    Returns which categories are allowed to open new positions.
    """
    allowed = await get_allowed_categories(db)

    return CategorySettingsResponse(
        allowed_categories=allowed,
        all_categories=VALID_CATEGORIES,
    )


@router.put("/categories", response_model=CategorySettingsResponse)
async def update_category_settings(
    request: CategorySettingsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_superuser),
):
    """
    Update which categories are allowed to trade. Superuser only — this writes a
    global `Settings` row that affects every user on the instance.

    Categories: APPROVED, BORDERLINE, QUESTIONABLE, BLACKLISTED
    """
    # Validate categories
    invalid = [c for c in request.allowed_categories if c.upper() not in VALID_CATEGORIES]
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid categories: {invalid}. Valid: {VALID_CATEGORIES}"
        )

    # Normalize to uppercase
    allowed = [c.upper() for c in request.allowed_categories]

    # Update or create setting
    query = select(Settings).where(Settings.key == ALLOWED_CATEGORIES_KEY)
    result = await db.execute(query)
    setting = result.scalars().first()

    if setting:
        setting.value = json.dumps(allowed)
        setting.value_type = "json"
    else:
        setting = Settings(
            key=ALLOWED_CATEGORIES_KEY,
            value=json.dumps(allowed),
            value_type="json",
            description="Categories of coins allowed to open new positions"
        )
        db.add(setting)

    await db.commit()

    logger.info(f"Updated allowed coin categories: {allowed}")

    return CategorySettingsResponse(
        allowed_categories=allowed,
        all_categories=VALID_CATEGORIES,
    )


# ============================================================================
# AI Provider Settings for Coin Review
# ============================================================================

class AIProviderSettingsRequest(BaseModel):
    """Request model for updating AI review provider"""
    provider: str


async def _last_review_info(db: AsyncSession) -> Dict[str, Optional[str]]:
    """Last successful categorization run (time + AI) for the UI card."""
    from app.services.coin_review_service import (
        COIN_REVIEW_LAST_COMPLETED_KEY,
        COIN_REVIEW_LAST_PROVIDER_KEY,
    )
    out: Dict[str, Optional[str]] = {"last_run_at": None, "last_run_provider": None}
    try:
        for key, field in (
            (COIN_REVIEW_LAST_COMPLETED_KEY, "last_run_at"),
            (COIN_REVIEW_LAST_PROVIDER_KEY, "last_run_provider"),
        ):
            result = await db.execute(select(Settings).where(Settings.key == key))
            row = result.scalars().first()
            if row and row.value:
                out[field] = row.value
    except Exception:
        logger.warning("Failed to read last review info", exc_info=True)
    return out


class AIProviderSettingsResponse(BaseModel):
    """Response model for AI provider settings"""
    provider: str
    available_providers: List[str] = VALID_AI_PROVIDERS
    last_run_at: Optional[str] = None
    last_run_provider: Optional[str] = None


@router.get("/ai-provider", response_model=AIProviderSettingsResponse)
async def get_ai_provider_setting(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Get current AI provider for coin review.

    Returns which AI provider will be used for the AI coin review feature.
    Only returns providers that have API keys configured.
    """
    configured_providers = get_configured_ai_providers()
    provider = await get_ai_review_provider(db)

    # If current provider isn't configured, default to first configured one
    if provider not in configured_providers and configured_providers:
        provider = configured_providers[0]

    return AIProviderSettingsResponse(
        provider=provider,
        available_providers=configured_providers,
        **await _last_review_info(db),
    )


@router.put("/ai-provider", response_model=AIProviderSettingsResponse)
async def update_ai_provider_setting(
    request: AIProviderSettingsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_superuser),
):
    """
    Update which AI provider to use for coin review. Superuser only — this writes
    a global `Settings` row shared by every user on the instance.

    Only providers with configured API keys are available.
    """
    configured_providers = get_configured_ai_providers()

    # Validate provider is configured
    provider = request.provider.lower()
    if provider not in configured_providers:
        raise HTTPException(
            status_code=400,
            detail=f"Provider '{provider}' is not configured. Available: {configured_providers}"
        )

    # Update or create setting
    query = select(Settings).where(Settings.key == AI_REVIEW_PROVIDER_KEY)
    result = await db.execute(query)
    setting = result.scalars().first()

    if setting:
        setting.value = provider
        setting.value_type = "string"
    else:
        setting = Settings(
            key=AI_REVIEW_PROVIDER_KEY,
            value=provider,
            value_type="string",
            description="AI provider for coin review (claude, openai, gemini, grok, muse)"
        )
        db.add(setting)

    await db.commit()

    logger.info(f"Updated AI review provider: {provider}")

    return AIProviderSettingsResponse(
        provider=provider,
        available_providers=configured_providers,
        **await _last_review_info(db),
    )


# ============================================================================
# Per-User Category Overrides
# ============================================================================


@router.get("/overrides/", response_model=List[UserOverrideResponse])
async def list_user_overrides(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all category overrides for the current user."""
    query = select(BlacklistedCoin).where(
        BlacklistedCoin.user_id == current_user.id
    ).order_by(BlacklistedCoin.symbol)
    result = await db.execute(query)
    overrides = result.scalars().all()

    return [
        UserOverrideResponse(
            symbol=o.symbol,
            category=category_from_reason(o.reason),
            reason=o.reason.split("] ", 1)[1] if o.reason and "] " in o.reason else o.reason,
        )
        for o in overrides
    ]


@router.put("/overrides/{symbol}", response_model=UserOverrideResponse)
async def set_user_override(
    symbol: str,
    request: UserOverrideRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    """Create or update a per-user category override for a coin."""
    normalized_symbol = symbol.upper().strip()
    if not normalized_symbol:
        raise HTTPException(status_code=400, detail="Symbol cannot be empty")

    category = request.category.upper()
    if category not in VALID_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid category: {category}. Valid: {VALID_CATEGORIES}",
        )

    # Build reason with category prefix
    reason_text = request.reason or "User override"
    full_reason = f"[{category}] {reason_text}"

    # Check for existing user override
    query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == normalized_symbol,
        BlacklistedCoin.user_id == current_user.id,
    )
    result = await db.execute(query)
    existing = result.scalars().first()

    if existing:
        existing.reason = full_reason
    else:
        entry = BlacklistedCoin(
            symbol=normalized_symbol,
            reason=full_reason,
            user_id=current_user.id,
        )
        db.add(entry)

    await db.commit()
    logger.info(f"User {current_user.id} set override for {normalized_symbol}: {category}")

    return UserOverrideResponse(
        symbol=normalized_symbol,
        category=category,
        reason=reason_text,
    )


@router.delete("/overrides/{symbol}")
async def remove_user_override(
    symbol: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    """Remove a per-user category override (revert to global category)."""
    normalized_symbol = symbol.upper().strip()

    query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == normalized_symbol,
        BlacklistedCoin.user_id == current_user.id,
    )
    result = await db.execute(query)
    entry = result.scalars().first()

    if not entry:
        raise HTTPException(status_code=404, detail=f"No override found for {normalized_symbol}")

    await db.delete(entry)
    await db.commit()
    logger.info(f"User {current_user.id} removed override for {normalized_symbol}")

    return {"message": f"Override removed for {normalized_symbol}, reverted to global category"}


# ============================================================================
# Blacklist CRUD Operations
# ============================================================================

@router.get("/", response_model=List[BlacklistEntry])
async def list_blacklisted_coins(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    account_id: Optional[int] = Query(None, description="Show a shared account owner's overrides instead of your own"),
):
    """
    Get all coin categorizations.

    Returns global AI-generated entries (visible to all users).
    Includes user_override_category if the current user (or a shared account's owner) has an override.

    Pass account_id to see the overrides belonging to a shared account's owner.
    The current user must be a member of that account.
    """
    from sqlalchemy import or_

    # Determine whose overrides to show
    override_user_id = current_user.id

    if account_id is not None:
        # Verify caller has membership to this account (owner OR member)
        account_result = await db.execute(select(Account).where(Account.id == account_id))
        account = account_result.scalars().first()
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        if account.user_id == current_user.id:
            # Caller is the owner — show their own overrides (no change)
            pass
        else:
            # Must be a member
            membership_result = await db.execute(
                select(AccountMembership).where(
                    AccountMembership.account_id == account_id,
                    AccountMembership.user_id == current_user.id,
                )
            )
            membership = membership_result.scalars().first()
            if not membership or membership.is_expired:
                # 404 (not 403) so a non-member can't confirm the account exists.
                raise HTTPException(status_code=404, detail="Account not found")
            # Show the account owner's overrides
            override_user_id = account.user_id

    # Fetch global entries + target user's overrides in a single query
    result = await db.execute(
        select(BlacklistedCoin).where(
            or_(BlacklistedCoin.user_id.is_(None), BlacklistedCoin.user_id == override_user_id)
        ).order_by(BlacklistedCoin.symbol)
    )
    all_coins = result.scalars().all()
    coins = [c for c in all_coins if c.user_id is None]
    user_overrides = {c.symbol: category_from_reason(c.reason) for c in all_coins if c.user_id is not None}

    return [
        BlacklistEntry(
            id=coin.id,
            symbol=coin.symbol,
            reason=coin.reason,
            created_at=coin.created_at.isoformat() if coin.created_at else "",
            is_global=True,
            user_override_category=user_overrides.get(coin.symbol),
        )
        for coin in coins
    ]


@router.post("/", response_model=List[BlacklistEntry], status_code=201)
async def add_to_blacklist(
    request: BlacklistAddRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BLACKLIST_WRITE))
):
    """
    Add one or more coins to the global categorization list.

    Admin only - regular users cannot modify coin categories.
    """
    added_entries = []

    for symbol in request.symbols:
        # Normalize symbol to uppercase
        normalized_symbol = symbol.upper().strip()

        if not normalized_symbol:
            continue

        # Check if already exists in global entries
        existing_query = select(BlacklistedCoin).where(
            BlacklistedCoin.symbol == normalized_symbol,
            BlacklistedCoin.user_id.is_(None)
        )
        existing_result = await db.execute(existing_query)
        if existing_result.scalars().first():
            logger.info(f"Symbol {normalized_symbol} already categorized, skipping")
            continue

        # Add to global categorization (user_id = None)
        entry = BlacklistedCoin(
            symbol=normalized_symbol,
            reason=request.reason,
            user_id=None  # Global entry
        )
        db.add(entry)
        await db.flush()  # Get the ID without committing

        added_entries.append(
            BlacklistEntry(
                id=entry.id,
                symbol=entry.symbol,
                reason=entry.reason,
                created_at=entry.created_at.isoformat() if entry.created_at else "",
                is_global=True,
            )
        )
        logger.info(f"Added {normalized_symbol} to categorization: {request.reason}")

    await db.commit()

    return added_entries


@router.post("/single", response_model=BlacklistEntry, status_code=201)
async def add_single_to_blacklist(
    request: BlacklistAddSingleRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BLACKLIST_WRITE))
):
    """
    Add a single coin to the global categorization with its own reason.

    Admin only - regular users cannot modify coin categories.
    """
    # Normalize symbol to uppercase
    normalized_symbol = request.symbol.upper().strip()

    if not normalized_symbol:
        raise HTTPException(status_code=400, detail="Symbol cannot be empty")

    # Check if already exists in global entries
    existing_query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == normalized_symbol,
        BlacklistedCoin.user_id.is_(None)
    )
    existing_result = await db.execute(existing_query)
    if existing_result.scalars().first():
        raise HTTPException(status_code=409, detail=f"{normalized_symbol} is already categorized")

    # Add to global categorization (user_id = None)
    entry = BlacklistedCoin(
        symbol=normalized_symbol,
        reason=request.reason,
        user_id=None  # Global entry
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)

    logger.info(f"Added {normalized_symbol} to categorization: {request.reason}")

    return BlacklistEntry(
        id=entry.id,
        symbol=entry.symbol,
        reason=entry.reason,
        created_at=entry.created_at.isoformat() if entry.created_at else "",
        is_global=True,
    )


@router.delete("/{symbol}")
async def remove_from_blacklist(
    symbol: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BLACKLIST_WRITE))
):
    """
    Remove a coin from the global categorization list.

    Admin only - regular users cannot modify coin categories.
    """
    normalized_symbol = symbol.upper().strip()

    # Only look at global entries (user_id IS NULL)
    query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == normalized_symbol,
        BlacklistedCoin.user_id.is_(None)
    )
    result = await db.execute(query)
    entry = result.scalars().first()

    if not entry:
        raise HTTPException(status_code=404, detail=f"{normalized_symbol} is not categorized")

    await db.delete(entry)
    await db.commit()

    logger.info(f"Removed {normalized_symbol} from categorization")

    return {"message": f"{normalized_symbol} removed from categorization"}


@router.put("/{symbol}", response_model=BlacklistEntry)
async def update_blacklist_reason(
    symbol: str,
    request: BlacklistUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BLACKLIST_WRITE))
):
    """
    Update the category/reason for a coin.

    Admin only - regular users cannot modify coin categories.
    """
    normalized_symbol = symbol.upper().strip()

    # Only look at global entries (user_id IS NULL)
    query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == normalized_symbol,
        BlacklistedCoin.user_id.is_(None)
    )
    result = await db.execute(query)
    entry = result.scalars().first()

    if not entry:
        raise HTTPException(status_code=404, detail=f"{normalized_symbol} is not categorized")

    new_reason = request.reason
    if new_reason and not any(
        new_reason.startswith(f"[{cat}]") for cat in VALID_CATEGORIES
    ):
        # Free-text edit with no category prefix: keep the row's existing
        # category (weekly review + delist classifier key off the prefix;
        # dropping it would silently convert a categorized row — or a
        # DELIST_RISK restore chain — into a human note).
        existing_cat = category_from_reason(entry.reason)
        new_reason = f"[{existing_cat}] {new_reason}".strip()
    entry.reason = new_reason
    await db.commit()
    await db.refresh(entry)

    logger.info(f"Updated category for {normalized_symbol}: {request.reason}")

    return BlacklistEntry(
        id=entry.id,
        symbol=entry.symbol,
        reason=entry.reason,
        created_at=entry.created_at.isoformat() if entry.created_at else "",
        is_global=True,
    )


@router.get("/check/{symbol}")
async def check_if_blacklisted(
    symbol: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Check if a specific coin is categorized and get its category.

    Returns the global AI-generated categorization for the coin.
    """
    normalized_symbol = symbol.upper().strip()

    # Global entries (user_id IS NULL), resolved like every other consumer:
    # exchange-scoped (default view: coinbase), explicit precedence.
    query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == normalized_symbol,
        BlacklistedCoin.user_id.is_(None)
    )
    result = await db.execute(query)
    entry = resolve_blacklist_entries(result.scalars().all(), "coinbase").get(normalized_symbol)
    category = category_from_reason(entry.reason) if entry is not None else None

    return {
        "symbol": normalized_symbol,
        "is_categorized": entry is not None,
        "category": category,
        "reason": entry.reason if entry else None,
    }


@router.post("/ai-review")
async def trigger_ai_review(
    current_user: User = Depends(require_permission(Perm.BLACKLIST_WRITE))
):
    """
    Trigger an AI-powered review of all tracked coins.

    Admin only - uses configured AI provider to analyze each coin
    and update global categorizations.
    """
    from app.services.coin_review_service import run_weekly_review

    logger.info(f"Manual AI coin review triggered by admin user {current_user.email}")
    result = await run_weekly_review()

    if result["status"] == "error":
        raise HTTPException(status_code=500, detail=result.get("message", "Review failed"))

    return result
