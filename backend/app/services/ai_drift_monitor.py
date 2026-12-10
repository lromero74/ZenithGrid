"""
AI provider drift monitor.

Report insights try claude -> openai -> gemini -> grok -> groq and fail
silently into blank sections when every provider is broken differently
(dead credits, prepay 402s, team 403s, retired model IDs). This module runs
a daily, inference-free check per provider and persists the result so the
AI providers settings UI can show status dots:

(a) list-models liveness: call each provider's free list-models endpoint
    and verify our configured model IDs still exist and aren't flagged
    deprecated/retired. No inference spend, no paid ping calls.
(b) failure rollup: count recent AI failures by error class
    (credit_exhausted / unauthorized / forbidden / not_found /
    rate_limited) from the structured failure log written at each report
    AI failure site (see record_ai_failure).

Persistence is two Settings rows (no migration): ``ai_drift_failures`` (a
capped JSON event list) and ``ai_drift_status`` (per-provider status map).
State changes log exactly ONE trader log line; steady states stay silent.
Providers without any configured key report "unconfigured", and a failed
list-models call (network) reports "unknown" -- neither is "failing".
Never logs key material: only provider names, statuses and error classes.
"""

import json
import logging
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AIProviderCredential, Settings
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

# Providers covered by the drift check (report fallback chain order).
MONITORED_PROVIDERS = ("claude", "openai", "gemini", "grok", "groq")

# Report-fallback order name -> get_ai_client() provider name.
_CLIENT_PROVIDER_NAMES = {
    "claude": "anthropic",
    "openai": "openai",
    "gemini": "gemini",
    "grok": "grok",
    "groq": "groq",
}

# System settings attribute holding each provider's key.
_SYSTEM_KEY_ATTRS = {
    "claude": "anthropic_api_key",
    "openai": "openai_api_key",
    "gemini": "gemini_api_key",
    "grok": "grok_api_key",
    "groq": "groq_api_key",
}

FAILURE_WINDOW_DAYS = 7
# Hard failures: a single one inside the window marks the provider degraded.
HARD_ERROR_CLASSES = frozenset({"credit_exhausted", "unauthorized", "forbidden", "not_found", "bad_request"})
# Soft failures: rate limits only degrade after repeated hits.
RATE_LIMIT_THRESHOLD = 3
RATE_LIMITED_CLASS = "rate_limited"

MAX_FAILURE_EVENTS = 500

STATUS_KEY = "ai_drift_status"
FAILURES_KEY = "ai_drift_failures"
STATUS_SCHEMA_VERSION = 1

_LIST_MODELS_TIMEOUT_S = 10.0

_STATUS_RE = re.compile(r"\b(400|401|402|403|404|429)\b")
_BILLING_WORDS_RE = re.compile(r"credit|billing|insufficient|quota|payment|balance|prepay", re.IGNORECASE)


def classify_ai_error(exc: BaseException) -> str:
    """Map a provider SDK exception to a drift error class.

    Prefers ``status_code`` (anthropic/openai SDK errors, httpx
    HTTPStatusError via ``.response``); falls back to scanning the message
    for a status code or billing keywords. Never includes key material --
    callers log only the returned class.
    """
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    message = str(exc)
    if status is None:
        match = _STATUS_RE.search(message)
        status = int(match.group(1)) if match else None
    try:
        code = int(status) if status is not None else None
    except (TypeError, ValueError):
        code = None
    if code == 402 or (code == 400 and _BILLING_WORDS_RE.search(message)):
        return "credit_exhausted"
    if code == 401:
        return "unauthorized"
    if code == 403:
        return "forbidden"
    if code == 404:
        return "not_found"
    if code == 429:
        return RATE_LIMITED_CLASS
    if code == 400:
        return "bad_request"
    return "unknown"


def expected_model_ids() -> Dict[str, List[str]]:
    """Model IDs actually used per provider (union of both AI call sites).

    Read live from the canonical constants so a model bump never needs a
    second edit here.
    """
    from app.services.ai_model_ids import AI_ANALYSIS_MODEL_IDS, REPORT_MODEL_IDS

    out: Dict[str, List[str]] = {}
    for provider in MONITORED_PROVIDERS:
        ids = {REPORT_MODEL_IDS[provider], AI_ANALYSIS_MODEL_IDS[_CLIENT_PROVIDER_NAMES[provider]]}
        out[provider] = sorted(ids)
    return out


def extract_model_ids(provider: str, payload: Any) -> Tuple[set, set]:
    """Split a list-models payload into (live_ids, retired_ids).

    Handles OpenAI-compatible ``{"data": [{"id": ...}]}`` (anthropic,
    openai, grok, groq) and Gemini's ``{"models": [{"name":
    "models/<id>"}]}``. Entries flagged deprecated/retired land in the
    retired set even when still listed.
    """
    live: set = set()
    retired: set = set()
    if not isinstance(payload, dict):
        return live, retired
    entries = payload.get("data", payload.get("models", []))
    if not isinstance(entries, list):
        return live, retired
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        if provider == "gemini" and raw_id is None:
            name = entry.get("name", "")
            raw_id = name.split("/", 1)[1] if "/" in str(name) else name or None
        if not raw_id:
            continue
        model_id = str(raw_id)
        status = str(entry.get("status", "")).lower()
        if entry.get("deprecated") is True or status in {"deprecated", "retired"}:
            retired.add(model_id)
        else:
            live.add(model_id)
    return live, retired


async def _fetch_model_list(provider: str, api_key: str) -> Any:
    """GET a provider's free list-models endpoint. Raises on any failure."""
    import httpx

    headers: Dict[str, str] = {}
    params: Dict[str, str] = {}
    if provider == "claude":
        url = "https://api.anthropic.com/v1/models"
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    elif provider == "openai":
        url = "https://api.openai.com/v1/models"
        headers = {"Authorization": f"Bearer {api_key}"}
    elif provider == "gemini":
        url = "https://api.generativelanguage.googleapis.com/v1beta/models"
        params = {"key": api_key}
    elif provider == "grok":
        url = "https://api.x.ai/v1/models"
        headers = {"Authorization": f"Bearer {api_key}"}
    elif provider == "groq":
        url = "https://api.groq.com/openai/v1/models"
        headers = {"Authorization": f"Bearer {api_key}"}
    else:
        raise ValueError(f"Unsupported AI provider: {provider}")
    async with httpx.AsyncClient(timeout=_LIST_MODELS_TIMEOUT_S) as client:
        response = await client.get(url, headers=headers, params=params or None)
        response.raise_for_status()
        return response.json()


async def _check_model_liveness(provider: str, api_key: str) -> Tuple[Optional[bool], Optional[str], str]:
    """Verify expected model IDs against the provider's model list.

    Returns (model_live, error_class, detail): model_live is True/False, or
    None when the check itself failed. A 401/403 means the key is dead, so
    it degrades with that class; any other fetch failure is "unknown".
    """
    expected = expected_model_ids()[provider]
    try:
        payload = await _fetch_model_list(provider, api_key)
    except Exception as exc:  # network, timeout, endpoint quirk -- not "failing"
        error_class = classify_ai_error(exc)
        if error_class in {"unauthorized", "forbidden"}:
            return False, error_class, f"system key rejected ({error_class})"
        return None, None, "model list unreachable"
    live, retired = extract_model_ids(provider, payload)
    missing = [mid for mid in expected if mid not in live]
    retired_hits = [mid for mid in expected if mid in retired]
    if retired_hits:
        return False, None, f"model retired: {', '.join(retired_hits)}"
    if missing:
        return False, None, f"model not in provider list: {', '.join(missing)}"
    return True, None, f"models live: {', '.join(expected)}"


async def record_ai_failure(
    provider: str,
    error: Any,
    session_maker=None,
) -> None:
    """Append one AI failure event to the structured failure log.

    Called at each report-AI failure site alongside the existing warning
    line. Opens its own session so it never interferes with the caller's
    transaction, and never raises so failure logging can't break reporting.
    """
    try:
        error_class = error if isinstance(error, str) else classify_ai_error(error)
        if isinstance(error_class, str) and error_class not in {
            "credit_exhausted", "unauthorized", "forbidden", "not_found",
            "bad_request", RATE_LIMITED_CLASS, "unknown",
        }:
            error_class = "unknown"
        if session_maker is None:
            from app.database import async_session_maker as session_maker
        cutoff = utcnow() - timedelta(days=FAILURE_WINDOW_DAYS + 1)
        async with session_maker() as db:
            row = (await db.execute(select(Settings).where(Settings.key == FAILURES_KEY))).scalars().first()
            events: List[dict] = []
            if row and row.value:
                try:
                    events = json.loads(row.value) or []
                except (json.JSONDecodeError, TypeError):
                    events = []
            events = [e for e in events if isinstance(e, dict) and e.get("ts", "") >= cutoff.isoformat()]
            events.append({"p": provider, "e": error_class, "ts": utcnow().isoformat()})
            events = events[-MAX_FAILURE_EVENTS:]
            if row is None:
                db.add(Settings(key=FAILURES_KEY, value=json.dumps(events), value_type="string"))
            else:
                row.value = json.dumps(events)
            await db.commit()
    except Exception as exc:
        logger.error("AI drift monitor: failed to record %s failure: %s", provider, type(exc).__name__)


async def _recent_events(db: AsyncSession, days: int = FAILURE_WINDOW_DAYS) -> List[dict]:
    """Failure events inside the window, oldest first."""
    row = (await db.execute(select(Settings).where(Settings.key == FAILURES_KEY))).scalars().first()
    if not row or not row.value:
        return []
    try:
        events = json.loads(row.value) or []
    except (json.JSONDecodeError, TypeError):
        return []
    cutoff = (utcnow() - timedelta(days=days)).isoformat()
    return [e for e in events if isinstance(e, dict) and e.get("ts", "") >= cutoff]


async def rollup_ai_failures(db: AsyncSession, days: int = FAILURE_WINDOW_DAYS) -> Dict[str, Dict[str, int]]:
    """Count recent failures per provider per error class."""
    counts: Dict[str, Dict[str, int]] = {p: {} for p in MONITORED_PROVIDERS}
    for event in await _recent_events(db, days):
        provider, error_class = event.get("p"), event.get("e")
        if provider in counts and error_class:
            counts[provider][error_class] = counts[provider].get(error_class, 0) + 1
    return counts


async def _providers_with_user_keys(db: AsyncSession) -> set:
    """Providers with at least one active user credential (no key material read)."""
    rows = (await db.execute(
        select(AIProviderCredential.provider).where(
            AIProviderCredential.is_active.is_(True),
            AIProviderCredential.api_key.isnot(None),
        )
    )).all()
    return {row[0] for row in rows}


async def read_drift_status(db: AsyncSession) -> Dict[str, dict]:
    """Previously persisted per-provider status map ({} when never checked)."""
    row = (await db.execute(select(Settings).where(Settings.key == STATUS_KEY))).scalars().first()
    if not row or not row.value:
        return {}
    try:
        stored = json.loads(row.value) or {}
    except (json.JSONDecodeError, TypeError):
        return {}
    providers = stored.get("providers")
    return providers if isinstance(providers, dict) else {}


async def get_drift_status_map(db: AsyncSession) -> Dict[str, dict]:
    """Status map for the settings UI endpoint (same store the job writes)."""
    return await read_drift_status(db)


def _derive_status(
    *,
    has_key: bool,
    model_live: Optional[bool],
    list_error_class: Optional[str],
    model_check_skipped: bool,
    expected: List[str],
    counts: Dict[str, int],
    latest_class: Optional[str],
) -> Tuple[str, Optional[str], Optional[str]]:
    """Derive (status, reason, last_error_class) for one provider."""
    if not has_key:
        return "unconfigured", "No API key configured", None
    if list_error_class in {"unauthorized", "forbidden"}:
        return "degraded", f"System key rejected ({list_error_class})", list_error_class
    hard = {cls: n for cls, n in counts.items() if cls in HARD_ERROR_CLASSES and n > 0}
    limited = counts.get(RATE_LIMITED_CLASS, 0)
    if model_live is False:
        detail = f" ({hard_summary(hard)})" if hard else ""
        return "degraded", f"{_model_detail(expected)}{detail}", latest_class
    if hard or limited >= RATE_LIMIT_THRESHOLD:
        parts = hard_summary(hard)
        if limited >= RATE_LIMIT_THRESHOLD:
            parts = f"{parts}, " if parts else ""
            parts += f"{RATE_LIMITED_CLASS} x{limited}"
        return "degraded", f"Recent AI errors ({FAILURE_WINDOW_DAYS}d): {parts}", latest_class
    if model_live is None:
        if counts:
            parts = hard_summary(counts)
            return "degraded", f"Recent AI errors ({FAILURE_WINDOW_DAYS}d): {parts}", latest_class
        if model_check_skipped:
            return "ok", "No system key; model check skipped, no recent errors", None
        return "unknown", "Model check unreachable, no recent errors", None
    return "ok", f"Models live ({', '.join(expected)}), no recent errors", None


def hard_summary(counts: Dict[str, int]) -> str:
    """Compact 'class xN' summary for tooltip text."""
    return ", ".join(f"{cls} x{n}" for cls, n in sorted(counts.items()) if n > 0)


def _model_detail(expected: List[str]) -> str:
    return f"Model check failed for: {', '.join(expected)}"


async def _check_provider(
    provider: str,
    previous: Optional[dict],
    counts: Dict[str, int],
    latest_class: Optional[str],
) -> dict:
    """Run the daily check for one provider (system key + optional user keys)."""
    from app.config import settings as app_settings

    system_key = getattr(app_settings, _SYSTEM_KEY_ATTRS[provider], "") or ""
    user_keyed = previous.pop("_user_keyed", False) if previous else False
    has_key = bool(system_key) or user_keyed
    expected = expected_model_ids()[provider]
    model_live: Optional[bool] = None
    list_error_class: Optional[str] = None
    list_detail = "no system key; model check skipped"
    if system_key:
        model_live, list_error_class, list_detail = await _check_model_liveness(provider, system_key)
    status, reason, last_error_class = _derive_status(
        has_key=has_key,
        model_live=model_live,
        list_error_class=list_error_class,
        model_check_skipped=not system_key,
        expected=expected,
        counts=counts,
        latest_class=latest_class,
    )
    if model_live is False and list_detail and not list_detail.startswith("models live"):
        reason = list_detail + (f" ({hard_summary(counts)})" if counts else "")
    now_iso = utcnow().isoformat()
    prev_status = (previous or {}).get("status")
    since = (previous or {}).get("since") or now_iso
    if prev_status != status:
        logger.warning(
            "AI drift monitor: provider '%s' status %s -> %s (%s)",
            provider, prev_status, status, reason,
        )
        since = now_iso
    return {
        "status": status,
        "model_live": model_live,
        "model_ids": expected,
        "last_error_class": last_error_class,
        "error_counts": counts,
        "since": since,
        "checked_at": now_iso,
        "reason": reason,
    }


async def run_ai_drift_check_once(session_maker=None) -> Dict[str, dict]:
    """Daily AI drift check for all providers (APScheduler entry point).

    Follows the cleanup_jobs pattern: takes an optional session maker,
    catches everything, never re-raises so the scheduler reschedules
    normally. Returns the per-provider status map.
    """
    if session_maker is None:
        from app.database import async_session_maker as session_maker
    try:
        async with session_maker() as db:
            previous_map = await read_drift_status(db)
            events = await _recent_events(db, FAILURE_WINDOW_DAYS)
            user_keyed = await _providers_with_user_keys(db)
        counts: Dict[str, Dict[str, int]] = {p: {} for p in MONITORED_PROVIDERS}
        latest: Dict[str, Optional[str]] = {p: None for p in MONITORED_PROVIDERS}
        for event in events:
            provider = event.get("p")
            if provider in counts and event.get("e"):
                counts[provider][event["e"]] = counts[provider].get(event["e"], 0) + 1
                latest[provider] = event["e"]
        results: Dict[str, dict] = {}
        for provider in MONITORED_PROVIDERS:
            prev = dict(previous_map.get(provider, {}))
            prev["_user_keyed"] = provider in user_keyed
            results[provider] = await _check_provider(provider, prev, counts[provider], latest[provider])
        async with session_maker() as db:
            row = (await db.execute(select(Settings).where(Settings.key == STATUS_KEY))).scalars().first()
            payload = json.dumps({"version": STATUS_SCHEMA_VERSION, "providers": results})
            if row is None:
                db.add(Settings(key=STATUS_KEY, value=payload, value_type="string"))
            else:
                row.value = payload
            await db.commit()
        return results
    except Exception as exc:
        logger.error("AI drift monitor: daily check failed: %s", type(exc).__name__, exc_info=True)
        return {}
