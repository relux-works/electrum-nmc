"""Namecoin fiat exchange rate helpers (CoinGecko Namecoin endpoints)."""

from decimal import Decimal
from typing import Dict

from ..util import to_decimal, timestamp_to_datetime


NMC_SUPPORTED_EXCHANGES = ('CoinGecko',)


async def coingecko_nmc_spot_rates(exchange, ccy: str) -> Dict[str, Decimal]:
    """Fetch Namecoin spot rates from CoinGecko /api/v3/coins/namecoin."""
    data = await exchange.get_json(
        'api.coingecko.com',
        '/api/v3/coins/namecoin?localization=false&tickers=false&community_data=false&developer_data=false&sparkline=false',
    )
    prices = data.get('market_data', {}).get('current_price', {})
    return {
        k.upper(): to_decimal(v)
        for k, v in prices.items()
        if v is not None
    }


async def coingecko_nmc_history(exchange, ccy: str) -> Dict[str, Decimal]:
    """Fetch 365-day Namecoin historical prices from CoinGecko."""
    history = await exchange.get_json(
        'api.coingecko.com',
        f'/api/v3/coins/namecoin/market_chart?vs_currency={ccy.lower()}&days=365',
    )
    return {
        timestamp_to_datetime(h[0] / 1000, utc=True).strftime('%Y-%m-%d'): to_decimal(h[1])
        for h in history.get('prices', [])
    }


def filter_nmc_currencies(currencies: dict) -> dict:
    """Keep only exchanges that support Namecoin (CoinGecko)."""
    filtered = {k: v for k, v in currencies.items() if k in NMC_SUPPORTED_EXCHANGES}
    if not filtered and 'CoinGecko' in currencies:
        filtered['CoinGecko'] = currencies['CoinGecko']
    return filtered or {'CoinGecko': ['USD', 'EUR', 'GBP', 'BTC', 'CAD', 'JPY', 'CHF', 'AUD', 'RUB']}
