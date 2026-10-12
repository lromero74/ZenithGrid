"""Fallback TTS honors the caller disconnect signal (T-tts-disconnect-followup).

Drives the real ``synthesize_fallback`` (slow stub engine honoring the same
per-sentence cancel contract as the Kokoro engine) through the real
``_generate_tts`` fallback chain with a disconnect signal firing mid-run.
"""

import asyncio
import time

import numpy as np
import pytest
from unittest.mock import patch


class _SlowKokoro:
    """0.25s of blocking synth per sentence; real engine takes longer."""

    def __init__(self):
        self.calls = 0

    def create(self, text, voice, speed=1.0, lang="en-us", **kw):
        self.calls += 1
        time.sleep(0.25)
        return np.zeros(12000, dtype=np.float32) + 0.1, 24000


@pytest.mark.asyncio
async def test_fallback_chain_aborts_on_mid_run_disconnect():
    from app.news_routers import news_tts_router as r
    from app.news_routers.news_tts_router import _generate_tts
    from app.services import tts_fallback as fb
    from app.news_routers.news_tts_router import TransientTTSError

    text = " ".join(f"Sentence number {i} reads aloud here." for i in range(20))
    engine = _SlowKokoro()
    full_run_sec = 20 * 0.25  # 5s if it ran to completion

    disconnected = asyncio.Event()

    async def _timer():
        await asyncio.sleep(0.3)
        disconnected.set()

    async def _check_disconnect():
        return disconnected.is_set()

    async def _edge_broken(*a, **k):
        raise TransientTTSError("edge-tts stalled waiting for audio")

    timer = asyncio.create_task(_timer())
    start = time.monotonic()
    try:
        with patch.object(fb, "_get_engine", return_value=engine), \
                patch.object(fb, "encode_mp3", return_value=b"fake-mp3"), \
                patch.object(r.tts_fallback, "fallback_available", return_value=True), \
                patch.object(r, "_generate_edge_tts", side_effect=_edge_broken):
            with pytest.raises(asyncio.CancelledError):
                await _generate_tts(
                    text, "en-US-AriaNeural", "+0%",
                    disconnect_check=_check_disconnect,
                )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - start
    assert elapsed < full_run_sec / 2, f"ran {elapsed:.2f}s, did not abort early"
    assert engine.calls < 20, "synthesis ran to completion despite disconnect"
