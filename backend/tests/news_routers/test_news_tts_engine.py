"""TTS serving-engine badge: which engine rendered the playback.

The tts-sync chain serves either cloud edge-tts ("edge") or the local Kokoro
fallback ("local"). The endpoint reports it as ``engine`` so the player UI can
show a Cloud / On-device badge. Cache hits predate the field and omit it.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.models import User


@pytest.fixture
async def test_user(db_session):
    user = User(
        id=1, email="test@test.com",
        hashed_password="hashed", is_active=True, is_superuser=False,
    )
    db_session.add(user)
    await db_session.flush()
    return user


@pytest.fixture
def clean_breaker():
    """Reset the shared edge circuit breaker so tests are isolated."""
    from app.services import tts_fallback as fb
    fb.EDGE_BREAKER.reset()
    yield fb.EDGE_BREAKER
    fb.EDGE_BREAKER.reset()


def _mock_edge_stream(mock_edge, payloads=(b"audio1",)):
    mock_communicate = MagicMock()

    async def fake_stream():
        for payload in payloads:
            yield {"type": "audio", "data": payload}

    mock_communicate.stream = fake_stream
    mock_edge.Communicate.return_value = mock_communicate


class TestGenerateTTSEngine:
    """_generate_tts reports which engine served the audio."""

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router.edge_tts")
    async def test_edge_success_reports_edge_engine(
        self, mock_edge, clean_breaker,
    ):
        """Happy path: a healthy edge-tts run reports engine == 'edge'."""
        _mock_edge_stream(mock_edge)

        from app.news_routers.news_tts_router import _generate_tts
        audio, words, engine = await _generate_tts(
            "Hello world", "en-US-AriaNeural", "+0%",
        )
        assert audio == b"audio1"
        assert engine == "edge"

    @pytest.mark.asyncio
    async def test_forced_edge_failure_reports_local_engine(
        self, clean_breaker,
    ):
        """Edge case: forced edge failure falls back and reports 'local'."""
        from app.news_routers.news_tts_router import (
            TransientTTSError, _generate_tts,
        )
        from app.news_routers import news_tts_router as r

        async def _edge_broken(*a, **k):
            raise TransientTTSError("edge-tts stalled waiting for audio")

        async def _fake_fallback(*a, **k):
            return b"local-audio", [{"text": "Hi", "startTime": 0.0, "endTime": 0.3}]

        with patch.object(r, "_generate_edge_tts", side_effect=_edge_broken), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(r, "_generate_fallback_tts", side_effect=_fake_fallback):
            audio, words, engine = await _generate_tts(
                "Hello world", "en-US-AriaNeural", "+0%", voice_id="aria",
            )
        assert audio == b"local-audio"
        assert engine == "local"


class TestTTSSyncEngineField:
    """text_to_speech_with_sync includes the serving engine."""

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._generate_tts", new_callable=AsyncMock)
    async def test_sync_base64_includes_edge_engine(self, mock_gen, test_user):
        """Happy path: direct synthesis reports its engine."""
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
        assert result["engine"] == "edge"

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._get_or_create_tts", new_callable=AsyncMock)
    @patch("app.news_routers.news_tts_router._update_tts_history", new_callable=AsyncMock)
    async def test_sync_article_url_includes_local_engine(
        self, mock_history, mock_tts, test_user,
    ):
        """Happy path: fallback synthesis on the article path reports 'local'."""
        mock_tts.return_value = (
            None, [{"text": "Hello", "startTime": 0, "endTime": 0.5}], "local",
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
        assert result["engine"] == "local"

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._get_or_create_tts", new_callable=AsyncMock)
    @patch("app.news_routers.news_tts_router._update_tts_history", new_callable=AsyncMock)
    async def test_sync_cache_hit_omits_engine(
        self, mock_history, mock_tts, test_user,
    ):
        """Edge case: cache hits predate the field, so engine is absent."""
        mock_tts.return_value = (
            None, [{"text": "Hello", "startTime": 0, "endTime": 0.5}], None,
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
        assert "engine" not in result


class _StubKokoro:
    """Stand-in for kokoro_onnx.Kokoro: 0.1s of audio per call at 24kHz."""

    def __init__(self):
        self.calls = []

    def create(self, text, voice, speed=1.0, lang="en-us", **kw):
        import numpy as np
        self.calls.append((text, voice))
        return np.zeros(2400, dtype=np.float32) + 0.1, 24000


class TestLocalVoiceSelection:
    """A `local:` voice ID synthesizes via Kokoro directly."""

    @pytest.mark.asyncio
    async def test_local_voice_skips_edge_and_reports_local(self, clean_breaker):
        """Happy path: local ID never touches Edge; Kokoro output + local engine."""
        import numpy as np  # noqa: F401
        from app.news_routers import news_tts_router as r
        from app.services import tts_fallback as fb

        edge = AsyncMock(side_effect=AssertionError("edge must not be touched"))
        engine = _StubKokoro()

        with patch.object(r, "_generate_edge_tts", edge), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(fb, "_get_engine", return_value=engine), \
                patch.object(fb, "encode_mp3", return_value=b"kokoro-mp3"):
            audio, words, reported = await r._generate_tts(
                "Hello world. Second sentence here.", "local:af_heart", "+0%",
                voice_id="local:af_heart",
            )
        edge.assert_not_called()
        assert audio == b"kokoro-mp3"
        assert reported == "local"
        # Requested Kokoro voice honored, same word-timing shape as edge path
        assert {c[1] for c in engine.calls} == {"af_heart"}
        assert words and set(words[0]) == {"text", "startTime", "endTime"}

    @pytest.mark.asyncio
    @patch("app.news_routers.news_tts_router._generate_tts", new_callable=AsyncMock)
    async def test_sync_local_voice_reports_local_engine(self, mock_gen, test_user):
        """Happy path: endpoint honors a local voice selection."""
        mock_gen.return_value = (b"kokoro_audio", [], "local")

        from app.news_routers.news_tts_router import (
            text_to_speech_with_sync, TTSSyncRequest,
        )
        body = TTSSyncRequest(text="Hello world", voice="local:af_heart")
        mock_request = MagicMock()
        mock_request.is_disconnected = AsyncMock(return_value=False)

        result = await text_to_speech_with_sync(
            body=body, request=mock_request, current_user=test_user,
        )
        assert mock_gen.call_args.kwargs["voice_id"] == "local:af_heart"
        assert result["engine"] == "local"

    @pytest.mark.asyncio
    async def test_sync_unknown_local_voice_raises_400(self, test_user):
        """Failure case: a `local:` ID outside the curated set is rejected."""
        from fastapi import HTTPException
        from app.news_routers.news_tts_router import (
            text_to_speech_with_sync, TTSSyncRequest,
        )
        body = TTSSyncRequest(text="Hello", voice="local:nope")
        mock_request = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await text_to_speech_with_sync(
                body=body, request=mock_request, current_user=test_user,
            )
        assert exc_info.value.status_code == 400
