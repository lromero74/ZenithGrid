"""Tests for backend/app/main.py's single_user_mode router gating.

The compiled binary distribution is a single-person local trading tool,
not a multi-tenant service -- MULTI_USER_ONLY_ROUTERS lists routers that
only make sense with more than one real user on the instance (friends,
chat, games, account sharing), and register_multi_user_only_routers()
skips mounting them when single_user_mode is true. See
docs/PRPs/executable-licensing.md's "Product Scope Decision" section.

Uses a throwaway FastAPI() instance rather than the real app.main.app
singleton, so this doesn't need to reload the main module (which every
other test file also imports) to test both branches safely.
"""

import re
from pathlib import Path

from fastapi import FastAPI

from app.main import MULTI_USER_ONLY_ROUTERS, register_multi_user_only_routers

MAIN_PY = Path(__file__).resolve().parents[1] / "app" / "main.py"

# Every module-level `app.include_router(X)` call as of when
# MULTI_USER_ONLY_ROUTERS was introduced. If this list needs to change,
# it's because a router was added or removed directly in main.py --
# update this snapshot AND consciously decide whether the new router
# belongs in MULTI_USER_ONLY_ROUTERS instead of a plain module-level
# app.include_router() call. This is what makes the categorization
# automatic for a build script instead of something that silently drifts.
EXPECTED_MODULE_LEVEL_INCLUDES = {
    "auth_router.router", "bots_router", "order_history_router", "templates_router",
    "positions_router.router", "account_router.router", "accounts_query_router.router",
    "accounts_mutation_router.router", "blacklist_liquidation_router.router",
    "market_data_router.router", "settings_router.router",
    "system_router.router", "strategies_router.router", "blacklist_router.router",
    "news_router.router", "sources_router.router", "ai_credentials_router.router",
    "ai_cost_router.router", "coin_icons_router.router", "paper_trading_router.router",
    "account_value_router.router", "trading_router.router", "seasonality_router.router",
    "perps_router.router", "admin_router.router", "prop_guard_router.router",
    "reports_generation_router.router", "goals_router.router", "schedules_router.router",
    "history_router.router", "transfers_router.router",
    "display_name_router.router", "donations_router.router", "webhook_router.router",
    "telegram_router.router", "backtesting_router.router", "automation_router.router",
    "alert_rules_router.router",
    # Needed in single-user mode to warn that held Coinbase products cannot be sold.
    "untradable_positions_router.router",
}


def test_module_level_include_router_calls_match_snapshot():
    source = MAIN_PY.read_text()
    found = set(re.findall(r"^app\.include_router\(([^)]+?)\)", source, re.MULTILINE))
    assert found == EXPECTED_MODULE_LEVEL_INCLUDES, (
        "main.py's module-level app.include_router() calls changed. If you added a router, "
        "decide whether it's multi-user-only (add it to MULTI_USER_ONLY_ROUTERS in main.py "
        "instead) or core (update EXPECTED_MODULE_LEVEL_INCLUDES above to match)."
    )


class TestRegisterMultiUserOnlyRouters:
    def test_skips_all_routers_when_single_user_mode(self):
        test_app = FastAPI()
        baseline_route_count = len(test_app.routes)

        register_multi_user_only_routers(test_app, single_user_mode=True)

        assert len(test_app.routes) == baseline_route_count

    def test_mounts_all_routers_when_not_single_user_mode(self):
        test_app = FastAPI()

        register_multi_user_only_routers(test_app, single_user_mode=False)

        assert len(test_app.routes) > 0

    def test_manifest_is_not_empty(self):
        """A regression guard against accidentally emptying the list --
        the whole point is that it names something."""
        assert len(MULTI_USER_ONLY_ROUTERS) >= 5

    def test_manifest_entries_are_router_and_name_pairs(self):
        for router, name in MULTI_USER_ONLY_ROUTERS:
            assert hasattr(router, "routes")
            assert isinstance(name, str) and name
