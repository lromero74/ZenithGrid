"""Link-group maintenance shared by linked bots, goals, and schedules."""

from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased


async def detach_lone_survivor(
    db: AsyncSession, model, link_group_id: Optional[str], owner_id: Optional[int],
) -> Optional[int]:
    """After a row leaves ``link_group_id``, detach the row left behind if it is the only one.

    ``model`` is Bot, ReportGoal, or ReportSchedule. Returns the detached row's id, or None
    when nothing was detached.

    Scoped to ``owner_id`` (CLAUDE.md rule 12), in the count and in the write: a group can
    span owners (a twin on an account the caller manages belongs to the account owner), and
    another owner's row must neither count as a sibling nor be written. An ownerless legacy
    row (``owner_id`` None) has no owner to scope to, so nothing is detached. The count and
    the write are one statement, so the check cannot go stale before the write.
    """
    if not link_group_id or owner_id is None:
        return None
    members = aliased(model)
    group_size = (
        select(func.count())
        .select_from(members)
        .where(members.link_group_id == link_group_id, members.user_id == owner_id)
        .scalar_subquery()
    )
    result = await db.execute(
        update(model)
        .where(model.link_group_id == link_group_id, model.user_id == owner_id, group_size == 1)
        .values(link_group_id=None)
        .returning(model.id)
    )
    return result.scalar_one_or_none()
