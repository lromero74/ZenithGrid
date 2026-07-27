"""Product metadata and live status reconciliation for the stream supervisor."""

import asyncio
import logging
from collections.abc import Iterable

from app.market_stream.connection import ProductSubscriptionPlan, build_product_subscription_plan
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ProductStatusEvent
from app.market_stream.parity import CandleParityService


logger = logging.getLogger(__name__)


class ProductUniverseCoordinatorMixin:
    def _configure_product_transports(
        self,
        *,
        additional_mappings: Iterable[tuple[str, str]] = (),
    ) -> None:
        mapping = dict(additional_mappings)
        mapping.update(self._product_plan.logical_to_transport)
        if isinstance(self.backfill, BoundedCandleBackfill):
            self.backfill.configure_product_transports(mapping)
        if isinstance(self.parity_service, CandleParityService):
            self.parity_service.configure_product_transports(mapping)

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
            return changed

    def queue_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> None:
        if self._apply_product_statuses(statuses):
            self._product_status_invalidated.set()

    def _apply_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> bool:
        for status in statuses:
            previous = self._status_event_times.get(status.product_id)
            if previous is not None and status.event_time <= previous:
                continue
            self._status_event_times[status.product_id] = status.event_time
            if status.status.lower() == "online" and not status.trading_disabled:
                self._disabled_products.discard(status.product_id)
            else:
                self._disabled_products.add(status.product_id)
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
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream product-status reconciliation failed; retrying: %s", exc)
                self._product_status_invalidated.set()
                await self.sleep(1)
