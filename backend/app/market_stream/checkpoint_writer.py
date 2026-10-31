"""Live checkpoint flush budgeting and trusted-store write orchestration."""

import asyncio
import time
import weakref
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from app.market_stream.models import ClosedCandle


DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH = 1 << 20


@dataclass
class CheckpointFullSendBudget:
    """Bound estimated full-history EVAL argument bytes for one live checkpoint flush."""

    max_bytes: int = DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH
    used_bytes: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.max_bytes, int) or isinstance(self.max_bytes, bool) or self.max_bytes <= 0:
            raise ValueError("full-send byte budget must be a positive integer")
        if self.used_bytes != 0:
            raise ValueError("full-send byte budget must start unused")

    def try_consume(self, argument_bytes: int) -> bool:
        if not isinstance(argument_bytes, int) or isinstance(argument_bytes, bool) or argument_bytes < 0:
            raise ValueError("full-send argument bytes must be a non-negative integer")
        if self.used_bytes == 0 or self.used_bytes + argument_bytes <= self.max_bytes:
            self.used_bytes += argument_bytes
            return True
        return False


class CheckpointWriteMixin:
    """Bounded checkpoint batch planning and trusted live-store write path."""

    async def _save_checkpoints_from_store(
        self,
        candles: Iterable[ClosedCandle],
        store: Any,
        *,
        timeout_seconds: float | None = None,
        full_send_budget: CheckpointFullSendBudget | None = None,
    ) -> None:
        """Trusted pipeline path; snapshot only data needed for incremental planning."""
        trusted_store_ref = weakref.ref(store)
        store = None
        await self._save_checkpoint_history_batch(
            candles,
            timeout_seconds=timeout_seconds,
            trusted_store_ref=trusted_store_ref,
            full_send_budget=full_send_budget,
        )

    async def _save_checkpoint_history_batch(
        self,
        candles: Iterable[ClosedCandle],
        *,
        timeout_seconds: float | None = None,
        histories: Mapping[tuple[str, str], tuple[ClosedCandle, ...]] | None = None,
        trusted_store_ref: Any = None,
        full_send_budget: CheckpointFullSendBudget | None = None,
    ) -> None:
        from app.market_stream.checkpoint_planner import plan_checkpoint_op

        hooks = self._checkpoint_writer_hooks()
        if self.read_only:
            raise RuntimeError("checkpoint store is read-only")
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("checkpoint timeout_seconds must be positive")
        deadline = (
            asyncio.get_running_loop().time() + timeout_seconds
            if timeout_seconds is not None
            else None
        )
        fast = hooks["incremental_enabled"]()
        now = time.monotonic()
        self._forced_used_this_call = 0
        planned = []
        histories = histories or {}
        trusted_store = trusted_store_ref() if trusted_store_ref is not None else None
        planned = [
            plan_checkpoint_op(
                self, candle, histories, fast=fast, now=now, trusted_store=trusted_store,
                encode_candle=hooks["encode_candle"],
                decide_shape=hooks["decide_shape"],
                suffix_token=hooks["suffix_token"],
                token_suffix_len=hooks["token_suffix_len"],
                forced_heal_cap=hooks["forced_heal_cap"],
            )
            for candle in candles
        ]
        # No mutable CandleStore reference survives the first Redis await.
        trusted_store = None

        deferred_series: list[tuple[str, str]] = []
        for offset in range(0, len(planned), hooks["batch_size"]):
            batch = planned[offset:offset + hooks["batch_size"]]
            send_batch = []
            deferred = []
            for op in batch:
                if full_send_budget is not None and op["kind"] in ("full", "forced", "diverted"):
                    estimated_bytes = self._op_bytes(op)
                    if not full_send_budget.try_consume(estimated_bytes):
                        deferred.append(op)
                        if op["kind"] == "forced":
                            self._forced_next[tuple(op["series"])] = now
                        self._incr["full_deferred"] += 1
                        self._incr["full_deferred_bytes"] += estimated_bytes
                        continue
                send_batch.append(op)
            deferred_series.extend(tuple(op["series"]) for op in deferred)
            declining: list[dict[str, Any]] = []
            full_sent: list[dict[str, Any]] = []
            try:
                results = (
                    await self._execute_batch(send_batch, deadline, len(planned) - offset)
                    if send_batch else []
                )
            except hooks["batch_error_type"] as exc:
                for item in planned[offset:]:
                    if item["kind"] == "forced":
                        self._forced_next[tuple(item["series"])] = now
                if full_send_budget is None:
                    raise
                failed_series = tuple(dict.fromkeys(
                    deferred_series + [tuple(item["series"]) for item in planned[offset:]]
                ))
                raise hooks["batch_error_type"](
                    str(exc), failed_count=len(failed_series), failed_series=failed_series
                ) from exc
            for op, result in zip(send_batch, results):
                if op["kind"] == "incr":
                    if result == -1:
                        if trusted_store_ref is None:
                            fallback_history = tuple(histories.get(tuple(op["series"]), ()))
                        else:
                            live_store = trusted_store_ref()
                            if live_store is None:
                                raise hooks["batch_error_type"](
                                    "trusted candle store disappeared during checkpoint write",
                                    failed_count=len(planned) - offset,
                                )
                            fallback_history = tuple(live_store.get_history(*op["series"]))
                            if fallback_history:
                                # A concurrent append may have made this snapshot
                                # newer; the store tail is the current authority.
                                op["payload"] = hooks["encode_candle"](fallback_history[-1])
                        op["history"] = self._encode_checkpoint_history(
                            tuple(op["series"]), fallback_history
                        )
                        declining.append(op)
                    else:
                        series_desc = self._flush_desc.get(op["series"])
                        if series_desc is not None:
                            self._flush_desc[op["series"]] = hooks["advance_descriptor"](
                                series_desc, shape=op["shape"], slice_starts=op["slice_starts"],
                                candle_start=op["candle_start"], new_digest=op["new_hash"],
                                tail_raw=op["payload"], window_length=op.get("window_length"),
                            )
                        self._incr["incremental"] += 1
                elif op["kind"] in ("forced", "diverted"):
                    full_sent.append(op)
                    self._incr[op["kind"]] += 1
                elif op["kind"] == "full":
                    full_sent.append(op)
                    self._incr["full"] += 1
                else:
                    self._incr["set"] += 1
            if full_send_budget is not None and declining:
                allowed_declining = []
                for op in declining:
                    estimated_bytes = self._op_bytes({**op, "kind": "full"})
                    if not full_send_budget.try_consume(estimated_bytes):
                        deferred_series.append(tuple(op["series"]))
                        self._incr["full_deferred"] += 1
                        self._incr["full_deferred_bytes"] += estimated_bytes
                    else:
                        allowed_declining.append(op)
                declining = allowed_declining
            if declining or (fast and full_sent):
                try:
                    await self._heal_batch(declining, full_sent, deadline, len(planned) - offset)
                except hooks["batch_error_type"] as exc:
                    for item in full_sent:
                        if item["kind"] == "forced":
                            self._forced_next[tuple(item["series"])] = now
                    if full_send_budget is None:
                        raise
                    failed_series = tuple(dict.fromkeys(
                        deferred_series + [tuple(item["series"]) for item in planned[offset:]]
                    ))
                    raise hooks["batch_error_type"](
                        str(exc), failed_count=len(failed_series), failed_series=failed_series
                    ) from exc
        if deferred_series:
            failed_series = tuple(dict.fromkeys(deferred_series))
            raise hooks["batch_error_type"](
                f"checkpoint full-send budget deferred {len(failed_series)} series",
                failed_count=len(failed_series),
                failed_series=failed_series,
                budget_deferred=True,
            )
