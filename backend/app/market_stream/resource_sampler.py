"""Read-only production evidence collection for stream resource acceptance."""

import asyncio
import json
import math
import re
import subprocess
import time
import urllib.request
from collections.abc import Awaitable, Callable
from typing import Any
from pathlib import Path, PurePosixPath

from app.market_stream.health import HEALTH_REDIS_KEY


COMBINED_SERVICE = "zenithgrid.service"
SPLIT_SERVICES = ("zenithgrid-web.service", "zenithgrid-trader.service")
LOCAL_COMBINED_SERVICE = "zenithgrid-local.service"
# fedora runs user units (the combined stack, or per-service units); Lightsail
# runs system units. zenithgrid-web/-trader exist in both scopes, so the scope
# follows the topology, never the unit name.
USER_SCOPED_TOPOLOGIES = frozenset({"local", "local-split"})
RESOURCE_TOPOLOGIES = frozenset({"combined", "split", *USER_SCOPED_TOPOLOGIES})
STREAM_REDIS_PATTERN = "zenith:market-stream:*"
MIN_RESOURCE_SAMPLE_SECONDS = 15 * 60
MAX_RESOURCE_SAMPLE_SECONDS = 60 * 60
MIN_API_PROBE_INTERVAL_SECONDS = 5.0
MAX_API_PROBE_INTERVAL_SECONDS = 30.0
REDIS_SAMPLE_INTERVAL_SECONDS = 5 * 60
REDIS_MEMORY_BATCH_SIZE = 250

CommandRunner = Callable[..., str]


def detect_stream_service_topology(
    *,
    run_command: CommandRunner | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Return the one valid active ZenithGrid service topology."""
    runner = run_command or _run_command
    services = (COMBINED_SERVICE, *SPLIT_SERVICES)
    active = {
        service: runner(("systemctl", "is-active", service), check=False).strip() == "active"
        for service in services
    }
    user_active = {
        service: runner(("systemctl", "--user", "is-active", service), check=False).strip() == "active"
        for service in (LOCAL_COMBINED_SERVICE, *SPLIT_SERVICES)
    }
    local_active = user_active[LOCAL_COMBINED_SERVICE]
    any_user = any(user_active.values())
    if active[COMBINED_SERVICE] and not any(active[service] for service in SPLIT_SERVICES) and not any_user:
        return "combined", (COMBINED_SERVICE,)
    if not active[COMBINED_SERVICE] and all(active[service] for service in SPLIT_SERVICES) and not any_user:
        return "split", SPLIT_SERVICES
    if not any(active.values()) and local_active and not any(user_active[s] for s in SPLIT_SERVICES):
        return "local", (LOCAL_COMBINED_SERVICE,)
    if not any(active.values()) and not local_active and all(user_active[s] for s in SPLIT_SERVICES):
        return "local-split", SPLIT_SERVICES
    raise RuntimeError(
        "ZenithGrid service topology is inactive or ambiguous: "
        f"system {active}, user {user_active}"
    )


async def collect_resource_snapshot(
    redis: Any,
    *,
    topology: str,
    services: tuple[str, ...],
    sampled_at: float,
    monotonic_at: float | None = None,
    redis_peak_bytes: int = 0,
    api_probe_count: int = 0,
    api_probe_failures: int = 0,
    api_latency_max_seconds: float | None = None,
    api_probe_max_gap_seconds: float | None = None,
    leader_loss_events: int = 0,
    oom_events: int = 0,
    run_command: CommandRunner | None = None,
) -> dict[str, Any]:
    """Collect one systemd, Redis, and stream-counter snapshot."""
    if topology not in RESOURCE_TOPOLOGIES or not services:
        raise ValueError("resource snapshot topology and services are required")
    runner = run_command or _run_command
    service_metrics = {}
    properties = "CPUUsageNSec,MemoryCurrent,MemoryPeak,NRestarts"
    for service in services:
        output = runner(
            _systemctl_command("show", service, f"--property={properties}", user=topology in USER_SCOPED_TOPOLOGIES),
            check=True,
        )
        service_metrics[service] = _parse_systemctl_show(output, service)

    if topology in USER_SCOPED_TOPOLOGIES:
        container_key, metrics = _collect_local_container_metrics(run_command=runner)
        service_metrics[container_key] = metrics

    raw_health = await redis.get(HEALTH_REDIS_KEY)
    if not raw_health:
        raise RuntimeError(f"required stream telemetry is missing: {HEALTH_REDIS_KEY}")
    try:
        health = json.loads(raw_health)
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("stream health telemetry is malformed") from exc
    stream_bytes = health.get("bytes_received") if isinstance(health, dict) else None
    if not isinstance(stream_bytes, int) or isinstance(stream_bytes, bool) or stream_bytes < 0:
        raise RuntimeError("stream health bytes_received is malformed")
    redis_bytes = await _collect_redis_stream_bytes(redis)
    return {
        "sampled_at": sampled_at,
        "monotonic_at": sampled_at if monotonic_at is None else monotonic_at,
        "topology": topology,
        "services": service_metrics,
        "stream_bytes_received": stream_bytes,
        "redis_stream_bytes": redis_bytes,
        "redis_stream_peak_bytes": max(redis_peak_bytes, redis_bytes),
        "api_probe_count": api_probe_count,
        "api_probe_failures": api_probe_failures,
        "api_latency_max_seconds": api_latency_max_seconds,
        "api_probe_max_gap_seconds": api_probe_max_gap_seconds,
        "leader_loss_events": leader_loss_events,
        "oom_events": oom_events,
    }


async def sample_resource_window(
    redis: Any,
    *,
    duration_seconds: float = 15 * 60,
    interval_seconds: float = 30,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
    run_command: CommandRunner | None = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Collect comparable samples while probing API health and Redis peak usage."""
    if (
        not math.isfinite(duration_seconds)
        or not MIN_RESOURCE_SAMPLE_SECONDS <= duration_seconds <= MAX_RESOURCE_SAMPLE_SECONDS
    ):
        raise ValueError("resource sample duration must be finite and between 900 and 3600 seconds")
    if (
        not math.isfinite(interval_seconds)
        or not MIN_API_PROBE_INTERVAL_SECONDS <= interval_seconds <= MAX_API_PROBE_INTERVAL_SECONDS
    ):
        raise ValueError("resource sample interval must be finite and between 5 and 30 seconds")
    runner = run_command or _run_command
    topology, services = detect_stream_service_topology(run_command=runner)
    started_at = clock()
    started_monotonic = monotonic()
    before = await collect_resource_snapshot(
        redis,
        topology=topology,
        services=services,
        sampled_at=started_at,
        monotonic_at=started_monotonic,
        run_command=runner,
    )
    redis_peak_bytes = before["redis_stream_bytes"]
    api_probe_count = 0
    api_probe_failures = 0
    api_latency_max_seconds: float | None = None
    api_probe_max_gap_seconds: float | None = None
    last_probe_started_at: float | None = None
    deadline = started_monotonic + duration_seconds
    next_probe_at = started_monotonic
    next_redis_sample = started_monotonic + REDIS_SAMPLE_INTERVAL_SECONDS
    while True:
        current_monotonic = monotonic()
        if current_monotonic >= deadline:
            break
        if current_monotonic < next_probe_at:
            await sleep(min(next_probe_at - current_monotonic, deadline - current_monotonic))
            continue
        probe_started_at = monotonic()
        if probe_started_at >= deadline:
            break
        previous_probe_at = last_probe_started_at or started_monotonic
        probe_gap = max(0.0, probe_started_at - previous_probe_at)
        api_probe_max_gap_seconds = max(api_probe_max_gap_seconds or 0.0, probe_gap)
        last_probe_started_at = probe_started_at
        healthy, latency = _probe_api_health(
            topology,
            opener=opener,
            monotonic=monotonic,
        )
        api_probe_count += 1
        api_probe_failures += int(not healthy)
        api_latency_max_seconds = max(api_latency_max_seconds or 0.0, latency)
        next_probe_at += interval_seconds
        current_monotonic = monotonic()
        if current_monotonic >= next_redis_sample:
            redis_peak_bytes = max(redis_peak_bytes, await _collect_redis_stream_bytes(redis))
            while next_redis_sample <= current_monotonic:
                next_redis_sample += REDIS_SAMPLE_INTERVAL_SECONDS

    finished_at = clock()
    finished_monotonic = monotonic()
    if last_probe_started_at is not None:
        tail_gap = max(0.0, finished_monotonic - last_probe_started_at)
        api_probe_max_gap_seconds = max(api_probe_max_gap_seconds or 0.0, tail_gap)
    final_topology, final_services = detect_stream_service_topology(run_command=runner)
    leader_loss_events = _count_log_events(
        services,
        started_at=started_at,
        patterns=("trading leader lease lost", "trading leader renewal failing"),
        user=topology in USER_SCOPED_TOPOLOGIES,
        run_command=runner,
    )
    oom_events = _count_log_events(
        (),
        started_at=started_at,
        patterns=("out of memory", "oom-kill", "killed process"),
        kernel=True,
        run_command=runner,
    )
    after = await collect_resource_snapshot(
        redis,
        topology=final_topology,
        services=final_services,
        sampled_at=finished_at,
        monotonic_at=finished_monotonic,
        redis_peak_bytes=redis_peak_bytes,
        api_probe_count=api_probe_count,
        api_probe_failures=api_probe_failures,
        api_latency_max_seconds=api_latency_max_seconds,
        api_probe_max_gap_seconds=api_probe_max_gap_seconds,
        leader_loss_events=leader_loss_events,
        oom_events=oom_events,
        run_command=runner,
    )
    return before, after


def _run_command(args: tuple[str, ...], *, check: bool = True) -> str:
    result = subprocess.run(args, capture_output=True, check=False, text=True, timeout=30)
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        raise RuntimeError(f"resource evidence command failed: {' '.join(args)}: {detail}")
    return result.stdout


def _collect_local_container_metrics(*, run_command: CommandRunner) -> tuple[str, dict[str, int]]:
    """Measure the Podman workload outside the Distrobox launcher unit's cgroup."""
    prefix = ("distrobox-host-exec",) if Path("/run/.containerenv").exists() else ()
    inspected = json.loads(run_command((*prefix, "podman", "inspect", "zenith-box"), check=True))
    if not isinstance(inspected, list) or len(inspected) != 1 or not isinstance(inspected[0], dict):
        raise RuntimeError("zenith-box container identity is unavailable")
    container = inspected[0]
    identity = container.get("Id", "")
    state = container.get("State", {})
    pid, started_at = state.get("Pid"), state.get("StartedAt")
    restarts = container.get("RestartCount")
    if (
        not isinstance(identity, str) or re.fullmatch(r"[0-9a-f]{64}", identity) is None
        or state.get("Running") is not True
        or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
        or not isinstance(started_at, str) or not started_at
        or not isinstance(restarts, int) or isinstance(restarts, bool) or restarts < 0
    ):
        raise RuntimeError("zenith-box container identity is unavailable or inactive")
    membership = run_command((*prefix, "cat", f"/proc/{pid}/cgroup"), check=True)
    paths = [line[3:] for line in membership.splitlines() if line.startswith("0::")]
    if (
        len(paths) != 1 or not paths[0].startswith("/") or ".." in PurePosixPath(paths[0]).parts
        or f"libpod-{identity}.scope" not in PurePosixPath(paths[0]).parts
    ):
        raise RuntimeError("zenith-box cgroup v2 identity is unavailable or mismatched")
    root = "/sys/fs/cgroup" + paths[0]
    cpu = dict(line.split() for line in run_command((*prefix, "cat", root + "/cpu.stat"), check=True).splitlines())
    raw = {
        "cpu_usage_ns": cpu.get("usage_usec", ""),
        "memory_current_bytes": run_command((*prefix, "cat", root + "/memory.current"), check=True).strip(),
        "memory_peak_bytes": run_command((*prefix, "cat", root + "/memory.peak"), check=True).strip(),
    }
    if any(not value.isdigit() for value in raw.values()):
        raise RuntimeError("zenith-box CPU or memory accounting is unavailable or malformed")
    metrics = {key: int(value) for key, value in raw.items()}
    metrics["cpu_usage_ns"] *= 1_000
    metrics["restarts"] = restarts
    return f"container:zenith-box:{identity}:{started_at}", metrics


def _systemctl_command(action: str, service: str, *args: str, user: bool) -> tuple[str, ...]:
    """Build a systemctl command in the topology's systemd scope."""
    return ("systemctl", *(("--user",) if user else ()), action, service, *args)


def _parse_systemctl_show(output: str, service: str) -> dict[str, int]:
    raw = {}
    for line in output.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            raw[key] = value
    mapping = {
        "cpu_usage_ns": "CPUUsageNSec",
        "memory_current_bytes": "MemoryCurrent",
        "memory_peak_bytes": "MemoryPeak",
        "restarts": "NRestarts",
    }
    parsed = {}
    for field, property_name in mapping.items():
        value = raw.get(property_name)
        if value is None or not value.isdigit():
            raise RuntimeError(f"systemd {service} {property_name} is unavailable or malformed")
        parsed[field] = int(value)
    return parsed


async def _collect_redis_stream_bytes(redis: Any) -> int:
    total = 0
    batch = []
    async for key in redis.scan_iter(match=STREAM_REDIS_PATTERN):
        batch.append(key)
        if len(batch) >= REDIS_MEMORY_BATCH_SIZE:
            total += await _collect_redis_memory_batch(redis, batch)
            batch = []
    if batch:
        total += await _collect_redis_memory_batch(redis, batch)
    return total


async def _collect_redis_memory_batch(redis: Any, keys: list[Any]) -> int:
    pipeline = redis.pipeline(transaction=False)
    for key in keys:
        pipeline.memory_usage(key)
    usages = await pipeline.execute()
    total = 0
    for usage in usages:
        if usage is None:
            continue
        if not isinstance(usage, int) or isinstance(usage, bool) or usage < 0:
            raise RuntimeError("Redis stream key memory usage is malformed")
        total += usage
    return total


def _probe_api_health(
    topology: str,
    *,
    opener: Callable[..., Any],
    monotonic: Callable[[], float],
) -> tuple[bool, float]:
    endpoints = (
        (("http://127.0.0.1:8100/api/health", "combined"),)
        if topology == "combined"
        else (
            ("http://127.0.0.1:8100/api/health", "web"),
            ("http://127.0.0.1:8101/api/health", "trader"),
        )
    )
    started_at = monotonic()
    healthy = True
    for url, expected_role in endpoints:
        try:
            with opener(url, timeout=5) as response:
                payload = json.loads(response.read())
            healthy = healthy and (
                payload.get("status") == "ok"
                and payload.get("process_role") == expected_role
            )
        except Exception:
            healthy = False
    return healthy, max(0.0, monotonic() - started_at)


def _count_log_events(
    services: tuple[str, ...],
    *,
    started_at: float,
    patterns: tuple[str, ...],
    kernel: bool = False,
    user: bool = False,
    run_command: CommandRunner,
) -> int:
    args = ["journalctl"]
    if user:
        args.append("--user")
    args.extend(("--since", f"@{int(started_at)}", "--no-pager", "-o", "cat"))
    if kernel:
        args.append("-k")
    else:
        for service in services:
            args.extend(("-u", service))
    output = run_command(tuple(args), check=True).lower()
    return sum(output.count(pattern.lower()) for pattern in patterns)
