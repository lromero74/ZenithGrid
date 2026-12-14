"""Cache headers for /assets/ in the Fedora nginx site config.

2026-12-14: `add_header Cache-Control "...immutable" always;` stamped a 404 for a missing chunk as immutable
for a year, Cloudflare cached it, and the chunk stayed unreachable after the file was published. Errors must
never carry a long cache header.
"""

import re
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[3] / "deployment" / "rust" / "nginx-zenithgrid-fedora.conf"


def _assets_block() -> str:
    text = CONFIG.read_text()
    match = re.search(r"location \^~ /assets/ \{(.*?)\n    \}", text, re.S)
    assert match, "assets location block not found"
    return match.group(1)


def test_asset_cache_header_is_not_sent_on_errors():
    cache_lines = [ln for ln in _assets_block().splitlines() if "add_header Cache-Control" in ln]
    assert cache_lines, "assets location must set a Cache-Control header for hashed files"
    for line in cache_lines:
        assert not re.search(r"\balways\b", line), f"Cache-Control with `always` caches 404s: {line.strip()}"


def test_asset_cache_header_stays_short_lived():
    header = re.search(r'add_header Cache-Control "([^"]+)"', _assets_block()).group(1)
    max_age = int(re.search(r"max-age=(\d+)", header).group(1))
    assert max_age <= 3600, f"asset max-age {max_age}s is longer than the agreed edge TTL window"


def test_index_html_is_never_cached():
    text = CONFIG.read_text()
    block = re.search(r"location = /index\.html \{(.*?)\n    \}", text, re.S).group(1)
    assert 'Cache-Control "no-cache"' in block
