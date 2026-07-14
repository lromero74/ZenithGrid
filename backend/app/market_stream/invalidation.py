"""Post-commit cross-process invalidation for stream subscription membership."""

import asyncio
import logging
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.models import Account, BlacklistedCoin, Bot, BotProduct, Position, Settings
from app.services.settings_service import ALLOWED_CATEGORIES_KEY


logger = logging.getLogger(__name__)

STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL = "zenith:market-stream:subscriptions:invalidate"
_SESSION_DIRTY_KEY = "stream_subscription_requirements_dirty"

_BOT_FIELDS = {
    "user_id", "account_id", "strategy_type", "strategy_config", "product_id", "product_ids",
    "is_active", "market_type", "exchange_type",
}
_ACCOUNT_FIELDS = {"is_active", "exchange", "type", "is_paper_trading"}
_POSITION_FIELDS = {"bot_id", "account_id", "product_id", "status", "strategy_config_snapshot"}
_BOT_PRODUCT_FIELDS = {"bot_id", "product_id"}
_RELEVANT_TABLES = {
    model.__table__.fullname
    for model in (Account, BlacklistedCoin, Bot, BotProduct, Position, Settings)
}


class StreamSubscriptionInvalidationPublisher:
    """Publish one tenant-free Redis wake-up after a relevant DB transaction commits."""

    def __init__(self, redis: Any) -> None:
        self.redis = redis
        self._installed = False
        self._publish_tasks: set[asyncio.Task] = set()

    def install(self) -> None:
        if self._installed:
            return
        event.listen(Session, "before_flush", self._before_flush)
        event.listen(Session, "do_orm_execute", self._do_orm_execute)
        event.listen(Session, "after_commit", self._after_commit)
        event.listen(Session, "after_rollback", self._after_rollback)
        self._installed = True

    def close(self) -> None:
        if not self._installed:
            return
        event.remove(Session, "before_flush", self._before_flush)
        event.remove(Session, "do_orm_execute", self._do_orm_execute)
        event.remove(Session, "after_commit", self._after_commit)
        event.remove(Session, "after_rollback", self._after_rollback)
        self._installed = False
        for task in self._publish_tasks:
            task.cancel()
        self._publish_tasks.clear()

    @staticmethod
    def _changed(instance: Any, fields: set[str]) -> bool:
        state = inspect(instance)
        return any(state.attrs[field].history.has_changes() for field in fields)

    def _is_relevant(self, instance: Any, *, is_new_or_deleted: bool) -> bool:
        if isinstance(instance, Bot):
            return is_new_or_deleted or self._changed(instance, _BOT_FIELDS)
        if isinstance(instance, Account):
            return is_new_or_deleted or self._changed(instance, _ACCOUNT_FIELDS)
        if isinstance(instance, Position):
            return is_new_or_deleted or self._changed(instance, _POSITION_FIELDS)
        if isinstance(instance, BotProduct):
            return is_new_or_deleted or self._changed(instance, _BOT_PRODUCT_FIELDS)
        if isinstance(instance, BlacklistedCoin):
            return True
        if isinstance(instance, Settings):
            history = inspect(instance).attrs.key.history
            keys = {instance.key, *history.added, *history.deleted}
            return ALLOWED_CATEGORIES_KEY in keys
        return False

    def _before_flush(self, session: Session, _flush_context: Any, _instances: Any) -> None:
        if session.info.get(_SESSION_DIRTY_KEY):
            return
        new_or_deleted = set(session.new) | set(session.deleted)
        candidates = new_or_deleted | set(session.dirty)
        session.info[_SESSION_DIRTY_KEY] = any(
            self._is_relevant(instance, is_new_or_deleted=instance in new_or_deleted)
            for instance in candidates
        )

    @staticmethod
    def _do_orm_execute(execute_state: Any) -> None:
        if not (execute_state.is_update or execute_state.is_delete):
            return
        table = getattr(execute_state.statement, "table", None)
        if table is not None and table.fullname in _RELEVANT_TABLES:
            execute_state.session.info[_SESSION_DIRTY_KEY] = True

    def _after_commit(self, session: Session) -> None:
        if session.in_nested_transaction():
            return
        if not session.info.pop(_SESSION_DIRTY_KEY, False):
            return
        try:
            task = asyncio.get_running_loop().create_task(self._publish())
            self._publish_tasks.add(task)
            task.add_done_callback(self._publish_tasks.discard)
        except RuntimeError:
            logger.warning("Stream subscription invalidation commit had no running event loop")

    @staticmethod
    def _after_rollback(session: Session) -> None:
        if session.in_nested_transaction():
            return
        session.info.pop(_SESSION_DIRTY_KEY, None)

    async def _publish(self) -> None:
        try:
            await self.redis.publish(STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "1")
        except Exception as exc:
            logger.warning("Stream subscription invalidation publish failed; periodic fallback remains active: %s", exc)
