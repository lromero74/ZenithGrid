"""Fail-closed assessment of paired production stream resource samples."""

import math

from typing import Any

from app.market_stream.resource_sampler import RESOURCE_TOPOLOGIES


MIN_RESOURCE_WINDOW_SECONDS = 15 * 60
MAX_SERVICE_MEMORY_PEAK_BYTES = int(2.5 * 1024**3)
MAX_SERVICE_CPU_PERCENT = 150.0
MAX_REDIS_STREAM_BYTES = 96 * 1024**2
MAX_WEBSOCKET_BYTES_PER_SECOND = 5 * 1024**2
MAX_API_LATENCY_SECONDS = 2.0
MAX_API_PROBE_INTERVAL_SECONDS = 30.0
MAX_API_PROBE_GAP_SECONDS = 31.0
MAX_WALL_CLOCK_DRIFT_SECONDS = 5.0

_SERVICE_FIELDS = (
    "cpu_usage_ns",
    "memory_current_bytes",
    "memory_peak_bytes",
    "restarts",
)


def assess_resource_window(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    minimum_duration_seconds: float = MIN_RESOURCE_WINDOW_SECONDS,
) -> dict[str, Any]:
    """Assess paired system/Redis/API samples without accepting reset counters."""
    _validate_snapshot(before, "before")
    _validate_snapshot(after, "after")
    if not math.isfinite(minimum_duration_seconds) or minimum_duration_seconds <= 0:
        raise ValueError("minimum resource window duration must be positive")

    duration = after["monotonic_at"] - before["monotonic_at"]
    wall_duration = after["sampled_at"] - before["sampled_at"]
    topology_stable = before["topology"] == after["topology"]
    service_set_stable = set(before["services"]) == set(after["services"])
    counters_monotonic = service_set_stable and _service_counters_monotonic(before, after)
    counters_monotonic = counters_monotonic and (
        after["stream_bytes_received"] >= before["stream_bytes_received"]
    )

    cpu_percent = None
    websocket_bytes_per_second = None
    if duration > 0 and counters_monotonic:
        cpu_delta = _sum_service_field(after, "cpu_usage_ns") - _sum_service_field(before, "cpu_usage_ns")
        cpu_percent = (cpu_delta / (duration * 1_000_000_000)) * 100
        stream_delta = after["stream_bytes_received"] - before["stream_bytes_received"]
        websocket_bytes_per_second = stream_delta / duration

    memory_peak_bytes = _sum_service_field(after, "memory_peak_bytes")
    restart_delta = None
    if service_set_stable:
        restart_delta = _sum_service_field(after, "restarts") - _sum_service_field(before, "restarts")
    checks = {
        "minimum_window": duration >= minimum_duration_seconds,
        "wall_clock_stable": (
            wall_duration >= 0
            and abs(wall_duration - duration) <= MAX_WALL_CLOCK_DRIFT_SECONDS
        ),
        "topology_stable": topology_stable,
        "service_set_stable": service_set_stable,
        "counters_monotonic": counters_monotonic,
        "memory_within_budget": memory_peak_bytes <= MAX_SERVICE_MEMORY_PEAK_BYTES,
        "cpu_within_budget": cpu_percent is not None and cpu_percent <= MAX_SERVICE_CPU_PERCENT,
        "redis_within_budget": after["redis_stream_peak_bytes"] <= MAX_REDIS_STREAM_BYTES,
        "websocket_ingress_within_budget": (
            websocket_bytes_per_second is not None
            and websocket_bytes_per_second <= MAX_WEBSOCKET_BYTES_PER_SECOND
        ),
        "no_service_restarts": restart_delta == 0,
        "api_health_healthy": (
            after["api_probe_count"] > 0
            and after["api_probe_failures"] == 0
        ),
        "api_probe_cadence": (
            after["api_probe_count"] >= _required_api_probe_count(duration)
            and after["api_probe_max_gap_seconds"] is not None
            and after["api_probe_max_gap_seconds"] <= MAX_API_PROBE_GAP_SECONDS
        ),
        "api_latency_within_budget": (
            after["api_latency_max_seconds"] is not None
            and after["api_latency_max_seconds"] <= MAX_API_LATENCY_SECONDS
        ),
        "no_trading_leader_loss": after["leader_loss_events"] == 0,
        "no_oom_events": after["oom_events"] == 0,
    }
    failed = [name for name, passed in checks.items() if not passed]
    return {
        "window_started_at_epoch": before["sampled_at"],
        "window_finished_at_epoch": after["sampled_at"],
        "topology": after["topology"],
        "ready_for_resource_review": not failed,
        "checks": checks,
        "failed_checks": failed,
        "limits": {
            "minimum_duration_seconds": minimum_duration_seconds,
            "service_memory_peak_bytes": MAX_SERVICE_MEMORY_PEAK_BYTES,
            "service_cpu_percent": MAX_SERVICE_CPU_PERCENT,
            "redis_stream_bytes": MAX_REDIS_STREAM_BYTES,
            "websocket_bytes_per_second": MAX_WEBSOCKET_BYTES_PER_SECOND,
            "api_latency_seconds": MAX_API_LATENCY_SECONDS,
            "api_probe_interval_seconds": MAX_API_PROBE_INTERVAL_SECONDS,
            "api_probe_gap_seconds": MAX_API_PROBE_GAP_SECONDS,
            "wall_clock_drift_seconds": MAX_WALL_CLOCK_DRIFT_SECONDS,
        },
        "metrics": {
            "duration_seconds": duration,
            "wall_clock_duration_seconds": wall_duration,
            "service_memory_peak_bytes": memory_peak_bytes,
            "cpu_percent": round(cpu_percent, 6) if cpu_percent is not None else None,
            "redis_stream_peak_bytes": after["redis_stream_peak_bytes"],
            "websocket_bytes_per_second": (
                round(websocket_bytes_per_second, 6)
                if websocket_bytes_per_second is not None
                else None
            ),
            "service_restart_delta": restart_delta,
            "api_probe_count": after["api_probe_count"],
            "api_probe_failures": after["api_probe_failures"],
            "api_latency_max_seconds": after["api_latency_max_seconds"],
            "api_probe_max_gap_seconds": after["api_probe_max_gap_seconds"],
            "leader_loss_events": after["leader_loss_events"],
            "oom_events": after["oom_events"],
        },
    }


def _validate_snapshot(snapshot: dict[str, Any], label: str) -> None:
    if not isinstance(snapshot, dict):
        raise ValueError(f"{label} resource snapshot must be an object")
    _require_number(snapshot.get("sampled_at"), f"{label}.sampled_at")
    _require_number(snapshot.get("monotonic_at"), f"{label}.monotonic_at")
    if snapshot.get("topology") not in RESOURCE_TOPOLOGIES:
        raise ValueError(f"{label}.topology is invalid")
    services = snapshot.get("services")
    if not isinstance(services, dict) or not services:
        raise ValueError(f"{label}.services must be a non-empty object")
    for service_name, service in services.items():
        if not isinstance(service_name, str) or not service_name or not isinstance(service, dict):
            raise ValueError(f"{label}.services is invalid")
        for field in _SERVICE_FIELDS:
            _require_nonnegative_int(service.get(field), f"{label}.{service_name}.{field}")
    for field in (
        "stream_bytes_received",
        "redis_stream_bytes",
        "redis_stream_peak_bytes",
        "api_probe_count",
        "api_probe_failures",
        "leader_loss_events",
        "oom_events",
    ):
        _require_nonnegative_int(snapshot.get(field), f"{label}.{field}")
    if snapshot["redis_stream_peak_bytes"] < snapshot["redis_stream_bytes"]:
        raise ValueError(f"{label}.redis_stream_peak_bytes cannot be below current usage")
    if snapshot["api_probe_failures"] > snapshot["api_probe_count"]:
        raise ValueError(f"{label}.api_probe_failures cannot exceed probe count")
    latency = snapshot.get("api_latency_max_seconds")
    if latency is not None:
        _require_number(latency, f"{label}.api_latency_max_seconds", nonnegative=True)
    probe_gap = snapshot.get("api_probe_max_gap_seconds")
    if probe_gap is not None:
        _require_number(probe_gap, f"{label}.api_probe_max_gap_seconds", nonnegative=True)


def _require_number(value: Any, field: str, *, nonnegative: bool = False) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{field} must be numeric")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{field} must be finite")
    if nonnegative and parsed < 0:
        raise ValueError(f"{field} must be non-negative")
    return parsed


def _require_nonnegative_int(value: Any, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _sum_service_field(snapshot: dict[str, Any], field: str) -> int:
    return sum(service[field] for service in snapshot["services"].values())


def _service_counters_monotonic(before: dict[str, Any], after: dict[str, Any]) -> bool:
    for service_name, before_service in before["services"].items():
        after_service = after["services"][service_name]
        if after_service["cpu_usage_ns"] < before_service["cpu_usage_ns"]:
            return False
        if after_service["restarts"] < before_service["restarts"]:
            return False
    return True


def _required_api_probe_count(duration_seconds: float) -> int:
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        return 1
    return max(1, math.floor(duration_seconds / MAX_API_PROBE_INTERVAL_SECONDS))
