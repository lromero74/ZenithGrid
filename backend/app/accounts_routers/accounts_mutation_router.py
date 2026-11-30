"""
Accounts mutation API routes (POST/PUT/DELETE endpoints)

Write operations for trading accounts:
- Account creation, update, deletion
- Default account selection
- Settings updates (auto-buy, rebalance, dust sweep)
- Perps portfolio linking, dust sweep execution
"""

import logging
from app.utils.timeutil import utcnow
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.database import get_db
from app.encryption import decrypt_if_encrypted, encrypt_value, mask_api_key
from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.models import Account, Bot, User
from app.auth.dependencies import require_permission, Perm
from app.services.account.account_access import manager_account_ids
from app.services.account.account_service import (
    VALID_PROP_FIRMS,
    create_exchange_account,
    validate_prop_firm_config,
)
from app.services.exchange_service import (
    clear_exchange_client_cache,
    get_coinbase_for_account,
    get_exchange_client_for_account,
    validate_key_scope,
)
from app.auth.mfa_verification import verify_mfa

from app.schemas.accounts import (
    AccountCreate,
    AccountResponse,
    AccountUpdate,
    AutoBuySettings,
    AutoBuySettingsUpdate,
    DustSweepSettingsUpdate,
    RebalanceSettingsUpdate,
)
from app.services.account.account_cache import _TTL_REBALANCE_STATUS
from app.services.account.account_responses import RebalanceSettingsResponse, build_rebalance_settings_response
from app.services.rebalance import rebalance_monitor
from app.services.rebalance import rebalancer_gates

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/accounts", tags=["accounts"])

# Live-account key-scope gate: friends trading live must connect trade-only keys.
# The scope probe is Coinbase CDP-specific (key-permissions endpoint), so only
# coinbase CEX accounts are gated; other exchanges keep current behavior.
WITHDRAW_SCOPE_ERROR = (
    "This API key has withdrawal permission. For your safety, please generate a trade-only "
    "API key in Coinbase (View + Trade permissions, without Transfer) and connect that instead. "
    "Withdrawals are never enabled here — this app only trades."
)
UNVERIFIED_SCOPE_ERROR = (
    "Could not verify this API key's permissions. Please check the key and try again."
)


async def _reject_unless_trade_only(key_name: Optional[str], private_key: Optional[str]) -> None:
    """Reject live coinbase credentials unless the key proves trade-only.

    Builds a transient (uncached) client from the supplied plaintext credentials —
    nothing is persisted before the gate passes. Raises HTTPException 400 for
    withdraw-capable keys and for keys whose scope cannot be verified (fail-closed).
    Never logs key material.
    """
    if not key_name or not private_key:
        raise HTTPException(status_code=400, detail=UNVERIFIED_SCOPE_ERROR)
    probe = CoinbaseClient(key_name=key_name, private_key=private_key)
    scope = await validate_key_scope(probe)
    if scope == "withdraw_capable":
        raise HTTPException(status_code=400, detail=WITHDRAW_SCOPE_ERROR)
    if scope != "trade_only":
        raise HTTPException(status_code=400, detail=UNVERIFIED_SCOPE_ERROR)


# =============================================================================
# POST/PUT/DELETE Endpoints
# =============================================================================


@router.post("", response_model=AccountResponse)
async def create_account(
    account_data: AccountCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE))
):
    """
    Create a new account for the current user.

    For CEX accounts, provide exchange, api_key_name, and api_private_key.
    For DEX accounts, provide chain_id, wallet_address, and optionally rpc_url and wallet_private_key.
    """
    # Block non-privileged users from adding live exchange accounts
    if not current_user.is_superuser:
        user_groups = {g.name for g in (current_user.groups or [])}
        privileged = {"System Owners", "Administrators", "Traders"}
        if not user_groups & privileged:
            raise HTTPException(
                status_code=403,
                detail="live_accounts_restricted",
            )

    # Key-scope gate: accounts created here are live (paper accounts are created
    # via the signup flow, not this endpoint). Coinbase CEX keys must prove
    # trade-only before anything is persisted.
    if (
        account_data.type == "cex"
        and (account_data.exchange or "coinbase") == "coinbase"
        and account_data.api_key_name
        and account_data.api_private_key
    ):
        await _reject_unless_trade_only(account_data.api_key_name, account_data.api_private_key)

    try:
        account = await create_exchange_account(db, current_user, account_data)

        return AccountResponse(
            id=account.id,
            name=account.name,
            type=account.type,
            is_default=account.is_default,
            is_active=account.is_active,
            is_paper_trading=account.is_paper_trading or False,
            exchange=account.exchange,
            api_key_name=mask_api_key(account.api_key_name),
            chain_id=account.chain_id,
            wallet_address=account.wallet_address,
            rpc_url=account.rpc_url,
            wallet_type=account.wallet_type,
            perps_portfolio_uuid=account.perps_portfolio_uuid,
            default_leverage=account.default_leverage or 1,
            margin_type=account.margin_type or "CROSS",
            prop_firm=account.prop_firm,
            prop_daily_drawdown_pct=account.prop_daily_drawdown_pct,
            prop_total_drawdown_pct=account.prop_total_drawdown_pct,
            prop_initial_deposit=account.prop_initial_deposit,
            created_at=account.created_at,
            updated_at=account.updated_at,
            last_used_at=account.last_used_at,
            display_name=account.get_display_name(),
            short_address=account.get_short_address() if account.type == "dex" else None,
            bot_count=0
        )

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Error creating account: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.put("/{account_id}", response_model=AccountResponse)
async def update_account(
    account_id: int,
    account_data: AccountUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE))
):
    """Update an existing account."""
    try:
        # Get the account
        query = select(Account).where(Account.id == account_id, Account.user_id == current_user.id)
        result = await db.execute(query)
        account = result.scalar_one_or_none()

        if not account:
            raise HTTPException(status_code=404, detail=f"Account {account_id} not found")

        # Update fields that are provided
        update_data = account_data.model_dump(exclude_unset=True)

        # Validate prop firm fields if being updated
        if 'prop_firm' in update_data and update_data['prop_firm']:
            if update_data['prop_firm'] not in VALID_PROP_FIRMS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unsupported prop firm '{update_data['prop_firm']}'. "
                           f"Valid: {', '.join(sorted(VALID_PROP_FIRMS))}",
                )
        if 'prop_firm_config' in update_data and update_data['prop_firm_config']:
            validate_prop_firm_config(
                update_data['prop_firm_config'],
                update_data.get('exchange') or account.exchange or "",
            )

        # Key-scope gate on key rotation: live coinbase CEX accounts must prove
        # trade-only with the merged (incoming-overrides-stored) credentials
        # before anything is written.
        # Paper accounts are skipped: paper keys are low-stakes and often
        # restricted test keys that fail scope probes, so gating them would
        # break paper trading without any safety benefit.
        if (
            not account.is_paper_trading
            and account.type == "cex"
            and (update_data.get('exchange') or account.exchange or "coinbase") == "coinbase"
            and ('api_key_name' in update_data or 'api_private_key' in update_data)
        ):
            merged_key_name = update_data.get('api_key_name') or decrypt_if_encrypted(account.api_key_name)
            merged_private_key = update_data.get('api_private_key') or decrypt_if_encrypted(account.api_private_key)
            await _reject_unless_trade_only(merged_key_name, merged_private_key)

        # Encrypt sensitive fields before storing
        sensitive_fields = {'api_private_key', 'wallet_private_key'}
        # Fields that affect exchange client construction — invalidate cache on change
        exchange_config_fields = {
            'api_key_name', 'exchange',
            'prop_firm', 'prop_firm_config',
            'prop_daily_drawdown_pct', 'prop_total_drawdown_pct', 'prop_initial_deposit',
        }
        credentials_changed = False
        for field, value in update_data.items():
            if value is not None:
                if field in sensitive_fields:
                    credentials_changed = True
                    value = encrypt_value(value)
                if field == 'api_key_name':
                    credentials_changed = True
                    value = encrypt_value(value)
                if field in exchange_config_fields:
                    credentials_changed = True
                setattr(account, field, value)

        # Clear cached exchange client if credentials changed
        if credentials_changed:
            clear_exchange_client_cache(account_id)

        account.updated_at = utcnow()

        await db.commit()
        await db.refresh(account)

        # Get bot count with aggregate query
        try:
            bot_count_result = await db.execute(
                select(func.count(Bot.id)).where(Bot.account_id == account.id)
            )
            bot_count = bot_count_result.scalar() or 0
        except Exception as e:
            logger.warning(f"Bot count query failed after update: {e}")
            bot_count = 0

        logger.info(f"Updated account: {account.name} (id={account.id})")

        return AccountResponse(
            id=account.id,
            name=account.name,
            type=account.type,
            is_default=account.is_default,
            is_active=account.is_active,
            is_paper_trading=account.is_paper_trading or False,
            exchange=account.exchange,
            api_key_name=mask_api_key(account.api_key_name),
            chain_id=account.chain_id,
            wallet_address=account.wallet_address,
            rpc_url=account.rpc_url,
            wallet_type=account.wallet_type,
            perps_portfolio_uuid=account.perps_portfolio_uuid,
            default_leverage=account.default_leverage or 1,
            margin_type=account.margin_type or "CROSS",
            prop_firm=account.prop_firm,
            prop_daily_drawdown_pct=account.prop_daily_drawdown_pct,
            prop_total_drawdown_pct=account.prop_total_drawdown_pct,
            prop_initial_deposit=account.prop_initial_deposit,
            speculative_allocation_pct=float(account.speculative_allocation_pct or 0.0),
            created_at=account.created_at,
            updated_at=account.updated_at,
            last_used_at=account.last_used_at,
            display_name=account.get_display_name(),
            short_address=account.get_short_address() if account.type == "dex" else None,
            bot_count=bot_count
        )

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Error updating account {account_id}: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.delete("/{account_id}")
async def delete_account(
    account_id: int,
    confirm: bool = Query(False, description="Must be true to execute"),
    mfa_code: Optional[str] = Query(None, description="MFA code (TOTP or email) for verification"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE))
):
    """
    Delete an account. Requires confirm=true and MFA verification.

    This will fail if there are bots linked to this account.
    Unlink or delete bots first.
    """
    try:
        if not confirm:
            raise HTTPException(status_code=400, detail="Must confirm with confirm=true")

        # Verify MFA before irreversible deletion
        await verify_mfa(db, current_user, mfa_code)

        # Get the account (filtered by user)
        query = select(Account).where(Account.id == account_id, Account.user_id == current_user.id)
        result = await db.execute(query)
        account = result.scalar_one_or_none()

        if not account:
            raise HTTPException(status_code=404, detail="Not found")

        # Check if any bots are linked
        bot_query = select(Bot).where(Bot.account_id == account_id)
        bot_result = await db.execute(bot_query)
        linked_bots = bot_result.scalars().all()

        if linked_bots:
            bot_names = ", ".join([b.name for b in linked_bots])
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete account with linked bots. Unlink these bots first: {bot_names}"
            )

        # Clear cached exchange client before deleting account
        clear_exchange_client_cache(account_id)

        # Delete the account
        await db.delete(account)
        await db.commit()

        logger.info(f"Deleted account: {account.name} (id={account_id})")

        return {"message": f"Account '{account.name}' deleted successfully"}

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Error deleting account {account_id}: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/{account_id}/speculative-calibration/dismiss")
async def dismiss_speculative_calibration_alert(
    account_id: int,
    dismiss_token: str = Query(..., description="Signed dismiss token from the alert email"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Silence the speculative calibration alert by resetting the cooldown.

    Sets `Account.speculative_calibration_last_alerted_at = now`, which
    extends the 30-day cooldown window without actually sending a fresh
    alert. See PRPs/high-risk-doubling-preset.md §Task F6.

    Only the account owner can dismiss — non-owners hit 404 so shared
    users cannot silence an alert the owner needs to see.
    """
    from app.services.speculative.speculative_calibration_token import decode_dismiss_token

    query = select(Account).where(
        Account.id == account_id, Account.user_id == current_user.id,
    )
    result = await db.execute(query)
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(status_code=404, detail="Not found")

    payload = decode_dismiss_token(dismiss_token)
    if not payload:
        raise HTTPException(status_code=403, detail="Invalid dismiss token")
    if str(payload.get("sub")) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Invalid dismiss token")
    if int(payload.get("account_id") or 0) != int(account_id):
        raise HTTPException(status_code=403, detail="Invalid dismiss token")

    account.speculative_calibration_last_alerted_at = utcnow()
    await db.commit()
    logger.info(
        "Speculative calibration alert dismissed for account %s (user %s)",
        account_id, current_user.id,
    )
    return {"dismissed": True}


@router.post("/{account_id}/speculative-weights/apply-proposal")
async def apply_speculative_weights_proposal(
    account_id: int,
    apply_token: str = Query(..., description="Signed apply token from the calibration email"),
    proposal_id: int = Query(..., description="ID of the pending proposal to apply"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Apply a pending weights proposal to the user's speculative scorer.

    Called from the one-click link in the calibration email. Verifies
    ownership + token scope + proposal state, then transitions the
    proposal to 'applied' and invalidates the per-user weights cache so
    the next AI evaluation picks up the new weights.

    See PRPs/speculative-weights-auto-calibration.md §Task F8.
    """
    from app.models import ProposalStatus, SpeculativeWeightsProposal
    from app.services.speculative.speculative_calibration_apply_token import (
        decode_apply_proposal_token,
    )
    from app.services.speculative.speculative_weights_cache import invalidate_weights_cache

    # Ownership check — same 404-on-foreign-account pattern as dismiss.
    query = select(Account).where(
        Account.id == account_id, Account.user_id == current_user.id,
    )
    account = (await db.execute(query)).scalar_one_or_none()
    if not account:
        raise HTTPException(status_code=404, detail="Not found")

    # Token validation — every mismatch axis returns 403 (no over-disclosure
    # about which check failed).
    payload = decode_apply_proposal_token(apply_token)
    if not payload:
        raise HTTPException(status_code=403, detail="Invalid apply token")
    if str(payload.get("sub")) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Invalid apply token")
    if int(payload.get("account_id") or 0) != int(account_id):
        raise HTTPException(status_code=403, detail="Invalid apply token")
    if int(payload.get("proposal_id") or 0) != int(proposal_id):
        raise HTTPException(status_code=403, detail="Invalid apply token")

    proposal = await db.get(SpeculativeWeightsProposal, proposal_id)
    if proposal is None or proposal.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Proposal not found")
    if proposal.status != ProposalStatus.PENDING:
        raise HTTPException(
            status_code=409,
            detail=f"Proposal is '{proposal.status}', not pending",
        )

    proposal.status = ProposalStatus.APPLIED
    proposal.decided_at = utcnow()
    proposal.decided_by = current_user.id
    await db.commit()

    invalidate_weights_cache(current_user.id)
    logger.info(
        "Speculative weights proposal %s applied by user %s (account %s)",
        proposal_id, current_user.id, account_id,
    )
    return {
        "applied": True,
        "weights": proposal.proposed_weights,
        "proposal_id": proposal_id,
    }


@router.post("/{account_id}/set-default")
async def set_default_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE))
):
    """Set an account as the default."""
    try:
        # Get the account (filtered by user)
        query = select(Account).where(Account.id == account_id, Account.user_id == current_user.id)
        result = await db.execute(query)
        account = result.scalar_one_or_none()

        if not account:
            raise HTTPException(status_code=404, detail="Not found")

        # Unset all other defaults for this user
        await db.execute(
            update(Account).where(Account.is_default, Account.user_id == current_user.id).values(is_default=False)
        )

        # Set this one as default
        account.is_default = True
        account.updated_at = utcnow()

        await db.commit()

        logger.info(f"Set default account: {account.name} (id={account_id})")

        return {"message": f"Account '{account.name}' is now the default"}

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Error setting default account {account_id}: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")


# =============================================================================
# Auto-Buy BTC Settings (PUT)
# =============================================================================


@router.put("/{account_id}/auto-buy-settings", response_model=AutoBuySettings)
async def update_auto_buy_settings(
    account_id: int,
    settings: AutoBuySettingsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE))
):
    """Update auto-buy BTC settings for an account"""
    query = select(Account).where(Account.id == account_id)

    query = query.where(Account.user_id == current_user.id)

    result = await db.execute(query)
    account = result.scalar_one_or_none()

    if not account:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")

    # Mutual exclusivity: enabling auto-buy disables portfolio rebalancing
    if settings.enabled and account.rebalance_enabled:
        account.rebalance_enabled = False

    # Update fields if provided
    if settings.enabled is not None:
        account.auto_buy_enabled = settings.enabled
    if settings.check_interval_minutes is not None:
        account.auto_buy_check_interval_minutes = settings.check_interval_minutes
    if settings.order_type is not None:
        account.auto_buy_order_type = settings.order_type

    # Update per-stablecoin settings
    if settings.usd_enabled is not None:
        account.auto_buy_usd_enabled = settings.usd_enabled
    if settings.usd_min is not None:
        account.auto_buy_usd_min = settings.usd_min

    if settings.usdc_enabled is not None:
        account.auto_buy_usdc_enabled = settings.usdc_enabled
    if settings.usdc_min is not None:
        account.auto_buy_usdc_min = settings.usdc_min

    if settings.usdt_enabled is not None:
        account.auto_buy_usdt_enabled = settings.usdt_enabled
    if settings.usdt_min is not None:
        account.auto_buy_usdt_min = settings.usdt_min

    await db.commit()
    await db.refresh(account)

    return AutoBuySettings(
        enabled=account.auto_buy_enabled or False,
        check_interval_minutes=account.auto_buy_check_interval_minutes or 5,
        order_type=account.auto_buy_order_type or "market",
        usd_enabled=account.auto_buy_usd_enabled or False,
        usd_min=account.auto_buy_usd_min or 10.0,
        usdc_enabled=account.auto_buy_usdc_enabled or False,
        usdc_min=account.auto_buy_usdc_min or 10.0,
        usdt_enabled=account.auto_buy_usdt_enabled or False,
        usdt_min=account.auto_buy_usdt_min or 10.0,
    )


# =============================================================================
# Perpetual Futures Portfolio (POST)
# =============================================================================


@router.post("/{account_id}/link-perps-portfolio")
async def link_perps_portfolio(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """
    Discover and link the INTX perpetuals portfolio for a CEX account.

    Queries Coinbase for the user's perpetuals portfolio UUID and saves it
    to the account record.
    """
    # Owner-only action. Collapse non-owner and missing into a uniform 404
    # so account IDs can't be enumerated.
    query = select(Account).where(
        Account.id == account_id, Account.user_id == current_user.id
    )
    account = (await db.execute(query)).scalar_one_or_none()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    if account.type != "cex":
        raise HTTPException(status_code=400, detail="Perps portfolio only available for CEX accounts")

    # Get exchange client
    coinbase_client = await get_coinbase_for_account(account)

    try:
        # Try to get portfolios and find the INTX perpetuals portfolio
        portfolios = await coinbase_client.get_portfolios()

        perps_uuid = None
        for portfolio in portfolios:
            ptype = portfolio.get("type", "")
            if ptype in ("PERPETUALS", "INTX", "DEFAULT"):
                # Try to query perps positions to confirm it's a perps portfolio
                uuid = portfolio.get("uuid", "")
                if uuid:
                    try:
                        await coinbase_client.get_perps_portfolio_summary(uuid)
                        perps_uuid = uuid
                        break
                    except Exception:
                        continue

        if not perps_uuid:
            raise HTTPException(
                status_code=404,
                detail="No INTX perpetuals portfolio found. Please enable perpetual futures on Coinbase first."
            )

        # Save to account
        account.perps_portfolio_uuid = perps_uuid
        await db.commit()

        return {
            "success": True,
            "portfolio_uuid": perps_uuid,
            "message": "Perpetuals portfolio linked successfully",
        }

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Failed to discover perps portfolio: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


# =============================================================================
# Portfolio Rebalancing (PUT)
# =============================================================================


@router.put("/{account_id}/rebalance-settings", response_model=RebalanceSettingsResponse)
async def update_rebalance_settings(
    account_id: int,
    settings: RebalanceSettingsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Update portfolio rebalance settings for an account."""
    query = select(Account).where(
        Account.id == account_id, Account.user_id == current_user.id
    )
    result = await db.execute(query)
    account = result.scalar_one_or_none()

    if not account:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")

    # Only validate percentages if any are being changed or rebalancing is being enabled
    any_pct_changing = any(v is not None for v in [
        settings.target_usd_pct, settings.target_btc_pct, settings.target_eth_pct,
        settings.target_usdc_pct, settings.target_usdt_pct,
    ])
    if any_pct_changing or settings.enabled:
        usd = settings.target_usd_pct if settings.target_usd_pct is not None \
            else account.rebalance_target_usd_pct or 34.0
        btc = settings.target_btc_pct if settings.target_btc_pct is not None \
            else account.rebalance_target_btc_pct or 33.0
        eth = settings.target_eth_pct if settings.target_eth_pct is not None \
            else account.rebalance_target_eth_pct or 33.0
        usdc = (settings.target_usdc_pct if settings.target_usdc_pct is not None
                else account.rebalance_target_usdc_pct or 0.0)
        usdt = (settings.target_usdt_pct if settings.target_usdt_pct is not None
                else account.rebalance_target_usdt_pct or 0.0)

        pct_total = usd + btc + eth + usdc + usdt
        if abs(pct_total - 100.0) > 0.1:
            raise HTTPException(
                status_code=400,
                detail=f"Target percentages must sum to 100% (got {pct_total:.1f}%)"
            )

    # Mutual exclusivity: enabling rebalancing disables auto-buy
    if settings.enabled and account.auto_buy_enabled:
        account.auto_buy_enabled = False

    # Update fields
    if settings.enabled is not None:
        # Disabling portfolio rebalancing: clear the gate cache and the
        # in-memory gated-bot sets so the monitor stops blocking bots on
        # stale or now-irrelevant data.  See bug fix v2.167.0.
        if settings.enabled is False and account.rebalance_enabled is True:
            rebalance_monitor.clear_account_gate_data(account.id)
            await rebalancer_gates.clear_rebalancer_gates_for_account(db, account.id)
        account.rebalance_enabled = settings.enabled
    if settings.target_usd_pct is not None:
        account.rebalance_target_usd_pct = settings.target_usd_pct
    if settings.target_btc_pct is not None:
        account.rebalance_target_btc_pct = settings.target_btc_pct
    if settings.target_eth_pct is not None:
        account.rebalance_target_eth_pct = settings.target_eth_pct
    if settings.target_usdc_pct is not None:
        account.rebalance_target_usdc_pct = settings.target_usdc_pct
    if settings.target_usdt_pct is not None:
        account.rebalance_target_usdt_pct = settings.target_usdt_pct
    if settings.drift_threshold_pct is not None:
        account.rebalance_drift_threshold_pct = settings.drift_threshold_pct
    if settings.clear_drift_over_pct:
        account.rebalance_drift_over_pct = None
    elif settings.drift_over_pct is not None:
        account.rebalance_drift_over_pct = settings.drift_over_pct
    if settings.clear_drift_under_pct:
        account.rebalance_drift_under_pct = None
    elif settings.drift_under_pct is not None:
        account.rebalance_drift_under_pct = settings.drift_under_pct
    if settings.check_interval_minutes is not None:
        account.rebalance_check_interval_minutes = settings.check_interval_minutes
    if settings.min_trade_pct is not None:
        account.rebalance_min_trade_pct = settings.min_trade_pct
    if settings.min_balance_usd is not None:
        account.min_balance_usd = settings.min_balance_usd
    if settings.min_balance_btc is not None:
        account.min_balance_btc = settings.min_balance_btc
    if settings.min_balance_eth is not None:
        account.min_balance_eth = settings.min_balance_eth
    if settings.min_balance_usdc is not None:
        account.min_balance_usdc = settings.min_balance_usdc
    if settings.min_balance_usdt is not None:
        account.min_balance_usdt = settings.min_balance_usdt

    await db.commit()
    await db.refresh(account)

    # Clear cached status so the next fetch reflects the new reserve settings
    _TTL_REBALANCE_STATUS.pop(account_id, None)

    return build_rebalance_settings_response(account)


# =============================================================================
# Dust Sweep (PUT/POST)
# =============================================================================


@router.put("/{account_id}/dust-sweep-settings")
async def update_dust_sweep_settings(
    account_id: int,
    settings: DustSweepSettingsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Update dust sweep settings for an account."""
    query = select(Account).where(
        Account.id == account_id, Account.user_id == current_user.id
    )
    result = await db.execute(query)
    account = result.scalar_one_or_none()

    if not account:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")

    if settings.enabled is not None:
        account.dust_sweep_enabled = settings.enabled
    if settings.threshold_usd is not None:
        account.dust_sweep_threshold_usd = settings.threshold_usd

    await db.commit()
    await db.refresh(account)

    return {
        "enabled": account.dust_sweep_enabled or False,
        "threshold_usd": account.dust_sweep_threshold_usd or 5.0,
        "last_sweep_at": (
            account.dust_last_sweep_at.isoformat()
            if account.dust_last_sweep_at else None
        ),
    }


@router.post("/{account_id}/dust-sweep")
async def sweep_dust(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Execute an on-demand dust sweep for an account."""
    query = select(Account).where(
        Account.id == account_id, Account.user_id == current_user.id
    )
    result = await db.execute(query)
    account = result.scalar_one_or_none()

    if not account:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")

    if account.type != "cex":
        raise HTTPException(status_code=400, detail="Dust sweep only available for CEX accounts")

    try:
        client = await get_coinbase_for_account(account)

        from app.services.rebalance.rebalance_monitor import execute_dust_sweep
        results = await execute_dust_sweep(account, client, db)

        successes = [r for r in results if r.get("status") == "success"]
        failures = [r for r in results if r.get("status") == "failed"]

        return {
            "swept": len(successes),
            "failed": len(failures),
            "details": [
                {
                    "coin": r["coin"],
                    "amount": r["amount"],
                    "usd_value": r["usd_value"],
                    "target_currency": r["target_currency"],
                    "order_id": r.get("order_id", ""),
                }
                for r in successes
            ],
            "errors": [
                {
                    "coin": r["coin"],
                    "amount": r["amount"],
                    "usd_value": r["usd_value"],
                    "error": r.get("error", "Unknown error"),
                }
                for r in failures
            ],
        }

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Error executing dust sweep for account {account_id}: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


# =============================================================================
# Reset Trade History
# =============================================================================


class ResetTradeHistoryRequest(BaseModel):
    mfa_code: Optional[str] = None
    confirm: bool = False


@router.post("/{account_id}/reset-trade-history")
async def reset_trade_history(
    account_id: int,
    request: ResetTradeHistoryRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Reset all trade history for an account.

    Cancels resting bot orders on the exchange (best-effort), then deletes
    positions, trades, signals, order history, AI opinion logs, and account
    value snapshots via the authoritative ``purge_account_history`` helper.
    Preserves bots (stopped, reservations zeroed), blacklisted coins, account
    settings, and user preferences. Does NOT sell exchange holdings.

    Requires MFA verification and typed confirmation.
    Scoped to the account_id with manager-level access control.
    """
    if not request.confirm:
        raise HTTPException(status_code=400, detail="confirm must be true")

    # Verify MFA before taking any action
    await verify_mfa(db, current_user, request.mfa_code)

    # Access control: user must own or manage this account
    writable_ids = await manager_account_ids(db, current_user.id)
    if account_id not in writable_ids:
        raise HTTPException(status_code=403, detail="Not authorized for this account")

    from app.services.account.account_purge import purge_account_history
    from app.services.pending_order_cancel import cancel_pending_orders_on_exchange

    try:
        bot_ids_result = await db.execute(
            select(Bot.id).where(Bot.account_id == account_id)
        )
        bot_ids = [row[0] for row in bot_ids_result.fetchall()]

        # Cancel live exchange orders before wiping DB pending_orders rows.
        exchange = await get_exchange_client_for_account(db, account_id)
        if exchange is not None:
            await cancel_pending_orders_on_exchange(
                db, exchange, account_id=account_id, mark_cancelled=True,
            )
            await db.commit()

        deleted = await purge_account_history(
            db, account_id, reset_bot_runtime=True,
        )

        logger.warning(
            "RESET TRADE HISTORY for account %s by user %s: %s",
            account_id, current_user.id, deleted,
        )

        return {
            "message": "Trade history reset successfully",
            "deleted": deleted,
            "bots_preserved": len(bot_ids),
        }

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Error resetting trade history for account {account_id}: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")
