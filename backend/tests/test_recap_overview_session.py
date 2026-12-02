from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import polars as pl
import pytest

from app.market_time import CN_TZ
from app.services import market_overview_builder as overview
from app.services.ext_data import ExtConfigStore
from app.services.index_const import CORE_INDEX_SYMBOLS


class _DuckDBRepo:
    def __init__(self) -> None:
        self.db = duckdb.connect(":memory:")
        self.db.execute("CREATE TABLE kline_index_daily(symbol VARCHAR, date DATE, close DOUBLE)")

    def execute_all(self, sql: str, params: list) -> list[tuple]:
        return self.db.execute(sql, params).fetchall()


class _QuoteService:
    def __init__(self, rows: list[dict]) -> None:
        self.frame = pl.DataFrame(rows)

    def get_index_quotes(self, symbols: list[str]) -> pl.DataFrame:
        assert tuple(symbols) == CORE_INDEX_SYMBOLS
        return self.frame


def _epoch_ms(day: date, hour: int = 10) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=CN_TZ).timestamp() * 1000)


def test_recap_index_quotes_use_only_beijing_session_and_same_day_daily_fallback() -> None:
    today = date(2026, 12, 2)
    yesterday = today - timedelta(days=1)
    repo = _DuckDBRepo()
    daily = [
        ("000001.SH", yesterday, 2980.0), ("000001.SH", today, 3000.0),
        ("399001.SZ", yesterday, 11800.0), ("399001.SZ", today, 11900.0),
        ("399006.SZ", yesterday, 1950.0), ("399006.SZ", today, 2000.0),
        ("000680.SH", yesterday, 990.0), ("000680.SH", today, 1000.0),
        ("000688.SH", yesterday, 5000.0),
    ]
    repo.db.executemany("INSERT INTO kline_index_daily VALUES (?, ?, ?)", daily)
    quotes = _QuoteService([
        {"symbol": "000001.SH", "timestamp": _epoch_ms(today), "last_price": 3012.0,
         "change_pct": 1.0, "change_amount": 30.0, "_source_timestamp_verified": True},
        {"symbol": "399001.SZ", "timestamp": _epoch_ms(yesterday), "last_price": 9999.0,
         "change_pct": 9.0, "change_amount": 999.0, "_source_timestamp_verified": True},
        {"symbol": "399006.SZ", "timestamp": _epoch_ms(today), "last_price": 9998.0,
         "change_pct": 9.0, "change_amount": 999.0, "_source_timestamp_verified": False},
        {"symbol": "000680.SH", "timestamp": _epoch_ms(today + timedelta(days=1)), "last_price": 9997.0,
         "change_pct": 9.0, "change_amount": 999.0, "_source_timestamp_verified": True},
    ])

    rows = overview._index_quotes(repo, quotes, required_date=today)
    by_symbol = {row["symbol"]: row for row in rows}

    assert by_symbol["000001.SH"]["last_price"] == 3012.0  # 当日实时优先于日线收盘
    assert by_symbol["000001.SH"]["change_pct"] == 1.0
    assert by_symbol["399001.SZ"]["last_price"] == 11900.0  # 昨日分时作废;回退当日日线
    assert by_symbol["399001.SZ"]["change_pct"] == pytest.approx(100 / 11800 * 100)
    assert by_symbol["399006.SZ"]["last_price"] == 2000.0  # 来源时间未验证的报价不采纳
    assert by_symbol["000680.SH"]["last_price"] == 1000.0  # 次日报价不能进入本日复盘
    assert by_symbol["000688.SH"]["last_price"] is None  # 无当日日线时不泄漏昨日收盘
    assert by_symbol["000688.SH"]["change_pct"] is None


def test_latest_index_call_keeps_existing_unfiltered_quote_behavior() -> None:
    today = date(2026, 12, 2)
    stale_day = today - timedelta(days=1)
    repo = _DuckDBRepo()
    quote_service = _QuoteService([{
        "symbol": "000001.SH", "timestamp": _epoch_ms(stale_day), "last_price": 2888.0,
        "change_pct": -1.0, "change_amount": -29.0, "_source_timestamp_verified": True,
    }])

    rows = overview._index_quotes(repo, quote_service)

    assert rows[0]["symbol"] == "000001.SH"
    assert rows[0]["last_price"] == 2888.0
    assert rows[0]["change_pct"] == -1.0


def _write_config(data_dir: Path, config_id: str, mode: str) -> None:
    config_dir = data_dir / "ext_data" / config_id
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(json.dumps({
        "id": config_id,
        "label": config_id,
        "mode": mode,
        "fields": [{"name": "所属概念", "dtype": "string", "label": "所属概念"}],
    }, ensure_ascii=False), encoding="utf-8")


def _write_time_partition(data_dir: Path, partition_day: date, concept: str, physical_day: date) -> Path:
    part = data_dir / "ext_data" / "concept_industry" / "timeseries" / f"date={partition_day.isoformat()}" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": ["000001.SZ"], "所属概念": [concept], "date": [physical_day]}).write_parquet(part)
    return part


def test_historical_ext_rows_do_not_mix_adjacent_real_parquet_dates(tmp_path: Path) -> None:
    _write_config(tmp_path, "concept_industry", "timeseries")
    day_1, day_2, day_3 = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)
    _write_time_partition(tmp_path, day_1, "前一日概念", day_3)
    selected = _write_time_partition(tmp_path, day_2, "当日概念", day_1)
    _write_time_partition(tmp_path, day_3, "后一日概念", day_2)
    config = ExtConfigStore(tmp_path).load_all()[0]

    historical = overview._read_ext_rows(tmp_path, config, "所属概念", as_of=day_2)
    ordinary = overview._read_ext_rows(tmp_path, config, "所属概念")

    assert pl.read_parquet(selected).get_column("所属概念").to_list() == ["当日概念"]
    assert historical == [{"所属概念": "当日概念", "symbol": "000001.SZ"}]
    assert ordinary == [{"所属概念": "后一日概念", "symbol": "000001.SZ"}]


def test_historical_recap_does_not_fall_back_to_undated_snapshot(tmp_path: Path) -> None:
    _write_config(tmp_path, "static_snapshot", "snapshot")
    part = tmp_path / "ext_data" / "static_snapshot" / "part.parquet"
    pl.DataFrame({"symbol": ["000001.SZ"], "所属概念": ["无日期快照"]}).write_parquet(part)
    config = next(config for config in ExtConfigStore(tmp_path).load_all() if config.id == "static_snapshot")

    assert overview._read_ext_rows(tmp_path, config, "所属概念", as_of=date(2020, 1, 2)) == []
    assert overview._read_ext_rows(tmp_path, config, "所属概念") == [{"所属概念": "无日期快照", "symbol": "000001.SZ"}]
