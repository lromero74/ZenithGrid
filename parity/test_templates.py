"""Parity: app/routers/templates.py — bot-template CRUD plus seed-defaults."""

import pytest

import seed

CREATE = "POST /api/templates"
LIST = "GET /api/templates"
DETAIL = "GET /api/templates/{template_id}"
UPDATE = "PUT /api/templates/{template_id}"
DELETE = "DELETE /api/templates/{template_id}"
SEED = "POST /api/templates/seed-defaults"

TABLES = ("trading.bot_templates", "trading.bot_template_products")
IGNORE_TS = ("created_at", "updated_at")
TS_IGNORE = ("created_at", "updated_at")

OWN, DEFAULT, OTHER_TEMPLATE, DEFAULT2 = 2, 1, 3, 4


def post(pair, user_id, path, body, **kw):
    return pair.call("POST", path, token=seed.token(user_id), json_body=body, **kw)


def get(pair, user_id, path, **kw):
    tok = seed.token(user_id) if user_id else None
    return pair.call("GET", path, token=tok, **kw)


def put(pair, user_id, tid, body, **kw):
    return pair.call(
        "PUT", f"/api/templates/{tid}", token=seed.token(user_id), json_body=body, **kw
    )


def delete(pair, user_id, tid, **kw):
    return pair.call("DELETE", f"/api/templates/{tid}", token=seed.token(user_id), **kw)


# -- create ---------------------------------------------------------------

@pytest.mark.covers(CREATE)
def test_create_happy_path(pair):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Tourney Scalper", "description": "quick flips",
          "strategy_type": "indicator_based", "strategy_config": {"take_profit_percentage": 2.0},
          "product_ids": ["BTC-USD", "ETH-USD"], "split_budget_across_pairs": True},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CREATE)
def test_create_minimal_defaults(pair):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Bare Bones", "strategy_type": "indicator_based", "strategy_config": {}},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CREATE)
def test_create_grid_valid_config(pair):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Grid Harvest", "strategy_type": "grid_trading",
          "strategy_config": {"range_mode": "manual", "upper_limit": 200,
                              "lower_limit": 100, "num_grid_levels": 20,
                              "total_investment_quote": 1000}},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CREATE)
def test_create_grid_empty_config_skips_validation(pair):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Grid Blank", "strategy_type": "grid_trading", "strategy_config": {}},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CREATE)
def test_create_unknown_strategy(pair):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Mystery", "strategy_type": "conditional_dca", "strategy_config": {}}).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("config", [
    {"range_mode": "manual"},
    {"range_mode": "manual", "upper_limit": 100, "lower_limit": 200,
     "num_grid_levels": 20, "total_investment_quote": 1000},
    {"range_mode": "auto", "num_grid_levels": 2, "total_investment_quote": 1000},
    {"range_mode": "auto", "num_grid_levels": 20},
])
def test_create_grid_invalid_config(pair, config):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Grid Bad", "strategy_type": "grid_trading",
          "strategy_config": config}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_duplicate_visible_name(pair):
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "My Template", "strategy_type": "indicator_based",
          "strategy_config": {}}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_hidden_name_collision_is_generic_400(pair):
    # 'Other Template' belongs to another user: out of the caller's visible
    # scope, so the insert hits the DB unique(name) guard instead.
    post(pair, seed.USER_ID, "/api/templates",
         {"name": "Other Template", "strategy_type": "indicator_based",
          "strategy_config": {}},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {},
    {"name": 5, "strategy_type": "indicator_based", "strategy_config": {}},
    {"name": "x", "strategy_type": "indicator_based", "strategy_config": {},
     "product_ids": [1]},
    {"name": "x", "strategy_type": "indicator_based", "strategy_config": {},
     "product_ids": "BTC-USD"},
    {"name": "x", "strategy_type": "indicator_based", "strategy_config": "nope"},
    {"name": "x", "strategy_type": "indicator_based", "strategy_config": {},
     "split_budget_across_pairs": 2},
    {"name": "x", "strategy_type": "indicator_based", "strategy_config": {},
     "description": 5},
])
def test_create_validation(pair, body):
    post(pair, seed.USER_ID, "/api/templates", body).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    pair.call("POST", "/api/templates",
              json_body={"name": "x", "strategy_type": "indicator_based",
                         "strategy_config": {}}).assert_same()


# -- list -----------------------------------------------------------------

@pytest.mark.covers(LIST)
def test_list_user_defaults_then_own(pair):
    get(pair, seed.USER_ID, "/api/templates").assert_same()


@pytest.mark.covers(LIST)
def test_list_admin_defaults_only(pair):
    get(pair, seed.ADMIN_ID, "/api/templates").assert_same()


@pytest.mark.covers(LIST)
def test_list_other(pair):
    get(pair, seed.OTHER_ID, "/api/templates").assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/templates").assert_same()


# -- detail ---------------------------------------------------------------

@pytest.mark.covers(DETAIL)
def test_get_default(pair):
    get(pair, seed.USER_ID, f"/api/templates/{DEFAULT}").assert_same()


@pytest.mark.covers(DETAIL)
def test_get_own(pair):
    get(pair, seed.USER_ID, f"/api/templates/{OWN}").assert_same()


@pytest.mark.covers(DETAIL)
def test_get_other_users_template_is_404(pair):
    get(pair, seed.USER_ID, f"/api/templates/{OTHER_TEMPLATE}").assert_same()


@pytest.mark.covers(DETAIL)
def test_get_other_users_template_as_superuser(pair):
    get(pair, seed.ADMIN_ID, f"/api/templates/{OTHER_TEMPLATE}").assert_same()


@pytest.mark.covers(DETAIL)
def test_get_missing_is_404(pair):
    get(pair, seed.USER_ID, "/api/templates/999").assert_same()


@pytest.mark.covers(DETAIL)
def test_get_bad_path(pair):
    get(pair, seed.USER_ID, "/api/templates/abc").assert_same()


@pytest.mark.covers(DETAIL)
def test_get_requires_auth(pair):
    pair.call("GET", f"/api/templates/{DEFAULT}").assert_same()


# -- update ---------------------------------------------------------------

@pytest.mark.covers(UPDATE)
def test_update_fields(pair):
    put(pair, seed.USER_ID, OWN,
        {"description": "tuned", "split_budget_across_pairs": True},
        tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_product_ids_resyncs_junction(pair):
    put(pair, seed.USER_ID, OWN, {"product_ids": ["ETH-USD", "SOL-USD"]},
        tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_empty_body_is_noop(pair):
    put(pair, seed.USER_ID, OWN, {},
        tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_rename_clash_with_default(pair):
    put(pair, seed.USER_ID, OWN, {"name": "Seeded Default"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_grid_invalid_config_as_superuser(pair):
    put(pair, seed.ADMIN_ID, OTHER_TEMPLATE,
        {"strategy_config": {"range_mode": "manual"}}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_grid_valid_config_as_superuser(pair):
    put(pair, seed.ADMIN_ID, OTHER_TEMPLATE,
        {"strategy_config": {"range_mode": "auto", "num_grid_levels": 20,
                             "total_investment_quote": 500}},
        tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_default_as_user_is_404(pair):
    # Write scope is own-templates only; defaults match no row.
    put(pair, seed.USER_ID, DEFAULT, {"description": "hijack"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_other_users_template_is_404(pair):
    put(pair, seed.USER_ID, OTHER_TEMPLATE, {"description": "hijack"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_default_as_superuser(pair):
    put(pair, seed.ADMIN_ID, DEFAULT, {"description": "curated"},
        tables=TABLES, ignore_columns=IGNORE_TS, ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_missing_is_404(pair):
    put(pair, seed.USER_ID, 999, {"description": "ghost"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_bad_path(pair):
    put(pair, seed.USER_ID, "abc", {"description": "ghost"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_requires_auth(pair):
    pair.call("PUT", f"/api/templates/{OWN}",
              json_body={"description": "ghost"}).assert_same()


# -- delete ---------------------------------------------------------------

@pytest.mark.covers(DELETE)
def test_delete_own(pair):
    delete(pair, seed.USER_ID, OWN, tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_default_as_user_is_404(pair):
    delete(pair, seed.USER_ID, DEFAULT).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_other_users_template_is_404(pair):
    delete(pair, seed.USER_ID, OTHER_TEMPLATE).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_default_as_superuser(pair):
    delete(pair, seed.ADMIN_ID, DEFAULT, tables=TABLES,
           ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_missing_is_404(pair):
    delete(pair, seed.USER_ID, 999).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_bad_path(pair):
    delete(pair, seed.USER_ID, "abc").assert_same()


@pytest.mark.covers(DELETE)
def test_delete_requires_auth(pair):
    pair.call("DELETE", f"/api/templates/{OWN}").assert_same()


# -- seed-defaults ----------------------------------------------------------

@pytest.mark.covers(SEED)
def test_seed_defaults_as_superuser(pair):
    post(pair, seed.ADMIN_ID, "/api/templates/seed-defaults", {},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(SEED)
def test_seed_defaults_requires_write_permission(pair):
    post(pair, seed.USER_ID, "/api/templates/seed-defaults", {}).assert_same()


@pytest.mark.covers(SEED)
def test_seed_defaults_requires_auth(pair):
    pair.call("POST", "/api/templates/seed-defaults", json_body={}).assert_same()
