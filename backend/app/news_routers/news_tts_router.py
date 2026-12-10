"""
News TTS Router

Text-to-speech endpoints with word-level timing for synchronized highlighting.
Uses edge-tts (Microsoft Edge Neural Voices) for high-quality speech synthesis.

TTS audio is persisted to disk (tts_cache/{article_id}/{voice_id}.mp3) and
shared across users. Word timings stored in DB as JSON.
"""

import asyncio
from app.utils.timeutil import utcnow
import base64
import hashlib
import json
import logging
import re
import shutil
import threading
import time
from typing import Dict, List, Optional, Tuple

import edge_tts
from edge_tts.exceptions import NoAudioReceived, UnexpectedResponse, WebSocketError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker, get_db
from app.models import (
    ArticleTTS, User, UserArticleTTSHistory, UserVoiceSubscription,
)
from app.auth.dependencies import get_current_user, require_permission, Perm
from app.paths import TTS_CACHE_DIR
from app.services import tts_fallback
from app.services.edge_tts_endpoint import apply_edge_tts_endpoint

logger = logging.getLogger(__name__)

# edge-tts (still true at 7.3.1) targets Microsoft's retired v1 host; see
# edge_tts_endpoint.py (remove when upstream ships).
apply_edge_tts_endpoint()

router = APIRouter(tags=["news-tts"])


def _get_tts_executor():
    """Return the dedicated TTS ThreadPoolExecutor from app.state.

    Deferred import avoids the circular import chain:
    news_tts_router → news_router → main.py.
    Returns None if executor not set (unit tests) — run_in_executor(None, ...)
    safely falls back to the default thread pool.
    """
    from app.main import app as _app  # noqa: PLC0415 — deferred, safe at request time
    return getattr(_app.state, "tts_executor", None)


def _write_tts_file(article_dir, tts_cache_dir, audio_path, audio_data):
    """Sync helper: create directory and write TTS audio file.

    Named function (not lambda) so variable capture is explicit and
    thread-safe when dispatched via run_in_executor.
    """
    article_dir.mkdir(parents=True, exist_ok=True)
    (tts_cache_dir / audio_path).write_bytes(audio_data)


# =============================================================================
# TTS Concurrency Control
# =============================================================================

_tts_semaphore = asyncio.Semaphore(3)

# M2: Bounded per-user semaphore dict (semaphore + last-used monotonic time)
_MAX_USER_SEMAPHORES = 100
_SEMAPHORE_TTL = 3600  # 1 hour
_tts_user_semaphores: Dict[int, Tuple[asyncio.Semaphore, float]] = {}


def _get_user_tts_semaphore(user_id: int) -> asyncio.Semaphore:
    """Get or create a per-user TTS semaphore (limit 1 per user)."""
    now = time.monotonic()
    if user_id in _tts_user_semaphores:
        sem, _ = _tts_user_semaphores[user_id]
        _tts_user_semaphores[user_id] = (sem, now)
        return sem

    # Prune if over limit
    if len(_tts_user_semaphores) >= _MAX_USER_SEMAPHORES:
        # Remove expired entries first
        expired = [
            k for k, (_, ts) in _tts_user_semaphores.items()
            if now - ts > _SEMAPHORE_TTL
        ]
        for k in expired:
            del _tts_user_semaphores[k]
        # If still over limit, evict oldest
        while len(_tts_user_semaphores) >= _MAX_USER_SEMAPHORES:
            oldest_key = min(
                _tts_user_semaphores, key=lambda k: _tts_user_semaphores[k][1]
            )
            del _tts_user_semaphores[oldest_key]

    sem = asyncio.Semaphore(1)
    _tts_user_semaphores[user_id] = (sem, now)
    return sem


# C1: Per-key generation dedup lock (prevents duplicate edge-tts runs)
_MAX_GEN_LOCKS = 200
_GEN_LOCK_TTL = 300  # 5 minutes
_tts_generation_locks: Dict[str, Tuple[asyncio.Lock, float]] = {}


def _get_generation_lock(key: str) -> asyncio.Lock:
    """Get or create a per-key lock for TTS generation deduplication."""
    now = time.monotonic()
    if key in _tts_generation_locks:
        lock, _ = _tts_generation_locks[key]
        _tts_generation_locks[key] = (lock, now)
        return lock

    if len(_tts_generation_locks) >= _MAX_GEN_LOCKS:
        expired = [
            k for k, (_, ts) in _tts_generation_locks.items()
            if now - ts > _GEN_LOCK_TTL
        ]
        for k in expired:
            del _tts_generation_locks[k]
        while len(_tts_generation_locks) >= _MAX_GEN_LOCKS:
            oldest_key = min(
                _tts_generation_locks,
                key=lambda k: _tts_generation_locks[k][1],
            )
            del _tts_generation_locks[oldest_key]

    lock = asyncio.Lock()
    _tts_generation_locks[key] = (lock, now)
    return lock


# =============================================================================
# TTS Voice Configuration
# =============================================================================

TTS_VOICES = {
    # US voices
    "aria": "en-US-AriaNeural",
    "guy": "en-US-GuyNeural",
    "jenny": "en-US-JennyNeural",
    "brian": "en-US-BrianNeural",
    "emma": "en-US-EmmaNeural",
    "andrew": "en-US-AndrewNeural",
    "ava": "en-US-AvaNeural",
    "ana": "en-US-AnaNeural",   # Child voice — frontend filters adult content before use
    "christopher": "en-US-ChristopherNeural",
    "eric": "en-US-EricNeural",
    "michelle": "en-US-MichelleNeural",
    "roger": "en-US-RogerNeural",
    "steffan": "en-US-SteffanNeural",
    # US Multilingual Neural — higher-fidelity model tier
    "ava-multi": "en-US-AvaMultilingualNeural",
    "emma-multi": "en-US-EmmaMultilingualNeural",
    "brian-multi": "en-US-BrianMultilingualNeural",
    "andrew-multi": "en-US-AndrewMultilingualNeural",
    # British voices
    "libby": "en-GB-LibbyNeural",
    "sonia": "en-GB-SoniaNeural",
    "ryan": "en-GB-RyanNeural",
    "thomas": "en-GB-ThomasNeural",
    "maisie": "en-GB-MaisieNeural",
    # Australian voices
    "natasha": "en-AU-NatashaNeural",
    "william": "en-AU-WilliamMultilingualNeural",
    # Canadian voices
    "clara": "en-CA-ClaraNeural",
    "liam": "en-CA-LiamNeural",
    # Irish voices
    "connor": "en-IE-ConnorNeural",
    "emily": "en-IE-EmilyNeural",
    # Indian English voices
    "neerja": "en-IN-NeerjaNeural",
    "neerja-expressive": "en-IN-NeerjaExpressiveNeural",
    "prabhat": "en-IN-PrabhatNeural",
    # New Zealand voices
    "mitchell": "en-NZ-MitchellNeural",
    "molly": "en-NZ-MollyNeural",
    # South African voices
    "leah": "en-ZA-LeahNeural",
    "luke": "en-ZA-LukeNeural",
    # Singapore voices
    "luna": "en-SG-LunaNeural",
    "wayne": "en-SG-WayneNeural",
    # Hong Kong voices
    "sam": "en-HK-SamNeural",
    "yan": "en-HK-YanNeural",
    # Kenya voices
    "asilia": "en-KE-AsiliaNeural",
    "chilemba": "en-KE-ChilembaNeural",
    # Nigeria voices
    "abeo": "en-NG-AbeoNeural",
    "ezinne": "en-NG-EzinneNeural",
    # Philippines voices
    "james": "en-PH-JamesNeural",
    "rosa": "en-PH-RosaNeural",
    # Tanzania voices
    "elimu": "en-TZ-ElimuNeural",
    "imani": "en-TZ-ImaniNeural",
    # Global neural voices selected as accented English news anchors
    "dalia": "es-MX-DaliaNeural",
    "jorge": "es-MX-JorgeNeural",
    "elvira": "es-ES-ElviraNeural",
    "ximena": "es-ES-XimenaNeural",
    "alvaro": "es-ES-AlvaroNeural",
    "vivienne": "fr-FR-VivienneMultilingualNeural",
    "remy": "fr-FR-RemyMultilingualNeural",
    "seraphina": "de-DE-SeraphinaMultilingualNeural",
    "florian": "de-DE-FlorianMultilingualNeural",
    "isabella": "it-IT-IsabellaNeural",
    "giuseppe": "it-IT-GiuseppeMultilingualNeural",
    "francisca": "pt-BR-FranciscaNeural",
    "thalita": "pt-BR-ThalitaMultilingualNeural",
    "swara": "hi-IN-SwaraNeural",
    "madhur": "hi-IN-MadhurNeural",
    "nanami": "ja-JP-NanamiNeural",
    "keita": "ja-JP-KeitaNeural",
    "sunhi": "ko-KR-SunHiNeural",
    "hyunsu": "ko-KR-HyunsuMultilingualNeural",
    "zariyah": "ar-SA-ZariyahNeural",
    "hamed": "ar-SA-HamedNeural",
    "xiaoxiao": "zh-CN-XiaoxiaoNeural",
    "yunyang": "zh-CN-YunyangNeural",
}

DEFAULT_VOICE = "aria"

# First-class local (Kokoro ONNX) voices, selectable from the player as an
# "On-device" group. IDs are namespaced with "local:" so the endpoint can
# branch: a local ID synthesizes via Kokoro directly, while an Edge ID keeps
# the edge-first chain with Kokoro fallback. Six American English voices,
# grade C+ or better upstream (af_heart/af_bella A-range, rest B/C+).
LOCAL_TTS_VOICES = {
    "local:af_heart": "af_heart",
    "local:af_bella": "af_bella",
    "local:af_sarah": "af_sarah",
    "local:am_fenrir": "am_fenrir",
    "local:am_michael": "am_michael",
    "local:am_puck": "am_puck",
}


def is_local_voice(voice_id: str) -> bool:
    """True for selectable on-device Kokoro voices (``local:`` namespace)."""
    return voice_id in LOCAL_TTS_VOICES


_CHILD_VOICE_IDS = frozenset({"ana", "maisie"})
_MALE_VOICE_IDS = frozenset({
    "guy", "brian", "andrew", "christopher", "eric", "roger", "steffan",
    "ryan", "thomas", "william", "liam", "connor", "prabhat", "mitchell",
    "luke", "wayne", "sam", "chilemba", "abeo", "james", "elimu", "jorge",
    "alvaro", "remy", "florian", "giuseppe", "madhur", "keita", "hyunsu",
    "hamed", "yunyang",
})


def is_english_capable_engine(engine: str) -> bool:
    """True when the Edge voice is trained to speak English."""
    return engine.startswith("en-") or "MultilingualNeural" in engine


def build_tts_voice_catalog() -> list:
    """Full TTS catalog for /tts/voices — one entry per TTS_VOICES engine."""
    catalog = []
    for voice_id, engine in TTS_VOICES.items():
        parts = engine.split("-")
        locale = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else engine
        catalog.append({
            "id": voice_id,
            "name": voice_id.replace("-", " ").title(),
            "gender": "Male" if voice_id in _MALE_VOICE_IDS else "Female",
            "locale": locale,
            "engine": engine,
            "english_capable": is_english_capable_engine(engine),
            "child": voice_id in _CHILD_VOICE_IDS,
        })
    return catalog


# =============================================================================
# Request Models
# =============================================================================

class TTSSyncRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=50000)
    voice: str = Field(default="aria")
    rate: str = Field(default="+0%")
    article_id: Optional[int] = Field(
        None, description="Article ID for TTS caching",
    )


class VoiceSubscriptionUpdate(BaseModel):
    voices: Dict[str, bool] = Field(
        ..., description="Map of voice_id -> is_enabled",
    )


# =============================================================================
# Helper Functions
# =============================================================================

_TTS_GENERATE_RETRIES = 1
_TTS_RETRY_DELAY_SEC = 0.6
_TTS_FIRST_AUDIO_TIMEOUT_SEC = 20.0
_TTS_CHUNK_TIMEOUT_SEC = 45.0


class TransientTTSError(Exception):
    """Microsoft edge-tts failed in a way that is worth retrying."""


def _is_retryable_edge_tts_error(exc: BaseException) -> bool:
    """True for empty-audio / websocket / connection blips from edge-tts."""
    if isinstance(exc, TransientTTSError):
        return True
    if isinstance(exc, (NoAudioReceived, WebSocketError, UnexpectedResponse)):
        return True
    msg = str(exc).lower()
    return (
        "no audio was received" in msg
        or "websocket" in msg
        or "connection" in msg
        or "timed out" in msg
        or "timeout" in msg
    )


def _tts_busy_http_exception() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="TTS service busy, try again shortly",
        headers={"Retry-After": "5"},
    )


async def _stream_one_tts(
    text: str, voice_name: str, rate: str,
    disconnect_check=None,
) -> tuple:
    """One edge-tts stream. Returns (audio_bytes, words); audio may be empty."""
    communicate = edge_tts.Communicate(
        text, voice_name, rate=rate, boundary="WordBoundary"
    )

    audio_chunks = []
    word_boundaries = []
    chunk_count = 0
    stream = communicate.stream().__aiter__()

    while True:
        wait = (
            _TTS_FIRST_AUDIO_TIMEOUT_SEC if not audio_chunks
            else _TTS_CHUNK_TIMEOUT_SEC
        )
        try:
            chunk = await asyncio.wait_for(stream.__anext__(), timeout=wait)
        except StopAsyncIteration:
            break
        except asyncio.TimeoutError:
            if audio_chunks:
                raise TransientTTSError("edge-tts stalled mid-stream")
            raise TransientTTSError("edge-tts stalled waiting for audio")

        if chunk["type"] == "audio":
            audio_chunks.append(chunk["data"])
            chunk_count += 1
            if disconnect_check and chunk_count % 20 == 0:
                if await disconnect_check():
                    logger.info("Client disconnected during TTS generation")
                    raise asyncio.CancelledError("Client disconnected")
        elif chunk["type"] == "WordBoundary":
            offset_sec = chunk["offset"] / 10_000_000
            duration_sec = chunk["duration"] / 10_000_000
            word_boundaries.append({
                "text": chunk["text"],
                "startTime": round(offset_sec, 3),
                "endTime": round(offset_sec + duration_sec, 3),
            })

    return b"".join(audio_chunks), word_boundaries


async def _generate_tts(
    text: str, voice_name: str, rate: str,
    disconnect_check=None,
    voice_id: Optional[str] = None,
) -> tuple:
    """Engine chain: edge-tts first, local Kokoro fallback.

    Returns (audio, words, engine) where engine is "edge" or "local" so the
    player UI can badge which engine rendered the playback.

    edge-tts being blocked (HTTP 403 handshake) or exhausting its retries
    counts toward a circuit breaker; while it is open edge is skipped so
    requests don't pay the timeout, and one probe per cooldown re-tests it.
    With no fallback model installed, behavior is unchanged (edge only, 503).
    """
    if voice_id is not None and is_local_voice(voice_id):
        # Explicit on-device selection: Kokoro directly, edge never touched.
        audio, words = await _generate_fallback_tts(
            text, voice_name, rate, voice_id, disconnect_check,
            kokoro_voice=LOCAL_TTS_VOICES[voice_id],
        )
        return audio, words, "local"
    can_fallback = tts_fallback.fallback_available()
    if can_fallback and not tts_fallback.EDGE_BREAKER.allow():
        audio, words = await _generate_fallback_tts(text, voice_name, rate, voice_id, disconnect_check)
        return audio, words, "local"
    try:
        audio, words = await _generate_edge_tts(text, voice_name, rate, disconnect_check)
    except Exception as exc:
        blocked = tts_fallback.is_edge_blocked_error(exc)
        if not (blocked or isinstance(exc, TransientTTSError)):
            raise
        if not can_fallback:
            if blocked:
                raise TransientTTSError(f"edge-tts blocked: {exc}") from exc
            raise
        tts_fallback.EDGE_BREAKER.record_failure()
        logger.warning("edge-tts failed (%s); using local TTS fallback", exc)
        audio, words = await _generate_fallback_tts(text, voice_name, rate, voice_id, disconnect_check)
        return audio, words, "local"
    tts_fallback.EDGE_BREAKER.record_success()
    return audio, words, "edge"


async def _generate_fallback_tts(
    text: str, voice_name: str, rate: str, voice_id: Optional[str],
    disconnect_check=None, kokoro_voice: Optional[str] = None,
) -> tuple:
    """Run the blocking local engine in the TTS thread pool.

    When disconnect_check is provided (an async callable returning bool),
    a watcher task polls it and trips the worker's cancel event, so a
    mid-synthesis client disconnect aborts at the next sentence boundary
    with asyncio.CancelledError — mirroring the edge-tts path.
    kokoro_voice selects an explicit Kokoro voice (local: IDs); otherwise
    the voice is mapped from the Edge voice and gender.
    """
    cancel = threading.Event()
    male = voice_id in _MALE_VOICE_IDS
    loop = asyncio.get_running_loop()

    async def _watch_disconnect() -> None:
        try:
            while not cancel.is_set():
                try:
                    if await disconnect_check():
                        logger.info("Client disconnected during fallback TTS generation")
                        cancel.set()
                        return
                except asyncio.CancelledError:
                    return
                except Exception:
                    logger.warning("disconnect_check failed; ignoring", exc_info=True)
                    return
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            pass

    watcher = asyncio.create_task(_watch_disconnect()) if disconnect_check else None
    try:
        return await loop.run_in_executor(
            _get_tts_executor(), tts_fallback.synthesize_fallback,
            text, voice_name, male, rate, cancel, kokoro_voice,
        )
    except BaseException:
        cancel.set()  # stop the worker thread at the next sentence boundary
        raise
    finally:
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass


async def _generate_edge_tts(
    text: str, voice_name: str, rate: str,
    disconnect_check=None,
) -> tuple:
    """Generate TTS audio and word boundaries via edge-tts.

    Retries once on empty audio / Microsoft websocket blips. If
    disconnect_check is provided (an async callable returning bool),
    it is called every 20 audio chunks. On disconnect, raises
    asyncio.CancelledError to release semaphores early.
    """
    last_error: Optional[BaseException] = None
    attempts = _TTS_GENERATE_RETRIES + 1

    for attempt in range(attempts):
        try:
            audio, words = await _stream_one_tts(
                text, voice_name, rate,
                disconnect_check=disconnect_check,
            )
            if audio:
                return audio, words
            last_error = TransientTTSError("edge-tts returned no audio")
        except Exception as exc:
            if tts_fallback.is_edge_blocked_error(exc):
                raise  # retrying a blocked handshake is pointless
            if not _is_retryable_edge_tts_error(exc):
                raise
            last_error = exc

        if attempt < attempts - 1:
            logger.warning(
                "TTS generate attempt %s/%s failed (%s); retrying",
                attempt + 1, attempts, last_error,
            )
            await asyncio.sleep(_TTS_RETRY_DELAY_SEC)

    raise TransientTTSError(str(last_error)) from last_error


async def _get_or_create_tts(
    article_id: int,
    voice: str,
    text: str,
    rate: str,
    user_id: int,
    audio_needed: bool = True,
    disconnect_check=None,
) -> tuple:
    """Get cached TTS or generate new one.

    Returns (audio_bytes_or_None, words, engine_or_None).
    When audio_needed=False and cache hit, skips reading audio file.
    Cache hits predate engine tracking, so engine is None for them.
    """
    voice_name = TTS_VOICES.get(voice.lower(), TTS_VOICES[DEFAULT_VOICE])
    text_hash = hashlib.md5(text.encode()).hexdigest()[:8]

    # C1: Dedup lock — concurrent requests for same article+voice wait
    gen_lock = _get_generation_lock(f"{article_id}:{voice}")

    async with gen_lock:
        # Check DB cache
        async with async_session_maker() as db:
            result = await db.execute(
                select(ArticleTTS).where(
                    ArticleTTS.article_id == article_id,
                    ArticleTTS.voice_id == voice,
                )
            )
            cached = result.scalars().first()

        if cached and cached.content_hash and cached.content_hash != text_hash:
            # Content genuinely changed — invalidate and regenerate
            old_path = TTS_CACHE_DIR / cached.audio_path
            if old_path.exists():
                old_path.unlink()
            async with async_session_maker() as db:
                await db.execute(
                    delete(ArticleTTS).where(
                        ArticleTTS.id == cached.id,
                    )
                )
                await db.commit()
            cached = None  # fall through to regeneration

        if cached:
            cache_path = TTS_CACHE_DIR / cached.audio_path
            if cache_path.exists():
                words = (
                    json.loads(cached.word_timings)
                    if cached.word_timings else []
                )
                # M1: Skip file read when caller only needs words
                if not audio_needed:
                    return None, words, None
                loop = asyncio.get_running_loop()
                audio_data = await loop.run_in_executor(
                    _get_tts_executor(), cache_path.read_bytes
                )
                return audio_data, words, None
            # File missing — regenerate below

        # Generate new TTS
        audio_data, words, engine = await _generate_tts(
            text, voice_name, rate,
            disconnect_check=disconnect_check,
            voice_id=voice,
        )
        if not audio_data:
            raise TransientTTSError("edge-tts returned no audio")

        # Save to filesystem (offloaded to thread pool — blocking I/O)
        article_dir = TTS_CACHE_DIR / str(article_id)
        audio_path = f"{article_id}/{voice}.mp3"
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            _get_tts_executor(),
            _write_tts_file, article_dir, TTS_CACHE_DIR, audio_path, audio_data,
        )

        # Save to DB
        async with async_session_maker() as db:
            # Upsert: delete old record if exists (file was missing)
            if cached:
                await db.execute(
                    delete(ArticleTTS).where(
                        ArticleTTS.article_id == article_id,
                        ArticleTTS.voice_id == voice,
                    )
                )
                await db.flush()

            tts_record = ArticleTTS(
                article_id=article_id,
                voice_id=voice,
                audio_path=audio_path,
                word_timings=json.dumps(words),
                file_size_bytes=len(audio_data),
                content_hash=text_hash,
                created_by_user_id=user_id,
            )
            try:
                db.add(tts_record)
                await db.commit()
            except IntegrityError:
                await db.rollback()
                # R1: Another request won the race — audio file already written

    # After generation, caller may not need audio bytes
    if not audio_needed:
        return None, words, engine
    return audio_data, words, engine


async def _update_tts_history(
    user_id: int, article_id: int, voice_id: str
):
    """Record the user's last-used voice for an article."""
    async with async_session_maker() as db:
        result = await db.execute(
            select(UserArticleTTSHistory).where(
                UserArticleTTSHistory.user_id == user_id,
                UserArticleTTSHistory.article_id == article_id,
            )
        )
        history = result.scalars().first()

        if history:
            history.last_voice_id = voice_id
            history.last_played_at = utcnow()
        else:
            history = UserArticleTTSHistory(
                user_id=user_id,
                article_id=article_id,
                last_voice_id=voice_id,
            )
            db.add(history)

        await db.commit()


# =============================================================================
# Endpoints
# =============================================================================

@router.get("/tts/voices")
async def get_tts_voices(current_user: User = Depends(get_current_user)):
    """Get the full TTS catalog, including English-capability flags."""
    return {
        "voices": build_tts_voice_catalog(),
        "default": DEFAULT_VOICE,
    }


@router.post("/tts-sync")
async def text_to_speech_with_sync(
    body: TTSSyncRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """
    Convert text to speech with word-level timing.

    If article_id is provided, caches the result and returns an audio_url
    (streaming via /tts/audio/{id}/{voice}) instead of base64 to save
    bandwidth and memory.
    Falls back to base64 when no article_id is given.
    """
    text = body.text
    voice = body.voice.lower()
    rate = body.rate

    # S1: Validate voice against known voices to prevent path traversal
    if voice not in TTS_VOICES and not is_local_voice(voice):
        raise HTTPException(status_code=400, detail="Unknown voice")

    voice_name = TTS_VOICES.get(voice, voice)

    # R2: Strict rate validation — must be +/-NNN%
    if not re.match(r'^[+-]\d{1,3}%$', rate):
        rate = "+0%"

    user_semaphore = _get_user_tts_semaphore(current_user.id)

    async def _check_disconnect():
        return await request.is_disconnected()

    try:
        async with asyncio.timeout(90):
            async with user_semaphore:
                async with _tts_semaphore:
                    if body.article_id:
                        # M1: Don't read audio into memory — return URL
                        _, words, engine = await _get_or_create_tts(
                            body.article_id, voice, text, rate,
                            current_user.id,
                            audio_needed=False,
                            disconnect_check=_check_disconnect,
                        )
                        # Record history
                        await _update_tts_history(
                            current_user.id, body.article_id, voice,
                        )
                        # Cache-buster: hash of text content so
                        # browser refetches when article content changes
                        text_hash = hashlib.md5(
                            text[:200].encode()
                        ).hexdigest()[:8]
                        response = {
                            "audio_url": (
                                f"/api/news/tts/audio/"
                                f"{body.article_id}/{voice}"
                                f"?v={text_hash}"
                            ),
                            "words": words,
                            "voice": voice,
                            "rate": rate,
                        }
                        # Cache hits predate engine tracking — omit it there
                        # so the UI never guesses.
                        if engine is not None:
                            response["engine"] = engine
                        return response
                    else:
                        audio_data, words, engine = await _generate_tts(
                            text, voice_name, rate,
                            disconnect_check=_check_disconnect,
                            voice_id=voice,
                        )
                        audio_base64 = base64.b64encode(
                            audio_data
                        ).decode("utf-8")
                        return {
                            "audio": audio_base64,
                            "words": words,
                            "voice": voice,
                            "rate": rate,
                            "engine": engine,
                        }

    except asyncio.CancelledError:
        logger.info(
            f"TTS cancelled (client disconnect) for user {current_user.id}"
        )
        return {"error": "cancelled"}
    except TimeoutError:
        raise _tts_busy_http_exception()
    except TransientTTSError as e:
        logger.warning(f"TTS sync transient failure: {e}")
        raise _tts_busy_http_exception()
    except Exception as e:
        logger.error(f"TTS sync generation error: {e}")
        raise HTTPException(
            status_code=500, detail="TTS generation failed"
        )


@router.get("/tts/article/{article_id}/voices")
async def get_cached_voices_for_article(
    article_id: int,
    current_user: User = Depends(get_current_user),
):
    """List voice_ids that have cached TTS for an article."""
    async with async_session_maker() as db:
        result = await db.execute(
            select(ArticleTTS.voice_id).where(
                ArticleTTS.article_id == article_id
            )
        )
        voices = [row[0] for row in result.all()]
    return {"article_id": article_id, "cached_voices": voices}


@router.get("/tts/history/{article_id}")
async def get_tts_history_for_article(
    article_id: int,
    current_user: User = Depends(get_current_user),
):
    """Get user's last-used voice for an article."""
    async with async_session_maker() as db:
        result = await db.execute(
            select(UserArticleTTSHistory).where(
                UserArticleTTSHistory.user_id == current_user.id,
                UserArticleTTSHistory.article_id == article_id,
            )
        )
        history = result.scalars().first()

    if history:
        return {
            "article_id": article_id,
            "last_voice_id": history.last_voice_id,
            "last_played_at": history.last_played_at.isoformat() + "Z",
        }
    return {"article_id": article_id, "last_voice_id": None}


@router.get("/tts/audio/{article_id}/{voice_id}")
async def serve_tts_audio(
    article_id: int,
    voice_id: str,
    current_user: User = Depends(get_current_user),
):
    """Serve cached TTS MP3 file directly."""
    async with async_session_maker() as db:
        result = await db.execute(
            select(ArticleTTS).where(
                ArticleTTS.article_id == article_id,
                ArticleTTS.voice_id == voice_id,
            )
        )
        cached = result.scalars().first()

    if not cached:
        raise HTTPException(status_code=404, detail="TTS not found")

    filepath = TTS_CACHE_DIR / cached.audio_path
    # S2: Ensure resolved path stays within TTS cache directory
    if not filepath.resolve().is_relative_to(TTS_CACHE_DIR.resolve()):
        raise HTTPException(status_code=400, detail="Invalid audio path")
    if not filepath.exists():
        raise HTTPException(
            status_code=404, detail="TTS file missing"
        )

    return FileResponse(
        filepath,
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=604800"},
    )


@router.get("/tts/voice-subscriptions")
async def get_voice_subscriptions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get user's voice subscription preferences."""
    result = await db.execute(
        select(UserVoiceSubscription).where(
            UserVoiceSubscription.user_id == current_user.id
        )
    )
    subs = result.scalars().all()
    return {
        "voices": {s.voice_id: s.is_enabled for s in subs},
    }


@router.put("/tts/voice-subscriptions")
async def update_voice_subscriptions(
    body: VoiceSubscriptionUpdate,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
    db: AsyncSession = Depends(get_db),
):
    """Batch update user's voice subscription preferences."""
    for voice_id, is_enabled in body.voices.items():
        if voice_id not in TTS_VOICES:
            continue

        result = await db.execute(
            select(UserVoiceSubscription).where(
                UserVoiceSubscription.user_id == current_user.id,
                UserVoiceSubscription.voice_id == voice_id,
            )
        )
        sub = result.scalars().first()

        if sub:
            sub.is_enabled = is_enabled
        else:
            sub = UserVoiceSubscription(
                user_id=current_user.id,
                voice_id=voice_id,
                is_enabled=is_enabled,
            )
            db.add(sub)

    await db.commit()
    return {"message": "Voice preferences updated"}


class TTSPrepareRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=50000)
    voice: str = Field(default="aria")
    rate: str = Field(default="+0%")
    article_id: int = Field(..., description="Article ID (required for cache)")


@router.post("/tts/prepare")
async def prepare_tts(
    body: TTSPrepareRequest,
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    """Pre-generate TTS for an article without returning audio.

    Used by the frontend to prefetch the next article's TTS while
    the current article is playing, eliminating loading gaps.
    """
    voice = body.voice.lower()
    rate = body.rate

    if voice not in TTS_VOICES and not is_local_voice(voice):
        raise HTTPException(status_code=400, detail="Unknown voice")

    if not re.match(r'^[+-]\d{1,3}%$', rate):
        rate = "+0%"

    user_semaphore = _get_user_tts_semaphore(current_user.id)

    # Non-blocking: if user already has TTS in flight, skip prefetch
    try:
        await asyncio.wait_for(user_semaphore.acquire(), timeout=0.5)
    except asyncio.TimeoutError:
        return {"ok": True}  # User has TTS in flight, skip silently

    try:
        async with asyncio.timeout(60):
            async with _tts_semaphore:
                await _get_or_create_tts(
                    body.article_id, voice, body.text, rate,
                    current_user.id,
                    audio_needed=False,
                )
                return {"ok": True}

    except TimeoutError:
        raise _tts_busy_http_exception()
    except TransientTTSError as e:
        logger.warning(f"TTS prepare transient failure: {e}")
        raise _tts_busy_http_exception()
    except Exception as e:
        logger.error(f"TTS prepare error: {e}")
        raise HTTPException(
            status_code=500, detail="TTS preparation failed"
        )
    finally:
        user_semaphore.release()


# =============================================================================
# TTS Cleanup (called when articles are deleted)
# =============================================================================

async def cleanup_tts_for_articles(article_ids: List[int]):
    """Remove TTS cache files and DB records for deleted articles."""
    if not article_ids:
        return

    async with async_session_maker() as db:
        await db.execute(
            delete(ArticleTTS).where(
                ArticleTTS.article_id.in_(article_ids)
            )
        )
        await db.execute(
            delete(UserArticleTTSHistory).where(
                UserArticleTTSHistory.article_id.in_(article_ids)
            )
        )
        await db.commit()

    # Remove cache directories
    for aid in article_ids:
        cache_dir = TTS_CACHE_DIR / str(aid)
        if cache_dir.exists():
            try:
                shutil.rmtree(cache_dir)
            except OSError as e:
                logger.warning(f"Failed to remove TTS cache for article {aid}: {e}")
