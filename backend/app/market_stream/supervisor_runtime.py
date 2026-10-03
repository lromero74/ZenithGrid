"""Socket, recovery-exercise, and health runtime for the stream supervisor."""

import asyncio
import inspect
import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.market_stream.acceptance import ACCEPTANCE_TTL_SECONDS
from app.market_stream.close_capture import merge_capture_telemetry
from app.market_stream.coinbase_protocol import ProtocolParseError, parse_coinbase_message
from app.market_stream.connection import (
    assign_logical_products_to_shards,
    build_subscription_messages,
    channels_for_source,
    send_subscription_messages,
)
from app.market_stream.recovery_exercise import (
    RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS,
    RECOVERY_EXERCISE_COOLDOWN_SECONDS,
    RECOVERY_EXERCISE_RESULT_TTL_SECONDS,
    RECOVERY_EXERCISE_VERSION,
    STREAM_RECOVERY_EXERCISE_COOLDOWN_KEY,
    RecoveryExerciseCommand,
    parse_recovery_exercise_command,
    recovery_exercise_result_key,
    recovery_exercise_telemetry_rejection_reason,
)
from app.market_stream.source_subscriptions import apply_source_subscription_deltas, begin_uncovered_observation
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)

COINBASE_MARKET_DATA_URL = "wss://advanced-trade-ws.coinbase.com"
SHADOW_TELEMETRY_TIMEOUT_SECONDS = 2.0


class StreamSupervisorRuntimeMixin:
    """Keep socket processing and recovery proof separate from lifecycle orchestration."""

    async def _publish_recovery_exercise_result(self, token: str, result: dict[str, Any]) -> None:
        await self.redis.set(
            recovery_exercise_result_key(token),
            json.dumps(result, separators=(",", ":")),
            ex=RECOVERY_EXERCISE_RESULT_TTL_SECONDS,
        )

    async def _reject_recovery_exercise(
        self,
        command: RecoveryExerciseCommand,
        reason: str,
        checked_at: datetime,
    ) -> bool:
        await self._publish_recovery_exercise_result(command.token, {
            "version": RECOVERY_EXERCISE_VERSION,
            "status": "rejected",
            "token": command.token,
            "reason": reason,
            "rejected_at": checked_at.isoformat(),
        })
        return False

    def _recovery_exercise_rejection_reason(
        self,
        command: RecoveryExerciseCommand,
        checked_at: datetime,
        acceptance: dict[str, Any],
        health: dict[str, Any],
    ) -> str | None:
        age_seconds = (checked_at - command.requested_at).total_seconds()
        if not 0 <= age_seconds <= RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS:
            return "stale_command"
        if not self.config.shadow_mode or self.config.execution_enabled:
            return "shadow_only"
        if self.shadow_close_capture_writer is not None and self.shadow_close_capture_writer.pending_count:
            return "shadow_capture_pending"
        telemetry_reason = recovery_exercise_telemetry_rejection_reason(
            health,
            acceptance,
            command.shard_id,
        )
        if telemetry_reason is not None:
            return telemetry_reason
        if self.candle_pipeline.get_gap_requirements():
            return "existing_gap"
        if not all(
            (command.shard_id, source_id) in self._active_websockets
            for source_id in range(self.config.market_trade_sources)
        ):
            return "shard_not_connected"
        generation = self.acceptance_tracker.window_started_at if self.acceptance_tracker is not None else None
        if not isinstance(generation, datetime) or self._live_shard_generations.get(command.shard_id) != generation:
            return "shard_not_live_in_evidence_generation"
        if self._pending_reconnect_recoveries or self._active_recovery_exercise is not None:
            return "recovery_already_pending"
        if checked_at.second > 15:
            return "unsafe_minute_window"
        bucket_end = ((int(checked_at.timestamp()) // 60) + 1) * 60
        shard_timeframes = {
            timeframe
            for product_id, timeframe in self._requirements
            if product_id in self._shard_products[command.shard_id]
        }
        if any(
            timeframe != "ONE_MINUTE" and bucket_end % TIMEFRAME_MAP[timeframe] == 0
            for timeframe in shard_timeframes
        ):
            return "unsafe_timeframe_boundary"
        return None

    async def _handle_recovery_exercise_message(
        self,
        raw: Any,
        *,
        received_at: datetime | None = None,
    ) -> bool:
        checked_at = received_at or datetime.now(timezone.utc)
        try:
            command = parse_recovery_exercise_command(raw)
        except ValueError as exc:
            logger.warning("Rejected malformed stream recovery exercise command: %s", exc)
            return False
        if self.acceptance_tracker is None or not self._requirements:
            return await self._reject_recovery_exercise(command, "acceptance_unavailable", checked_at)
        if not self.recovery_exercise_authorizer(command):
            return await self._reject_recovery_exercise(command, "operator_authority_missing", checked_at)
        acceptance = self.acceptance_tracker.snapshot(now=checked_at)
        health = self.health.snapshot()
        reason = self._recovery_exercise_rejection_reason(command, checked_at, acceptance, health)
        if reason is not None:
            return await self._reject_recovery_exercise(command, reason, checked_at)
        cooldown_claimed = await self.redis.set(
            STREAM_RECOVERY_EXERCISE_COOLDOWN_KEY,
            command.token,
            ex=RECOVERY_EXERCISE_COOLDOWN_SECONDS,
            nx=True,
        )
        if not cooldown_claimed:
            return await self._reject_recovery_exercise(command, "cooldown_active", checked_at)
        shard_health = health.get("shards", {}).get(
            str(command.shard_id),
            health.get("shards", {}).get(command.shard_id, {}),
        )
        result = {
            "version": RECOVERY_EXERCISE_VERSION,
            "status": "accepted",
            "token": command.token,
            "shard_id": command.shard_id,
            "accepted_at": checked_at.isoformat(),
            "baseline_reconnects": health.get("reconnects", 0),
            "baseline_shard_reconnects": shard_health.get("reconnects", 0),
            "baseline_repaired_gap_count": acceptance.get("repaired_gap_count", 0),
            "baseline_reconnect_recovery_count": acceptance.get("reconnect_recovery_count", 0),
        }
        self._active_recovery_exercise = result
        self._active_recovery_exercise_disconnected_sources.clear()
        try:
            websockets = tuple(
                self._active_websockets[(command.shard_id, source_id)]
                for source_id in range(self.config.market_trade_sources)
            )
            await asyncio.gather(*(
                self.wait_for(
                    websocket.close(code=1012, reason="bounded operator recovery exercise"),
                    timeout=5,
                )
                for websocket in websockets
            ))
        except Exception as exc:
            if self._active_recovery_exercise is None:
                return True
            self._active_recovery_exercise = None
            self._active_recovery_exercise_disconnected_sources.clear()
            self._pending_recovery_exercise_completion = None
            logger.warning("Stream recovery exercise could not close shard %s: %s", command.shard_id, exc)
            return await self._reject_recovery_exercise(command, "socket_close_failed", checked_at)
        if self._active_recovery_exercise is None:
            return True
        await self._publish_recovery_exercise_result(command.token, result)
        logger.warning("Accepted bounded operator recovery exercise for stream shard %s", command.shard_id)
        return True

    async def _subscribe_missing_products(self) -> None:
        required_products = {product_id for product_id, _timeframe in self._requirements}
        status_watch_products = self._disabled_products & set(self._product_universe)
        transport_products = required_products | status_watch_products
        self._ensure_product_plan(transport_products)
        planned_shards = assign_logical_products_to_shards(
            self._product_plan,
            transport_products,
            self._shard_products,
        )
        for shard_id, planned in planned_shards.items():
            if planned != self._shard_products[shard_id]:
                self._shard_products[shard_id] = planned
                for source_id in range(self.config.market_trade_sources):
                    self._source_update_events[(shard_id, source_id)].set()
        self.health.retain_products(tuple(sorted(required_products)))
        self.health.register_products(tuple(sorted(required_products)))

        await apply_source_subscription_deltas(
            shard_products=self._shard_products,
            source_count=self.config.market_trade_sources,
            socket_products=self._socket_products,
            source_logical_products=self._source_logical_products,
            source_live_trade_products=self._source_live_trade_products,
            product_plan=self._product_plan,
            active_websockets=self._active_websockets,
            source_locks=self._source_locks,
            health=self.health,
            chunk_size=self.config.subscribe_chunk_size,
            delay_seconds=self.config.subscribe_delay_seconds,
            sleep=self.sleep,
            websocket_jwt_provider=self.websocket_jwt_provider,
        )

    async def _run_shard(self, shard_id: int, products: tuple[str, ...] | None = None, *, source_id: int = 0) -> None:
        source_key = (shard_id, source_id)
        channels = channels_for_source(shard_id, source_id)
        async with self._reconcile_lock:
            if products:
                self._shard_products[shard_id].update(products)
            self._ensure_product_plan(self._shard_products[shard_id])
        self.health.register_products(tuple(sorted(self._shard_products[shard_id])))
        reconnect_attempt = 0
        while True:
            while not self._shard_products[shard_id]:
                await self._source_update_events[source_key].wait()
                self._source_update_events[source_key].clear()
            handshake_locked = False
            try:
                await self._connection_start_lock.acquire()
                handshake_locked = True
                async with self.connect(COINBASE_MARKET_DATA_URL) as websocket:
                    await self.candle_pipeline.set_close_source_active(source_key, active=True)
                    async with self._source_locks[source_key]:
                        self._source_live_trade_products[source_key].clear()
                        self._source_first_live_trade_buckets[source_key].clear()
                        connected_products = tuple(sorted(self._shard_products[shard_id]))
                        transport_products = self._product_plan.transport_products(connected_products)
                        jwt = await self.websocket_jwt_provider() if self.websocket_jwt_provider is not None else None
                        messages = build_subscription_messages(
                            transport_products,
                            self.config.subscribe_chunk_size,
                            jwt=jwt,
                            **({} if channels is None else {"channels": channels}),
                        )
                        self.health.record_connected(shard_id, len(connected_products), source_id=source_id)
                        await send_subscription_messages(
                            websocket,
                            messages,
                            self.config.subscribe_delay_seconds,
                            sleep=self.sleep,
                        )
                        self.health.record_subscription_requested(
                            shard_id, connected_products, source_id=source_id,
                        )
                        await begin_uncovered_observation(
                            connected_products=connected_products,
                            health=self.health,
                            candle_pipeline=self.candle_pipeline,
                            observed_products=self._transport_observed_products,
                            ever_observed_products=self._ever_observed_products,
                        )
                        self._active_websockets[source_key] = websocket
                        self._socket_products[source_key] = set(transport_products)
                        self._source_logical_products[source_key] = set(connected_products)
                        await self.capture_initial_evidence_restart_backlog()
                    self._connection_start_lock.release()
                    handshake_locked = False
                    async for raw_message in websocket:
                        raw_size = len(raw_message.encode()) if isinstance(raw_message, str) else len(raw_message)
                        self.health.record_raw_message(raw_size)
                        try:
                            message = parse_coinbase_message(raw_message)
                        except ProtocolParseError as exc:
                            self.health.record_parse_failure()
                            if self.health.parse_failures == 1 or self.health.parse_failures % 100 == 0:
                                logger.warning("Coinbase stream parse failure on shard %s: %s", shard_id, exc)
                            continue
                        message = self._product_plan.expand_message(
                            message,
                            allowed_products=self._source_logical_products[source_key],
                        )
                        received_at = datetime.now(timezone.utc)
                        await self.quarantine_uncovered_snapshot_buckets(
                            message,
                            source_key=source_key,
                            observed_at=received_at,
                        )
                        await self.quarantine_startup_first_live_buckets(
                            message,
                            source_key=source_key,
                            observed_at=received_at,
                        )
                        self.record_live_trade_observations(message, source_key)
                        sequence_gaps = self.health.record_message(
                            message,
                            received_at=received_at,
                            shard_id=shard_id,
                            source_id=source_id,
                        )
                        if sequence_gaps:
                            uncovered = self.health.products_without_confirmation(sequence_gaps)
                            if uncovered:
                                self._transport_observed_products.difference_update(uncovered)
                                await self.candle_pipeline.quarantine_products(
                                    uncovered,
                                    observed_at=received_at,
                                )
                            raise RuntimeError("Coinbase stream source sequence gap")
                        source_gap_products = self.update_source_trade_observations(message, source_key)
                        if source_gap_products:
                            logger.warning(
                                "Coinbase stream shard %s source %s observed incomplete Exchange trade IDs for %s",
                                shard_id,
                                source_id,
                                ", ".join(source_gap_products),
                            )
                            desired_products = set(self._desired_eligible_products)
                            subscribed_products = tuple(sorted(self._shard_products[shard_id] & desired_products))
                            await self.recover_source_trade_gaps(
                                source_key=source_key,
                                product_ids=source_gap_products,
                                received_at=received_at,
                                source_published_at=message.published_at,
                                subscribed_products=subscribed_products,
                            )
                        if message.statuses:
                            self.queue_product_statuses(message.statuses)
                        if message.tickers:
                            await self.candle_pipeline.process_tickers(message.tickers)
                        desired_products = set(self._desired_eligible_products)
                        subscribed_products = tuple(sorted(self._shard_products[shard_id] & desired_products))
                        published = await self.candle_pipeline.process_trades(
                            message.trades,
                            received_at=received_at,
                            source_published_at=message.published_at,
                            source_key=source_key,
                            product_ids=subscribed_products,
                            sweep_rollups=message.heartbeat,
                        )
                        acceptance_active = self.requirement_loader is None or bool(self._requirements)
                        if self.acceptance_tracker is not None and acceptance_active and message.trades:
                            acceptance_trades = tuple(
                                trade for trade in message.trades
                                if (
                                    trade.product_id,
                                    int(trade.event_time.timestamp() // TIMEFRAME_MAP["ONE_MINUTE"])
                                    * TIMEFRAME_MAP["ONE_MINUTE"],
                                ) not in self._startup_quarantined_acceptance_buckets
                            )
                            self.acceptance_tracker.record_trades(acceptance_trades)
                        await self.handle_published_candles(
                            published,
                            published_at=received_at,
                            provisional=await self._drain_pipeline_provisional_closes(),
                        )
                        if not message.unknown:
                            generation = (
                                self.acceptance_tracker.window_started_at
                                if self.acceptance_tracker is not None
                                else None
                            )
                            if isinstance(generation, datetime):
                                self._live_shard_generations[shard_id] = generation
                            reconnect_attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream shard %s source %s disconnected: %s", shard_id, source_id, exc)
            finally:
                if handshake_locked:
                    self._connection_start_lock.release()
                lost_products = self.health.record_disconnected(shard_id, source_id=source_id)
                async with self._source_locks[source_key]:
                    self._active_websockets.pop(source_key, None)
                    self._socket_products[source_key].clear()
                    self._source_logical_products[source_key].clear()
                    self._source_live_trade_products[source_key].clear()
                    self._source_last_trade_ids[source_key].clear()
                    self._source_trade_gap_targets[source_key].clear()
                    self._snapshot_quarantine_buckets = {
                        bucket for bucket in self._snapshot_quarantine_buckets if bucket[0] != source_key
                    }
                    self._failed_source_trade_gaps = {
                        key for key in self._failed_source_trade_gaps if key[0] != source_key
                    }
                await self.candle_pipeline.set_close_source_active(source_key, active=False)
                active_exercise = self._active_recovery_exercise
                if active_exercise is not None and active_exercise.get("shard_id") == shard_id:
                    self._active_recovery_exercise_disconnected_sources.add(source_key)
                if lost_products:
                    self._transport_observed_products.difference_update(lost_products)
                    generation = (
                        self.acceptance_tracker.window_started_at
                        if self.acceptance_tracker is not None
                        else None
                    )
                    if isinstance(generation, datetime) and self._live_shard_generations.get(shard_id) == generation:
                        self._pending_reconnect_recoveries.add(shard_id)
                try:
                    dropped = 0
                    if lost_products:
                        if self.acceptance_tracker is not None:
                            self.acceptance_tracker.begin_reconnect_recovery(
                                lost_products,
                                observed_at=datetime.now(timezone.utc),
                            )
                        dropped = await self.candle_pipeline.quarantine_products(
                            lost_products,
                            observed_at=datetime.now(timezone.utc),
                            reconnect_recovery=True,
                        )
                    if isinstance(dropped, int) and dropped:
                        logger.warning(
                            "Coinbase stream shard %s source %s quarantined %s incomplete candle buckets",
                            shard_id, source_id, dropped,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Coinbase stream shard %s source %s candle quarantine failed: %s",
                        shard_id, source_id, exc,
                    )
            self.health.record_reconnect(shard_id, source_id=source_id)
            base_delay = min(2 ** min(reconnect_attempt, 10), self.config.reconnect_max_seconds)
            delay = min(base_delay * self.jitter(0.8, 1.2), self.config.reconnect_max_seconds)
            reconnect_attempt = min(reconnect_attempt + 1, 10)
            await self.sleep(delay)

    async def _publish_health(self) -> None:
        interval = max(1.0, min(5.0, self.config.stale_after_seconds / 2))
        while True:
            checked_at = datetime.now(timezone.utc)
            if self.acceptance_tracker is not None:
                try:
                    if self.requirement_loader is None or self._requirements:
                        generation_before = self.acceptance_tracker.window_started_at
                        evidence_before = self.acceptance_tracker.evidence_started_at
                        if not self._acceptance_requirements or self._acceptance_requirements == self._requirements:
                            degraded, warming, restart_recovery = await self.candle_pipeline.get_acceptance_state()
                        else:
                            degraded, warming, restart_recovery = await self.candle_pipeline.get_acceptance_state_for(
                                self._acceptance_requirements,
                            )
                        await self.capture_initial_evidence_restart_backlog(
                            restart_recovery,
                            initial_gap_baseline=degraded,
                        )
                        self.acceptance_tracker.observe(
                            degraded_series=degraded,
                            warming_series=warming,
                            restart_recovery=restart_recovery,
                            recovery_exercise_pending=self._active_recovery_exercise is not None,
                            now=checked_at,
                        )
                        # Only a genuine discontinuity (e.g. continuity gap) changes the
                        # window generation now; ordinary warming/restart pauses must not.
                        genuinely_reset = self.acceptance_tracker.window_started_at != generation_before
                        initial_evidence_ready = (
                            evidence_before is None
                            and self.acceptance_tracker.evidence_started_at is not None
                        )
                        if genuinely_reset and self.parity_service is not None:
                            self.parity_service.reset_evidence(self.acceptance_tracker.window_started_at)
                        elif initial_evidence_ready and self.parity_service is not None:
                            self.parity_service.reset_evidence(self.acceptance_tracker.evidence_started_at)
                        if genuinely_reset:
                            self._pending_reconnect_recoveries.clear()
                            self._live_shard_generations.clear()
                        else:
                            await self._record_recovered_reconnects(degraded, warming, checked_at=checked_at)
                    if self._acceptance_ticks % 4 == 0:
                        await self.acceptance_tracker.publish(
                            self.redis, ttl_seconds=ACCEPTANCE_TTL_SECONDS, now=checked_at,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Coinbase stream acceptance publication failed: %s", exc)
                self._acceptance_ticks += 1
            try:
                if self.shadow_evaluation_coordinator is not None:
                    try:
                        evidence_started_at = (
                            self.acceptance_tracker.evidence_started_at
                            if self.acceptance_tracker is not None
                            and self.acceptance_tracker.evidence_started_at is not None
                            else None
                        )
                        telemetry = await self.wait_for(
                            self.shadow_evaluation_coordinator.telemetry(evidence_started_at),
                            timeout=SHADOW_TELEMETRY_TIMEOUT_SECONDS,
                        )
                        telemetry = merge_capture_telemetry(self.shadow_close_capture_writer, telemetry)
                        self.health.record_shadow_evaluation(telemetry)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self.shadow_evaluation_telemetry_failures += 1
                        self.health.record_shadow_evaluation_failure()
                        logger.warning("Coinbase shadow evaluation telemetry failed: %s", exc)
                if self.route_ownership_controller is not None:
                    try:
                        self.health.record_execution(self.route_ownership_controller.execution_telemetry())
                    except Exception as exc:
                        self.health.record_execution_failure()
                        logger.warning("Coinbase stream execution telemetry failed: %s", exc)
                if self.rest_budget is not None:
                    self.health.record_rest_budget(self.rest_budget.snapshot())
                self.health.record_repair_telemetry(self.repair_telemetry())
                if self._external is not None:
                    self.health.record_external_source(self._external.telemetry())
                checkpoints = getattr(self.candle_pipeline, "checkpoints", None)
                telemetry = getattr(checkpoints, "incremental_telemetry", None)
                if callable(telemetry):
                    # Awaitable-safe: the real store answers synchronously,
                    # but an AsyncMock store answers a coroutine that must
                    # not leak un-awaited (RuntimeWarning).
                    snapshot = telemetry()
                    if inspect.isawaitable(snapshot):
                        snapshot = await snapshot
                    self.health.record_checkpoint_telemetry(snapshot)
                self._record_candle_health()
                await self.health.publish(self.redis, ttl_seconds=max(15, self.config.stale_after_seconds * 3))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream health publish failed: %s", exc)
            await self.sleep(interval)

    async def _record_recovered_reconnects(
        self,
        degraded: set[tuple[str, str]],
        warming: set[tuple[str, str]],
        *,
        checked_at: datetime | None = None,
    ) -> None:
        await self._publish_pending_recovery_exercise_completion()
        if self.acceptance_tracker is None:
            return
        subscription = self.health.snapshot().get("subscription", {})
        if subscription.get("coverage_pct") != 100.0 or subscription.get("redundant_coverage_pct") != 100.0:
            return
        unavailable = degraded | warming
        exercised_shard = (
            self._active_recovery_exercise.get("shard_id")
            if self._active_recovery_exercise is not None
            else None
        )
        exercised_recovery_ready = (
            isinstance(exercised_shard, int)
            and all(
                (exercised_shard, source_id) in self._active_recovery_exercise_disconnected_sources
                for source_id in range(self.config.market_trade_sources)
            )
        )
        recovery_candidates = set(self._pending_reconnect_recoveries)
        if exercised_recovery_ready:
            recovery_candidates.add(exercised_shard)
        if not recovery_candidates:
            return
        recovered_shards = []
        for shard_id in sorted(recovery_candidates):
            shard_requirements = {
                key for key in self._requirements
                if key[0] in self._shard_products[shard_id]
            }
            if (
                shard_requirements
                and all(
                    (shard_id, source_id) in self._active_websockets
                    for source_id in range(self.config.market_trade_sources)
                )
                and not (shard_requirements & unavailable)
            ):
                recovered_shards.append(shard_id)
        for shard_id in recovered_shards:
            self._pending_reconnect_recoveries.discard(shard_id)
            recovered_at = checked_at or datetime.now(timezone.utc)
            self.acceptance_tracker.record_reconnect_recovery(
                self._shard_products[shard_id],
                observed_at=recovered_at,
            )
            active = self._active_recovery_exercise
            if active is not None and active.get("shard_id") == shard_id:
                self._pending_recovery_exercise_completion = {
                    **active,
                    "status": "completed",
                    "completed_at": recovered_at.isoformat(),
                }
        await self._publish_pending_recovery_exercise_completion()

    async def _publish_pending_recovery_exercise_completion(self) -> None:
        completion = self._pending_recovery_exercise_completion
        if completion is None:
            return
        try:
            await self._publish_recovery_exercise_result(completion["token"], completion)
        except Exception as exc:
            logger.warning("Stream recovery exercise completion publication failed: %s", exc)
            return
        self._pending_recovery_exercise_completion = None
        active = self._active_recovery_exercise
        if active is not None and active.get("token") == completion["token"]:
            self._active_recovery_exercise = None
            self._active_recovery_exercise_disconnected_sources.clear()
