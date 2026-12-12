from __future__ import annotations

import json
import socket
from datetime import date, datetime, timedelta

import httpx
import pytest

from app.custom.quant_lab.raw_fallback import fallback_daily
from app.data_providers.custom import loader
from app.plugins.txquote import research
from app.plugins.txquote.provider import TxQuoteProvider
from app.services import preferences
from app.services.public_market_http import PublicDataError, PublicMarketHTTP

ETF = "515880.SH"
DAYS = [date(2026, 11, 6), date(2026, 11, 9)]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def unexpected_connection(*_args, **_kwargs):
        pytest.fail("Quant Lab fallback tests must stay offline")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    monkeypatch.setattr(socket.socket, "connect_ex", unexpected_connection)


@pytest.fixture
def routes(monkeypatch):
    choice = {"daily_data_provider": "stocksdk", "data_source_failover_enabled": True}
    monkeypatch.setattr(preferences, "load", lambda: choice)
    monkeypatch.setattr(loader, "_PROVIDERS", {"stocksdk": object(), "txquote": TxQuoteProvider()})
    return choice


@pytest.mark.parametrize("symbol", [ETF, "589220.SH", "159516.SZ"])
def test_fallback_requests_only_one_etf_and_preserves_raw_prices(monkeypatch, routes, symbol):
    code, exchange = symbol.split(".")
    qq_symbol = exchange.lower() + code
    calls = []

    def fetch(url, params, **options):
        calls.append((url, params, options))
        return json.dumps(
            {
                "data": {
                    qq_symbol: {
                        "day": [
                            [day.isoformat(), "0.4", "0.41", "0.42", "0.39", "100"] for day in DAYS
                        ],
                        "qfqday": [["2026-11-06", "4", "4.1", "4.2", "3.9", "100"]],
                    },
                },
            }
        )

    monkeypatch.setattr(research.PUBLIC_HTTP, "text", fetch)
    frame = fallback_daily(symbol, DAYS)

    assert calls == [
        (
            research.DAILY_URL,
            {"param": f"{qq_symbol},day,2026-11-06,2026-11-09,640,"},
            {"ttl": 300},
        )
    ]
    assert frame["symbol"].to_list() == [symbol, symbol]
    assert frame["date"].to_list() == DAYS
    assert frame["close"].to_list() == [0.41, 0.41]
    assert frame["volume"].to_list() == [100.0, 100.0]
    assert frame["amount"].to_list() == [None, None]


@pytest.mark.parametrize(
    "options",
    [
        {"data_source_failover_enabled": None},
        {"data_source_failover_enabled": False},
        {"data_source_failover_enabled": "true"},
        {"daily_data_provider": "tickflow"},
        {"daily_data_provider": "txquote"},
        {"daily_data_provider": "missing"},
    ],
)
def test_fallback_needs_explicit_opt_in_and_effective_stocksdk(routes, options):
    routes.update(options)
    if routes["data_source_failover_enabled"] is None:
        routes.pop("data_source_failover_enabled")

    assert fallback_daily(ETF, DAYS).is_empty()


@pytest.mark.parametrize("unavailable", ["absent", "adjusted"])
def test_fallback_needs_registered_raw_provider(monkeypatch, routes, unavailable):
    if unavailable == "absent":
        monkeypatch.delitem(loader._PROVIDERS, "txquote")
    else:
        monkeypatch.setattr(TxQuoteProvider, "daily_price_basis", "qfq")

    assert fallback_daily(ETF, DAYS).is_empty()


@pytest.mark.parametrize(
    "symbol",
    ["600519.SH", "000001.SZ", "501018.SH", "150001.SZ", "515880.BJ", "159516.SH", "ETF.HK"],
)
def test_fallback_rejects_non_shenzhen_or_shanghai_etf_codes(routes, symbol):
    assert fallback_daily(symbol, DAYS).is_empty()


@pytest.mark.parametrize(
    "days",
    [
        [],
        [DAYS[1], DAYS[0]],
        [DAYS[0], DAYS[0]],
        [datetime(2026, 11, 6)],
        [DAYS[0], date.max],
        [DAYS[1] - timedelta(days=1461), DAYS[1]],
    ],
)
def test_fallback_rejects_invalid_or_unbounded_windows(routes, days):
    assert fallback_daily(ETF, days).is_empty()


@pytest.mark.parametrize("status", [403, 429])
def test_fallback_honors_tencent_http_cooldown(monkeypatch, routes, status):
    requests = []

    def block(request):
        requests.append(request)
        return httpx.Response(status)

    with httpx.Client(transport=httpx.MockTransport(block)) as client:
        monkeypatch.setattr(research, "PUBLIC_HTTP", PublicMarketHTTP(client=client))
        with pytest.raises(PublicDataError, match=f"HTTP {status}"):
            fallback_daily(ETF, DAYS)
        with pytest.raises(PublicDataError, match="cooling down"):
            fallback_daily(ETF, DAYS)

    assert len(requests) == 1
    assert requests[0].url.host == "ifzq.gtimg.cn"
