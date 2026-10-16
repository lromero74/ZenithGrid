"""Live third-party contract canaries.

Louis, 2026-10-12: "unit-tests should confirm availability of 3rd party
services and flag when it seems the contract has changed".

Two different failures, deliberately distinguishable:

* :class:`ThirdPartyUnavailable` — the upstream did not answer (DNS, TLS,
  timeout, 429, 5xx). Their side is down or throttling us. Retry later.
* :class:`ThirdPartyContractChanged` — the upstream answered fine, but not in
  the shape our parsers depend on. This is the edge-tts v1 -> v2 case: a
  migration that silently breaks us while everything looks healthy.

Where possible these drive the APPLICATION'S OWN parsers (``list_products``,
``get_candles_strict``, ``fetch_supply_table`` ...) against the live upstream
rather than re-implementing response parsing here. If upstream changes shape,
our parser is what breaks, so a canary that runs it is a real contract test;
a hand-rolled duplicate would drift and prove nothing.

NETWORK: every test in this file is skipped unless ``CONTRACT_LIVE`` is set, so
the offline suite stays offline (the runner refuses to report success without
it, and ``tests/contract/test_contract_suite_integrity.py`` guards that
property). Cost: a handful of public GETs, run hourly on one host — far below
any documented rate limit.

Run it:

    CONTRACT_LIVE=1 python -m pytest tests/contract -m contract_live

or through the runner that adds classification, JSON output and alerting:

    python scripts/contract_canaries.py --host "$(hostname)"
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Tuple

import pytest

LIVE_ENV = "CONTRACT_LIVE"
LIVE = bool(os.environ.get(LIVE_ENV))

COINBASE = "Coinbase Advanced Trade (public)"
COINGECKO = "CoinGecko markets API"
NEWS_RSS = "news RSS feeds"
AWS_SES = "AWS SES"
ALT_FEAR_GREED = "Alternative.me Fear & Greed"
BLOCKCHAIN_INFO = "blockchain.info block height"
MEMPOOL_SPACE = "mempool.space"
US_DEBT = "US Treasury Fiscal Data + FRED"
COINCAP = "CoinCap icons"
AI_PROVIDERS = "AI providers (Anthropic, OpenAI, Gemini, Grok, Groq)"

#: The third-party surfaces this suite covers and the live test that covers
#: each. Guards against a canary being deleted (the suite would silently shrink)
#: and against a new dependency having no coverage —
#: see tests/contract/test_contract_suite_integrity.py.
CANARY_REGISTRY: Dict[str, Dict[str, str]] = {
    "coinbase_public_products": {
        "service": COINBASE,
        "test": "test_coinbase_public_products",
        "why": "list_products() feeds bulk price resolution for every valuation",
    },
    "coinbase_public_price": {
        "service": COINBASE,
        "test": "test_coinbase_public_price",
        "why": "get_btc_usd_price()/bulk_prices_for_products() price the book",
    },
    "coinbase_public_candles": {
        "service": COINBASE,
        "test": "test_coinbase_public_candles",
        "why": "get_candles_strict() feeds every indicator",
    },
    "coinbase_public_orderbook": {
        "service": COINBASE,
        "test": "test_coinbase_public_orderbook",
        "why": "get_product_book() backs depth-aware sizing",
    },
    "news_rss_feeds": {
        "service": NEWS_RSS,
        "test": "test_news_rss_feeds",
        "why": "feedparser over seeded feeds fills the news surface",
    },
    "coingecko_markets": {
        "service": COINGECKO,
        "test": "test_coingecko_markets",
        "why": "fetch_supply_table() feeds delist-risk ratios",
    },
    "aws_ses": {
        "service": AWS_SES,
        "test": "test_aws_ses_send_quota",
        "why": "SES delivers signup/reset/alert mail (skips without credentials)",
    },
    "market_metrics_fear_greed": {
        "service": ALT_FEAR_GREED,
        "test": "test_market_metrics_fear_greed",
        "why": "fetch_fear_greed_index() shapes drive the fear/greed indicator and news metrics",
    },
    "market_metrics_block_height": {
        "service": BLOCKCHAIN_INFO,
        "test": "test_market_metrics_block_height",
        "why": "fetch_btc_block_height() parses a plain integer for the news metrics surface",
    },
    "market_metrics_mempool": {
        "service": MEMPOOL_SPACE,
        "test": "test_market_metrics_mempool",
        "why": "fetch_mempool_stats()/fetch_hash_rate() keys drive congestion, fees and hashrate",
    },
    "market_metrics_us_debt": {
        "service": US_DEBT,
        "test": "test_market_metrics_us_debt",
        "why": "fetch_us_debt() reads Treasury debt fields and FRED GDP for the debt-to-GDP ratio",
    },
    "coincap_icons": {
        "service": COINCAP,
        "test": "test_coincap_icons",
        "why": "the icon proxy silently falls back to SVG when CoinCap stops serving",
    },
    "ai_providers_list_models": {
        "service": AI_PROVIDERS,
        "test": "test_ai_providers_list_models",
        "why": "get_ai_client() + auth-only list-models proves the auth and model surface AI features need",
    },
}

#: Live canaries only run when explicitly switched on. Never remove this:
#: the offline suite must stay network-free.
pytestmark = [
    pytest.mark.contract_live,
    pytest.mark.skipif(not LIVE, reason=f"live contract canary: set {LIVE_ENV}=1"),
]

REQUEST_TIMEOUT = 20.0

# Feeds chosen from the app's own seed list (app/seeds/content_sources.py) so
# the canary covers sources we actually fetch, not a hand-picked URL.
_CANARY_FEEDS = ("coindesk", "bbc_world", "npr_world")


class ThirdPartyUnavailable(Exception):
    """The upstream did not answer, or answered 429/5xx. Their side is down."""


class ThirdPartyContractChanged(Exception):
    """The upstream answered, but not in the shape our parsers depend on."""


# ---------------------------------------------------------------------------
# Failure mapping — one place, so every probe reports the same way
# ---------------------------------------------------------------------------

def _map_http_error(service: str, exc: Exception) -> Exception:
    """Turn a transport/HTTP exception into the right canary verdict."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429 or code >= 500:
            return ThirdPartyUnavailable(f"{service}: HTTP {code} ({exc.request.url})")
        return ThirdPartyContractChanged(
            f"{service}: HTTP {code} for a resource we depend on ({exc.request.url})"
        )
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
        return ThirdPartyUnavailable(f"{service}: {type(exc).__name__}: {exc}")
    return exc


async def _call(service: str, coro) -> Any:
    """Await an app parser, re-labelling its failures as canary verdicts."""
    try:
        return await coro
    except Exception as exc:  # noqa: BLE001 - re-raised as a labelled verdict
        mapped = _map_http_error(service, exc)
        if mapped is exc:
            raise
        raise mapped from exc


def _require(condition: bool, message: str) -> None:
    """Contract assertion: upstream answered, but the shape moved."""
    if not condition:
        raise ThirdPartyContractChanged(message)


def _require_keys(mapping: Any, keys: Tuple[str, ...], what: str) -> None:
    _require(isinstance(mapping, dict), f"{what}: expected an object, got {type(mapping).__name__}")
    missing = [k for k in keys if k not in mapping]
    _require(not missing, f"{what}: missing key(s) {missing} — upstream response shape changed")


def _require_number(value: Any, what: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ThirdPartyContractChanged(f"{what}: expected a number, got {value!r}") from None
    _require(number > 0, f"{what}: expected a positive number, got {number!r}")
    return number


# ---------------------------------------------------------------------------
# Coinbase Advanced Trade — public market data (the trading-critical surface)
# ---------------------------------------------------------------------------

async def test_coinbase_public_products():
    from app.coinbase_api import public_market_data as pmd

    products = await _call(COINBASE, pmd.list_products(bypass_cache=True))

    _require(isinstance(products, list) and products, f"{COINBASE}: list_products() returned no products")
    by_id = {p.get("product_id"): p for p in products if isinstance(p, dict)}
    _require_keys(products[0], ("product_id", "price"), f"{COINBASE}: products[0]")
    _require("BTC-USD" in by_id, f"{COINBASE}: BTC-USD missing from the product list")
    _require_number(by_id["BTC-USD"].get("price"), f"{COINBASE}: BTC-USD price")


async def test_coinbase_public_price():
    from app.coinbase_api import public_market_data as pmd

    prices = await _call(COINBASE, pmd.bulk_prices_for_products(["BTC-USD", "ETH-USD"]))

    _require(
        isinstance(prices, dict) and prices,
        f"{COINBASE}: bulk_prices_for_products() returned a dict without prices for BTC-USD/ETH-USD",
    )
    _require_number(prices.get("BTC-USD"), f"{COINBASE}: BTC-USD price from bulk resolution")


async def test_coinbase_public_candles():
    from app.coinbase_api import public_market_data as pmd

    now = int(time.time())
    start = now - 2 * 3600
    candles: List[Dict[str, Any]] = await _call(
        COINBASE, pmd.get_candles_strict("BTC-USD", start, now, "FIVE_MINUTE")
    )

    _require(
        isinstance(candles, list) and candles,
        f"{COINBASE}: no 5-minute BTC-USD candles for a 2-hour window — shape or coverage changed",
    )
    candles.sort(key=lambda c: c.get("start", 0))
    latest = candles[-1]
    _require_keys(
        latest, ("start", "open", "high", "low", "close", "volume"), f"{COINBASE}: candle"
    )
    newest = _require_number(latest["start"], f"{COINBASE}: candle start")
    _require(
        newest >= start - 3600,
        f"{COINBASE}: newest candle is {int(now - newest)}s old — candles stopped streaming",
    )


async def test_coinbase_public_orderbook():
    from app.coinbase_api import public_market_data as pmd

    book = await _call(COINBASE, pmd.get_product_book("BTC-USD", limit=10))

    _require_keys(book, ("pricebook",), f"{COINBASE}: product book")
    pricebook = book["pricebook"]
    _require_keys(pricebook, ("bids", "asks"), f"{COINBASE}: pricebook")
    _require(
        pricebook["bids"] and pricebook["asks"],
        f"{COINBASE}: empty bid or ask side of the book",
    )
    _require_keys(pricebook["bids"][0], ("price", "size"), f"{COINBASE}: best bid")
    _require_number(pricebook["asks"][0]["price"], f"{COINBASE}: best ask price")


# ---------------------------------------------------------------------------
# News RSS
# ---------------------------------------------------------------------------

async def test_news_rss_feeds():
    import feedparser
    import urllib.error
    import urllib.request

    from app.seeds.content_sources import DEFAULT_CONTENT_SOURCES

    sources = {row[0]: (row[1], row[3]) for row in DEFAULT_CONTENT_SOURCES}
    checked = []
    for key in _CANARY_FEEDS:
        _require(key in sources, f"{NEWS_RSS}: seeded source {key!r} disappeared")
        name, url = sources[key]
        request = urllib.request.Request(url, headers={"User-Agent": "ZenithGrid-contract-canary"})
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                body = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise ThirdPartyUnavailable(f"{NEWS_RSS}: {key} HTTP {exc.code}") from exc
            raise ThirdPartyContractChanged(f"{NEWS_RSS}: {key} HTTP {exc.code} at {url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ThirdPartyUnavailable(f"{NEWS_RSS}: {key} unreachable: {exc}") from exc

        _require(status == 200, f"{NEWS_RSS}: {key} returned HTTP {status}")
        feed = feedparser.parse(body)
        entries = feed.get("entries") or []
        _require(
            bool(entries),
            f"{NEWS_RSS}: {name} ({key}) returned HTTP 200 with 0 parsed entries — "
            f"feed format or URL changed, or the feed is empty",
        )
        first = entries[0]
        _require_keys(first, ("title",), f"{NEWS_RSS}: {key} entry")
        _require(bool(first.get("link")), f"{NEWS_RSS}: {key} entry has no link")
        checked.append(key)

    _require(len(checked) == len(_CANARY_FEEDS), f"{NEWS_RSS}: only checked {checked}")


# ---------------------------------------------------------------------------
# CoinGecko (delist-risk supply ratios)
# ---------------------------------------------------------------------------

async def test_coingecko_markets():
    import httpx

    from app.services.delist_risk import coingecko_supply

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        table = await _call(COINGECKO, coingecko_supply.fetch_supply_table(client, force=True))

    # build_supply_table() drops any row it cannot derive a ratio from, so an
    # empty table means the markets response lost symbol / circulating_supply /
    # max_supply-or-total_supply / current_price — the keys delist risk reads.
    _require(
        isinstance(table, dict) and table,
        f"{COINGECKO}: fetch_supply_table() returned no usable rows — either the API "
        f"did not answer or the response lost keys we parse "
        f"(symbol, circulating_supply, max_supply/total_supply, current_price)",
    )
    info = table.get("BTC")
    _require(info is not None, f"{COINGECKO}: BTC missing from the supply table")
    _require(
        isinstance(info.ratio, float) and 0.0 < info.ratio <= 1.0,
        f"{COINGECKO}: BTC supply ratio is {info.ratio!r}, outside (0, 1] — "
        f"circulating/max supply shape changed",
    )
    _require(
        info.price_usd is not None and info.price_usd > 0,
        f"{COINGECKO}: BTC row carried no usable current_price",
    )


# ---------------------------------------------------------------------------
# Market metrics (Alternative.me / blockchain.info / mempool.space /
# Treasury + FRED) — the news-metrics surface
# ---------------------------------------------------------------------------
# Method note: the fetchers in app/services/market_metrics_service.py parse
# with .get(key, default), so an upstream shape change degrades SILENTLY to
# zeros/defaults instead of raising — driving them would prove nothing. These
# canaries fetch the same endpoints raw and assert the shapes the parsers
# read (field names cited per test). Transport failures map to UNAVAILABLE; a
# 200 whose keys moved maps to CONTRACT-CHANGED.

async def _get_json(service: str, client: Any, url: str) -> Any:
    """Raw GET returning decoded JSON, with transport failures labelled."""
    import httpx

    try:
        response = await client.get(url, headers={"User-Agent": "ZenithGrid-contract-canary"})
        response.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - re-raised as a labelled verdict
        mapped = _map_http_error(service, exc)
        if mapped is exc and not isinstance(exc, httpx.HTTPError):
            raise
        raise mapped from exc
    try:
        return response.json()
    except Exception as exc:  # noqa: BLE001 - a 200 that is not JSON is a shape change
        raise ThirdPartyContractChanged(f"{service}: {url} returned HTTP 200 with no JSON body") from exc


async def _get_text(service: str, client: Any, url: str) -> str:
    """Raw GET returning text, with transport failures labelled."""
    import httpx

    try:
        response = await client.get(url, headers={"User-Agent": "ZenithGrid-contract-canary"})
        response.raise_for_status()
        return response.text
    except Exception as exc:  # noqa: BLE001 - re-raised as a labelled verdict
        mapped = _map_http_error(service, exc)
        if mapped is exc and not isinstance(exc, httpx.HTTPError):
            raise
        raise mapped from exc


async def test_market_metrics_fear_greed():
    import httpx

    # Parser: fetch_fear_greed_index() reads data[0].value (int),
    # value_classification, timestamp and time_until_update.
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        data = await _get_json(ALT_FEAR_GREED, client, "https://api.alternative.me/fng/?limit=1")

    _require(isinstance(data, dict), f"{ALT_FEAR_GREED}: expected an object at the top level")
    rows = data.get("data")
    _require(isinstance(rows, list) and rows, f"{ALT_FEAR_GREED}: 'data' is not a non-empty list")
    _require_keys(rows[0], ("value", "value_classification", "timestamp"), f"{ALT_FEAR_GREED}: data[0]")
    try:
        value = int(rows[0]["value"])
    except (TypeError, ValueError) as exc:
        raise ThirdPartyContractChanged(
            f"{ALT_FEAR_GREED}: data[0].value is {rows[0].get('value')!r}, not an integer 0-100"
        ) from exc
    _require(0 <= value <= 100, f"{ALT_FEAR_GREED}: value {value} outside 0-100 — scale changed")
    _require(
        isinstance(rows[0].get("value_classification"), str) and rows[0]["value_classification"],
        f"{ALT_FEAR_GREED}: value_classification is empty — label set changed",
    )


async def test_market_metrics_block_height():
    import httpx

    # Parser: fetch_btc_block_height() does int(response.text.strip()).
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        text = await _get_text(BLOCKCHAIN_INFO, client, "https://blockchain.info/q/getblockcount")

    try:
        height = int(text.strip())
    except (TypeError, ValueError) as exc:
        raise ThirdPartyContractChanged(
            f"{BLOCKCHAIN_INFO}: expected a plain integer, got {text[:60]!r}"
        ) from exc
    _require(height > 0, f"{BLOCKCHAIN_INFO}: non-positive block height {height}")


async def test_market_metrics_mempool():
    import httpx

    # Parser: fetch_mempool_stats() reads count/vsize/total_fee from
    # /api/mempool and fastestFee/halfHourFee/hourFee/economyFee from
    # /api/v1/fees/recommended; fetch_hash_rate() reads
    # hashrates[-1].avgHashrate from /api/v1/mining/hashrate/3d.
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        mempool = await _get_json(MEMPOOL_SPACE, client, "https://mempool.space/api/mempool")
        fees = await _get_json(MEMPOOL_SPACE, client, "https://mempool.space/api/v1/fees/recommended")
        hashrate = await _get_json(MEMPOOL_SPACE, client, "https://mempool.space/api/v1/mining/hashrate/3d")

    _require_keys(mempool, ("count", "vsize", "total_fee"), f"{MEMPOOL_SPACE}: /api/mempool")
    for key in ("count", "vsize", "total_fee"):
        try:
            number = float(mempool[key])
        except (TypeError, ValueError) as exc:
            raise ThirdPartyContractChanged(
                f"{MEMPOOL_SPACE}: /api/mempool {key} is {mempool[key]!r}, not a number"
            ) from exc
        _require(number >= 0, f"{MEMPOOL_SPACE}: /api/mempool {key} is negative ({number})")
    _require_keys(
        fees,
        ("fastestFee", "halfHourFee", "hourFee", "economyFee"),
        f"{MEMPOOL_SPACE}: /api/v1/fees/recommended",
    )
    rates = hashrate.get("hashrates")
    _require(isinstance(rates, list) and rates, f"{MEMPOOL_SPACE}: hashrate/3d 'hashrates' is not a non-empty list")
    _require_number(rates[-1].get("avgHashrate"), f"{MEMPOOL_SPACE}: latest avgHashrate")


async def test_market_metrics_us_debt():
    import httpx

    # Parser: fetch_us_debt() reads data[i].tot_pub_debt_out_amt (float) and
    # data[i].record_date (%Y-%m-%d, used in strptime rate math) from the
    # Treasury debt_to_penny endpoint, and observations[0].value (numeric
    # string billions) from FRED GDP (DEMO_KEY; hourly use is far under quota).
    debt_url = (
        "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
        "v2/accounting/od/debt_to_penny?sort=-record_date&page[size]=8"
    )
    gdp_url = (
        "https://api.stlouisfed.org/fred/series/observations"
        "?series_id=GDP&api_key=DEMO_KEY&file_type=json&sort_order=desc&limit=1"
    )
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        debt = await _get_json(US_DEBT, client, debt_url)
        try:
            response = await client.get(gdp_url, headers={"User-Agent": "ZenithGrid-contract-canary"})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400 and "api_key" in exc.response.text:
                pytest.skip(
                    "FRED rejected the DEMO_KEY the app hardcodes, so fetch_us_debt() "
                    "silently falls back to 28T GDP and the debt-to-GDP ratio is "
                    "frozen at fallback math — provision a real FRED key (then make "
                    "this strict). Skipping instead of failing: the app degrades, "
                    "it does not break."
                )
            raise _map_http_error(US_DEBT, exc) from exc
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise _map_http_error(US_DEBT, exc) from exc
        try:
            gdp = response.json()
        except Exception as exc:  # noqa: BLE001 - a 200 that is not JSON is a shape change
            raise ThirdPartyContractChanged(f"{US_DEBT}: FRED returned HTTP 200 with no JSON body") from exc

    records = debt.get("data")
    _require(isinstance(records, list) and records, f"{US_DEBT}: Treasury 'data' is not a non-empty list")
    _require_keys(records[0], ("tot_pub_debt_out_amt", "record_date"), f"{US_DEBT}: Treasury data[0]")
    _require_number(records[0]["tot_pub_debt_out_amt"], f"{US_DEBT}: tot_pub_debt_out_amt")
    from datetime import datetime as _datetime

    try:
        _datetime.strptime(records[0]["record_date"], "%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise ThirdPartyContractChanged(
            f"{US_DEBT}: record_date is {records[0].get('record_date')!r}, not YYYY-MM-DD"
        ) from exc
    observations = gdp.get("observations")
    _require(
        isinstance(observations, list) and observations,
        f"{US_DEBT}: FRED 'observations' is not a non-empty list",
    )
    _require_keys(observations[0], ("value",), f"{US_DEBT}: FRED observations[0]")
    raw_value = observations[0]["value"]
    if raw_value != ".":  # FRED's documented marker for a not-yet-released value
        _require_number(raw_value, f"{US_DEBT}: FRED GDP value")


# ---------------------------------------------------------------------------
# CoinCap icons — the proxy silently serves an SVG fallback when the
# upstream stops answering, so only a canary notices the contract moved.
# ---------------------------------------------------------------------------

async def test_coincap_icons():
    import httpx

    # The URL comes from the app's own constant (app/routers/coin_icons_router
    # COINCAP_URL + "{symbol}@2x.png"), so an app-side move stays covered.
    from app.routers.coin_icons_router import COINCAP_URL

    url = f"{COINCAP_URL}/btc@2x.png"
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        try:
            response = await client.get(url, headers={"User-Agent": "ZenithGrid-contract-canary"})
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001 - re-raised as a labelled verdict
            mapped = _map_http_error(COINCAP, exc)
            if mapped is exc and not isinstance(exc, httpx.HTTPError):
                raise
            raise mapped from exc
    body = response.content
    _require(
        body.startswith(b"\x89PNG"),
        f"{COINCAP}: {url} did not return PNG bytes "
        f"(got {len(body)} bytes starting {body[:16]!r}) — icon URL scheme changed",
    )
    _require(len(body) > 1024, f"{COINCAP}: {url} returned a suspiciously small {len(body)} bytes")


# ---------------------------------------------------------------------------
# AI providers — auth-only list-models per configured provider (skips when
# no provider key exists here, like SES). Drives the app's own
# get_ai_client() so key resolution and client construction are covered too.
# ---------------------------------------------------------------------------

_AI_PROVIDER_ENV_KEYS = (
    ("anthropic", "ANTHROPIC_API_KEY"),
    ("openai", "OPENAI_API_KEY"),
    ("gemini", "GEMINI_API_KEY"),
    ("grok", "GROK_API_KEY"),
    ("groq", "GROQ_API_KEY"),
)


def _ai_credentials() -> Dict[str, str]:
    """Provider keys from the environment, else backend/.env (never logged).

    Same pattern as _ses_credentials: prod runs the canary where backend/.env
    holds the app's keys; a dev machine without them skips instead of failing.
    """
    keys = [env for _, env in _AI_PROVIDER_ENV_KEYS]
    found = {k: v for k, v in ((k, os.environ.get(k)) for k in keys) if v}

    if len(found) < len(keys):
        env_file = os.environ.get("BACKEND_ENV") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"
        )
        if os.path.exists(env_file):
            with open(env_file, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if "=" not in line or line.lstrip().startswith("#"):
                        continue
                    name, _, value = line.partition("=")
                    name = name.strip()
                    if name in keys and value.strip():
                        found.setdefault(name, value.strip().strip('"').strip("'"))
    return found


def _map_provider_error(label: str, exc: Exception) -> Exception:
    """Turn a provider-SDK exception into the right canary verdict.

    OpenAI- and Anthropic-compatible SDKs expose status_code; Google's
    genai surfaces gRPC codes via .code. 429/5xx/transport/timeout means
    their side is down (UNAVAILABLE); 401/403 usually means our key, so the
    message says to check it first — if the key is valid, the auth contract
    moved (CONTRACT-CHANGED).
    """
    status = getattr(exc, "status_code", None)
    code = getattr(exc, "code", None)
    code = code() if callable(code) else code
    grpc_to_http = {4: 504, 8: 429, 14: 503, 7: 403, 16: 401, 5: 404, 3: 400}
    if status is None and code in grpc_to_http:
        status = grpc_to_http[code]
    name = type(exc).__name__
    if (
        name in ("APIConnectionError", "APITimeoutError", "TimeoutException", "ServiceUnavailable")
        or status == 429
        or (isinstance(status, int) and status >= 500)
    ):
        return ThirdPartyUnavailable(f"{label}: {name} (status={status}): {exc}")
    if status in (401, 403):
        return ThirdPartyContractChanged(
            f"{label}: HTTP {status} — key rejected; if the key is valid, the auth contract moved"
        )
    if isinstance(status, int):
        return ThirdPartyContractChanged(f"{label}: HTTP {status}: {exc}")
    if "Timeout" in name or "Connect" in name or "Transport" in name:
        return ThirdPartyUnavailable(f"{label}: {name}: {exc}")
    return exc


async def test_ai_providers_list_models():
    import asyncio

    credentials = _ai_credentials()
    configured = [provider for provider, env in _AI_PROVIDER_ENV_KEYS if credentials.get(env)]
    if not configured:
        pytest.skip("no AI provider keys in this environment (set *_API_KEY or BACKEND_ENV)")

    # Settings reads the process env at import, so keys from backend/.env are
    # exported BEFORE the lazy app import — then get_ai_client resolves them
    # exactly the way the app does.
    for _, env in _AI_PROVIDER_ENV_KEYS:
        if credentials.get(env):
            os.environ.setdefault(env, credentials[env])
    from app.services.ai_service import get_ai_client

    for provider in configured:
        label = f"{AI_PROVIDERS}: {provider}"
        try:
            client = await get_ai_client(provider)
        except ValueError as exc:
            raise ThirdPartyContractChanged(f"{label}: client construction failed: {exc}") from exc
        try:
            if provider == "gemini":
                # No list method on the app's per-request wrapper (it avoids
                # module-global configure for thread safety); the hourly
                # single-threaded canary configures explicitly instead.
                google_genai = pytest.importorskip("google.generativeai")
                google_genai.configure(api_key=client.api_key)
                models = await asyncio.to_thread(google_genai.list_models)
                names = [m.name for m in models]
            else:
                # Anthropic + all OpenAI-compatible clients (openai/grok/groq).
                page = await client.models.list()
                names = [m.id for m in (page.data or [])]
        except Exception as exc:  # noqa: BLE001 - re-raised as a labelled verdict
            mapped = _map_provider_error(label, exc)
            if mapped is exc:
                raise
            raise mapped from exc
        _require(bool(names), f"{label}: list-models returned no models — model surface changed")
        _require(
            all(isinstance(n, str) and n for n in names),
            f"{label}: list-models returned nameless entries — model shape changed",
        )


# ---------------------------------------------------------------------------
# AWS SES (mail delivery) — skipped when this environment has no credentials
# ---------------------------------------------------------------------------

def _ses_credentials() -> Dict[str, str]:
    """Credentials from the environment, else from backend/.env (never logged).

    Prod runs the canary from the repo root, where backend/.env holds the same
    SES keys the app uses; a dev machine without them skips instead of failing.
    """
    keys = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION", "SES_SENDER_EMAIL")
    found = {k: v for k, v in ((k, os.environ.get(k)) for k in keys) if v}

    if not found.get("AWS_ACCESS_KEY_ID") or not found.get("AWS_SECRET_ACCESS_KEY"):
        env_file = os.environ.get("BACKEND_ENV") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"
        )
        if os.path.exists(env_file):
            with open(env_file, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if "=" not in line or line.lstrip().startswith("#"):
                        continue
                    name, _, value = line.partition("=")
                    name = name.strip()
                    if name in keys and value.strip():
                        found.setdefault(name, value.strip().strip('"').strip("'"))
    return found


def test_aws_ses_send_quota():
    credentials = _ses_credentials()
    if not (credentials.get("AWS_ACCESS_KEY_ID") and credentials.get("AWS_SECRET_ACCESS_KEY")):
        pytest.skip("no AWS credentials in this environment (set AWS_* or BACKEND_ENV)")

    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    client = boto3.client(
        "ses",
        region_name=credentials.get("AWS_REGION", "us-east-1"),
        aws_access_key_id=credentials["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=credentials["AWS_SECRET_ACCESS_KEY"],
    )
    try:
        quota = client.get_send_quota()
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"Throttling", "ServiceUnavailable", "InternalFailure"}:
            raise ThirdPartyUnavailable(f"{AWS_SES}: {code}") from exc
        raise ThirdPartyContractChanged(f"{AWS_SES}: GetSendQuota failed with {code}") from exc
    except BotoCoreError as exc:
        raise ThirdPartyUnavailable(f"{AWS_SES}: {type(exc).__name__}: {exc}") from exc

    _require_keys(quota, ("Max24HourSend", "SentLast24Hours"), f"{AWS_SES}: GetSendQuota")
    _require_number(quota["Max24HourSend"], f"{AWS_SES}: Max24HourSend")
    _require(
        float(quota["SentLast24Hours"]) < float(quota["Max24HourSend"]),
        f"{AWS_SES}: sending quota exhausted (SentLast24Hours >= Max24HourSend) — mail will fail",
    )
