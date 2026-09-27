"""Service graph + minimal-restart planner (deployment/zgctl.py,
deployment/services.toml; docs/MODULAR_SERVICES.md stage A)."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("zgctl", ROOT / "deployment" / "zgctl.py")
zgctl = importlib.util.module_from_spec(_spec)
sys.modules["zgctl"] = zgctl  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(zgctl)


@pytest.fixture(scope="module")
def graph():
    return zgctl.load_graph(ROOT / "deployment" / "services.toml")


def restarted(plan):
    return {s for layer in plan.restart for s in layer}


class TestCheckedInGraph:
    def test_is_valid(self, graph):
        assert zgctl.validate(graph) == []

    def test_every_unit_backed_service_has_a_readiness_gate(self, graph):
        for name, service in graph.services.items():
            if service.unit:
                assert service.ready, f"{name} has no readiness gate"

    def test_trader_and_web_depend_on_the_data_services(self, graph):
        for name in ("web", "trader"):
            assert {"postgres", "valkey"} <= set(graph.services[name].after)


class TestPathsToServices:
    def test_router_changes_restart_only_web(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend/app/routers/friends_router.py"])
        assert restarted(plan) == {"web"}
        assert "trader" in plan.untouched

    def test_other_backend_code_restarts_web_and_trader(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend/app/services/order_service.py"])
        assert restarted(plan) == {"web", "trader"}

    def test_frontend_changes_only_activate_a_build(self, graph):
        plan = zgctl.plan_for_paths(graph, ["frontend/src/pages/Admin.tsx"])
        assert restarted(plan) == set()
        assert plan.activate_frontend is True

    def test_docs_and_tests_need_nothing(self, graph):
        plan = zgctl.plan_for_paths(graph, [
            "docs/MODULAR_SERVICES.md", "CHANGELOG.md", "backend/tests/test_x.py",
            "frontend/src/pages/Admin.test.tsx", "parity/test_ledger.py",
        ])
        assert restarted(plan) == set()
        assert plan.activate_frontend is False
        assert plan.unowned == []

    def test_rust_stream_changes_restart_the_rust_services_only(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend-rs/src/stream/pipeline.rs"])
        assert restarted(plan) == {"rust-web", "rust-stream"}
        assert {"web", "trader"} <= set(plan.untouched)

    def test_rust_web_changes_leave_the_stream_running(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend-rs/src/routes/positions.rs"])
        assert restarted(plan) == {"rust-web"}

    def test_unowned_paths_restart_the_default_services_and_are_reported(self, graph):
        plan = zgctl.plan_for_paths(graph, ["Makefile"])
        assert restarted(plan) == set(graph.default)
        assert plan.unowned == ["Makefile"]

    def test_migrations_add_a_migration_step(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend/migrations/200_add_column.py"])
        assert plan.migrate is True
        assert {"web", "trader"} <= restarted(plan)

    def test_ordinary_backend_code_is_owned_not_reported_as_unknown(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend/app/market_stream/warmup.py"])
        assert plan.unowned == []

    def test_router_ownership_matches_the_import_graph_guard(self, graph):
        """The trader's router carve-outs are exactly the guarded router packages."""
        from tests.test_import_graph import ROUTER_LAYERS

        carved = {p.removesuffix("/*") for p in graph.services["trader"].exclude if "routers" in p}
        assert carved == {"backend/" + layer.replace(".", "/") for layer in ROUTER_LAYERS}

    def test_reasons_name_the_paths_behind_each_restart(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend/app/routers/a.py", "backend/app/routers/b.py"])
        assert plan.reasons["web"] == ["backend/app/routers/a.py", "backend/app/routers/b.py"]


class TestDependencyOrder:
    def test_restarting_a_data_service_restarts_its_dependents_after_it(self, graph):
        plan = zgctl.plan_for_paths(graph, ["deployment/fedora/zenithgrid-postgres.service"])
        assert plan.restart[0] == ["postgres"]
        dependents = {s for layer in plan.restart[1:] for s in layer}
        assert {"web", "trader", "rust-web"} <= dependents

    def test_independent_services_share_a_layer(self, graph):
        plan = zgctl.plan_for_paths(graph, ["backend/app/services/x.py"])
        assert plan.restart == [["trader", "web"]]

    def test_all_restarts_everything_in_dependency_order(self, graph):
        plan = zgctl.plan_all(graph)
        order = [s for layer in plan.restart for s in layer]
        assert set(order) == {n for n, s in graph.services.items() if s.unit}
        for name in order:
            for dep in graph.services[name].after:
                if dep in order:
                    assert order.index(dep) < order.index(name), f"{dep} must start before {name}"


class TestValidation:
    def _graph(self, services, default=("a",)):
        return zgctl.Graph(services=services, default=list(default), ignore=[], migrations=[])

    def test_detects_a_cycle(self):
        s = zgctl.Service
        g = self._graph({"a": s("a.service", ["b"], [], "x"), "b": s("b.service", ["a"], [], "x")})
        assert any("cycle" in e for e in zgctl.validate(g))

    def test_detects_unknown_dependencies_and_defaults(self):
        s = zgctl.Service
        g = self._graph({"a": s("a.service", ["ghost"], [], "x")}, default=("nope",))
        errors = zgctl.validate(g)
        assert any("ghost" in e for e in errors)
        assert any("nope" in e for e in errors)

    def test_detects_a_unit_without_a_readiness_gate(self):
        g = self._graph({"a": zgctl.Service("a.service", [], [], "")})
        assert any("readiness" in e for e in zgctl.validate(g))


class TestRendering:
    def test_graph_text_shows_every_service_and_dependency(self, graph):
        text = zgctl.render_graph(graph)
        for name, service in graph.services.items():
            assert name in text
            for dep in service.after:
                assert dep in text

    def test_dot_output_has_an_edge_per_dependency(self, graph):
        dot = zgctl.render_dot(graph)
        edges = sum(len(s.after) for s in graph.services.values())
        assert dot.count("->") == edges

    def test_plan_text_says_whether_warmup_survives(self, graph):
        assert "warmup survives" in zgctl.render_plan(graph, zgctl.plan_for_paths(graph, ["backend/app/routers/x.py"]))
        assert "warmup restarts" in zgctl.render_plan(graph, zgctl.plan_for_paths(graph, ["backend/app/x.py"]))
