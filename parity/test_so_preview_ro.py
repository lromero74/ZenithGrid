"""Parity: POST /api/bots/so-condition-preview served by Rust.

Pure compute (no auth, no DB, no live data), so every scenario compares the
full response verbatim. Malformed JSON envelopes are a documented framework
divergence (FastAPI 422 body vs axum) and are not covered; the named-config
400 IS covered (same status and body both sides).
"""

import pytest

ROUTE = "POST /api/bots/so-condition-preview"


def call(pair, config):
    return pair.call("POST", "/api/bots/so-condition-preview", json_body=config)


@pytest.mark.covers(ROUTE)
def test_empty_config(pair):
    r = call(pair, {"strategy_config": {}, "product_ids": []}).assert_same()
    assert len(r.py.json["orders"]) == 5
    assert r.py.json["orders"][0]["source"] == "global"


@pytest.mark.covers(ROUTE)
def test_counts_and_grace(pair):
    r = call(
        pair,
        {
            "strategy_config": {
                "max_safety_orders": "3",
                "grace_safety_orders": 1,
                "safety_order_conditions": [
                    {"type": "RSI", "operator": "<", "value": 30, "timeframe": "ONE_HOUR"}
                ],
            }
        },
    ).assert_same()
    assert len(r.py.json["orders"]) == 4
    assert r.py.json["orders"][3]["source"] == "grace"


@pytest.mark.covers(ROUTE)
def test_overrides_and_inheritance(pair):
    r = call(
        pair,
        {
            "strategy_config": {
                "max_safety_orders": 2,
                "grace_safety_orders": 1,
                "safety_order_overrides": [
                    {
                        "order_number": 2,
                        "mode": "custom",
                        "conditions": [{"type": "EMA", "operator": ">", "value": 1.5}],
                    }
                ],
            }
        },
    ).assert_same()
    assert r.py.json["orders"][1]["source"] == "custom"
    assert r.py.json["orders"][2]["source"] == "grace"


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize(
    "config",
    [
        {"strategy_config": {"max_safety_orders": "abc"}},
        {"strategy_config": {"grace_safety_orders": -1}},
    ],
)
def test_bad_counts_named_400(pair, config):
    r = call(pair, config).assert_same()
    assert r.py.status == 400
    assert r.py.json["detail"].startswith("[SO_PREVIEW_INVALID_CONFIG]")
