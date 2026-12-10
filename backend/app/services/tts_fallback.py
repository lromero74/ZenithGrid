"""Local text-to-speech fallback (Kokoro ONNX) + circuit breaker for edge-tts.

Microsoft's edge-tts websocket is sometimes blocked (2026-10: Edge Read Aloud
v1 -> v2 migration made every handshake fail with HTTP 403). When that
happens the news reader falls back to a local CPU engine so read-aloud keeps
working. Output matches the edge path: MP3 bytes plus word timings
``[{"text", "startTime", "endTime"}]`` (seconds).

Word timings: the int8 Kokoro model exposes no duration output, so timings are
ESTIMATED. Text is synthesized one sentence at a time, so each sentence's real
audio duration is known exactly; words inside a sentence share that duration in
proportion to their letter count. Drift is bounded to one sentence.
"""

import asyncio
import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app.config import settings
from app.paths import BACKEND_DIR

logger = logging.getLogger(__name__)

MODEL_FILE = "kokoro-v1.0.int8.onnx"
VOICES_FILE = "voices-v1.0.bin"
SAMPLE_RATE = 24000
SENTENCE_PAUSE_SEC = 0.25
MAX_SENTENCE_CHARS = 400
MP3_BITRATE_KBPS = 64

_WORD_RE = re.compile(r"\S+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def model_dir() -> Path:
    return Path(settings.tts_fallback_model_dir) if settings.tts_fallback_model_dir \
        else BACKEND_DIR / "tts_models"


def fallback_available() -> bool:
    """True when both model files are present (engine can be loaded)."""
    d = model_dir()
    return (d / MODEL_FILE).is_file() and (d / VOICES_FILE).is_file()


# ---------------------------------------------------------------------------
# Edge circuit breaker
# ---------------------------------------------------------------------------

def is_edge_blocked_error(exc: BaseException) -> bool:
    """True for the edge-tts handshake rejection (HTTP 403) seen in 2026-10."""
    return getattr(exc, "status", None) == 403 and type(exc).__name__ == "WSServerHandshakeError"


class EdgeCircuitBreaker:
    """Skip edge-tts for ``cooldown_sec`` after ``threshold`` consecutive failures,
    then let exactly one probe request through; success closes it again."""

    def __init__(self, threshold: int = 3, cooldown_sec: float = 300.0,
                 clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.cooldown_sec = cooldown_sec
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self._failures = 0
        self._opened_at: Optional[float] = None
        self._probing = False

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if self._probing or self._clock() - self._opened_at < self.cooldown_sec:
                return False
            self._probing = True
            return True

    def record_success(self) -> None:
        with self._lock:
            self.reset()

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._probing or self._failures >= self.threshold:
                if self._opened_at is None:
                    logger.warning("edge-tts circuit OPEN: using local TTS fallback for %ss",
                                   self.cooldown_sec)
                self._opened_at = self._clock()
                self._probing = False


EDGE_BREAKER = EdgeCircuitBreaker()


# ---------------------------------------------------------------------------
# Voice / rate mapping, timings, encoding
# ---------------------------------------------------------------------------

def fallback_voice(edge_voice_name: str, male: bool) -> str:
    """Map an edge voice to one Kokoro voice (UK for en-GB, else US)."""
    if edge_voice_name.startswith("en-GB"):
        return "bm_george" if male else "bf_emma"
    return "am_michael" if male else "af_heart"


def rate_to_speed(rate: str) -> float:
    """'+25%' -> 1.25, clamped to Kokoro's sane 0.5-2.0 range."""
    m = re.match(r"^([+-])(\d{1,3})%$", rate or "")
    if not m:
        return 1.0
    pct = int(m.group(2)) * (1 if m.group(1) == "+" else -1)
    return max(0.5, min(2.0, 1.0 + pct / 100.0))


def estimate_word_timings(text: str, start: float, duration: float) -> List[Dict]:
    """Spread ``duration`` over the words of ``text`` by letter count."""
    tokens = _WORD_RE.findall(text)
    if not tokens:
        return []
    weights = [max(1, sum(c.isalnum() for c in t)) for t in tokens]
    total = float(sum(weights))
    words, t = [], start
    for tok, w in zip(tokens, weights):
        span = duration * w / total
        words.append({"text": tok, "startTime": round(t, 3), "endTime": round(t + span, 3)})
        t += span
    return words


def _split_sentences(text: str) -> List[str]:
    out: List[str] = []
    for part in _SENTENCE_SPLIT_RE.split(text):
        part = part.strip()
        while len(part) > MAX_SENTENCE_CHARS:
            cut = part.rfind(" ", 0, MAX_SENTENCE_CHARS)
            cut = cut if cut > 0 else MAX_SENTENCE_CHARS
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            out.append(part)
    return out


def encode_mp3(samples, sample_rate: int = SAMPLE_RATE) -> bytes:
    """float32 mono PCM in [-1, 1] -> MP3 bytes (lameenc, no ffmpeg needed)."""
    import lameenc  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    enc = lameenc.Encoder()
    enc.set_bit_rate(MP3_BITRATE_KBPS)
    enc.set_in_sample_rate(sample_rate)
    enc.set_channels(1)
    enc.set_quality(2)
    return bytes(enc.encode(pcm)) + bytes(enc.flush())


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

_engine = None
_engine_lock = threading.Lock()


def _get_engine():
    """Lazily load the Kokoro session once (thread-safe)."""
    global _engine
    with _engine_lock:
        if _engine is None:
            import onnxruntime as ort  # noqa: PLC0415
            from kokoro_onnx import Kokoro  # noqa: PLC0415
            d = model_dir()
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(1, settings.tts_fallback_threads)
            sess = ort.InferenceSession(str(d / MODEL_FILE), sess_options=opts,
                                        providers=["CPUExecutionProvider"])
            _engine = Kokoro.from_session(sess, str(d / VOICES_FILE))
            logger.info("Local TTS fallback loaded from %s", d)
        return _engine


def synthesize_fallback(
    text: str, edge_voice_name: str, male: bool, rate: str,
    cancel: Optional[threading.Event] = None,
    kokoro_voice: Optional[str] = None,
) -> Tuple[bytes, List[Dict]]:
    """Blocking synthesis (run in the TTS thread pool). Returns (mp3, words).

    kokoro_voice selects an explicit Kokoro voice (selectable ``local:`` IDs);
    otherwise the voice is mapped from the Edge voice and gender.
    """
    import numpy as np  # noqa: PLC0415
    engine = _get_engine()
    voice = kokoro_voice or fallback_voice(edge_voice_name, male)
    speed = rate_to_speed(rate)
    pause = np.zeros(int(SAMPLE_RATE * SENTENCE_PAUSE_SEC), dtype=np.float32)

    chunks, words, offset = [], [], 0.0
    for sentence in _split_sentences(text):
        if cancel is not None and cancel.is_set():
            raise asyncio.CancelledError("Client disconnected")
        samples, sr = engine.create(sentence, voice=voice, speed=speed, lang="en-us")
        dur = len(samples) / sr
        words.extend(estimate_word_timings(sentence, offset, dur))
        chunks.extend([samples, pause])
        offset += dur + SENTENCE_PAUSE_SEC
    if not chunks:
        return b"", []
    return encode_mp3(np.concatenate(chunks)), words
