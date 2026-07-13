from app.services.bot_scan_telemetry import get_bot_scan_telemetry, update_bot_scan_telemetry


def test_telemetry_updates_are_isolated_per_bot():
    update_bot_scan_telemetry(41, configured_pairs=393, selected_pairs=36)
    update_bot_scan_telemetry(42, configured_pairs=10)

    assert get_bot_scan_telemetry(41)["selected_pairs"] == 36
    assert get_bot_scan_telemetry(42)["configured_pairs"] == 10
    assert "selected_pairs" not in get_bot_scan_telemetry(42)


def test_get_telemetry_returns_copy():
    update_bot_scan_telemetry(43, configured_pairs=5)

    result = get_bot_scan_telemetry(43)
    result["configured_pairs"] = 999

    assert get_bot_scan_telemetry(43)["configured_pairs"] == 5
