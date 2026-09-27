from copy import deepcopy

import pytest

from app.market_stream.resource_budget import MAX_REDIS_STREAM_BYTES, assess_resource_window


GIB = 1024**3
MIB = 1024**2


def _snapshot(*, sampled_at: float, cpu_ns: int, stream_bytes: int, monotonic_at: float | None = None) -> dict:
    return {
        "sampled_at": sampled_at,
        "monotonic_at": sampled_at if monotonic_at is None else monotonic_at,
        "topology": "combined",
        "services": {
            "zenithgrid.service": {
                "cpu_usage_ns": cpu_ns,
                "memory_current_bytes": 900 * MIB,
                "memory_peak_bytes": GIB,
                "restarts": 0,
            },
        },
        "stream_bytes_received": stream_bytes,
        "redis_stream_bytes": 4 * MIB,
        "redis_stream_peak_bytes": 4 * MIB,
        "api_probe_count": 0,
        "api_probe_failures": 0,
        "api_latency_max_seconds": None,
        "api_probe_max_gap_seconds": None,
        "leader_loss_events": 0,
        "oom_events": 0,
    }


def test_resource_window_passes_with_stable_headroom_and_healthy_probes():
    before = _snapshot(sampled_at=1_000, cpu_ns=10 * 10**9, stream_bytes=1_000)
    after = _snapshot(sampled_at=1_900, cpu_ns=910 * 10**9, stream_bytes=901_000)
    after.update({
        "api_probe_count": 30,
        "api_latency_max_seconds": 0.25,
        "api_probe_max_gap_seconds": 30.0,
    })

    result = assess_resource_window(before, after)

    assert result["ready_for_resource_review"] is True
    assert result["window_started_at_epoch"] == 1_000
    assert result["window_finished_at_epoch"] == 1_900
    assert result["topology"] == "combined"
    assert result["metrics"]["duration_seconds"] == 900
    assert result["metrics"]["cpu_percent"] == 100.0
    assert result["metrics"]["websocket_bytes_per_second"] == 1000.0
    assert all(result["checks"].values())


@pytest.mark.parametrize("topology", ["local", "local-split"])
def test_resource_window_accepts_fedora_local_topology(topology):
    before = _snapshot(sampled_at=1_000, cpu_ns=10 * 10**9, stream_bytes=1_000)
    after = _snapshot(sampled_at=1_900, cpu_ns=910 * 10**9, stream_bytes=901_000)
    before["topology"] = topology
    after["topology"] = topology
    before["services"] = {"zenithgrid-local.service": before["services"]["zenithgrid.service"]}
    after["services"] = {"zenithgrid-local.service": after["services"]["zenithgrid.service"]}
    after.update({
        "api_probe_count": 30,
        "api_latency_max_seconds": 0.25,
        "api_probe_max_gap_seconds": 30.0,
    })

    result = assess_resource_window(before, after)

    assert result["topology"] == topology
    assert result["ready_for_resource_review"] is True


def test_resource_window_accepts_exact_documented_boundaries():
    before = _snapshot(sampled_at=1_000, cpu_ns=0, stream_bytes=0)
    after = _snapshot(
        sampled_at=1_900,
        cpu_ns=int(900 * 10**9 * 1.5),
        stream_bytes=900 * 5 * MIB,
    )
    after["services"]["zenithgrid.service"]["memory_peak_bytes"] = int(2.5 * GIB)
    after.update({
        "redis_stream_bytes": MAX_REDIS_STREAM_BYTES,
        "redis_stream_peak_bytes": MAX_REDIS_STREAM_BYTES,
        "api_probe_count": 30,
        "api_latency_max_seconds": 2.0,
        "api_probe_max_gap_seconds": 30.0,
    })

    result = assess_resource_window(before, after)

    assert result["ready_for_resource_review"] is True
    assert result["metrics"]["cpu_percent"] == 150.0
    assert result["metrics"]["websocket_bytes_per_second"] == 5 * MIB


@pytest.mark.parametrize(
    ("mutate", "failed_check"),
    [
        (lambda _before, after: after.update(topology="split"), "topology_stable"),
        (
            lambda _before, after: after["services"].update({
                "zenithgrid-trader.service": deepcopy(after["services"]["zenithgrid.service"]),
            }),
            "service_set_stable",
        ),
        (lambda before, after: after.update(stream_bytes_received=before["stream_bytes_received"] - 1),
         "counters_monotonic"),
        (lambda _before, after: after["services"]["zenithgrid.service"].update(restarts=1),
         "no_service_restarts"),
        (lambda _before, after: after.update(redis_stream_peak_bytes=MAX_REDIS_STREAM_BYTES + 1),
         "redis_within_budget"),
        (
            lambda _before, after: after["services"]["zenithgrid.service"].update(
                memory_peak_bytes=int(2.5 * GIB) + 1,
            ),
            "memory_within_budget",
        ),
        (
            lambda before, after: after["services"]["zenithgrid.service"].update(
                cpu_usage_ns=before["services"]["zenithgrid.service"]["cpu_usage_ns"]
                + int(900 * 10**9 * 1.50001),
            ),
            "cpu_within_budget",
        ),
        (
            lambda before, after: after.update(
                stream_bytes_received=before["stream_bytes_received"] + 900 * 5 * MIB + 1,
            ),
            "websocket_ingress_within_budget",
        ),
        (lambda _before, after: after.update(api_probe_count=29), "api_probe_cadence"),
        (lambda _before, after: after.update(api_probe_max_gap_seconds=31.001), "api_probe_cadence"),
        (lambda _before, after: after.update(api_probe_failures=1), "api_health_healthy"),
        (lambda _before, after: after.update(api_latency_max_seconds=2.001), "api_latency_within_budget"),
        (lambda _before, after: after.update(leader_loss_events=1), "no_trading_leader_loss"),
        (lambda _before, after: after.update(oom_events=1), "no_oom_events"),
    ],
)
def test_resource_window_fails_closed_on_unsafe_or_incomparable_evidence(mutate, failed_check):
    before = _snapshot(sampled_at=1_000, cpu_ns=10 * 10**9, stream_bytes=1_000)
    after = _snapshot(sampled_at=1_900, cpu_ns=910 * 10**9, stream_bytes=901_000)
    after.update({
        "api_probe_count": 30,
        "api_latency_max_seconds": 0.25,
        "api_probe_max_gap_seconds": 30.0,
    })
    mutate(before, after)

    result = assess_resource_window(before, after)

    assert result["ready_for_resource_review"] is False
    assert result["checks"][failed_check] is False
    assert failed_check in result["failed_checks"]


def test_resource_window_rejects_malformed_snapshot_instead_of_coercing_values():
    before = _snapshot(sampled_at=1_000, cpu_ns=0, stream_bytes=0)
    after = _snapshot(sampled_at=1_900, cpu_ns=1, stream_bytes=1)
    after["services"]["zenithgrid.service"]["cpu_usage_ns"] = "1"

    with pytest.raises(ValueError, match="cpu_usage_ns"):
        assess_resource_window(before, after)


@pytest.mark.parametrize("invalid_time", [float("nan"), float("inf")])
def test_resource_window_rejects_non_finite_timestamps(invalid_time):
    before = _snapshot(sampled_at=1_000, cpu_ns=0, stream_bytes=0)
    after = _snapshot(sampled_at=invalid_time, cpu_ns=1, stream_bytes=1)

    with pytest.raises(ValueError, match="finite"):
        assess_resource_window(before, after)


def test_resource_window_uses_monotonic_rates_but_fails_on_wall_clock_jump():
    before = _snapshot(sampled_at=1_000, monotonic_at=10, cpu_ns=0, stream_bytes=0)
    after = _snapshot(
        sampled_at=100_000,
        monotonic_at=910,
        cpu_ns=900 * 10**9,
        stream_bytes=900_000,
    )
    after.update({
        "api_probe_count": 30,
        "api_latency_max_seconds": 0.1,
        "api_probe_max_gap_seconds": 30.0,
    })

    result = assess_resource_window(before, after)

    assert result["ready_for_resource_review"] is False
    assert result["checks"]["wall_clock_stable"] is False
    assert result["metrics"]["duration_seconds"] == 900
    assert result["metrics"]["cpu_percent"] == 100.0


def test_resource_window_rejects_restarted_container_identity_with_stable_launcher():
    before = _snapshot(sampled_at=1000, cpu_ns=0, stream_bytes=0)
    after = _snapshot(sampled_at=1900, cpu_ns=1000, stream_bytes=1000)
    for snapshot, started_at in ((before, "first-start"), (after, "second-start")):
        snapshot["topology"] = "local"
        launcher = snapshot["services"].pop("zenithgrid.service")
        snapshot["services"]["zenithgrid-local.service"] = launcher
        snapshot["services"][f"container:zenith-box:same-id:{started_at}"] = dict(launcher)
    after.update(api_probe_count=30, api_latency_max_seconds=0.1, api_probe_max_gap_seconds=30)
    result = assess_resource_window(before, after)
    assert result["checks"]["service_set_stable"] is False
    assert result["ready_for_resource_review"] is False
