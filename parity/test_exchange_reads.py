"""Parity: signed-client account reads — GET /api/account/balances and
GET /api/account/aggregate-value.

Proves the Rust port of the two simplest live-client reads against Python.
The sandbox holds no exchange credentials and blocks outbound network, so
the live-Coinbase path degrades deterministically on both sides (keyless
503 / zeroed aggregate / 500 where Python itself hits the network); the
success shaping (endpoints, pagination, balance math) is pinned by the
recorded-response unit tests in backend-rs/src/exchange.rs and
backend/tests/coinbase_api/test_exchange_reads.py.
"""

import re
from pathlib import Path

import pytest

import seed

BAL = "GET /api/account/balances"
AGG = "GET /api/account/aggregate-value"

ROOT = Path(__file__).resolve().parent.parent


def call(pair, path, user_id=None, params=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", path, token=token, params=params)


# --- auth ---------------------------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_requires_auth(pair):
    call(pair, "/api/account/balances").assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_requires_auth(pair):
    call(pair, "/api/account/aggregate-value").assert_same()


# --- not found / access -------------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_unknown_account(pair):
    call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 9999}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_unknown_account(pair):
    call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 9999}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_inaccessible_to_stranger(pair):
    # Account 1 belongs to USER (OTHER only shadows it); ADMIN has no access.
    call(pair, "/api/account/balances", seed.ADMIN_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_inaccessible_to_stranger(pair):
    call(pair, "/api/account/aggregate-value", seed.ADMIN_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_expired_member_has_no_access(pair):
    call(pair, "/api/account/balances", seed.EXPIRED_MEMBER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_expired_member_has_no_access(pair):
    call(pair, "/api/account/aggregate-value", seed.EXPIRED_MEMBER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_bad_account_id(pair):
    call(pair, "/api/account/balances", seed.USER_ID, {"account_id": "abc"}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_bad_account_id(pair):
    call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": "abc"}).assert_same()


# --- degraded live paths (deterministic, no network) --------------------

@pytest.mark.covers(BAL)
def test_balances_live_account_without_keys(pair):
    # Live coinbase account, no credentials in sandbox: both sides 503 with
    # the same "no exchange client" detail (no network attempted).
    call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_default_account_without_keys(pair):
    # Default for USER is the owned live CEX account: same 503 as explicit.
    call(pair, "/api/account/balances", seed.USER_ID).assert_same()


@pytest.mark.covers(BAL)
def test_balances_no_owned_account(pair):
    # OTHER owns no CEX account: 404, never a membership-shared one.
    call(pair, "/api/account/balances", seed.OTHER_ID).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_live_account_without_keys(pair):
    # Clientless account: both sides return the zeroed payload (200).
    call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_default_live_without_keys(pair):
    # Default for USER resolves to the owned primary CEX, which has no
    # credentials in sandbox: same 503 "missing API credentials" detail.
    call(pair, "/api/account/aggregate-value", seed.USER_ID).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_default_paper_without_keys(pair):
    # Default for ADMIN is the owned paper account with no client: zeroed
    # payload (200), never the owned live prop accounts.
    call(pair, "/api/account/aggregate-value", seed.ADMIN_ID).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_no_account_configured(pair):
    # OTHER owns nothing: 503, not the zeroed payload.
    call(pair, "/api/account/aggregate-value", seed.OTHER_ID).assert_same()


# NOTE: no paper-wallet scenario. The paper path needs public-market prices:
# the parity safety shim blocks Python's DNS (so Python 500s) while the Rust
# subprocess can reach api.coinbase.com (live prices, 200). Asserting
# equality here would enshrine the shim artifact as contract — the exact
# failure mode behind the 2026-09-29 Balances-box outage. The paper shaping
# (wallet parse, reserved math) is pinned by the recorded-response unit
# tests instead.


# --- cross-account scoping ----------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_scoped_per_account_same_user(pair):
    # Same user, two explicit accounts: each 503 names its own account.
    first = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1})
    first.assert_same()
    third = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 3})
    third.assert_same()
    assert first.py.json != third.py.json


@pytest.mark.covers(BAL)
def test_balances_no_bleed_across_users(pair):
    # OTHER shadows account 1: sees the same account-scoped result as owner.
    owner = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1})
    owner.assert_same()
    shadow = call(pair, "/api/account/balances", seed.OTHER_ID, {"account_id": 1})
    shadow.assert_same()
    assert owner.py.status == shadow.py.status
    assert owner.py.json == shadow.py.json


@pytest.mark.covers(AGG)
def test_aggregate_no_bleed_across_users(pair):
    owner = call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1})
    owner.assert_same()
    shadow = call(pair, "/api/account/aggregate-value", seed.OTHER_ID, {"account_id": 1})
    shadow.assert_same()
    assert owner.py.status == shadow.py.status
    assert owner.py.json == shadow.py.json


# --- cache TTL parity ---------------------------------------------------

# Both backends cache this route's aggregate *values* (not the response) for
# the same window: Python's AGGREGATE_VALUE_CACHE_TTL get-then-set in
# `account_balance_api.calculate_aggregate_btc_value` /
# `calculate_aggregate_usd_value` / `calculate_market_budget`, and Rust's
# `portfolio_cache::get_or_fetch_aggregate`. A shorter Rust TTL makes Rust
# re-price while Python serves its cached value — the activation-time DIFF
# (Rust had 25s, Python 300s).


def _python_int_constant(name: str) -> int:
    source = (ROOT / "backend" / "app" / "constants.py").read_text(encoding="utf-8")
    match = re.search(rf"^{name}\s*=\s*(\d+)", source, flags=re.MULTILINE)
    assert match, f"{name} not found in backend/app/constants.py"
    return int(match.group(1))


def _rust_fn(source: str, signature: str) -> str:
    """Body of the `signature` function, up to the closing brace at column 0."""
    start = source.index(signature)
    return source[start : source.index("\n}\n", start) + 3]


def test_rust_aggregate_cache_ttl_matches_python():
    """The Rust aggregate-value TTL is pinned to Python's constant.

    Source-level, because the parity suite runs the Rust server with
    ZENITH_PORTFOLIO_CACHE_OFF=1 (hermeticity: the suite drives trades then
    reads through one long-lived process), so caching is not observable over
    HTTP here. The behavioural half — two successive aggregate reads inside
    the TTL returning the identical value — is the Rust unit test
    `portfolio_cache::tests::aggregate_value_is_stable_within_ttl`; this test
    closes the loop by reading the Rust constant against the Python one, so
    whichever side moves first, one of the two goes red.
    """
    rust = (ROOT / "backend-rs" / "src" / "portfolio_cache.rs").read_text(encoding="utf-8")
    match = re.search(
        r"pub const AGGREGATE_TTL: Duration = Duration::from_secs\((\d+)\);\s*\n", rust
    )
    assert match, "AGGREGATE_TTL not found in backend-rs/src/portfolio_cache.rs"
    python_ttl = _python_int_constant("AGGREGATE_VALUE_CACHE_TTL")
    assert int(match.group(1)) == python_ttl
    # The aggregate keys are account-scoped on both sides (never a user- or
    # process-wide key), and 25s is Python's *portfolio* response TTL — not
    # this route's.
    assert python_ttl != 25
    # One source of truth: the route's cache-aside helper must TTL through
    # `aggregate_ttl()`, and that function must be the pinned constant itself —
    # never a second seconds-literal (that is how 25s slipped in).
    assert "aggregate_ttl()" in _rust_fn(rust, "pub async fn get_or_fetch_aggregate")
    ttl_fn = _rust_fn(rust, "pub fn aggregate_ttl()")
    assert "AGGREGATE_TTL" in ttl_fn
    assert "from_secs" not in ttl_fn, ttl_fn
    for helper, fmt in (
        ("aggregate_btc_key", 'format!("aggregate_btc_{account_id}")'),
        ("aggregate_usd_key", 'format!("aggregate_usd_{account_id}")'),
        ("aggregate_quote_key", 'format!("aggregate_quote_{}_{}", quote.to_lowercase(), account_id)'),
    ):
        assert f"pub fn {helper}" in rust, f"{helper} missing from the Rust cache module"
        assert fmt in rust, fmt


# --- ordering ------------------------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_out_of_order(pair):
    second_first = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 3})
    second_first.assert_same()
    first_after = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1})
    first_after.assert_same()
    repeat = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 3})
    repeat.assert_same()
    assert repeat.py.json == second_first.py.json


@pytest.mark.covers(AGG)
def test_aggregate_out_of_order(pair):
    keyed = call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1})
    keyed.assert_same()
    default = call(pair, "/api/account/aggregate-value", seed.ADMIN_ID)
    default.assert_same()
    repeat = call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1})
    repeat.assert_same()
    assert repeat.py.json == keyed.py.json
