"""Parity: app/routers/game_history_router.py (GET-only subset: the own-history
list and the high-score dict. Other endpoints in that router are not ported)."""

import pytest

import seed

HISTORY = "GET /api/game-history"
SCORES = "GET /api/game-history/scores"


def history(pair, user_id, params=None):
    return pair.call("GET", "/api/game-history", token=seed.token(user_id), params=params)


def scores(pair, user_id):
    return pair.call("GET", "/api/game-history/scores", token=seed.token(user_id))


@pytest.mark.covers(HISTORY)
def test_history_happy_path(pair):
    history(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(HISTORY)
@pytest.mark.parametrize("game_id", [seed.GAME_CHESS, seed.GAME_CHECKERS, "no-such-game"])
def test_history_game_id_filter(pair, game_id):
    history(pair, seed.USER_ID, {"game_id": game_id}).assert_same()


@pytest.mark.covers(HISTORY)
@pytest.mark.parametrize("params", [
    {"limit": 1},
    {"limit": 1, "offset": 1},
    {"offset": 10},
    {"limit": 2, "offset": 0},
])
def test_history_pagination(pair, params):
    history(pair, seed.USER_ID, params).assert_same()


@pytest.mark.covers(HISTORY)
def test_history_empty_for_user_with_no_games(pair):
    # Superuser bypasses the games:multiplayer check and never appears in
    # any seeded game_result_players row.
    history(pair, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(HISTORY)
def test_history_requires_games_multiplayer_permission(pair):
    # user 4 (viewer role: bots:read + games:play only) lacks games:multiplayer.
    history(pair, seed.OTHER_ID).assert_same()


@pytest.mark.covers(HISTORY)
def test_history_requires_auth(pair):
    pair.call("GET", "/api/game-history").assert_same()


@pytest.mark.covers(HISTORY)
@pytest.mark.parametrize("params", [
    {"limit": 0},
    {"limit": 101},
    {"offset": -1},
    {"limit": "abc"},
    {"offset": "x"},
])
def test_history_validation_errors(pair, params):
    history(pair, seed.USER_ID, params).assert_same()


@pytest.mark.covers(SCORES)
def test_scores_happy_path(pair):
    scores(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(SCORES)
def test_scores_isolated_per_user(pair):
    scores(pair, seed.OTHER_ID).assert_same()


@pytest.mark.covers(SCORES)
def test_scores_empty_for_user_with_no_scores(pair):
    scores(pair, seed.EXPIRED_MEMBER_ID).assert_same()


@pytest.mark.covers(SCORES)
def test_scores_requires_auth(pair):
    pair.call("GET", "/api/game-history/scores").assert_same()
