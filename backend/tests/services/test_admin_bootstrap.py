"""Tests for backend/app/services/admin_bootstrap.py

The single source of truth for creating a superuser account, used by both
the git-clone installer (setup.py) and the compiled-binary CLI mode
(`zenithgrid --create-admin`) — replaces setup.py's previous raw-sqlite3 +
venv-subprocess-bcrypt implementation, which only worked against SQLite.
"""

import bcrypt
import pytest
from sqlalchemy import select

from app.models import User
from app.services.admin_bootstrap import AdminUserExistsError, create_admin_user


class TestCreateAdminUser:
    async def test_happy_path_creates_superuser(self, db_session):
        user = await create_admin_user(
            db_session, email="admin@example.com", password="hunter2pass", display_name="Admin"
        )

        assert user.id is not None
        assert user.email == "admin@example.com"
        assert user.is_superuser is True
        assert user.is_active is True
        assert user.email_verified is True
        assert user.display_name == "Admin"

    async def test_password_is_bcrypt_hashed_and_verifiable(self, db_session):
        """The created user must be able to log in via the app's normal
        verify_password() -- i.e. use the exact same hashing scheme."""
        user = await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")

        assert bcrypt.checkpw(b"hunter2pass", user.hashed_password.encode("utf-8"))

    async def test_email_is_lowercased(self, db_session):
        user = await create_admin_user(db_session, email="Admin@Example.COM", password="hunter2pass")

        assert user.email == "admin@example.com"

    async def test_duplicate_email_raises(self, db_session):
        await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")

        with pytest.raises(AdminUserExistsError):
            await create_admin_user(db_session, email="admin@example.com", password="different")

    async def test_duplicate_email_is_case_insensitive(self, db_session):
        await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")

        with pytest.raises(AdminUserExistsError):
            await create_admin_user(db_session, email="Admin@Example.com", password="different")

    async def test_only_one_row_persisted(self, db_session):
        await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")

        result = await db_session.execute(select(User).where(User.email == "admin@example.com"))
        assert len(result.scalars().all()) == 1


class TestCreateAdminUserIdempotentRerun:
    """if_exists='return_existing' -- used when the installer wizard is
    rerun (e.g. after a crash) with the same admin email. Shared by both
    setup.py's git-clone install path and main.py's --create-admin CLI mode
    so a rerun behaves identically either way."""

    async def test_returns_existing_user_instead_of_raising(self, db_session):
        created = await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")

        returned = await create_admin_user(
            db_session, email="admin@example.com", password="irrelevant", if_exists="return_existing"
        )

        assert returned.id == created.id

    async def test_marks_unverified_existing_user_verified(self, db_session):
        user = User(
            email="admin@example.com", hashed_password="x", is_active=True, is_superuser=True,
            email_verified=False,
        )
        db_session.add(user)
        await db_session.commit()

        returned = await create_admin_user(
            db_session, email="admin@example.com", password="irrelevant", if_exists="return_existing"
        )

        assert returned.email_verified is True
        assert returned.email_verified_at is not None
        assert returned.mfa_email_enabled is False

    async def test_does_not_touch_already_verified_user(self, db_session):
        created = await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")
        original_verified_at = created.email_verified_at

        returned = await create_admin_user(
            db_session, email="admin@example.com", password="irrelevant", if_exists="return_existing"
        )

        assert returned.email_verified_at == original_verified_at

    async def test_does_not_change_password_of_existing_user(self, db_session):
        created = await create_admin_user(db_session, email="admin@example.com", password="hunter2pass")
        original_hash = created.hashed_password

        returned = await create_admin_user(
            db_session, email="admin@example.com", password="a-totally-different-password",
            if_exists="return_existing",
        )

        assert returned.hashed_password == original_hash
