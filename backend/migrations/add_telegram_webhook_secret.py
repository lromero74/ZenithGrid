"""
Add webhook_secret to system.telegram_settings.

Security fix: the Telegram command webhook (POST /api/telegram/webhook) was
matched by chat_id alone, which is not a secret (visible in forwarded messages,
t.me links, etc.) — anyone who learned a user's chat_id could spoof a Telegram
update and trigger /start or /stop against that user's live trading bots with
no proof the request came from Telegram. Command dispatch now additionally
requires an unguessable webhook_secret in the URL path
(POST /api/telegram/webhook/{webhook_secret}), minted by save_telegram_settings
when command dispatch is enabled. Existing rows get no secret (NULL), which
fails closed — command dispatch for those users is disabled until they re-save
their settings (regenerating a secret) and update their webhook URL with
Telegram.

Idempotent: skipped if the column already exists.
"""
import logging

from sqlalchemy import text

logger = logging.getLogger(__name__)

MIGRATION_NAME = "add_telegram_webhook_secret"


async def run_migration(db):
    """Add the webhook_secret column to system.telegram_settings."""
    try:
        await db.execute(text(
            "ALTER TABLE system.telegram_settings ADD COLUMN webhook_secret VARCHAR"
        ))
        logger.info("Added webhook_secret column to system.telegram_settings")
    except Exception as e:
        if "already exists" not in str(e).lower() and "duplicate" not in str(e).lower():
            raise
        logger.info("webhook_secret column already exists")
