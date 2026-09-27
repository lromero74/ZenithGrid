import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from app.market_stream.health import HEALTH_REDIS_KEY
from app.market_stream.resource_budget import assess_resource_window
from app.market_stream.resource_sampler import (
    _collect_redis_stream_bytes,
    _collect_local_container_metrics,
    _count_log_events,
    _probe_api_health,
    collect_resource_snapshot,
    detect_stream_service_topology,
    sample_resource_window,
)


class FakeRedis:
    def __init__(self) -> None:
        self.values = {
            HEALTH_REDIS_KEY: json.dumps({"bytes_received": 123_456}),
        }
        self.memory = {
            "zenith:market-stream:health": 1_000,
            "zenith:market-stream:acceptance": 2_000,
            "zenith:market-stream:other": None,
        }
        self.pipeline_count = 0

    async def get(self, key: str):
        return self.values.get(key)

    async def scan_iter(self, *, match: str) -> AsyncIterator[str]:
        assert match == "zenith:market-stream:*"
        for key in self.memory:
            yield key

    async def memory_usage(self, key: str):
        return self.memory[key]

    def pipeline(self, *, transaction: bool):
        assert transaction is False
        self.pipeline_count += 1
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis = redis
        self.keys = []

    def memory_usage(self, key: str):
        self.keys.append(key)
        return self

    async def execute(self):
        return [self.redis.memory[key] for key in self.keys]


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()


def _topology_runner(
    active_services: set[str],
    *,
    active_user_services: set[str] | None = None,
):
    active_user_services = active_user_services or set()

    def run(args: tuple[str, ...], *, check: bool = True) -> str:
        assert args[0] == "systemctl"
        if args[1:3] == ("--user", "is-active"):
            service = args[3]
            is_active = service in active_user_services
        else:
            assert args[1] == "is-active"
            service = args[2]
            is_active = service in active_services
        if is_active:
            return "active\n"
        if check:
            raise AssertionError("topology detection must tolerate inactive services")
        return "inactive\n"

    return run


def test_detect_stream_service_topology_supports_combined_split_and_fedora_local_units():
    combined = detect_stream_service_topology(
        run_command=_topology_runner({"zenithgrid.service"}),
    )
    split = detect_stream_service_topology(
        run_command=_topology_runner({"zenithgrid-web.service", "zenithgrid-trader.service"}),
    )
    local = detect_stream_service_topology(
        run_command=_topology_runner(set(), active_user_services={"zenithgrid-local.service"}),
    )

    assert combined == ("combined", ("zenithgrid.service",))
    assert split == ("split", ("zenithgrid-web.service", "zenithgrid-trader.service"))
    assert local == ("local", ("zenithgrid-local.service",))


def test_detect_stream_service_topology_supports_fedora_split_user_units():
    """docs/MODULAR_SERVICES.md stage A: per-service user units on fedora."""
    local_split = detect_stream_service_topology(
        run_command=_topology_runner(
            set(), active_user_services={"zenithgrid-web.service", "zenithgrid-trader.service"},
        ),
    )

    assert local_split == ("local-split", ("zenithgrid-web.service", "zenithgrid-trader.service"))


@pytest.mark.parametrize(
    "active_user_services",
    [
        {"zenithgrid-web.service"},  # half a split stack
        {"zenithgrid-web.service", "zenithgrid-trader.service", "zenithgrid-local.service"},
    ],
)
def test_detect_stream_service_topology_rejects_partial_or_mixed_fedora_units(active_user_services):
    with pytest.raises(RuntimeError, match="topology"):
        detect_stream_service_topology(
            run_command=_topology_runner(set(), active_user_services=active_user_services),
        )


def test_detect_stream_service_topology_rejects_mixed_local_and_legacy_units():
    with pytest.raises(RuntimeError, match="ambiguous"):
        detect_stream_service_topology(
            run_command=_topology_runner(
                {"zenithgrid.service"},
                active_user_services={"zenithgrid-local.service"},
            ),
        )


@pytest.mark.parametrize(
    "active_services",
    [
        set(),
        {"zenithgrid.service", "zenithgrid-web.service", "zenithgrid-trader.service"},
        {"zenithgrid-web.service"},
    ],
)
def test_detect_stream_service_topology_rejects_inactive_or_ambiguous_ownership(active_services):
    with pytest.raises(RuntimeError, match="topology"):
        detect_stream_service_topology(run_command=_topology_runner(active_services))


@pytest.mark.asyncio
async def test_collect_resource_snapshot_aggregates_active_services_and_redis_keys():
    outputs = {
        "zenithgrid-web.service": (
            "CPUUsageNSec=100\nMemoryCurrent=200\nMemoryPeak=300\nNRestarts=0\n"
        ),
        "zenithgrid-trader.service": (
            "CPUUsageNSec=400\nMemoryCurrent=500\nMemoryPeak=600\nNRestarts=1\n"
        ),
    }

    def run(args: tuple[str, ...], *, check: bool = True) -> str:
        assert check is True
        return outputs[args[2]]

    snapshot = await collect_resource_snapshot(
        FakeRedis(),
        topology="split",
        services=("zenithgrid-web.service", "zenithgrid-trader.service"),
        sampled_at=1_234.5,
        redis_peak_bytes=2_500,
        api_probe_count=30,
        api_probe_failures=0,
        api_latency_max_seconds=0.2,
        api_probe_max_gap_seconds=30.0,
        leader_loss_events=0,
        oom_events=0,
        run_command=run,
    )

    assert snapshot["sampled_at"] == 1_234.5
    assert snapshot["stream_bytes_received"] == 123_456
    assert snapshot["redis_stream_bytes"] == 3_000
    assert snapshot["redis_stream_peak_bytes"] == 3_000
    assert snapshot["services"]["zenithgrid-trader.service"]["memory_peak_bytes"] == 600
    assert snapshot["api_probe_count"] == 30
    assert snapshot["api_probe_max_gap_seconds"] == 30.0


@pytest.mark.asyncio
@pytest.mark.parametrize("in_container", [False, True])
@pytest.mark.parametrize("split_units", [False, True])
async def test_collect_resource_snapshot_reads_fedora_local_user_service_metrics(
    monkeypatch, in_container, split_units,
):
    monkeypatch.setattr("app.market_stream.resource_sampler.Path", lambda _path: SimpleNamespace(
        exists=lambda: in_container,
    ))
    container_id = "a" * 64
    cgroup = f"/user.slice/libpod-{container_id}.scope/container"

    def run(args: tuple[str, ...], *, check: bool = True) -> str:
        assert check is True
        if args[:3] == ("systemctl", "--user", "show"):
            return "CPUUsageNSec=100\nMemoryCurrent=200\nMemoryPeak=300\nNRestarts=0\n"
        if in_container:
            assert args[0] == "distrobox-host-exec"
            args = args[1:]
        if args == ("podman", "inspect", "zenith-box"):
            return json.dumps([{
                "Id": container_id, "State": {"Running": True, "Pid": 123, "StartedAt": "2026-09-08T16:00:00Z"},
                "RestartCount": 0,
            }])
        return {
            ("cat", "/proc/123/cgroup"): f"0::{cgroup}\n",
            ("cat", f"/sys/fs/cgroup{cgroup}/cpu.stat"): "usage_usec 2000000\nuser_usec 1000000\n",
            ("cat", f"/sys/fs/cgroup{cgroup}/memory.current"): "600000000\n",
            ("cat", f"/sys/fs/cgroup{cgroup}/memory.peak"): "800000000\n",
        }[args]

    topology, services = (
        ("local", ("zenithgrid-local.service",))
        if not split_units
        else ("local-split", ("zenithgrid-web.service", "zenithgrid-trader.service"))
    )
    snapshot = await collect_resource_snapshot(
        FakeRedis(),
        topology=topology,
        services=services,
        sampled_at=1_234.5,
        run_command=run,
    )

    assert snapshot["topology"] == topology
    for service in services:  # read with `systemctl --user show` (asserted in run)
        assert snapshot["services"][service]["memory_peak_bytes"] == 300
    container = snapshot["services"][f"container:zenith-box:{container_id}:2026-09-08T16:00:00Z"]
    assert container["cpu_usage_ns"] == 2_000_000_000
    assert container["memory_current_bytes"] == 600_000_000
    assert container["memory_peak_bytes"] == 800_000_000


@pytest.mark.asyncio
async def test_collect_resource_snapshot_rejects_missing_or_malformed_health_evidence():
    redis = FakeRedis()
    redis.values[HEALTH_REDIS_KEY] = json.dumps({"bytes_received": "123"})

    with pytest.raises(RuntimeError, match="bytes_received"):
        await collect_resource_snapshot(
            redis,
            topology="combined",
            services=("zenithgrid.service",),
            sampled_at=1,
            run_command=lambda _args, check=True: (
                "CPUUsageNSec=1\nMemoryCurrent=1\nMemoryPeak=1\nNRestarts=0\n"
            ),
        )


@pytest.mark.asyncio
async def test_redis_memory_collection_uses_bounded_pipeline_batches():
    redis = FakeRedis()
    redis.memory = {
        f"zenith:market-stream:candle:{index}": 10
        for index in range(501)
    }

    total = await _collect_redis_stream_bytes(redis)

    assert total == 5_010
    assert redis.pipeline_count == 3


def test_api_probe_requires_healthy_status_and_expected_process_role():
    times = iter((10.0, 10.25, 20.0, 20.5))

    healthy = _probe_api_health(
        "combined",
        opener=lambda _url, timeout: FakeResponse({"status": "ok", "process_role": "combined"}),
        monotonic=lambda: next(times),
    )
    degraded = _probe_api_health(
        "combined",
        opener=lambda _url, timeout: FakeResponse({"status": "degraded", "process_role": "combined"}),
        monotonic=lambda: next(times),
    )

    assert healthy == (True, 0.25)
    assert degraded == (False, 0.5)


def test_api_probe_checks_both_split_process_roles():
    requested_urls = []
    times = iter((10.0, 10.25))

    def opener(url: str, timeout: int):
        requested_urls.append((url, timeout))
        role = "web" if url.endswith(":8100/api/health") else "trader"
        return FakeResponse({"status": "ok", "process_role": role})

    result = _probe_api_health("split", opener=opener, monotonic=lambda: next(times))

    assert result == (True, 0.25)
    assert requested_urls == [
        ("http://127.0.0.1:8100/api/health", 5),
        ("http://127.0.0.1:8101/api/health", 5),
    ]


def test_api_probe_checks_both_fedora_local_process_roles():
    requested_urls = []
    times = iter((10.0, 10.25))

    def opener(url: str, timeout: int):
        requested_urls.append((url, timeout))
        role = "web" if url.endswith(":8100/api/health") else "trader"
        return FakeResponse({"status": "ok", "process_role": role})

    result = _probe_api_health("local", opener=opener, monotonic=lambda: next(times))

    assert result == (True, 0.25)
    assert requested_urls == [
        ("http://127.0.0.1:8100/api/health", 5),
        ("http://127.0.0.1:8101/api/health", 5),
    ]


def test_log_event_count_matches_both_trading_leader_loss_signatures():
    output = "\n".join((
        "Trading leader renewal failing (2.0s remaining); terminating fail-closed",
        "Trading leader lease lost; terminating fail-closed",
    ))

    count = _count_log_events(
        ("zenithgrid.service",),
        started_at=1_000,
        patterns=("trading leader lease lost", "trading leader renewal failing"),
        run_command=lambda _args, check=True: output,
    )

    assert count == 2


def test_log_event_count_reads_fedora_local_user_journal():
    calls = []

    def run(args: tuple[str, ...], *, check: bool = True) -> str:
        calls.append(args)
        return "Trading leader lease lost; terminating fail-closed"

    count = _count_log_events(
        ("zenithgrid-local.service",),
        started_at=1_000,
        patterns=("trading leader lease lost",),
        user=True,
        run_command=run,
    )

    assert count == 1
    assert calls == [
        (
            "journalctl", "--user", "--since", "@1000", "--no-pager", "-o", "cat",
            "-u", "zenithgrid-local.service",
        )
    ]


def test_log_event_count_scope_follows_topology_not_unit_name():
    """zenithgrid-web/trader are system units on Lightsail but user units on fedora."""
    calls = []

    def run(args: tuple[str, ...], *, check: bool = True) -> str:
        calls.append(args)
        return ""

    _count_log_events(SPLIT, started_at=1, patterns=("x",), user=True, run_command=run)
    _count_log_events(SPLIT, started_at=1, patterns=("x",), user=False, run_command=run)

    assert calls[0][:2] == ("journalctl", "--user")
    assert "--user" not in calls[1]


SPLIT = ("zenithgrid-web.service", "zenithgrid-trader.service")


def test_api_probe_checks_both_fedora_split_process_roles():
    requested_urls = []
    times = iter((10.0, 10.25))

    def opener(url: str, timeout: int):
        requested_urls.append(url)
        role = "web" if url.endswith(":8100/api/health") else "trader"
        return FakeResponse({"status": "ok", "process_role": role})

    assert _probe_api_health("local-split", opener=opener, monotonic=lambda: next(times)) == (True, 0.25)
    assert requested_urls == ["http://127.0.0.1:8100/api/health", "http://127.0.0.1:8101/api/health"]


@pytest.mark.asyncio
async def test_sample_resource_window_takes_paired_samples_and_repeated_api_probes():
    now = [1_000.0]
    monotonic_now = [100.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds + 0.001
        monotonic_now[0] += seconds + 0.001

    def opener(_url: str, timeout: int):
        now[0] += 0.2
        monotonic_now[0] += 0.2
        return FakeResponse({"status": "ok", "process_role": "combined"})

    def run(args: tuple[str, ...], *, check: bool = True) -> str:
        if args[:2] == ("systemctl", "is-active"):
            return "active\n" if args[2] == "zenithgrid.service" else "inactive\n"
        if args[:3] == ("systemctl", "--user", "is-active"):
            return "inactive\n"
        if args[:2] == ("systemctl", "show"):
            return "CPUUsageNSec=100\nMemoryCurrent=200\nMemoryPeak=300\nNRestarts=0\n"
        if args[0] == "journalctl":
            return ""
        raise AssertionError(args)

    before, after = await sample_resource_window(
        FakeRedis(),
        duration_seconds=900,
        interval_seconds=30,
        sleep=sleep,
        clock=lambda: now[0],
        monotonic=lambda: monotonic_now[0],
        run_command=run,
        opener=opener,
    )

    assert before["sampled_at"] == 1_000
    assert after["sampled_at"] == pytest.approx(1_900, abs=0.01)
    assert after["api_probe_count"] == 30
    assert after["api_probe_failures"] == 0
    assert after["api_latency_max_seconds"] == pytest.approx(0.2)
    assert after["api_probe_max_gap_seconds"] <= 31
    assert assess_resource_window(before, after)["ready_for_resource_review"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration_seconds", "interval_seconds"),
    [
        (899, 30),
        (3_601, 30),
        (900, 4.999),
        (900, 30.001),
        (float("inf"), 30),
        (900, float("nan")),
    ],
)
async def test_sample_resource_window_rejects_unsafe_duration_or_probe_cadence(
    duration_seconds,
    interval_seconds,
):
    with pytest.raises(ValueError, match="resource sample"):
        await sample_resource_window(
            FakeRedis(),
            duration_seconds=duration_seconds,
            interval_seconds=interval_seconds,
        )


@pytest.mark.parametrize("bad_part", ["inactive", "cgroup", "cpu", "memory"])
def test_container_resource_accounting_fails_closed_on_missing_evidence(bad_part, monkeypatch):
    monkeypatch.setattr("app.market_stream.resource_sampler.Path", lambda _path: SimpleNamespace(exists=lambda: False))
    identity = "b" * 64
    root = f"/sys/fs/cgroup/user.slice/libpod-{identity}.scope/container"

    def run(args, *, check=True):
        if args == ("podman", "inspect", "zenith-box"):
            return json.dumps([{
                "Id": identity, "RestartCount": 0,
                "State": {"Running": bad_part != "inactive", "Pid": 123, "StartedAt": "2026-09-08T16:00:00Z"},
            }])
        if args == ("cat", "/proc/123/cgroup"):
            return "0::/unrelated" if bad_part == "cgroup" else "0::" + root.removeprefix("/sys/fs/cgroup")
        if args[-1].endswith("cpu.stat"):
            return "user_usec 1" if bad_part == "cpu" else "usage_usec 1000"
        return "max" if bad_part == "memory" else "2000000"

    with pytest.raises(RuntimeError, match="zenith-box"):
        _collect_local_container_metrics(run_command=run)
