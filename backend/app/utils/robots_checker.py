"""
robots.txt checker for custom news source validation.

Uses urllib.robotparser (stdlib) for parsing and httpx for async fetching.
Returns a RobotsPolicy with RSS/scraping permissions and crawl delay.
"""

import logging
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import ssl

import httpx

from app.utils.url_utils import ensure_url_scheme, validate_url_not_internal

logger = logging.getLogger(__name__)


def _friendly_error(exc: Exception) -> str:
    """Convert raw exceptions into user-friendly error messages."""
    msg = str(exc)

    # SSL errors
    if isinstance(exc, ssl.SSLError) or "SSL" in msg or "ssl" in msg:
        return "SSL/TLS connection failed — domain may have certificate issues"

    # DNS resolution
    if "Name or service not known" in msg or "getaddrinfo failed" in msg:
        return "Domain not found — check the URL for typos"
    if "No address associated" in msg:
        return "Domain has no DNS records"

    # Connection refused / reset
    if "Connection refused" in msg:
        return "Connection refused — server may be down"
    if "Connection reset" in msg:
        return "Connection reset by server"

    # httpx-specific wrappers often nest the real error
    if isinstance(exc, httpx.ConnectError):
        cause = exc.__cause__
        if cause:
            return _friendly_error(cause)
        return "Could not connect to domain"

    # Fallback: truncate long messages
    if len(msg) > 120:
        return msg[:117] + "..."
    return msg


USER_AGENT = "ZenithGrid/1.0"
MAX_ROBOTS_SIZE = 512 * 1024  # 512KB
FETCH_TIMEOUT = 10  # seconds
MAX_REDIRECT_HOPS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Common RSS feed paths to check
RSS_PATHS = ["/feed", "/rss", "/atom.xml", "/feeds/", "/feed/"]

# Common article/content paths to check
SCRAPE_PATHS = ["/", "/article/", "/news/", "/blog/", "/posts/"]


@dataclass
class RobotsPolicy:
    domain: str
    robots_found: bool
    robots_fetch_error: str | None
    rss_allowed: bool
    scraping_allowed: bool
    crawl_delay_seconds: int
    summary: str


def _extract_robots_url(url: str) -> str:
    """Extract the robots.txt URL from any URL on the domain."""
    parsed = urlparse(url)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or parsed.path.split("/")[0]
    return f"{scheme}://{netloc}/robots.txt"


def _extract_domain(url: str) -> str:
    """Extract domain from a URL."""
    parsed = urlparse(url)
    return parsed.netloc or parsed.path.split("/")[0]


def _parse_crawl_delay(robots_text: str) -> int:
    """Extract crawl-delay for our agent or * from raw robots.txt text.

    RobotFileParser.crawl_delay() only works if there's a matching
    user-agent entry, so we parse manually as a fallback.
    """
    lines = robots_text.lower().splitlines()
    current_agent = None
    our_delay = None
    wildcard_delay = None

    for line in lines:
        line = line.strip()
        if line.startswith("user-agent:"):
            current_agent = line.split(":", 1)[1].strip()
        elif line.startswith("crawl-delay:"):
            try:
                delay = int(float(line.split(":", 1)[1].strip()))
            except (ValueError, IndexError):
                continue
            if current_agent == "zenithgrid/1.0":
                our_delay = delay
            elif current_agent == "*":
                wildcard_delay = delay

    if our_delay is not None:
        return our_delay
    if wildcard_delay is not None:
        return wildcard_delay
    return 0


def _check_paths(parser: RobotFileParser, paths: list[str]) -> bool:
    """Check if any of the given paths are allowed."""
    for path in paths:
        if parser.can_fetch(USER_AGENT, path):
            return True
    return False


def _build_summary(policy_rss: bool, policy_scrape: bool,
                   crawl_delay: int, error: str | None) -> str:
    """Build a human-readable one-line summary."""
    if error:
        return f"Could not fetch robots.txt ({error}); defaults applied"

    parts = []
    if policy_rss and policy_scrape:
        parts.append("RSS and article scraping allowed")
    elif policy_rss:
        parts.append("RSS allowed; article scraping blocked")
    else:
        parts.append("Bot access blocked")

    if crawl_delay > 0:
        parts.append(f"{crawl_delay}s crawl delay")

    return "; ".join(parts)


class _BlockedTargetError(Exception):
    """Raised when a robots.txt URL (or a redirect hop) is not a public http(s) address."""


def _unresolvable_policy(domain: str) -> RobotsPolicy:
    """Policy for a host that cannot be reached (DNS failure or blocked target)."""
    friendly = _friendly_error(OSError("Name or service not known"))
    return RobotsPolicy(
        domain=domain,
        robots_found=False,
        robots_fetch_error=friendly,
        rss_allowed=False,
        scraping_allowed=False,
        crawl_delay_seconds=0,
        summary=f"Domain unreachable: {friendly}",
    )


async def _fetch_robots_response(robots_url: str) -> httpx.Response:
    """GET robots_url, following redirects manually (SSRF-safe).

    The initial URL and every redirect hop are validated with
    validate_url_not_internal before being requested, so a public URL cannot
    bounce the server to a loopback/private/link-local address.
    Raises _BlockedTargetError for a blocked target, a redirect without
    Location, or too many hops. The reason is logged, never returned.
    """
    current_url = robots_url
    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=FETCH_TIMEOUT,
    ) as client:
        for _ in range(MAX_REDIRECT_HOPS + 1):
            try:
                validate_url_not_internal(current_url)
            except ValueError as exc:
                logger.warning(
                    "Blocked SSRF target for robots.txt fetch %s: %s",
                    current_url, exc,
                )
                raise _BlockedTargetError() from exc
            response = await client.get(current_url)
            if response.status_code not in _REDIRECT_STATUSES:
                return response
            location = response.headers.get("Location")
            if not location:
                logger.warning("robots.txt redirect without Location from %s", current_url)
                raise _BlockedTargetError()
            current_url = urljoin(current_url, location)
    logger.warning("Too many redirects fetching robots.txt from %s", robots_url)
    raise _BlockedTargetError()


async def check_robots_txt(url: str) -> RobotsPolicy:
    """Fetch and parse robots.txt for the given URL's domain.

    Returns a RobotsPolicy with RSS/scraping permissions and crawl delay.

    Edge cases:
    - robots.txt 404 → permissive (all allowed)
    - Fetch timeout/error → warn but allow with defaults
    - Content > 512KB → reject as invalid
    """
    try:
        url = ensure_url_scheme(url)
        domain = _extract_domain(url)
        robots_url = _extract_robots_url(url)
    except ValueError as exc:
        # Unparseable URL (e.g. malformed bracketed host): same policy as DNS failure.
        logger.warning("Unparseable URL for robots.txt check: %s", exc)
        return _unresolvable_policy(url.split("//", 1)[-1].split("/")[0])

    try:
        response = await _fetch_robots_response(robots_url)

        if response.status_code == 404:
            return RobotsPolicy(
                domain=domain,
                robots_found=False,
                robots_fetch_error=None,
                rss_allowed=True,
                scraping_allowed=True,
                crawl_delay_seconds=0,
                summary="No robots.txt found; all access permitted",
            )

        if response.status_code >= 400:
            return RobotsPolicy(
                domain=domain,
                robots_found=False,
                robots_fetch_error=f"HTTP {response.status_code}",
                rss_allowed=True,
                scraping_allowed=True,
                crawl_delay_seconds=0,
                summary=_build_summary(
                    True, True, 0, f"HTTP {response.status_code}"
                ),
            )

        content = response.text
        if len(content.encode("utf-8", errors="replace")) > MAX_ROBOTS_SIZE:
            return RobotsPolicy(
                domain=domain,
                robots_found=False,
                robots_fetch_error="robots.txt exceeds 512KB size limit",
                rss_allowed=True,
                scraping_allowed=True,
                crawl_delay_seconds=0,
                summary=_build_summary(
                    True, True, 0, "robots.txt too large"
                ),
            )

        # Parse with RobotFileParser
        parser = RobotFileParser()
        parser.parse(content.splitlines())

        rss_allowed = _check_paths(parser, RSS_PATHS)
        scraping_allowed = _check_paths(parser, SCRAPE_PATHS)
        crawl_delay = _parse_crawl_delay(content)

        return RobotsPolicy(
            domain=domain,
            robots_found=True,
            robots_fetch_error=None,
            rss_allowed=rss_allowed,
            scraping_allowed=scraping_allowed,
            crawl_delay_seconds=crawl_delay,
            summary=_build_summary(
                rss_allowed, scraping_allowed, crawl_delay, None
            ),
        )

    except _BlockedTargetError:
        # Internal/non-http(s)/redirect-abuse target: never fetched. Returns
        # EXACTLY the DNS-failure policy so a caller cannot tell "internal-only
        # host exists" from "host does not exist". Detail is logged server-side.
        return _unresolvable_policy(domain)
    except httpx.TimeoutException:
        # Timeout is ambiguous — domain might work intermittently.
        # Allow with warning so user can try adding.
        logger.warning(f"Timeout fetching robots.txt for {domain}")
        return RobotsPolicy(
            domain=domain,
            robots_found=False,
            robots_fetch_error="Connection timed out",
            rss_allowed=True,
            scraping_allowed=True,
            crawl_delay_seconds=0,
            summary=_build_summary(True, True, 0, "Connection timed out"),
        )
    except httpx.ConnectError as exc:
        # Connection-level failure (SSL, DNS, refused) — domain is
        # unreachable, so RSS won't work either. Block adding.
        friendly = _friendly_error(exc)
        logger.warning(f"Connection error for {domain}: {exc}")
        return RobotsPolicy(
            domain=domain,
            robots_found=False,
            robots_fetch_error=friendly,
            rss_allowed=False,
            scraping_allowed=False,
            crawl_delay_seconds=0,
            summary=f"Domain unreachable: {friendly}",
        )
    except Exception as exc:
        friendly = _friendly_error(exc)
        logger.warning(f"Error fetching robots.txt for {domain}: {exc}")
        # Generic errors — check if it's a connection-level issue
        is_connection = any(kw in str(exc).lower() for kw in (
            "ssl", "certificate", "dns", "name or service not known",
            "connection refused", "no route to host",
        ))
        return RobotsPolicy(
            domain=domain,
            robots_found=False,
            robots_fetch_error=friendly,
            rss_allowed=not is_connection,
            scraping_allowed=not is_connection,
            crawl_delay_seconds=0,
            summary=(
                f"Domain unreachable: {friendly}" if is_connection
                else _build_summary(True, True, 0, friendly)
            ),
        )
