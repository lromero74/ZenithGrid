"""Parity: app/routers/game_history_router.py (full port: own-history list,
high-score dict, per-game score update, other-user history with visibility
gates, visibility update, game-result detail)."""

import pytest

import seed

HISTORY = "GET /api/game-history"
SCORES = "GET /api/game-history/scores"
PUT_SCORE = "PUT /api/game-history/scores/{game_id}"
USER_HIST = "GET /api/game-history/user/{user_id}"
VISIBILITY = "PUT /api/game-history/visibility"
DETAIL = "GET /api/game-history/{game_result_id}"

SCORES_TABLES = ("social.game_high_scores",)
SCORES_TS = ("updated_at",)
VIS_TABLES = ("social.game_history_visibility",)


def history(pair, user_id, params=None):
    return pair.call("GET", "/api/game-history", token=seed.token(user_id), params=params)


def scores(pair, user_id):
    return pair.call("GET", "/api/game-history/scores", token=seed.token(user_id))


def put_score(pair, user_id, game_id, body="MISSING", raw=None):
    import json as _json
    kw = {"token": seed.token(user_id)} if user_id is not None else {}
    if raw is not None:
        if raw == "":
            return pair.call("PUT", f"/api/game-history/scores/{game_id}", **kw)
        return pair.call("PUT", f"/api/game-history/scores/{game_id}", json_body=_json.loads(raw), **kw)
    if body == "MISSING":
        return pair.call("PUT", f"/api/game-history/scores/{game_id}", **kw)
    return pair.call("PUT", f"/api/game-history/scores/{game_id}", json_body=body, **kw)


def user_history(pair, user_id, target, params=None):
    kw = {"token": seed.token(user_id)} if user_id is not None else {}
    return pair.call("GET", f"/api/game-history/user/{target}", params=params, **kw)


def put_visibility(pair, user_id, body="MISSING"):
    kw = {"token": seed.token(user_id)} if user_id is not None else {}
    if body == "MISSING":
        return pair.call("PUT", "/api/game-history/visibility", **kw)
    return pair.call("PUT", "/api/game-history/visibility", json_body=body, **kw)


def detail(pair, user_id, result_id):
    kw = {"token": seed.token(user_id)} if user_id is not None else {}
    return pair.call("GET", f"/api/game-history/{result_id}", **kw)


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


# ---------------------------------------------------------------------------
# PUT /api/game-history/scores/{game_id}
# ---------------------------------------------------------------------------


@pytest.mark.covers(PUT_SCORE)
def test_put_score_better_updates_db(pair):
    pair.call("PUT", "/api/game-history/scores/chess", token=seed.token(seed.USER_ID),
              json_body={"score": 200}, tables=SCORES_TABLES, ignore_columns=SCORES_TS).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_not_better_keeps_existing(pair):
    put_score(pair, seed.USER_ID, "chess", {"score": 50}).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_new_game_creates_row(pair):
    pair.call("PUT", "/api/game-history/scores/go", token=seed.token(seed.USER_ID),
              json_body={"score": 10}, tables=SCORES_TABLES, ignore_columns=SCORES_TS).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_fastest_time_lower_wins(pair):
    pair.call("PUT", "/api/game-history/scores/chess", token=seed.token(seed.USER_ID),
              json_body={"score": 5, "score_type": "fastest_time"},
              tables=SCORES_TABLES, ignore_columns=SCORES_TS).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_fastest_time_worse_keeps_existing(pair):
    # Seed first: fastest_time row at 5 via the create path is unreachable in
    # one stateless call, so a high score under a fresh type always creates.
    put_score(pair, seed.USER_ID, "chess", {"score": 9, "score_type": "fastest_time"}).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_second_user_row_isolated(pair):
    # user 4's chess row (999) must never touch user 2's row: not-better
    # keeps 999 on both sides with identical table contents.
    pair.call("PUT", "/api/game-history/scores/chess", token=seed.token(seed.OTHER_ID),
              json_body={"score": 1}, tables=SCORES_TABLES, ignore_columns=SCORES_TS).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_second_user_new_game(pair):
    pair.call("PUT", "/api/game-history/scores/go", token=seed.token(seed.OTHER_ID),
              json_body={"score": 7}, tables=SCORES_TABLES, ignore_columns=SCORES_TS).assert_same()


@pytest.mark.covers(PUT_SCORE)
@pytest.mark.parametrize("body", [{}, {"score": "5"}, {"score": None}, {"other": 1}])
def test_put_score_missing_or_wrong_type_400(pair, body):
    put_score(pair, seed.USER_ID, "chess", body).assert_same()


@pytest.mark.covers(PUT_SCORE)
@pytest.mark.parametrize("raw", ["", "null", "[]", '"x"', "5"])
def test_put_score_non_object_body_422(pair, raw):
    put_score(pair, seed.USER_ID, "chess", raw=raw).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_missing_body_422(pair):
    put_score(pair, seed.USER_ID, "chess").assert_same()


@pytest.mark.covers(PUT_SCORE)
@pytest.mark.parametrize("body", [{"score": True}, {"score": 5.7}, {"score": 101}])
def test_put_score_bool_and_float_accepted(pair, body):
    # Python isinstance(score, (int, float)) admits bools; int() truncates.
    put_score(pair, seed.USER_ID, "chess", body).assert_same()


@pytest.mark.covers(PUT_SCORE)
@pytest.mark.parametrize("body", [{"score": 10**30}, {"score": 1e30}, {"score": 5, "score_type": 5},
                                  {"score": 5, "score_type": None}, {"score": 5, "score_type": True}])
def test_put_score_overflow_and_bad_score_type_500(pair, body):
    put_score(pair, seed.USER_ID, "chess", body).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_requires_auth(pair):
    pair.call("PUT", "/api/game-history/scores/chess", json_body={"score": 1}).assert_same()


@pytest.mark.covers(PUT_SCORE)
def test_put_score_inactive_user_forbidden(pair):
    # get_current_user on a disabled account: 403, not 401.
    put_score(pair, seed.INACTIVE_ID, "chess", {"score": 5}).assert_same()


# ---------------------------------------------------------------------------
# GET /api/game-history/user/{user_id}
# ---------------------------------------------------------------------------


@pytest.mark.covers(USER_HIST)
def test_user_history_self(pair):
    user_history(pair, seed.USER_ID, seed.USER_ID).assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_friend_with_no_games_empty(pair):
    # user 2 -> user 4 friendship exists; user 4 played nothing.
    user_history(pair, seed.USER_ID, seed.OTHER_ID).assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_friend_with_games(pair):
    # user 2 -> user 6 friendship exists; user 6 opposed user 2 in all
    # three games (finished_at DESC order + loss/win from their side).
    user_history(pair, seed.USER_ID, seed.EXPIRED_MEMBER_ID).assert_same()


@pytest.mark.covers(USER_HIST)
@pytest.mark.parametrize("params", [
    {"game_id": seed.GAME_CHESS},
    {"game_id": seed.GAME_CHECKERS},
    {"game_id": "no-such-game"},
    {"limit": 1},
    {"limit": 1, "offset": 1},
    {"limit": 2, "offset": 10},
])
def test_user_history_friend_filters(pair, params):
    user_history(pair, seed.USER_ID, seed.EXPIRED_MEMBER_ID, params).assert_same()


@pytest.mark.covers(USER_HIST)
@pytest.mark.parametrize("target", [seed.ADMIN_ID, seed.BULK_REVOKED_ID])
def test_user_history_non_friend_forbidden(pair, target):
    # No friendship row viewer -> target under default all_friends.
    user_history(pair, seed.USER_ID, target).assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_superuser_non_friend_forbidden(pair):
    # Visibility gates have no superuser bypass: admin viewing user 2 403s.
    user_history(pair, seed.ADMIN_ID, seed.USER_ID).assert_same()


@pytest.mark.covers(USER_HIST)
@pytest.mark.parametrize("target", [999, seed.INACTIVE_ID])
def test_user_history_unknown_or_inactive_404(pair, target):
    user_history(pair, seed.USER_ID, target).assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_bad_path_422(pair):
    user_history(pair, seed.USER_ID, "abc").assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_huge_id_500(pair):
    user_history(pair, seed.USER_ID, 10**25).assert_same()


@pytest.mark.covers(USER_HIST)
@pytest.mark.parametrize("params", [{"limit": "abc"}, {"limit": 0}, {"offset": -1}])
def test_user_history_query_validation(pair, params):
    user_history(pair, seed.USER_ID, seed.USER_ID, params).assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_requires_permission(pair):
    user_history(pair, seed.OTHER_ID, seed.USER_ID).assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_requires_auth(pair):
    pair.call("GET", f"/api/game-history/user/{seed.USER_ID}").assert_same()


@pytest.mark.covers(USER_HIST)
def test_user_history_permission_beats_path_422(pair):
    # Solved-dependency order: 403 before path validation.
    user_history(pair, seed.OTHER_ID, "abc").assert_same()


# ---------------------------------------------------------------------------
# PUT /api/game-history/visibility
# ---------------------------------------------------------------------------


@pytest.mark.covers(VISIBILITY)
@pytest.mark.parametrize("visibility", ["private", "opponents_only", "all_friends"])
def test_put_visibility_values_db(pair, visibility):
    pair.call("PUT", "/api/game-history/visibility", token=seed.token(seed.USER_ID),
              json_body={"default_visibility": visibility}, tables=VIS_TABLES).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_second_user_row_isolated(pair):
    # Admin's own row must not disturb (or reveal) any other user's row.
    pair.call("PUT", "/api/game-history/visibility", token=seed.token(seed.ADMIN_ID),
              json_body={"default_visibility": "private"}, tables=VIS_TABLES).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_with_overrides_db(pair):
    pair.call("PUT", "/api/game-history/visibility", token=seed.token(seed.USER_ID),
              json_body={"default_visibility": "opponents_only", "game_overrides": {"chess": "private"}},
              tables=VIS_TABLES).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_null_overrides_ok(pair):
    put_visibility(pair, seed.USER_ID, {"default_visibility": "private", "game_overrides": None}).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_extra_field_ignored(pair):
    put_visibility(pair, seed.USER_ID, {"default_visibility": "private", "extra": 1}).assert_same()


@pytest.mark.covers(VISIBILITY)
@pytest.mark.parametrize("body", [
    {},
    {"default_visibility": "bogus"},
    {"default_visibility": 5},
    {"default_visibility": "private", "game_overrides": {"chess": "bogus"}},
    {"default_visibility": "private", "game_overrides": {"chess": 5}},
    {"default_visibility": "private", "game_overrides": ["x"]},
    {"default_visibility": "bogus", "game_overrides": {"chess": "bogus"}},
])
def test_put_visibility_validation_422(pair, body):
    put_visibility(pair, seed.USER_ID, body).assert_same()


@pytest.mark.covers(VISIBILITY)
@pytest.mark.parametrize("raw", ["", "null", "[]"])
def test_put_visibility_non_object_body_422(pair, raw):
    import json as _json
    if raw == "":
        pair.call("PUT", "/api/game-history/visibility",
                  token=seed.token(seed.USER_ID)).assert_same()
    else:
        pair.call("PUT", "/api/game-history/visibility", token=seed.token(seed.USER_ID),
                  json_body=_json.loads(raw)).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_missing_body_422(pair):
    put_visibility(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_requires_permission(pair):
    put_visibility(pair, seed.OTHER_ID, {"default_visibility": "private"}).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_permission_beats_body_422(pair):
    put_visibility(pair, seed.OTHER_ID, {"default_visibility": "bogus"}).assert_same()


@pytest.mark.covers(VISIBILITY)
def test_put_visibility_requires_auth(pair):
    pair.call("PUT", "/api/game-history/visibility",
              json_body={"default_visibility": "private"}).assert_same()


# ---------------------------------------------------------------------------
# GET /api/game-history/{game_result_id}
# ---------------------------------------------------------------------------


@pytest.mark.covers(DETAIL)
@pytest.mark.parametrize("result_id", [201, 202, 203])
def test_detail_happy_path(pair, result_id):
    # Players carry explicit ORDER BY placement on both sides.
    detail(pair, seed.USER_ID, result_id).assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_unknown_404(pair):
    detail(pair, seed.USER_ID, 999).assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_non_participant_hidden_404(pair):
    # Superuser with permission but no seat at the table: same 404, no leak.
    detail(pair, seed.ADMIN_ID, 201).assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_requires_permission(pair):
    detail(pair, seed.OTHER_ID, 201).assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_requires_auth(pair):
    pair.call("GET", "/api/game-history/201").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_bad_path_422(pair):
    detail(pair, seed.USER_ID, "abc").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_huge_id_500(pair):
    detail(pair, seed.USER_ID, 10**25).assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_permission_beats_path_422(pair):
    detail(pair, seed.OTHER_ID, "abc").assert_same()
