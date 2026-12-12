# ruff: noqa: RUF001 -- Chinese UI copy.
"""Daily input verification. No persistence to the market data store."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, time, timedelta
from itertools import pairwise

import polars as pl

from app.market_time import CN_TZ
from app.services import trading_calendar

from .engine import WARMUP, limits

# Only verified integral share splits, keyed by ex-date, not record date.
# https://fundf10.eastmoney.com/fhsp_515880.html
# https://fundf10.eastmoney.com/fhsp_159516.html
# https://static.cninfo.com.cn/finalpage/2026-07-10/1225417952.PDF
_SPLITS = {
    "515880.SH": {"2026-02-03": 3, "2026-07-06": 2},
    "159516.SZ": {"2026-03-30": 2, "2026-07-10": 2},
}


class EvidenceError(ValueError):
    pass


def digest(value) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def sessions(now: datetime, count: int) -> list[date]:
    """Collect complete exchange sessions, never infer weekdays during outages."""
    day = now.astimezone(CN_TZ)
    end = day.date() - timedelta(days=int(day.time() < time(15, 30)))
    month = end.replace(day=1)
    dates = set()
    for _ in range(32):
        opened = trading_calendar.month_open_days(month.year, month.month)
        if opened is None:
            raise EvidenceError(f"{month:%Y-%m}交易日历不可核验，未开始研究")
        dates.update(d for d in opened if d <= end)
        if len(dates) >= count:
            return sorted(dates)[-count:]
        month = (month - timedelta(days=1)).replace(day=1)
    raise EvidenceError("无法确认完整交易日窗口")


def _stock_factors(repo, spec, days):
    if spec["asset"] != "stock":
        return {}
    path = repo.store.data_dir / "adj_factor" / "all.parquet"
    try:
        events = (
            pl.scan_parquet(path)
            .filter(
                (pl.col("symbol") == spec["symbol"])
                & pl.col("trade_date").is_between(days[0], days[-1])
            )
            .select("trade_date", "ex_factor")
            .collect()
        )
    except (OSError, pl.exceptions.PolarsError) as exc:
        raise EvidenceError("股票除权因子表无法核验，请先同步复权因子") from exc
    factors = {}
    for day, factor in events.iter_rows():
        if day not in days or day.isoformat() in factors:
            raise EvidenceError("股票除权日期重复或与交易日历不符")
        if not isinstance(factor, (int, float)) or not math.isfinite(factor) or factor <= 0:
            raise EvidenceError("股票除权因子无效")
        factors[day.isoformat()] = factor
    return factors


def _checked(frame, spec, days, factors=None):
    from app.custom.kronos.data import _rows

    if frame.is_empty() or not {"symbol", "date", "volume"}.issubset(frame.columns):
        raise EvidenceError("缺少成交量或价格")
    selected = frame.filter(
        (pl.col("symbol") == spec["symbol"]) & pl.col("date").is_between(days[0], days[-1])
    )
    missing = set(days).difference(selected["date"].to_list())
    if missing or selected.height != len(days):
        sample = "、".join(d.isoformat() for d in sorted(missing)[:3])
        raise EvidenceError(
            f"日线缺 {len(missing)} 个交易日 {sample}" if missing else "日线重复或含非交易日"
        )
    if "quote_ts" in selected.columns:
        from app.services.data_integrity import CLOSE_CUTOFF

        # Historical batch bars have a null marker. A later update to another
        # symbol in the same partition cannot finalize this symbol's snapshot.
        for day, ts in selected.select("date", "quote_ts").iter_rows():
            if ts is None:
                continue
            try:
                stamp = datetime.fromtimestamp(int(ts) / 1000, CN_TZ)
            except (ValueError, TypeError, OSError, OverflowError):
                raise EvidenceError(f"{day} 行情时间无法核验") from None
            if stamp.date() != day or stamp.time() < CLOSE_CUTOFF:
                raise EvidenceError(f"{day} 行情非当日收盘快照")
    try:
        rows = _rows(selected, spec["symbol"], "date", len(days))
    except ValueError as exc:
        raise EvidenceError("开高低收关系或日期无效") from exc
    if any(
        row["time"] != d.isoformat() or row["volume"] is None
        for row, d in zip(rows, days, strict=True)
    ):
        raise EvidenceError("行情日期或成交量不完整")
    events = _SPLITS.get(spec["symbol"], {}) if spec["asset"] == "etf" else {}
    factors = factors or {}
    for prev, row in pairwise(rows):
        ratio = events.get(row["time"], factors.get(row["time"], 1))
        up, down = limits(prev["close"] / ratio, spec["symbol"], spec["asset"])
        if row["high"] > up + 1e-7 or row["low"] < down - 1e-7:
            raise EvidenceError(f"{row['time']} 价格跳变，需核对除权折算或交易限制")
    # Only materialize the inputs used for the experiment.
    clean = [{k: r[k] for k in ("time", "open", "high", "low", "close", "volume")} for r in rows]
    for row in clean:
        if row["time"] in events:
            row["split"] = events[row["time"]]
        if row["time"] in factors:
            row["ex_factor"] = factors[row["time"]]
    return clean


def get_prices(repo, spec, days):
    from app.custom.kronos.data import _raw_daily, online_raw_daily

    factors = _stock_factors(repo, spec, days)
    try:
        frame = _raw_daily(
            repo,
            spec["symbol"],
            spec["asset"],
            len(days),
            days[-1],
            start_day=days[0],
            include_quote_ts=True,
        )
        return _checked(frame, spec, days, factors), "本地原始日线"
    except (OSError, pl.exceptions.PolarsError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, EvidenceError) else "本地原始日线无法核验"
        if not spec["fill"]:
            raise EvidenceError(reason + "，可启用在线补查") from None
    try:
        # Re-query the entire window from a single compatible source. Never splice adjusted prices.
        frame = online_raw_daily(spec["symbol"], spec["asset"], days[0], days[-1], strict=True)
        if spec["asset"] == "etf" and (
            frame.is_empty()
            or (
                {"date", "symbol"}.issubset(frame.columns)
                and set(days).difference(
                    frame.filter(pl.col("symbol") == spec["symbol"])["date"].to_list()
                )
            )
        ):
            from app.data_providers import source_routing
            from app.services import preferences

            from .raw_fallback import fallback_daily

            if source_routing.enabled() and preferences.get_daily_data_provider() == "stocksdk":
                fallback = fallback_daily(spec["symbol"], days)
                if not fallback.is_empty():
                    return _checked(fallback, spec, days), "腾讯备用源 · 全窗口原始日线"
        rows = _checked(frame, spec, days, factors)
    except EvidenceError as exc:
        raise EvidenceError(f"{reason}。在线补查后仍有问题：{exc}") from None
    except Exception:
        raise EvidenceError(f"{reason}，当前原始日线源补查未成功") from None
    return rows, "在线补查全窗口 · 原始日线"


def crosscheck(rows, days, symbol):
    """Use forward-adjusted data only for coverage and relative-change diagnostics."""
    from app.custom.fund.client import FuyaoFundClient

    start = int(datetime.combine(days[0], time.min, tzinfo=CN_TZ).timestamp() * 1000)
    end = int(datetime.combine(days[-1], time.min, tzinfo=CN_TZ).timestamp() * 1000)
    try:
        client = FuyaoFundClient()
        try:
            bars = client.kline(symbol, start, end)
        finally:
            client.close()
    except Exception:
        raise EvidenceError("扶摇日线核对不可用，请检查数据源授权和限流状态") from None
    prices = {}
    for bar in bars:
        try:
            day = datetime.fromtimestamp(int(bar["date_ms"]) / 1000, CN_TZ).date()
            close = float(bar["close_price"])
        except (KeyError, ValueError, TypeError, OSError, OverflowError):
            raise EvidenceError("扶摇日线字段不可核验") from None
        if day in prices or not math.isfinite(close) or close <= 0:
            raise EvidenceError("扶摇日线重复或价格无效")
        prices[day] = close
    if set(days) != set(prices):
        raise EvidenceError(f"扶摇前复权交易日未对齐，缺 {len(set(days) - set(prices))} 日")
    gaps = [
        abs(
            prices[days[i]] / prices[days[i - 1]]
            - rows[i]["close"] * rows[i].get("split", 1) / rows[i - 1]["close"]
        )
        * 100
        for i in range(1, len(days))
    ]
    if max(gaps) > 1.0 + 1e-10:
        raise EvidenceError(
            f"扶摇与原始行情在 {days[gaps.index(max(gaps)) + 1]} 的涨跌幅差超过 1 个百分点，需核对除权和折算"
        )
    return round(max(gaps), 4)


def prepare(repo, spec, now):
    names = repo.get_name_map([spec["symbol"]])
    if spec["symbol"] not in names:
        raise EvidenceError("本地证券名录未确认该标的，请先同步证券名录")
    asset = repo.resolve_asset_type(spec["symbol"])
    if asset not in ("stock", "etf") or (asset != "etf" and spec["check"]):
        raise EvidenceError("仅支持股票和 ETF，扶摇交叉核对仅用于 ETF")
    if asset == "stock" and "ST" in str(names[spec["symbol"]]).upper():
        raise EvidenceError("当前研究规则未覆盖风险警示股票")
    spec = {**spec, "asset": asset}
    days = sessions(now, spec["days"] + WARMUP)
    rows, origin = get_prices(repo, spec, days)
    gap = crosscheck(rows, days, spec["symbol"]) if spec["check"] else None
    cut = WARMUP + spec["days"] * 7 // 10
    evidence = {
        "source": origin,
        "splits": [{"day": row["time"], "ratio": row["split"]} for row in rows if row.get("split")],
        "digest": digest(rows),
        "crosscheck_pp": gap,
        "first": rows[WARMUP]["time"],
        "last": rows[-1]["time"],
        "train_end": rows[cut - 1]["time"],
        "train_count": cut - WARMUP,
        "warmup": WARMUP,
    }
    return spec, rows, cut, evidence
