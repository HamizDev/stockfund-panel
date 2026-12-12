"""End-to-end experiment contracts without market, account, or model access."""

import json
import math
import socket
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.kronos import data
from app.custom.quant_lab import evidence, routes, service
from app.market_time import CN_TZ

BASE = "/api/custom/quant-lab"
SPEC = {"symbol": "510300.SH", "days": 120, "fill": False}


@pytest.fixture
def lab(monkeypatch, tmp_path):
    def offline(*_args, **_kwargs):
        pytest.fail("Unexpected external access")

    connect = socket.socket.connect

    def local_only(sock, destination):
        # Windows asyncio creates its wakeup socket pair over loopback.
        if isinstance(destination, tuple) and destination[0] in ("127.0.0.1", "::1"):
            return connect(sock, destination)
        return offline()

    monkeypatch.setattr(socket.socket, "connect", local_only)
    monkeypatch.setattr(data, "online_raw_daily", offline)
    clock = SimpleNamespace(now=datetime(2026, 10, 20, 16, tzinfo=CN_TZ), revised=None)
    start = date(2025, 1, 1)
    days = [d for i in range(900) if (d := start + timedelta(days=i)).weekday() < 5]
    monkeypatch.setattr(service, "cn_now", lambda: clock.now)
    monkeypatch.setattr(
        evidence.trading_calendar,
        "month_open_days",
        lambda y, m: {d for d in days if (d.year, d.month) == (y, m)},
    )

    def bars(_repo, symbol, _asset, _length, end, *, start_day, include_quote_ts):
        assert include_quote_ts
        index = [d for d in days if start_day <= d <= end]
        price = [round(2 + 0.08 * math.sin((d - start).days * 0.29), 3) for d in index]
        return pl.DataFrame(
            {
                "date": index,
                "symbol": [symbol] * len(index),
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": [1000.0 + float(clock.revised == d) for d in index],
            }
        )

    monkeypatch.setattr(data, "_raw_daily", bars)
    (tmp_path / "adj_factor").mkdir()
    pl.DataFrame(schema={"symbol": pl.String, "trade_date": pl.Date, "ex_factor": pl.Float64}).write_parquet(
        tmp_path / "adj_factor" / "all.parquet"
    )
    repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        get_name_map=lambda symbols: {s: "测试标的" for s in symbols},
        resolve_asset_type=lambda s: "etf" if s.startswith("51") else "stock",
    )
    app = FastAPI()
    app.state.repo = repo
    app.include_router(routes.build_router())
    with TestClient(
        app, base_url="http://testserver" + BASE + "/", client=("127.0.0.1", 40100)
    ) as client:
        yield client, repo, clock


def test_morning_anchor_not_counted_toward_30_sessions(lab, monkeypatch):
    client, repo, clock = lab
    clock.now = clock.now.replace(hour=10)
    checks = []

    def check(rows, days, symbol):
        checks.append((len(rows), len(days), symbol))
        if len(checks) == 2:
            raise evidence.EvidenceError("核对异常")
        return 0.05

    monkeypatch.setattr(evidence, "crosscheck", check)
    original = client.post("run", json={**SPEC, "check": True}).raise_for_status().json()
    assert original["evidence"]["last"] == "2026-10-19"
    path = "records/" + original["id"] + "/observe"
    clock.now = clock.now.replace(hour=16) + timedelta(days=41)
    assert client.post(path).status_code == 422
    assert "forward" not in service.read(repo, original["id"])
    partial = client.post(path).raise_for_status().json()
    assert partial["forward"]["first"] == "2026-10-21"
    assert partial["forward"]["days"] == 29
    clock.now += timedelta(days=1)
    complete = client.post(path).raise_for_status().json()
    assert complete["forward"]["days"] == 30
    assert complete["forward_crosscheck_pp"] == 0.05
    assert checks[-1] == (32, 32, SPEC["symbol"])
    assert client.post(path).json() == complete and len(checks) == 4


def test_lock_observe_and_guard_history(lab):
    client, repo, clock = lab
    result = client.post("run", json=SPEC).raise_for_status().json()
    assert not any(k.startswith("_") for k in result)
    assert len(result["trials"]) == 6 and result["test"]["days"] == 36
    assert result["evidence"]["train_count"] == 84
    path = "records/" + result["id"]
    assert client.get(path).json() == result
    assert client.get("history").json()["items"][0]["spec"] == result["spec"]
    assert client.post(path + "/observe").status_code == 422
    clock.now += timedelta(days=3)
    first = client.post(path + "/observe").raise_for_status().json()
    assert first["forward"]["days"] == 3 and first["forward"]["first"] == "2026-10-21"
    assert client.post(path + "/observe").json() == first
    clock.revised = date(2026, 10, 22)
    clock.now += timedelta(days=5)
    assert client.post(path + "/observe").status_code == 422
    assert client.get(path).json() == first
    clock.revised = None
    clock.now += timedelta(days=110)
    last = client.post(path + "/observe").raise_for_status().json()
    assert last["forward"]["days"] == 30
    assert last["forward"]["curve"][:3] == first["forward"]["curve"]
    assert last["test"] == result["test"] and last["trials"] == result["trials"]
    archive = service._file(repo, result["id"])
    payload = json.loads(archive.read_text(encoding="utf8"))
    payload["report"]["test"]["net"] = 123
    archive.write_text(json.dumps(payload), encoding="utf8")
    assert client.get(path).status_code == 503
    assert client.get("history").json()["damaged"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"days": 159},
        {"asset": "etf"},
        {"mode": "auto"},
        {"capital": 0},
        {"symbol": "../bad"},
        {"fill": "true"},
        {"script": "print(0)"},
    ],
)
def test_reject_arbitrary_inputs(lab, payload):
    client = lab[0]
    assert client.post("run", json={**SPEC, **payload}).status_code == 422
    assert client.get("history").json()["items"] == []


def test_conflict_and_incomplete_run(lab, monkeypatch):
    client, repo, _ = lab
    with service._gate:
        assert client.post("run", json=SPEC).status_code == 409
    monkeypatch.setattr(data, "_raw_daily", lambda *a, **kw: pl.DataFrame())
    record = client.post("run", json=SPEC).json()
    assert record["status"] == "failed" and not record["trials"] and not record["test"]
    assert client.get("history").json()["active"] is None
    assert client.post("records/" + record["id"] + "/observe").status_code == 422
    service.save(repo, dict(record, status="running"))
    assert client.get("records/" + record["id"]).json()["status"] == "failed"


def test_name_map_usable_on_cold_repository(tmp_path):
    from app.tickflow.repository import DataStore, KlineRepository

    repo = KlineRepository(DataStore(tmp_path))
    assert repo.get_name_map(["510300.SH"]) == {}


def test_research_only_routes_and_storage(lab):
    client, repo, _ = lab
    assert client.post("run", json={**SPEC, "mode": "ai"}).status_code == 422
    r = client.post("run", json=SPEC).raise_for_status().json()
    assert client.post("records/" + r["id"] + "/plan").status_code == 404
    assert not any(k.startswith("_") for k in r)
    assert service._root(repo).name == "quant_lab_research"
