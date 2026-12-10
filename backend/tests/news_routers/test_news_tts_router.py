"""
Tests for backend/app/news_routers/news_tts_router.py

Covers TTS endpoints: _generate_tts, _get_or_create_tts, text_to_speech_with_sync,
serve_tts_audio, voice subscriptions, TTS voices, history, and prepare_tts.
"""

import asyncio
import threading
import pytest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from app.models import (
    User, UserVoiceSubscription,
)


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def test_user(db_session):
    user = User(
        id=1, email="test@test.com",
        hashed_password="hashed", is_active=True, is_superuser=False,
    )
    db_session.add(user)
    await db_session.flush()
    return user


# =============================================================================
# _generate_tts helper
# =============================================================================


class TestGenerateTTS:
    """Tests for _generate_tts helper function."""

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.edge_tts")
    async def test_generate_tts_returns_audio_and_words(self, mock_edge):
        """Happy path: generates audio bytes and word boundaries."""
        mock_communicate = MagicMock()

        async def fake_stream():
            yield {"type": "audio", "data": b"audio1"}
            yield {
                "type": "WordBoundary", "text": "Hello",
                "offset": 5000000, "duration": 2000000,
            }
            yield {"type": "audio", "data": b"audio2"}

        mock_communicate.stream = fake_stream
        mock_edge.Communicate.return_value = mock_communicate

        from app.news_routers.news_tts_router import _generate_tts
        audio, words, engine = await _generate_tts(
            "Hello world", "en-US-AriaNeural", "+0%",
        )
        assert audio == b"audio1audio2"
        assert len(words) == 1
        assert words[0]["text"] == "Hello"
        assert engine == "edge"

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.edge_tts")
    async def test_generate_tts_disconnect_cancels(self, mock_edge):
        """Edge case: client disconnect cancels generation."""
        mock_communicate = MagicMock()
        chunk_count = 0

        async def fake_stream():
            nonlocal chunk_count
            for i in range(25):
                chunk_count += 1
                yield {"type": "audio", "data": b"x"}

        mock_communicate.stream = fake_stream
        mock_edge.Communicate.return_value = mock_communicate

        async def _check_disconnect():
            return True  # Always disconnected

        from app.news_routers.news_tts_router import _generate_tts
        with pytest.raises(asyncio.CancelledError):
            await _generate_tts(
                "Hello world", "en-US-AriaNeural", "+0%",
                disconnect_check=_check_disconnect,
            )

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.asyncio.sleep", new_callable=AsyncMock)
    @patch("app.news_routers.news_tts_router.edge_tts")
    async def test_generate_tts_retries_no_audio_then_succeeds(
        self, mock_edge, mock_sleep,
    ):
        """Happy path: a one-shot Microsoft empty stream is retried and recovers."""
        from edge_tts.exceptions import NoAudioReceived
        from app.news_routers.news_tts_router import _generate_tts

        mock_communicate = MagicMock()
        calls = {"n": 0}

        async def fake_stream():
            calls["n"] += 1
            if calls["n"] == 1:
                raise NoAudioReceived(
                    "No audio was received. Please verify that your parameters are correct."
                )
                yield  # pragma: no cover — makes this an async generator
            yield {"type": "audio", "data": b"recovered"}

        mock_communicate.stream = fake_stream
        mock_edge.Communicate.return_value = mock_communicate

        audio, words, engine = await _generate_tts(
            "Hello world", "en-US-AriaNeural", "+0%",
        )
        assert audio == b"recovered"
        assert words == []
        assert engine == "edge"
        assert calls["n"] == 2
        mock_sleep.assert_awaited()

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.asyncio.sleep", new_callable=AsyncMock)
    @patch("app.news_routers.news_tts_router.edge_tts")
    async def test_generate_tts_empty_stream_retries_then_raises(
        self, mock_edge, mock_sleep,
    ):
        """Failure: two empty streams become a retryable TransientTTSError."""
        from app.news_routers.news_tts_router import (
            TransientTTSError, _generate_tts,
        )

        mock_communicate = MagicMock()

        async def fake_stream():
            if False:
                yield {"type": "audio", "data": b"x"}

        mock_communicate.stream = fake_stream
        mock_edge.Communicate.return_value = mock_communicate

        with pytest.raises(TransientTTSError):
            await _generate_tts("Hello world", "en-US-AriaNeural", "+0%")
        mock_sleep.assert_awaited()

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.edge_tts")
    async def test_generate_tts_non_retryable_error_raises_immediately(self, mock_edge):
        """Failure: unknown errors are not retried."""
        from app.news_routers.news_tts_router import _generate_tts

        mock_communicate = MagicMock()

        async def fake_stream():
            raise ValueError("bad SSML")
            yield  # pragma: no cover

        mock_communicate.stream = fake_stream
        mock_edge.Communicate.return_value = mock_communicate

        with pytest.raises(ValueError, match="bad SSML"):
            await _generate_tts("Hello world", "en-US-AriaNeural", "+0%")
        assert mock_edge.Communicate.call_count == 1


# =============================================================================
# TTS Voices
# =============================================================================


class TestTTSVoices:
    """Tests for get_tts_voices endpoint."""

    @pytest.mark.asyncio
    async def test_get_tts_voices(self, test_user):
        """Happy path: returns voice list."""
        from app.news_routers.news_tts_router import get_tts_voices
        result = await get_tts_voices(current_user=test_user)
        assert "voices" in result
        assert isinstance(result["voices"], list)
        assert len(result["voices"]) > 0
        assert result["default"] == "aria"

    @pytest.mark.asyncio
    async def test_voices_have_required_fields(self, test_user):
        """Each catalog voice exposes identity plus the English-capable metric."""
        from app.news_routers.news_tts_router import TTS_VOICES, get_tts_voices
        result = await get_tts_voices(current_user=test_user)
        assert len(result["voices"]) == len(TTS_VOICES)
        by_id = {voice["id"]: voice for voice in result["voices"]}
        assert by_id["aria"]["english_capable"] is True
        assert by_id["nanami"]["english_capable"] is False
        assert by_id["hyunsu"]["english_capable"] is True
        assert by_id["ana"]["child"] is True
        for voice in result["voices"]:
            assert "id" in voice
            assert "name" in voice
            assert "gender" in voice
            assert "engine" in voice

    def test_tts_voice_map_includes_global_news_anchors(self):
        """Happy path: curated global article voices map to live Edge neural voice names."""
        from app.news_routers.news_tts_router import TTS_VOICES

        assert TTS_VOICES["william"] == "en-AU-WilliamMultilingualNeural"
        assert TTS_VOICES["neerja-expressive"] == "en-IN-NeerjaExpressiveNeural"
        assert TTS_VOICES["vivienne"] == "fr-FR-VivienneMultilingualNeural"
        assert TTS_VOICES["seraphina"] == "de-DE-SeraphinaMultilingualNeural"
        assert TTS_VOICES["xiaoxiao"] == "zh-CN-XiaoxiaoNeural"

    def test_frontend_engine_map_matches_backend_for_shared_ids(self):
        """Frontend TTS_VOICE_ENGINES must not drift from the backend map."""
        import re
        from pathlib import Path

        from app.news_routers.news_tts_router import TTS_VOICES

        voices_ts = Path(__file__).resolve().parents[3] / "frontend" / "src" / "constants" / "voices.ts"
        text = voices_ts.read_text(encoding="utf-8")
        start = text.index("export const TTS_VOICE_ENGINES")
        block = text[start:text.index("\n}", start) + 2]
        frontend_engines = dict(re.findall(r"['\"]?([A-Za-z0-9-]+)['\"]?:\s*'([^']+)'", block))
        assert frontend_engines
        for voice_id, engine in frontend_engines.items():
            assert voice_id in TTS_VOICES, f"{voice_id} missing from backend TTS_VOICES"
            assert TTS_VOICES[voice_id] == engine, f"{voice_id} engine drifted"


    def test_dead_edge_voices_are_absent(self):
        """Edge case: en-US Davis/Nancy/TonyNeural no longer exist — map must not offer them."""
        from app.news_routers.news_tts_router import TTS_VOICES

        for dead_id in ("davis", "nancy", "tony"):
            assert dead_id not in TTS_VOICES

    def test_dead_edge_voices_absent_from_male_set(self):
        """Edge case: removed male voices must not linger in the gender set."""
        from app.news_routers.news_tts_router import _MALE_VOICE_IDS

        for dead_id in ("davis", "nancy", "tony"):
            assert dead_id not in _MALE_VOICE_IDS

    def test_dead_edge_voices_absent_from_catalog_and_default_survives(self):
        """Catalog mirrors the map; the default voice must still resolve."""
        from app.news_routers.news_tts_router import (
            DEFAULT_VOICE, TTS_VOICES, build_tts_voice_catalog,
        )

        catalog_ids = {entry["id"] for entry in build_tts_voice_catalog()}
        for dead_id in ("davis", "nancy", "tony"):
            assert dead_id not in catalog_ids
        assert DEFAULT_VOICE == "aria"
        assert DEFAULT_VOICE in TTS_VOICES
        assert DEFAULT_VOICE in catalog_ids



# =============================================================================
# text_to_speech_with_sync
# =============================================================================


class TestTextToSpeechWithSync:
    """Tests for text_to_speech_with_sync endpoint."""

    @pytest.mark.asyncio
    async def test_tts_sync_unknown_voice_raises_400(self, test_user):
        """Failure case: unknown voice raises 400."""
        from app.news_routers.news_tts_router import (
            text_to_speech_with_sync, TTSSyncRequest,
        )
        body = TTSSyncRequest(text="Hello", voice="nonexistent_voice")
        mock_request = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await text_to_speech_with_sync(
                body=body, request=mock_request, current_user=test_user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._get_or_create_tts", new_callable=AsyncMock)
    @patch("app.news_routers.news_tts_router._update_tts_history", new_callable=AsyncMock)
    async def test_tts_sync_with_article_id_returns_url(
        self, mock_history, mock_tts, test_user,
    ):
        """Happy path: with article_id returns audio_url instead of base64."""
        mock_tts.return_value = (
            None, [{"text": "Hello", "startTime": 0, "endTime": 0.5}], "edge",
        )

        from app.news_routers.news_tts_router import (
            text_to_speech_with_sync, TTSSyncRequest,
        )
        body = TTSSyncRequest(text="Hello", voice="aria", article_id=42)
        mock_request = MagicMock()
        mock_request.is_disconnected = AsyncMock(return_value=False)

        result = await text_to_speech_with_sync(
            body=body, request=mock_request, current_user=test_user,
        )
        assert "audio_url" in result
        assert "/api/news/tts/audio/42/aria" in result["audio_url"]
        assert result["words"][0]["text"] == "Hello"

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._generate_tts", new_callable=AsyncMock)
    async def test_tts_sync_without_article_id_returns_base64(
        self, mock_gen, test_user,
    ):
        """Happy path: without article_id returns base64 audio."""
        mock_gen.return_value = (b"fake_audio_data", [], "edge")

        from app.news_routers.news_tts_router import (
            text_to_speech_with_sync, TTSSyncRequest,
        )
        body = TTSSyncRequest(text="Hello world", voice="aria")
        mock_request = MagicMock()
        mock_request.is_disconnected = AsyncMock(return_value=False)

        result = await text_to_speech_with_sync(
            body=body, request=mock_request, current_user=test_user,
        )
        assert "audio" in result
        assert result["voice"] == "aria"

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._get_or_create_tts", new_callable=AsyncMock)
    async def test_tts_sync_transient_error_returns_503(self, mock_tts, test_user):
        """Failure: Microsoft empty-audio / busy is retryable (503), not a 500."""
        from app.news_routers.news_tts_router import (
            TransientTTSError, TTSSyncRequest, text_to_speech_with_sync,
        )

        mock_tts.side_effect = TransientTTSError("No audio was received")
        body = TTSSyncRequest(text="Hello", voice="aria", article_id=42)
        mock_request = MagicMock()
        mock_request.is_disconnected = AsyncMock(return_value=False)

        with pytest.raises(HTTPException) as exc_info:
            await text_to_speech_with_sync(
                body=body, request=mock_request, current_user=test_user,
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.headers["Retry-After"] == "5"


# =============================================================================
# serve_tts_audio
# =============================================================================


class TestServeTTSAudio:
    """Tests for serve_tts_audio endpoint."""

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.async_session_maker")
    async def test_serve_audio_not_found_raises_404(
        self, mock_session_maker, test_user,
    ):
        """Failure case: non-existent TTS record raises 404."""
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=None)

        from app.news_routers.news_tts_router import serve_tts_audio
        with pytest.raises(HTTPException) as exc_info:
            await serve_tts_audio(
                article_id=999, voice_id="aria", current_user=test_user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.TTS_CACHE_DIR")
    @patch("app.news_routers.news_tts_router.async_session_maker")
    async def test_serve_audio_file_missing_raises_404(
        self, mock_session_maker, mock_cache_dir, test_user,
    ):
        """Failure case: TTS record exists but file missing raises 404."""
        mock_cached = MagicMock()
        mock_cached.audio_path = "1/aria.mp3"

        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_cached
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=None)

        mock_filepath = MagicMock()
        mock_filepath.resolve.return_value.is_relative_to.return_value = True
        mock_filepath.exists.return_value = False
        mock_cache_dir.__truediv__ = MagicMock(return_value=mock_filepath)
        mock_cache_dir.resolve.return_value = Path("/fake/cache")

        from app.news_routers.news_tts_router import serve_tts_audio
        with pytest.raises(HTTPException) as exc_info:
            await serve_tts_audio(
                article_id=1, voice_id="aria", current_user=test_user,
            )
        assert exc_info.value.status_code == 404


# =============================================================================
# Voice Subscriptions
# =============================================================================


class TestVoiceSubscriptions:
    """Tests for voice subscription endpoints."""

    @pytest.mark.asyncio
    async def test_get_voice_subscriptions_empty(self, db_session, test_user):
        """Edge case: no subscriptions returns empty voices dict."""
        from app.news_routers.news_tts_router import get_voice_subscriptions
        result = await get_voice_subscriptions(
            current_user=test_user, db=db_session,
        )
        assert result["voices"] == {}

    @pytest.mark.asyncio
    async def test_get_voice_subscriptions_with_data(self, db_session, test_user):
        """Happy path: returns user's voice subscriptions."""
        sub = UserVoiceSubscription(
            user_id=test_user.id, voice_id="aria", is_enabled=True,
        )
        db_session.add(sub)
        await db_session.flush()

        from app.news_routers.news_tts_router import get_voice_subscriptions
        result = await get_voice_subscriptions(
            current_user=test_user, db=db_session,
        )
        assert result["voices"]["aria"] is True

    @pytest.mark.asyncio
    async def test_update_voice_subscriptions(self, db_session, test_user):
        """Happy path: creates/updates voice subscription preferences."""
        from app.news_routers.news_tts_router import (
            update_voice_subscriptions, VoiceSubscriptionUpdate,
        )
        body = VoiceSubscriptionUpdate(voices={"aria": True, "guy": False})
        result = await update_voice_subscriptions(
            body=body, current_user=test_user, db=db_session,
        )
        assert result["message"] == "Voice preferences updated"

    @pytest.mark.asyncio
    async def test_update_voice_subscriptions_ignores_invalid(self, db_session, test_user):
        """Edge case: invalid voice IDs are silently skipped."""
        from app.news_routers.news_tts_router import (
            update_voice_subscriptions, VoiceSubscriptionUpdate,
        )
        body = VoiceSubscriptionUpdate(voices={"invalid_voice_id": True})
        result = await update_voice_subscriptions(
            body=body, current_user=test_user, db=db_session,
        )
        assert result["message"] == "Voice preferences updated"


# =============================================================================
# TTS History
# =============================================================================


class TestTTSHistory:
    """Tests for get_tts_history_for_article endpoint."""

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.async_session_maker")
    async def test_history_no_record(self, mock_session_maker, test_user):
        """Edge case: no history returns last_voice_id=None."""
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=None)

        from app.news_routers.news_tts_router import get_tts_history_for_article
        result = await get_tts_history_for_article(
            article_id=1, current_user=test_user,
        )
        assert result["last_voice_id"] is None

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.async_session_maker")
    async def test_history_with_record(self, mock_session_maker, test_user):
        """Happy path: returns last used voice."""
        mock_history = MagicMock()
        mock_history.last_voice_id = "guy"
        mock_history.last_played_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_history
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=None)

        from app.news_routers.news_tts_router import get_tts_history_for_article
        result = await get_tts_history_for_article(
            article_id=1, current_user=test_user,
        )
        assert result["last_voice_id"] == "guy"


# =============================================================================
# Cached Voices For Article
# =============================================================================


class TestCachedVoicesForArticle:
    """Tests for get_cached_voices_for_article endpoint."""

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.async_session_maker")
    async def test_cached_voices_empty(self, mock_session_maker, test_user):
        """Edge case: no cached TTS for article returns empty list."""
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=None)

        from app.news_routers.news_tts_router import get_cached_voices_for_article
        result = await get_cached_voices_for_article(
            article_id=999, current_user=test_user,
        )
        assert result["cached_voices"] == []


# =============================================================================
# User TTS Semaphore
# =============================================================================


class TestUserTTSSemaphore:
    """Tests for per-user TTS semaphore management."""

    def test_get_user_semaphore_creates_new(self):
        """Happy path: creates a new semaphore for a new user."""
        from app.news_routers.news_tts_router import _get_user_tts_semaphore
        sem = _get_user_tts_semaphore(99999)
        assert isinstance(sem, asyncio.Semaphore)

    def test_get_user_semaphore_returns_same(self):
        """Edge case: returns same semaphore for same user."""
        from app.news_routers.news_tts_router import _get_user_tts_semaphore
        sem1 = _get_user_tts_semaphore(88888)
        sem2 = _get_user_tts_semaphore(88888)
        assert sem1 is sem2


# =============================================================================
# Engine chain: edge-tts -> local Kokoro fallback
# =============================================================================

def _blocked_exc():
    from aiohttp import WSServerHandshakeError
    return WSServerHandshakeError(MagicMock(), (), status=403, message="Invalid response status")


class TestEngineChain:
    @pytest.fixture(autouse=True)
    def _fresh_breaker(self):
        from app.services import tts_fallback as fb
        fb.EDGE_BREAKER.reset()
        yield
        fb.EDGE_BREAKER.reset()

    @pytest.mark.asyncio
    async def test_edge_403_uses_fallback_same_shape(self):
        from app.news_routers import news_tts_router as r
        words = [{"text": "Hi", "startTime": 0.0, "endTime": 0.2}]
        with patch.object(r, "_stream_one_tts", AsyncMock(side_effect=_blocked_exc())), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(r.tts_fallback, "synthesize_fallback",
                             return_value=(b"mp3", words)) as synth:
            audio, got, engine = await r._generate_tts("Hi", "en-US-GuyNeural", "+0%", voice_id="guy")
        assert audio == b"mp3" and got == words
        assert engine == "local"
        assert synth.call_args.args[2] is True  # guy is male
        assert set(got[0]) == {"text", "startTime", "endTime"}

    @pytest.mark.asyncio
    async def test_403_without_fallback_is_transient_503_path(self):
        from app.news_routers import news_tts_router as r
        with patch.object(r, "_stream_one_tts", AsyncMock(side_effect=_blocked_exc())), \
                patch.object(r.tts_fallback, "fallback_available", return_value=False):
            with pytest.raises(r.TransientTTSError):
                await r._generate_tts("Hi", "en-US-AriaNeural", "+0%")

    @pytest.mark.asyncio
    async def test_breaker_opens_and_skips_edge(self):
        from app.news_routers import news_tts_router as r
        edge = AsyncMock(side_effect=_blocked_exc())
        with patch.object(r, "_stream_one_tts", edge), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(r.tts_fallback, "synthesize_fallback", return_value=(b"m", [])):
            for _ in range(r.tts_fallback.EDGE_BREAKER.threshold):
                await r._generate_tts("Hi", "en-US-AriaNeural", "+0%")
            calls = edge.call_count
            await r._generate_tts("Hi", "en-US-AriaNeural", "+0%")
        assert edge.call_count == calls  # edge skipped while open

    @pytest.mark.asyncio
    async def test_edge_success_unchanged_and_fallback_untouched(self):
        from app.news_routers import news_tts_router as r
        with patch.object(r, "_stream_one_tts",
                          AsyncMock(return_value=(b"edge", [{"text": "a"}]))), \
                patch.object(r.tts_fallback, "synthesize_fallback") as synth:
            audio, words, engine = await r._generate_tts("a", "en-US-AriaNeural", "+0%")
        assert audio == b"edge" and words == [{"text": "a"}]
        assert engine == "edge"
        synth.assert_not_called()

    @pytest.mark.asyncio
    async def test_fallback_runs_in_executor_not_on_loop(self):
        from app.news_routers import news_tts_router as r
        seen = {}

        def fake_synth(*a, **k):
            seen["thread"] = threading.current_thread()
            return b"m", []

        with patch.object(r, "_stream_one_tts", AsyncMock(side_effect=_blocked_exc())), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(r.tts_fallback, "synthesize_fallback", side_effect=fake_synth):
            await r._generate_tts("Hi", "en-US-AriaNeural", "+0%")
        assert seen["thread"] is not threading.main_thread()

    @pytest.mark.asyncio
    async def test_non_edge_error_still_raises_not_fallback(self):
        from app.news_routers import news_tts_router as r
        with patch.object(r, "_stream_one_tts", AsyncMock(side_effect=ValueError("bad"))), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(r.tts_fallback, "synthesize_fallback") as synth:
            with pytest.raises(ValueError):
                await r._generate_tts("Hi", "en-US-AriaNeural", "+0%")
        synth.assert_not_called()
