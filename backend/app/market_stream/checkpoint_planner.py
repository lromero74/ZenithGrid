"""Synchronous checkpoint planning, separated from Redis execution."""

from collections.abc import Callable, Mapping
from typing import Any

from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP


def prepare_shape5_from_store(
    store: Any,
    series: tuple[str, str],
    desc: Any,
    candle: ClosedCandle,
    payload: str,
    capacity: int,
    *,
    token_suffix_len: int,
    encode_candle: Callable[[ClosedCandle], str],
    suffix_token: Callable[[list[str]], str],
) -> tuple[str, str, list[int], list[str], int, str, str] | None:
    """Plan sparse catch-up from bounded immutable store snapshots."""
    if store.candle_at(*series, desc.tail) is None:
        return None
    token_len = min(token_suffix_len, desc.hlen - 1)
    prior_items = store.window_ending_before(*series, before=desc.tail + 1, limit=token_len)
    if len(prior_items) != token_len or (token_len and prior_items[-1].start != desc.tail):
        return None
    max_missed = capacity - token_suffix_len - 1
    if max_missed < 1:
        return None
    missed_items = store.checkpoint_window_after(
        *series, after=desc.tail, before=candle.start, limit=max_missed
    )
    if missed_items is None or not missed_items:
        return None
    lag = len(missed_items) + 1
    if lag > capacity - token_suffix_len:
        return None
    width = min(desc.hlen + lag, capacity)
    history_length, edges = store.checkpoint_history_edges(
        *series, indexes=(-width, -width + 1, -1)
    )
    if history_length < width or any(item is None for item in edges):
        return None
    head, second, tail = edges
    if tail.start != candle.start or head.start >= second.start:
        return None
    if any(left.start >= right.start for left, right in zip(missed_items, missed_items[1:])):
        return None
    if missed_items[-1].start >= candle.start:
        return None
    prior = suffix_token([encode_candle(item) for item in prior_items])
    missed_payloads = [encode_candle(item) for item in missed_items] + [payload]
    new_token_len = min(token_suffix_len, width - 1) - 1
    tail_items = store.window_ending_before(*series, before=candle.start, limit=new_token_len)
    if len(tail_items) != new_token_len:
        return None
    new_hash = suffix_token([encode_candle(item) for item in tail_items] + [payload])
    return (
        prior, new_hash, [head.start, second.start, candle.start],
        [str(lag), *missed_payloads], width, encode_candle(head), encode_candle(second),
    )


def plan_checkpoint_op(
    owner: Any,
    candle: ClosedCandle,
    histories: Mapping[tuple[str, str], tuple[ClosedCandle, ...]],
    *,
    fast: bool,
    now: float,
    trusted_store: Any = None,
    encode_candle: Callable[[ClosedCandle], str],
    decide_shape: Callable[..., int | None],
    suffix_token: Callable[[list[str]], str],
    token_suffix_len: int,
    forced_heal_cap: int,
) -> dict[str, Any]:
    """Build one full, set, forced, diverted, or incremental Redis operation."""
    interval = TIMEFRAME_MAP.get(candle.timeframe)
    if interval is None:
        raise ValueError("checkpoint timeframe is unsupported")
    payload = encode_candle(candle)
    series = (candle.product_id, candle.timeframe)
    capacity = owner._history_capacities.get(series)
    history = tuple(histories.get(series, ())) if trusted_store is None else ()
    trusted_count = 0
    trusted_tail: ClosedCandle | None = None
    if trusted_store is not None:
        trusted_count, edges = trusted_store.checkpoint_history_edges(*series, indexes=(-1,))
        trusted_tail = edges[0]
        if trusted_count and (capacity is None or trusted_count > capacity):
            raise ValueError("checkpoint history exceeds registered capacity")
    if trusted_store is None:
        owner._validate_checkpoint_history(series, history, capacity, candle.start, interval)
    key = owner.checkpoint_key(candle.product_id, candle.timeframe)
    ttl = max(owner.ttl_seconds, interval * 2)
    history_key = (
        owner.history_key(candle.product_id, candle.timeframe)
        if series in owner._history_capacities else None
    )
    op: dict[str, Any] = {
        "kind": "set" if history_key is None else "full", "series": series,
        "key": key, "history_key": history_key, "capacity": capacity,
        "ttl": ttl, "payload": payload, "history": (),
    }
    if not fast:
        pass
    elif history_key is None or capacity is None:
        owner._divert_reasons["no_history_key"] += 1
    elif len(history) < 2 if trusted_store is None else trusted_count < 2:
        op["kind"] = "diverted"
        owner._divert_reasons["short_history"] += 1
    elif (
        trusted_store is None
        and history[-1] is not candle
        and encode_candle(history[-1]) != payload
    ) or (
        trusted_store is not None
        and trusted_tail is not candle
        and encode_candle(trusted_tail) != payload
    ):
        op["kind"] = "diverted"
        owner._divert_reasons["tail_mismatch"] += 1
    else:
        desc = owner._flush_desc.get(series)
        pre_items = history[:-1]
        if owner._forced_used_this_call < forced_heal_cap and owner._forced_due(series, now):
            owner._forced_used_this_call += 1
            op["kind"] = "forced"
        elif desc is None:
            op["kind"] = "diverted"
            owner._divert_reasons["no_desc"] += 1
        else:
            shape = decide_shape(
                candle_start=candle.start, desc=desc,
                capacity=capacity, interval=interval,
            )
            prior: str | None = None
            new_hash: str | None = None
            slice_starts: list[int] = []
            shape1_pre_len = min(token_suffix_len, desc.hlen - 1)
            shape3_pre_len = max(shape1_pre_len, desc.hlen - 2)
            shape3_token_len = max(
                shape1_pre_len,
                min(token_suffix_len - 1, max(0, desc.hlen - 2)),
            )
            shape4_pre_len = min(token_suffix_len - 1, desc.hlen - 2)
            pre_count = len(pre_items) if trusted_store is None else trusted_count - 1
            if trusted_store is not None:
                pre_items = trusted_store.window_ending_before(
                    *series,
                    before=candle.start,
                    limit=max(1, shape1_pre_len, shape3_token_len, shape4_pre_len),
                )
            shape3_second_start: int | None = None
            if trusted_store is not None and shape == 3 and desc.hlen > 2:
                _, second_edges = trusted_store.checkpoint_history_edges(*series, indexes=(1,))
                if second_edges[0] is not None:
                    shape3_second_start = second_edges[0].start
            shape4_tail_ok = desc.hlen <= 2 or pre_count >= shape4_pre_len
            if (
                shape == 1
                and pre_count >= shape1_pre_len
                and pre_items
                and pre_items[-1].start == desc.tail
            ):
                take = desc.hlen - 1
                token_len = min(token_suffix_len, take)
                old_full = [encode_candle(item) for item in pre_items[-token_len:]] if token_len else []
                prior = suffix_token(old_full)
                new_hash = suffix_token(old_full + [payload])
            elif (
                shape == 3
                and pre_count >= shape3_pre_len
                and pre_items
                and pre_items[-1].start == desc.tail
                and (trusted_store is None or desc.hlen <= 2 or shape3_second_start is not None)
            ):
                take = desc.hlen - 1
                token_len = min(token_suffix_len, take)
                prior_full = [encode_candle(item) for item in pre_items[-token_len:]] if token_len else []
                take_new = desc.hlen - 2
                new_token_len = min(token_suffix_len - 1, take_new)
                new_full = (
                    [encode_candle(item) for item in pre_items[-new_token_len:]] if new_token_len else []
                ) + [payload]
                if take_new > 0:
                    slice_starts = (
                        [pre_items[-take_new].start]
                        if trusted_store is None else [shape3_second_start]
                    )
                prior = suffix_token(prior_full)
                new_hash = suffix_token(new_full)
            elif shape == 4 and shape4_tail_ok:
                take = max(0, desc.hlen - 2)
                section_len = min(token_suffix_len - 1, take)
                section = [encode_candle(item) for item in pre_items[-section_len:]] if section_len else []
                guess = section + ([desc.tail_raw] if desc.hlen >= 2 else [])
                prior = suffix_token(guess)
                if desc.hlen > 1:
                    new_hash = suffix_token((section + [payload])[-(desc.hlen - 1):])
                else:
                    new_hash = suffix_token([])
            elif shape == 5:
                candidate = (
                    owner._prepare_shape5_candidate(pre_items, desc, candle, payload, capacity)
                    if trusted_store is None
                    else prepare_shape5_from_store(
                        trusted_store, series, desc, candle, payload, capacity,
                        token_suffix_len=token_suffix_len,
                        encode_candle=encode_candle,
                        suffix_token=suffix_token,
                    )
                )
                if candidate is not None:
                    prior, new_hash, slice_starts, op["argv_mid"] = candidate[:4]
                    if trusted_store is not None:
                        op["window_length"] = candidate[4]
                        op["expected_shape5_head"] = candidate[5]
                        op["expected_shape5_second"] = candidate[6]
                    else:
                        op["window_length"] = len(slice_starts)
                        op["expected_shape5_head"] = candidate[4]
                        op["expected_shape5_second"] = candidate[5]
            if shape is None:
                op["kind"] = "diverted"
                owner._divert_reasons["shape_none"] += 1
            elif prior is None or new_hash is None:
                op["kind"] = "diverted"
                owner._divert_reasons["prior_none"] += 1
                owner._prior_none_by_shape[str(shape)] += 1
            else:
                op.update({
                    "kind": "incr", "shape": shape,
                    "prior": prior,
                    "hlen": desc.hlen, "head": desc.head,
                    "second": desc.second if shape == 3 else "",
                    "tail": desc.tail, "new_hash": new_hash,
                    "slice_starts": slice_starts,
                    "candle_start": candle.start,
                })
    if op["kind"] in ("full", "forced", "diverted"):
        if trusted_store is not None:
            history = tuple(trusted_store.get_history(*series))
        op["history"] = owner._encode_checkpoint_history(series, history)
    return op
