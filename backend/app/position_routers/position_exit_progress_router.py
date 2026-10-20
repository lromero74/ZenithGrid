"""Chunked-exit progress read route (Python-owned).

GET /api/positions/exit-progress/by-account is served by Python in prod: the
path is chosen so the nginx Rust map's GET /api/positions/[^/]+ catch-all
does not capture it (positions list/detail themselves are Rust-served).
"""

from typing import Dict

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import Position, User
from app.schemas.position import ExitProgress
from app.services.account.account_access import accessible_account_ids
from app.trading_engine.chunked_exit import get_exit_progress as _chunked_exit_progress
from app.trading_engine.ladder_exit import get_ladder_steps

router = APIRouter()


@router.get("/exit-progress/by-account", response_model=Dict[int, ExitProgress])
async def get_positions_exit_progress(
    account_id: int = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sale-in-progress per open position of one account.

    Returns {position_id: ExitProgress} for open positions with partial sells
    since the last buy or a resting limit ladder (its steps ride in ``ladder_steps``);
    positions without progress are omitted. Scoped strictly by account_id (never user_id);
    the account must be accessible to the caller.
    """
    user_account_ids = await accessible_account_ids(db, current_user.id)
    if account_id not in user_account_ids:
        raise HTTPException(status_code=404, detail="Account not found")
    query = select(Position).where(
        Position.account_id == account_id,
        Position.status == "open",
    )
    positions = (await db.execute(query)).scalars().all()
    progress_by_position: Dict[int, ExitProgress] = {}
    for position in positions:
        progress = await _chunked_exit_progress(db, position)
        steps = await get_ladder_steps(db, position.id)
        if progress is None and steps:
            # Ladder resting, nothing sold yet: still a sale in progress
            placed_at = min(step["created_at"] for step in steps)
            progress = {
                "sold_base": 0.0, "chunks": 0, "avg_price": 0.0,
                "remaining_base": float(position.total_base_acquired or 0.0),
                "started_at": placed_at, "last_chunk_at": placed_at,
            }
        if progress is None:
            continue
        progress_by_position[position.id] = ExitProgress.model_validate({**progress, "ladder_steps": steps})
    return progress_by_position
