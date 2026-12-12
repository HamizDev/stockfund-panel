from datetime import datetime
from json import loads

import httpx
import pytest

from app.plugins.eltdx_gateway.client import EltdxGatewayClient, EltdxGatewayError
from app.plugins.eltdx_gateway.provider import EltdxGatewayProvider


def _page(code: str, timestamps: list[str], *, close: float) -> dict:
    return {
        "exchange": code[:2], "code": code[2:], "adjust_mode": "none", "period_name": "1m",
        "bars": [
            {"time": stamp, "open": close, "high": close, "low": close, "close": close,
             "volume_lots": 5.0}
            for stamp in timestamps
        ],
    }


@pytest.mark.parametrize("version", ["3.2.2", "3.3.8"])
def test_historical_minute_keeps_native_labels_and_paginates_short_pages(monkeypatch, version):
    monkeypatch.setattr("app.plugins.eltdx_gateway.client.time.sleep", lambda _seconds: None)
    current = [
        "2026-12-11T09:31:00+08:00", "2026-12-11T11:30:00+08:00",
        "2026-12-11T13:01:00+08:00", "2026-12-11T15:00:00+08:00",
    ]
    prior = ["2026-12-10T14:59:00+08:00", "2026-12-10T15:00:00+08:00"]
    requested = []

    def handle(request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "service": "eltdx", "version": version})
        assert request.url.path == "/rpc"
        payload = loads(request.content)
        assert payload["method"] == "bars.get"
        params = payload["params"]
        requested.append(params)
        assert params["count"] == 800
        assert params["period"] == "1m" and params["adjust"] == "none"
        if version == "3.3.8":
            assert params["bar_time"] == "start"
        else:
            assert "bar_time" not in params
        assert params["code"] == "sh515880"
        page = _page("sh515880", current if params["start"] == 0 else prior, close=0.402)
        return httpx.Response(200, json={"ok": True, "id": payload["id"], "result": page})

    client = EltdxGatewayClient(transport=httpx.MockTransport(handle))
    try:
        start = datetime(2026, 12, 10, 15)
        end = datetime(2026, 12, 11, 15)
        rows = client.fetch_minute("515880.SH", start, end)
    finally:
        client.close()
    assert [request["start"] for request in requested] == [0, 4]
    frame = EltdxGatewayProvider._bars_frame("515880.SH", rows, start, end)
    assert frame["datetime"].to_list() == [
        datetime(2026, 12, 10, 15), datetime(2026, 12, 11, 9, 31),
        datetime(2026, 12, 11, 11, 30), datetime(2026, 12, 11, 13, 1),
        datetime(2026, 12, 11, 15),
    ]
    assert frame["volume"].to_list() == [5.0] * 5
    assert frame["amount"].null_count() == 5


@pytest.mark.parametrize("version", ["3.2.2", "3.3.8"])
def test_stock_batch_uses_same_time_labels_and_checks_symbol_metadata(version):
    requested = []

    def handle(request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "service": "eltdx", "version": version})
        assert request.url.path == "/rpc"
        payload = loads(request.content)
        assert payload["method"] == "bars.get"
        params = payload["params"]
        requested.append(params)
        assert params["code"] == ["sh600519", "sz000001"]
        assert params["count"] == 300
        assert params["batch_size"] == 2
        assert params["period"] == "1m" and params["adjust"] == "none"
        if version == "3.3.8":
            assert params["bar_time"] == "start"
        else:
            assert "bar_time" not in params
        stamp = ["2026-12-11T15:00:00+08:00"]
        sh_page = _page("sh600519", stamp, close=1370.0)
        sz_page = _page("sz000001", stamp, close=12.5)
        if len(requested) > 1:
            sz_page["exchange"] = "sh"
        return httpx.Response(200, json={
            "ok": True, "id": payload["id"], "result": {"sh600519": sh_page, "sz000001": sz_page},
        })

    client = EltdxGatewayClient(transport=httpx.MockTransport(handle))
    try:
        symbols = ["600519.SH", "000001.SZ"]
        result = client.fetch_intraday_chunk(symbols)
        assert set(result) == set(symbols)
        assert result["600519.SH"][0]["close"] == 1370
        assert result["000001.SZ"][0]["time"] == "2026-12-11T15:00:00+08:00"
        with pytest.raises(EltdxGatewayError, match="口径不匹配"):
            client.fetch_intraday_chunk(symbols)
    finally:
        client.close()


@pytest.mark.parametrize("version", ["3.2.3", "3.3.9", ["3.3.8"], None])
def test_unverified_gateway_versions_do_not_reach_rpc(version):
    def handle(request):
        assert request.url.path == "/health"
        return httpx.Response(200, json={"ok": True, "service": "eltdx", "version": version})

    client = EltdxGatewayClient(transport=httpx.MockTransport(handle))
    try:
        with pytest.raises(EltdxGatewayError):
            client.fetch_minute("515880.SH", None, None)
        with pytest.raises(EltdxGatewayError):
            client.fetch_intraday_chunk(["600519.SH"])
    finally:
        client.close()
