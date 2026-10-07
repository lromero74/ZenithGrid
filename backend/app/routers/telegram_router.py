"""
Telegram Router

Endpoints for managing per-user Telegram notification settings
and receiving Telegram webhook updates (for bot commands).
"""

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import TelegramSettings, User
from app.auth.dependencies import get_current_user, require_permission, Perm
from app.services.telegram_service import (
    get_telegram_settings,
    save_telegram_settings,
    delete_telegram_settings,
    send_telegram_message,
    handle_telegram_command,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/telegram", tags=["telegram"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class TelegramSettingsUpdate(BaseModel):
    bot_token: str
    chat_id: str
    notify_order_filled: bool = True
    notify_position_opened: bool = True
    notify_position_closed: bool = True
    notify_bot_started: bool = True
    notify_bot_stopped: bool = True
    commands_enabled: bool = False


class TelegramSettingsResponse(BaseModel):
    """Settings for display only.

    ``bot_token`` (a live Telegram bot credential) and ``webhook_secret`` (the
    sole auth on the command webhook) are NEVER returned in plaintext, mirroring
    ``AICredentialResponse``: presence booleans plus a last-4 preview instead.
    """
    has_bot_token: bool  # True if a bot token is stored
    bot_token_preview: str  # Last 4 chars only, e.g. "...abc1234"
    has_webhook_secret: bool  # True if a webhook secret is stored
    webhook_secret_preview: str  # Last 4 chars only, e.g. "...abc1234"
    chat_id: str
    notify_order_filled: bool
    notify_position_opened: bool
    notify_position_closed: bool
    notify_bot_started: bool
    notify_bot_stopped: bool
    commands_enabled: bool


def _secret_preview(secret: Optional[str]) -> str:
    """Safe last-4 preview of a credential for display. Never returns the secret.

    Shares ``ai_credentials_router._api_key_preview`` semantics (same "...last4"
    shape) so both credential surfaces mask identically.
    """
    if not secret:
        return "..."
    return f"...{secret[-4:]}" if len(secret) > 4 else "..."


class TestNotificationRequest(BaseModel):
    bot_token: str
    chat_id: str


class TelegramWebhookUpdate(BaseModel):
    """Telegram webhook payload format (Update object)."""
    update_id: int
    message: Optional[Dict[str, Any]] = None
    callback_query: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# Settings CRUD
# ---------------------------------------------------------------------------

@router.get("/settings", response_model=Optional[TelegramSettingsResponse])
async def get_settings(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get the current user's Telegram notification settings."""
    settings = await get_telegram_settings(db, current_user.id)
    if not settings:
        return None
    return TelegramSettingsResponse(
        has_bot_token=bool(settings.bot_token),
        bot_token_preview=_secret_preview(settings.bot_token),
        has_webhook_secret=bool(settings.webhook_secret),
        webhook_secret_preview=_secret_preview(settings.webhook_secret),
        chat_id=settings.chat_id,
        notify_order_filled=settings.notify_order_filled,
        notify_position_opened=settings.notify_position_opened,
        notify_position_closed=settings.notify_position_closed,
        notify_bot_started=settings.notify_bot_started,
        notify_bot_stopped=settings.notify_bot_stopped,
        commands_enabled=settings.commands_enabled,
        webhook_secret=settings.webhook_secret,
    )


@router.put("/settings", response_model=TelegramSettingsResponse)
async def update_settings(
    update: TelegramSettingsUpdate,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
    db: AsyncSession = Depends(get_db),
):
    """Create or update Telegram notification settings."""
    settings = await save_telegram_settings(
        db, current_user.id,
        bot_token=update.bot_token,
        chat_id=update.chat_id,
        notify_order_filled=update.notify_order_filled,
        notify_position_opened=update.notify_position_opened,
        notify_position_closed=update.notify_position_closed,
        notify_bot_started=update.notify_bot_started,
        notify_bot_stopped=update.notify_bot_stopped,
        commands_enabled=update.commands_enabled,
    )
    return TelegramSettingsResponse(
        has_bot_token=bool(settings.bot_token),
        bot_token_preview=_secret_preview(settings.bot_token),
        has_webhook_secret=bool(settings.webhook_secret),
        webhook_secret_preview=_secret_preview(settings.webhook_secret),
        chat_id=settings.chat_id,
        notify_order_filled=settings.notify_order_filled,
        notify_position_opened=settings.notify_position_opened,
        notify_position_closed=settings.notify_position_closed,
        notify_bot_started=settings.notify_bot_started,
        notify_bot_stopped=settings.notify_bot_stopped,
        commands_enabled=settings.commands_enabled,
    )


@router.delete("/settings")
async def remove_settings(
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
    db: AsyncSession = Depends(get_db),
):
    """Delete Telegram notification settings."""
    deleted = await delete_telegram_settings(db, current_user.id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Telegram settings not found")
    return {"status": "deleted"}


# ---------------------------------------------------------------------------
# Test notification
# ---------------------------------------------------------------------------

@router.post("/test")
async def send_test_notification(
    request: TestNotificationRequest,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    """Send a test notification to verify the Telegram bot token and chat ID."""
    text = (
        "✅ <b>ZenithGrid Telegram Integration</b>\n"
        "Test notification successful! "
        "You will receive trade and bot notifications here."
    )
    success = await send_telegram_message(request.bot_token, request.chat_id, text)
    if not success:
        raise HTTPException(
            status_code=400,
            detail="Failed to send test message. Check your bot token and chat ID.",
        )
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Telegram webhook (for receiving commands)
# ---------------------------------------------------------------------------

@router.post("/webhook/{secret}")
async def telegram_webhook(
    secret: str,
    update: TelegramWebhookUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Receive Telegram webhook updates and process commands.

    Authenticated by the unguessable ``webhook_secret`` path segment that
    ``save_telegram_settings`` mints when the user enables command dispatch — the
    user configures Telegram's webhook URL as
    ``.../api/telegram/webhook/{webhook_secret}``. chat_id alone is NOT a valid
    credential here: it's visible in forwarded messages and t.me links, so
    matching on it alone would let anyone who learns a user's chat_id spoof
    /start and /stop commands against that user's live trading bots.
    """
    if not update.message:
        return {"status": "ignored"}

    message = update.message
    text = message.get("text", "")
    chat_id = str(message.get("chat", {}).get("id", ""))

    if not text.startswith("/"):
        return {"status": "ignored"}

    result = await db.execute(
        select(TelegramSettings).where(
            TelegramSettings.chat_id == chat_id,
            TelegramSettings.webhook_secret == secret,
            TelegramSettings.commands_enabled.is_(True),
        )
    )
    settings = result.scalars().first()
    if not settings:
        return {"status": "ignored"}

    response_text = await handle_telegram_command(
        settings.bot_token, settings.chat_id, text,
    )

    if response_text:
        await send_telegram_message(settings.bot_token, settings.chat_id, response_text)

    return {"status": "ok"}
