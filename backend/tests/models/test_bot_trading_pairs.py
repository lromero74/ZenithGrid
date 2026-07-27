from app.models import Bot, BotProduct


def test_get_trading_pairs_uses_legacy_product_ids_when_junction_empty():
    bot = Bot(
        name="Legacy product ids bot",
        product_id="BTC-USD",
        product_ids=["BTC-USD", "ETH-USD"],
    )

    assert bot.get_trading_pairs() == ["BTC-USD", "ETH-USD"]
    assert bot.get_quote_currency() == "USD"


def test_get_trading_pairs_prefers_junction_products_when_present():
    bot = Bot(
        name="Junction products bot",
        product_id="BTC-USD",
        product_ids=["BTC-USD", "ETH-USD"],
    )
    bot.products = [
        BotProduct(product_id="SOL-USD"),
        BotProduct(product_id="ADA-USD"),
    ]

    assert bot.get_trading_pairs() == ["SOL-USD", "ADA-USD"]
    assert bot.get_quote_currency() == "USD"


def test_get_trading_pairs_excludes_stale_cross_quote_junction_products():
    bot = Bot(
        name="Converted USDC bot",
        product_id="BTC-USDC",
        product_ids=["BTC-USDC", "ETH-USDC"],
    )
    bot.products = [
        BotProduct(product_id="BTC-USD"),
        BotProduct(product_id="BTC-USDC"),
        BotProduct(product_id="ETH-USDC"),
    ]

    assert bot.get_trading_pairs() == ["BTC-USDC", "ETH-USDC"]
    assert bot.get_quote_currency() == "USDC"


def test_get_trading_pairs_uses_legacy_product_id_to_reject_stale_junction_quote():
    bot = Bot(
        name="Converted legacy USDC bot",
        product_id="BTC-USDC",
        product_ids=[],
    )
    bot.products = [BotProduct(product_id="BTC-USD")]

    assert bot.get_trading_pairs() == ["BTC-USDC"]
    assert bot.get_quote_currency() == "USDC"


def test_get_trading_pairs_empty_when_unconfigured():
    """Never invent ETH-BTC when pairs were wiped (e.g. full delist)."""
    bot = Bot(
        name="Empty pairs bot",
        product_id=None,
        product_ids=[],
    )
    bot.products = []

    assert bot.get_trading_pairs() == []


def test_get_quote_currency_normalizes_pair_suffix():
    bot = Bot(
        name="Lowercase suffix bot",
        product_id="btc-usd",
        product_ids=["btc-usd"],
    )

    assert bot.get_quote_currency() == "USD"
