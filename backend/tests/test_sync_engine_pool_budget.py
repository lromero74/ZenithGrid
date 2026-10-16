"""Sync-engine pool budget (sync-engine-pool lane).

The exchange sync path used by calculate_market_budget
(app/coinbase_api/account_balance_api.py via app.database.get_sync_engine)
must live INSIDE the ResourcePlan pg budget. A default QueuePool beside the
sized async pools can hold 15 pg connections with no accounting anywhere.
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


def test_sync_path_total_fits_pg_budget(monkeypatch):
    """Sized pools + sync slice must fit usable pg connections, every role."""
    for role in ROLES:
        for pg_max in PG_SIZES:
            plan = _plan_for(monkeypatch, role, pg_max)
            write, read, sync = _pool_totals(plan)
            assert write + read + sync <= plan.usable, (
                f"{role} pg_max={pg_max}: write={write} read={read} sync={sync} "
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
