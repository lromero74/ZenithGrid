"""
Tests for backend/app/services/coin_review_service.py

Covers:
- _parse_ai_response — JSON parsing with markdown handling
- call_ai_for_review — batched AI calls with mocked providers
- update_coin_statuses — database upsert logic
- run_weekly_review — full orchestration
- AI provider function dispatch
"""

import json
import pytest
from unittest.mock import AsyncMock, patch

from app.services.coin_review_service import (
    _parse_ai_response,
    call_ai_for_review,
    get_coinbase_client_from_db,
    update_coin_statuses,
    run_weekly_review,
    COIN_REVIEW_PROMPT,
)
from app.models import Account
from app.services.settings_service import VALID_AI_PROVIDERS, DEFAULT_AI_PROVIDER


class TestGetCoinbaseClientFromDbSelectsCredentialedAccount:
    """REGRESSION: the AI-review coin fetch built its Coinbase client from
    'the first active cex account ordered by is_default', which on prod
    picked one of many default-but-credential-less accounts and raised
    'No Coinbase account configured with valid credentials' (500 on the
    'AI Review' button). It must select an account that actually HAS
    credentials, even when that account is not the default."""

    @pytest.mark.asyncio
    async def test_picks_credentialed_account_over_default_without_credentials(
        self, db_session
    ):
        # Mirrors prod: several active default cex accounts with no creds...
        for i in range(3):
            db_session.add(Account(
                id=1000 + i, user_id=10, name=f"no-creds-default-{i}",
                type="cex", is_active=True, is_default=True,
                api_key_name=None, api_private_key=None,
            ))
        # ...and the ONE real account with creds, NOT default (sorts last).
        db_session.add(Account(
            id=2000, user_id=10, name="real-coinbase",
            type="cex", is_active=True, is_default=False,
            api_key_name="real-key", api_private_key="real-secret",
        ))
        await db_session.flush()

        class SM:
            def __call__(self):
                class Ctx:
                    async def __aenter__(self_):
                        return db_session

                    async def __aexit__(self_, *a):
                        return False
                return Ctx()

        captured = {}
        with patch("app.services.coin_review_service.is_encrypted", return_value=False), \
             patch("app.services.coin_review_service.create_exchange_client") as mock_create:
            mock_create.side_effect = lambda cfg: captured.setdefault("cfg", cfg)
            await get_coinbase_client_from_db(session_maker=SM())

        assert captured["cfg"].coinbase.key_name == "real-key"
        assert captured["cfg"].coinbase.private_key == "real-secret"


# ---------------------------------------------------------------------------
# _parse_ai_response
# ---------------------------------------------------------------------------


class TestParseAiResponse:
    """Tests for _parse_ai_response()"""

    def test_parse_plain_json(self):
        """Happy path: plain JSON is parsed correctly."""
        response = '{"BTC": {"category": "APPROVED", "reason": "Digital gold"}}'
        result = _parse_ai_response(response)

        assert "BTC" in result
        assert result["BTC"]["category"] == "APPROVED"
        assert result["BTC"]["reason"] == "Digital gold"

    def test_parse_markdown_code_block(self):
        """Edge case: JSON wrapped in markdown code block."""
        response = '```json\n{"ETH": {"category": "APPROVED", "reason": "DeFi king"}}\n```'
        result = _parse_ai_response(response)

        assert "ETH" in result
        assert result["ETH"]["category"] == "APPROVED"

    def test_parse_markdown_no_language(self):
        """Edge case: markdown code block without language tag."""
        response = '```\n{"SOL": {"category": "APPROVED", "reason": "Fast chain"}}\n```'
        result = _parse_ai_response(response)

        assert "SOL" in result

    def test_parse_with_whitespace(self):
        """Edge case: JSON with leading/trailing whitespace."""
        response = '  \n  {"ADA": {"category": "BORDERLINE", "reason": "Slow development"}}  \n  '
        result = _parse_ai_response(response)

        assert "ADA" in result
        assert result["ADA"]["category"] == "BORDERLINE"

    def test_parse_invalid_json_raises(self):
        """Failure: invalid JSON raises json.JSONDecodeError."""
        with pytest.raises(json.JSONDecodeError):
            _parse_ai_response("not valid json at all")

    def test_parse_multiple_coins(self):
        """Happy path: multiple coins in response."""
        response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "King"},
            "DOGE": {"category": "MEME", "reason": "Such wow"},
            "LUNA": {"category": "BLACKLISTED", "reason": "Collapsed"},
        })
        result = _parse_ai_response(response)
        assert len(result) == 3


# ---------------------------------------------------------------------------
# call_ai_for_review
# ---------------------------------------------------------------------------


class TestCallAiForReview:
    """Tests for call_ai_for_review()"""

    @pytest.mark.asyncio
    async def test_single_batch_claude(self):
        """Happy path: single batch of coins processed by Claude."""
        ai_response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
            "ETH": {"category": "APPROVED", "reason": "DeFi platform"},
        })

        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="claude",
        ):
            with patch(
                "app.services.coin_review_service._call_claude",
                new_callable=AsyncMock,
                return_value=ai_response,
            ) as mock_call:
                result = await call_ai_for_review(["BTC", "ETH"], batch_size=50)

        assert "BTC" in result
        assert "ETH" in result
        mock_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_multiple_batches(self):
        """Edge case: coins split into multiple batches."""
        batch1_response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "Gold"},
        })
        batch2_response = json.dumps({
            "ETH": {"category": "APPROVED", "reason": "DeFi"},
        })

        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="claude",
        ):
            with patch(
                "app.services.coin_review_service._call_claude",
                new_callable=AsyncMock,
                side_effect=[batch1_response, batch2_response],
            ) as mock_call:
                result = await call_ai_for_review(["BTC", "ETH"], batch_size=1)

        assert "BTC" in result
        assert "ETH" in result
        assert mock_call.await_count == 2

    @pytest.mark.asyncio
    async def test_unknown_provider_raises(self):
        """Failure: unknown AI provider raises ValueError."""
        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="notreal",
        ):
            with pytest.raises(ValueError, match="Unknown AI provider"):
                await call_ai_for_review(["BTC"])

    @pytest.mark.asyncio
    async def test_openai_provider(self):
        """Happy path: OpenAI provider is dispatched correctly."""
        ai_response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
        })

        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="openai",
        ):
            with patch(
                "app.services.coin_review_service._call_openai",
                new_callable=AsyncMock,
                return_value=ai_response,
            ) as mock_call:
                result = await call_ai_for_review(["BTC"], batch_size=50)

        assert "BTC" in result
        mock_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_gemini_provider(self):
        """Happy path: Gemini provider is dispatched correctly."""
        ai_response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
        })

        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="gemini",
        ):
            with patch(
                "app.services.coin_review_service._call_gemini",
                new_callable=AsyncMock,
                return_value=ai_response,
            ) as mock_call:
                result = await call_ai_for_review(["BTC"], batch_size=50)

        assert "BTC" in result
        mock_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_grok_provider(self):
        """Happy path: Grok provider is dispatched correctly."""
        ai_response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
        })

        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="grok",
        ):
            with patch(
                "app.services.coin_review_service._call_grok",
                new_callable=AsyncMock,
                return_value=ai_response,
            ) as mock_call:
                result = await call_ai_for_review(["BTC"], batch_size=50)

        assert "BTC" in result
        mock_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_muse_provider(self):
        """Happy path: Muse provider is dispatched correctly."""
        ai_response = json.dumps({
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
        })

        with patch(
            "app.services.coin_review_service.get_ai_review_provider_from_db",
            new_callable=AsyncMock,
            return_value="muse",
        ):
            with patch(
                "app.services.coin_review_service._call_muse",
                new_callable=AsyncMock,
                return_value=ai_response,
            ) as mock_call:
                result = await call_ai_for_review(["BTC"], batch_size=50)

        assert "BTC" in result
        mock_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_call_muse_uses_meta_endpoint_and_model(self, monkeypatch):
        """_call_muse targets Meta's OpenAI-compatible endpoint with the
        configured model (facts verified against Meta's Model API docs)."""
        from types import SimpleNamespace
        from app.services import coin_review_service as svc

        monkeypatch.setattr(svc.settings, "muse_api_key", "meta-key")
        monkeypatch.setattr(svc.settings, "muse_model", "muse-spark-1.2")

        captured = {}

        class _Completions:
            async def create(self, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
                    choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
                )

        class _Chat:
            completions = _Completions()

        class _Client:
            def __init__(self, **kwargs):
                captured["client_kwargs"] = kwargs
                self.chat = _Chat()

        with patch("openai.AsyncOpenAI", _Client):
            out = await svc._call_muse("hello")

        assert out == "{}"
        assert captured["client_kwargs"]["base_url"] == "https://api.meta.ai/v1"
        assert captured["client_kwargs"]["api_key"] == "meta-key"
        assert captured["model"] == "muse-spark-1.2"

    @pytest.mark.asyncio
    async def test_call_muse_without_key_raises(self, monkeypatch):
        from app.services import coin_review_service as svc
        monkeypatch.setattr(svc.settings, "muse_api_key", "")
        with pytest.raises(ValueError, match="MUSE_API_KEY"):
            await svc._call_muse("hello")


# ---------------------------------------------------------------------------
# update_coin_statuses
# ---------------------------------------------------------------------------


class TestUpdateCoinStatuses:
    """Tests for update_coin_statuses()"""

    @pytest.mark.asyncio
    async def test_adds_new_coins(self, db_session):
        """Happy path: new coins are added to blacklisted_coins."""
        analysis = {
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
            "DOGE": {"category": "MEME", "reason": "Such wow"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["added"] == 2
        assert stats["updated"] == 0
        assert stats["unchanged"] == 0

    @pytest.mark.asyncio
    async def test_updates_existing_coin(self, db_session):
        """Edge case: existing coin with different reason gets updated."""
        from app.models import BlacklistedCoin

        # Pre-add a coin
        existing = BlacklistedCoin(symbol="BTC", reason="[APPROVED] Old reason", user_id=None)
        db_session.add(existing)
        await db_session.flush()

        analysis = {
            "BTC": {"category": "APPROVED", "reason": "New reason"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["updated"] == 1

    @pytest.mark.asyncio
    async def test_unchanged_coin(self, db_session):
        """Edge case: existing coin with same reason is unchanged."""
        from app.models import BlacklistedCoin

        # Pre-add a coin with exact reason that would be generated
        existing = BlacklistedCoin(symbol="BTC", reason="[APPROVED] Digital gold", user_id=None)
        db_session.add(existing)
        await db_session.flush()

        analysis = {
            "BTC": {"category": "APPROVED", "reason": "Digital gold"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["unchanged"] == 1

    @pytest.mark.asyncio
    async def test_blacklisted_category_no_prefix(self, db_session):
        """Edge case: BLACKLISTED category has no prefix in reason."""
        analysis = {
            "LUNA": {"category": "BLACKLISTED", "reason": "Collapsed"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["added"] == 1

        # Verify the stored reason has no prefix
        from app.models import BlacklistedCoin
        from sqlalchemy import select
        result = await db_session.execute(
            select(BlacklistedCoin).where(BlacklistedCoin.symbol == "LUNA")
        )
        coin = result.scalars().first()
        assert coin.reason == "Collapsed"  # No prefix

    @pytest.mark.asyncio
    async def test_does_not_overwrite_blacklisted_coin(self, db_session):
        """REGRESSION: a manually-blacklisted coin must not be re-categorized
        by the AI review. OMNI was blacklisted, then the weekly review
        re-categorized it as APPROVED, overwriting the blacklist."""
        from app.models import BlacklistedCoin
        from sqlalchemy import select

        existing = BlacklistedCoin(
            symbol="OMNI", reason="[BLACKLISTED] Delisting announced", user_id=None
        )
        db_session.add(existing)
        await db_session.flush()

        # AI says OMNI is APPROVED — must not overwrite the blacklist
        analysis = {
            "OMNI": {"category": "APPROVED", "reason": "Omni Network, Ethereum scaling, active dev"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["unchanged"] == 1
        assert stats["updated"] == 0

        result = await db_session.execute(
            select(BlacklistedCoin).where(BlacklistedCoin.symbol == "OMNI")
        )
        coin = result.scalars().first()
        assert coin.reason == "[BLACKLISTED] Delisting announced"

    @pytest.mark.asyncio
    async def test_does_not_overwrite_delist_risk_coin(self, db_session):
        """DELIST_RISK-tagged coins are protected from the weekly review."""
        from app.models import BlacklistedCoin

        existing = BlacklistedCoin(
            symbol="PIRATE", reason="[DELIST_RISK] thin book (was QUESTIONABLE)", user_id=None
        )
        db_session.add(existing)
        await db_session.flush()

        analysis = {
            "PIRATE": {"category": "QUESTIONABLE", "reason": "Privacy coin, low adoption"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["unchanged"] == 1
        assert stats["updated"] == 0

    @pytest.mark.asyncio
    async def test_unknown_ai_category_fails_closed_to_blacklisted(self, db_session):
        """AI returns a category outside the known five → stored as BLACKLISTED
        (unprefixed, same shape as AI-BLACKLISTED), never as raw mystery text
        that downstream readers would mistake for a human note."""
        from app.models import BlacklistedCoin
        from sqlalchemy import select

        analysis = {"XYZ": {"category": "HOLD", "reason": "Model invented a label"}}

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["added"] == 1
        result = await db_session.execute(
            select(BlacklistedCoin).where(BlacklistedCoin.symbol == "XYZ")
        )
        coin = result.scalars().first()
        assert coin.reason == "Model invented a label"  # no mystery prefix

    @pytest.mark.asyncio
    async def test_legacy_lowercase_symbol_updates_in_place(self, db_session):
        """A legacy mixed-case global row is matched case-insensitively —
        no duplicate row, no unique-constraint blowup."""
        from app.models import BlacklistedCoin
        from sqlalchemy import select

        existing = BlacklistedCoin(symbol="btc", reason="[APPROVED] Old", user_id=None)
        db_session.add(existing)
        await db_session.flush()

        analysis = {"BTC": {"category": "APPROVED", "reason": "New"}}

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["updated"] == 1
        assert stats["added"] == 0
        rows = (await db_session.execute(
            select(BlacklistedCoin).where(BlacklistedCoin.user_id.is_(None))
        )).scalars().all()
        assert len([r for r in rows if r.symbol.upper() == "BTC"]) == 1

    @pytest.mark.asyncio
    async def test_does_not_overwrite_null_reason_blacklist(self, db_session):
        """REGRESSION: a coin blacklisted via the UI with no reason text
        stores reason=NULL. The guard must protect these too — not just
        coins with a '[BLACKLISTED]' prefix."""
        from app.models import BlacklistedCoin
        from sqlalchemy import select

        existing = BlacklistedCoin(symbol="SCAMCOIN", reason=None, user_id=None)
        db_session.add(existing)
        await db_session.flush()

        analysis = {
            "SCAMCOIN": {"category": "APPROVED", "reason": "Great project, strong fundamentals"},
        }

        def make_session():
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _ctx():
                yield db_session
            return _ctx()

        stats = await update_coin_statuses(analysis, session_maker=make_session)

        assert stats["unchanged"] == 1
        assert stats["updated"] == 0

        result = await db_session.execute(
            select(BlacklistedCoin).where(BlacklistedCoin.symbol == "SCAMCOIN")
        )
        coin = result.scalars().first()
        assert coin.reason is None


# ---------------------------------------------------------------------------
# run_weekly_review
# ---------------------------------------------------------------------------


class TestRunWeeklyReview:
    """Tests for run_weekly_review()"""

    @pytest.mark.asyncio
    async def test_successful_review(self):
        """Happy path: full review completes with status=success."""
        mock_coins = ["BTC", "ETH", "DOGE"]
        mock_analysis = {
            "BTC": {"category": "APPROVED", "reason": "King"},
            "ETH": {"category": "APPROVED", "reason": "DeFi"},
            "DOGE": {"category": "MEME", "reason": "Wow"},
        }
        mock_stats = {"added": 3, "updated": 0, "unchanged": 0}

        with patch(
            "app.services.coin_review_service.get_tracked_coins",
            new_callable=AsyncMock,
            return_value=mock_coins,
        ):
            with patch(
                "app.services.coin_review_service.call_ai_for_review",
                new_callable=AsyncMock,
                return_value=mock_analysis,
            ):
                with patch(
                    "app.services.coin_review_service.update_coin_statuses",
                    new_callable=AsyncMock,
                    return_value=mock_stats,
                ):
                    result = await run_weekly_review(standalone=False)

        assert result["status"] == "success"
        assert result["coins_analyzed"] == 3
        assert result["categories"]["APPROVED"] == 2
        assert result["categories"]["MEME"] == 1

    @pytest.mark.asyncio
    async def test_no_coins_found(self):
        """Edge case: no tracked coins returns error status."""
        with patch(
            "app.services.coin_review_service.get_tracked_coins",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await run_weekly_review(standalone=False)

        assert result["status"] == "error"
        assert "No tracked coins" in result["message"]

    @pytest.mark.asyncio
    async def test_exception_returns_error(self):
        """Failure: exception during review returns error status."""
        with patch(
            "app.services.coin_review_service.get_tracked_coins",
            new_callable=AsyncMock,
            side_effect=RuntimeError("API key missing"),
        ):
            result = await run_weekly_review(standalone=False)

        assert result["status"] == "error"
        assert "API key missing" in result["message"]

    @pytest.mark.asyncio
    async def test_standalone_mode_inits_db(self):
        """Edge case: standalone=True calls init_db."""
        mock_coins = ["BTC"]
        mock_analysis = {"BTC": {"category": "APPROVED", "reason": "King"}}
        mock_stats = {"added": 1, "updated": 0, "unchanged": 0}

        with patch(
            "app.services.coin_review_service.init_db",
            new_callable=AsyncMock,
        ) as mock_init:
            with patch(
                "app.services.coin_review_service.get_tracked_coins",
                new_callable=AsyncMock,
                return_value=mock_coins,
            ):
                with patch(
                    "app.services.coin_review_service.call_ai_for_review",
                    new_callable=AsyncMock,
                    return_value=mock_analysis,
                ):
                    with patch(
                        "app.services.coin_review_service.update_coin_statuses",
                        new_callable=AsyncMock,
                        return_value=mock_stats,
                    ):
                        result = await run_weekly_review(standalone=True)

        mock_init.assert_awaited_once()
        assert result["status"] == "success"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


class TestReviewCompletionRecord:
    """run_weekly_review durably records last success (time + AI) for the UI card."""

    def _sm(self, db_session):
        class _Ctx:
            async def __aenter__(self_):
                return db_session

            async def __aexit__(self_, *a):
                return False
        return _Ctx()

    @pytest.mark.asyncio
    async def test_success_records_timestamp_and_provider(self, db_session):
        """Happy path: success stores completion time + provider in Settings."""
        from sqlalchemy import select
        from app.models import Settings

        with patch(
            "app.services.coin_review_service.get_tracked_coins",
            new_callable=AsyncMock,
            return_value=["BTC"],
        ):
            with patch(
                "app.services.coin_review_service.call_ai_for_review",
                new_callable=AsyncMock,
                return_value={"BTC": {"category": "APPROVED", "reason": "King"}},
            ):
                with patch(
                    "app.services.coin_review_service.update_coin_statuses",
                    new_callable=AsyncMock,
                    return_value={"added": 1, "updated": 0, "unchanged": 0},
                ):
                    with patch(
                        "app.services.coin_review_service.get_ai_review_provider",
                        new_callable=AsyncMock,
                        return_value="grok",
                    ):
                        result = await run_weekly_review(
                            standalone=False, session_maker=lambda: self._sm(db_session))

        assert result["status"] == "success"
        rows = {r.key: r.value for r in (await db_session.execute(
            select(Settings).where(Settings.key.like("coin_review_last_%")))).scalars().all()}
        assert rows["coin_review_last_provider"] == "grok"
        assert rows["coin_review_last_completed_at"]  # ISO timestamp present

    @pytest.mark.asyncio
    async def test_failure_records_nothing(self, db_session):
        """Error runs leave no completion record (card shows prior or never)."""
        from sqlalchemy import select
        from app.models import Settings

        with patch(
            "app.services.coin_review_service.get_tracked_coins",
            new_callable=AsyncMock,
            side_effect=RuntimeError("boom"),
        ):
            result = await run_weekly_review(
                standalone=False, session_maker=lambda: self._sm(db_session))

        assert result["status"] == "error"
        rows = (await db_session.execute(
            select(Settings).where(Settings.key.like("coin_review_last_%")))).scalars().all()
        assert rows == []


class TestConstants:
    """Verify module-level constants."""

    def test_valid_providers(self):
        """Valid providers list matches expected providers."""
        assert "claude" in VALID_AI_PROVIDERS
        assert "openai" in VALID_AI_PROVIDERS
        assert "gemini" in VALID_AI_PROVIDERS
        assert "grok" in VALID_AI_PROVIDERS

    def test_default_provider_is_claude(self):
        """Default provider is Claude."""
        assert DEFAULT_AI_PROVIDER == "claude"

    def test_prompt_template_has_placeholder(self):
        """Prompt template has the coins_list placeholder."""
        assert "{coins_list}" in COIN_REVIEW_PROMPT
