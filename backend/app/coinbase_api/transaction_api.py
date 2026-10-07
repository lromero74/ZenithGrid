"""
Coinbase v2 transaction fetching for deposits and withdrawals.

Uses the Coinbase v2 account transactions endpoint to retrieve
deposit/withdrawal history for accurate P&L calculation.

Our HMAC auth headers (CB-ACCESS-KEY/SIGN/TIMESTAMP) are compatible
with both v3 (Advanced Trade) and v2 (App API) endpoints.
CDP/JWT auth may not work with v2 — handled gracefully.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Transaction types we care about for deposit/withdrawal tracking.
# direct_deposit (paycheck/ACH direct deposit into the USD wallet) is real
# external inflow (verified against prod Coinbase data 2026-10-04).
# Trades, fills, conversions, rewards (subscription_rebate, interest) and
# cardbuyback stay excluded -- they never move money across the account boundary.
DEPOSIT_TYPES = {"fiat_deposit", "exchange_deposit", "send", "direct_deposit"}
WITHDRAWAL_TYPES = {"fiat_withdrawal", "exchange_withdrawal", "cardspend"}
ALL_TRANSFER_TYPES = DEPOSIT_TYPES | WITHDRAWAL_TYPES

# `buy` transactions are bank-funded deposits ONLY when no USD-wallet leg funds
# them (a USD->USDC "buy" shows up as a negative buy on the USD wallet plus a
# positive buy on the USDC wallet; that pair is an internal conversion).
BUY_TYPE = "buy"
BUY_PAIR_WINDOW_SECONDS = 2 * 3600
BUY_PAIR_ABS_TOLERANCE_USD = 1.0
BUY_PAIR_REL_TOLERANCE = 0.01

# Pagination safety limit (100 txns/page). Reaching it is logged as an ERROR.
DEFAULT_MAX_PAGES = 1000


class TransferFetchError(Exception):
    """A transactions page failed, or the safety page limit was hit.

    `partial` holds the transfers collected before the failure so callers can
    still import them while reporting the sync as incomplete.
    """

    def __init__(self, message: str, partial: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.partial = partial or []


def parse_coinbase_datetime(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 string/datetime into an aware UTC datetime (naive input = UTC)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def get_transactions(
    request_func: Callable,
    account_uuid: str,
    starting_after: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    """
    Fetch transactions for a Coinbase account (v2 API).

    Args:
        request_func: Authenticated request callable
        account_uuid: Coinbase account UUID
        starting_after: Pagination cursor (transaction ID)
        limit: Max results per page (max 100)

    Returns:
        Raw API response dict with 'data' and 'pagination' keys
    """
    url = f"/v2/accounts/{account_uuid}/transactions?limit={limit}"
    if starting_after:
        url += f"&starting_after={starting_after}"

    return await request_func("GET", url)


async def get_all_transfers(
    request_func: Callable,
    account_uuid: str,
    since_iso: Optional[str] = None,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> List[Dict[str, Any]]:
    """
    Fetch deposit/withdrawal transactions for a wallet, paginating (newest
    first) until `since_iso` is passed or history is exhausted.

    Besides transfer types, `buy` transactions are returned as
    transfer_type "buy_leg" so resolve_bank_funded_buys() can decide, across
    wallets, which are bank-funded deposits.

    Raises:
        TransferFetchError: a page failed or max_pages was hit; `.partial`
        carries what was collected.
    """
    since_dt = parse_coinbase_datetime(since_iso)
    transfers: List[Dict[str, Any]] = []
    cursor = None
    page = 0

    while True:
        if page >= max_pages:
            msg = (
                f"Transfer fetch for wallet {account_uuid} hit the {max_pages}-page safety "
                f"limit; history before the last page is NOT imported"
            )
            logger.error(msg)
            raise TransferFetchError(msg, transfers)
        try:
            result = await get_transactions(
                request_func, account_uuid, starting_after=cursor,
            )
        except Exception as e:
            msg = f"Failed to fetch transactions page {page} for wallet {account_uuid}: {e}"
            logger.error(msg)
            raise TransferFetchError(msg, transfers) from e
        page += 1

        data = result.get("data", [])
        if not data:
            break

        for txn in data:
            if since_dt is not None:
                created = parse_coinbase_datetime(txn.get("created_at"))
                if created is not None and created < since_dt:
                    # Newest-first: everything after this is older too.
                    return transfers

            normalized = _normalize_transaction(txn)
            if normalized:
                normalized["wallet_uuid"] = account_uuid
                transfers.append(normalized)

        pagination = result.get("pagination", {})
        next_uri = pagination.get("next_uri")
        if not next_uri:
            break

        cursor = pagination.get("next_starting_after")
        if not cursor:
            if "starting_after=" in next_uri:
                cursor = next_uri.split("starting_after=")[1].split("&")[0]
            else:
                break

    return transfers


def resolve_bank_funded_buys(
    transfers: List[Dict[str, Any]], unresolved: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Turn the "buy_leg" rows from get_all_transfers() (all wallets combined)
    into final transfers.

    A positive USD-native buy with no matching negative USD-native buy on
    another wallet (same size within tolerance, within the pair window, matched
    one-to-one) was funded by the linked bank: it becomes a deposit of its USD
    cost. Matched pairs are internal conversions and are dropped.
    """
    out = [t for t in transfers if t["transfer_type"] != "buy_leg"]
    credits, debits = [], []
    for t in transfers:
        if t["transfer_type"] != "buy_leg":
            continue
        t_dt = parse_coinbase_datetime(t.get("occurred_at"))
        usd = t.get("amount_usd")
        if t_dt is None or not isinstance(usd, (int, float)) or usd <= 0:
            # Cannot be paired reliably: never silently turn it into a deposit.
            logger.error(f"Transfer buy leg {t.get('external_id')} is unresolved (bad timestamp/amount); not imported")
            if unresolved is not None:
                unresolved.append(t.get("external_id"))
            continue
        (credits if t["buy_sign"] > 0 else debits).append((t, t_dt))
    matched: set = set()  # indexes into credits

    # Debit-driven: each conversion debit claims the nearest-in-time credit on another
    # wallet; on equal gaps the credit at/after the debit wins (a conversion's credit
    # follows its debit), then input order.
    for d, d_dt in sorted(debits, key=lambda p: p[1]):
        best = None
        for i, (c, c_dt) in enumerate(credits):
            if i in matched:
                continue
            w_c, w_d = c.get("wallet_uuid"), d.get("wallet_uuid")
            if w_c is not None and w_c == w_d:
                continue  # a conversion's legs are on different wallets
            tol = max(BUY_PAIR_ABS_TOLERANCE_USD, BUY_PAIR_REL_TOLERANCE * c["amount_usd"])
            if abs(d["amount_usd"] - c["amount_usd"]) > tol:
                continue
            delta = (c_dt - d_dt).total_seconds()
            key = (abs(delta), 0 if delta >= 0 else 1, i)
            if abs(delta) <= BUY_PAIR_WINDOW_SECONDS and (best is None or key < best):
                best = key
        if best is not None:
            matched.add(best[2])

    for i, (c, _c_dt) in enumerate(credits):
        if i in matched:
            continue
        out.append({
            "external_id": c["external_id"],
            "transfer_type": "deposit",
            "amount": c["amount_usd"],
            "currency": "USD",
            "amount_usd": c["amount_usd"],
            "occurred_at": c["occurred_at"],
            "coinbase_type": BUY_TYPE,
            "status": c["status"],
        })
    return out


def _normalize_transaction(txn: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Normalize a Coinbase v2 transaction into our transfer format.

    For 'send' type: positive amount = incoming (deposit), negative = outgoing (withdrawal)
    """
    txn_type = txn.get("type", "")
    amount_data = txn.get("amount", {})
    native_amount_data = txn.get("native_amount", {})

    try:
        amount = float(amount_data.get("amount", 0))
        currency = amount_data.get("currency", "")
    except (ValueError, TypeError):
        return None

    # Determine USD equivalent
    amount_usd = None
    try:
        native_currency = native_amount_data.get("currency", "")
        native_amount = float(native_amount_data.get("amount", 0))
        if native_currency == "USD":
            amount_usd = abs(native_amount)
    except (ValueError, TypeError):
        pass

    if txn_type == BUY_TYPE:
        if amount_usd is None or amount_usd <= 0 or not txn.get("id"):
            return None
        native = float(native_amount_data.get("amount", 0))
        return {
            "external_id": txn.get("id"),
            "transfer_type": "buy_leg",
            "buy_sign": 1 if native > 0 else -1,
            "amount": abs(amount),
            "currency": currency,
            "amount_usd": amount_usd,
            "occurred_at": txn.get("created_at", ""),
            "coinbase_type": txn_type,
            "status": txn.get("status", ""),
        }

    # Classify as deposit or withdrawal
    if txn_type in DEPOSIT_TYPES:
        if txn_type == "send" and amount < 0:
            transfer_type = "withdrawal"
        else:
            transfer_type = "deposit"
    elif txn_type in WITHDRAWAL_TYPES:
        transfer_type = "withdrawal"
    else:
        return None

    return {
        "external_id": txn.get("id"),
        "transfer_type": transfer_type,
        "amount": abs(amount),
        "currency": currency,
        "amount_usd": amount_usd,
        "occurred_at": txn.get("created_at", ""),
        "coinbase_type": txn_type,
        "status": txn.get("status", ""),
    }
