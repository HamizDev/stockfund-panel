"""Opt-in raw Tencent daily bars for a single Quant Lab ETF."""

from __future__ import annotations

import re
from datetime import date, datetime, time
from itertools import pairwise

import polars as pl

from app.data_providers import custom, source_routing
from app.market_time import CN_TZ, cn_today
from app.plugins.txquote.provider import TxQuoteProvider
from app.services import preferences

_ETF_SYMBOL = re.compile(r"(?:(?:51|52|56|58)[0-9]{4}\.SH|159[0-9]{3}\.SZ)")
# Keep requests within the native daily provider's range limit.
_MAX_SPAN_DAYS = 1460


def fallback_daily(symbol: str, days: list[date]) -> pl.DataFrame:
    """Fetch a single raw window after the caller confirms ETF membership and missing days.

    Ineligible requests return an empty frame. The caller validates trading-day
    coverage, and Tencent transport and data errors propagate.
    """
    if not isinstance(symbol, str) or not _ETF_SYMBOL.fullmatch(symbol) or not days:
        return pl.DataFrame()
    if any(type(day) is not date for day in days) or any(a >= b for a, b in pairwise(days)):
        return pl.DataFrame()
    first, last = days[0], days[-1]
    if last > cn_today() or (last - first).days > _MAX_SPAN_DAYS:
        return pl.DataFrame()

    if (
        not source_routing.enabled()
        or preferences.get_daily_data_provider() != "stocksdk"
        or not custom.provider_has_dataset("txquote", "daily")
    ):
        return pl.DataFrame()

    provider = custom.get_provider("txquote", use_failover=False)
    if not isinstance(provider, TxQuoteProvider) or provider.daily_price_basis != "raw":
        return pl.DataFrame()
    return provider.get_daily(
        [symbol],
        start_time=datetime.combine(first, time.min, CN_TZ),
        end_time=datetime.combine(last, time.max, CN_TZ),
        asset_type="etf",
    )
