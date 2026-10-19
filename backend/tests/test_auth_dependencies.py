"""Tests for app/auth/dependencies.py"""

import pytest
from app.utils.timeutil import utcnow
from datetime import timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException
import jwt

from app.auth.dependencies import (
    check_token_revocation,
    decode_token,
    get_current_user,
    get_user_by_id,
    require_superuser,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TEST_SECRET = "test-secret-key-for-unit-tests-32b+"
TEST_ALGORITHM = "HS256"


def _make_token(payload: dict, secret: str = TEST_SECRET) -> str:
    return jwt.encode(payload, secret, algorithm=TEST_ALGORITHM)


def _make_user(user_id=1, is_active=True, is_superuser=False, tokens_valid_after=None):
    user = MagicMock()
    user.id = user_id
    user.is_active = is_active
    user.is_superuser = is_superuser
    user.tokens_valid_after = tokens_valid_after
    return user


@pytest.fixture
def mock_settings():
    with patch("app.auth.dependencies.settings") as mock:
        mock.jwt_secret_key = TEST_SECRET
        mock.jwt_algorithm = TEST_ALGORITHM
        yield mock


# ---------------------------------------------------------------------------
# decode_token
# ---------------------------------------------------------------------------

class TestDecodeToken:
    def test_valid_token_decoded(self, mock_settings):
        payload = {"sub": "1", "type": "access", "exp": utcnow() + timedelta(hours=1)}
        token = _make_token(payload)

        result = decode_token(token)

        assert result["sub"] == "1"
        assert result["type"] == "access"

    def test_expired_token_raises_401(self, mock_settings):
        payload = {"sub": "1", "type": "access", "exp": utcnow() - timedelta(hours=1)}
        token = _make_token(payload)

        with pytest.raises(HTTPException) as exc_info:
            decode_token(token)
        assert exc_info.value.status_code == 401

    def test_invalid_signature_raises_401(self, mock_settings):
        payload = {"sub": "1", "type": "access", "exp": utcnow() + timedelta(hours=1)}
        token = _make_token(payload, secret="wrong-secret-wrong-secret-wrong-secret")

        with pytest.raises(HTTPException) as exc_info:
            decode_token(token)
        assert exc_info.value.status_code == 401

    def test_malformed_token_raises_401(self, mock_settings):
        with pytest.raises(HTTPException) as exc_info:
            decode_token("not.a.valid.jwt")
        assert exc_info.value.status_code == 401

    def test_expired_token_logged_at_debug_not_warning(self, mock_settings, caplog):
        """Routine token expiry must NOT log at warning (it's expected — client refreshes)."""
        import logging
        token = _make_token({"sub": "1", "type": "access", "exp": utcnow() - timedelta(hours=1)})
        with caplog.at_level(logging.DEBUG, logger="app.auth.dependencies"):
            with pytest.raises(HTTPException):
                decode_token(token)
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert not warnings, f"expired token should not warn, got: {[r.message for r in warnings]}"
        assert any("expired" in r.message.lower() for r in caplog.records)

    def test_invalid_signature_logged_at_warning(self, mock_settings, caplog):
        """A bad-signature (non-expiry) token IS suspicious — keep it at warning."""
        import logging
        token = _make_token({"sub": "1", "type": "access", "exp": utcnow() + timedelta(hours=1)},
                            secret="wrong-secret-wrong-secret-wrong-secret")
        with caplog.at_level(logging.DEBUG, logger="app.auth.dependencies"):
            with pytest.raises(HTTPException):
                decode_token(token)
        assert any(r.levelno >= logging.WARNING and "JWT decode error" in r.message
                   for r in caplog.records)


# ---------------------------------------------------------------------------
# check_token_revocation
# ---------------------------------------------------------------------------

class TestCheckTokenRevocation:
    @pytest.mark.asyncio
    async def test_non_revoked_token_passes(self):
        db = AsyncMock()
        result_mock = MagicMock()
        result_mock.scalar_one_or_none.return_value = None
        db.execute.return_value = result_mock

        # Should not raise
        await check_token_revocation({"jti": "abc-123"}, db)

    @pytest.mark.asyncio
    async def test_revoked_token_raises_401(self):
        db = AsyncMock()
        result_mock = MagicMock()
        result_mock.scalar_one_or_none.return_value = 1  # Token found in revoked table
        db.execute.return_value = result_mock

        with pytest.raises(HTTPException) as exc_info:
            await check_token_revocation({"jti": "abc-123"}, db)
        assert exc_info.value.status_code == 401
        assert "revoked" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_no_jti_skips_check(self):
        db = AsyncMock()

        # Should not raise, and should not call db
        await check_token_revocation({}, db)
        db.execute.assert_not_called()


# ---------------------------------------------------------------------------
# get_user_by_id
# ---------------------------------------------------------------------------

class TestGetUserById:
    @pytest.mark.asyncio
    async def test_returns_user(self):
        user = _make_user(user_id=42)
        db = AsyncMock()
        result_mock = MagicMock()
        result_mock.scalar_one_or_none.return_value = user
        db.execute.return_value = result_mock

        result = await get_user_by_id(db, 42)
        assert result.id == 42

    @pytest.mark.asyncio
    async def test_returns_none_for_missing_user(self):
        db = AsyncMock()
        result_mock = MagicMock()
        result_mock.scalar_one_or_none.return_value = None
        db.execute.return_value = result_mock

        result = await get_user_by_id(db, 999)
        assert result is None


# ---------------------------------------------------------------------------
# get_current_user
# ---------------------------------------------------------------------------

class TestGetCurrentUser:
    @pytest.mark.asyncio
    async def test_no_credentials_raises_401(self):
        db = AsyncMock()

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(credentials=None, db=db)
        assert exc_info.value.status_code == 401
        assert "Not authenticated" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_wrong_token_type_raises_401(self, mock_settings):
        payload = {
            "sub": "1", "type": "refresh",
            "exp": utcnow() + timedelta(hours=1),
        }
        token = _make_token(payload)

        creds = MagicMock()
        creds.credentials = token
        db = AsyncMock()

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(credentials=creds, db=db)
        assert exc_info.value.status_code == 401
        assert "Invalid token type" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_user_not_found_raises_401(self, mock_settings):
        payload = {
            "sub": "999", "type": "access", "jti": "test-jti",
            "exp": utcnow() + timedelta(hours=1),
        }
        token = _make_token(payload)

        creds = MagicMock()
        creds.credentials = token
        db = AsyncMock()

        # Mock revocation check (not revoked)
        revoke_result = MagicMock()
        revoke_result.scalar_one_or_none.return_value = None
        # Mock user lookup (not found)
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = None

        db.execute.side_effect = [revoke_result, user_result]

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(credentials=creds, db=db)
        assert exc_info.value.status_code == 401
        assert "User not found" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_inactive_user_raises_403(self, mock_settings):
        payload = {
            "sub": "1", "type": "access", "jti": "test-jti",
            "exp": utcnow() + timedelta(hours=1),
        }
        token = _make_token(payload)

        creds = MagicMock()
        creds.credentials = token
        db = AsyncMock()

        user = _make_user(user_id=1, is_active=False)

        revoke_result = MagicMock()
        revoke_result.scalar_one_or_none.return_value = None
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = user

        db.execute.side_effect = [revoke_result, user_result]

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(credentials=creds, db=db)
        assert exc_info.value.status_code == 403
        assert "disabled" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_bulk_revocation_raises_401(self, mock_settings):
        """Token issued before password change is rejected"""
        old_iat = utcnow() - timedelta(hours=2)
        password_change_time = utcnow() - timedelta(hours=1)

        payload = {
            "sub": "1", "type": "access", "jti": "test-jti",
            "iat": int(old_iat.replace(tzinfo=timezone.utc).timestamp()),
            "exp": utcnow() + timedelta(hours=1),
        }
        token = _make_token(payload)

        creds = MagicMock()
        creds.credentials = token
        db = AsyncMock()

        user = _make_user(user_id=1, tokens_valid_after=password_change_time)

        revoke_result = MagicMock()
        revoke_result.scalar_one_or_none.return_value = None
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = user

        db.execute.side_effect = [revoke_result, user_result]

        with pytest.raises(HTTPException) as exc_info:
            await get_current_user(credentials=creds, db=db)
        assert exc_info.value.status_code == 401
        assert "Session expired" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_valid_token_returns_user(self, mock_settings):
        payload = {
            "sub": "1", "type": "access", "jti": "test-jti",
            "iat": int(utcnow().replace(tzinfo=timezone.utc).timestamp()),
            "exp": utcnow() + timedelta(hours=1),
        }
        token = _make_token(payload)

        creds = MagicMock()
        creds.credentials = token
        db = AsyncMock()

        user = _make_user(user_id=1)

        revoke_result = MagicMock()
        revoke_result.scalar_one_or_none.return_value = None
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = user

        db.execute.side_effect = [revoke_result, user_result]

        result = await get_current_user(credentials=creds, db=db)
        assert result.id == 1


# ---------------------------------------------------------------------------
# get_current_user_cached (read-only hot-path identity)
# ---------------------------------------------------------------------------

class TestGetCurrentUserCached:
    """Read-only cached identity for hot GETs: the user+permissions load is
    cached briefly; JTI revocation and session checks stay live every request.
    Deactivation / password-change / role edits apply after the TTL — the
    accepted short enforcing delay."""

    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        from app.auth import dependencies as depmod
        depmod.clear_cached_users()
        yield
        depmod.clear_cached_users()

    async def _real_user(self, db_session, email, is_active=True):
        from app.models import User
        user = User(
            email=email, hashed_password="h", is_active=is_active,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()
        return user

    def _creds(self, token):
        creds = MagicMock()
        creds.credentials = token
        return creds

    def _token_for(self, user, jti="cache-jti"):
        return _make_token({
            "sub": str(user.id), "type": "access", "jti": jti,
            "iat": int(utcnow().replace(tzinfo=timezone.utc).timestamp()),
            "exp": utcnow() + timedelta(hours=1),
        })

    @pytest.mark.asyncio
    async def test_second_request_skips_user_load(self, mock_settings, db_session):
        from unittest.mock import AsyncMock, patch
        from sqlalchemy import inspect as sa_inspect
        from app.auth import dependencies as depmod

        user = await self._real_user(db_session, "cache1@example.com")
        creds = self._creds(self._token_for(user))

        real_loader = depmod.get_user_by_id
        calls = 0

        async def counting(db, uid):
            nonlocal calls
            calls += 1
            return await real_loader(db, uid)

        with patch.object(depmod, "get_user_by_id", new=AsyncMock(side_effect=counting)):
            first = await depmod.get_current_user_cached(credentials=creds, db=db_session)
            second = await depmod.get_current_user_cached(credentials=creds, db=db_session)

        assert calls == 1
        assert (first.id, second.id) == (user.id, user.id)
        # Permission chain travels with the cached identity (no lazy IO later).
        assert "groups" not in sa_inspect(second).unloaded
        assert depmod._get_user_permissions(second) == depmod._get_user_permissions(first)

    @pytest.mark.asyncio
    async def test_revoked_token_rejected_despite_warm_cache(
        self, mock_settings, db_session
    ):
        from datetime import timedelta as _td
        from app.models import RevokedToken
        from app.auth import dependencies as depmod

        user = await self._real_user(db_session, "cache2@example.com")
        creds = self._creds(self._token_for(user, jti="rev-jti"))

        first = await depmod.get_current_user_cached(credentials=creds, db=db_session)
        assert first.id == user.id

        db_session.add(RevokedToken(
            jti="rev-jti", user_id=user.id,
            expires_at=utcnow() + _td(hours=1),
        ))
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await depmod.get_current_user_cached(credentials=creds, db=db_session)
        assert exc_info.value.status_code == 401

    @pytest.mark.asyncio
    async def test_deactivation_applies_after_cache_expiry(
        self, mock_settings, db_session, monkeypatch
    ):
        from sqlalchemy import select
        from app.models import User
        from app.auth import dependencies as depmod

        user = await self._real_user(db_session, "cache3@example.com")
        creds = self._creds(self._token_for(user))

        first = await depmod.get_current_user_cached(credentials=creds, db=db_session)
        assert first.is_active is True

        fresh = (await db_session.execute(
            select(User).where(User.id == user.id))).scalar_one()
        fresh.is_active = False
        await db_session.flush()

        # Accepted delay: still served from cache within the TTL.
        second = await depmod.get_current_user_cached(credentials=creds, db=db_session)
        assert second.is_active is True

        # Past the TTL the fresh (deactivated) row is enforced.
        monkeypatch.setattr(depmod, "CACHED_USER_TTL_SECONDS", 0)
        depmod.clear_cached_users()
        with pytest.raises(HTTPException) as exc_info:
            await depmod.get_current_user_cached(credentials=creds, db=db_session)
        assert exc_info.value.status_code == 403

    def test_cached_dep_never_guards_writes(self):
        """Guardrail: the stale-tolerant dependency may only guard GET routes.
        Writes must use the live get_current_user."""
        import ast
        import pathlib

        app_root = pathlib.Path(__file__).resolve().parent.parent / "app"
        offenders = []
        for path in sorted(app_root.rglob("*.py")):
            if "tests" in path.parts:
                continue
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                uses_cached = any(
                    isinstance(n, ast.Name) and n.id == "get_current_user_cached"
                    for n in ast.walk(node)
                )
                if not uses_cached:
                    continue
                methods = {
                    d.func.attr.lower()
                    for d in node.decorator_list
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                }
                if methods - {"get"}:
                    offenders.append(f"{path.relative_to(app_root)}:{node.name}{sorted(methods)}")
        assert not offenders, f"cached auth dep guards writes: {offenders}"


# ---------------------------------------------------------------------------
# require_superuser
# ---------------------------------------------------------------------------

class TestRequireSuperuser:
    @pytest.mark.asyncio
    async def test_superuser_passes(self):
        user = _make_user(is_superuser=True)
        result = await require_superuser(current_user=user)
        assert result.is_superuser is True

    @pytest.mark.asyncio
    async def test_non_superuser_raises_403(self):
        user = _make_user(is_superuser=False)
        with pytest.raises(HTTPException) as exc_info:
            await require_superuser(current_user=user)
        assert exc_info.value.status_code == 403
        assert "Superuser" in exc_info.value.detail


# ---------------------------------------------------------------------------
# RBAC helpers
# ---------------------------------------------------------------------------


def _make_permission(name: str):
    """Create a mock Permission object."""
    perm = MagicMock()
    perm.name = name
    return perm


def _make_role(name: str, permissions: list, requires_mfa: bool = False):
    """Create a mock Role object."""
    role = MagicMock()
    role.name = name
    role.permissions = [_make_permission(p) for p in permissions]
    role.requires_mfa = requires_mfa
    return role


def _make_group(name: str, roles: list):
    """Create a mock Group object."""
    group = MagicMock()
    group.name = name
    group.roles = roles
    return group


def _make_rbac_user(user_id=10, is_superuser=False, groups=None):
    """Create a mock user with RBAC groups."""
    user = _make_user(user_id=user_id, is_superuser=is_superuser)
    user.groups = groups or []
    return user


# ---------------------------------------------------------------------------
# Perm enum
# ---------------------------------------------------------------------------


class TestPermEnum:
    """Tests for the Perm StrEnum."""

    def test_perm_values_follow_resource_action_pattern(self):
        from app.auth.dependencies import Perm
        for perm in Perm:
            assert ":" in perm.value, f"Perm {perm.name} must use resource:action format"

    def test_perm_string_equality(self):
        from app.auth.dependencies import Perm
        assert Perm.BOTS_READ == "bots:read"
        assert Perm.ADMIN_USERS == "admin:users"

    def test_perm_has_expected_members(self):
        from app.auth.dependencies import Perm
        expected = {"BOTS_READ", "BOTS_WRITE", "BOTS_DELETE",
                    "ADMIN_USERS", "ADMIN_GROUPS", "ADMIN_ROLES",
                    "SETTINGS_READ", "SETTINGS_WRITE", "GAMES_PLAY"}
        for name in expected:
            assert hasattr(Perm, name), f"Perm missing member: {name}"


# ---------------------------------------------------------------------------
# _get_user_permissions
# ---------------------------------------------------------------------------


class TestGetUserPermissions:
    """Tests for _get_user_permissions helper."""

    def test_happy_path_trader_permissions(self):
        """Trader user should have all trader permissions."""
        from app.auth.dependencies import _get_user_permissions
        trader_role = _make_role("trader", ["bots:read", "bots:write", "positions:read"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        perms = _get_user_permissions(user)
        assert "bots:read" in perms
        assert "bots:write" in perms
        assert "positions:read" in perms

    def test_no_groups_returns_empty(self):
        """User with no groups should have no permissions."""
        from app.auth.dependencies import _get_user_permissions
        user = _make_rbac_user(groups=[])
        perms = _get_user_permissions(user)
        assert perms == set()

    def test_viewer_has_read_only(self):
        """Viewer should only have read permissions."""
        from app.auth.dependencies import _get_user_permissions
        viewer_role = _make_role("viewer", ["bots:read", "positions:read"])
        observer_group = _make_group("Observers", [viewer_role])
        user = _make_rbac_user(groups=[observer_group])
        perms = _get_user_permissions(user)
        assert "bots:read" in perms
        assert "bots:write" not in perms

    def test_multiple_groups_union_permissions(self):
        """User in multiple groups gets union of all permissions."""
        from app.auth.dependencies import _get_user_permissions
        role_a = _make_role("role_a", ["bots:read"])
        role_b = _make_role("role_b", ["settings:write"])
        group_a = _make_group("GroupA", [role_a])
        group_b = _make_group("GroupB", [role_b])
        user = _make_rbac_user(groups=[group_a, group_b])
        perms = _get_user_permissions(user)
        assert perms == {"bots:read", "settings:write"}

    def test_duplicate_permissions_deduplicated(self):
        """Same permission in multiple roles should appear only once."""
        from app.auth.dependencies import _get_user_permissions
        role_a = _make_role("role_a", ["bots:read", "bots:write"])
        role_b = _make_role("role_b", ["bots:read", "news:read"])
        group = _make_group("TestGroup", [role_a, role_b])
        user = _make_rbac_user(groups=[group])
        perms = _get_user_permissions(user)
        assert perms == {"bots:read", "bots:write", "news:read"}


# ---------------------------------------------------------------------------
# require_permission factory
# ---------------------------------------------------------------------------


class TestRequirePermission:
    """Tests for require_permission dependency factory."""

    @pytest.mark.asyncio
    async def test_superuser_bypasses_all_checks(self):
        """Superusers should bypass permission checks."""
        from app.auth.dependencies import require_permission, Perm
        user = _make_rbac_user(is_superuser=True)
        check_fn = require_permission(Perm.ADMIN_USERS)
        result = await check_fn(current_user=user)
        assert result == user

    @pytest.mark.asyncio
    async def test_user_with_permission_succeeds(self):
        """User with the required permission should pass."""
        from app.auth.dependencies import require_permission, Perm
        trader_role = _make_role("trader", ["bots:read", "bots:write"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        check_fn = require_permission(Perm.BOTS_READ)
        result = await check_fn(current_user=user)
        assert result == user

    @pytest.mark.asyncio
    async def test_user_without_permission_raises_403(self):
        """User missing the required permission should get 403."""
        from app.auth.dependencies import require_permission, Perm
        trader_role = _make_role("trader", ["bots:read", "bots:write"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        check_fn = require_permission(Perm.ADMIN_USERS)
        with pytest.raises(HTTPException) as exc_info:
            await check_fn(current_user=user)
        assert exc_info.value.status_code == 403
        assert "admin:users" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_multiple_permissions_all_required(self):
        """All specified permissions must be present."""
        from app.auth.dependencies import require_permission, Perm
        trader_role = _make_role("trader", ["bots:read", "bots:write"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        check_fn = require_permission(Perm.BOTS_READ, Perm.BOTS_WRITE)
        result = await check_fn(current_user=user)
        assert result == user

    @pytest.mark.asyncio
    async def test_multiple_permissions_one_missing_raises_403(self):
        """If any of the specified permissions is missing, 403."""
        from app.auth.dependencies import require_permission, Perm
        trader_role = _make_role("trader", ["bots:read", "bots:write"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        check_fn = require_permission(Perm.BOTS_READ, Perm.ADMIN_USERS)
        with pytest.raises(HTTPException) as exc_info:
            await check_fn(current_user=user)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_no_groups_user_raises_403(self):
        """User with no groups should be denied any permission."""
        from app.auth.dependencies import require_permission, Perm
        user = _make_rbac_user(groups=[])
        check_fn = require_permission(Perm.BOTS_READ)
        with pytest.raises(HTTPException) as exc_info:
            await check_fn(current_user=user)
        assert exc_info.value.status_code == 403


# ---------------------------------------------------------------------------
# require_role factory
# ---------------------------------------------------------------------------


class TestRequireRole:
    """Tests for require_role dependency factory."""

    @pytest.mark.asyncio
    async def test_superuser_bypasses_role_check(self):
        """Superusers bypass role checks."""
        from app.auth.dependencies import require_role
        user = _make_rbac_user(is_superuser=True)
        check_fn = require_role("admin")
        result = await check_fn(current_user=user)
        assert result == user

    @pytest.mark.asyncio
    async def test_user_with_role_succeeds(self):
        """User with the required role should pass."""
        from app.auth.dependencies import require_role
        trader_role = _make_role("trader", ["bots:read"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        check_fn = require_role("trader")
        result = await check_fn(current_user=user)
        assert result == user

    @pytest.mark.asyncio
    async def test_user_without_role_raises_403(self):
        """User without the required role should get 403."""
        from app.auth.dependencies import require_role
        trader_role = _make_role("trader", ["bots:read"])
        trader_group = _make_group("Traders", [trader_role])
        user = _make_rbac_user(groups=[trader_group])
        check_fn = require_role("admin")
        with pytest.raises(HTTPException) as exc_info:
            await check_fn(current_user=user)
        assert exc_info.value.status_code == 403
        assert "admin" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_no_groups_user_raises_403(self):
        """User with no groups has no roles."""
        from app.auth.dependencies import require_role
        user = _make_rbac_user(groups=[])
        check_fn = require_role("viewer")
        with pytest.raises(HTTPException) as exc_info:
            await check_fn(current_user=user)
        assert exc_info.value.status_code == 403
