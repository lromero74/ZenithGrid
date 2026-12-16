#!/usr/bin/env python3
"""TDD for zgctl stack verbs (freebuff-10, parent muse-code).

Covers brief section 4: FakeHost seam double proving --json schema,
dry-run safety, down data safety, rust skip-note, warmup warning,
plus status provenance labels. Stdlib unittest only.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ZGCTL = Path(__file__).resolve().with_name("zgctl.py")
GRAPH = Path(__file__).resolve().with_name("services.toml")

spec = importlib.util.spec_from_file_location("zgctl_stack", ZGCTL)
assert spec and spec.loader
zgctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zgctl)  # type: ignore[union-attr]


class FakeHost:
    """Seam double like StubEmptyDB: records run/http calls, scripted readiness."""

    def __init__(self, split: bool = True) -> None:
        self.runs: list[list[str]] = []
        self.https: list[str] = []
        self.split = split
        self._now = 1000.0

    def run(self, args, *, check: bool = True):
        argv = list(args)
        self.runs.append(argv)
        flat = " ".join(argv)
        if "is-enabled" in argv:
            if self.split:
                return ""
            if check:
                raise zgctl.CommandFailed("is-enabled: disabled")
            return None
        if "is-active" in argv:
            return "active"
        if "show" in argv:
            return "MainPID=1234\nActiveEnterTimestamp=Wed 2026-10-22 01:02:03 UTC\n"
        if argv[:2] == ["git", "describe"]:
            # Hardened argv only: the v-release --match must be present, or
            # a multi-tag commit could report its rust tag instead.
            if "--match" in argv and "v[0-9]*.[0-9]*.[0-9]*" in argv:
                return "v3.63.27\n"
            if check:
                raise zgctl.CommandFailed("describe: no hardened match")
            return None
        if "pgrep" in argv:
            return ""
        if argv[:2] == ["ps", "-o"] or (len(argv) >= 2 and argv[1] == "ps"):
            return ""
        if "kill" in argv or "pkill" in argv:
            return ""
        if "pg_isready" in flat or "valkey-cli" in flat:
            if "valkey-cli" in flat:
                return "PONG"
            return ""
        return ""

    def http_json(self, url: str):
        self.https.append(url)
        if "8100" in url:
            return {"status": "ok", "process_role": "web", "version": "v3.63.27"}
        if "8101" in url:
            return {"status": "ok", "process_role": "trader", "version": "v3.63.27"}
        return None

    def sleep(self, seconds: float) -> None:
        self._now += seconds

    def now(self) -> float:
        return self._now


def load_graph():
    return zgctl.load_graph(GRAPH)


class TestStackJson(unittest.TestCase):
    def test_json_schema_keys_present(self):
        graph = load_graph()
        plan = zgctl.plan_all(graph)
        doc = zgctl.plan_to_json(graph, plan)
        for key in ("layers", "dependents", "warmup_services", "units", "refusals"):
            self.assertIn(key, doc, f"--json missing key {key}")

    def test_json_layers_topologically_ordered(self):
        graph = load_graph()
        plan = zgctl.plan_all(graph)
        doc = zgctl.plan_to_json(graph, plan)
        layers = doc["layers"]
        self.assertIsInstance(layers, list)
        pos = {}
        for i, layer in enumerate(layers):
            self.assertIsInstance(layer, list)
            for svc in layer:
                pos[svc] = i
        for svc, idx in pos.items():
            for dep in graph.services[svc].after:
                if dep in pos:
                    self.assertLess(pos[dep], idx, f"{svc} before dep {dep}")

    def test_json_valid_with_all_and_paths(self):
        graph = load_graph()
        for plan in (zgctl.plan_all(graph), zgctl.plan_for_paths(graph, ["backend/app/main.py"])):
            doc = zgctl.plan_to_json(graph, plan)
            for key in ("layers", "dependents", "warmup_services", "units", "refusals"):
                self.assertIn(key, doc)


class TestRestartUnitsSchema(unittest.TestCase):
    def test_json_has_restart_units_and_data_services_keys(self):
        graph = load_graph()
        for plan in (zgctl.plan_all(graph), zgctl.plan_for_paths(graph, ["backend/app/main.py"])):
            doc = zgctl.plan_to_json(graph, plan)
            self.assertIn("restart_units", doc, "--json missing key restart_units")
            self.assertIn("data_services", doc, "--json missing key data_services")
            self.assertIsInstance(doc["restart_units"], list)
            self.assertIsInstance(doc["data_services"], list)

    def test_restart_units_sorted_restart_deploy_with_unit_only(self):
        graph = load_graph()
        doc = zgctl.plan_to_json(graph, zgctl.plan_all(graph))
        self.assertEqual(doc["restart_units"], sorted(doc["restart_units"]))
        for name in ("postgres", "valkey", "web", "trader"):
            self.assertIn(name, doc["restart_units"])
        for name in ("frontend", "rust-web", "rust-stream"):
            self.assertNotIn(name, doc["restart_units"],
                             f"{name} must be excluded from restart_units")

    def test_data_services_is_postgres_valkey(self):
        graph = load_graph()
        doc = zgctl.plan_to_json(graph, zgctl.plan_all(graph))
        self.assertEqual(doc["data_services"], ["postgres", "valkey"])

    def test_down_targets_exclude_data_without_with_data(self):
        # Poll targets after `down` (no --with-data) must not include data
        # services that stay active; with --with-data they are included.
        graph = load_graph()
        doc = zgctl.plan_to_json(graph, zgctl.plan_all(graph))
        down_targets = sorted(set(doc["restart_units"]) - set(doc["data_services"]))
        self.assertNotIn("postgres", down_targets)
        self.assertNotIn("valkey", down_targets)
        for name in ("web", "trader"):
            self.assertIn(name, down_targets)
        self.assertEqual(sorted(doc["restart_units"]),
                         sorted(down_targets + [n for n in doc["data_services"]]))


class TestDryRunSafety(unittest.TestCase):
    def test_up_down_restart_without_yes_change_nothing(self):
        graph = load_graph()
        host = FakeHost()
        # restart dry-run is pure planning: no host calls at all
        plan = zgctl.plan_for_services(graph, ["web"])
        self.assertEqual(host.runs, [])
        # up/down dry-run must not touch the host
        zgctl.up(graph, host, yes=False)
        zgctl.down(graph, host, yes=False)
        mutating = [c for c in host.runs if any(
            k in (" ".join(c)) for k in ("start", "stop", "restart", "kill", "checkout"))]
        self.assertEqual(host.runs, [], f"dry-run touched host: {host.runs}")
        self.assertEqual(mutating, [])
        _ = plan

    def test_down_without_with_data_never_stops_postgres_valkey(self):
        graph = load_graph()
        host = FakeHost(split=True)
        zgctl.down(graph, host, yes=True, with_data=False)
        blob = " ".join(" ".join(c) for c in host.runs)
        self.assertNotIn("postgres", blob)
        self.assertNotIn("redis", blob)
        self.assertNotIn("PG_DATA", blob)

    def test_down_yes_stops_app_units(self):
        # Positive companion: a no-op down would pass the absence test above.
        graph = load_graph()
        host = FakeHost(split=True)
        report = zgctl.down(graph, host, yes=True, with_data=False)
        stops = [c for c in host.runs if "stop" in c]
        self.assertTrue(stops, f"down --yes stopped nothing: {host.runs}")
        blob = " ".join(" ".join(c) for c in stops)
        self.assertIn("zenithgrid-web.service", blob)
        self.assertIn("zenithgrid-trader.service", blob)
        self.assertIn("stopped app units", "\n".join(report))

    def test_up_yes_starts_target_and_gates_layers(self):
        # Positive: up --yes must start the target and readiness-gate each layer.
        graph = load_graph()
        host = FakeHost(split=True)
        report = zgctl.up(graph, host, yes=True)
        starts = [c for c in host.runs if "start" in c]
        self.assertTrue(starts, f"up --yes started nothing: {host.runs}")
        self.assertIn("zenithgrid.target",
                      " ".join(" ".join(c) for c in starts))
        text = "\n".join(report)
        self.assertIn("web: ready", text)
        self.assertIn("trader: ready", text)


class TestRefusalsWarmup(unittest.TestCase):
    def test_rust_restart_reports_skip_note(self):
        graph = load_graph()
        host = FakeHost()
        plan = zgctl.plan_for_services(graph, ["rust-web"])
        report = zgctl.execute(graph, plan, host)
        text = "\n".join(report)
        self.assertIn("ship-rust.sh", text)
        self.assertIn("released separately", text)

    def test_warmup_warning_present_when_trader_in_plan(self):
        graph = load_graph()
        plan = zgctl.plan_for_services(graph, ["trader"])
        warn = zgctl.warmup_warning(graph, plan)
        self.assertIsNotNone(warn)
        self.assertIn("warmup", warn.lower())
        self.assertIn("trader", warn.lower())


class TestStatusProvenance(unittest.TestCase):
    def test_status_has_provenance_labels(self):
        graph = load_graph()
        host = FakeHost()
        lines = zgctl.status(graph, host)
        text = "\n".join(lines)
        self.assertIn("MainPID", text)
        self.assertIn("ActiveEnterTimestamp", text)
        self.assertIn("deployed", text.lower())
        self.assertIn("checkout", text.lower())
        self.assertIn("ADVISORY", text)
        self.assertIn("cloudflared", text.lower())
        self.assertIn("nginx", text.lower())


class MultiTagHost:
    """Models git describe tag selection on a commit carrying several tags.

    Without --match, describe may report the rust tag; with the v-release
    --match (and hyphen --exclude) it reports the v tag.
    """

    def __init__(self, *, past_tag: bool = False) -> None:
        self.past_tag = past_tag

    def run(self, args, *, check: bool = True):
        argv = list(args)
        if argv[:2] != ["git", "describe"]:
            return ""
        hardened = "--match" in argv and "v[0-9]*.[0-9]*.[0-9]*" in argv
        if "--exact-match" in argv:
            if self.past_tag:
                if check:
                    raise zgctl.CommandFailed("describe: no exact tag")
                return None
            return "v5.0.2\n" if hardened else "rust-0.9.87\n"
        return "v5.0.2-1-gabc1234\n" if hardened else "rust-0.9.87-1-gabc1234\n"


class TestCheckoutTagMultiTag(unittest.TestCase):
    def test_multi_tag_commit_reports_v_tag(self):
        self.assertEqual(zgctl._checkout_tag(MultiTagHost()), "v5.0.2")

    def test_past_tag_commit_reports_v_tag_distance(self):
        self.assertEqual(zgctl._checkout_tag(MultiTagHost(past_tag=True)), "v5.0.2-1-gabc1234")


if __name__ == "__main__":
    unittest.main()
