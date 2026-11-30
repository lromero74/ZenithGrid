"""Parity: Python strategy evaluators vs the Rust cycle runner on recorded states.

Same recorded inputs in, same intents out. The sandbox has no network and
no live exchange, so both sides run fully offline on fixture data.
"""

import copy

import pytest

import cycle_intents


@pytest.mark.asyncio
async def test_agree_on_fixture(tmp_path):
    snapshots, market = cycle_intents.load_fixture("basic")
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert python, "fixture produced no Python intents"
    assert rust, "fixture produced no Rust intents"
    assert cycle_intents.compare(python, rust) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fixture,expected_action",
    [("dca_trigger", "buy"), ("take_profit", "sell")],
)
async def test_agree_on_decision_branches(fixture, expected_action, tmp_path):
    snapshots, market = cycle_intents.load_fixture(fixture)
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert python, f"{fixture}: no Python intents"
    assert rust, f"{fixture}: no Rust intents"
    # Each fixture names the decision it exercises: a fixture that
    # "passes" with the wrong action is a vacuous test (the take_profit
    # fixture once yielded buy on both sides because DCA fired first).
    assert [i["action"] for i in python] == [expected_action], python
    assert [i["action"] for i in rust] == [expected_action], rust
    problems = cycle_intents.compare(python, rust)
    assert not problems, f"{fixture} diverged: {problems}\npy={python}\nrs={rust}"


@pytest.mark.asyncio
async def test_detects_missing_price(tmp_path):
    # Teeth: removing the price must change the verdict. If the
    # comparator ever goes blind (e.g. both sides error identically on
    # any input), this fails. The Rust side emits the mirrored
    # scope/no-market-price error intent while Python still buys.
    snapshots, market = cycle_intents.load_fixture("basic")
    python = await cycle_intents.python_intents(snapshots, market)
    assert python, "fixture produced no Python intents"
    mutated = copy.deepcopy(market)
    del mutated["prices"]["ETH-USD"]
    rust = cycle_intents.rust_intents(snapshots, mutated, tmp_path)
    problems = cycle_intents.compare(python, rust)
    assert problems, "missing price produced no detectable difference"
    assert any(p.startswith("BLOCKER") for p in problems), problems


@pytest.mark.asyncio
async def test_agree_on_missing_price(tmp_path):
    # Both sides must fail the same way when the price is absent.
    snapshots, market = cycle_intents.load_fixture("basic")
    noprice = copy.deepcopy(market)
    del noprice["prices"]["ETH-USD"]
    python = await cycle_intents.python_intents(snapshots, noprice)
    rust = cycle_intents.rust_intents(snapshots, noprice, tmp_path)
    assert python and rust
    assert cycle_intents.compare(python, rust) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fixture", ["basic", "take_profit"])
async def test_price_zero_differs_from_real_price(fixture, tmp_path):
    # Teeth for the price-0 trap: the same fixture evaluated with an
    # explicit price of 0 must produce a DIFFERENT verdict than at the
    # real market price on both sides. A regression that drops the
    # signal_data price injection would make price 0 the silent default
    # again - and this test would catch the collapse to identical verdicts.
    snapshots, market = cycle_intents.load_fixture(fixture)
    zero = copy.deepcopy(market)
    for product in list(zero["prices"]):
        zero["prices"][product] = 0.0
    zero["signal_inputs"] = dict(market.get("signal_inputs", {}), price=0.0)
    py_real = await cycle_intents.python_intents(snapshots, market)
    py_zero = await cycle_intents.python_intents(snapshots, zero)
    assert py_real and py_zero
    assert py_real != py_zero, f"{fixture}: price 0 must differ from real price (Python)"
    rs_real = cycle_intents.rust_intents(snapshots, market, tmp_path)
    rs_zero = cycle_intents.rust_intents(snapshots, zero, tmp_path)
    assert rs_real and rs_zero
    assert rs_real != rs_zero, f"{fixture}: price 0 must differ from real price (Rust)"
    # And at real prices both sides still agree.
    assert cycle_intents.compare(py_real, rs_real) == []


@pytest.mark.asyncio
async def test_dca_trigger_saturates_at_single_so(tmp_path):
    # Documents a real property, not blindness: at price 0 AND at the
    # real 95 both sides buy exactly SO#1 (amount 100.0). The balance cap
    # (100.0) stops the cascade after the first order, so the extra dip
    # to 0 cannot add more levels. If this ever diverges between sides,
    # the saturation logic itself disagrees.
    snapshots, market = cycle_intents.load_fixture("dca_trigger")
    zero = copy.deepcopy(market)
    for product in list(zero["prices"]):
        zero["prices"][product] = 0.0
    zero["signal_inputs"] = dict(market.get("signal_inputs", {}), price=0.0)
    py_real = await cycle_intents.python_intents(snapshots, market)
    py_zero = await cycle_intents.python_intents(snapshots, zero)
    assert py_real == py_zero
    assert py_real[0]["action"] == "buy"
    assert py_real[0]["params"]["reason"] == "Safety order #1"
    rs_real = cycle_intents.rust_intents(snapshots, market, tmp_path)
    rs_zero = cycle_intents.rust_intents(snapshots, zero, tmp_path)
    assert rs_real == rs_zero
    assert cycle_intents.compare(py_real, rs_real) == []


def test_scope_mismatch_is_a_blocker():
    left = [{"action": "buy", "account_id": 7, "bot_id": 70,
             "position_id": 700, "product_id": "ETH-USD", "side": "BUY",
             "params": {"amount": 1.0, "reason": "x"}}]
    # Same key, different decision: the field-level BLOCKER path.
    right = [dict(left[0], action="hold", side=None)]
    problems = cycle_intents.compare(left, right)
    assert any(p.startswith("BLOCKER") for p in problems), problems
    # A changed key removes the pair from the intersection entirely.
    moved = [dict(left[0], account_id=8)]
    problems = cycle_intents.compare(left, moved)
    assert any(p.startswith("SCOPE-SETS-DIFFER") for p in problems), problems


def test_missing_product_set_is_reported():
    left = [{"action": "none", "account_id": 7, "bot_id": 70,
             "position_id": None, "product_id": "ETH-USD", "side": None,
             "params": {"reason": "x"}}]
    problems = cycle_intents.compare(left, [])
    assert any(p.startswith("SCOPE-SETS-DIFFER") for p in problems), problems


def test_rust_bin_rebuilds_on_source_change(tmp_path):
    # Proves rust_bin() actually rebuilds: without it, a build-if-missing
    # shortcut lets the harness silently test a STALE binary after Rust
    # edits (two spurious failures observed). Touches the bin source mtime
    # into the future so cargo MUST rebuild, asserts the binary got newer,
    # then restores the mtime so the tree stays clean.
    import os
    import time

    root = cycle_intents._HERE.parent
    src = root / "backend-rs" / "src" / "bin" / "cycle_intents.rs"
    before = cycle_intents.rust_bin()
    before_mtime = before.stat().st_mtime
    orig = src.stat()
    try:
        future = time.time() + 30
        os.utime(src, (future, future))
        rebuilt = cycle_intents.rust_bin()
        assert rebuilt == before
        assert rebuilt.stat().st_mtime > before_mtime, (
            "binary was not rebuilt after the source changed")
    finally:
        os.utime(src, (orig.st_atime, orig.st_mtime))
