"""Select the Microsoft Edge Read Aloud websocket endpoint used by edge-tts.

Microsoft is migrating Edge Read Aloud from the v1 host (speech.platform.bing.com)
to api.msedgeservices.com; the old host answers 403 to handshakes (rany2/edge-tts#490).
edge-tts 7.2.8 only knows the old host. The new host still accepts the library's
legacy Sec-MS-GEC token and version (verified live 2026-10-12; workaround from
Kalamede in #490), so only the URL changes. The full Edge-155 "v2" token
(16-hex-64-hex, reverse-engineered by gexgd0419 in #490) is NOT needed today.

REMOVE THIS MODULE (and its call in news_tts_router.py) once edge-tts ships v2
host support (PR rany2/edge-tts#491 or later); to revert earlier set
EDGE_TTS_ENDPOINT = "legacy".
"""
import edge_tts.communicate as _communicate
from edge_tts.constants import TRUSTED_CLIENT_TOKEN

EDGE_TTS_ENDPOINT = "msedgeservices"  # or "legacy"

_URLS = {
    "msedgeservices": (
        "wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1"
        f"?Ocp-Apim-Subscription-Key={TRUSTED_CLIENT_TOKEN}"
    ),
    "legacy": (
        "wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1"
        f"?TrustedClientToken={TRUSTED_CLIENT_TOKEN}"
    ),
}


def wss_url(endpoint: str) -> str:
    try:
        return _URLS[endpoint]
    except KeyError:
        raise ValueError(f"unknown edge-tts endpoint {endpoint!r}") from None


def apply_edge_tts_endpoint(endpoint: str = None) -> None:
    """Point edge-tts's Communicate at the selected endpoint (idempotent)."""
    _communicate.WSS_URL = wss_url(endpoint or EDGE_TTS_ENDPOINT)
