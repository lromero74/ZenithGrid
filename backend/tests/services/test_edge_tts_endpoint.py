"""edge-tts endpoint selection (Microsoft moved Read Aloud to api.msedgeservices.com, 2026-10)."""
import importlib.metadata
import json
import os
import urllib.error
import urllib.request
from json import JSONDecodeError

import pytest
from packaging.version import InvalidVersion, Version

import edge_tts.communicate as cm
from edge_tts.constants import TRUSTED_CLIENT_TOKEN, WSS_URL as EDGE_TTS_WSS_URL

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


def _upstream_fixed(version: str, default_url: str) -> bool:
    """Decide whether the upstream edge-tts library has the fix for the new host.

    Returns True if either:
      - The library version is > 7.2.8 (upstream likely shipped the fix), OR
      - The default_url already contains the new host api.msedgeservices.com

    Args:
        version: edge-tts version string (e.g., "7.2.8", "7.2.9rc1", "7.3.0.post1")
        default_url: the library's default WSS_URL from edge_tts.constants

    Returns:
        True if the fix is present (workaround can be removed), False if still needed.
    """
    # Check if the new host is already in the default URL
    if "api.msedgeservices.com" in default_url:
        return True

    # Check if version > 7.2.8 (handles pre-releases, post-releases, etc.)
    try:
        installed = Version(version)
        threshold = Version("7.2.8")
        return installed > threshold
    except Exception:
        # Unparseable version string: assume workaround still needed (conservative)
        return False


@pytest.mark.parametrize("version,url,expected", [
    # (version, default_url, _upstream_fixed should return)
    ("7.2.8", "wss://speech.platform.bing.com/consumer/...", False),
    ("7.2.8", "wss://api.msedgeservices.com/tts/...", True),
    ("7.2.9", "wss://speech.platform.bing.com/consumer/...", True),
    ("7.3.0rc1", "wss://speech.platform.bing.com/consumer/...", True),
    ("7.3.0.post1", "wss://speech.platform.bing.com/consumer/...", True),
    ("not-a-valid-version", "wss://speech.platform.bing.com/consumer/...", False),
])
def test_upstream_fixed_decision_function(version, url, expected):
    """Prove both branches of _upstream_fixed work: version check and URL check."""
    assert _upstream_fixed(version, url) is expected


def test_upstream_edge_tts_still_needs_workaround():
    """Offline test: verify the installed edge-tts still lacks the new host support.

    Once rany2/edge-tts#491 ships (or edge-tts > 7.2.8 is released), this test will fail,
    signaling that the workaround in app/services/edge_tts_endpoint.py and the call in
    news_tts_router.py can be removed.
    """
    installed_version = importlib.metadata.version("edge-tts")
    library_default_url = EDGE_TTS_WSS_URL

    if _upstream_fixed(installed_version, library_default_url):
        raise AssertionError(
            f"edge-tts upstream now supports the new host (version {installed_version}): "
            f"remove app/services/edge_tts_endpoint.py and its call in news_tts_router.py "
            f"(see rany2/edge-tts#490 / #491)."
        )


@pytest.mark.skipif(not os.environ.get("TTS_LIVE_CANARY"),
                    reason="live canary: set TTS_LIVE_CANARY=1")
def test_pypi_edge_tts_release_watch():
    """Live test (opt-in): monitor PyPI for a newer edge-tts release.

    Checks https://pypi.org/pypi/edge-tts/json for updates. If a newer version
    is available on PyPI than what we have installed, fail with upgrade instructions.
    Distinguishes network failure from a real release.
    """
    installed_version = importlib.metadata.version("edge-tts")
    installed = Version(installed_version)

    try:
        with urllib.request.urlopen("https://pypi.org/pypi/edge-tts/json", timeout=10) as response:
            pypi_data = json.loads(response.read())
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        pytest.skip(f"PyPI unreachable ({type(e).__name__}): {e}")
    except (JSONDecodeError, KeyError) as e:
        pytest.skip(f"PyPI response malformed ({type(e).__name__}): {e}")

    pypi_version_str = pypi_data.get("info", {}).get("version")
    if not pypi_version_str:
        pytest.skip("PyPI response missing version info")

    try:
        pypi = Version(pypi_version_str)
    except InvalidVersion:
        pytest.skip(f"unparseable PyPI version: {pypi_version_str}")

    if pypi > installed:
        raise AssertionError(
            f"edge-tts {pypi_version_str} released on PyPI (we pin {installed_version}): "
            f"upgrade, re-run the live canary, and remove the edge_tts_endpoint workaround "
            f"if the new release targets api.msedgeservices.com (see rany2/edge-tts#490 / #491)."
        )
