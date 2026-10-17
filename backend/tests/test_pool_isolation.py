"""Pool isolation Phase 1 (2026-10-01 warmup-rebuild surge incident).

A warmup-rebuild surge exhausted the shared write pool and a trading-critical
fail-mark commit was lost (row stayed open). Non-critical writes get their own
small pool plus a bounded-retry helper so they can never starve trading writes.
"""

import asyncio
import importlib
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

import app.server_resources as sr
from app.database import (
    async_session_maker,
    engine,
    noncritical_async_session_maker,
    noncritical_engine,
    read_async_session_maker,
    read_engine,
    run_noncritical_write,
)

ROLES = ("combined", "web", "trader")
PG_SHAPES = (25, 100, 200)


def _plan_for(monkeypatch, role, pg_max):
    monkeypatch.setenv("PROCESS_ROLE", role)
    importlib.reload(sr)
    monkeypatch.setattr(sr, "_get_pg_max_connections", lambda: pg_max)
    sr._plan = None
    return sr.ResourcePlan()


class TestNoncriticalPoolExists:
    def test_engine_is_separate_object(self):
        assert noncritical_engine is not engine
        assert noncritical_engine is not read_engine

    def test_session_maker_is_separate_object(self):
        assert noncritical_async_session_maker is not async_session_maker
        assert noncritical_async_session_maker is not read_async_session_maker

    def test_pool_max_is_three(self):
        assert sr.NONCRITICAL_POOL_MAX == 3

    def test_pool_timeout_is_bounded(self):
        assert sr.NONCRITICAL_POOL_TIMEOUT <= 10


class _FakeSession:
    def __init__(self, events):
        self._events = events

    async def __aenter__(self):
        self._events.append("open")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self._events.append("close")
        return False

    async def commit(self):
        self._events.append("commit")


def _factory(events):
    return lambda: _FakeSession(events)


def _patch_sleep(monkeypatch, events):
    async def fake_sleep(delay):
        events.append(f"sleep:{delay}")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


class TestRunNoncriticalWrite:
    async def test_success_returns_true(self, monkeypatch):
        events = []
        _patch_sleep(monkeypatch, events)

        async def ok(session):
            events.append("work")

        assert await run_noncritical_write("warmup", ok, session_factory=_factory(events)) is True
        assert events == ["open", "work", "commit", "close"]

    async def test_persistent_failure_returns_false_after_exactly_max_attempts(self, monkeypatch, caplog):
        events = []
        _patch_sleep(monkeypatch, events)
        calls = []

        async def boom(session):
            calls.append(1)
            raise RuntimeError("boom")

        with caplog.at_level(logging.CRITICAL, logger="app.database"):
            result = await run_noncritical_write(
                "warmup-rebuild", boom, session_factory=_factory(events),
                max_attempts=3, base_delay_seconds=0.5,
            )
        assert result is False
        assert len(calls) == 3  # exactly max_attempts, then give up
        # Connection never held across backoff sleeps: every sleep follows a
        # close, with exponential backoff, and no trailing sleep after give-up.
        assert events == [
            "open", "close", "sleep:0.5",
            "open", "close", "sleep:1.0",
            "open", "close",
        ]
        crit = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert any(
            "DROPPED non-critical write" in r.getMessage() and "warmup-rebuild" in r.getMessage()
            for r in crit
        ), "give-up must log CRITICAL 'DROPPED non-critical write <name>'"

    async def test_transient_failure_retries_then_succeeds(self, monkeypatch):
        events = []
        _patch_sleep(monkeypatch, events)
        calls = []

        async def flaky(session):
            calls.append(1)
            if len(calls) < 2:
                raise RuntimeError("transient")
            events.append("work")

        result = await run_noncritical_write(
            "warmup", flaky, session_factory=_factory(events),
            max_attempts=3, base_delay_seconds=0.5,
        )
        assert result is True
        assert len(calls) == 2
        assert events == ["open", "close", "sleep:0.5", "open", "work", "commit", "close"]


# Out-of-band Rust web consumer (rs-web): backend-rs/src/main.rs builds its
# pool with PgPoolOptions::new().max_connections(10) — a fixed 10-conn slice
# outside the Python ResourcePlan budget that must still fit pg_max.
RS_WEB_CONNS = 10


@pytest.mark.parametrize("pg_max", (100, 200))
def test_split_cross_process_worst_case_fits_pg_max(monkeypatch, pg_max):
    """Split-prod worst case: web + trader lanes plus rs-web must fit pg_max."""
    plans = {role: _plan_for(monkeypatch, role, pg_max) for role in ROLES}
    if pg_max == 100:
        # Pin the load-bearing write formula: trader@100 must stay 16+8
        # (v3.62.20 carved overflow 8->5 and prod starved on 2026-10-16).
        assert (plans["trader"].write_pool_size, plans["trader"].write_pool_overflow) == (16, 8)
    for plan in plans.values():
        # Non-critical slice is a fixed headroom-funded 3+0, identical for every role.
        assert (plan.noncritical_pool_size, plan.noncritical_pool_overflow) == (3, 0)

    def lanes(plan):
        return (
            plan.write_pool_size + plan.write_pool_overflow
            + plan.read_pool_size + plan.read_pool_overflow
            + plan.noncritical_slots + plan.sync_slots
        )

    total = lanes(plans["web"]) + lanes(plans["trader"]) + RS_WEB_CONNS
    assert total <= pg_max, f"split worst case pg_max={pg_max}: total={total}"


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("pg_max", PG_SHAPES)
def test_pool_budget_fits_pg_max(monkeypatch, role, pg_max):
    """write + read + noncrit + sync-steady-state(1) must fit pg_max."""
    plan = _plan_for(monkeypatch, role, pg_max)
    write = plan.write_pool_size + plan.write_pool_overflow
    read = plan.read_pool_size + plan.read_pool_overflow
    total = write + read + sr.NONCRITICAL_POOL_MAX + 1  # sync holds ~1 steady-state conn
    assert total <= pg_max, f"{role} pg_max={pg_max}: write={write} read={read} total={total}"


def _tiny_sqlite_engine(tmp_path, name):
    return create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/{name}.db",
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=5,
        connect_args={"check_same_thread": False},
    )


class TestIsolationTopology:
    """Saturating one pool must not starve the other (like-for-like: separate
    small QueuePool engines, as prod uses separate QueuePool engines)."""

    async def test_saturated_pool_a_does_not_starve_pool_b(self, tmp_path):
        pool_a = _tiny_sqlite_engine(tmp_path, "a")
        pool_b = _tiny_sqlite_engine(tmp_path, "b")
        try:
            held = await pool_a.connect()  # saturates pool A (its only slot)
            try:
                async with pool_b.connect() as conn:
                    assert (await conn.execute(text("SELECT 1"))).scalar() == 1
            finally:
                await held.close()
        finally:
            await pool_a.dispose()
            await pool_b.dispose()

    async def test_saturated_pool_b_does_not_starve_pool_a(self, tmp_path):
        pool_a = _tiny_sqlite_engine(tmp_path, "a")
        pool_b = _tiny_sqlite_engine(tmp_path, "b")
        try:
            held = await pool_b.connect()  # saturates pool B (its only slot)
            try:
                async with pool_a.connect() as conn:
                    assert (await conn.execute(text("SELECT 1"))).scalar() == 1
            finally:
                await held.close()
        finally:
            await pool_a.dispose()
            await pool_b.dispose()
