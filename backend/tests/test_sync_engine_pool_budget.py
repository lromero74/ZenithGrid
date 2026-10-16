"""Sync-engine pool budget (sync-engine-pool lane).

The exchange sync path used by calculate_market_budget
(app/coinbase_api/account_balance_api.py via app.database.get_sync_engine)
is capped at a fixed SYNC_POOL_SIZE + SYNC_POOL_OVERFLOW = 2 + 1 = 3 slice.

2026-10-16 incident: v3.62.20 funded that cap by carving 3 conns out of
write_pool_overflow (trader 16+8 -> 16+5). In prod this STARVED the trader
write pool: 441x "QueuePool limit of size 16 overflow 5 reached" with bot
processing / auto-buy / limit-order failures, fills halted ~50min, rolled
back to v3.62.19. Write-pool overflow is LOAD-BEARING burst capacity under
real bot concurrency, not idle headroom — so the sync slice is capped AND
accounted separately, never carved from the write pool.

Accepted overshoot (documented, not a bug): combined-role worst case at
pg_max=100 is write(85) + read(11) + sync(3) = 99 vs usable 96. The sync
slice's 3 conns are rarely held simultaneously with full pool saturation
(one fast local SELECT per call), and split-prod — the real prod topology —
worst case is web(27) + trader(30) = 57 <= 96. No test here may assert
per-role write+read+sync <= usable for combined; that would force another
carve and re-create the starvation.
"""

import importlib
from types import SimpleNamespace

PG_SIZES = (25, 100, 200)
ROLES = ("combined", "web", "trader")


def _plan_for(monkeypatch, role, pg_max):
    monkeypatch.setenv("PROCESS_ROLE", role)
    import app.server_resources as sr
    importlib.reload(sr)
    monkeypatch.setattr(sr, "_get_pg_max_connections", lambda: pg_max)
    sr._plan = None
    return sr.ResourcePlan()


def _pool_totals(plan):
    write = plan.write_pool_size + plan.write_pool_overflow
    read = plan.read_pool_size + plan.read_pool_overflow
    sync = plan.sync_pool_size + plan.sync_pool_overflow
    return write, read, sync


def test_write_pool_uncarved_matches_pre_carve_formula(monkeypatch):
    """Write pool must equal the pre-carve formula EXACTLY — no sync carve."""
    for role in ROLES:
        for pg_max in PG_SIZES:
            plan = _plan_for(monkeypatch, role, pg_max)
            write_total = plan.monitor_slots + plan.api_slots
            write, _, _ = _pool_totals(plan)
            assert write == write_total, (
                f"{role} pg_max={pg_max}: write={write} != "
                f"monitor+api={write_total} (sync slice carved from write pool)"
            )
            if write_total:
                assert plan.write_pool_overflow == max(1, write_total - plan.write_pool_size), (
                    f"{role} pg_max={pg_max}: overflow={plan.write_pool_overflow} != "
                    f"max(1, {write_total}-{plan.write_pool_size})"
                )


def test_sized_pools_fit_pg_budget(monkeypatch):
    """Sized async pools (write+read) fit usable pg connections, every role.

    The sync slice is capped at 3 and accounted separately (see split test),
    not carved — so it is deliberately excluded here. Combined worst case
    write+read == usable exactly (96 <= 96 at pg_max=100).
    """
    for role in ROLES:
        for pg_max in PG_SIZES:
            plan = _plan_for(monkeypatch, role, pg_max)
            write, read, _ = _pool_totals(plan)
            assert write + read <= plan.usable, (
                f"{role} pg_max={pg_max}: write={write} read={read} "
                f"exceeds usable={plan.usable}"
            )


def test_split_process_total_with_sync_fits_pg_budget(monkeypatch):
    """web + trader pools, each counting its own sync engine, fit one pg."""
    totals = []
    usable = None
    for role in ("web", "trader"):
        plan = _plan_for(monkeypatch, role, 100)
        usable = plan.usable
        write, read, sync = _pool_totals(plan)
        totals.append(write + read + sync)
    assert sum(totals) <= usable, f"split total {sum(totals)} exceeds usable={usable}"


def test_sync_slice_still_capped_at_three(monkeypatch):
    """Sync slice stays capped at SYNC_POOL_SIZE + SYNC_POOL_OVERFLOW = 3."""
    import app.server_resources as sr
    assert sr.SYNC_POOL_SIZE == 2
    assert sr.SYNC_POOL_OVERFLOW == 1
    for role in ROLES:
        plan = _plan_for(monkeypatch, role, 100)
        assert plan.sync_pool_size == 2
        assert plan.sync_pool_overflow == 1
        assert plan.sync_slots == 3


def test_sync_engine_honors_plan_pool_cap(monkeypatch):
    """A freshly built sync engine must not exceed the planned sync slice."""
    plan = _plan_for(monkeypatch, "combined", 100)
    sync_cap = plan.sync_pool_size + plan.sync_pool_overflow

    import app.database as db
    # Exercise the postgres branch without a live pg: create_engine is lazy,
    # so no connection is opened; only pool sizing is inspected.
    monkeypatch.setattr(
        db, "settings",
        SimpleNamespace(database_url="postgresql+asyncpg://u:p@localhost:5432/db"),
    )
    monkeypatch.setattr(db, "_sync_engine", None)
    engine = db.get_sync_engine()
    try:
        pool = engine.pool
        capacity = pool.size() + max(0, pool._max_overflow)
        assert capacity <= sync_cap, f"sync engine holds {capacity} > planned {sync_cap}"
    finally:
        engine.dispose()
