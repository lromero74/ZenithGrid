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


def hash_password(password: str) -> str:
    """Hash a password using bcrypt"""
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash"""
    return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))


async def get_user_by_email(db: AsyncSession, email: str) -> Optional[User]:
    """Get a user by email address.

    Emails are stored lowercased (registration/signup normalize on write), so
    the lookup lowercases defensively — a mixed-case input must find the user
    regardless of which caller supplied it.
    """
    query = select(User).where(User.email == email.lower())
    result = await db.execute(query)
    return result.scalar_one_or_none()
