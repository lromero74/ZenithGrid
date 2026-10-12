"""edge-tts endpoint selection (Microsoft moved Read Aloud to api.msedgeservices.com, 2026-10)."""
import edge_tts.communicate as cm
from edge_tts.constants import TRUSTED_CLIENT_TOKEN

from app.services import edge_tts_endpoint as ep


def test_default_endpoint_is_new_host_with_subscription_key():
    assert ep.EDGE_TTS_ENDPOINT == "msedgeservices"
    assert ep.wss_url("msedgeservices") == (
        "wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1"
        f"?Ocp-Apim-Subscription-Key={TRUSTED_CLIENT_TOKEN}")


def test_legacy_endpoint_matches_library_default():
    assert ep.wss_url("legacy") == (
        "wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1"
        f"?TrustedClientToken={TRUSTED_CLIENT_TOKEN}")


def test_unknown_endpoint_raises():
    import pytest
    with pytest.raises(ValueError):
        ep.wss_url("nope")


def test_apply_sets_library_url_and_is_idempotent():
    original = cm.WSS_URL
    try:
        ep.apply_edge_tts_endpoint("legacy")
        assert cm.WSS_URL == ep.wss_url("legacy")
        ep.apply_edge_tts_endpoint()
        ep.apply_edge_tts_endpoint()
        assert cm.WSS_URL == ep.wss_url(ep.EDGE_TTS_ENDPOINT)
    finally:
        cm.WSS_URL = original


def test_router_import_applies_endpoint():
    from app.news_routers import news_tts_router  # noqa: F401
    assert cm.WSS_URL == ep.wss_url(ep.EDGE_TTS_ENDPOINT)
