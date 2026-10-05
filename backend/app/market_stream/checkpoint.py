"""Compact Redis checkpoints for closed candles in each public series.

Two complementary persistence shapes share one encoding:

- A single-candle checkpoint per series (the newest close) for close-boundary
  continuity and builder dedup across restarts.
- A bounded per-series history list so a restart can re-install the warmed
  lookback history instead of re-fetching it through the shared REST budget.
  History entries are merged atomically by candle start and trimmed to the
  series' registered capacity; restore keeps only the longest
  contiguous aligned suffix, so any hole fails closed into ordinary
  restart-gap repair.
"""

import asyncio
import functools
import hashlib
import json
import os
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from decimal import InvalidOperation
from typing import Any

from app.market_stream.models import ClosedCandle, contiguous_candle_suffix, is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


_CHECKPOINT_PREFIX = "zenith:market-stream:candle"
_HISTORY_PREFIX = "zenith:market-stream:candle-history"
_CHECKPOINT_BATCH_SIZE = 250


# Keep the existing list encoding while deduplicating before capacity trimming.
# Every registered series updates its latest checkpoint and history atomically.
# Steady-state writes are incremental: when the stored list is already a clean
# sorted window, the merged result is a surviving stored prefix plus a new tail,
# so only the dropped head is LTRIMmed, corrected positions are LSET, and new
# closes are RPUSHed -- O(changed) writes instead of a full DEL + RPUSH x
# window on every close. Anything else (malformed entries, duplicate or
# unordered starts, backfilled/inserted starts that shift positions) falls back
# to the exact full rewrite, so merge semantics never change.
_SAVE_HISTORY_LUA = """
local capacity = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local incoming_latest = cjson.decode(ARGV[3])
local prior_raw = redis.call('GET', KEYS[1])
local prior = nil
if prior_raw then
    local ok, decoded = pcall(cjson.decode, prior_raw)
    if ok and type(decoded) == 'table' and type(decoded.s) == 'number' then prior = decoded end
end
local stale = prior and prior.s > incoming_latest.s
local stored = redis.call('LRANGE', KEYS[2], 0, -1)
local by_start = {}
local stored_starts = {}
local positional = true
for i, raw in ipairs(stored) do
    local ok, candle = pcall(cjson.decode, raw)
    local start = ok and type(candle) == 'table' and candle.s or nil
    if type(start) ~= 'number' or by_start[start] ~= nil then
        positional = false
    elseif positional and i > 1 and start <= stored_starts[i - 1] then
        positional = false
    end
    if type(start) == 'number' then by_start[start] = raw end
    stored_starts[i] = type(start) == 'number' and start or false
end
for i = 3, #ARGV do
    local candle = cjson.decode(ARGV[i])
    if not stale or not by_start[candle.s] then by_start[candle.s] = ARGV[i] end
end
if stale then by_start[prior.s] = prior_raw else by_start[incoming_latest.s] = ARGV[3] end
local starts = {}
for start, _ in pairs(by_start) do table.insert(starts, start) end
table.sort(starts)
local total = #starts
local first = math.max(1, total - capacity + 1)
local incremental = positional
local trim = 0
if incremental then
    while trim < #stored and stored_starts[trim + 1] < starts[first] do trim = trim + 1 end
    local j = first
    for i = trim + 1, #stored do
        if j > total or stored_starts[i] ~= starts[j] then incremental = false break end
        j = j + 1
    end
    if incremental and (j - first) ~= (#stored - trim) then incremental = false end
end
if incremental then
    local surviving = #stored - trim
    if trim > 0 then redis.call('LTRIM', KEYS[2], trim, -1) end
    for k = 1, surviving do
        local want = by_start[starts[first + k - 1]]
        if stored[trim + k] ~= want then redis.call('LSET', KEYS[2], k - 1, want) end
    end
    for k = first + surviving, total do redis.call('RPUSH', KEYS[2], by_start[starts[k]]) end
else
    redis.call('DEL', KEYS[2])
    for i = first, total do redis.call('RPUSH', KEYS[2], by_start[starts[i]]) end
end
redis.call('EXPIRE', KEYS[2], ttl)
if not stale then redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl) end
return total
"""


_SAVE_INCREMENTAL_LUA = """\
-- O(1) single-candle fast path for the candle-checkpoint history merge.
--
-- KEYS[1] checkpoint key, KEYS[2] history list H. The side key is
-- KEYS[2] .. ':h': a plain string holding the caller's FNV-1a hex of the
-- current stored window, written ONLY by the same EVAL that mutates H.
-- Missing or mismatched side key is never an error: it means "prove
-- nothing", and the caller heals that series with one legacy full-send
-- (which rewrites the side key).
--
-- ARGV: shape, prior_hash, len, head_start, second_start, tail_start,
--   candle JSON, new_window_hash, capacity, ttl. The caller passes
--   EXPECTATIONS computed over its own authoritative window, never data to
--   be trusted: shape "1" clean append (len < cap), "2" resend
--   (incoming == tail, list untouched), "3" append at capacity (len == cap),
--   "4" tail amendment (same start, newer version), "5" catch-up append
--   of N closes (ARGV[7] is the count, then the N payloads oldest-first;
--   new hash, capacity, ttl follow the payloads).
--
-- Server work per call is O(1): GET (side key) + LLEN + at most three
-- single-candle LINDEX probes (head, tail, plus index 1 for shape 3) with
-- one cjson.decode each to read `start`, the incoming decode below (needed
-- for the stale guard), the O(changed) writes, SETs and EXPIREs. No LRANGE
-- of the stored list, no decode of more than one stored candle per probe,
-- no byte loops, no hash recomputation. Anything unverifiable answers -1
-- with zero writes. Accepted shapes return the legacy contract (shapes 1
-- and 3 answer len + 1, shapes 2 and 4 answer len, shape 5 answers
-- len + N trimmed to capacity) and leave exactly the
-- legacy end state for both the list and the checkpoint key.
local shape = ARGV[1]
if shape ~= '1' and shape ~= '2' and shape ~= '3' and shape ~= '4' and shape ~= '5' then
    return -1
end
local prior_hash = ARGV[2]
local len = tonumber(ARGV[3])
local head_start = tonumber(ARGV[4])
local second_start = tonumber(ARGV[5])
local tail_start = tonumber(ARGV[6])
-- Shape 5 (catch-up) carries N payloads: positions 1-6 match the common
-- layout (second is unused), ARGV[7] is the count, then the missed closes
-- plus the incoming (oldest first), then new hash, capacity, ttl.
local new_count = 1
local first_payload_at, new_hash_at, capacity_at, ttl_at = 7, 8, 9, 10
if shape == '5' then
    new_count = tonumber(ARGV[7])
    if not new_count or new_count % 1 ~= 0 or new_count < 2 then
        return -1
    end
    first_payload_at = 8
    new_hash_at = 7 + new_count + 1
    capacity_at = 7 + new_count + 2
    ttl_at = 7 + new_count + 3
    if #ARGV ~= 7 + new_count + 3 then
        return -1
    end
end
local capacity = tonumber(ARGV[capacity_at])
local ttl = tonumber(ARGV[ttl_at])
if not prior_hash or not ARGV[first_payload_at] or not ARGV[new_hash_at] then
    return -1
end
if not len or not tail_start or not capacity or not ttl then
    return -1
end
if len % 1 ~= 0 or capacity % 1 ~= 0 or ttl % 1 ~= 0 then
    return -1
end
if len < 0 or capacity < 1 or ttl < 1 or len > capacity then
    return -1
end
if shape == '1' and len >= capacity then
    return -1
end
if shape == '3' and len ~= capacity then
    return -1
end
-- Probes and guards read the last payload (the incoming); shape 5's
-- missed closes are caller-verified against the descriptor tail.
local last_payload_raw = ARGV[first_payload_at + new_count - 1]
local ok_incoming, incoming = pcall(cjson.decode, last_payload_raw)
if not ok_incoming or type(incoming) ~= 'table' or type(incoming.s) ~= 'number' then
    return -1
end
-- 1. Side-key equality: the stored window is the hashed one, else -1.
local side_key = KEYS[2] .. ':h'
if redis.call('GET', side_key) ~= prior_hash then
    return -1
end
-- 2. Length equality. Empty windows prove nothing (cold seeds heal).
if redis.call('LLEN', KEYS[2]) ~= len then
    return -1
end
if len == 0 then
    return -1
end
-- 3. Head/tail (+second for shape 3) single-candle probes. Every shape
-- proves the head — resends and amendments carry no list change, so a
-- stored head that stopped matching (malformed, externally replaced or
-- trimmed) must decline into a heal instead of NO-OPing over divergent
-- content. Head bytes are never hashed (the suffix convention excludes
-- them), so this structural probe is their only cover.
local function stored_start(index)
    local raw = redis.call('LINDEX', KEYS[2], index)
    if not raw then
        return nil
    end
    local ok, candle = pcall(cjson.decode, raw)
    if not ok or type(candle) ~= 'table' or type(candle.s) ~= 'number' then
        return nil
    end
    return candle.s
end
if not head_start or stored_start(0) ~= head_start then
    return -1
end
if shape == '3' then
    if not second_start or stored_start(1) ~= second_start then
        return -1
    end
end
if stored_start(-1) ~= tail_start then
    return -1
end
if shape == '2' or shape == '4' then
    if incoming.s ~= tail_start then
        return -1
    end
elseif incoming.s <= tail_start then
    return -1
end
-- 4. Stale guard: a newer stored checkpoint wins.
local prior_raw = redis.call('GET', KEYS[1])
if prior_raw then
    local ok_prior, prior = pcall(cjson.decode, prior_raw)
    if ok_prior and type(prior) == 'table' and type(prior.s) == 'number' and prior.s > incoming.s then
        return -1
    end
end
-- 5. Apply by shape id.
local total = len
if shape == '1' then
    redis.call('RPUSH', KEYS[2], ARGV[first_payload_at])
    total = len + 1
    if total > capacity then
        redis.call('LTRIM', KEYS[2], total - capacity, -1)
        total = capacity
    end
elseif shape == '3' then
    redis.call('RPUSH', KEYS[2], ARGV[first_payload_at])
    redis.call('LTRIM', KEYS[2], 1, -1)
    total = len + 1
elseif shape == '4' then
    redis.call('LSET', KEYS[2], -1, ARGV[first_payload_at])
elseif shape == '5' then
    for i = 0, new_count - 1 do
        redis.call('RPUSH', KEYS[2], ARGV[first_payload_at + i])
    end
    total = len + new_count
    if total > capacity then
        redis.call('LTRIM', KEYS[2], total - capacity, -1)
        total = capacity
    end
else
    -- shape 2 resend: NO-OP success, list untouched.
end
-- 6. Checkpoint + side key + TTLs on every accepted shape, exactly the
-- legacy end state. Shape 5 settles the last payload and its own hash.
redis.call('SET', KEYS[1], last_payload_raw, 'EX', ttl)
redis.call('SET', side_key, ARGV[new_hash_at], 'EX', ttl)
redis.call('EXPIRE', KEYS[2], ttl)
redis.call('EXPIRE', side_key, ttl)
return total
"""


_FNV_BASIS_1 = 0x811C_9DC5
_FNV_PRIME = 0x0100_0193
_FNV_MASK = 0xFFFF_FFFF


def _fnv1a32(state: int, data: bytes) -> int:
    """FNV-1a over bytes (32-bit, wrapping). Twin of the Rust fnv1a32."""
    for byte in data:
        state = ((state ^ byte) * _FNV_PRIME) & _FNV_MASK
    return state


@dataclass(frozen=True)
class FlushDescriptor:
    """Last-write attestation for one series (C-102 alternative C): what the
    caller last stored (or adopted from the store), as the caller saw it.

    The digest is an OPAQUE token, caller-side only — the Lua compares the
    side key by string equality and never recomputes it, so Python
    (blake2b-8) and Rust (FNV) need never agree. The digest covers only the
    last _TOKEN_SUFFIX_LEN window-minus-head entries (all of them on short
    windows) — the full-window token is unrecoverable from the mirror at
    capacity, which starved catch-up in prod. Crucially, the next flush
    does NOT reuse this digest as its prior: it recomputes the prior from
    the retained window (plus tail_raw for same-start amends), so a retained
    interior inside the token suffix that changed since the last write — an
    authoritative correction the store has not seen — mismatches the side
    key, declines once, and heals through the legacy merge. Divergence older
    than the suffix is probe-invisible and converges via the forced heal.
    Blindly reusing the stored token would accept over corrected interiors
    forever. Probes (hlen/head/second/tail)
    likewise come from the descriptor, never from the retained window —
    mixing stored-hash with retained-geometry was the M-104 finding B,
    structurally impossible now."""

    digest: str
    hlen: int
    head: int | None
    second: int | None
    tail: int
    tail_raw: str


def window_digest(entries: Sequence[bytes | str]) -> str:
    """blake2b-8 hex over NUL-separated entry bytes (~0.25 ms for a full
    1460-entry window vs 24 ms for the old Python-speed FNV-1a, which would
    block the event loop every flush). NUL separation is unambiguous here
    because JSON encodings never contain a raw NUL byte. The all-str fast
    path (one C join + one encode) covers every production caller; mixed
    input falls back to per-entry encoding with identical output bytes."""
    hasher = hashlib.blake2b(digest_size=8)
    try:
        blob = "\x00".join(entries)
    except TypeError:
        chunks = [entry.encode("utf-8") if isinstance(entry, str) else bytes(entry) for entry in entries]
        if chunks:
            hasher.update(b"\x00".join(chunks) + b"\x00")
    else:
        if blob:
            hasher.update(blob.encode("utf-8") + b"\x00")
    return hasher.hexdigest()


# Incremental token suffix (C-107 catch-up fix): the side-key token covers
# only the last K entries of the window-minus-head. A full-window token is
# unrecoverable from the mirror at capacity (the mirror holds cap items, so
# the stored window-minus-head ending at the OLD tail needs cap - 1 + lag
# items) — which is why every batched flush diverted in prod. The suffix is
# always retained (K <= cap - 1 at steady state), so catch-up can prove.
# Interior divergence older than K is probe-invisible (head/tail/LLEN probes
# still hold) and converges through the jittered forced heal, the same
# <=600 s bound as the C-103 TOCTOU. K = 16 also cuts caller hash CPU ~90x.
_TOKEN_SUFFIX_LEN = 16


def _suffix_token(entries: Sequence[bytes | str]) -> str:
    """Window token: blake2b-8 over the last K window-minus-head entries (all
    of them when the window is shorter). A pure function of the window, so
    prime/adopt (descriptor_from_raws) and every shape agree by construction."""
    if len(entries) > _TOKEN_SUFFIX_LEN:
        entries = entries[-_TOKEN_SUFFIX_LEN:]
    return window_digest(entries)


def descriptor_from_raws(raws: list[Any]) -> FlushDescriptor | None:
    """Adopt the ACTUAL stored list: digest over the stored suffix bytes plus
    (len, head, second, tail) from three decodes. Empty or malformed stores
    yield None — the next flush legacy-sends instead of proving fiction."""
    if not raws:
        return None
    try:
        texts = [raw if isinstance(raw, str) else raw.decode("utf-8") for raw in raws]
        head = json.loads(texts[0])["s"]
        tail = json.loads(texts[-1])["s"]
        second = json.loads(texts[1])["s"] if len(texts) >= 2 else None
        if not isinstance(head, int) or isinstance(head, bool):
            return None
        if not isinstance(tail, int) or isinstance(tail, bool):
            return None
        if second is not None and (not isinstance(second, int) or isinstance(second, bool)):
            return None
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return FlushDescriptor(
        digest=_suffix_token(texts[1:]), hlen=len(texts), head=head, second=second, tail=tail,
        tail_raw=texts[-1],
    )


def advance_descriptor(
    desc: FlushDescriptor, *, shape: int, slice_starts: list[int], candle_start: int,
    new_digest: str, tail_raw: str,
) -> FlushDescriptor:
    """Post-write descriptor after an accepted incremental: shape 1 grows,
    shape 3 slides (new head is the old second; the new second is the first
    entry of the token slice — TRUE[2] — or the payload itself when the
    slice is empty at hlen == 2), shape 4 keeps geometry, shape 5 (catch-up)
    takes the full new-window starts (oldest first, len == new hlen — caller
    trims past capacity before passing). Every shape lands the payload in
    the tail slot, so tail_raw is always the new payload."""
    if shape == 1:
        return FlushDescriptor(
            digest=new_digest,
            hlen=desc.hlen + 1,
            head=desc.head,
            second=desc.second if desc.hlen >= 2 else candle_start,
            tail=candle_start,
            tail_raw=tail_raw,
        )
    if shape == 3:
        return FlushDescriptor(
            digest=new_digest,
            hlen=desc.hlen,
            head=desc.second,
            second=slice_starts[0] if slice_starts else candle_start,
            tail=candle_start,
            tail_raw=tail_raw,
        )
    if shape == 4:
        return FlushDescriptor(
            digest=new_digest, hlen=desc.hlen, head=desc.head, second=desc.second, tail=candle_start,
            tail_raw=tail_raw,
        )
    if shape == 5:
        if not slice_starts or slice_starts[-1] != candle_start:
            raise ValueError("advance_descriptor shape 5 needs the full new-window starts")
        return FlushDescriptor(
            digest=new_digest, hlen=len(slice_starts), head=slice_starts[0],
            second=slice_starts[1] if len(slice_starts) > 1 else None,
            tail=candle_start, tail_raw=tail_raw,
        )
    raise ValueError("advance_descriptor shape must be 1, 3, 4, or 5")


_INCREMENTAL_ENV = "ZENITH_PY_INCREMENTAL_CHECKPOINT"
_FORCED_HEAL_INTERVAL_SECONDS = 600
_FORCED_HEAL_CAP_PER_CALL = 100
# P1c: the incremental fast path is fail-safe (-1 declines into the legacy
# full-send), so it defaults ON; setting the switch to 0/false/no/empty
# restores pure-legacy behavior without a restart of anything else.
_INCREMENTAL_OFF = ("0", "false", "no", "")


def incremental_enabled() -> bool:
    """Kill switch for the O(1) checkpoint fast path (default ON)."""
    return os.environ.get(_INCREMENTAL_ENV, "1").lower() not in _INCREMENTAL_OFF


def forced_heal_offset(product_id: str, timeframe: str, interval_secs: int = _FORCED_HEAL_INTERVAL_SECONDS) -> int:
    """Deterministic forced-heal phase: FNV-1a of "product\\0timeframe" mod the
    interval. Twin of the Rust forced_heal_offset; spreads forced full-sends
    so a restart does not synchronize every series."""
    data = product_id.encode("utf-8") + b"\0" + timeframe.encode("utf-8")
    return _fnv1a32(_FNV_BASIS_1, data) % max(interval_secs, 1)


def decide_incremental_shape(
    *, candle_start: int, desc: FlushDescriptor | None, capacity: int, interval: int,
) -> int | None:
    """Caller-side shape decision against the last-write DESCRIPTOR (shapes
    mirror save_incremental.lua; the decision table mirrors the Rust
    decide_shape). The retained window supplies digest bytes only — never
    expectations. Anything undecidable returns None (legacy full-send).

    Same-start always amends (shape 4): LSET is harmless over identical
    bytes and fixes changed ones, while a blind resend NO-OP could skip a
    same-start correction the retained window already adopted. A multi-close
    jump with an exact interval multiple is a catch-up append (shape 5),
    bounded by capacity - K (the suffix token needs K entries ending at the
    old tail, so the lag must leave them retained) so one flush never turns
    the whole window over."""
    if desc is None or capacity < 1 or desc.hlen < 1 or desc.hlen > capacity:
        return None
    if candle_start == desc.tail:
        return 4
    if candle_start < desc.tail:
        return None
    lag, remainder = divmod(candle_start - desc.tail, interval)
    if remainder:
        return None
    if lag == 1:
        if desc.hlen < capacity:
            return 1
        if desc.second is None:
            return None
        return 3
    if lag <= capacity - _TOKEN_SUFFIX_LEN:
        return 5
    return None


class CheckpointError(ValueError):
    """A stored checkpoint is malformed or has an unsupported version."""


class CheckpointBatchError(RuntimeError):
    """A checkpoint pipeline failed after zero or more prior batches completed."""

    def __init__(self, message: str, *, failed_count: int) -> None:
        super().__init__(message)
        self.failed_count = failed_count


def _encode_candle(candle: ClosedCandle) -> str:
    """Deterministic candle encoding: a pure function of the candle's fields
    AS FORMATTED. The cache below is keyed on the formatted strings, never on
    the candle: value-equal Decimals ("100.50" == "100.5") hash alike, and a
    candle-keyed cache returned whichever formatting was encoded first.
    """
    interval = TIMEFRAME_MAP.get(candle.timeframe)
    if interval is None:
        raise ValueError("checkpoint timeframe is unsupported")
    if candle.start < 0 or candle.start % interval != 0:
        raise ValueError("checkpoint candle start is not timeframe-aligned")
    return _encode_fields(
        candle.start, str(candle.open), str(candle.high), str(candle.low), str(candle.close),
        str(candle.volume), candle.trade_count, candle._synthetic, candle._synthetic_count,
        candle._synthetic_total,
    )


@functools.lru_cache(maxsize=16384)
def _encode_fields(
    start: int, open_: str, high: str, low: str, close: str, volume: str,
    trade_count: int, synthetic: bool, synthetic_count: int, synthetic_total: int,
) -> str:
    """JSON for already-formatted fields; retry-heavy paths re-encode the same
    retained candles on every flush, so repeats are cached."""
    payload = {
        "v": 2,
        "s": start,
        "o": open_,
        "h": high,
        "l": low,
        "c": close,
        "q": volume,
        "n": trade_count,
        "x": synthetic,
        "xn": synthetic_count,
        "xt": synthetic_total,
    }
    return json.dumps(payload, separators=(",", ":"))


def _decode_candle(product_id: str, timeframe: str, raw: Any) -> ClosedCandle:
    try:
        payload = json.loads(raw)
        version = payload.get("v") if isinstance(payload, dict) else None
        if not isinstance(version, int) or isinstance(version, bool) or version not in (1, 2):
            raise ValueError("unsupported checkpoint version")
        start = payload["s"]
        trade_count = payload["n"]
        if not isinstance(start, int) or isinstance(start, bool):
            raise ValueError("checkpoint start must be an integer")
        if start < 0 or start % TIMEFRAME_MAP[timeframe] != 0:
            raise ValueError("checkpoint start is not timeframe-aligned")
        if not isinstance(trade_count, int) or isinstance(trade_count, bool):
            raise ValueError("checkpoint trade count must be an integer")
        for field in ("o", "h", "l", "c", "q"):
            if not isinstance(payload[field], str):
                raise ValueError("checkpoint Decimal fields must be strings")
        synthetic = False
        synthetic_count = 0
        synthetic_total = 0
        if version == 2:
            synthetic = payload["x"]
            synthetic_count = payload["xn"]
            synthetic_total = payload["xt"]
            if not isinstance(synthetic, bool):
                raise ValueError("checkpoint synthetic flag must be boolean")
            if any(
                not isinstance(value, int) or isinstance(value, bool) or value < 0
                for value in (synthetic_count, synthetic_total)
            ):
                raise ValueError("checkpoint synthetic counts must be non-negative integers")
        return ClosedCandle(
            product_id=product_id,
            timeframe=timeframe,
            start=start,
            open=Decimal(payload["o"]),
            high=Decimal(payload["h"]),
            low=Decimal(payload["l"]),
            close=Decimal(payload["c"]),
            volume=Decimal(payload["q"]),
            trade_count=trade_count,
            _synthetic=synthetic,
            _synthetic_count=synthetic_count,
            _synthetic_total=synthetic_total,
        )
    except (InvalidOperation, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise CheckpointError(f"invalid candle checkpoint for {product_id} {timeframe}: {exc}") from exc


class CandleCheckpointStore:
    def __init__(
        self,
        redis: Any,
        *,
        ttl_seconds: int = 86_400,
        namespace: str | None = None,
        read_only: bool = False,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("checkpoint ttl_seconds must be positive")
        if namespace is not None and not namespace:
            raise ValueError("checkpoint namespace must be non-empty")
        self.redis = redis
        # A foreign namespace (the external market-stream producer's) is read
        # only: this process must never write or prime keys another writer owns.
        self.read_only = read_only
        self._checkpoint_prefix = _CHECKPOINT_PREFIX if namespace is None else f"{namespace}:candle"
        self._history_prefix = _HISTORY_PREFIX if namespace is None else f"{namespace}:candle-history"
        self.ttl_seconds = ttl_seconds
        self._history_capacities: dict[tuple[str, str], int] = {}
        # Memoised encoded retained window per series, so a flush re-encodes
        # only the candles appended since the previous flush instead of the whole
        # window. Bounded by the number of registered series.
        self._encoded_window: dict[
            tuple[str, str], tuple[tuple[ClosedCandle, ...], tuple[str, ...]]
        ] = {}
        # P1c incremental fast-path state: last-write descriptor per series
        # (prior + probes source), forced-heal cadence, and counters.
        self._flush_desc: dict[tuple[str, str], FlushDescriptor] = {}
        self._forced_next: dict[tuple[str, str], float] = {}
        self._forced_used_this_call = 0
        self._incr = {
            "incremental": 0, "diverted": 0, "forced": 0, "healed": 0,
            "full": 0, "set": 0, "eval_bytes": 0, "eval_batches": 0,
            "eval_usec_total": 0,
        }
        # Per-reason divert counters (C-107): every diverted op lands in
        # exactly one bucket. no_history_key observes fast-path flushes
        # with no registered capacity (kind stays set/full); the rest are
        # the diverted-kind decision points in order. prior_none fires when
        # a decided shape cannot supply its token slice from the mirror
        # (short-retained amends, true gaps under a catch-up jump).
        self._divert_reasons = {
            "no_history_key": 0, "short_history": 0, "tail_mismatch": 0,
            "no_desc": 0, "shape_none": 0, "prior_none": 0,
        }

    def _encoded_history(
        self,
        series: tuple[str, str],
        history: tuple[ClosedCandle, ...],
    ) -> tuple[str, ...]:
        """Encode the retained window, reusing the previous encoding's overlap.

        The trader re-saves on every close and the retained window grows with
        uptime, so re-encoding the whole window on every flush costs O(window)
        per flush forever. The starvation profiles show _encode_candle climbing
        from ~8% to ~27% of samples over two hours of uptime.

        The window is a sliding one: in steady state it sits AT its registered
        capacity, each close appends one candle and evicts the oldest. So the
        previous encoding is not a PREFIX of the new window - it overlaps it
        after a shift. This finds the largest identity-aligned overlap between
        the previous window and the new one (covering the append case, the
        at-capacity slide case, and a pure trim) and re-encodes only what falls
        outside it.

        The memo is per-series instance state, so it survives ACROSS
        save_checkpoints calls - a per-call memo would fix nothing, since every
        flush is a separate call. It is bounded by the number of registered
        series (replaced on write, pruned by set_history_capacities), so it
        cannot grow with uptime. Any window whose contents do not overlap the
        memo (corrections, catch-up jumps, rewinds) re-encodes in full, so
        correctness never depends on the memo being warm.
        """
        cached = self._encoded_window.get(series)
        if cached is not None:
            prior_candles, prior_encoded = cached
            n, m = len(prior_candles), len(history)
            best_skip = best_count = 0
            # Overlap candidates are alignments where the shorter window sits
            # inside the longer one at offset `skip`. Checking both directions
            # covers growth (new longer window) and eviction/trim (new shorter).
            for direction in (1, -1):
                for skip in range(min(n, m) + 1):
                    length = min(n, m) - skip
                    if length <= best_count:
                        break
                    matched = 0
                    while matched < length and (
                        prior_candles[skip + matched] is history[matched]
                        if direction == 1
                        else prior_candles[matched] is history[skip + matched]
                    ):
                        matched += 1
                    if matched > best_count:
                        best_skip, best_count, best_dir = skip, matched, direction
            if best_count:
                if best_dir == 1:
                    # prior[skip:] == history[:best_count]
                    head = prior_encoded[best_skip:best_skip + best_count]
                    tail = history[best_count:]
                else:
                    # prior[:best_count] == history[skip:]
                    head = prior_encoded[:best_count]
                    tail = history[best_skip + best_count:]
                encoded = head + tuple(_encode_candle(item) for item in tail)
                self._encoded_window[series] = (history, encoded)
                return encoded
        encoded = tuple(_encode_candle(item) for item in history)
        self._encoded_window[series] = (history, encoded)
        return encoded

    def checkpoint_key(self, product_id: str, timeframe: str) -> str:
        if not is_valid_product_id(product_id):
            raise ValueError("checkpoint product_id is invalid")
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError("checkpoint timeframe is unsupported")
        return f"{self._checkpoint_prefix}:{product_id}:{timeframe}"

    def history_key(self, product_id: str, timeframe: str) -> str:
        if not is_valid_product_id(product_id):
            raise ValueError("checkpoint product_id is invalid")
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError("checkpoint timeframe is unsupported")
        return f"{self._history_prefix}:{product_id}:{timeframe}"

    def set_history_capacities(self, capacities: Mapping[tuple[str, str], int]) -> None:
        validated: dict[tuple[str, str], int] = {}
        for (product_id, timeframe), capacity in capacities.items():
            if not is_valid_product_id(product_id) or timeframe not in TIMEFRAME_MAP:
                raise ValueError("history capacity requires a valid product and supported timeframe")
            if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity <= 0:
                raise ValueError("history capacity must be a positive integer")
            validated[(product_id, timeframe)] = capacity
        self._history_capacities = validated
        # Drop memoised encodings for series that changed or disappeared.
        self._encoded_window = {
            series: entry for series, entry in self._encoded_window.items()
            if series in validated
        }

    def history_capacities(self) -> dict[tuple[str, str], int]:
        return dict(self._history_capacities)

    def incremental_telemetry(self) -> dict[str, Any]:
        """Fast-path counters snapshot (health surfacing). Named to not
        collide with the pipeline mixin checkpoint_telemetry (retained
        candles, merged into builder health separately)."""
        return {**dict(self._incr), "divert_reasons": dict(self._divert_reasons)}

    def _forced_due(self, series: tuple[str, str], now: float) -> bool:
        """Jittered forced-heal cadence, twin of the Rust forced_due: first
        sighting only schedules (fresh deploys heal through side-key misses
        instead, so nothing thunders on boot)."""
        product_id, timeframe = series
        nxt = self._forced_next.get(series)
        if nxt is None:
            self._forced_next[series] = now + forced_heal_offset(
                product_id, timeframe, _FORCED_HEAL_INTERVAL_SECONDS
            )
            return False
        if now < nxt:
            return False
        self._forced_next[series] = now + _FORCED_HEAL_INTERVAL_SECONDS
        return True

    def _note_full_send(self, series: tuple[str, str], now: float) -> None:
        """A full-send just covered this series: restart its forced cadence."""
        self._forced_next[series] = now + _FORCED_HEAL_INTERVAL_SECONDS

    @staticmethod
    def _side_key(history_key: str) -> str:
        return f"{history_key}:h"

    @staticmethod
    def _op_bytes(op: dict[str, Any]) -> int:
        """Wire-size estimate for one queued write (health accounting)."""
        if op["kind"] == "set":
            parts = [op["key"], op["payload"]]
        elif op["kind"] == "incr":
            # Shape 5 (catch-up) replaces the single payload slot with
            # [count, *missed_run_plus_incoming] (op["argv_mid"]).
            mid: list[Any] = op.get("argv_mid") or [op["payload"]]
            parts = [
                _SAVE_INCREMENTAL_LUA, op["key"], op["history_key"], op["shape"], op["prior"],
                op["hlen"], op["head"], op["second"], op["tail"], *mid,
                op["new_hash"], op["capacity"], op["ttl"],
            ]
        else:
            parts = [
                _SAVE_HISTORY_LUA, op["key"], op["history_key"], op["capacity"],
                op["ttl"], op["payload"], *op["history"],
            ]
        total = 0
        for part in parts:
            if isinstance(part, bytes):
                total += len(part)
            else:
                total += len(str(part).encode("utf-8", "replace"))
        return total

    async def _execute_batch(
        self, batch: list[dict[str, Any]], deadline: float | None, remaining_count: int
    ) -> list[Any]:
        """Queue one batch (SET / legacy EVAL / incremental EVAL), run it
        under the deadline, and return per-op results in order."""
        pipeline = self.redis.pipeline(transaction=False)
        for op in batch:
            if op["kind"] == "set":
                pipeline.set(op["key"], op["payload"], ex=op["ttl"])
            elif op["kind"] == "incr":
                # Shape 5 replaces the single payload slot with
                # [count, *missed_run_plus_incoming] (op["argv_mid"]).
                mid = op.get("argv_mid") or [op["payload"]]
                pipeline.eval(
                    _SAVE_INCREMENTAL_LUA, 2, op["key"], op["history_key"], op["shape"],
                    op["prior"], op["hlen"], op["head"], op["second"], op["tail"],
                    *mid, op["new_hash"], op["capacity"], op["ttl"],
                )
            else:
                pipeline.eval(
                    _SAVE_HISTORY_LUA, 2, op["key"], op["history_key"], op["capacity"],
                    op["ttl"], op["payload"], *op["history"],
                )
            self._incr["eval_bytes"] += self._op_bytes(op)
        try:
            remaining = deadline - asyncio.get_running_loop().time() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                raise TimeoutError("checkpoint batch deadline expired")
            start = time.monotonic()
            operation = pipeline.execute()
            if remaining is None:
                results = await operation
            else:
                results = await asyncio.wait_for(operation, timeout=remaining)
            self._incr["eval_batches"] += 1
            self._incr["eval_usec_total"] += int((time.monotonic() - start) * 1_000_000)
        except Exception as exc:
            raise CheckpointBatchError(
                f"checkpoint pipeline failed with {remaining_count} candles remaining",
                failed_count=remaining_count,
            ) from exc
        if len(results) != len(batch):
            raise CheckpointBatchError(
                f"checkpoint pipeline returned {len(results)} results for {len(batch)} candles",
                failed_count=remaining_count,
            )
        return list(results)

    async def _heal_batch(
        self,
        declining: list[dict[str, Any]],
        full_sent: list[dict[str, Any]],
        deadline: float | None,
        remaining_count: int,
    ) -> None:
        """Legacy full-send for declined incrementals, then LRANGE-adopt
        every full-sent series: hash the ACTUAL stored raws (never
        re-encoded), rewrite the side key, and record the flushed baseline.
        SET failures are fail-safe (N3: the next incremental just declines
        and heals again); EVAL failures raise like the main batch."""
        loop = asyncio.get_running_loop()
        if declining:
            remaining = deadline - loop.time() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                raise CheckpointBatchError(
                    f"checkpoint heal deadline expired with {remaining_count} candles remaining",
                    failed_count=remaining_count,
                )
            pipeline = self.redis.pipeline(transaction=False)
            for op in declining:
                pipeline.eval(
                    _SAVE_HISTORY_LUA, 2, op["key"], op["history_key"], op["capacity"],
                    op["ttl"], op["payload"], *op["history"],
                )
                self._incr["eval_bytes"] += self._op_bytes({**op, "kind": "full"})
            try:
                start = time.monotonic()
                operation = pipeline.execute()
                if remaining is None:
                    await operation
                else:
                    await asyncio.wait_for(operation, timeout=remaining)
                self._incr["eval_batches"] += 1
                self._incr["eval_usec_total"] += int((time.monotonic() - start) * 1_000_000)
            except Exception as exc:
                raise CheckpointBatchError(
                    f"checkpoint heal failed with {remaining_count} candles remaining",
                    failed_count=remaining_count,
                ) from exc
            self._incr["healed"] += len(declining)
        adopt = {tuple(op["series"]): op for op in declining + full_sent}
        if not adopt:
            return
        remaining = deadline - loop.time() if deadline is not None else None
        if remaining is not None and remaining <= 0:
            raise CheckpointBatchError(
                f"checkpoint adopt deadline expired with {remaining_count} candles remaining",
                failed_count=remaining_count,
            )
        reads = self.redis.pipeline(transaction=False)
        ordered = list(adopt.values())
        for op in ordered:
            reads.lrange(op["history_key"], 0, -1)
        try:
            operation = reads.execute()
            if remaining is None:
                lists = await operation
            else:
                lists = await asyncio.wait_for(operation, timeout=remaining)
        except Exception:
            return
        writes = self.redis.pipeline(transaction=False)
        primed: list[tuple[tuple[str, str], FlushDescriptor]] = []
        for op, raws in zip(ordered, lists):
            try:
                desc = descriptor_from_raws(list(raws))
            except Exception:
                continue
            if desc is None:
                continue
            writes.set(self._side_key(op["history_key"]), desc.digest, ex=op["ttl"])
            primed.append((tuple(op["series"]), desc))
        try:
            operation = writes.execute()
            if remaining is None:
                await operation
            else:
                await asyncio.wait_for(operation, timeout=remaining)
        except Exception:
            return
        now = time.monotonic()
        for series, desc in primed:
            self._flush_desc[series] = desc
            self._note_full_send(series, now)

    async def save_checkpoint(self, candle: ClosedCandle) -> None:
        await self.save_checkpoints((candle,))

    async def save_checkpoints(
        self,
        candles: Iterable[ClosedCandle],
        *,
        timeout_seconds: float | None = None,
        histories: Mapping[tuple[str, str], tuple[ClosedCandle, ...]] | None = None,
    ) -> None:
        if self.read_only:
            raise RuntimeError("checkpoint store is read-only")
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("checkpoint timeout_seconds must be positive")
        deadline = (
            asyncio.get_running_loop().time() + timeout_seconds
            if timeout_seconds is not None
            else None
        )
        fast = incremental_enabled()
        now = time.monotonic()
        self._forced_used_this_call = 0
        planned = []
        histories = histories or {}
        for candle in candles:
            interval = TIMEFRAME_MAP.get(candle.timeframe)
            if interval is None:
                raise ValueError("checkpoint timeframe is unsupported")
            payload = _encode_candle(candle)
            series = (candle.product_id, candle.timeframe)
            capacity = self._history_capacities.get(series)
            history = tuple(histories.get(series, ()))
            if history and (capacity is None or len(history) > capacity):
                raise ValueError("checkpoint history exceeds registered capacity")
            if any((item.product_id, item.timeframe) != series or item.start > candle.start for item in history):
                raise ValueError("checkpoint history does not match its latest candle")
            encoded_history = self._encoded_history(series, history)
            key = self.checkpoint_key(candle.product_id, candle.timeframe)
            ttl = max(self.ttl_seconds, interval * 2)
            history_key = (
                self.history_key(candle.product_id, candle.timeframe)
                if series in self._history_capacities
                else None
            )
            op: dict[str, Any] = {
                "kind": "set" if history_key is None else "full", "series": series,
                "key": key, "history_key": history_key, "capacity": capacity,
                "ttl": ttl, "payload": payload, "history": encoded_history,
            }
            # Descriptor fast path: expectations (prior/probes/shape) come from
            # the last-write descriptor, never from the retained window. The
            # retained window only supplies the token-slice bytes for the
            # decided shape; each shape needs only its own suffix of the
            # attested window (at steady state at cap the retained pre is
            # one entry short of the window — demanding the whole window
            # would divert every at-cap flush). A short-but-aligned slice
            # that turns out wrong just declines once and heals; a missing
            # slice diverts to the legacy full-send (which adopts). Every
            # divert lands in exactly one divert_reasons bucket (C-107).
            if not fast:
                pass
            elif history_key is None or capacity is None:
                self._divert_reasons["no_history_key"] += 1
            elif len(encoded_history) < 2:
                op["kind"] = "diverted"
                self._divert_reasons["short_history"] += 1
            elif encoded_history[-1] != payload:
                op["kind"] = "diverted"
                self._divert_reasons["tail_mismatch"] += 1
            else:
                desc = self._flush_desc.get(series)
                pre = encoded_history[:-1]
                pre_items = history[:-1]
                if self._forced_due(series, now) and self._forced_used_this_call < _FORCED_HEAL_CAP_PER_CALL:
                    self._forced_used_this_call += 1
                    op["kind"] = "forced"
                elif desc is None:
                    op["kind"] = "diverted"
                    self._divert_reasons["no_desc"] += 1
                else:
                    shape = decide_incremental_shape(
                        candle_start=candle.start, desc=desc,
                        capacity=capacity, interval=interval,
                    )
                    prior: str | None = None
                    new_hash: str | None = None
                    slice_starts: list[int] = []
                    if shape == 1 and len(pre) >= desc.hlen - 1 and pre_items[-1].start == desc.tail:
                        # Prior over TRUE[1..] recomputed from the retained
                        # tail (hlen-1 entries); the new token appends the
                        # payload. Tokens are suffixes (C-115): a retained
                        # interior inside the suffix that changed since the
                        # last write mismatches the side key and heals.
                        take = desc.hlen - 1
                        old_full = list(pre[-take:]) if take > 0 else []
                        slice_starts = [item.start for item in pre_items[-take:]] if take > 0 else []
                        prior = _suffix_token(old_full)
                        new_hash = _suffix_token(old_full + [payload])
                    elif shape == 3 and len(pre) >= desc.hlen - 1 and pre_items[-1].start == desc.tail:
                        # Prior over TRUE[1..] (hlen-1 entries); the new
                        # token drops the head (TRUE[2..], empty at hlen 2).
                        take = desc.hlen - 1
                        prior_full = list(pre[-take:]) if take > 0 else []
                        take_new = desc.hlen - 2
                        new_full = (list(pre[-take_new:]) if take_new > 0 else []) + [payload]
                        slice_starts = [item.start for item in pre_items[-take_new:]] if take_new > 0 else []
                        prior = _suffix_token(prior_full)
                        new_hash = _suffix_token(new_full)
                    elif shape == 4 and (
                        desc.hlen <= 2
                        or (len(pre) >= desc.hlen - 2 and pre_items[-1].start == desc.tail - interval)
                    ):
                        # Prior over TRUE[1..]: the retained interior guess
                        # plus the ATTESTED old tail bytes (the mirror holds
                        # the new ones). Interior corrections inside the
                        # suffix mismatch and heal; the amend itself matches
                        # and LSETs.
                        take = desc.hlen - 2
                        section = list(pre[-take:]) if take > 0 else []
                        slice_starts = [item.start for item in pre_items[-take:]] if take > 0 else []
                        guess = section + ([desc.tail_raw] if desc.hlen >= 2 else [])
                        prior = _suffix_token(guess)
                        # The new window replaces the tail: minus-head is
                        # hlen - 1 entries (empty on singletons — the shared
                        # append would over-count the payload there).
                        if desc.hlen > 1:
                            new_hash = _suffix_token((section + [payload])[-(desc.hlen - 1):])
                        else:
                            new_hash = _suffix_token([])
                    elif shape == 5:
                        # Catch-up: the mirror holds the whole missed run
                        # (the store is complete; a true gap diverts below).
                        # lag is exact with 2 <= lag <= capacity - K
                        # (decide). Suffix tokens (C-115): the prior needs
                        # only the last K' entries ending at the old tail —
                        # always retained — where the full-window token
                        # needed hlen + lag - 2 and starved at capacity.
                        # slice_starts is the full new-window starts computed
                        # arithmetically (the run is verified contiguous, so
                        # this matches the store on accept).
                        lag = (candle.start - desc.tail) // interval
                        missed: list[str] = []
                        token_len = min(_TOKEN_SUFFIX_LEN, desc.hlen - 1)
                        j = len(pre) - lag
                        if (
                            len(pre) >= lag + token_len - 1 and j >= 0
                            and pre_items[j].start == desc.tail
                            and all(
                                item.start == desc.tail + (k + 1) * interval
                                for k, item in enumerate(pre_items[j + 1:])
                            )
                        ):
                            prior = _suffix_token(list(pre[j - token_len + 1:j + 1]))
                            missed = list(pre[j + 1:]) + [payload]
                            width = min(desc.hlen + lag, capacity)
                            tail_len = min(_TOKEN_SUFFIX_LEN, width - 1)
                            new_hash = _suffix_token((list(pre) + [payload])[-tail_len:])
                            slice_starts = [
                                candle.start - (width - 1 - i) * interval for i in range(width)
                            ]
                        else:
                            prior = None
                            missed = []
                        if prior is not None:
                            op["argv_mid"] = [str(lag)] + missed
                    if shape is None:
                        op["kind"] = "diverted"
                        self._divert_reasons["shape_none"] += 1
                    elif prior is None or new_hash is None:
                        op["kind"] = "diverted"
                        self._divert_reasons["prior_none"] += 1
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
            planned.append(op)

        for offset in range(0, len(planned), _CHECKPOINT_BATCH_SIZE):
            batch = planned[offset:offset + _CHECKPOINT_BATCH_SIZE]
            declining: list[dict[str, Any]] = []
            full_sent: list[dict[str, Any]] = []
            results = await self._execute_batch(batch, deadline, len(planned) - offset)
            for op, result in zip(batch, results):
                if op["kind"] == "incr":
                    if result == -1:
                        declining.append(op)
                    else:
                        series_desc = self._flush_desc.get(op["series"])
                        if series_desc is not None:
                            self._flush_desc[op["series"]] = advance_descriptor(
                                series_desc, shape=op["shape"], slice_starts=op["slice_starts"],
                                candle_start=op["candle_start"], new_digest=op["new_hash"],
                                tail_raw=op["payload"],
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
            if declining or (fast and full_sent):
                await self._heal_batch(declining, full_sent, deadline, len(planned) - offset)

    async def load_checkpoint(self, product_id: str, timeframe: str) -> ClosedCandle | None:
        raw = await self.redis.get(self.checkpoint_key(product_id, timeframe))
        if raw is None:
            return None
        return _decode_candle(product_id, timeframe, raw)

    async def _prime_side_key(
        self, product_id: str, timeframe: str, ttl: int, raws: list[Any]
    ) -> None:
        """Restore-path prime (P1c): attest the ACTUAL stored list so the
        first post-restore flush proves instead of full-sending. Fail-safe:
        any error just leaves the next incremental to decline and heal."""
        try:
            history_key = self.history_key(product_id, timeframe)
            desc = descriptor_from_raws(list(raws))
            if desc is None:
                return
            await self.redis.set(self._side_key(history_key), desc.digest, ex=ttl)
            self._flush_desc[(product_id, timeframe)] = desc
        except Exception:
            pass

    async def load_history(
        self,
        product_id: str,
        timeframe: str,
        *,
        capacity: int,
    ) -> tuple[ClosedCandle, ...]:
        """Load the persisted history list, fail-closed to the trustworthy part.

        Any malformed entry discards the whole list. Duplicate starts keep the
        last occurrence (a retried or replaced write is authoritative). Only the
        longest contiguous timeframe-aligned suffix is returned, capped to the
        newest ``capacity`` entries — holes upstream of the suffix fail closed
        into ordinary restart-gap repair rather than being papered over.
        """
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity <= 0:
            raise ValueError("history capacity must be a positive integer")
        entries = await self.redis.lrange(self.history_key(product_id, timeframe), 0, -1)
        if not entries:
            return ()
        if incremental_enabled() and not self.read_only:
            interval = TIMEFRAME_MAP.get(timeframe, 0)
            await self._prime_side_key(
                product_id, timeframe, max(self.ttl_seconds, interval * 2), list(entries)
            )
        try:
            decoded = [_decode_candle(product_id, timeframe, raw) for raw in entries]
        except CheckpointError:
            return ()
        by_start: dict[int, ClosedCandle] = {}
        for candle in decoded:
            by_start[candle.start] = candle
        ordered = [by_start[start] for start in sorted(by_start)]
        return contiguous_candle_suffix(ordered[-capacity:])
