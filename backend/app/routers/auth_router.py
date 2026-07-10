"""
Authentication API routes - aggregator

Combines all auth sub-routers into the /api/auth prefix.
"""

from fastapi import APIRouter

from app.auth_routers.auth_core_router import router as core_router
from app.auth_routers.email_verify_router import router as email_router
from app.auth_routers.password_router import router as password_router
from app.auth_routers.mfa_totp_router import router as mfa_totp_router
from app.auth_routers.mfa_email_router import router as mfa_email_router
from app.auth_routers.device_trust_router import router as device_router
from app.auth_routers.preferences_router import router as preferences_router

router = APIRouter(prefix="/api/auth", tags=["auth"])
router.include_router(core_router)
router.include_router(email_router)
router.include_router(password_router)
router.include_router(mfa_totp_router)
router.include_router(mfa_email_router)
router.include_router(device_router)
router.include_router(preferences_router)
