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
