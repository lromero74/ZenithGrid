from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "deployment" / "nginx-zenithgrid-lightsail.conf"


def test_lightsail_nginx_serves_frontend_directly():
    config = CONFIG.read_text()

    assert "root /var/www/zenithgrid/current;" in config
    assert "location ^~ /api/" in config
    assert "location ^~ /ws" in config
    assert "try_files $uri $uri/ /index.html;" in config
    assert 'Cache-Control "no-cache"' in config
    assert 'Cache-Control "public, max-age=31536000, immutable"' in config


def test_lightsail_nginx_enforces_request_body_size_limit():
    """A single request must not be able to exhaust memory."""
    config = CONFIG.read_text()
    assert "client_max_body_size" in config


def test_lightsail_nginx_sets_security_headers():
    """CSP/HSTS/frame-ancestors/Permissions-Policy are nginx's job here — see
    app/main.py's SecurityHeadersMiddleware docstring: it deliberately does
    not set CSP or HSTS because nginx owns them."""
    config = CONFIG.read_text()

    assert "add_header Strict-Transport-Security" in config
    assert "includeSubDomains" in config

    assert "add_header Content-Security-Policy" in config
    assert "frame-ancestors 'none'" in config
    assert "default-src 'self'" in config
    # Known external embeds actually used by the frontend (TradingView charts,
    # YouTube video player) must be allow-listed, not just default-src 'self'.
    assert "s3.tradingview.com" in config
    assert "www.youtube.com" in config

    assert "add_header Permissions-Policy" in config


def test_websocket_locations_do_not_write_query_tokens_to_nginx_access_logs():
    import re

    configs = (
        CONFIG,
        ROOT / "deployment" / "rust" / "nginx-zenithgrid-fedora.conf",
        ROOT / "deployment" / "nginx-trading-bot.conf",
    )
    for path in configs:
        config = path.read_text()
        location = re.search(r"location(?: \^~)? /ws \{(.*?)\n\s*\}", config, re.DOTALL)
        assert location is not None, path
        assert "access_log off;" in location.group(1), path
