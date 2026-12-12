"""Stocks and explicit index supplements may share a six-digit code."""

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from app.jobs import daily_pipeline
from app.services import kline_sync, quote_service
from app.tickflow import client
from app.tickflow.repository import DataStore, KlineRepository

DAY = date(2026, 12, 11)
STOCK = "000002.SZ"
INDICES = {"000002.SH", "399107.SZ", "000001.SH", "000905.SH"}


def quotes():
    return [
        {
            "symbol": symbol, "last_price": 3.03, "open": 3.05, "high": 3.09, "low": 3.0,
            "volume": 1000, "amount": 3030.0, "timestamp": 1796971461000,
        }
        for symbol in [STOCK, *sorted(INDICES)]
    ]


@pytest.fixture
def repo(tmp_path):
    repository = KlineRepository(DataStore(tmp_path))
    # Old installations stored ETF rows in the index table. The other benchmarks are missing.
    repository.save_index_instruments(pl.DataFrame({
        "symbol": ["000905.SH", "510300.SH"],
        "asset_type": ["index", "etf"],
    }))
    return repository


def test_split_snapshot_with_incomplete_metadata(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(quote_service, "cn_today", lambda: DAY)
    monkeypatch.setattr(quote_service, "_persist_last_fetch", lambda ms: None)
    service = quote_service.QuoteService()
    service.set_repo(repo)
    monkeypatch.setattr(service, "_evaluate_monitors", lambda *a, **kw: None)
    monkeypatch.setattr(service, "_broadcast_quote_updated", lambda: None)
    enriched = {}

    def capture(df, extra, asset_type="stock", merge=False):
        enriched[asset_type] = set(df["symbol"])

    monkeypatch.setattr(service, "_flush_live_enriched", capture)
    records = quotes()
    records.append({**records[0], "symbol": "510300.SH"})
    service._process_full_market_records(records, t0=0.0, now_ts=0.0)
    for asset, table, expected in [
        ("stock", "kline_daily", {STOCK}),
        ("etf", "kline_etf_daily", {"510300.SH"}),
        ("index", "kline_index_daily", INDICES),
    ]:
        path = tmp_path / table / f"date={DAY}" / "part.parquet"
        assert set(pl.read_parquet(path)["symbol"]) == expected
        assert enriched[asset] == expected


def test_stock_only_snapshot_excludes_indices_and_preserves_timestamp(repo, tmp_path, monkeypatch):
    response = quotes()
    response.append({**response[0], "symbol": "510300.SH"})
    api = SimpleNamespace(get_by_universes=lambda universes: response)
    monkeypatch.setattr(client, "get_client", lambda: SimpleNamespace(quotes=api))
    monkeypatch.setattr(kline_sync, "cn_today", lambda: DAY)
    assert kline_sync.sync_daily_by_quotes(repo) == 1
    response.pop(0)
    assert kline_sync.sync_daily_by_quotes(repo) == 0
    path = tmp_path / "kline_daily" / f"date={DAY}" / "part.parquet"
    assert pl.read_parquet(path).select("symbol", "quote_ts").rows() == [(STOCK, 1796971461000)]


@pytest.mark.parametrize("batch", [False, True])
def test_stock_universe_filters_benchmarks_even_if_metadata_incomplete(repo, tmp_path, monkeypatch, batch):
    monkeypatch.setattr(daily_pipeline, "settings", SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(daily_pipeline, "DEMO_SYMBOLS", ())
    pool = [STOCK, "510300.SH", "515880.SH", *INDICES]
    monkeypatch.setattr(daily_pipeline, "get_pool", lambda name, **kw: pool)
    capset = SimpleNamespace(has=lambda cap: batch)
    assert daily_pipeline._resolve_universe(capset, repo) == [STOCK, "510300.SH", "515880.SH"]
