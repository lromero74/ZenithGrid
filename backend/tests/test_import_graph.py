"""
Import-graph architecture guard.

Enforces the structural invariants the 2026-07-10 import audit verified:
1. ZERO top-level circular imports anywhere in backend/app.
2. ZERO upward layering imports — lower layers (models/services/trading_engine/
   monitor/exchange_clients/strategies/indicators) never import router packages,
   at ANY granularity (top-level or function-local).
3. The known deferred-import cycles (held together by intentional function-local
   imports) must not GROW. Their membership is pinned below; shrinking passes,
   any new module joining a cycle — or any brand-new cycle — fails this test.

When this test fails after a refactor, either the refactor introduced a real
cycle/violation (fix the code), or a module in a pinned cycle was intentionally
renamed/moved (update the pinned set in the same commit, keeping it minimal).
"""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"
APP_PREFIX = "app"

ROUTER_LAYERS = (
    "app.routers", "app.bot_routers", "app.position_routers",
    "app.auth_routers", "app.accounts_routers", "app.news_routers",
    "app.reports_routers",
)
LOWER_LAYERS = (
    "app.models", "app.services", "app.trading_engine", "app.monitor",
    "app.exchange_clients", "app.strategies", "app.indicators",
)

# Deferred-only cycles (SCCs over the graph INCLUDING function-local imports).
# These work at runtime because every closing edge is a local import; a
# top-level import anywhere in a set would hard-deadlock module init.
# Do not add modules here to make the test pass — shrink these sets over time.
PINNED_DEFERRED_SCCS = (
    # The hot trading loop (monitor ↔ trading_engine ↔ services) — the big one.
    frozenset({
        "app.exchange_clients.paper_trading_client",
        "app.monitor.batch_analyzer",
        "app.monitor.bot_runner",
        "app.monitor.bull_flag_processor",
        "app.monitor.pair_filters",
        "app.monitor.pair_processor",
        "app.monitor.scannable_pairs",
        "app.monitor.multi_bot_monitor",
        "app.services.bot_lifecycle",
        "app.services.monitors.delisted_pair_monitor",
        "app.services.exchange_service",
        "app.services.pending_order_cancel",
        "app.services.rebalance.rebalance_monitor",
        "app.services.seasonality_service",
        "app.trading_engine.ladder_exit",  # prepare_market_exit defers pending_order_cancel, which defers ladder_exit
        "app.trading_engine.sell_executor",
        "app.trading_engine.sell_executor_short",
        "app.trading_engine.signal_processor",
        "app.trading_engine.signal_processor._shared",
        "app.trading_engine.signal_processor.buy_decision",
        "app.trading_engine.signal_processor.buy_gate_helpers",
        "app.trading_engine.signal_processor.sell_decision",
        "app.trading_engine.trading_engine_v2",
    }),
    # database ↔ models ↔ seeds bootstrap (runs once at startup; conventional).
    frozenset({
        "app.database",
        "app.models",
        "app.models.auth",
        "app.models.content",
        "app.models.donations",
        "app.models.reporting",
        "app.models.sharing",
        "app.models.social",
        "app.models.soft_block",
        "app.models.system",
        "app.models.trading",
        "app.models.trading_activity",
        "app.seeds",
        "app.seeds.coin_categories",
        "app.seeds.content_sources",
    }),
    # App-assembly ring: main/scheduler/cleanup_jobs + news router pair.
    # startup_tasks is main's extracted background-loop code (size-control
    # pass 2) — same ring, not new tangle.
    frozenset({
        "app.cleanup_jobs",
        "app.main",
        "app.news_routers.news_router",
        "app.news_routers.news_tts_router",
        "app.monitor.scheduler",
        "app.startup_tasks",
    }),
    # AI-provider factory/registry pattern.
    frozenset({
        "app.indicators.ai_providers.anthropic_provider",
        "app.indicators.ai_providers.base",
        "app.indicators.ai_providers.gemini_provider",
        "app.indicators.ai_providers.openai_provider",
    }),
)


def _module_name(path: Path) -> str:
    rel = path.relative_to(APP_DIR.parent)
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_relative(module: str, node: ast.ImportFrom, is_package: bool) -> str | None:
    if node.level == 0:
        return node.module
    base = module.split(".")
    # For a package's __init__, level 1 refers to the package itself
    drop = node.level - (1 if is_package else 0)
    if drop > 0:
        base = base[:-drop] if drop <= len(base) else []
    target = ".".join(base + ([node.module] if node.module else []))
    return target or None


def build_graph():
    """Return (modules, top_edges, all_edges) for backend/app."""
    modules = {}
    for path in APP_DIR.rglob("*.py"):
        name = _module_name(path)
        modules[name] = path

    top_edges: dict[str, set[str]] = {m: set() for m in modules}
    all_edges: dict[str, set[str]] = {m: set() for m in modules}

    for name, path in modules.items():
        tree = ast.parse(path.read_text())
        is_package = path.name == "__init__.py"
        top_level_nodes = set(id(n) for n in tree.body)
        # imports inside top-level `if`/`try` blocks are still import-time
        for n in tree.body:
            if isinstance(n, (ast.If, ast.Try)):
                for sub in ast.walk(n):
                    top_level_nodes.add(id(sub))

        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                t = _resolve_relative(name, node, is_package)
                if t:
                    targets = [t] + [f"{t}.{a.name}" for a in node.names]
            for t in targets:
                if not t or not t.startswith(APP_PREFIX):
                    continue
                # resolve to the deepest known module prefix
                parts = t.split(".")
                for i in range(len(parts), 0, -1):
                    cand = ".".join(parts[:i])
                    if cand in modules and cand != name:
                        # Exempt a submodule's back-reference to its own
                        # ancestor package (`from app.strategies import X`
                        # inside app.strategies.grid_trading): the registry
                        # pattern, order-safe by construction — counting it
                        # would flag every package __init__ as a cycle.
                        if name.startswith(cand + "."):
                            break
                        all_edges[name].add(cand)
                        if id(node) in top_level_nodes:
                            top_edges[name].add(cand)
                        break
    return modules, top_edges, all_edges


def strongly_connected_components(edges: dict[str, set[str]]):
    """Iterative Tarjan; yields SCCs with more than one member."""
    index_of, lowlink, on_stack = {}, {}, set()
    stack, result, counter = [], [], [0]

    for root in edges:
        if root in index_of:
            continue
        work = [(root, iter(sorted(edges.get(root, ()))))]
        index_of[root] = lowlink[root] = counter[0]
        counter[0] += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index_of:
                    index_of[nxt] = lowlink[nxt] = counter[0]
                    counter[0] += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(edges.get(nxt, ())))))
                    advanced = True
                    break
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index_of[node]:
                scc = set()
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    scc.add(w)
                    if w == node:
                        break
                if len(scc) > 1:
                    result.append(scc)
    return result


class TestImportGraph:
    def test_no_top_level_cycles(self):
        """A top-level import cycle deadlocks module init — never allowed."""
        _, top_edges, _ = build_graph()
        sccs = strongly_connected_components(top_edges)
        assert not sccs, f"Top-level import cycle(s) introduced: {sorted(map(sorted, sccs))}"

    def test_no_upward_layer_imports(self):
        """models/services/trading_engine/monitor/etc. must never import routers
        — not even via function-local imports."""
        modules, _, all_edges = build_graph()
        violations = []
        for mod, deps in all_edges.items():
            if not any(mod == layer or mod.startswith(layer + ".") for layer in LOWER_LAYERS):
                continue
            for dep in deps:
                if any(dep == r or dep.startswith(r + ".") for r in ROUTER_LAYERS):
                    violations.append(f"{mod} -> {dep}")
        assert not violations, "Upward layering imports:\n" + "\n".join(sorted(violations))

    def test_only_app_assembly_imports_router_packages(self):
        """Router code runs only in the web process's request handlers, which is
        what lets a router-only release skip restarting the trader
        (deployment/services.toml). Anything else importing a router package
        (e.g. a scheduled job, which runs in the trader) breaks that contract."""
        _, _, all_edges = build_graph()
        assembly = {"app.main", "app.registry"}

        def is_router(mod):
            return any(mod == r or mod.startswith(r + ".") for r in ROUTER_LAYERS)

        violations = sorted(
            f"{mod} -> {dep}"
            for mod, deps in all_edges.items()
            if not is_router(mod) and mod not in assembly
            for dep in deps if is_router(dep)
        )
        assert not violations, "Non-router modules importing router packages:\n" + "\n".join(violations)

    def test_deferred_cycles_do_not_grow(self):
        """Every cycle in the full graph (incl. local imports) must stay within
        a pinned known set — new members or brand-new cycles fail."""
        _, _, all_edges = build_graph()
        sccs = strongly_connected_components(all_edges)
        pinned = [frozenset(p) for p in PINNED_DEFERRED_SCCS]
        offenders = []
        for scc in sccs:
            if not any(scc <= p for p in pinned):
                new_members = scc - frozenset().union(*pinned) if pinned else scc
                offenders.append(
                    f"cycle {sorted(scc)} not covered by pins "
                    f"(new/moved members: {sorted(new_members)})"
                )
        assert not offenders, (
            "Deferred-import cycle grew or a new cycle appeared:\n"
            + "\n".join(offenders)
            + "\nIf modules were intentionally renamed/moved, update "
            "PINNED_DEFERRED_SCCS in the same commit."
        )
