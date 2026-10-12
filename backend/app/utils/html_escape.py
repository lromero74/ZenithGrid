"""HTML escaping helpers shared by emails and reports (single implementation)."""

import html as _html


def esc(value) -> str:
    """HTML-escape a user-controlled value (& < > " ') for HTML bodies."""
    return _html.escape(str(value), quote=True)


def esc_url(url) -> str:
    """Escape a URL for an href/text; non-http(s) schemes collapse to '#'."""
    u = str(url)
    if not u.lower().startswith(("http://", "https://")):
        u = "#"
    return _html.escape(u, quote=True)
