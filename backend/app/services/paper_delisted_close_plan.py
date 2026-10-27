"""Read-only plan for open PAPER positions in confirmed-delisted products.

Pure function: it decides what WOULD be closed and never writes. Estimated
closes are priced only from a stored reference candle; a position without one
stays open and is flagged. Only long positions on paper accounts are planned,
and rows are keyed by account_id so one account's plan never includes another's.
"""

from dataclasses import dataclass
from typing import Iterable, Mapping, Optional


@dataclass(frozen=True)
class PositionRow:
    id: int
    account_id: int
    product_id: str
    status: str
    direction: str
    total_base_acquired: float
    average_buy_price: float


@dataclass(frozen=True)
class ReferenceCandle:
    close: float
    as_of: int
    source: str


@dataclass(frozen=True)
class PlannedClose:
    action: str  # "close_estimated" | "leave_open_no_reference"
    account_id: int
    position_id: int
    product_id: str
    price: Optional[float]
    price_source: Optional[str]
    as_of: Optional[int]


def plan_delisted_paper_closes(
    *,
    positions: Iterable[PositionRow],
    paper_account_ids: Iterable[int],
    confirmed_delisted: Iterable[str],
    reference_candles: Mapping[str, ReferenceCandle],
) -> tuple[PlannedClose, ...]:
    paper = set(paper_account_ids)
    delisted = set(confirmed_delisted)
    plan = []
    for row in positions:
        if row.status != "open" or row.direction != "long":
            continue
        if row.account_id not in paper or row.product_id not in delisted:
            continue
        reference = reference_candles.get(row.product_id)
        if reference is None:
            plan.append(PlannedClose(
                "leave_open_no_reference", row.account_id, row.id, row.product_id, None, None, None,
            ))
        else:
            plan.append(PlannedClose(
                "close_estimated", row.account_id, row.id, row.product_id,
                reference.close, reference.source, reference.as_of,
            ))
    return tuple(sorted(plan, key=lambda item: (item.account_id, item.position_id)))
