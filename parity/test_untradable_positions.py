"""Parity: GET /api/untradable-positions (positions on dead products).

The parity sandbox has no outbound network, so the exchange catalog fetch
always fails and both backends fail open to []. That pins the sandbox shape
(auth matrix + empty agreement + identical DB scoping queries). The shaping
(status/disabled/reason strings, dead-product verification, cache TTLs) is
pinned by recorded-catalog unit tests on both sides (Python: this file's
helpers below are contract documentation; Rust:
backend-rs/src/routes/untradable.rs recorded tests), mirroring the
market_data.rs recorded-transport precedent.
"""

import pytest

import seed

UNTRADABLE = "GET /api/untradable-positions"


def get(pair, user_id):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", "/api/untradable-positions", token=token)


@pytest.mark.covers(UNTRADABLE)
@pytest.mark.parametrize("user_id", [
    seed.USER_ID,    # open CEX positions, catalog fails -> []
    seed.ADMIN_ID,   # open position 105, catalog fails -> []
    seed.OTHER_ID,   # shadow on account 1, catalog fails -> []
    None,            # no auth
])
def test_untradable_positions(pair, user_id):
    get(pair, user_id).assert_same()
