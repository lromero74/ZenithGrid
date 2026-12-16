"""Parity: admin RBAC routes (backend/app/routers/admin_router.py).

Covers 20 /api/admin/* routes: user status/groups, group CRUD +
session policy, role CRUD, permission list, per-user session policy/sessions,
and the fail2ban ban endpoints.

GET /api/admin/users stays python-side (ledger PYTHON_ONLY): its is_online
field reads the in-process websocket manager, which has no Rust
counterpart — see test_client_dependent_routes_stay_python_side.

Offline notes (parity blocks Python's network; seed rows carry NULL IPs):
- Ban endpoints: no fail2ban/jails/logs on the parity host, so refresh/unban/
  details all return the empty-snapshot shape on both sides (last_updated is
  wall-clock on both — ignored).
- Created groups/roles stamp created_at from each side's own clock, and user/
  session writes stamp updated_at/ended_at the same way: those columns are
  masked, the rest of the row is compared exactly.
"""

import pytest

import seed

USER_STATUS = "PUT /api/admin/users/{user_id}/status"
USER_GROUPS = "PUT /api/admin/users/{user_id}/groups"
USER_POLICY = "PUT /api/admin/users/{user_id}/session-policy"
USER_EFFECTIVE = "GET /api/admin/users/{user_id}/effective-session-policy"
USER_SESSIONS = "GET /api/admin/users/{user_id}/sessions"
USER_SESSION_DEL = "DELETE /api/admin/users/{user_id}/sessions/{session_id}"
GROUPS = "GET /api/admin/groups"
GROUP_CREATE = "POST /api/admin/groups"
GROUP_UPDATE = "PUT /api/admin/groups/{group_id}"
GROUP_DELETE = "DELETE /api/admin/groups/{group_id}"
GROUP_POLICY = "PUT /api/admin/groups/{group_id}/session-policy"
PERMS = "GET /api/admin/permissions"
ROLES = "GET /api/admin/roles"
ROLE_CREATE = "POST /api/admin/roles"
ROLE_UPDATE = "PUT /api/admin/roles/{role_id}"
ROLE_DELETE = "DELETE /api/admin/roles/{role_id}"
BANS = "GET /api/admin/bans"
BANS_REFRESH = "POST /api/admin/bans/refresh"
BANS_UNBAN = "POST /api/admin/bans/unban"
BAN_DETAILS = "GET /api/admin/bans/{ip}/details"

ADMIN = seed.token(seed.ADMIN_ID)
USER = seed.token(seed.USER_ID)  # admin:users only — 403 on groups/roles/permissions
OTHER = seed.token(seed.OTHER_ID)  # viewer role — 403 on every admin route

USER_TABLES = ["auth.users"]
USER_VOLATILE = ["auth.users.updated_at"]
SESSION_OK = seed.SESSION_OK


# ---------------------------------------------------------------------------
# PUT /api/admin/users/{user_id}/status
# ---------------------------------------------------------------------------

@pytest.mark.covers(USER_STATUS)
def test_user_status_disable(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/status", token=ADMIN,
              json_body={"is_active": False},
              tables=USER_TABLES, ignore_columns=USER_VOLATILE).assert_same()


@pytest.mark.covers(USER_STATUS)
def test_user_status_enable(pair):
    pair.call("PUT", f"/api/admin/users/{seed.INACTIVE_ID}/status", token=ADMIN,
              json_body={"is_active": True},
              tables=USER_TABLES, ignore_columns=USER_VOLATILE).assert_same()


@pytest.mark.covers(USER_STATUS)
def test_user_status_self(pair):
    pair.call("PUT", f"/api/admin/users/{seed.ADMIN_ID}/status", token=ADMIN,
              json_body={"is_active": False}).assert_same()


@pytest.mark.covers(USER_STATUS)
@pytest.mark.parametrize("user_id", [999, 99999999999999999999999])
def test_user_status_missing_or_huge(pair, user_id):
    # 999 matches no row (404); a beyond-int32 id never gets that far —
    # asyncpg rejects the bind on both sides (500, same body).
    pair.call("PUT", f"/api/admin/users/{user_id}/status", token=ADMIN,
              json_body={"is_active": False}).assert_same()


@pytest.mark.covers(USER_STATUS)
@pytest.mark.parametrize("body", [{}, {"is_active": None}, {"is_active": "x"},
                                  {"is_active": 2}, {"is_active": [True]}])
def test_user_status_validation(pair, body):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/status", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(USER_STATUS)
@pytest.mark.parametrize("user_id", ["x", "2.5"])
def test_user_status_bad_path(pair, user_id):
    pair.call("PUT", f"/api/admin/users/{user_id}/status", token=ADMIN,
              json_body={"is_active": False}).assert_same()


@pytest.mark.covers(USER_STATUS)
def test_user_status_forbidden(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/status", token=OTHER,
              json_body={"is_active": False}).assert_same()


@pytest.mark.covers(USER_STATUS)
def test_user_status_requires_auth(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/status",
              json_body={"is_active": False}).assert_same()


# ---------------------------------------------------------------------------
# PUT /api/admin/users/{user_id}/groups
# ---------------------------------------------------------------------------

@pytest.mark.covers(USER_GROUPS)
def test_user_groups_assign(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/groups", token=ADMIN,
              json_body={"group_ids": [1]},
              tables=["auth.user_groups"]).assert_same()


@pytest.mark.covers(USER_GROUPS)
def test_user_groups_clear(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/groups", token=ADMIN,
              json_body={"group_ids": []},
              tables=["auth.user_groups"]).assert_same()


@pytest.mark.covers(USER_GROUPS)
def test_user_groups_mfa_required(pair):
    # group 2 (Observers) carries the viewer role, which requires MFA; user 4
    # has none — 400 naming the group and role.
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/groups", token=ADMIN,
              json_body={"group_ids": [2]}).assert_same()


@pytest.mark.covers(USER_GROUPS)
def test_user_groups_invalid_id(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/groups", token=ADMIN,
              json_body={"group_ids": [999]}).assert_same()


@pytest.mark.covers(USER_GROUPS)
def test_user_groups_not_found(pair):
    pair.call("PUT", "/api/admin/users/999/groups", token=ADMIN,
              json_body={"group_ids": [1]}).assert_same()


@pytest.mark.covers(USER_GROUPS)
@pytest.mark.parametrize("body", [{}, {"group_ids": None}, {"group_ids": "x"},
                                  {"group_ids": [1, "x"]}, {"group_ids": [1.5]}])
def test_user_groups_validation(pair, body):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/groups", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(USER_GROUPS)
def test_user_groups_forbidden(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/groups", token=OTHER,
              json_body={"group_ids": [1]}).assert_same()


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

@pytest.mark.covers(GROUPS)
def test_list_groups(pair):
    pair.call("GET", "/api/admin/groups", token=ADMIN).assert_same()


@pytest.mark.covers(GROUPS)
@pytest.mark.parametrize("token", [None, USER, OTHER], ids=["no-token", "user", "other"])
def test_list_groups_auth(pair, token):
    # user 2 holds only admin:users here — 403 like the permissionless viewer.
    pair.call("GET", "/api/admin/groups", token=token).assert_same()


@pytest.mark.covers(GROUP_CREATE)
def test_create_group(pair):
    pair.call("POST", "/api/admin/groups", token=ADMIN,
              json_body={"name": "Parity Group", "description": "d", "role_ids": [1]},
              tables=["auth.groups", "auth.group_roles"],
              ignore_columns=["auth.groups.created_at"]).assert_same()


@pytest.mark.covers(GROUP_CREATE)
def test_create_group_duplicate(pair):
    pair.call("POST", "/api/admin/groups", token=ADMIN,
              json_body={"name": "Traders"}).assert_same()


@pytest.mark.covers(GROUP_CREATE)
def test_create_group_bad_role(pair):
    # Unknown role ids are 400, not an FK-violation 500.
    pair.call("POST", "/api/admin/groups", token=ADMIN,
              json_body={"name": "Parity Group", "role_ids": [999]}).assert_same()


@pytest.mark.covers(GROUP_CREATE)
@pytest.mark.parametrize("body", [{}, {"name": None}, {"name": 5},
                                  {"description": 5}, {"role_ids": {}},
                                  {"role_ids": [1, "x"]}])
def test_create_group_validation(pair, body):
    pair.call("POST", "/api/admin/groups", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(GROUP_CREATE)
def test_create_group_forbidden(pair):
    pair.call("POST", "/api/admin/groups", token=USER,
              json_body={"name": "Nope"}).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
def test_update_group(pair):
    pair.call("PUT", "/api/admin/groups/10", token=ADMIN,
              json_body={"name": "Renamed", "description": "d2", "role_ids": [1, 2]},
              tables=["auth.groups", "auth.group_roles"]).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
def test_update_group_clear_roles(pair):
    pair.call("PUT", "/api/admin/groups/2", token=ADMIN,
              json_body={"role_ids": []},
              tables=["auth.group_roles"]).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
def test_update_group_duplicate(pair):
    pair.call("PUT", "/api/admin/groups/10", token=ADMIN,
              json_body={"name": "Traders"}).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
def test_update_group_bad_role(pair):
    pair.call("PUT", "/api/admin/groups/10", token=ADMIN,
              json_body={"role_ids": [999]}).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
def test_update_group_not_found(pair):
    pair.call("PUT", "/api/admin/groups/999", token=ADMIN,
              json_body={"name": "Ghost"}).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
@pytest.mark.parametrize("body", [{"name": None}, {"role_ids": ["x"]}])
def test_update_group_validation(pair, body):
    # all-optional model: nulls are accepted (leave unchanged).
    pair.call("PUT", "/api/admin/groups/10", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(GROUP_UPDATE)
def test_update_group_bad_path(pair):
    pair.call("PUT", "/api/admin/groups/x", token=ADMIN,
              json_body={"name": "Ghost"}).assert_same()


@pytest.mark.covers(GROUP_DELETE)
def test_delete_group(pair):
    pair.call("DELETE", "/api/admin/groups/10", token=ADMIN,
              tables=["auth.groups", "auth.group_roles"]).assert_same()


@pytest.mark.covers(GROUP_DELETE)
@pytest.mark.parametrize("group_id", [1, 2, 999, "x"])
def test_delete_group_guards(pair, group_id):
    # 1 is a system group (400), 2 still has members (400), 999 is missing
    # (404), "x" is not an int (422).
    pair.call("DELETE", f"/api/admin/groups/{group_id}", token=ADMIN).assert_same()


@pytest.mark.covers(GROUP_DELETE)
def test_delete_group_forbidden(pair):
    pair.call("DELETE", "/api/admin/groups/10", token=OTHER).assert_same()


@pytest.mark.covers(GROUP_POLICY)
def test_group_session_policy_roundtrip(pair):
    pair.call("PUT", "/api/admin/groups/10/session-policy", token=ADMIN,
              json_body={"max_sessions": 5, "trusted_device_days": 30},
              tables=["auth.groups"]).assert_same()


@pytest.mark.covers(GROUP_POLICY)
def test_group_session_policy_clear(pair):
    pair.call("PUT", "/api/admin/groups/10/session-policy", token=ADMIN,
              tables=["auth.groups"]).assert_same()


@pytest.mark.covers(GROUP_POLICY)
@pytest.mark.parametrize("body", [{"max_sessions": 0}, {"max_sessions": 101},
                                  {"session_duration_hours": 8761},
                                  {"trusted_device_days": -1},
                                  {"require_mfa": "x"}])
def test_group_session_policy_validation(pair, body):
    pair.call("PUT", "/api/admin/groups/10/session-policy", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(GROUP_POLICY)
def test_group_session_policy_not_found(pair):
    pair.call("PUT", "/api/admin/groups/999/session-policy", token=ADMIN,
              json_body={"max_sessions": 5}).assert_same()


# ---------------------------------------------------------------------------
# Roles + permissions
# ---------------------------------------------------------------------------

@pytest.mark.covers(ROLES)
def test_list_roles(pair):
    pair.call("GET", "/api/admin/roles", token=ADMIN).assert_same()


@pytest.mark.covers(ROLES)
@pytest.mark.parametrize("token", [None, USER, OTHER], ids=["no-token", "user", "other"])
def test_list_roles_auth(pair, token):
    pair.call("GET", "/api/admin/roles", token=token).assert_same()


@pytest.mark.covers(ROLE_CREATE)
def test_create_role(pair):
    pair.call("POST", "/api/admin/roles", token=ADMIN,
              json_body={"name": "Parity Role", "requires_mfa": True,
                         "permission_ids": [1]},
              tables=["auth.roles", "auth.role_permissions"],
              ignore_columns=["auth.roles.created_at"]).assert_same()


@pytest.mark.covers(ROLE_CREATE)
def test_create_role_duplicate(pair):
    pair.call("POST", "/api/admin/roles", token=ADMIN,
              json_body={"name": "trader"}).assert_same()


@pytest.mark.covers(ROLE_CREATE)
def test_create_role_bad_permission(pair):
    pair.call("POST", "/api/admin/roles", token=ADMIN,
              json_body={"name": "Parity Role", "permission_ids": [999]}).assert_same()


@pytest.mark.covers(ROLE_CREATE)
@pytest.mark.parametrize("body", [{}, {"name": "R", "requires_mfa": None},
                                  {"name": "R", "requires_mfa": "x"},
                                  {"name": "R", "permission_ids": "x"}])
def test_create_role_validation(pair, body):
    pair.call("POST", "/api/admin/roles", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(ROLE_CREATE)
def test_create_role_forbidden(pair):
    pair.call("POST", "/api/admin/roles", token=USER,
              json_body={"name": "Nope"}).assert_same()


@pytest.mark.covers(ROLE_UPDATE)
def test_update_role(pair):
    pair.call("PUT", "/api/admin/roles/10", token=ADMIN,
              json_body={"name": "renamed", "requires_mfa": True,
                         "permission_ids": [1, 2]},
              tables=["auth.roles", "auth.role_permissions"]).assert_same()


@pytest.mark.covers(ROLE_UPDATE)
def test_update_role_duplicate(pair):
    pair.call("PUT", "/api/admin/roles/10", token=ADMIN,
              json_body={"name": "viewer"}).assert_same()


@pytest.mark.covers(ROLE_UPDATE)
def test_update_role_bad_permission(pair):
    pair.call("PUT", "/api/admin/roles/10", token=ADMIN,
              json_body={"permission_ids": [999]}).assert_same()


@pytest.mark.covers(ROLE_UPDATE)
def test_update_role_not_found(pair):
    pair.call("PUT", "/api/admin/roles/999", token=ADMIN,
              json_body={"name": "Ghost"}).assert_same()


@pytest.mark.covers(ROLE_UPDATE)
def test_update_role_nulls_ok(pair):
    pair.call("PUT", "/api/admin/roles/10", token=ADMIN,
              json_body={"name": None, "requires_mfa": None}).assert_same()


@pytest.mark.covers(ROLE_DELETE)
def test_delete_role(pair):
    pair.call("DELETE", "/api/admin/roles/10", token=ADMIN,
              tables=["auth.roles", "auth.role_permissions"]).assert_same()


@pytest.mark.covers(ROLE_DELETE)
@pytest.mark.parametrize("role_id", [1, 2, 999])
def test_delete_role_guards(pair, role_id):
    # 1 is a system role (400), 2 is assigned to a group (400), 999 missing.
    pair.call("DELETE", f"/api/admin/roles/{role_id}", token=ADMIN).assert_same()


@pytest.mark.covers(PERMS)
def test_list_permissions(pair):
    pair.call("GET", "/api/admin/permissions", token=ADMIN).assert_same()


@pytest.mark.covers(PERMS)
@pytest.mark.parametrize("token", [None, USER, OTHER], ids=["no-token", "user", "other"])
def test_list_permissions_auth(pair, token):
    pair.call("GET", "/api/admin/permissions", token=token).assert_same()


# ---------------------------------------------------------------------------
# Per-user session policy + sessions (IDOR scoping: the session must belong
# to the user in the path, otherwise 404 — never another user's data).
# ---------------------------------------------------------------------------

@pytest.mark.covers(USER_POLICY)
def test_user_session_policy_roundtrip(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/session-policy",
              token=ADMIN, json_body={"max_sessions": 3},
              tables=USER_TABLES, ignore_columns=USER_VOLATILE).assert_same()


@pytest.mark.covers(USER_POLICY)
def test_user_session_policy_clear(pair):
    pair.call("PUT", f"/api/admin/users/{seed.OTHER_ID}/session-policy",
              token=ADMIN,
              tables=USER_TABLES, ignore_columns=USER_VOLATILE).assert_same()


@pytest.mark.covers(USER_POLICY)
def test_user_session_policy_not_found(pair):
    pair.call("PUT", "/api/admin/users/999/session-policy", token=ADMIN,
              json_body={"max_sessions": 3}).assert_same()


@pytest.mark.covers(USER_EFFECTIVE)
@pytest.mark.parametrize("user_id", [seed.ADMIN_ID, seed.USER_ID, seed.OTHER_ID])
def test_effective_session_policy(pair, user_id):
    pair.call("GET", f"/api/admin/users/{user_id}/effective-session-policy",
              token=ADMIN).assert_same()


@pytest.mark.covers(USER_EFFECTIVE)
def test_effective_session_policy_not_found(pair):
    pair.call("GET", "/api/admin/users/999/effective-session-policy",
              token=ADMIN).assert_same()


@pytest.mark.covers(USER_SESSIONS)
def test_list_user_sessions_ordered(pair):
    # user 4 holds two active sessions with distinct timestamps — proves
    # created_at-DESC order (user 2's seed rows tie, so order is undefined).
    pair.call("GET", f"/api/admin/users/{seed.OTHER_ID}/sessions",
              token=ADMIN).assert_same()


@pytest.mark.covers(USER_SESSIONS)
def test_list_user_sessions_tied(pair):
    pair.call("GET", f"/api/admin/users/{seed.USER_ID}/sessions",
              token=ADMIN, unordered={"sessions"}).assert_same()


@pytest.mark.covers(USER_SESSIONS)
def test_list_user_sessions_empty(pair):
    pair.call("GET", f"/api/admin/users/{seed.ADMIN_ID}/sessions",
              token=ADMIN).assert_same()


@pytest.mark.covers(USER_SESSION_DEL)
def test_force_end_session(pair):
    pair.call("DELETE",
              f"/api/admin/users/{seed.USER_ID}/sessions/{SESSION_OK}",
              token=ADMIN, tables=["auth.active_sessions"],
              ignore_columns=["auth.active_sessions.ended_at"]).assert_same()


@pytest.mark.covers(USER_SESSION_DEL)
@pytest.mark.parametrize("path", [
    f"/api/admin/users/{seed.OTHER_ID}/sessions/{SESSION_OK}",  # other user's: IDOR
    f"/api/admin/users/{seed.USER_ID}/sessions/{seed.SESSION_ENDED}",  # inactive
    f"/api/admin/users/{seed.USER_ID}/sessions/00000000-0000-4000-8000-000000009999",
    "/api/admin/users/999/sessions/00000000-0000-4000-8000-000000009999",
])
def test_force_end_session_not_found(pair, path):
    pair.call("DELETE", path, token=ADMIN).assert_same()


@pytest.mark.covers(USER_SESSION_DEL)
def test_force_end_session_forbidden(pair):
    pair.call("DELETE",
              f"/api/admin/users/{seed.USER_ID}/sessions/{SESSION_OK}",
              token=OTHER).assert_same()


# ---------------------------------------------------------------------------
# Bans
# ---------------------------------------------------------------------------

@pytest.mark.covers(BANS)
def test_get_bans(pair):
    pair.call("GET", "/api/admin/bans", token=ADMIN,
              ignore={"last_updated"}).assert_same()


@pytest.mark.covers(BANS)
@pytest.mark.parametrize("token", [None, OTHER], ids=["no-token", "other"])
def test_get_bans_auth(pair, token):
    pair.call("GET", "/api/admin/bans", token=token,
              ignore={"last_updated"}).assert_same()


@pytest.mark.covers(BANS_REFRESH)
def test_refresh_bans(pair):
    # No fail2ban on the parity host: empty snapshot restamped with now.
    pair.call("POST", "/api/admin/bans/refresh", token=ADMIN,
              ignore={"last_updated"}).assert_same()


@pytest.mark.covers(BANS_REFRESH)
def test_refresh_bans_rate_limited(pair):
    # Second refresh inside the 10 s window is 429 on both sides.
    pair.call("POST", "/api/admin/bans/refresh", token=ADMIN,
              ignore={"last_updated"}).assert_same()
    pair.call("POST", "/api/admin/bans/refresh", token=ADMIN,
              ignore={"last_updated"}).assert_same()


@pytest.mark.covers(BANS_REFRESH)
def test_refresh_bans_forbidden(pair):
    pair.call("POST", "/api/admin/bans/refresh", token=OTHER).assert_same()


@pytest.mark.covers(BANS_UNBAN)
def test_unban_ip(pair):
    # No jails here: deterministic "not found in any jail" on both sides.
    pair.call("POST", "/api/admin/bans/unban", token=ADMIN,
              json_body={"ip": "203.0.113.7"}).assert_same()


@pytest.mark.covers(BANS_UNBAN)
@pytest.mark.parametrize("body", [{}, {"ip": None}, {"ip": 5}])
def test_unban_validation(pair, body):
    pair.call("POST", "/api/admin/bans/unban", token=ADMIN,
              json_body=body).assert_same()


@pytest.mark.covers(BANS_UNBAN)
def test_unban_bad_ip(pair):
    pair.call("POST", "/api/admin/bans/unban", token=ADMIN,
              json_body={"ip": "not-an-ip"}).assert_same()


@pytest.mark.covers(BAN_DETAILS)
@pytest.mark.parametrize("ip", ["203.0.113.7", "::1"])
def test_ban_details_empty(pair, ip):
    pair.call("GET", f"/api/admin/bans/{ip}/details", token=ADMIN).assert_same()


@pytest.mark.covers(BAN_DETAILS)
def test_ban_details_bad_ip(pair):
    pair.call("GET", "/api/admin/bans/not-an-ip/details", token=ADMIN).assert_same()


@pytest.mark.covers(BAN_DETAILS)
def test_ban_details_forbidden(pair):
    pair.call("GET", "/api/admin/bans/203.0.113.7/details", token=OTHER).assert_same()
