"""
Authentication dependencies for routers.

Provides easy-to-use dependencies for protecting routes with authentication.
This module lives at the auth-utility layer (no router imports) so that
routers, services, strategies, and indicators can all import it without
creating circular dependencies.
"""

import logging
import time
from enum import StrEnum
from typing import Dict, Optional, Tuple

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from jose.exceptions import ExpiredSignatureError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import get_db
from app.models import Group, RevokedToken, Role, User
from app.utils.timeutil import utcfromtimestamp

logger = logging.getLogger(__name__)

# Security scheme - auto_error=False allows optional auth
security = HTTPBearer(auto_error=False)


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token (signature + expiry only)."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        return payload
    except JWTError as e:
        if isinstance(e, ExpiredSignatureError):
            # Routine: access tokens expire by design and the client silently
            # refreshes. Debug-level so it doesn't masquerade as a real error.
            logger.debug("JWT expired (client will refresh)")
        else:
            # Malformed / bad-signature token — unexpected, possibly malicious.
            logger.warning(f"JWT decode error: {e}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def check_token_revocation(payload: dict, db: AsyncSession) -> None:
    """
    Check if a token has been revoked. Raises 401 if revoked.

    Two revocation mechanisms:
    1. Individual JTI revocation (logout) — exact match in revoked_tokens table
    2. Bulk revocation (password change) — user.tokens_valid_after > token.iat
    """
    jti = payload.get("jti")
    if jti:
        result = await db.execute(
            select(RevokedToken.id).where(RevokedToken.jti == jti)
        )
        if result.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token has been revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )


async def get_user_by_id(db: AsyncSession, user_id: int) -> Optional[User]:
    """Get a user by ID with RBAC relationships eagerly loaded."""
    query = (
        select(User)
        .where(User.id == user_id)
        .options(
            selectinload(User.groups)
            .selectinload(Group.roles)
            .selectinload(Role.permissions)
        )
    )
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Require authentication - returns current user or raises 401.

    Usage:
        @router.get("/protected")
        async def protected_route(current_user: User = Depends(get_current_user)):
            ...
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    payload = decode_token(token)

    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check individual token revocation (JTI)
    await check_token_revocation(payload, db)

    user_id = int(payload.get("sub"))
    user = await get_user_by_id(db, user_id)

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )

    # Check bulk revocation (password change sets tokens_valid_after)
    iat = payload.get("iat")
    if user.tokens_valid_after and iat:
        token_issued = utcfromtimestamp(iat)
        if token_issued < user.tokens_valid_after:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired — please log in again",
                headers={"WWW-Authenticate": "Bearer"},
            )

    # Check active session if token has sid claim
    sid = payload.get("sid")
    if sid:
        from app.services.session_service import check_session_valid
        if not await check_session_valid(sid, db):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired — please log in again",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return user


# ---------------------------------------------------------------------------
# Cached read-only identity for hot GETs
# ---------------------------------------------------------------------------

#: Seconds a loaded identity may be reused. JTI revocation and sid session
#: checks run live on every request regardless; only the user+permissions load
#: is cached, so deactivation, password-change bulk revocation, and role edits
#: apply after this delay (accepted short enforcing delay). TTL-only on
#: purpose: uniform and predictable beats partial invalidation that fails open
#: unevenly.
CACHED_USER_TTL_SECONDS = 60.0

# user_id -> (expires_monotonic, detached User with groups/roles/permissions
# loaded). Detached on purpose: request code mutates current_user (password,
# preferences, display name) and must never write through a shared instance —
# the cached copy is reused read-only.
_cached_users: Dict[int, Tuple[float, User]] = {}


def clear_cached_users() -> None:
    """Drop all cached identities (tests force a fresh load this way)."""
    _cached_users.clear()


async def get_current_user_cached(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Read-only cached variant of get_current_user for hot GET endpoints.

    Identical contract, except the user+permissions load is reused for
    CACHED_USER_TTL_SECONDS. JTI revocation and sid session checks still run
    live on every request, so logout and session kill take effect immediately.

    READ-ONLY: the returned User is detached and shared — never mutate it
    (mutations would leak across requests and never persist). Writes must use
    get_current_user. Enforced by
    TestGetCurrentUserCached::test_cached_dep_never_guards_writes.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    payload = decode_token(token)

    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Live every request: logout must take effect immediately.
    await check_token_revocation(payload, db)

    user_id = int(payload.get("sub"))
    now = time.monotonic()
    cached = _cached_users.get(user_id)
    if cached is not None and cached[0] > now and isinstance(cached[1], User):
        user = cached[1]
    else:
        user = await get_user_by_id(db, user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is disabled",
            )

        # Check bulk revocation (password change sets tokens_valid_after)
        iat = payload.get("iat")
        if user.tokens_valid_after and iat:
            token_issued = utcfromtimestamp(iat)
            if token_issued < user.tokens_valid_after:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session expired — please log in again",
                    headers={"WWW-Authenticate": "Bearer"},
                )

        # Cache only real ORM instances; detach so later session commits can't
        # expire the shared copy. (Non-ORM doubles in unit tests skip caching.)
        if isinstance(user, User):
            db.expunge(user)
            _cached_users[user_id] = (now + CACHED_USER_TTL_SECONDS, user)

    # Live every request: killed sessions take effect immediately.
    sid = payload.get("sid")
    if sid:
        from app.services.session_service import check_session_valid
        if not await check_session_valid(sid, db):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired — please log in again",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return user


async def require_superuser(
    current_user: User = Depends(get_current_user),
) -> User:
    """
    Require superuser (admin) authentication.

    Usage:
        @router.post("/admin-only")
        async def admin_route(admin: User = Depends(require_superuser)):
            ...
    """
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superuser privileges required",
        )
    return current_user


# ---------------------------------------------------------------------------
# RBAC: Permission-based access control
# ---------------------------------------------------------------------------


class Perm(StrEnum):
    """Permission constants — prevents typos in route declarations."""
    BOTS_READ = "bots:read"
    BOTS_WRITE = "bots:write"
    BOTS_DELETE = "bots:delete"
    POSITIONS_READ = "positions:read"
    POSITIONS_WRITE = "positions:write"
    ORDERS_READ = "orders:read"
    ORDERS_WRITE = "orders:write"
    ACCOUNTS_READ = "accounts:read"
    ACCOUNTS_WRITE = "accounts:write"
    REPORTS_READ = "reports:read"
    REPORTS_WRITE = "reports:write"
    REPORTS_DELETE = "reports:delete"
    TEMPLATES_READ = "templates:read"
    TEMPLATES_WRITE = "templates:write"
    TEMPLATES_DELETE = "templates:delete"
    SETTINGS_READ = "settings:read"
    SETTINGS_WRITE = "settings:write"
    PREFERENCES_WRITE = "preferences:write"
    BLACKLIST_READ = "blacklist:read"
    BLACKLIST_WRITE = "blacklist:write"
    NEWS_READ = "news:read"
    NEWS_WRITE = "news:write"
    SYSTEM_MONITOR = "system:monitor"
    SYSTEM_RESTART = "system:restart"
    SYSTEM_SHUTDOWN = "system:shutdown"
    ADMIN_USERS = "admin:users"
    ADMIN_GROUPS = "admin:groups"
    ADMIN_ROLES = "admin:roles"
    ADMIN_PERMISSIONS = "admin:permissions"
    GAMES_PLAY = "games:play"
    GAMES_MULTIPLAYER = "games:multiplayer"
    SOCIAL_CHAT = "social:chat"


def _get_user_permissions(user: User) -> set[str]:
    """Resolve permissions via User -> Groups -> Roles -> Permissions chain."""
    perms = set()
    for group in user.groups:
        for role in group.roles:
            for perm in role.permissions:
                perms.add(perm.name)
    return perms


def require_permission(*permissions: Perm):
    """
    Dependency factory: requires the user to have ALL specified permissions.

    Superusers bypass all permission checks (backward compat).

    Usage:
        @router.post("/bots")
        async def create_bot(user: User = Depends(require_permission(Perm.BOTS_WRITE))):
    """
    async def _check(current_user: User = Depends(get_current_user)) -> User:
        if current_user.is_superuser:
            return current_user
        user_perms = _get_user_permissions(current_user)
        for perm in permissions:
            if perm not in user_perms:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Permission required: {perm}",
                )
        return current_user
    return _check


# ---------------------------------------------------------------------------
# Account-scoped RBAC: role-based access for shared accounts
# ---------------------------------------------------------------------------

# Maps account-level membership roles to the Perm constants they grant.
# Ownership (account.user_id == user.id) bypasses this map entirely — full access.
ACCOUNT_ROLE_PERMISSIONS: dict[str, set[str]] = {
    "manager": {
        Perm.ACCOUNTS_READ,
        Perm.BOTS_READ, Perm.BOTS_WRITE,
        Perm.POSITIONS_READ, Perm.POSITIONS_WRITE,
        Perm.ORDERS_READ, Perm.ORDERS_WRITE,
        Perm.REPORTS_READ,
        Perm.TEMPLATES_READ,
    },
    "shadow": {
        Perm.ACCOUNTS_READ,
        Perm.BOTS_READ,
        Perm.POSITIONS_READ,
        Perm.ORDERS_READ,
        Perm.REPORTS_READ,
    },
}

_ROLE_ORDER = {"shadow": 0, "manager": 1, "owner": 2}


async def get_account_role(
    account_id: int,
    current_user: User,
    db: AsyncSession,
) -> Optional[str]:
    """
    Return the effective role string for current_user on account_id.

    Returns:
        'owner'    — account.user_id == current_user.id
        'manager'  — active, non-expired membership with role='manager'
        'shadow'   — active, non-expired membership with role='shadow'
        None       — no access (account not found or user has no membership)
    """
    from app.models import Account
    from app.models.sharing import AccountMembership

    # Fast path: check ownership
    result = await db.execute(
        select(Account.user_id).where(Account.id == account_id)
    )
    owner_id = result.scalar_one_or_none()
    if owner_id is None:
        return None  # Account doesn't exist
    if owner_id == current_user.id:
        return "owner"

    # Superusers have owner-level access to all accounts (mirrors require_permission bypass)
    if current_user.is_superuser:
        return "owner"

    # Check for an active membership
    result = await db.execute(
        select(AccountMembership).where(
            AccountMembership.account_id == account_id,
            AccountMembership.user_id == current_user.id,
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        return None
    if membership.is_expired:
        return None
    return membership.role


def require_account_access(min_role: str = "shadow"):
    """
    Dependency factory: require at least `min_role` on the target account.

    Role hierarchy (lowest to highest): shadow < manager < owner

    The injected value is the user's actual role string ('owner', 'manager', or 'shadow').
    Raises 404 if account does not exist (or user has no access), 403 if role insufficient.

    Usage:
        @router.delete("/{account_id}/sharing/members/{uid}")
        async def remove_member(
            account_id: int,
            uid: int,
            role: str = Depends(require_account_access("shadow")),
            current_user: User = Depends(get_current_user),
            ...
        ):
    """
    async def _check(
        account_id: int,
        current_user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ) -> str:
        role = await get_account_role(account_id, current_user, db)
        if role is None:
            raise HTTPException(status_code=404, detail="Account not found")
        if _ROLE_ORDER.get(role, -1) < _ROLE_ORDER.get(min_role, 0):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient account access",
            )
        return role

    return _check


def require_role(role_name: str):
    """
    Dependency factory: requires the user to have a specific role (via any group).

    Superusers bypass all role checks (backward compat).
    """
    async def _check(current_user: User = Depends(get_current_user)) -> User:
        if current_user.is_superuser:
            return current_user
        user_roles = {role.name for group in current_user.groups for role in group.roles}
        if role_name not in user_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role required: {role_name}",
            )
        return current_user
    return _check
