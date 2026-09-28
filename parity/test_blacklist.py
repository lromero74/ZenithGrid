"""Parity: app/routers/blacklist_router.py except POST /ai-review.

POST /ai-review is NOT ported (it calls external AI providers over the
network) and stays python-only. The parity env configures no AI provider
keys, so the provider list is always empty here.
"""

import pytest

import seed

AI_GET = "GET /api/blacklist/ai-provider"
AI_PUT = "PUT /api/blacklist/ai-provider"
BL_LIST = "GET /api/blacklist/"
BL_ADD = "POST /api/blacklist/"
BL_SINGLE = "POST /api/blacklist/single"
CAT_GET = "GET /api/blacklist/categories"
CAT_PUT = "PUT /api/blacklist/categories"
CHECK = "GET /api/blacklist/check/{symbol}"
OV_LIST = "GET /api/blacklist/overrides/"
OV_PUT = "PUT /api/blacklist/overrides/{symbol}"
OV_DEL = "DELETE /api/blacklist/overrides/{symbol}"
BL_PUT = "PUT /api/blacklist/{symbol}"
BL_DEL = "DELETE /api/blacklist/{symbol}"

TABLES = ("trading.blacklisted_coins",)
IGNORE_TS = ("trading.blacklisted_coins.created_at",)


def auth(user_id):
    return {"token": seed.token(user_id)}


@pytest.mark.covers(AI_GET)
def test_ai_provider_defaults(pair):
    # No provider keys configured in parity: empty list, default provider.
    pair.call("GET", "/api/blacklist/ai-provider", **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(AI_GET)
def test_ai_provider_requires_auth(pair):
    pair.call("GET", "/api/blacklist/ai-provider").assert_same()


@pytest.mark.covers(AI_PUT)
def test_ai_provider_update_unconfigured_is_400(pair):
    pair.call("PUT", "/api/blacklist/ai-provider", json_body={"provider": "claude"},
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(AI_PUT)
def test_ai_provider_update_forbidden_for_non_superuser(pair):
    pair.call("PUT", "/api/blacklist/ai-provider", json_body={"provider": "claude"},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(AI_PUT)
@pytest.mark.parametrize("body", [{}, {"provider": 5}])
def test_ai_provider_update_validation(pair, body):
    pair.call("PUT", "/api/blacklist/ai-provider", json_body=body,
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(AI_PUT)
def test_ai_provider_update_requires_auth(pair):
    pair.call("PUT", "/api/blacklist/ai-provider",
              json_body={"provider": "claude"}).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_user_with_overrides(pair):
    pair.call("GET", "/api/blacklist/", **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_admin_no_overrides(pair):
    pair.call("GET", "/api/blacklist/", **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_other_user(pair):
    pair.call("GET", "/api/blacklist/", **auth(seed.OTHER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_shared_account_shows_owner_overrides(pair):
    # User 4 shadows user 2's account 1: sees user 2's overrides.
    pair.call("GET", "/api/blacklist/", params={"account_id": seed.USER_ACCOUNT},
              **auth(seed.OTHER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_own_account(pair):
    pair.call("GET", "/api/blacklist/", params={"account_id": seed.USER_ACCOUNT},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_unshared_account_is_404(pair):
    pair.call("GET", "/api/blacklist/", params={"account_id": seed.ADMIN_ACCOUNT},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_missing_account_is_404(pair):
    pair.call("GET", "/api/blacklist/", params={"account_id": 999},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_invalid_account_is_422(pair):
    pair.call("GET", "/api/blacklist/", params={"account_id": "x"},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/blacklist/").assert_same()


@pytest.mark.covers(CHECK)
@pytest.mark.parametrize("symbol,expected", [
    ("ETH", True),    # global APPROVED (binance-stamped row does not win the coinbase view)
    ("eth", True),    # normalized to uppercase
    ("DOGE", True),   # unprefixed reason -> BLACKLISTED
    ("LINK", True),   # global APPROVED
    ("XRP", False),   # absent
])
def test_check(pair, symbol, expected):
    r = pair.call("GET", f"/api/blacklist/check/{symbol}", **auth(seed.USER_ID)).assert_same()
    assert (r.py.json["is_categorized"] is expected) and (r.rs.json["is_categorized"] is expected)


@pytest.mark.covers(CHECK)
def test_check_requires_auth(pair):
    pair.call("GET", "/api/blacklist/check/ETH").assert_same()


@pytest.mark.covers(OV_LIST)
def test_overrides_user(pair):
    pair.call("GET", "/api/blacklist/overrides/", **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_LIST)
def test_overrides_empty(pair):
    pair.call("GET", "/api/blacklist/overrides/", **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(OV_LIST)
def test_overrides_requires_auth(pair):
    pair.call("GET", "/api/blacklist/overrides/").assert_same()


@pytest.mark.covers(OV_PUT)
def test_override_create(pair):
    pair.call("PUT", "/api/blacklist/overrides/NEO", json_body={"category": "approved"},
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_PUT)
def test_override_update_existing(pair):
    pair.call("PUT", "/api/blacklist/overrides/link",
              json_body={"category": "questionable", "reason": "second thoughts"},
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_PUT)
def test_override_invalid_category(pair):
    pair.call("PUT", "/api/blacklist/overrides/NEO", json_body={"category": "nope"},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_PUT)
def test_override_missing_category(pair):
    pair.call("PUT", "/api/blacklist/overrides/NEO", json_body={},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_PUT)
def test_override_blank_symbol(pair):
    pair.call("PUT", "/api/blacklist/overrides/%20", json_body={"category": "approved"},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_PUT)
def test_override_requires_auth(pair):
    pair.call("PUT", "/api/blacklist/overrides/NEO",
              json_body={"category": "approved"}).assert_same()


@pytest.mark.covers(OV_DEL)
def test_override_delete(pair):
    pair.call("DELETE", "/api/blacklist/overrides/SOL",
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_DEL)
def test_override_delete_missing(pair):
    pair.call("DELETE", "/api/blacklist/overrides/NOPE", **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(OV_DEL)
def test_override_delete_requires_auth(pair):
    pair.call("DELETE", "/api/blacklist/overrides/SOL").assert_same()


@pytest.mark.covers(CAT_GET)
def test_categories_default(pair):
    pair.call("GET", "/api/blacklist/categories", **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(CAT_GET)
def test_categories_requires_auth(pair):
    pair.call("GET", "/api/blacklist/categories").assert_same()


@pytest.mark.covers(CAT_PUT)
def test_categories_update_admin(pair):
    pair.call("PUT", "/api/blacklist/categories",
              json_body={"allowed_categories": ["approved", "MEME"]},
              tables=("system.settings",),
              ignore_columns=("system.settings.updated_at",),
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(CAT_PUT)
def test_categories_update_forbidden_for_non_superuser(pair):
    pair.call("PUT", "/api/blacklist/categories",
              json_body={"allowed_categories": ["APPROVED"]},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(CAT_PUT)
def test_categories_update_invalid(pair):
    pair.call("PUT", "/api/blacklist/categories",
              json_body={"allowed_categories": ["APPROVED", "nope"]},
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(CAT_PUT)
def test_categories_update_missing(pair):
    pair.call("PUT", "/api/blacklist/categories", json_body={},
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(CAT_PUT)
def test_categories_update_requires_auth(pair):
    pair.call("PUT", "/api/blacklist/categories",
              json_body={"allowed_categories": ["APPROVED"]}).assert_same()


@pytest.mark.covers(BL_ADD)
def test_bulk_add_admin(pair):
    # XRP+ADA added; DOGE/ETH already categorized (skipped); blank skipped.
    pair.call("POST", "/api/blacklist/",
              json_body={"symbols": ["XRP", "ada", "DOGE", " ", "eth"], "reason": "[MEME] new"},
              tables=TABLES, ignore_columns=IGNORE_TS,
              ignore=["*.created_at"], **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_ADD)
def test_bulk_add_forbidden(pair):
    pair.call("POST", "/api/blacklist/", json_body={"symbols": ["XRP"]},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_ADD)
@pytest.mark.parametrize("body", [{}, {"symbols": "BTC"}, {"symbols": [1]}])
def test_bulk_add_validation(pair, body):
    pair.call("POST", "/api/blacklist/", json_body=body, **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_ADD)
def test_bulk_add_requires_auth(pair):
    pair.call("POST", "/api/blacklist/", json_body={"symbols": ["XRP"]}).assert_same()


@pytest.mark.covers(BL_SINGLE)
def test_single_add_admin(pair):
    pair.call("POST", "/api/blacklist/single", json_body={"symbol": "btc", "reason": "orange"},
              tables=TABLES, ignore_columns=IGNORE_TS,
              ignore=["created_at"], **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_SINGLE)
def test_single_add_duplicate_is_409(pair):
    pair.call("POST", "/api/blacklist/single", json_body={"symbol": "ETH"},
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_SINGLE)
def test_single_add_blank_is_400(pair):
    pair.call("POST", "/api/blacklist/single", json_body={"symbol": "  "},
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_SINGLE)
def test_single_add_forbidden(pair):
    pair.call("POST", "/api/blacklist/single", json_body={"symbol": "BTC"},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_SINGLE)
def test_single_add_requires_auth(pair):
    pair.call("POST", "/api/blacklist/single", json_body={"symbol": "BTC"}).assert_same()


@pytest.mark.covers(BL_PUT)
def test_update_reason_prefix_preserved(pair):
    # Free-text edit keeps the row's [APPROVED] prefix.
    pair.call("PUT", "/api/blacklist/ETH", json_body={"reason": "still fine"},
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_PUT)
def test_update_reason_with_prefix(pair):
    pair.call("PUT", "/api/blacklist/DOGE", json_body={"reason": "[MEME] actually a meme"},
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_PUT)
def test_update_reason_null(pair):
    pair.call("PUT", "/api/blacklist/DOGE", json_body={"reason": None},
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_PUT)
def test_update_missing_is_404(pair):
    pair.call("PUT", "/api/blacklist/NOPE", json_body={"reason": "x"},
              **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_PUT)
def test_update_forbidden(pair):
    pair.call("PUT", "/api/blacklist/ETH", json_body={"reason": "x"},
              **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_DEL)
def test_delete_admin(pair):
    pair.call("DELETE", "/api/blacklist/DOGE",
              tables=TABLES, ignore_columns=IGNORE_TS, **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_DEL)
def test_delete_missing_is_404(pair):
    pair.call("DELETE", "/api/blacklist/NOPE", **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BL_DEL)
def test_delete_forbidden(pair):
    pair.call("DELETE", "/api/blacklist/ETH", **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BL_DEL)
def test_delete_requires_auth(pair):
    pair.call("DELETE", "/api/blacklist/ETH").assert_same()
