#!/usr/bin/env python3
"""Backfill Coinbase deposits/withdrawals for an account from full history.

Default (and --dry-run) is READ-ONLY: only Coinbase GETs and DB SELECTs; prints the
would-be inserts and the resulting lifetime / window net. --apply inserts them.
Always pg_dump -Fc before --apply on prod.

Run from backend/ with the venv:
    cd backend
    ./venv/bin/python3 ../scripts/backfill_transfers.py <account_id> [--dry-run]
    ./venv/bin/python3 ../scripts/backfill_transfers.py <account_id> --apply
    (--since YYYY-MM-DD default 2020-01-01; --window-start YYYY-MM-DD default 2026-08-19)
"""
import argparse
import asyncio
import sys
from datetime import datetime


def _signed(transfer_type: str, usd) -> float:
    return (usd or 0.0) * (1 if transfer_type == "deposit" else -1)


async def _main(args) -> int:
    from sqlalchemy import select
    from app.database import async_session_maker
    from app.models import Account, AccountTransfer
    from app.services.transfer_sync_service import TransferSyncReport, sync_transfers

    since = datetime.strptime(args.since, "%Y-%m-%d")
    window = datetime.strptime(args.window_start, "%Y-%m-%d")
    async with async_session_maker() as db:
        account = (await db.execute(select(Account).where(Account.id == args.account_id))).scalar_one()
        existing = (await db.execute(
            select(AccountTransfer).where(AccountTransfer.account_id == account.id)
        )).scalars().all()
        report = TransferSyncReport()
        count = await sync_transfers(
            db, account.user_id, account, since=since, report=report, dry_run=not args.apply
        )
        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"[{mode}] account {account.id}: {count} transfer(s) {'inserted' if args.apply else 'would be inserted'}"
              f", {report.updated} updated, partial={report.partial} failed_wallets={len(report.failed_wallets)}"
              f" unresolved_buy_legs={len(report.unresolved)}")
        for p in sorted(report.planned, key=lambda p: p["occurred_at"]):
            print(f"  {p['occurred_at']:%Y-%m-%d %H:%M} {p['transfer_type']:<10} "
                  f"{p['amount_usd'] if p['amount_usd'] is not None else p['amount']:>12} "
                  f"{p['currency']:<5} via {p['original_type']}")
        planned_sum = sum(_signed(p["transfer_type"], p["amount_usd"]) for p in report.planned)
        life = sum(_signed(t.transfer_type, t.amount_usd) for t in existing)
        win = sum(_signed(t.transfer_type, t.amount_usd) for t in existing if t.occurred_at >= window)
        win_new = sum(
            _signed(p["transfer_type"], p["amount_usd"]) for p in report.planned if p["occurred_at"] >= window
        )
        print(f"existing rows={len(existing)} lifetime_net={life:.2f} window_net={win:.2f}")
        print(f"added net={planned_sum:.2f} (in window {win_new:.2f})")
        print(f"RESULT lifetime_net={life + planned_sum:.2f} window_net(since {args.window_start})={win + win_new:.2f}")
        if args.apply:
            await db.commit()
        else:
            await db.rollback()
    return 1 if report.partial else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("account_id", type=int)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="default; read-only")
    mode.add_argument("--apply", action="store_true", help="insert the transfers")
    ap.add_argument("--since", default="2020-01-01")
    ap.add_argument("--window-start", default="2026-08-19")
    return asyncio.run(_main(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
