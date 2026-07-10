"""Create the initial superuser account for a fresh install.

Single source of truth for both install paths: the git-clone installer
(setup.py, via a venv-subprocess call) and the compiled-binary CLI mode
(`zenithgrid --create-admin`, in-process). Previously setup.py duplicated
this with raw sqlite3 + a separate bcrypt-hashing subprocess, which only
worked against SQLite and never against a Postgres-backed install.
"""

from app.services.auth_helpers import get_user_by_email, hash_password
from app.models import User
from app.utils.timeutil import utcnow
from sqlalchemy.ext.asyncio import AsyncSession


class AdminUserExistsError(Exception):
    """Raised when the requested admin email is already registered."""


async def create_admin_user(
    db: AsyncSession, email: str, password: str, display_name: str = None,
    *, if_exists: str = "raise",
) -> User:
    """if_exists: "raise" (default) rejects an already-registered email, or
    "return_existing" -- for a rerun of the installer wizard with the same
    admin email (e.g. after a crash) -- marks an unverified existing user
    email-verified for local setup and returns it, without touching their
    password."""
    email = email.lower()

    existing = await get_user_by_email(db, email)
    if existing:
        if if_exists != "return_existing":
            raise AdminUserExistsError(f"User {email} already exists")
        if not existing.email_verified:
            existing.email_verified = True
            existing.email_verified_at = utcnow()
            existing.mfa_email_enabled = False
            existing.updated_at = utcnow()
            await db.commit()
            await db.refresh(existing)
        return existing

    user = User(
        email=email,
        hashed_password=hash_password(password),
        display_name=display_name,
        is_active=True,
        is_superuser=True,
        email_verified=True,
        email_verified_at=utcnow(),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user
