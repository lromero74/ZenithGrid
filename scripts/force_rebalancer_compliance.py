#!/usr/bin/env python3
"""Force Q3 rebalancer compliance for one account (deal-exchange Step 2).

The authoritative, tested path is
app.services.rebalance.force_compliance.force_rebalancer_compliance;
this CLI is a thin wrapper around it, in the style of purge_account.py.
For every participant bot of the account's rebalancer groups it aligns
the stored percentages with the bot's configured target
(``bot_rebalancer_target_pct``): both the target field and the
engine-pollutable ``budget_percentage`` are set to that prescribed
value. Open positions and the deal-exchange ledger are never touched.

Account scope is REQUIRED — there is no all-accounts mode. Default is
a dry-run report (before/after per bot, nothing written); --yes
applies and prints the same report from the written values.

Run from backend/ with the venv:
    cd backend
    ./venv/bin/python3 ../scripts/force_rebalancer_compliance.py <account_id>          # dry-run
    ./venv/bin/python3 ../scripts/force_rebalancer_compliance.py <account_id> --yes    # apply
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def _print_report(report) -> None:
    mode = "APPLIED" if report["applied"] else "DRY RUN"
    print(f"Account {report['account_id']} — Q3 force-compliance ({mode})")
    print(f"  {'bot':<28} {'group':<7} {'target before -> after':<26} {'budget before -> after':<26} changed")
    for entry in report["changes"]:
        print(
            f"  {entry['bot_name'] or entry['bot_id']!s:<28} "
            f"{entry['base_currency']:<7} "
            f"{entry['target_pct_before']:>6.2f} -> {entry['target_pct_after']:<16.2f} "
            f"{entry['budget_pct_before']:>6.2f} -> {entry['budget_pct_after']:<16.2f} "
            f"{'yes' if entry['changed'] else 'no'}"
        )
    print(
        f"  participants: {report['participant_count']}, "
        f"{'changed' if report['applied'] else 'would change'}: {report['changed_count']}"
    )


async def _main(account_id: int, confirm: bool) -> int:
    from app.database import async_session_maker
    from app.services.rebalance.force_compliance import force_rebalancer_compliance

    async with async_session_maker() as db:
        report = await force_rebalancer_compliance(db, account_id, apply=confirm)
    _print_report(report)
    if not confirm:
        print("\nDRY RUN — re-run with --yes to write the above.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Align one account's rebalancer participant bots with their configured targets (Q3)."
    )
    parser.add_argument("account_id", type=int, help="account to bring into compliance (required, no default)")
    parser.add_argument("--yes", action="store_true", help="actually write (default is dry-run report)")
    args = parser.parse_args()
    sys.exit(asyncio.run(_main(args.account_id, args.yes)))
