"""Parity: app/routers/tournament_router.py — all nine tournament routes."""

import pytest

import seed

CREATE = "POST /api/tournaments"
LIST = "GET /api/tournaments"
DETAIL = "GET /api/tournaments/{tournament_id}"
JOIN = "POST /api/tournaments/{tournament_id}/join"
LEAVE = "POST /api/tournaments/{tournament_id}/leave"
START = "POST /api/tournaments/{tournament_id}/start"
ARCHIVE = "POST /api/tournaments/{tournament_id}/archive"
VOTE = "POST /api/tournaments/{tournament_id}/vote-delete"
STANDINGS = "GET /api/tournaments/{tournament_id}/standings"

TABLES = ("social.tournaments", "social.tournament_players", "social.tournament_delete_votes")
IGNORE_TS = ("created_at", "started_at", "joined_at", "voted_at")

T1, T2, T3, T4, T5 = 1, 2, 3, 4, 5


def post(pair, user_id, path, body, **kw):
    return pair.call("POST", path, token=seed.token(user_id), json_body=body, **kw)


def get(pair, user_id, path, **kw):
    tok = seed.token(user_id) if user_id else None
    return pair.call("GET", path, token=tok, **kw)


# -- create ---------------------------------------------------------------

@pytest.mark.covers(CREATE)
def test_create_happy_path_with_config(pair):
    post(pair, seed.USER_ID, "/api/tournaments",
         {"name": "Friday Night", "game_ids": ["chess"], "config": {"rounds": 5}},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=("created_at",)).assert_same()


@pytest.mark.covers(CREATE)
def test_create_minimal(pair):
    post(pair, seed.USER_ID, "/api/tournaments",
         {"name": "Quick Cup", "game_ids": ["checkers"]},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=("created_at",)).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    pair.call("POST", "/api/tournaments",
              json_body={"name": "x", "game_ids": ["chess"]}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_multiplayer_permission(pair):
    post(pair, seed.OTHER_ID, "/api/tournaments",
         {"name": "x", "game_ids": ["chess"]}).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {},
    {"name": "", "game_ids": ["chess"]},
    {"name": "x" * 101, "game_ids": ["chess"]},
    {"name": "x", "game_ids": []},
    {"name": "x", "game_ids": [1]},
    {"name": "x", "game_ids": "chess"},
    {"name": "x", "game_ids": ["chess"], "config": "rounds"},
    {"name": 5, "game_ids": ["chess"]},
])
def test_create_validation(pair, body):
    post(pair, seed.USER_ID, "/api/tournaments", body).assert_same()


# -- list -----------------------------------------------------------------

@pytest.mark.covers(LIST)
def test_list_user_sees_joined_newest_first(pair):
    # T5, T3, T2, T1 (T4 archived away).
    get(pair, seed.USER_ID, "/api/tournaments").assert_same()


@pytest.mark.covers(LIST)
def test_list_admin(pair):
    get(pair, seed.ADMIN_ID, "/api/tournaments").assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/tournaments").assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_multiplayer_permission(pair):
    get(pair, seed.OTHER_ID, "/api/tournaments").assert_same()


# -- detail ---------------------------------------------------------------

@pytest.mark.covers(DETAIL)
def test_detail_players_by_score(pair):
    get(pair, seed.USER_ID, f"/api/tournaments/{T1}").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_active(pair):
    get(pair, seed.ADMIN_ID, f"/api/tournaments/{T2}").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_non_participant_is_403(pair):
    get(pair, seed.ADMIN_ID, f"/api/tournaments/{T3}").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_missing_is_404(pair):
    get(pair, seed.USER_ID, "/api/tournaments/999").assert_same()


@pytest.mark.covers(DETAIL)
@pytest.mark.parametrize("raw", ["abc", "1.5"])
def test_detail_bad_path(pair, raw):
    get(pair, seed.USER_ID, f"/api/tournaments/{raw}").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_requires_auth(pair):
    pair.call("GET", f"/api/tournaments/{T1}").assert_same()


@pytest.mark.covers(DETAIL)
def test_detail_requires_multiplayer_permission(pair):
    get(pair, seed.OTHER_ID, f"/api/tournaments/{T1}").assert_same()


# -- join -----------------------------------------------------------------

@pytest.mark.covers(JOIN)
def test_join_happy_path(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T3}/join", {},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(JOIN)
def test_join_already_joined_is_409(pair):
    post(pair, seed.USER_ID, f"/api/tournaments/{T1}/join", {}).assert_same()


@pytest.mark.covers(JOIN)
def test_join_started_is_400(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T2}/join", {}).assert_same()


@pytest.mark.covers(JOIN)
def test_join_missing_is_404(pair):
    post(pair, seed.USER_ID, "/api/tournaments/999/join", {}).assert_same()


@pytest.mark.covers(JOIN)
def test_join_bad_path(pair):
    post(pair, seed.USER_ID, "/api/tournaments/abc/join", {}).assert_same()


@pytest.mark.covers(JOIN)
def test_join_requires_auth(pair):
    pair.call("POST", f"/api/tournaments/{T3}/join", json_body={}).assert_same()


@pytest.mark.covers(JOIN)
def test_join_requires_multiplayer_permission(pair):
    post(pair, seed.OTHER_ID, f"/api/tournaments/{T3}/join", {}).assert_same()


# -- leave ----------------------------------------------------------------

@pytest.mark.covers(LEAVE)
def test_leave_happy_path(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T1}/leave", {},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(LEAVE)
def test_leave_not_joined_is_404(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T3}/leave", {}).assert_same()


@pytest.mark.covers(LEAVE)
def test_leave_started_is_400(pair):
    post(pair, seed.USER_ID, f"/api/tournaments/{T2}/leave", {}).assert_same()


@pytest.mark.covers(LEAVE)
def test_leave_missing_is_404(pair):
    post(pair, seed.USER_ID, "/api/tournaments/999/leave", {}).assert_same()


@pytest.mark.covers(LEAVE)
def test_leave_requires_auth(pair):
    pair.call("POST", f"/api/tournaments/{T1}/leave", json_body={}).assert_same()


@pytest.mark.covers(LEAVE)
def test_leave_requires_multiplayer_permission(pair):
    post(pair, seed.OTHER_ID, f"/api/tournaments/{T1}/leave", {}).assert_same()


# -- start ----------------------------------------------------------------

@pytest.mark.covers(START)
def test_start_happy_path(pair):
    post(pair, seed.USER_ID, f"/api/tournaments/{T1}/start", {},
         tables=TABLES, ignore_columns=IGNORE_TS, ignore=("started_at",)).assert_same()


@pytest.mark.covers(START)
def test_start_needs_two_players(pair):
    post(pair, seed.USER_ID, f"/api/tournaments/{T3}/start", {}).assert_same()


@pytest.mark.covers(START)
def test_start_non_creator_is_403(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T1}/start", {}).assert_same()


@pytest.mark.covers(START)
def test_start_active_is_400(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T2}/start", {}).assert_same()


@pytest.mark.covers(START)
def test_start_missing_is_404(pair):
    post(pair, seed.USER_ID, "/api/tournaments/999/start", {}).assert_same()


@pytest.mark.covers(START)
def test_start_requires_auth(pair):
    pair.call("POST", f"/api/tournaments/{T1}/start", json_body={}).assert_same()


@pytest.mark.covers(START)
def test_start_requires_multiplayer_permission(pair):
    post(pair, seed.OTHER_ID, f"/api/tournaments/{T5}/start", {}).assert_same()


# -- archive ---------------------------------------------------------------

@pytest.mark.covers(ARCHIVE)
def test_archive_happy_path(pair):
    post(pair, seed.USER_ID, f"/api/tournaments/{T1}/archive", {},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(ARCHIVE)
def test_archive_non_participant_is_404(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T3}/archive", {}).assert_same()


@pytest.mark.covers(ARCHIVE)
def test_archive_missing_is_404(pair):
    post(pair, seed.USER_ID, "/api/tournaments/999/archive", {}).assert_same()


@pytest.mark.covers(ARCHIVE)
def test_archive_requires_auth(pair):
    pair.call("POST", f"/api/tournaments/{T1}/archive", json_body={}).assert_same()


@pytest.mark.covers(ARCHIVE)
def test_archive_requires_multiplayer_permission(pair):
    post(pair, seed.OTHER_ID, f"/api/tournaments/{T1}/archive", {}).assert_same()


# -- vote-delete ------------------------------------------------------------

@pytest.mark.covers(VOTE)
def test_vote_reaches_majority_and_deletes(pair):
    # Admin already voted on T1 (3 players): user vote hits 2/2 needed.
    post(pair, seed.USER_ID, f"/api/tournaments/{T1}/vote-delete", {},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(VOTE)
def test_vote_below_majority_keeps_tournament(pair):
    # T5 has 4 players, no votes: first vote is 1/3 needed.
    post(pair, seed.USER_ID, f"/api/tournaments/{T5}/vote-delete", {},
         tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(VOTE)
def test_vote_duplicate_is_409(pair):
    post(pair, seed.USER_ID, f"/api/tournaments/{T2}/vote-delete", {}).assert_same()


@pytest.mark.covers(VOTE)
def test_vote_non_participant_is_404(pair):
    post(pair, seed.ADMIN_ID, f"/api/tournaments/{T3}/vote-delete", {}).assert_same()


@pytest.mark.covers(VOTE)
def test_vote_missing_is_404(pair):
    post(pair, seed.USER_ID, "/api/tournaments/999/vote-delete", {}).assert_same()


@pytest.mark.covers(VOTE)
def test_vote_requires_auth(pair):
    pair.call("POST", f"/api/tournaments/{T5}/vote-delete", json_body={}).assert_same()


@pytest.mark.covers(VOTE)
def test_vote_requires_multiplayer_permission(pair):
    post(pair, seed.OTHER_ID, f"/api/tournaments/{T5}/vote-delete", {}).assert_same()


# -- standings ---------------------------------------------------------------

@pytest.mark.covers(STANDINGS)
def test_standings_ranked(pair):
    get(pair, seed.USER_ID, f"/api/tournaments/{T1}/standings").assert_same()


@pytest.mark.covers(STANDINGS)
def test_standings_four_players(pair):
    get(pair, seed.ADMIN_ID, f"/api/tournaments/{T5}/standings").assert_same()


@pytest.mark.covers(STANDINGS)
def test_standings_non_participant_is_403(pair):
    get(pair, seed.ADMIN_ID, f"/api/tournaments/{T3}/standings").assert_same()


@pytest.mark.covers(STANDINGS)
def test_standings_missing_is_404(pair):
    get(pair, seed.USER_ID, "/api/tournaments/999/standings").assert_same()


@pytest.mark.covers(STANDINGS)
def test_standings_bad_path(pair):
    get(pair, seed.USER_ID, "/api/tournaments/abc/standings").assert_same()


@pytest.mark.covers(STANDINGS)
def test_standings_requires_auth(pair):
    pair.call("GET", f"/api/tournaments/{T1}/standings").assert_same()


@pytest.mark.covers(STANDINGS)
def test_standings_requires_multiplayer_permission(pair):
    get(pair, seed.OTHER_ID, f"/api/tournaments/{T1}/standings").assert_same()
