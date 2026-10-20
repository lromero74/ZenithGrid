"""
Shared authentication helpers — services layer.

Password hashing/verification and user lookup by email. Lives in services
(not app/auth_routers/) so service-layer code like admin_bootstrap can use
it without importing upward into the routers layer.
"""

from typing import Optional

import bcrypt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User


BCRYPT_MAX_BYTES = 72


def _bcrypt_secret(password: str) -> bytes:
    """UTF-8 bytes of the password, cut to bcrypt's 72-byte limit.

    bcrypt itself only ever used the first 72 bytes; bcrypt >= 5 raises
    ValueError instead of silently truncating. Truncating here keeps existing
    hashes verifying and long passwords working exactly as before.
    """
    return password.encode('utf-8')[:BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    """Hash a password using bcrypt"""
    return bcrypt.hashpw(_bcrypt_secret(password), bcrypt.gensalt()).decode('utf-8')


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash"""
    return bcrypt.checkpw(_bcrypt_secret(plain_password), hashed_password.encode('utf-8'))


async def get_user_by_email(db: AsyncSession, email: str) -> Optional[User]:
    """Get a user by email address.

    Emails are stored lowercased (registration/signup normalize on write), so
    the lookup lowercases defensively — a mixed-case input must find the user
    regardless of which caller supplied it.
    """
    query = select(User).where(User.email == email.lower())
    result = await db.execute(query)
    return result.scalar_one_or_none()
