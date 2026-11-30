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


@pytest.mark.asyncio
async def test_trailing_stop_fires_below_trigger(tmp_path):
    snapshots, market = cycle_intents.load_fixture("trailing_stop")
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert [i["action"] for i in python] == ["sell"], python
    assert [i["action"] for i in rust] == ["sell"], rust
    problems = cycle_intents.compare(python, rust)
    assert not problems, f"trailing_stop diverged: {problems}\npy={python}\nrs={rust}"


@pytest.mark.asyncio
async def test_trailing_stop_holds_above_trigger(tmp_path):
    # Boundary variant: same setup at 116, above the 114 TSL trigger.
    # The TSL must NOT fire; instead the default take-profit fires
    # (+16% over avg 100), and both sides must agree on THAT exit.
    snapshots, market = cycle_intents.load_fixture("trailing_stop")
    market = copy.deepcopy(market)
    market["prices"] = {"ETH-USD": 116.0}
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert [i["action"] for i in python] == ["sell"], python
    assert [i["action"] for i in rust] == ["sell"], rust
    assert "Take profit" in python[0]["params"]["reason"], python
    assert "Take profit" in rust[0]["params"]["reason"], rust
    assert "Trailing stop" not in python[0]["params"]["reason"], python
    assert "Trailing stop" not in rust[0]["params"]["reason"], rust
    assert cycle_intents.compare(python, rust) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("price,expect_tsl", [(114.0, True), (114.0 - 1e-9, True), (114.0 + 1e-9, False)])
async def test_trailing_stop_at_exact_trigger(tmp_path, price, expect_tsl):
    # Exact-trigger variants: trigger = 120 * (1 - 5%) = 114.
    # Both sides use <= for longs (Python indicator_based.py:998,
    # Rust engine/strategy/exits.rs), so exactly 114.0 FIRES the TSL
    # while 114.0 + 1e-9 holds (TP takes over). Assert the SAME verdict
    # on both sides at each point, not just agreement in the abstract.
    snapshots, market = cycle_intents.load_fixture("trailing_stop")
    market = copy.deepcopy(market)
    market["prices"] = {"ETH-USD": price}
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert [i["action"] for i in python] == [i["action"] for i in rust] == ["sell"]
    assert ("Trailing stop" in python[0]["params"]["reason"]) == expect_tsl, python
    assert ("Trailing stop" in rust[0]["params"]["reason"]) == expect_tsl, rust
    assert cycle_intents.compare(python, rust) == []


@pytest.mark.asyncio
async def test_entry_signal_true_opens(tmp_path):
    snapshots, market = cycle_intents.load_fixture("entry_signal")
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert [i["action"] for i in python] == ["buy"], python
    assert [i["action"] for i in rust] == ["buy"], rust
    assert cycle_intents.compare(python, rust) == []


@pytest.mark.asyncio
async def test_entry_signal_false_stays_out(tmp_path):
    # Boundary variant: the signal off means no entry on either side.
    snapshots, market = cycle_intents.load_fixture("entry_signal")
    market = copy.deepcopy(market)
    market["signal_inputs"] = {"entry_signals": {"long": False, "short": False}}
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    assert [i["action"] for i in python] == ["none"], python
    assert [i["action"] for i in rust] == ["none"], rust
    assert cycle_intents.compare(python, rust) == []


@pytest.mark.asyncio
async def test_short_entry_signal_opens_short(tmp_path):
    # Bidirectional bot, no position, short signal on. Verified behavior
    # (BOTH sides agree): a short entry surfaces as a buy-side intent
    # carrying a "SHORT entry" reason - the intent schema labels entries
    # by order side here, not by direction. Intended, not a shared quirk:
    # Python _check_base_order_conditions (indicator_based.py:566) returns
    # (True, amount, "SHORT entry (conditions met)...") via should_buy
    # (:799-808), and a True there maps to action=buy/side=BUY
    # (cycle_intents.py:170-174, same as live); direction rides along in
    # signal_data["direction"] for position creation.
    snapshots, market = cycle_intents.load_fixture("short_entry")
    python = await cycle_intents.python_intents(snapshots, market)
    rust = cycle_intents.rust_intents(snapshots, market, tmp_path)
    for got, name in ((python, "python"), (rust, "rust")):
        assert [i["action"] for i in got] == ["buy"], (name, got)
        assert "SHORT entry" in got[0]["params"]["reason"], (name, got)
    problems = cycle_intents.compare(python, rust)
    assert not problems, f"short_entry diverged: {problems}\npy={python}\nrs={rust}"


@pytest.mark.asyncio
async def test_two_accounts_do_not_bleed(tmp_path):
    # Scoping: account 7 (balance 100) and account 8 (balance 999999)
    # run in one tick. Combined per-account intents must equal separate
    # runs on both sides (a bleed - e.g. 7 seeing 8's balance or position
    # 800 - changes the amounts), and both sides must agree.
    snapshots, market = cycle_intents.load_fixture("two_accounts")
    py_both = await cycle_intents.python_intents(snapshots, market)
    rs_both = cycle_intents.rust_intents(snapshots, market, tmp_path)
    # Teeth: the two accounts must produce DIFFERENT buy amounts, and BOTH
    # balances must bind (intended_7 = 150 > 100 caps acct 7 at 100;
    # intended_8 = 300 < 999999 leaves acct 8 uncapped but > 100, so the
    # MIN-balance code mutant binds for acct 8 too). If both accounts ever
    # agreed on one amount, combined==separate would prove nothing.
    for got, name in ((py_both, "python"), (rs_both, "rust")):
        by_acct = {i["account_id"]: i["params"]["amount"] for i in got}
        assert by_acct[7] != by_acct[8], (name, by_acct)
        assert (by_acct[7], by_acct[8]) == (100.0, 300.0), (name, by_acct)
    for only in ([snapshots[0]], [snapshots[1]]):
        py_one = await cycle_intents.python_intents(only, market)
        rs_one = cycle_intents.rust_intents(only, market, tmp_path)
        acct = only[0]["account_id"]
        assert sorted(map(str, py_one)) == sorted(
            map(str, [i for i in py_both if i["account_id"] == acct])), acct
        assert sorted(map(str, rs_one)) == sorted(
            map(str, [i for i in rs_both if i["account_id"] == acct])), acct
    assert cycle_intents.compare(py_both, rs_both) == []


@pytest.mark.asyncio
async def test_agree_on_missing_balance(tmp_path):
    # Both sides must fail identically when the balance is absent:
    # error intent, kind inputs, detail naming the account.
    snapshots, market = cycle_intents.load_fixture("basic")
    nobalance = copy.deepcopy(market)
    del nobalance["balances"]["7"]
    python = await cycle_intents.python_intents(snapshots, nobalance)
    rust = cycle_intents.rust_intents(snapshots, nobalance, tmp_path)
    assert python and rust
    assert python[0]["action"] == "error", python
    assert python[0]["params"]["kind"] == "inputs", python
    assert rust[0]["action"] == "error", rust
    assert cycle_intents.compare(python, rust) == []
