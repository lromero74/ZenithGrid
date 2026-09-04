"""Product metadata and live status reconciliation for the stream supervisor."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from collections.abc import Iterable

from app.market_stream.connection import ProductSubscriptionPlan, build_product_subscription_plan
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ProductStatusEvent, is_valid_product_id
from app.market_stream.parity import CandleParityService


logger = logging.getLogger(__name__)
PRODUCT_STATUS_CHECKPOINT_KEY = "zenith:market-stream:product-status"
PRODUCT_STATUS_CHECKPOINT_TTL_SECONDS = 7200
MAX_PRODUCT_STATUS_CHECKPOINTS = 5000
PRODUCT_STATUS_FUTURE_TOLERANCE_SECONDS = 60


class ProductUniverseCoordinatorMixin:
    _product_status_checkpoint_generation = 0
    _product_status_checkpoint_dirty = False

    async def _restore_product_status_checkpoint(self) -> int:
        raw = await self.redis.get(PRODUCT_STATUS_CHECKPOINT_KEY)
        if raw is None:
            return 0
        try:
            if isinstance(raw, bytes):
                raw = raw.decode()
            if not isinstance(raw, str):
                raise ValueError("checkpoint must be encoded text")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("checkpoint must be an object")
            statuses = payload.get("statuses")
            if (
                type(payload.get("version")) is not int
                or payload["version"] != 1
                or not isinstance(statuses, dict)
                or len(statuses) > MAX_PRODUCT_STATUS_CHECKPOINTS
            ):
                raise ValueError("checkpoint has an unsupported schema or size")
            checked_at = datetime.now(timezone.utc)
            restored_times = {}
            restored_disabled = set()
            for product_id, state in statuses.items():
                if (
                    not is_valid_product_id(product_id)
                    or not isinstance(state, dict)
                    or not isinstance(state.get("disabled"), bool)
                ):
                    raise ValueError("checkpoint contains an invalid product status")
                if product_id not in self._product_universe:
                    continue
                event_time = datetime.fromisoformat(state.get("event_time"))
                if event_time.tzinfo is None or event_time.utcoffset() is None:
                    raise ValueError("checkpoint status time must be timezone-aware")
                age_seconds = (checked_at - event_time).total_seconds()
                if (
                    age_seconds < -PRODUCT_STATUS_FUTURE_TOLERANCE_SECONDS
                    or age_seconds > PRODUCT_STATUS_CHECKPOINT_TTL_SECONDS
                ):
                    continue
                restored_times[product_id] = event_time
                if state["disabled"]:
                    restored_disabled.add(product_id)
        except (TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            if self.config.execution_enabled:
                raise RuntimeError("stream execution product-status checkpoint is invalid") from exc
            logger.warning("Ignoring invalid streaming product-status checkpoint: %s", exc)
            return 0
        self._status_event_times.update(restored_times)
        self._disabled_products.update(restored_disabled)
        self._disabled_products.intersection_update(self._product_universe)
        return len(restored_times)

    async def _persist_product_status_checkpoint(self) -> int:
        generation = self._product_status_checkpoint_generation
        statuses = {
            product_id: {
                "disabled": product_id in self._disabled_products,
                "event_time": event_time.isoformat(),
            }
            for product_id, event_time in sorted(self._status_event_times.items())
            if product_id in self._product_universe
        }
        if len(statuses) > MAX_PRODUCT_STATUS_CHECKPOINTS:
            raise RuntimeError("streaming product-status checkpoint exceeds bounded capacity")
        payload = json.dumps({"version": 1, "statuses": statuses}, separators=(",", ":"))
        await self.redis.set(
            PRODUCT_STATUS_CHECKPOINT_KEY,
            payload,
            ex=PRODUCT_STATUS_CHECKPOINT_TTL_SECONDS,
        )
        if generation == self._product_status_checkpoint_generation:
            self._product_status_checkpoint_dirty = False
        return len(statuses)

    def _configure_product_transports(
        self,
        *,
        additional_mappings: Iterable[tuple[str, str]] = (),
    ) -> None:
        mapping = dict(additional_mappings)
        mapping.update(self._product_plan.logical_to_transport)
        if isinstance(self.backfill, BoundedCandleBackfill):
            self.backfill.configure_product_transports(mapping)
        if isinstance(self.canonical_backfill, BoundedCandleBackfill):
            self.canonical_backfill.configure_product_transports(mapping)
        if isinstance(self.parity_service, CandleParityService):
            self.parity_service.configure_product_transports(mapping)
        pipeline = getattr(self, "candle_pipeline", None)
        configure_pipeline = getattr(pipeline, "configure_product_transports", None)
        if callable(configure_pipeline):
            configure_pipeline(mapping)

    async def refresh_product_universe(self) -> bool:
        candidate_plan = build_product_subscription_plan(await self.product_loader())
        if not self._pinned_product_transports:
            self._pinned_product_transports.update(self._product_plan.logical_to_transport)
        candidate_mapping = dict(candidate_plan.logical_to_transport)
        for logical_product, transport_product in candidate_plan.logical_to_transport:
            self._pinned_product_transports.setdefault(logical_product, transport_product)
        retained_mappings = tuple(
            (logical_product, self._pinned_product_transports[logical_product])
            for logical_product in candidate_plan.logical_products
            if candidate_mapping.get(self._pinned_product_transports[logical_product])
            == self._pinned_product_transports[logical_product]
        )
        refreshed_plan = ProductSubscriptionPlan(
            tuple(logical_product for logical_product, _transport in retained_mappings),
            retained_mappings,
        )
        refreshed = refreshed_plan.logical_products
        if not refreshed:
            raise RuntimeError("Coinbase stream product refresh returned no eligible products")
        async with self._product_reconcile_lock:
            async with self._reconcile_lock:
                universe_changed = refreshed != self._product_universe or refreshed_plan != self._product_plan
                active_requirement_products = {
                    product_id for product_id, _timeframe in self._requirements
                }
                previous_mappings = tuple(
                    (product_id, self._pinned_product_transports.get(product_id, product_id))
                    for product_id in sorted(active_requirement_products)
                )
                self._product_plan = refreshed_plan
                self._configure_product_transports(additional_mappings=previous_mappings)
                retained = set(refreshed)
                self._disabled_products.intersection_update(retained)
                self._status_event_times = {
                    product_id: event_time
                    for product_id, event_time in self._status_event_times.items()
                    if product_id in retained
                }
                self._product_universe = refreshed
                desired = tuple(product_id for product_id in refreshed if product_id not in self._disabled_products)
                self._desired_eligible_products = desired
                try:
                    index_changed = await self._reconcile_subscriptions_locked(desired)
                except Exception:
                    self._subscription_invalidated.set()
                    raise
            return universe_changed or index_changed

    async def _reconcile_product_universe(self) -> None:
        while True:
            await self.sleep(self.config.product_reconcile_seconds)
            try:
                await self.refresh_product_universe()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream product-universe reconciliation failed: %s", exc)

    async def reconcile_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> bool:
        async with self._product_reconcile_lock:
            changed = self._apply_product_statuses(statuses)
            if changed:
                await self.reconcile_subscriptions(eligible_products=self._desired_eligible_products)
            if self._product_status_checkpoint_dirty:
                await self._persist_product_status_checkpoint()
            return changed

    def queue_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> None:
        changed = self._apply_product_statuses(statuses)
        if changed or self._product_status_checkpoint_dirty:
            self._product_status_invalidated.set()

    def _apply_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> bool:
        observed_newer_status = False
        for status in statuses:
            previous = self._status_event_times.get(status.product_id)
            if previous is not None and status.event_time <= previous:
                continue
            observed_newer_status = True
            self._status_event_times[status.product_id] = status.event_time
            if status.status.lower() == "online" and not status.trading_disabled:
                self._disabled_products.discard(status.product_id)
            else:
                self._disabled_products.add(status.product_id)
        if observed_newer_status:
            self._product_status_checkpoint_generation += 1
            self._product_status_checkpoint_dirty = True
        desired = tuple(
            product_id
            for product_id in self._product_universe
            if product_id not in self._disabled_products
        )
        changed = desired != self._desired_eligible_products
        self._desired_eligible_products = desired
        return changed

    async def _reconcile_pending_product_statuses(self) -> None:
        while True:
            await self._product_status_invalidated.wait()
            self._product_status_invalidated.clear()
            try:
                await self.reconcile_subscriptions(eligible_products=self._desired_eligible_products)
                if self._product_status_checkpoint_dirty:
                    await self._persist_product_status_checkpoint()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream product-status reconciliation failed; retrying: %s", exc)
                self._product_status_invalidated.set()
                await self.sleep(1)
