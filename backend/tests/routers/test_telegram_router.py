"""
Tests for backend/app/routers/telegram_router.py

Covers the settings CRUD auth boundary (each user sees/touches only their own
settings) and the unauthenticated /webhook dispatch/ignore paths.
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.models import TelegramSettings, User
from app.routers.telegram_router import (
    TelegramSettingsUpdate,
    TelegramWebhookUpdate,
    get_settings,
    remove_settings,
    telegram_webhook,
    update_settings,
)


# =============================================================================
# Helpers
# =============================================================================


async def _make_user(db_session, email="tg-router@example.com"):
    user = User(
        email=email,
        hashed_password="hashed",
        is_active=True,
        is_superuser=False,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()
    return user


WEBHOOK_SECRET = "test-webhook-secret-abc123"


async def _make_settings(db_session, user, **kwargs):
    defaults = dict(
        user_id=user.id,
        bot_token="123456:ABC-DEF",
        chat_id="987654321",
        notify_order_filled=True,
        notify_position_opened=True,
        notify_position_closed=True,
        notify_bot_started=True,
        notify_bot_stopped=True,
        commands_enabled=True,
        webhook_secret=WEBHOOK_SECRET,
    )
    defaults.update(kwargs)
    settings = TelegramSettings(
        created_at=utcnow(),
        updated_at=utcnow(),
        **defaults,
    )
    db_session.add(settings)
    await db_session.flush()
    return settings


def _update_payload(**overrides):
    payload = dict(
        bot_token="999999:NEW-TOKEN",
        chat_id="111222333",
        commands_enabled=True,
    )
    payload.update(overrides)
    return TelegramSettingsUpdate(**payload)


# =============================================================================
# Settings CRUD auth boundary
# =============================================================================


class TestTelegramSettingsCrud:
    """GET/PUT/DELETE /settings must be scoped to the calling user."""

    @pytest.mark.asyncio
    async def test_get_settings_none_when_unset(self, db_session):
        """Happy path: no settings yet returns None."""
        user = await _make_user(db_session)
        result = await get_settings(current_user=user, db=db_session)
        assert result is None

    @pytest.mark.asyncio
    async def test_get_settings_returns_own(self, db_session):
        """Happy path: returns the caller's saved settings."""
        user = await _make_user(db_session)
        await _make_settings(db_session, user)

        result = await get_settings(current_user=user, db=db_session)
        assert result is not None
        # The token is stored correctly but only surfaced as presence + preview.
        assert result.has_bot_token is True
        assert result.bot_token_preview == "...-DEF"
        assert result.chat_id == "987654321"

        from sqlalchemy import select
        row = (await db_session.execute(
            select(TelegramSettings).where(TelegramSettings.user_id == user.id)
        )).scalars().first()
        assert row.bot_token == "123456:ABC-DEF"  # stored intact, not returned

    @pytest.mark.asyncio
    async def test_get_settings_does_not_leak_other_users(self, db_session):
        """Security: user B cannot read user A's bot token / chat id."""
        owner = await _make_user(db_session, email="tg-owner@example.com")
        other = await _make_user(db_session, email="tg-other@example.com")
        await _make_settings(db_session, owner)

        result = await get_settings(current_user=other, db=db_session)
        assert result is None

    @pytest.mark.asyncio
    async def test_update_settings_creates_for_caller_only(self, db_session):
        """Happy path: PUT creates settings tied to the calling user."""
        user = await _make_user(db_session)

        result = await update_settings(
            update=_update_payload(), current_user=user, db=db_session
        )
        assert result.has_bot_token is True
        assert result.bot_token_preview == "...OKEN"

        from sqlalchemy import select
        rows = (await db_session.execute(select(TelegramSettings))).scalars().all()
        assert len(rows) == 1
        assert rows[0].user_id == user.id
        assert rows[0].bot_token == "999999:NEW-TOKEN"  # stored intact, not returned

    @pytest.mark.asyncio
    async def test_update_settings_does_not_touch_other_users(self, db_session):
        """Security: user B's PUT must not overwrite user A's settings."""
        owner = await _make_user(db_session, email="tg-owner2@example.com")
        other = await _make_user(db_session, email="tg-other2@example.com")
        await _make_settings(db_session, owner)

        await update_settings(
            update=_update_payload(), current_user=other, db=db_session
        )

        from sqlalchemy import select
        owner_row = (await db_session.execute(
            select(TelegramSettings).where(TelegramSettings.user_id == owner.id)
        )).scalars().first()
        assert owner_row.bot_token == "123456:ABC-DEF"  # unchanged

    @pytest.mark.asyncio
    async def test_delete_settings_404_when_unset(self, db_session):
        """Failure: DELETE with no settings raises 404."""
        user = await _make_user(db_session)
        with pytest.raises(HTTPException) as exc_info:
            await remove_settings(current_user=user, db=db_session)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_settings_cannot_delete_other_users(self, db_session):
        """Security: user B's DELETE 404s and leaves user A's settings intact."""
        owner = await _make_user(db_session, email="tg-owner3@example.com")
        other = await _make_user(db_session, email="tg-other3@example.com")
        await _make_settings(db_session, owner)

        with pytest.raises(HTTPException) as exc_info:
            await remove_settings(current_user=other, db=db_session)
        assert exc_info.value.status_code == 404

        from sqlalchemy import select
        owner_row = (await db_session.execute(
            select(TelegramSettings).where(TelegramSettings.user_id == owner.id)
        )).scalars().first()
        assert owner_row is not None


# =============================================================================
# Secret redaction — the response must never carry plaintext credentials
# =============================================================================


LIVE_BOT_TOKEN = "123456789:AAHsuperSecretBotTokenValue1234567890"
LIVE_WEBHOOK_SECRET = "live-webhook-secret-ZZZ999"


class TestTelegramSecretsAreNeverDisclosed:
    """Security: bot_token and webhook_secret are live credentials and must never
    appear in a serialized /settings response (GET or PUT)."""

    @pytest.mark.asyncio
    async def test_get_settings_never_returns_plaintext_secrets(self, db_session):
        user = await _make_user(db_session)
        await _make_settings(
            db_session,
            user,
            bot_token=LIVE_BOT_TOKEN,
            webhook_secret=LIVE_WEBHOOK_SECRET,
        )

        result = await get_settings(current_user=user, db=db_session)
        assert result is not None
        body = result.model_dump_json()

        assert LIVE_BOT_TOKEN not in body
        assert LIVE_WEBHOOK_SECRET not in body
        assert "AAHsuperSecretBotTokenValue" not in body
        assert "live-webhook-secret" not in body

    @pytest.mark.asyncio
    async def test_get_settings_exposes_presence_flags_and_preview_only(
        self, db_session
    ):
        user = await _make_user(db_session)
        await _make_settings(
            db_session,
            user,
            bot_token=LIVE_BOT_TOKEN,
            webhook_secret=LIVE_WEBHOOK_SECRET,
        )

        result = await get_settings(current_user=user, db=db_session)
        assert result is not None

        assert result.has_bot_token is True
        assert result.bot_token_preview == "...7890"
        assert result.has_webhook_secret is True
        assert result.webhook_secret_preview == "...Z999"

        # The raw secret fields must be gone from the model entirely.
        assert "bot_token" not in result.model_dump()
        assert "webhook_secret" not in result.model_dump()

    @pytest.mark.asyncio
    async def test_update_settings_never_echoes_plaintext_secrets(self, db_session):
        user = await _make_user(db_session)

        result = await update_settings(
            update=_update_payload(bot_token=LIVE_BOT_TOKEN),
            current_user=user,
            db=db_session,
        )
        body = result.model_dump_json()

        assert LIVE_BOT_TOKEN not in body
        assert result.has_bot_token is True
        assert result.bot_token_preview == "...7890"

    @pytest.mark.asyncio
    async def test_absent_secret_reports_false_and_empty_preview(self, db_session):
        """Edge: commands disabled with no minted secret -> has_webhook_secret False."""
        user = await _make_user(db_session)
        await _make_settings(
            db_session, user, commands_enabled=False, webhook_secret=None
        )

        result = await get_settings(current_user=user, db=db_session)
        assert result is not None
        assert result.has_webhook_secret is False
        assert result.webhook_secret_preview == "..."


# =============================================================================
# Webhook (authenticated by the unguessable webhook_secret path segment)
# =============================================================================


class TestTelegramWebhook:
    """POST /webhook/{secret} dispatch and ignore paths."""

    @pytest.mark.asyncio
    async def test_webhook_ignores_update_without_message(self, db_session):
        result = await telegram_webhook(
            secret=WEBHOOK_SECRET, update=TelegramWebhookUpdate(update_id=1), db=db_session
        )
        assert result == {"status": "ignored"}

    @pytest.mark.asyncio
    async def test_webhook_ignores_non_command_text(self, db_session):
        user = await _make_user(db_session)
        await _make_settings(db_session, user)

        result = await telegram_webhook(
            secret=WEBHOOK_SECRET,
            update=TelegramWebhookUpdate(
                update_id=2,
                message={"text": "hello there", "chat": {"id": 987654321}},
            ),
            db=db_session,
        )
        assert result == {"status": "ignored"}

    @pytest.mark.asyncio
    async def test_webhook_ignores_unknown_chat_id(self, db_session):
        """Security: a command from an unregistered chat is dropped, not dispatched."""
        user = await _make_user(db_session)
        await _make_settings(db_session, user)

        with patch(
            "app.routers.telegram_router.handle_telegram_command",
            new_callable=AsyncMock,
        ) as mock_handle:
            result = await telegram_webhook(
                secret=WEBHOOK_SECRET,
                update=TelegramWebhookUpdate(
                    update_id=3,
                    message={"text": "/status", "chat": {"id": 555000555}},
                ),
                db=db_session,
            )
        assert result == {"status": "ignored"}
        mock_handle.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_webhook_ignores_wrong_secret(self, db_session):
        """Security: a correct chat_id with the wrong (or guessed) secret is dropped —
        chat_id alone must never be sufficient to dispatch a command."""
        user = await _make_user(db_session)
        await _make_settings(db_session, user)

        with patch(
            "app.routers.telegram_router.handle_telegram_command",
            new_callable=AsyncMock,
        ) as mock_handle:
            result = await telegram_webhook(
                secret="attacker-guessed-secret",
                update=TelegramWebhookUpdate(
                    update_id=7,
                    message={"text": "/stop mybot", "chat": {"id": 987654321}},
                ),
                db=db_session,
            )
        assert result == {"status": "ignored"}
        mock_handle.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_webhook_ignores_when_commands_disabled(self, db_session):
        """Security: commands_enabled=False means no dispatch even for a known chat."""
        user = await _make_user(db_session)
        await _make_settings(db_session, user, commands_enabled=False)

        with patch(
            "app.routers.telegram_router.handle_telegram_command",
            new_callable=AsyncMock,
        ) as mock_handle:
            result = await telegram_webhook(
                secret=WEBHOOK_SECRET,
                update=TelegramWebhookUpdate(
                    update_id=4,
                    message={"text": "/status", "chat": {"id": 987654321}},
                ),
                db=db_session,
            )
        assert result == {"status": "ignored"}
        mock_handle.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_webhook_dispatches_command_and_replies(self, db_session):
        """Happy path: known chat + correct secret with commands enabled dispatches
        and replies."""
        user = await _make_user(db_session)
        await _make_settings(db_session, user)

        with (
            patch(
                "app.routers.telegram_router.handle_telegram_command",
                new_callable=AsyncMock,
                return_value="🤖 Bots: 0",
            ) as mock_handle,
            patch(
                "app.routers.telegram_router.send_telegram_message",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_send,
        ):
            result = await telegram_webhook(
                secret=WEBHOOK_SECRET,
                update=TelegramWebhookUpdate(
                    update_id=5,
                    message={"text": "/status", "chat": {"id": 987654321}},
                ),
                db=db_session,
            )
        assert result == {"status": "ok"}
        mock_handle.assert_awaited_once_with("123456:ABC-DEF", "987654321", "/status")
        mock_send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_webhook_no_reply_when_command_unrecognized(self, db_session):
        """Edge: handler returning None (unknown command) sends nothing."""
        user = await _make_user(db_session)
        await _make_settings(db_session, user)

        with (
            patch(
                "app.routers.telegram_router.handle_telegram_command",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "app.routers.telegram_router.send_telegram_message",
                new_callable=AsyncMock,
            ) as mock_send,
        ):
            result = await telegram_webhook(
                secret=WEBHOOK_SECRET,
                update=TelegramWebhookUpdate(
                    update_id=6,
                    message={"text": "/bogus", "chat": {"id": 987654321}},
                ),
                db=db_session,
            )
        assert result == {"status": "ok"}
        mock_send.assert_not_awaited()
