"""Tests for the local TTS fallback engine (Kokoro) and the edge circuit breaker."""

import asyncio
import threading
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from app.services import tts_fallback as fb


class _FakeKokoro:
    """Stand-in for kokoro_onnx.Kokoro: 0.5s of audio per call at 24kHz."""

    def __init__(self):
        self.calls = []

    def create(self, text, voice, speed=1.0, lang="en-us", **kw):
        self.calls.append((text, voice, speed, lang))
        return np.zeros(12000, dtype=np.float32) + 0.1, 24000


class TestEstimateWordTimings:
    def test_words_cover_span_monotonic(self):
        words = fb.estimate_word_timings("Hello brave new world", 1.0, 2.0)
        assert [w["text"] for w in words] == ["Hello", "brave", "new", "world"]
        assert words[0]["startTime"] == 1.0
        assert words[-1]["endTime"] == pytest.approx(3.0, abs=0.01)
        for a, b in zip(words, words[1:]):
            assert a["startTime"] <= a["endTime"] <= b["startTime"] + 1e-6

    def test_longer_words_get_more_time(self):
        words = fb.estimate_word_timings("a extraordinarily", 0.0, 1.0)
        d = [w["endTime"] - w["startTime"] for w in words]
        assert d[1] > d[0]

    def test_empty_text_no_words(self):
        assert fb.estimate_word_timings("   ", 0.0, 1.0) == []


class TestVoiceAndSpeed:
    def test_voice_mapping(self):
        assert fb.fallback_voice("en-US-AriaNeural", male=False) == "af_heart"
        assert fb.fallback_voice("en-US-GuyNeural", male=True) == "am_michael"
        assert fb.fallback_voice("en-GB-RyanNeural", male=True) == "bm_george"
        assert fb.fallback_voice("en-GB-LibbyNeural", male=False) == "bf_emma"
        assert fb.fallback_voice("es-MX-DaliaNeural", male=False) == "af_heart"

    def test_rate_to_speed_clamped(self):
        assert fb.rate_to_speed("+0%") == 1.0
        assert fb.rate_to_speed("+25%") == 1.25
        assert fb.rate_to_speed("-50%") == 0.5
        assert fb.rate_to_speed("-90%") == 0.5
        assert fb.rate_to_speed("+300%") == 2.0
        assert fb.rate_to_speed("garbage") == 1.0


class TestSynthesize:
    def test_returns_mp3_and_words_covering_text(self):
        fake = _FakeKokoro()
        with patch.object(fb, "_get_engine", return_value=fake):
            audio, words = fb.synthesize_fallback(
                "First sentence here. Second one follows!", "en-US-AriaNeural", False, "+0%",
            )
        assert audio[:3] == b"ID3" or audio[0] == 0xFF  # mp3 header
        assert len(fake.calls) == 2  # one synth call per sentence
        assert [w["text"] for w in words] == [
            "First", "sentence", "here.", "Second", "one", "follows!"]
        starts = [w["startTime"] for w in words]
        assert starts == sorted(starts)
        assert words[3]["startTime"] >= 0.5  # second sentence begins after first's audio
        assert words[-1]["endTime"] <= 1.0 + 0.25 + 0.01

    def test_cancel_event_aborts(self):
        ev = threading.Event()
        ev.set()
        with patch.object(fb, "_get_engine", return_value=_FakeKokoro()):
            with pytest.raises(asyncio.CancelledError):
                fb.synthesize_fallback("One. Two.", "en-US-AriaNeural", False, "+0%", cancel=ev)


class TestAvailability:
    def test_unavailable_when_model_files_missing(self, tmp_path):
        with patch.object(fb.settings, "tts_fallback_model_dir", str(tmp_path)):
            assert fb.fallback_available() is False

    def test_available_when_files_present(self, tmp_path):
        (tmp_path / fb.MODEL_FILE).write_bytes(b"x")
        (tmp_path / fb.VOICES_FILE).write_bytes(b"x")
        with patch.object(fb.settings, "tts_fallback_model_dir", str(tmp_path)):
            assert fb.fallback_available() is True


class TestEdgeBlockedError:
    def test_403_handshake_is_blocked(self):
        from aiohttp import WSServerHandshakeError
        exc = WSServerHandshakeError(MagicMock(), (), status=403, message="Invalid response status")
        assert fb.is_edge_blocked_error(exc) is True

    def test_other_errors_not_blocked(self):
        assert fb.is_edge_blocked_error(ValueError("x")) is False


class TestCircuitBreaker:
    def test_opens_after_threshold_and_recovers(self):
        now = [0.0]
        br = fb.EdgeCircuitBreaker(threshold=3, cooldown_sec=300, clock=lambda: now[0])
        assert br.allow()
        br.record_failure()
        br.record_failure()
        assert br.allow()
        br.record_failure()
        assert br.allow() is False           # open
        now[0] = 299
        assert br.allow() is False
        now[0] = 301
        assert br.allow() is True            # half-open probe
        assert br.allow() is False           # only one probe at a time
        br.record_success()
        assert br.allow() is True            # closed again

    def test_failed_probe_reopens(self):
        now = [0.0]
        br = fb.EdgeCircuitBreaker(threshold=1, cooldown_sec=60, clock=lambda: now[0])
        br.record_failure()
        now[0] = 61
        assert br.allow() is True
        br.record_failure()
        assert br.allow() is False
        now[0] = 122
        assert br.allow() is True

    def test_success_resets_failure_count(self):
        br = fb.EdgeCircuitBreaker(threshold=2, cooldown_sec=60, clock=lambda: 0.0)
        br.record_failure()
        br.record_success()
        br.record_failure()
        assert br.allow() is True


@pytest.mark.skipif(not __import__("os").environ.get("TTS_LIVE_CANARY"),
                    reason="live canary: set TTS_LIVE_CANARY=1")
class TestLiveCanary:
    """The check that would have caught the 2026-10 edge v1->v2 migration:
    synthesize one word through each real engine (network + model files)."""

    @pytest.mark.asyncio
    async def test_edge_tts_live(self):
        import edge_tts
        from app.news_routers import news_tts_router  # noqa: F401  (applies the endpoint patch)
        got = words = 0
        async for c in edge_tts.Communicate("hello", "en-US-AriaNeural", boundary="WordBoundary").stream():
            got += c["type"] == "audio"
            words += c["type"] == "WordBoundary"
        assert got > 0 and words > 0

    def test_fallback_live(self):
        assert fb.fallback_available(), "model files missing: run scripts/fetch_tts_fallback_model.py"
        audio, words = fb.synthesize_fallback("hello", "en-US-AriaNeural", False, "+0%")
        assert len(audio) > 500 and words[0]["text"] == "hello"
