"""Durable account-scoped ownership for pending shadow evaluations."""

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from app.market_stream.shadow_state import ShadowRoute
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)

SHADOW_WORK_PREFIX = "zenith:market-stream:shadow-work"
SHADOW_WORK_ACCOUNTS_KEY = f"{SHADOW_WORK_PREFIX}:accounts"
DEFAULT_MAX_PENDING_PER_ACCOUNT = 2_000
DEFAULT_WORK_RETENTION_SECONDS = 60 * 24 * 60 * 60
_FINGERPRINT_PATTERN = re.compile(r"^[0-9a-f]{64}$")


# Per item: HGET the stored payload. A matching payload is already reserved
# (idempotent no-op). A missing payload is new work to add. A different
# payload is a conflict (same route+candle stored with a different
# subscription fingerprint) and is reported back rather than poisoning the
# whole batch -- every non-conflicting item in the batch still reserves.
_RESERVE_SCRIPT = """
local conflict_fields = {}
local add_fields = {}
local add_payloads = {}
for index = 4, #ARGV, 2 do
    local field = ARGV[index]
    local payload = ARGV[index + 1]
    local existing = redis.call('HGET', KEYS[1], field)
    if existing then
        if existing ~= payload then
            table.insert(conflict_fields, field)
        end
    else
        table.insert(add_fields, field)
        table.insert(add_payloads, payload)
    end
end
local new_count = #add_fields
if redis.call('HLEN', KEYS[1]) + new_count > tonumber(ARGV[1]) then
    return {-1}
end
for index = 1, new_count do
    redis.call('HSET', KEYS[1], add_fields[index], add_payloads[index])
end
if new_count > 0 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
    redis.call('SADD', KEYS[2], ARGV[3])
end
return {new_count, conflict_fields}
"""


_ACKNOWLEDGE_SCRIPT = """
local existing = redis.call('HGET', KEYS[1], ARGV[1])
if not existing then
    return 0
end
if existing ~= ARGV[2] then
    return -1
end
redis.call('HDEL', KEYS[1], ARGV[1])
if redis.call('HLEN', KEYS[1]) == 0 then
    redis.call('DEL', KEYS[1])
    redis.call('SREM', KEYS[2], ARGV[3])
end
return 1
"""


_LOAD_ACCOUNT_SCRIPT = """
local records = redis.call('HGETALL', KEYS[1])
if #records == 0 then
    redis.call('SREM', KEYS[2], ARGV[1])
end
return records
"""


class ShadowWorkJournalCapacityError(RuntimeError):
    """An account's durable pending-work allocation is exhausted."""


@dataclass(frozen=True)
class ShadowReserveResult:
    """Outcome of a reserve_many call: how many were newly reserved, and which
    requested items were skipped because the stored entry already holds a
    different payload (a route+candle conflict)."""

    reserved: int
    conflicts: tuple["ShadowPendingWork", ...]


@dataclass(frozen=True)
class ShadowJournalUsage:
    account_count: int
    pending_work: int
    memory_bytes: int


@dataclass(frozen=True)
class ShadowPendingWork:
    route: ShadowRoute
    candle_start: int
    subscription_fingerprint: str

    def __post_init__(self) -> None:
        if not isinstance(self.route, ShadowRoute):
            raise ValueError("shadow pending work route is invalid")
        if not isinstance(self.candle_start, int) or isinstance(self.candle_start, bool):
            raise ValueError("shadow pending work candle start must be an integer")
        if self.candle_start < 0 or self.candle_start % TIMEFRAME_MAP[self.route.timeframe]:
            raise ValueError("shadow pending work candle start must be non-negative and aligned")
        if not isinstance(self.subscription_fingerprint, str) or not _FINGERPRINT_PATTERN.fullmatch(
            self.subscription_fingerprint
        ):
            raise ValueError("shadow pending work subscription fingerprint is invalid")

    @property
    def work_field(self) -> str:
        return f"{self.route.route_field}:start:{self.candle_start}"

    def serialized_payload(self) -> str:
        return json.dumps(
            {
                "account_id": self.route.account_id,
                "bot_id": self.route.bot_id,
                "candle_start": self.candle_start,
                "category_user_id": self.route.category_user_id,
                "product_id": self.route.product_id,
                "subscription_fingerprint": self.subscription_fingerprint,
                "timeframe": self.route.timeframe,
            },
            sort_keys=True,
            separators=(",", ":"),
        )


class ShadowWorkJournal:
    def __init__(
        self,
        redis: Any,
        *,
        max_pending_per_account: int = DEFAULT_MAX_PENDING_PER_ACCOUNT,
        retention_seconds: int = DEFAULT_WORK_RETENTION_SECONDS,
    ) -> None:
        limits = (max_pending_per_account, retention_seconds)
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in limits):
            raise ValueError("shadow work journal limits must be positive integers")
        self.redis = redis
        self.max_pending_per_account = max_pending_per_account
        self.retention_seconds = retention_seconds
        # Non-fatal conflict counters: a stored route+candle payload differs
        # from what this call expected (its subscription changed while the
        # candle's work was still pending). Surfaced to callers via telemetry
        # rather than raised, so one conflicting item never poisons a batch.
        self.reserve_conflicts = 0
        self.acknowledge_conflicts = 0

    async def reserve(self, work: ShadowPendingWork) -> bool:
        result = await self.reserve_many((work,))
        return result.reserved == 1

    async def reserve_many(self, works: tuple[ShadowPendingWork, ...]) -> ShadowReserveResult:
        if not isinstance(works, tuple) or not works or any(not isinstance(work, ShadowPendingWork) for work in works):
            raise ValueError("shadow work journal requires a non-empty pending-work tuple")
        account_id = works[0].route.account_id
        if any(work.route.account_id != account_id for work in works):
            raise ValueError("shadow work journal batch must have exact account scope")
        if len({work.work_field for work in works}) != len(works):
            raise ValueError("shadow work journal batch contains duplicate work")
        arguments = []
        for work in works:
            arguments.extend((work.work_field, work.serialized_payload()))
        result = await self.redis.eval(
            _RESERVE_SCRIPT,
            2,
            shadow_work_journal_key(account_id),
            SHADOW_WORK_ACCOUNTS_KEY,
            self.max_pending_per_account,
            self.retention_seconds,
            account_id,
            *arguments,
        )
        if not isinstance(result, (list, tuple)) or not result:
            raise ValueError("shadow work journal reserve response is malformed")
        if result[0] == -1:
            if len(result) != 1:
                raise ValueError("shadow work journal reserve response is malformed")
            raise ShadowWorkJournalCapacityError("shadow work journal reached its per-account capacity")
        if len(result) != 2:
            raise ValueError("shadow work journal reserve response is malformed")
        new_count, raw_conflict_fields = result
        if not isinstance(new_count, int) or isinstance(new_count, bool) or not 0 <= new_count <= len(works):
            raise ValueError("shadow work journal reserve response is malformed")
        if not isinstance(raw_conflict_fields, (list, tuple)):
            raise ValueError("shadow work journal reserve response is malformed")
        field_to_work = {work.work_field: work for work in works}
        conflicts = []
        for raw_field in raw_conflict_fields:
            field = raw_field.decode("utf-8") if isinstance(raw_field, bytes) else raw_field
            work = field_to_work.get(field)
            if work is None:
                raise ValueError("shadow work journal reserve response is malformed")
            conflicts.append(work)
        if new_count + len(conflicts) > len(works):
            raise ValueError("shadow work journal reserve response is malformed")
        if conflicts:
            self.reserve_conflicts += len(conflicts)
            logger.warning(
                "Shadow work journal reserve skipped %d conflicting item(s) out of %d for account=%s; "
                "stored entries left untouched",
                len(conflicts), len(works), account_id,
            )
        return ShadowReserveResult(new_count, tuple(conflicts))

    async def acknowledge(self, work: ShadowPendingWork) -> bool:
        if not isinstance(work, ShadowPendingWork):
            raise ValueError("shadow work journal requires pending work")
        result = await self.redis.eval(
            _ACKNOWLEDGE_SCRIPT,
            2,
            shadow_work_journal_key(work.route.account_id),
            SHADOW_WORK_ACCOUNTS_KEY,
            work.work_field,
            work.serialized_payload(),
            work.route.account_id,
        )
        if not isinstance(result, int) or isinstance(result, bool) or result not in (-1, 0, 1):
            raise ValueError("shadow work journal acknowledgement response is malformed")
        if result == -1:
            # The stored entry holds a different payload than the one we tried
            # to acknowledge (it may be in flight elsewhere, or already stale).
            # Leave it untouched and report a non-fatal miss rather than
            # crashing the caller -- acknowledging can't correct a conflict.
            self.acknowledge_conflicts += 1
            logger.warning(
                "Shadow work journal acknowledgement conflict for account=%s field=%s; leaving stored entry untouched",
                work.route.account_id, work.work_field,
            )
            return False
        return result == 1

    async def load_account(self, account_id: int) -> tuple[ShadowPendingWork, ...]:
        if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
            raise ValueError("shadow work journal load requires a positive integer account")
        raw_records = await self.redis.eval(
            _LOAD_ACCOUNT_SCRIPT,
            2,
            shadow_work_journal_key(account_id),
            SHADOW_WORK_ACCOUNTS_KEY,
            account_id,
        )
        if not isinstance(raw_records, (list, tuple)) or len(raw_records) % 2:
            raise ValueError("shadow work journal load response is malformed")
        pending = []
        for index in range(0, len(raw_records), 2):
            raw_field, raw_payload = raw_records[index:index + 2]
            field = raw_field.decode("utf-8") if isinstance(raw_field, bytes) else raw_field
            payload = raw_payload.decode("utf-8") if isinstance(raw_payload, bytes) else raw_payload
            try:
                data = json.loads(payload)
                if set(data) != {
                    "account_id", "bot_id", "candle_start", "category_user_id", "product_id",
                    "subscription_fingerprint", "timeframe",
                }:
                    raise ValueError
                work = ShadowPendingWork(
                    route=ShadowRoute(
                        account_id=data["account_id"],
                        bot_id=data["bot_id"],
                        category_user_id=data["category_user_id"],
                        product_id=data["product_id"],
                        timeframe=data["timeframe"],
                    ),
                    candle_start=data["candle_start"],
                    subscription_fingerprint=data["subscription_fingerprint"],
                )
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError("stored shadow work payload is malformed") from exc
            if work.route.account_id != account_id or field != work.work_field:
                raise ValueError("stored shadow work payload violates its account scope")
            pending.append(work)
        return tuple(sorted(pending, key=lambda item: item.work_field))

    async def pending_account_ids(self) -> tuple[int, ...]:
        raw_ids = await self.redis.smembers(SHADOW_WORK_ACCOUNTS_KEY)
        account_ids = []
        for raw_account_id in raw_ids:
            try:
                canonical = raw_account_id.decode("utf-8") if isinstance(raw_account_id, bytes) else raw_account_id
                account_id = int(canonical)
            except (TypeError, ValueError, UnicodeDecodeError) as exc:
                raise ValueError("stored shadow work account catalog is malformed") from exc
            if account_id <= 0 or str(account_id) != canonical:
                raise ValueError("stored shadow work account catalog is malformed")
            account_ids.append(account_id)
        if len(account_ids) != len(set(account_ids)):
            raise ValueError("stored shadow work account catalog is malformed")
        return tuple(sorted(account_ids))

    async def usage(self, *, max_accounts: int) -> ShadowJournalUsage:
        if not isinstance(max_accounts, int) or isinstance(max_accounts, bool) or max_accounts <= 0:
            raise ValueError("shadow work usage account capacity must be a positive integer")
        account_ids = await self.pending_account_ids()
        if len(account_ids) > max_accounts:
            raise RuntimeError("shadow work journal exceeded telemetry account sampling capacity")
        pipeline = self.redis.pipeline(transaction=False)
        pipeline.memory_usage(SHADOW_WORK_ACCOUNTS_KEY)
        for account_id in account_ids:
            key = shadow_work_journal_key(account_id)
            pipeline.hlen(key)
            pipeline.memory_usage(key)
        results = await pipeline.execute()
        if not isinstance(results, (list, tuple)) or len(results) != 1 + (2 * len(account_ids)):
            raise ValueError("shadow work journal usage response is malformed")
        catalog_memory = results[0]
        if catalog_memory is not None and (
            not isinstance(catalog_memory, int) or isinstance(catalog_memory, bool) or catalog_memory < 0
        ):
            raise ValueError("shadow work journal memory usage is malformed")
        pending_work = 0
        memory_bytes = catalog_memory or 0
        for index in range(1, len(results), 2):
            pending, memory = results[index:index + 2]
            if not isinstance(pending, int) or isinstance(pending, bool) or pending < 0:
                raise ValueError("shadow work journal pending usage is malformed")
            if memory is not None and (not isinstance(memory, int) or isinstance(memory, bool) or memory < 0):
                raise ValueError("shadow work journal memory usage is malformed")
            pending_work += pending
            memory_bytes += memory or 0
        return ShadowJournalUsage(len(account_ids), pending_work, memory_bytes)


def shadow_work_journal_key(account_id: int) -> str:
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        raise ValueError("shadow work journal key requires a positive integer account")
    return f"{SHADOW_WORK_PREFIX}:{{account:{account_id}}}:pending"
