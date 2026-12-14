"""
DEX Wallet Service

Fetches wallet balances and token holdings from blockchain networks.
Supports Ethereum mainnet and common L2s (Arbitrum, Polygon, Base).
Uses CoinGecko API for real-time token pricing.
"""

import asyncio
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, List, Optional

import aiohttp
from web3 import Web3

from app.cache import api_cache
from app.config import settings

logger = logging.getLogger(__name__)

# CoinGecko chain ID mapping
COINGECKO_PLATFORM_IDS = {
    1: "ethereum",
    42161: "arbitrum-one",
    137: "polygon-pos",
    8453: "base",
}

# Cache for token prices (simple in-memory cache)
_price_cache: Dict[tuple[int, str], tuple] = {}  # {(chain, address): (price, timestamp)}
PRICE_CACHE_TTL = 60  # seconds
MAX_PRICE_CACHE_SIZE = 500  # Evict oldest entries beyond this

# Negative cache: CoinGecko answered 200 with an empty body (it has no price for this
# token). Remember that per (chain, address) so the miss stops costing a request per call.
PRICE_MISS_TTL = 600  # seconds


def _price_miss_key(chain_id: int, addr_lower: str) -> str:
    return f"dex_price_miss:{chain_id}:{addr_lower}"


def prune_price_cache() -> int:
    """Remove expired entries from the token price cache. Returns count removed."""
    if not _price_cache:
        return 0
    import time
    now = time.time()
    stale = [k for k, (_, ts) in _price_cache.items() if now - ts > PRICE_CACHE_TTL]
    for k in stale:
        del _price_cache[k]
    # Hard cap: evict oldest if still over limit
    if len(_price_cache) > MAX_PRICE_CACHE_SIZE:
        sorted_keys = sorted(_price_cache, key=lambda k: _price_cache[k][1])
        for k in sorted_keys[:len(_price_cache) - MAX_PRICE_CACHE_SIZE]:
            del _price_cache[k]
            stale.append(k)
    return len(stale)


# Legacy token address mappings (old token -> current token for pricing)
# NOTE: We intentionally DON'T map deprecated tokens to current prices because
# the old tokens aren't directly tradeable - they need migration first.
# Showing the "potential" value after migration would be misleading.
# Instead, show $0 and let the UI indicate migration is needed.
LEGACY_TOKEN_PRICE_MAP = {}

# Tokens that require migration (for UI to show migration prompts)
DEPRECATED_TOKENS = {
    "0x15D4c048F83bd7e37d49eA4C83a07267Ec4203dA".lower(): {
        "symbol": "GALA",
        "new_token": "0xd1d2Eb1B1e90B638588728b4130137D262C87cae",
        "migration_url": "https://app.gala.games/",
        "note": "Migrate v1 to v2 before trading",
    },
}

# Common ERC20 ABI for balanceOf
ERC20_ABI = [
    {
        "constant": True,
        "inputs": [{"name": "_owner", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "balance", "type": "uint256"}],
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [],
        "name": "symbol",
        "outputs": [{"name": "", "type": "string"}],
        "type": "function",
    },
]

# Common token addresses by chain
TOKEN_ADDRESSES = {
    1: {  # Ethereum Mainnet
        "WETH": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
        "USDC": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "USDT": "0xdAC17F958D2ee523a2206206994597C13D831ec7",
        "DAI": "0x6B175474E89094C44Da98b954EedeAC495271d0F",
        "WBTC": "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599",
        "LINK": "0x514910771AF9Ca656af840dff83E8264EcF986CA",
        "UNI": "0x1f9840a85d5aF5bf1D1762F925BDADdC4201F984",
        "AAVE": "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9",
        "cUSDC": "0x39AA39c021dfbAE8faC545936693aC917d5E7563",  # Compound USDC
        "GALA": "0xd1d2Eb1B1e90B638588728b4130137D262C87cae",  # Gala Games (new)
        "GALAv1": "0x15D4c048F83bd7e37d49eA4C83a07267Ec4203dA",  # Gala Games (old/v1)
        "MANA": "0x0F5D2fB29fb7d3CFeE444a200298f468908cC942",  # Decentraland
    },
    42161: {  # Arbitrum One
        "WETH": "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
        "USDC": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
        "USDT": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
        "WBTC": "0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f",
    },
    137: {  # Polygon
        "WETH": "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619",
        "USDC": "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174",
        "USDT": "0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
        "WBTC": "0x1BFD67037B42Cf73acF2047067bd4F2C47D9BfD6",
    },
    8453: {  # Base
        "WETH": "0x4200000000000000000000000000000000000006",
        "USDC": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    },
}

# Default RPC URLs (can be overridden)
# Using PublicNode - truly free public RPCs
DEFAULT_RPC_URLS = {
    1: "https://ethereum-rpc.publicnode.com",
    42161: "https://arbitrum-one-rpc.publicnode.com",
    137: "https://polygon-bor-rpc.publicnode.com",
    8453: "https://base-rpc.publicnode.com",
}


@dataclass
class TokenBalance:
    """Token balance information"""
    symbol: str
    address: str
    balance: Decimal
    decimals: int
    raw_balance: int


@dataclass
class WalletPortfolio:
    """Complete wallet portfolio"""
    chain_id: int
    wallet_address: str
    native_balance: Decimal  # ETH/MATIC/etc
    native_symbol: str
    token_balances: List[TokenBalance]
    total_usd_value: Optional[Decimal] = None
    error: Optional[str] = None


class DexWalletService:
    """
    Service for fetching DEX wallet balances.

    Usage:
        service = DexWalletService()
        portfolio = await service.get_wallet_portfolio(
            chain_id=1,
            wallet_address="0x...",
            rpc_url="https://..."  # optional
        )
    """

    def __init__(self):
        self._web3_cache: Dict[int, Web3] = {}

    async def fetch_token_prices(
        self,
        chain_id: int,
        token_addresses: List[str],
        *, failures: Optional[List[str]] = None,
    ) -> Dict[str, float]:
        """
        Fetch USD prices for tokens from CoinGecko API.
        Note: Free tier only allows 1 token per request, so we fetch sequentially.

        Args:
            chain_id: Blockchain chain ID
            token_addresses: List of token contract addresses

        Returns:
            Dict mapping lowercase token address to USD price
        """
        import time

        if not token_addresses:
            return {}

        platform_id = COINGECKO_PLATFORM_IDS.get(chain_id)
        if not platform_id:
            logger.warning(f"No CoinGecko platform ID for chain {chain_id}")
            return {}

        # Check cache first
        now = time.time()
        prices = {}
        addresses_to_fetch = []

        for addr in token_addresses:
            addr_lower = addr.lower()
            if (chain_id, addr_lower) in _price_cache:
                cached_price, cached_time = _price_cache[chain_id, addr_lower]
                if now - cached_time < PRICE_CACHE_TTL:
                    prices[addr_lower] = cached_price
                    logger.info(f"Using cached price for {addr_lower}: ${cached_price}")
                    continue
            if await api_cache.is_not_found(_price_miss_key(chain_id, addr_lower)):
                # CoinGecko recently had no price for this token: skip the request. It
                # simply has no entry in `prices`, so it is valued exactly as before.
                logger.debug(f"Skipping price lookup for {addr_lower}: recently had no price data")
                continue
            addresses_to_fetch.append(addr)

        if not addresses_to_fetch:
            return prices

        # Fetch from CoinGecko - one token at a time due to free tier limits
        async with aiohttp.ClientSession() as session:
            for addr in addresses_to_fetch:
                url = (
                    f"https://api.coingecko.com/api/v3/simple/token_price/{platform_id}"
                    f"?contract_addresses={addr}&vs_currencies=usd"
                )

                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
                        if response.status == 200:
                            data = await response.json()
                            if data:
                                for token_addr, price_data in data.items():
                                    addr_lower = token_addr.lower()
                                    usd_price = price_data.get("usd", 0)
                                    prices[addr_lower] = usd_price
                                    _price_cache[chain_id, addr_lower] = (usd_price, now)
                                    logger.info(f"CoinGecko price for {addr}: ${usd_price}")
                            else:
                                logger.warning(f"No price data returned for {addr}")
                                await api_cache.mark_not_found(
                                    _price_miss_key(chain_id, addr.lower()), PRICE_MISS_TTL
                                )
                        elif response.status == 429:
                            if failures is not None:
                                failures.append(addr)
                            logger.warning("CoinGecko rate limit hit, stopping price fetch")
                            break
                        else:
                            if failures is not None:
                                failures.append(addr)
                            text = await response.text()
                            logger.warning(f"CoinGecko API error {response.status} for {addr}: {text[:200]}")
                except Exception as e:
                    if failures is not None:
                        failures.append(addr)
                    logger.error(f"Error fetching price for {addr}: {e}")

                # Small delay between requests to avoid rate limiting
                await asyncio.sleep(0.5)

        return prices

    def _get_web3(self, chain_id: int, rpc_url: Optional[str] = None) -> Web3:
        """Get or create Web3 instance for chain"""
        cache_key = f"{chain_id}:{rpc_url or 'default'}"

        if cache_key not in self._web3_cache:
            # Precedence: explicit rpc_url > settings.ethereum_rpc_url (chain 1) > DEFAULT_RPC_URLS public node
            url = rpc_url
            if not url and chain_id == 1 and settings.ethereum_rpc_url:
                url = settings.ethereum_rpc_url
            if not url:
                url = DEFAULT_RPC_URLS.get(chain_id)
            if not url:
                raise ValueError(f"No RPC URL for chain {chain_id}")

            self._web3_cache[cache_key] = Web3(Web3.HTTPProvider(url))

        return self._web3_cache[cache_key]

    def _get_native_symbol(self, chain_id: int) -> str:
        """Get native token symbol for chain"""
        return {
            1: "ETH",
            42161: "ETH",
            137: "MATIC",
            8453: "ETH",
            56: "BNB",
            43114: "AVAX",
        }.get(chain_id, "ETH")

    async def get_native_balance(
        self,
        chain_id: int,
        wallet_address: str,
        rpc_url: Optional[str] = None,
        *, failures: Optional[List[str]] = None,
    ) -> Decimal:
        """Get native token balance (ETH, MATIC, etc)"""
        try:
            w3 = self._get_web3(chain_id, rpc_url)

            # Run in executor to avoid blocking
            loop = asyncio.get_running_loop()
            balance_wei = await loop.run_in_executor(
                None,
                lambda: w3.eth.get_balance(Web3.to_checksum_address(wallet_address))
            )

            return Decimal(str(w3.from_wei(balance_wei, 'ether')))
        except Exception as e:
            if failures is not None:
                failures.append("get_native_balance")
            logger.error(f"Error fetching native balance: {e}")
            return Decimal("0")

    async def get_token_balance(
        self,
        chain_id: int,
        wallet_address: str,
        token_address: str,
        rpc_url: Optional[str] = None,
        *, failures: Optional[List[str]] = None,
    ) -> Optional[TokenBalance]:
        """Get ERC20 token balance"""
        try:
            w3 = self._get_web3(chain_id, rpc_url)
            wallet = Web3.to_checksum_address(wallet_address)
            token = Web3.to_checksum_address(token_address)

            contract = w3.eth.contract(address=token, abi=ERC20_ABI)

            loop = asyncio.get_running_loop()

            # Fetch balance, decimals, and symbol concurrently
            balance_task = loop.run_in_executor(
                None, lambda: contract.functions.balanceOf(wallet).call()
            )
            decimals_task = loop.run_in_executor(
                None, lambda: contract.functions.decimals().call()
            )
            symbol_task = loop.run_in_executor(
                None, lambda: contract.functions.symbol().call()
            )

            raw_balance, decimals, symbol = await asyncio.gather(
                balance_task, decimals_task, symbol_task
            )

            if raw_balance == 0:
                return None

            balance = Decimal(str(raw_balance)) / Decimal(10 ** decimals)

            return TokenBalance(
                symbol=symbol,
                address=token_address,
                balance=balance,
                decimals=decimals,
                raw_balance=raw_balance,
            )
        except Exception as e:
            if failures is not None:
                failures.append("get_token_balance")
            logger.warning(f"Error fetching token {token_address}: {e}")
            return None

    async def get_wallet_portfolio(
        self,
        chain_id: int,
        wallet_address: str,
        rpc_url: Optional[str] = None,
        include_tokens: bool = True,
    ) -> WalletPortfolio:
        """
        Get complete wallet portfolio.

        Args:
            chain_id: Blockchain chain ID
            wallet_address: Wallet address to query
            rpc_url: Optional custom RPC URL
            include_tokens: Whether to fetch ERC20 token balances

        Returns:
            WalletPortfolio with native and token balances
        """
        try:
            # Keep partial results usable without mistaking failed reads for empty holdings.
            failures: List[str] = []
            native_balance = await self.get_native_balance(
                chain_id, wallet_address, rpc_url, failures=failures
            )

            token_balances = []

            if include_tokens:
                # Get known token balances for this chain
                tokens = TOKEN_ADDRESSES.get(chain_id, {})

                # Fetch token balances sequentially with delay to avoid rate limits
                for symbol, addr in tokens.items():
                    try:
                        result = await self.get_token_balance(
                            chain_id, wallet_address, addr, rpc_url, failures=failures
                        )
                        if result is not None:
                            token_balances.append(result)
                        # Small delay between requests to avoid rate limiting
                        await asyncio.sleep(0.2)
                    except Exception as e:
                        failures.append(symbol)
                        logger.warning(f"Error fetching {symbol}: {e}")

            return WalletPortfolio(
                chain_id=chain_id,
                wallet_address=wallet_address,
                native_balance=native_balance,
                native_symbol=self._get_native_symbol(chain_id),
                token_balances=token_balances,
                error="Incomplete wallet balances" if failures else None,
            )
        except Exception as e:
            logger.error(f"Error fetching wallet portfolio: {e}")
            return WalletPortfolio(
                chain_id=chain_id,
                wallet_address=wallet_address,
                native_balance=Decimal("0"),
                native_symbol=self._get_native_symbol(chain_id),
                token_balances=[],
                error=str(e),
            )

    async def format_portfolio_for_api(
        self,
        portfolio: WalletPortfolio,
        eth_usd_price: float = 0,
        btc_usd_price: float = 0,
    ) -> dict:
        """
        Format portfolio for API response (matching CEX portfolio format).
        Fetches real-time token prices from CoinGecko.

        Args:
            portfolio: WalletPortfolio from get_wallet_portfolio
            eth_usd_price: Current ETH/USD price for valuation
            btc_usd_price: Current BTC/USD price for valuation

        Returns:
            Dict matching the CEX portfolio API response format
        """
        holdings = []
        total_usd = Decimal("0")

        # Fetch token prices from CoinGecko
        # Include both actual token addresses and their mapped equivalents for legacy tokens
        token_addresses = [token.address for token in portfolio.token_balances]
        for addr in list(token_addresses):
            addr_lower = addr.lower()
            if addr_lower in LEGACY_TOKEN_PRICE_MAP:
                mapped_addr = LEGACY_TOKEN_PRICE_MAP[addr_lower]
                if mapped_addr not in [a.lower() for a in token_addresses]:
                    token_addresses.append(mapped_addr)
        failures: List[str] = []
        token_prices = await self.fetch_token_prices(portfolio.chain_id, token_addresses, failures=failures)
        if failures and not portfolio.error:
            portfolio.error = "Incomplete token prices"

        # Add native token
        if portfolio.native_balance > 0:
            native_usd = portfolio.native_balance * Decimal(str(eth_usd_price))
            native_btc = native_usd / Decimal(str(btc_usd_price)) if btc_usd_price > 0 else Decimal("0")
            total_usd += native_usd

            holdings.append({
                "asset": portfolio.native_symbol,
                "total_balance": float(portfolio.native_balance),
                "available": float(portfolio.native_balance),
                "hold": 0,
                "current_price_usd": eth_usd_price,
                "usd_value": float(native_usd),
                "btc_value": float(native_btc),
                "percentage": 0,  # Will be calculated later
            })

        # Add token balances with real prices
        for token in portfolio.token_balances:
            # Get price from CoinGecko (by address)
            addr_lower = token.address.lower()
            price_usd = token_prices.get(addr_lower, 0)

            # If no price found, check if this is a legacy token with a mapped equivalent
            if price_usd == 0 and addr_lower in LEGACY_TOKEN_PRICE_MAP:
                mapped_addr = LEGACY_TOKEN_PRICE_MAP[addr_lower]
                price_usd = token_prices.get(mapped_addr, 0)
                if price_usd > 0:
                    logger.info(f"Using mapped price for legacy token {token.symbol}: ${price_usd}")

            if price_usd > 0:
                # Use CoinGecko price
                token_usd = token.balance * Decimal(str(price_usd))
            elif token.symbol in ["USDC", "USDT", "DAI"]:
                # Fallback for stablecoins if CoinGecko fails
                token_usd = token.balance
                price_usd = 1.0
            elif token.symbol == "WETH":
                # Fallback for WETH
                token_usd = token.balance * Decimal(str(eth_usd_price))
                price_usd = eth_usd_price
            elif token.symbol == "WBTC":
                # Fallback for WBTC
                token_usd = token.balance * Decimal(str(btc_usd_price))
                price_usd = btc_usd_price
            else:
                # No price available
                token_usd = Decimal("0")
                price_usd = 0

            token_btc = token_usd / Decimal(str(btc_usd_price)) if btc_usd_price > 0 else Decimal("0")
            total_usd += token_usd

            holding = {
                "asset": token.symbol,
                "total_balance": float(token.balance),
                "available": float(token.balance),
                "hold": 0,
                "current_price_usd": price_usd,
                "usd_value": float(token_usd),
                "btc_value": float(token_btc),
                "percentage": 0,
            }

            # Check if this is a deprecated token requiring migration
            if addr_lower in DEPRECATED_TOKENS:
                deprecated_info = DEPRECATED_TOKENS[addr_lower]
                holding["requires_migration"] = True
                holding["migration_url"] = deprecated_info.get("migration_url", "")
                holding["migration_note"] = deprecated_info.get("note", "Token requires migration")

            holdings.append(holding)

        # Calculate percentages
        for holding in holdings:
            if total_usd > 0:
                holding["percentage"] = (holding["usd_value"] / float(total_usd)) * 100

        # Sort by USD value
        holdings.sort(key=lambda x: x["usd_value"], reverse=True)

        total_btc = total_usd / Decimal(str(btc_usd_price)) if btc_usd_price > 0 else Decimal("0")

        return {
            "total_usd_value": float(total_usd),
            "total_btc_value": float(total_btc),
            "btc_usd_price": btc_usd_price,
            "holdings": holdings,
            "holdings_count": len(holdings),
            "chain_id": portfolio.chain_id,
            "wallet_address": portfolio.wallet_address,
            "is_dex": True,
        }


# Singleton instance
dex_wallet_service = DexWalletService()
