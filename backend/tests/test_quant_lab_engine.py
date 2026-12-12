from __future__ import annotations

import socket
from datetime import UTC, date, datetime, time, timedelta
from itertools import count, islice
from types import SimpleNamespace
from unittest.mock import Mock

import polars as pl
import pytest

from app.custom.fund import client as fund_client
from app.custom.kronos import data as kronos_data
from app.custom.quant_lab import engine, evidence, raw_fallback
from app.market_time import CN_TZ

STOCK = "600001.SH"
ETF = "510300.SH"
DAYS = (date(2026, 12, 1), date(2026, 12, 3), date(2026, 12, 4))
TREND = ("trend", 5)


@pytest.fixture(autouse=True)
def _deny_network(monkeypatch):
    def fail_if_connected(*_args, **_kwargs):
        pytest.fail("Quant lab tests must not connect to the network")

    monkeypatch.setattr(socket.socket, "connect", fail_if_connected)
    monkeypatch.setattr(socket.socket, "connect_ex", fail_if_connected)


def _dates(length):
    start = date(2026, 7, 6)
    days = (start + timedelta(days=i) for i in count())
    return list(islice((day for day in days if day.weekday() < 5), length))


def _bars(closes, *, opens=None, zero_at=()):
    if opens is None:
        opens = closes
    return [
        {
            "time": day.isoformat(),
            "open": op,
            "high": max(op, close),
            "low": min(op, close),
            "close": close,
            "volume": 0 if index in zero_at else 100_000,
        }
        for index, (day, op, close) in enumerate(
            zip(_dates(len(closes)), opens, closes, strict=True)
        )
    ]


def test_stock_ex_date_limits_and_verification(tmp_path):
    spec = dict(symbol=STOCK, asset="stock", capital=10_000)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    path = tmp_path / "adj_factor" / "all.parquet"
    with pytest.raises(evidence.EvidenceError, match="除权因子表"):
        evidence._stock_factors(repo, spec, DAYS)
    path.parent.mkdir()
    event = pl.DataFrame({"symbol": [STOCK], "trade_date": [DAYS[1]], "ex_factor": [10 / 9.8]})
    event.write_parquet(path)
    factors = evidence._stock_factors(repo, spec, DAYS)
    frame = _frame(closes=(10.0, 10.78, 10.50)).with_columns(pl.lit(STOCK).alias("symbol"))
    verified = evidence._checked(frame, spec, DAYS, factors)
    assert "ex_factor" not in verified[0] and verified[1]["ex_factor"] == pytest.approx(10 / 9.8)
    rows = _bars([10.0] * engine.WARMUP) + verified[1:]
    result = engine.simulate(rows, engine.WARMUP, ("hold", 1), spec)
    assert result["blocked"] == 1 and result["fills"][0]["day"] == DAYS[2].isoformat()
    assert engine.close_history(rows)[-3:] == pytest.approx([9.8, 10.78, 10.50])
    pl.concat([event, event]).write_parquet(path)
    with pytest.raises(evidence.EvidenceError, match="重复"):
        evidence._stock_factors(repo, spec, DAYS)


def test_stock_unknown_historical_warning_status_conservative_open():
    spec = dict(symbol=STOCK, asset="stock", capital=10_000)
    rows = _bars([10.0] * engine.WARMUP + [10.5])
    rows[-1]["time"] = "2026-07-03"
    assert engine.simulate(rows, engine.WARMUP, ("hold", 1), spec)["blocked"] == 1
    rows[-1]["time"] = "2026-07-06"
    assert engine.simulate(rows, engine.WARMUP, ("hold", 1), spec)["blocked"] == 0
    assert engine._legacy_boundary(10, STOCK, {"time": "2026-07-03", "open": 9.5}, False, 9.495)
    assert not engine._legacy_boundary(10, STOCK, {"time": "2026-07-03", "open": 10.6}, True, 10.61)


def _frame(days=DAYS, closes=(10.0, 10.4, 10.2)):
    return pl.DataFrame(
        {
            "symbol": [ETF] * len(days),
            "date": days,
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [100_000.0] * len(days),
        }
    )


@pytest.mark.parametrize(
    ("symbol", "asset", "capital", "quantity", "fees", "slippage", "curve", "reference"),
    [
        (STOCK, "stock", 10_008, 900, (5.0, 9.59), 9.09, (-0.9942, 1.5620), 2.6029),
        (ETF, "etf", 10_008, 900, (5.0, 5.0), 9.09, (-0.9942, 1.6078), 2.6029),
        (STOCK, "stock", 200_000, 19_900, (49.77, 152.16), 200.99, (-1.0696, 1.7885), 2.9104),
        (ETF, "etf", 200_000, 19_900, (49.77, 50.72), 200.99, (-1.0696, 1.8393), 2.9104),
    ],
)
def test_signal_executes_next_session_open_and_uses_same_costs_as_hold(
    symbol, asset, capital, quantity, fees, slippage, curve, reference
):
    history = [10.0] * (engine.WARMUP - 1) + [10.5]
    rows = _bars([*history, 9.90, 10.30], opens=[*history, 10.00, 10.20])
    result = engine.evaluate(
        rows, engine.WARMUP, TREND, dict(symbol=symbol, asset=asset, capital=capital)
    )

    # Friday's close triggers a Monday buy even though Monday's close signals an exit.
    # The exit cannot occur before Tuesday's open.
    buy, sell = result["fills"]
    assert (buy["side"], buy["signal"], buy["day"]) == ("buy", "2026-08-28", "2026-08-31")
    assert (sell["side"], sell["signal"], sell["day"]) == ("sell", "2026-08-31", "2026-09-01")
    assert (buy["qty"], sell["qty"]) == (quantity, quantity)
    assert (buy["price"], sell["price"]) == pytest.approx((10.005, 10.1949))
    assert (buy["fee"], sell["fee"]) == pytest.approx(fees)
    assert result["fees"] == pytest.approx(sum(fees))
    assert result["slippage"] == pytest.approx(slippage)
    assert result["curve"] == pytest.approx(curve)
    assert result["reference"] == pytest.approx([curve[0], reference])
    assert result["net"] == pytest.approx(curve[-1])
    assert result["drawdown"] == pytest.approx(curve[0])
    assert result["excess"] == pytest.approx(curve[-1] - reference, abs=0.0001)
    assert (result["pairs"], result["open_qty"], result["win_rate"], result["blocked"]) == (
        1,
        0,
        100,
        0,
    )


def test_limit_openings_and_zero_volume_block_buys_and_sells():
    start = engine.WARMUP
    history = [10.0] * (start - 1) + [10.5]
    rows = _bars(
        [*history, 11.55, 11.6, 10.9, 9.81, 9.95, 9.98],
        opens=[*history, 11.55, 11.6, 11.4, 9.81, 10.0, 9.92],
        zero_at=(start + 1, start + 4),
    )
    result = engine.simulate(rows, start, TREND, dict(symbol=STOCK, asset="stock", capital=10_008))

    assert result["blocked"] == 4
    assert [(fill["side"], fill["signal"], fill["day"]) for fill in result["fills"]] == [
        ("buy", rows[start + 1]["time"], rows[start + 2]["time"]),
        ("sell", rows[start + 4]["time"], rows[start + 5]["time"]),
    ]
    assert (result["pairs"], result["open_qty"], result["win_rate"]) == (1, 0, 0)


@pytest.mark.parametrize(
    ("symbol", "asset", "previous", "expected"),
    [
        (STOCK, "stock", 10.15, (11.17, 9.14)),
        ("689009.SH", "stock", 10.0, (12.0, 8.0)),
        ("920001.BJ", "stock", 10.0, (13.0, 7.0)),
        (ETF, "etf", 1.015, (1.117, 0.914)),
        ("588270.SH", "etf", 5.0, (6.0, 4.0)),
        ("159781.SZ", "etf", 1.0, (1.2, 0.8)),
    ],
)
def test_exchange_limit_ratio_and_half_up_price_tick(symbol, asset, previous, expected):
    assert engine.limits(previous, symbol, asset) == pytest.approx(expected)


@pytest.mark.parametrize(
    "capital,quantity", [(1500, 0), (2005, 0), (2006, 200), (1_000_000, 99_900)]
)
def test_star_minimum_after_slippage_and_commission(capital, quantity):
    rows = _bars([10.0] * (engine.WARMUP + 1))
    spec = dict(symbol="688001.SH", asset="stock", capital=capital)
    result = engine.simulate(rows, engine.WARMUP, ("hold", 1), spec)
    assert result["open_qty"] == quantity


@pytest.mark.parametrize(
    ("symbol", "ex", "ratio"),
    [
        ("515880.SH", date(2026, 2, 3), 3),
        ("515880.SH", date(2026, 7, 6), 2),
        ("159516.SZ", date(2026, 3, 30), 2),
        ("159516.SZ", date(2026, 7, 10), 2),
    ],
)
def test_share_split_rebases_only_from_ex_day_without_false_drawdown(symbol, ex, ratio):
    days = [ex - timedelta(days=41 - i) for i in range(43)]
    closes = [float(ratio)] * 41 + [1.0, 1.0]
    frame = _frame(days, closes).with_columns(pl.lit(symbol).alias("symbol"))
    spec = dict(symbol=symbol, asset="etf", capital=10000)
    rows = evidence._checked(frame, spec, days)
    assert rows[41]["split"] == ratio and rows[40]["close"] == ratio
    result = engine.simulate(rows, 40, ("hold", 1), spec)
    assert len(result["fills"]) == 1 and result["open_qty"] == result["fills"][0]["qty"] * ratio
    assert len(set(result["curve"])) == 1 and result["drawdown"] > -0.2
    assert engine.close_history(rows) == [1.0] * 43
    assert engine.close_history(rows[:41]) == closes[:41]
    adjusted = frame.with_columns(
        pl.lit(1.0).alias("close"),
        pl.lit(1.0).alias("high"),
        pl.lit(1.0).alias("open"),
        pl.lit(1.0).alias("low"),
    )
    with pytest.raises(evidence.EvidenceError, match="价格跳变"):
        evidence._checked(adjusted, spec, days)


def test_buy_requires_cash_for_one_lot_and_commission():
    history = [10.0] * (engine.WARMUP - 1) + [10.5]
    rows = _bars([*history, 10.0])
    result = engine.simulate(
        rows, engine.WARMUP, TREND, dict(symbol=STOCK, asset="stock", capital=1_005)
    )

    assert result["blocked"] == 1
    assert result["fills"] == []
    assert (result["fees"], result["net"], result["open_qty"]) == (0, 0, 0)


def test_open_positions_and_no_signals_are_not_closed_trades():
    spec = dict(symbol=STOCK, asset="stock", capital=10_008)
    flat = _bars([10.0] * (engine.WARMUP + 3))
    result = engine.evaluate(flat, engine.WARMUP, TREND, spec)
    assert (result["net"], result["fees"], result["pairs"], result["win_rate"]) == (0, 0, 0, None)
    assert result["fills"] == []
    assert result["baseline"] < 0

    rising = _bars([10.0] * engine.WARMUP + [10.1, 10.2, 10.8])
    result = engine.simulate(rising, engine.WARMUP, TREND, spec)
    (trial,) = engine.rank(rising, spec, [TREND])
    assert [fill["side"] for fill in result["fills"]] == ["buy"]
    assert result["open_qty"] == 900
    assert result["net"] > 0
    assert (result["pairs"], result["win_rate"]) == (0, None)
    assert (trial["eligible"], trial["q"]) == (False, None)


def test_training_fdr_and_ranking_survive_divergent_holdouts():
    spec = dict(symbol=STOCK, asset="stock", capital=10_008)
    prices = [
        10.0,
        10.4,
        10.8,
        11.0,
        10.6,
        10.3,
        10.0,
        9.9,
        10.1,
        10.6,
        10.8,
        10.5,
        10.2,
        9.9,
        9.7,
        10.0,
        10.4,
        10.8,
        11.0,
        10.8,
        10.6,
        10.2,
    ]
    history = [10.0] * engine.WARMUP + prices
    up = _bars([*history, 10.8, 11.3, 11.8])
    down = _bars([*history, 9.7, 9.4, 9.2])
    cut = len(history)
    rules = [TREND, ("pullback", 5), ("breakout", 5), ("trend", 10)]
    rankings = engine.rank(up[:cut], spec, rules)

    assert [(r["family"], r["window"], r["pairs"]) for r in rankings] == [
        ("pullback", 5, 2),
        ("breakout", 5, 3),
        ("trend", 10, 2),
        ("trend", 5, 3),
    ]
    assert [r["net"] for r in rankings] == pytest.approx([15.6882, -18.2551, -19.1331, -19.2544])
    assert [r["t"] for r in rankings] == pytest.approx([1.313, -3.650, -4.623, -4.708])
    assert [r["q"] for r in rankings] == pytest.approx([0.18932, 0.00035, 0.00001, 0.00001])

    selected = (rankings[0]["family"], rankings[0]["window"])
    upward = engine.evaluate(up, cut, selected, spec)
    downward = engine.evaluate(down, cut, selected, spec)
    assert upward["net"] > 0 > downward["net"]
    assert upward["dates"] == downward["dates"] == [row["time"] for row in up[cut:]]
    assert upward["fills"][0]["signal"] == downward["fills"][0]["signal"] == up[cut - 1]["time"]
    assert upward["fills"][0]["side"] == downward["fills"][0]["side"] == "buy"
    assert engine.rank(down[:cut], spec, rules) == rankings


@pytest.mark.parametrize(
    ("minute", "expected"),
    [(29, [date(2026, 11, 30), *DAYS[:2]]), (30, list(DAYS))],
)
def test_calendar_does_not_include_incomplete_cn_session_or_infer_weekdays(
    monkeypatch, minute, expected
):
    months = {
        (2026, 12): frozenset((*DAYS, date(2026, 12, 7))),
        (2026, 11): frozenset((date(2026, 11, 27), date(2026, 11, 30))),
    }
    lookup = Mock(side_effect=lambda year, month: months[(year, month)])
    monkeypatch.setattr(evidence.trading_calendar, "month_open_days", lookup)

    assert evidence.sessions(datetime(2026, 12, 4, 7, minute, tzinfo=UTC), 3) == expected


def test_calendar_outage_rejects_window(monkeypatch):
    lookup = Mock(side_effect=[frozenset(DAYS), None])
    monkeypatch.setattr(evidence.trading_calendar, "month_open_days", lookup)

    with pytest.raises(evidence.EvidenceError, match=r"2026-11.*交易日历不可核验"):
        evidence.sessions(datetime(2026, 12, 4, 8, tzinfo=UTC), 4)
    assert [call.args for call in lookup.call_args_list] == [(2026, 12), (2026, 11)]


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda df: df.filter(pl.col("date") != DAYS[1]), "交易日"),
        (lambda df: pl.concat([df, df.slice(0, 1)]), "重复"),
        (lambda df: df.drop("volume"), "成交量"),
        (lambda df: df.with_columns(pl.lit(-1.0).alias("volume")), "成交量"),
        (lambda df: df.with_columns(pl.lit(9.0).alias("high")), "开高低收"),
        (lambda df: df.with_columns(pl.lit(float("nan")).alias("open")), "开高低收"),
        (
            lambda df: df.with_columns(
                pl.when(pl.col("date") == DAYS[-1])
                .then(8.0)
                .otherwise(pl.col("open", "high", "low", "close"))
                .name.keep()
            ),
            "价格跳变",
        ),
    ],
    ids=[
        "gap",
        "duplicate",
        "no-volume",
        "negative-volume",
        "impossible-ohlc",
        "nan",
        "price-jump",
    ],
)
def test_invalid_local_evidence_is_rejected_without_opted_in_fetch(monkeypatch, mutate, reason):
    frame = mutate(_frame())
    raw = Mock(return_value=frame)
    online = Mock()
    monkeypatch.setattr(kronos_data, "_raw_daily", raw)
    monkeypatch.setattr(kronos_data, "online_raw_daily", online)
    repo = object()
    spec = dict(symbol=ETF, asset="etf", fill=False)

    with pytest.raises(evidence.EvidenceError, match=reason):
        evidence.get_prices(repo, spec, list(DAYS))
    raw.assert_called_once_with(
        repo, ETF, "etf", 3, DAYS[-1], start_day=DAYS[0], include_quote_ts=True
    )
    online.assert_not_called()


def _market_files(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_per_symbol_intraday_snapshot_cannot_finalize_on_other_symbol_close(tmp_path, monkeypatch):
    for i, day in enumerate(DAYS):
        path = tmp_path / "kline_etf_daily" / f"date={day}" / "part.parquet"
        path.parent.mkdir(parents=True)
        row = _frame().slice(i, 1)
        if i:
            ts = int(datetime.combine(day, time(15), CN_TZ).timestamp() * 1000)
            row = pl.concat(
                [
                    row.with_columns(
                        pl.lit(ts).alias("quote_ts"), pl.lit("510500.SH").alias("symbol")
                    ),
                    row.with_columns(pl.lit(ts - 3600000 if i == 1 else ts).alias("quote_ts")),
                ]
            )
        row.write_parquet(path)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    spec = dict(symbol=ETF, asset="etf", fill=False)
    with pytest.raises(evidence.EvidenceError, match="非当日收盘快照"):
        evidence.get_prices(repo, spec, list(DAYS))
    fetch = Mock(return_value=_frame())
    monkeypatch.setattr(kronos_data, "online_raw_daily", fetch)
    _, source = evidence.get_prices(repo, {**spec, "fill": True}, list(DAYS))
    assert "在线补查" in source
    fetch.assert_called_once_with(ETF, "etf", DAYS[0], DAYS[-1], strict=True)


def test_online_fill_requests_whole_raw_window_without_splicing_or_writes(tmp_path, monkeypatch):
    # A valid adjusted cache must never fill the holes in the original raw partition.
    local = tmp_path / "kline_etf_daily" / f"date={DAYS[0]}" / "part.parquet"
    local.parent.mkdir(parents=True)
    _frame().slice(0, 1).write_parquet(local)
    adjusted = _frame(closes=(5.0, 5.2, 5.1))
    for i, day in enumerate(DAYS):
        enriched = tmp_path / "kline_etf_enriched" / f"date={day}" / "part.parquet"
        enriched.parent.mkdir(parents=True)
        adjusted.slice(i, 1).write_parquet(enriched)
    before = _market_files(tmp_path)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    spec = dict(symbol=ETF, asset="etf", fill=True)
    monkeypatch.setattr(kronos_data.preferences, "get_daily_data_provider", lambda: "test-source")
    daily = Mock(return_value=_frame(closes=(12.0, 12.4, 12.2)))
    provider = Mock(return_value=SimpleNamespace(daily_price_basis="raw", get_daily=daily))
    monkeypatch.setattr(kronos_data.custom, "get_provider", provider)

    prices, source = evidence.get_prices(repo, spec, list(DAYS))

    assert [r["time"] for r in prices] == [day.isoformat() for day in DAYS]
    assert [r["close"] for r in prices] == [12.0, 12.4, 12.2]
    assert source == "在线补查全窗口 · 原始日线"
    provider.assert_called_once_with("test-source", use_failover=False)
    daily.assert_called_once_with(
        [ETF],
        start_time=datetime.combine(DAYS[0], time.min),
        end_time=datetime.combine(DAYS[-1], time(23, 59)),
        asset_type="etf",
    )
    assert _market_files(tmp_path) == before


@pytest.mark.parametrize("basis", ["raw", "qfq"])
def test_online_fill_rejects_remaining_gaps_and_adjusted_provider(monkeypatch, basis):
    # Together these two frames cover all dates. Neither is sufficient on its own.
    frame = _frame()
    local = Mock(return_value=frame.slice(0, 1))
    daily = Mock(return_value=frame.slice(1))
    monkeypatch.setattr(kronos_data, "_raw_daily", local)
    monkeypatch.setattr(kronos_data.preferences, "get_daily_data_provider", lambda: "test-source")
    provider = Mock(return_value=SimpleNamespace(daily_price_basis=basis, get_daily=daily))
    monkeypatch.setattr(kronos_data.custom, "get_provider", provider)

    reason = "补查后仍有问题.*交易日" if basis == "raw" else "原始日线源补查未成功"
    with pytest.raises(evidence.EvidenceError, match=reason):
        evidence.get_prices(object(), dict(symbol=ETF, asset="etf", fill=True), list(DAYS))
    provider.assert_called_once_with("test-source", use_failover=False)
    if basis == "raw":
        daily.assert_called_once()
    else:
        daily.assert_not_called()


@pytest.mark.parametrize("n_primary", [0, 2])
def test_stocksdk_gap_switches_entire_etf_window_and_rechecks_dates(monkeypatch, n_primary):
    local = Mock(return_value=_frame().head(1))
    primary = Mock(return_value=_frame().head(n_primary))
    secondary = Mock(return_value=_frame(closes=(12.0, 12.4, 12.2)))
    monkeypatch.setattr(kronos_data, "_raw_daily", local)
    monkeypatch.setattr(kronos_data, "online_raw_daily", primary)
    monkeypatch.setattr(raw_fallback.source_routing, "enabled", lambda: True)
    monkeypatch.setattr(raw_fallback.preferences, "get_daily_data_provider", lambda: "stocksdk")
    monkeypatch.setattr(raw_fallback, "fallback_daily", secondary)
    spec = dict(symbol=ETF, asset="etf", fill=True)

    prices, _ = evidence.get_prices(object(), spec, list(DAYS))

    secondary.assert_called_once_with(ETF, list(DAYS))
    assert [row["close"] for row in prices] == [12.0, 12.4, 12.2]
    # The missing day in the alternate source must not be filled from either prior frame.
    secondary.return_value = secondary.return_value.tail(2)
    with pytest.raises(evidence.EvidenceError):
        evidence.get_prices(object(), spec, list(DAYS))


@pytest.mark.parametrize("enabled, complete", [(False, False), (True, True)])
def test_no_secondary_request_without_permission_or_gap(monkeypatch, enabled, complete):
    monkeypatch.setattr(kronos_data, "_raw_daily", Mock(return_value=pl.DataFrame()))
    primary = _frame() if complete else _frame().head(1)
    monkeypatch.setattr(kronos_data, "online_raw_daily", Mock(return_value=primary))
    monkeypatch.setattr(raw_fallback.source_routing, "enabled", lambda: enabled)
    monkeypatch.setattr(raw_fallback.preferences, "get_daily_data_provider", lambda: "stocksdk")
    secondary = Mock()
    monkeypatch.setattr(raw_fallback, "fallback_daily", secondary)
    spec = dict(symbol=ETF, asset="etf", fill=True)
    if complete:
        prices, _ = evidence.get_prices(object(), spec, list(DAYS))
        assert [row["close"] for row in prices] == [10.0, 10.4, 10.2]
    else:
        with pytest.raises(evidence.EvidenceError):
            evidence.get_prices(object(), spec, list(DAYS))
    secondary.assert_not_called()


def _fuyao_stub(monkeypatch, days, prices):
    bars = [
        {
            "date_ms": int(datetime.combine(day, time.min, CN_TZ).timestamp() * 1_000),
            "close_price": price,
        }
        for day, price in zip(days, prices, strict=True)
    ]
    client = Mock()
    client.kline.return_value = bars
    monkeypatch.setattr(fund_client, "FuyaoFundClient", Mock(return_value=client))
    return client


def test_prepare_locks_split_and_retains_original_prices_after_crosscheck(monkeypatch):
    days = _dates(engine.WARMUP + 120)
    closes = [10.0, 10.4] * (len(days) // 2)
    client = _fuyao_stub(monkeypatch, days, [price / 2 for price in closes])
    raw = Mock(return_value=_frame(days, closes))
    online = Mock()
    monkeypatch.setattr(kronos_data, "_raw_daily", raw)
    monkeypatch.setattr(kronos_data, "online_raw_daily", online)
    monkeypatch.setattr(evidence, "sessions", Mock(return_value=days))
    repo = SimpleNamespace(
        get_name_map=Mock(return_value={ETF: "Test ETF"}),
        resolve_asset_type=Mock(return_value="etf"),
    )
    now = datetime.combine(days[-1], time(16), CN_TZ)
    spec = dict(symbol=ETF, days=120, check=True, fill=True)

    resolved, rows, cut, facts = evidence.prepare(repo, spec, now)

    assert resolved["asset"] == "etf"
    assert len(rows) == engine.WARMUP + 120
    assert cut == engine.WARMUP + 84
    assert (facts["train_count"], facts["train_end"], facts["first"], facts["last"]) == (
        84,
        days[cut - 1].isoformat(),
        days[engine.WARMUP].isoformat(),
        days[-1].isoformat(),
    )
    assert [row["close"] for row in rows] == closes
    assert facts["crosscheck_pp"] == pytest.approx(0.0)
    assert facts["digest"] == evidence.digest(rows)
    assert facts["source"] == "本地原始日线"
    evidence.sessions.assert_called_once_with(now, engine.WARMUP + 120)
    online.assert_not_called()
    client.kline.assert_called_once_with(
        ETF,
        int(datetime.combine(days[0], time.min, CN_TZ).timestamp() * 1_000),
        int(datetime.combine(days[-1], time.min, CN_TZ).timestamp() * 1_000),
    )
    client.close.assert_called_once_with()


@pytest.mark.parametrize(
    ("days", "prices", "reason"),
    [
        (DAYS, (5.0, 5.3, 5.1), "涨跌幅差超过 1 个百分点"),
        (DAYS[1:], (5.2, 5.1), "交易日未对齐"),
        ((DAYS[0], DAYS[0], DAYS[-1]), (5.0, 5.2, 5.1), "重复"),
        (DAYS, (5.0, float("inf"), 5.1), "价格无效"),
    ],
    ids=["return-mismatch", "missing-session", "duplicate-session", "invalid-price"],
)
def test_crosscheck_rejects_inconsistent_forward_adjusted_data(monkeypatch, days, prices, reason):
    client = _fuyao_stub(monkeypatch, days, prices)
    raw = [{"close": price} for price in (10.0, 10.4, 10.2)]

    with pytest.raises(evidence.EvidenceError, match=reason):
        evidence.crosscheck(raw, list(DAYS), ETF)
    client.close.assert_called_once_with()


def test_crosscheck_accepts_exactly_one_percentage_point_of_return_difference(monkeypatch):
    days = list(DAYS[:2])
    _fuyao_stub(monkeypatch, days, (5.0, 5.30))
    raw = [{"close": 10.0}, {"close": 10.50}]

    assert evidence.crosscheck(raw, days, ETF) == pytest.approx(1.0)
