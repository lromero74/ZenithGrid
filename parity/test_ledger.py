"""The route ledger is generated from reality and must be committed current."""

import httpx
import pytest

import ledger
from conftest import covered_routes


@pytest.fixture(scope="module")
def generated(py_app, rust_server, all_items):
    with httpx.Client(base_url=rust_server, timeout=30) as client:
        return ledger.build(py_app, client, covered_routes(all_items))


def test_every_marker_names_a_real_python_route(generated, all_items):
    known = {f"{r['method']} {r['path']}" for r in generated["routes"]}
    unknown = covered_routes(all_items) - known
    assert not unknown, f"covers() markers for routes Python does not have: {sorted(unknown)}"


def test_every_ported_route_has_a_parity_scenario(generated):
    untested = [f"{r['method']} {r['path']}" for r in generated["routes"] if r["rust"] and not r["covered"]]
    assert not untested, f"Rust serves routes with no parity scenario: {untested}"


def test_committed_ledger_is_current(generated, request):
    if request.config.getoption("--write-ledger"):
        ledger.write(generated)
    committed = ledger.load()
    assert committed == generated, (
        "parity/route_ledger.json is stale; regenerate with `pytest parity --write-ledger`"
    )


def test_no_python_route_disappears(generated):
    committed = {f"{r['method']} {r['path']}" for r in ledger.load().get("routes", [])}
    current = {f"{r['method']} {r['path']}" for r in generated["routes"]}
    assert committed <= current, f"routes vanished from Python: {sorted(committed - current)}"
