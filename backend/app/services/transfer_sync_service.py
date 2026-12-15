"""
Transfer Sync Service

Syncs deposit/withdrawal transactions from Coinbase into the
account_transfers table. Deduplicates by (account_id, external_id) to avoid
double-counting.

Can be called on-demand via API or scheduled as a daily background task.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.coinbase_api.transaction_api import (
    TransferFetchError, parse_coinbase_datetime, resolve_bank_funded_buys,
)
from app.models import Account, AccountTransfer
from app.services.exchange_service import get_coinbase_for_account

logger = logging.getLogger(__name__)

# Max concurrent Coinbase sub-account transfer fetches — these are independent
# network round-trips; bounded concurrency keeps us under exchange rate limits.
TRANSFER_FETCH_CONCURRENCY = 8

# First sync (or backfill) scans all history.
FULL_HISTORY_SINCE = datetime(2020, 1, 1)
# Incremental syncs re-scan this far back so pending transfers that later
# complete (or whose amount changes) are picked up.
PENDING_RECHECK_DAYS = 14


@dataclass
class TransferSyncReport:
    """Outcome detail for a sync; `partial` means some wallets failed or hit the page limit."""
    failed_wallets: List[str] = field(default_factory=list)
    updated: int = 0
    planned: List[dict] = field(default_factory=list)  # dry_run only: would-be inserts
    unresolved: List[str] = field(default_factory=list)  # buy legs not imported (bad timestamp/amount)

    @property
    def partial(self) -> bool:
        return bool(self.failed_wallets or self.unresolved)


def _naive_utc(iso: str) -> datetime:
    """Parse an ISO string to naive UTC; raises ValueError when invalid."""
    dt = parse_coinbase_datetime(iso)
    if dt is None:
        raise ValueError(iso)
    return dt.replace(tzinfo=None)


async def _default_since(db: AsyncSession, account_id: int) -> datetime:
    """Incremental start: PENDING_RECHECK_DAYS before the newest known transfer, else full history."""
    latest = (await db.execute(
        select(func.max(AccountTransfer.occurred_at)).where(
            AccountTransfer.account_id == account_id,
            AccountTransfer.source == "coinbase_api",
        )
    )).scalar()
    if latest is None:
        return FULL_HISTORY_SINCE
    return latest - timedelta(days=PENDING_RECHECK_DAYS)


def _apply_update(row: AccountTransfer, t: dict, occurred_at: datetime) -> bool:
    """Idempotent upsert: refresh mutable fields of a stored transfer; True if changed."""
    changed = False
    for attr, value in (
        ("transfer_type", t["transfer_type"]),
        ("amount", t["amount"]),
        ("amount_usd", t.get("amount_usd")),
        ("occurred_at", occurred_at),
    ):
        if getattr(row, attr) != value:
            setattr(row, attr, value)
            changed = True
    return changed


def _log_partial(account: Account, report: TransferSyncReport) -> None:
    if report.partial:
        logger.error(
            f"Transfer sync for account {account.id} is PARTIAL: "
            f"{len(report.failed_wallets)} wallet(s) failed: {report.failed_wallets[:10]}"
        )


async def sync_transfers(
    db: AsyncSession,
    user_id: int,
    account: Account,
    since: Optional[datetime] = None,
    report: Optional[TransferSyncReport] = None,
    dry_run: bool = False,
) -> int:
    """
    Fetch deposit/withdrawal transactions from Coinbase and insert new ones.

    Pending transactions are not imported; because incremental syncs re-scan
    PENDING_RECHECK_DAYS back, they are picked up once completed. Rows already
    stored are updated in place if Coinbase's amount/date changed.

    Args:
        since: Only fetch transactions after this date (default: incremental,
            or full history on the first sync)
        report: Optional out-param carrying partial-failure / dry-run detail
        dry_run: Plan inserts into report.planned without touching the DB

    Returns:
        Count of newly inserted (or, in dry_run, would-be inserted) transfers
    """
    report = report if report is not None else TransferSyncReport()
    if not since:
        since = await _default_since(db, account.id)

    try:
        client = await get_coinbase_for_account(account)
    except Exception as e:
        logger.error(
            f"Failed to get Coinbase client for account {account.id}: {e}"
        )
        report.failed_wallets.append("<client>")
        return 0

    try:
        cb_accounts = await client.get_accounts(force_fresh=True)
    except Exception as e:
        logger.error(f"Failed to fetch Coinbase accounts: {e}")
        report.failed_wallets.append("<accounts>")
        return 0

    # Fetch each wallet concurrently (bounded): independent network round-trips.
    account_uuids = [a.get("uuid") for a in cb_accounts if a.get("uuid")]
    sem = asyncio.Semaphore(TRANSFER_FETCH_CONCURRENCY)

    async def _fetch(uuid):
        async with sem:
            try:
                return await client.get_deposit_withdrawals(uuid, since=since)
            except TransferFetchError as e:
                logger.error(f"Transfer sync PARTIAL for CB wallet {uuid}: {e}")
                report.failed_wallets.append(uuid)
                return e.partial
            except Exception as e:
                logger.error(f"Transfer sync FAILED for CB wallet {uuid}: {e}")
                report.failed_wallets.append(uuid)
                return []

    fetched = await asyncio.gather(*(_fetch(u) for u in account_uuids))
    resolved = resolve_bank_funded_buys(
        [t for transfers in fetched for t in transfers], report.unresolved
    )

    # Completed transfers with external_ids (pending ones are re-checked later)
    valid_transfers = [
        t for t in resolved
        if t.get("status") in ("completed", "") and t.get("external_id")
    ]

    new_count = 0
    if not valid_transfers:
        _log_partial(account, report)
        return new_count

    existing_result = await db.execute(
        select(AccountTransfer).where(
            AccountTransfer.account_id == account.id,
            AccountTransfer.external_id.in_([t["external_id"] for t in valid_transfers]),
        )
    )
    existing = {row.external_id: row for row in existing_result.scalars().all()}

    seen: set = set()  # guard against the same external_id appearing twice this batch
    for t in valid_transfers:
        external_id = t["external_id"]
        if external_id in seen:
            continue
        seen.add(external_id)

        try:
            occurred_at = _naive_utc(t.get("occurred_at", ""))
        except (ValueError, AttributeError):
            logger.warning(
                f"Invalid date for transaction {external_id}: {t.get('occurred_at')}"
            )
            continue

        row = existing.get(external_id)
        if row is not None:
            if not dry_run and _apply_update(row, t, occurred_at):
                report.updated += 1
            continue

        if dry_run:
            report.planned.append({
                "transfer_type": t["transfer_type"], "amount": t["amount"],
                "currency": t["currency"], "amount_usd": t.get("amount_usd"),
                "occurred_at": occurred_at, "original_type": t.get("coinbase_type"),
            })
            new_count += 1
            continue

        db.add(AccountTransfer(
            user_id=user_id,
            account_id=account.id,
            external_id=external_id,
            transfer_type=t["transfer_type"],
            amount=t["amount"],
            currency=t["currency"],
            amount_usd=t.get("amount_usd"),
            occurred_at=occurred_at,
            source="coinbase_api",
            original_type=t.get("coinbase_type"),
        ))
        new_count += 1

    if (new_count or report.updated) and not dry_run:
        await db.flush()
        logger.info(
            f"Synced {new_count} new / {report.updated} updated transfers for account {account.id}"
        )
    _log_partial(account, report)
    return new_count


async def sync_all_user_transfers(
    db: AsyncSession,
    user_id: int,
    since: Optional[datetime] = None,
) -> int:
    """
    Sync transfers for all of a user's active, non-paper-trading accounts.

    Returns total count of newly inserted transfers. A partial account sync is
    logged at ERROR and its fetched rows are kept; the next run retries.
    """
    result = await db.execute(
        select(Account).where(
            Account.user_id == user_id,
            Account.is_active.is_(True),
            Account.is_paper_trading.is_(False),
        )
    )
    accounts = result.scalars().all()

    total_new = 0
    for account in accounts:
        try:
            report = TransferSyncReport()
            count = await sync_transfers(db, user_id, account, since=since, report=report)
            total_new += count
            if report.partial:
                logger.error(
                    f"Transfer sync for account {account.id} finished PARTIAL "
                    f"({len(report.failed_wallets)} wallet failures); will retry next run"
                )
        except Exception as e:
            logger.error(
                f"Error syncing transfers for account {account.id}: {e}"
            )

    await db.commit()  # also persists in-place updates to existing rows

    return total_new


async def run_transfer_sync_once(session_maker=None):
    """Sync deposits/withdrawals for all active users. Called by APScheduler."""
    from app.database import async_session_maker as _default_sm
    from app.models import User

    sm = session_maker or _default_sm
    try:
        async with sm() as db:
            result = await db.execute(select(User).where(User.is_active.is_(True)))
            users = result.scalars().all()

            for user in users:
                try:
                    count = await sync_all_user_transfers(db, user.id)
                    if count > 0:
                        logger.info(f"Synced {count} new transfers for user {user.id}")
                except Exception as e:
                    logger.error(f"Transfer sync failed for user {user.id}: {e}")
    except Exception as e:
        logger.error(f"Error in transfer sync: {e}")
