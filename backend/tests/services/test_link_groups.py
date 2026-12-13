"""detach_lone_survivor: owner-scoped singleton cleanup shared by linked bots, goals, schedules."""

import pytest

from app.models import Bot, ReportSchedule, User
from app.services.link_groups import detach_lone_survivor


async def _user(db, email: str) -> User:
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=False)
    db.add(user)
    await db.flush()
    return user


async def _schedule(db, user_id, name: str, group) -> ReportSchedule:
    schedule = ReportSchedule(user_id=user_id, name=name, periodicity="daily", link_group_id=group)
    db.add(schedule)
    await db.flush()
    return schedule


class TestDetachLoneSurvivor:
    @pytest.mark.asyncio
    async def test_detaches_and_returns_the_only_remaining_row(self, db_session):
        owner = await _user(db_session, "lone_a@example.com")
        survivor = await _schedule(db_session, owner.id, "S", "g1")

        detached = await detach_lone_survivor(db_session, ReportSchedule, "g1", owner.id)

        assert detached == survivor.id
        await db_session.refresh(survivor)
        assert survivor.link_group_id is None

    @pytest.mark.asyncio
    async def test_two_remaining_rows_stay_linked(self, db_session):
        owner = await _user(db_session, "lone_b@example.com")
        rows = [await _schedule(db_session, owner.id, n, "g2") for n in ("A", "B")]

        assert await detach_lone_survivor(db_session, ReportSchedule, "g2", owner.id) is None

        for row in rows:
            await db_session.refresh(row)
        assert [r.link_group_id for r in rows] == ["g2", "g2"]

    @pytest.mark.asyncio
    async def test_other_groups_and_owners_are_untouched(self, db_session):
        owner = await _user(db_session, "lone_c@example.com")
        stranger = await _user(db_session, "lone_d@example.com")
        survivor = await _schedule(db_session, owner.id, "Mine", "g3")
        other_group = await _schedule(db_session, owner.id, "Elsewhere", "g-other")
        stranger_row = await _schedule(db_session, stranger.id, "Theirs", "g3")

        assert await detach_lone_survivor(db_session, ReportSchedule, "g3", owner.id) == survivor.id

        for row in (survivor, other_group, stranger_row):
            await db_session.refresh(row)
        assert survivor.link_group_id is None
        assert other_group.link_group_id == "g-other"
        assert stranger_row.link_group_id == "g3"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("group", [None, ""])
    async def test_no_group_means_nothing_to_clean(self, db_session, group):
        """A row with no group (NULL or '') is not a one-member group to tidy up."""
        owner = await _user(db_session, "lone_e@example.com")
        row = await _schedule(db_session, owner.id, "S", group)
        linked = await _schedule(db_session, owner.id, "Linked", "g4")

        assert await detach_lone_survivor(db_session, ReportSchedule, group, owner.id) is None

        await db_session.refresh(row)
        await db_session.refresh(linked)
        assert row.link_group_id == group
        assert linked.link_group_id == "g4"

    @pytest.mark.asyncio
    async def test_ownerless_caller_detaches_nothing(self, db_session):
        bot = Bot(user_id=None, name="Orphan", strategy_type="grid_trading", strategy_config={},
                  product_id="ETH-BTC", product_ids=["ETH-BTC"], link_group_id="g5")
        db_session.add(bot)
        await db_session.flush()

        assert await detach_lone_survivor(db_session, Bot, "g5", None) is None

        await db_session.refresh(bot)
        assert bot.link_group_id == "g5"
