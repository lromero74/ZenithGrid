"""
Tests for backend/app/services/ai_drift_monitor.py

Daily AI-provider drift monitor: list-models liveness checks, failure
rollups from the structured failure log, persisted per-provider status,
and one trader log line per state change (never per-check spam).

All provider HTTP is mocked -- no real API calls (network guard enforced).
"""

import contextlib
import json
import logging
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import AIProviderCredential, Settings, User
from app.utils.timeutil import utcnow


def _exc(status=None, message="boom"):
    """Build a fake provider SDK error with optional status_code."""
    err = Exception(message)
    if status is not None:
        err.status_code = status
    return err


@pytest.fixture
def drift_sm(async_engine):
    """Session maker bound to the isolated test engine."""
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)


async def _read_setting(drift_sm, key):
    async with drift_sm() as db:
        row = (await db.execute(select(Settings).where(Settings.key == key))).scalars().first()
        return json.loads(row.value) if row and row.value else None


# ---------------------------------------------------------------------------
# classify_ai_error
# ---------------------------------------------------------------------------


class TestClassifyAiError:
    """Error-class mapping for provider SDK exceptions."""

    @pytest.mark.asyncio
    async def test_400_with_credit_message_yields_credit_exhausted(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(400, "insufficient credits: billing exhausted")) == "credit_exhausted"

    @pytest.mark.asyncio
    async def test_402_yields_credit_exhausted(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(402, "Payment Required")) == "credit_exhausted"

    @pytest.mark.asyncio
    async def test_401_yields_unauthorized(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(401, "invalid api key")) == "unauthorized"

    @pytest.mark.asyncio
    async def test_403_yields_forbidden(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(403, "team access denied")) == "forbidden"

    @pytest.mark.asyncio
    async def test_404_yields_not_found(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(404, "model not found")) == "not_found"

    @pytest.mark.asyncio
    async def test_429_yields_rate_limited(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(429, "too many requests")) == "rate_limited"

    @pytest.mark.asyncio
    async def test_plain_exception_yields_unknown(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(Exception("connection reset")) == "unknown"

    @pytest.mark.asyncio
    async def test_status_attr_wins_over_message_text(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(429, "Error code: 404 in body text")) == "rate_limited"

    @pytest.mark.asyncio
    async def test_plain_400_without_billing_words_yields_bad_request(self):
        from app.services.ai_drift_monitor import classify_ai_error
        assert classify_ai_error(_exc(400, "invalid max_tokens")) == "bad_request"


# ---------------------------------------------------------------------------
# record_ai_failure + rollup_ai_failures
# ---------------------------------------------------------------------------


class TestRecordAndRollup:
    """Structured failure log: write path and windowed rollup."""

    @pytest.mark.asyncio
    async def test_recorded_failures_roll_up_by_class(self, drift_sm):
        from app.services.ai_drift_monitor import record_ai_failure, rollup_ai_failures
        await record_ai_failure("groq", _exc(404, "model not found"), session_maker=drift_sm)
        await record_ai_failure("groq", _exc(404, "model not found"), session_maker=drift_sm)
        await record_ai_failure("groq", _exc(429, "slow down"), session_maker=drift_sm)
        async with drift_sm() as db:
            counts = await rollup_ai_failures(db, days=7)
        assert counts["groq"]["not_found"] == 2
        assert counts["groq"]["rate_limited"] == 1
        assert counts["claude"] == {}

    @pytest.mark.asyncio
    async def test_old_events_outside_window_ignored(self, drift_sm):
        from app.services.ai_drift_monitor import FAILURES_KEY, rollup_ai_failures
        stale = (utcnow() - timedelta(days=30)).isoformat()
        async with drift_sm() as db:
            db.add(Settings(key=FAILURES_KEY, value=json.dumps([{"p": "grok", "e": "forbidden", "ts": stale}])))
            await db.commit()
        async with drift_sm() as db:
            counts = await rollup_ai_failures(db, days=7)
        assert counts["grok"] == {}

    @pytest.mark.asyncio
    async def test_events_capped_at_max(self, drift_sm):
        from app.services.ai_drift_monitor import MAX_FAILURE_EVENTS, record_ai_failure
        async with drift_sm() as db:
            seed = [{"p": "openai", "e": "rate_limited", "ts": utcnow().isoformat()}
                    for _ in range(MAX_FAILURE_EVENTS + 5)]
            db.add(Settings(key="ai_drift_failures", value=json.dumps(seed)))
            await db.commit()
        await record_ai_failure("openai", _exc(429, "slow"), session_maker=drift_sm)
        stored = await _read_setting(drift_sm, "ai_drift_failures")
        assert len(stored) <= MAX_FAILURE_EVENTS

    @pytest.mark.asyncio
    async def test_record_never_raises_when_db_broken(self, caplog):
        from app.services.ai_drift_monitor import record_ai_failure

        class _BrokenMaker:
            def __call__(self):
                return self

            async def __aenter__(self):
                raise RuntimeError("db down")

            async def __aexit__(self, *exc):
                return False

        with caplog.at_level(logging.ERROR):
            await record_ai_failure("groq", _exc(404, "x"), session_maker=_BrokenMaker())
        # Failure logging must never break the caller.


# ---------------------------------------------------------------------------
# extract_model_ids
# ---------------------------------------------------------------------------


class TestExtractModelIds:
    """Pure parsing of list-models payloads per provider shape."""

    @pytest.mark.asyncio
    async def test_openai_payload_extracts_ids(self):
        from app.services.ai_drift_monitor import extract_model_ids
        payload = {"data": [{"id": "gpt-4o-mini"}, {"id": "gpt-4-turbo-preview"}]}
        live, retired = extract_model_ids("openai", payload)
        assert live == {"gpt-4o-mini", "gpt-4-turbo-preview"}
        assert retired == set()

    @pytest.mark.asyncio
    async def test_gemini_payload_strips_models_prefix(self):
        from app.services.ai_drift_monitor import extract_model_ids
        payload = {"models": [{"name": "models/gemini-3.8-flash"}, {"name": "models/gemini-1.5-pro"}]}
        live, retired = extract_model_ids("gemini", payload)
        assert "gemini-3.8-flash" in live

    @pytest.mark.asyncio
    async def test_deprecated_flag_lands_in_retired(self):
        from app.services.ai_drift_monitor import extract_model_ids
        payload = {"data": [{"id": "llama-3.3-70b-versatile", "deprecated": True}]}
        live, retired = extract_model_ids("groq", payload)
        assert live == set()
        assert retired == {"llama-3.3-70b-versatile"}


# ---------------------------------------------------------------------------
# run_ai_drift_check_once
# ---------------------------------------------------------------------------


def _patch_key(provider, value):
    """Patch one system API key on app.config.settings."""
    from app import config
    attr = {"claude": "anthropic_api_key", "openai": "openai_api_key",
            "gemini": "gemini_api_key", "grok": "grok_api_key",
            "groq": "groq_api_key"}[provider]
    return patch.object(config.settings, attr, value)


@contextlib.contextmanager
def _no_system_keys():
    """Clear ALL system API keys on app.config.settings.

    The repo's backend/.env on a dev machine may hold real provider keys,
    which pydantic loads relative to CWD -- so tests asserting "no key
    anywhere" must establish that precondition themselves instead of
    depending on ambient state (repo root has no .env, backend/ does).
    """
    from app import config
    attrs = ["anthropic_api_key", "openai_api_key",
             "gemini_api_key", "grok_api_key", "groq_api_key"]
    with contextlib.ExitStack() as stack:
        for attr in attrs:
            stack.enter_context(patch.object(config.settings, attr, ""))
        yield


class TestRunCheck:
    """End-to-end daily check with mocked HTTP."""

    @pytest.mark.asyncio
    async def test_retired_model_marks_degraded_with_reason(self, drift_sm):
        from app.services import ai_drift_monitor as m
        payload = {"data": [{"id": "openai/gpt-oss-20b"}]}  # our 120b ID gone
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload)):
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        entry = result["groq"]
        assert entry["status"] == "degraded"
        assert entry["model_live"] is False
        assert "qwen/qwen3.8-27b" in (entry["reason"] or "")

    @pytest.mark.asyncio
    async def test_healthy_model_and_no_errors_marks_ok(self, drift_sm):
        from app.services import ai_drift_monitor as m
        payload = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "qwen/qwen3.8-27b"}]}
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload)):
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        assert result["groq"]["status"] == "ok"
        assert result["groq"]["model_live"] is True

    @pytest.mark.asyncio
    async def test_network_failure_marks_unknown_not_degraded(self, drift_sm):
        from app.services import ai_drift_monitor as m
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(side_effect=ConnectionError("down"))):
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        assert result["groq"]["status"] == "unknown"
        assert result["groq"]["model_live"] is None

    @pytest.mark.asyncio
    async def test_rejected_key_marks_degraded(self, drift_sm):
        from app.services import ai_drift_monitor as m
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(side_effect=_exc(401, "invalid key"))):
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        entry = result["groq"]
        assert entry["status"] == "degraded"
        assert entry["last_error_class"] == "unauthorized"

    @pytest.mark.asyncio
    async def test_unconfigured_when_no_key_anywhere(self, drift_sm):
        from app.services import ai_drift_monitor as m
        fetch = AsyncMock()
        with _no_system_keys(), patch.object(m, "_fetch_model_list", fetch):
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        assert result["groq"]["status"] == "unconfigured"
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_user_key_only_is_not_unconfigured(self, drift_sm):
        from app.services import ai_drift_monitor as m
        async with drift_sm() as db:
            user = User(email="drift@example.com", hashed_password="x", is_active=True)
            db.add(user)
            await db.flush()
            db.add(AIProviderCredential(user_id=user.id, provider="groq",
                                        api_key="user-key", is_active=True))
            await db.commit()
        fetch = AsyncMock()
        with _no_system_keys(), patch.object(m, "_fetch_model_list", fetch):
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        assert result["groq"]["status"] == "ok"  # no errors; model check skipped w/o system key
        assert result["groq"]["model_live"] is None
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_hard_error_rollup_marks_degraded_despite_live_model(self, drift_sm):
        from app.services import ai_drift_monitor as m
        payload = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "qwen/qwen3.8-27b"}]}
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload)):
            await m.record_ai_failure("groq", _exc(404, "model not found"), session_maker=drift_sm)
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        entry = result["groq"]
        assert entry["status"] == "degraded"
        assert entry["model_live"] is True
        assert entry["last_error_class"] == "not_found"

    @pytest.mark.asyncio
    async def test_single_rate_limit_below_threshold_stays_ok(self, drift_sm):
        from app.services import ai_drift_monitor as m
        payload = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "qwen/qwen3.8-27b"}]}
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload)):
            await m.record_ai_failure("groq", _exc(429, "slow"), session_maker=drift_sm)
            result = await m.run_ai_drift_check_once(session_maker=drift_sm)
        assert result["groq"]["status"] == "ok"

    @pytest.mark.asyncio
    async def test_state_change_logs_once_then_silent_on_steady(self, drift_sm, caplog):
        from app.services import ai_drift_monitor as m
        payload_missing = {"data": [{"id": "something-else"}]}
        payload_ok = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "qwen/qwen3.8-27b"}]}

        def _groq_transitions():
            return [r for r in caplog.records if "provider 'groq' status" in r.message]

        with _patch_key("groq", "sys-key"):
            with patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload_missing)):
                with caplog.at_level(logging.WARNING, logger="app.services.ai_drift_monitor"):
                    await m.run_ai_drift_check_once(session_maker=drift_sm)
                    first_count = len(_groq_transitions())
                    await m.run_ai_drift_check_once(session_maker=drift_sm)
                    steady_count = len(_groq_transitions())
            assert first_count == 1
            assert steady_count == 1  # no per-check spam
            with patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload_ok)):
                with caplog.at_level(logging.WARNING, logger="app.services.ai_drift_monitor"):
                    caplog.clear()
                    await m.run_ai_drift_check_once(session_maker=drift_sm)
                    recovered = _groq_transitions()
            assert len(recovered) == 1  # exactly one line on recovery

    @pytest.mark.asyncio
    async def test_since_set_on_change_and_kept_on_steady(self, drift_sm):
        from app.services import ai_drift_monitor as m
        payload_missing = {"data": [{"id": "something-else"}]}
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload_missing)):
            first = await m.run_ai_drift_check_once(session_maker=drift_sm)
            second = await m.run_ai_drift_check_once(session_maker=drift_sm)
        assert first["groq"]["since"] is not None
        assert second["groq"]["since"] == first["groq"]["since"]

    @pytest.mark.asyncio
    async def test_status_persisted_to_settings(self, drift_sm):
        from app.services import ai_drift_monitor as m
        payload = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "qwen/qwen3.8-27b"}]}
        with _patch_key("groq", "sys-key"), \
                patch.object(m, "_fetch_model_list", new=AsyncMock(return_value=payload)):
            await m.run_ai_drift_check_once(session_maker=drift_sm)
        stored = await _read_setting(drift_sm, "ai_drift_status")
        assert stored["providers"]["groq"]["status"] == "ok"
