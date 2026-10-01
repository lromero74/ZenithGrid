"""Seeded tokens must outlive a slow full-suite run.

test_social mints tokens at collection time; a full run under load takes more
than the 30-minute production access-token lifetime, so late tests failed with
"Expired token" (21 spurious failures, 2026-10-01).
"""

from jose import jwt

import seed
from app.config import settings


def test_seeded_access_tokens_live_at_least_six_hours():
    claims = jwt.decode(
        seed.token(seed.USER_ID), settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
    )
    assert claims["exp"] - claims["iat"] >= 6 * 3600


def test_seeding_does_not_leak_into_production_expiry():
    before = settings.jwt_access_token_expire_minutes
    seed.token(seed.USER_ID)
    assert settings.jwt_access_token_expire_minutes == before
