import json
from pathlib import Path


FIXTURE_DIR = Path(__file__).parent / "fixtures"


def test_protocol_fixtures_are_valid_json_objects():
    fixture_paths = sorted(FIXTURE_DIR.glob("*.json"))

    assert {path.name for path in fixture_paths} == {
        "heartbeat.json",
        "malformed_numeric.json",
        "market_trades_out_of_order_duplicate.json",
        "market_trades_snapshot.json",
        "market_trades_update_multiple.json",
        "status_update.json",
        "subscriptions.json",
        "ticker_missing_bid_ask.json",
        "ticker_update.json",
        "unknown_channel.json",
    }
    for path in fixture_paths:
        assert isinstance(json.loads(path.read_text()), dict)


def test_trade_update_fixture_contains_multiple_trades():
    payload = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())

    assert payload["events"][0]["type"] == "update"
    assert len(payload["events"][0]["trades"]) > 1


def test_ordering_fixture_contains_duplicate_and_out_of_order_trades():
    payload = json.loads((FIXTURE_DIR / "market_trades_out_of_order_duplicate.json").read_text())
    trades = payload["events"][0]["trades"]

    assert trades[0]["trade_id"] == trades[2]["trade_id"]
    assert trades[1]["time"] < trades[0]["time"]


def test_adversarial_fixtures_capture_expected_protocol_edges():
    malformed = json.loads((FIXTURE_DIR / "malformed_numeric.json").read_text())
    missing_quote = json.loads((FIXTURE_DIR / "ticker_missing_bid_ask.json").read_text())
    status = json.loads((FIXTURE_DIR / "status_update.json").read_text())

    assert malformed["events"][0]["trades"][0]["price"] == "not-a-number"
    assert "best_bid" not in missing_quote["events"][0]["tickers"][0]
    assert status["channel"] == "status"
    assert status["events"][0]["products"][0]["status"] == "offline"
