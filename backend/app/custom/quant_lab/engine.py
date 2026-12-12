# ruff: noqa: RUF001 -- Chinese UI copy.
"""Long-only daily experiments. Only the selected rule can see holdout prices."""

from __future__ import annotations

from datetime import date
from statistics import fmean

from app.backtest.stats_v2 import bh_fdr_qvalues, newey_west_t, normal_two_sided_p
from app.price_limits import board_limit_pct, price_limit_pct
from app.strategy import paper

VERSION = "daily-2"
WARMUP = 40
POLICY = {
    "stock_rate": paper.DEFAULT_COMMISSION_PCT,
    "etf_rate": paper.DEFAULT_COMMISSION_PCT,
    "minimum": paper.MIN_COMMISSION,
    "stock_tax": 0.0005,
    "slippage_bps": 5,
    "lot": 100,
    "star_min": 200,
    "star_max": 100_000,
}
FAMILIES = {"trend": "均线趋势", "pullback": "回撤修复", "breakout": "区间突破"}
WINDOWS = (5, 10, 20, 30)
DEFAULTS = [(family, window) for family in FAMILIES for window in (10, 20)]
# Fixed before replay. Keep this outside the local and AI parameter searches.
DEFENSIVE = ("defensive", 20)


def rule_text(family: str, window: int) -> str:
    return {
        "trend": f"收盘高于{window}日均线持有，否则退出",
        "pullback": f"收盘低于{window}日均线2%进入，回到均线退出",
        "breakout": f"收盘突破此前{window}日最高收盘进入，跌破{window}日均线退出",
        "defensive": "收盘及5日均线均高于20日均线，且20日均线高于5日前时，以不超过一半资金模拟进入。收盘回落至20日均线或以下退出",
    }[family]


def signal(closes, family, window, invested):
    # 'closes' ends at the preceding close, never the execution day.
    last = closes[-1]
    mean = fmean(closes[-window:])
    if family == "hold":
        return True
    if family == "trend":
        return last > mean
    if family == "defensive":
        if invested:
            return last > mean
        return last > mean and fmean(closes[-5:]) > mean > fmean(closes[-window - 5 : -5])
    if family == "pullback":
        return last < (mean if invested else mean * 0.98)
    if family == "breakout":
        return last >= mean if invested else last > max(closes[-window - 1 : -1])
    raise ValueError("未知研究规则")


def limits(previous, symbol, asset, *, possible_st_on=None):
    from decimal import ROUND_HALF_UP, Decimal

    if asset == "stock":
        ratio = (
            price_limit_pct(symbol, possible_st_on, is_risk_warning=True)
            if possible_st_on else board_limit_pct(symbol)
        )
    else:
        ratio = (
            0.2
            if symbol in {"159781.SZ", "588270.SH", "589220.SH"}
            else paper.limit_pct(symbol, asset)
        )
    step = Decimal("0.001" if asset == "etf" else "0.01")
    return tuple(
        float(
            (Decimal(str(previous)) * (1 + sign * Decimal(str(ratio)))).quantize(
                step, rounding=ROUND_HALF_UP
            )
        )
        for sign in (1, -1)
    )


def _legacy_boundary(previous, symbol, row, want, price):
    # Historical warning names are unavailable. If today's opening print already
    # rules out the narrower band, keep the ordinary one. Never look at the close.
    day = date.fromisoformat(row["time"])
    if price_limit_pct(symbol, day, is_risk_warning=True) == board_limit_pct(symbol):
        return False
    up, down = limits(previous, symbol, "stock", possible_st_on=day)
    if not down <= row["open"] <= up:
        return False
    return price >= up if want else price <= down


def close_history(rows):
    """Rebase only when the ex-date has been reached, never on earlier clocks."""
    closes = []
    for row in rows:
        if ratio := row.get("split") or row.get("ex_factor"):
            closes = [p / ratio for p in closes]
        closes.append(row["close"])
    return closes


def simulate(rows, start, rule, spec, *, half_hold=False):
    """One action per open. Cash and positions are local variables only."""
    symbol, asset, capital = spec["symbol"], spec["asset"], spec["capital"]
    if start < WARMUP or start >= len(rows):
        raise ValueError("计算区间不足")
    commission = POLICY[asset + "_rate"]
    half = rule == DEFENSIVE or half_hold
    tax = POLICY["stock_tax"] if asset == "stock" else 0.0
    qty = blocked = wins = pairs = 0
    cash = peak = last = float(capital)
    entry = fees = slip = drawdown = 0.0
    closes = close_history(rows[:start])
    fills, curve, returns = [], [], []
    for i in range(start, len(rows)):
        row = rows[i]
        want = signal(closes, *rule, bool(qty))
        if ratio := row.get("split") or row.get("ex_factor"):
            # A price factor is not a share multiplier. Only verified splits change qty.
            qty *= row.get("split", 1)
            closes = [p / ratio for p in closes]
        if want != bool(qty):
            up, down = limits(closes[-1], symbol, asset)
            raw = row["open"]
            side = "buy" if want else "sell"
            price = paper.apply_slippage(raw, side, POLICY["slippage_bps"])
            # Slippage is a cost estimate, not an observed fill. Block at the price limit.
            if (
                row["volume"] <= 0
                or (want and price >= up)
                or (not want and price <= down)
                or (asset == "stock" and _legacy_boundary(closes[-1], symbol, row, want, price))
            ):
                blocked += 1
            else:
                budget = cash / 2 if half else cash
                amount = paper.qty_from_amount(budget, price) if want else qty
                if want:
                    star = asset == "stock" and symbol.startswith(("688", "689"))
                    if star:
                        amount = min(amount, POLICY["star_max"])
                    # Four-decimal simulated quotes times a 100-share lot settle
                    # to cents. Do not reject an exactly affordable order on float noise.
                    while (
                        amount
                        and round(amount * price + paper.buy_fee(amount, price, commission), 2)
                        > budget
                    ):
                        amount -= POLICY["lot"]
                    if star and amount < POLICY["star_min"]:
                        amount = 0
                    fee = paper.buy_fee(amount, price, commission)
                else:
                    fee = paper.sell_fee(amount, price, commission, tax)
                if amount <= 0:
                    blocked += 1
                else:
                    cost = round(amount * price, 2)
                    if want:
                        entry = round(cost + fee, 2)
                        cash = round(cash - entry, 2)
                        qty = amount
                    else:
                        cash = round(cash + cost - fee, 2)
                        qty = 0
                        pairs += 1
                        wins += int(round(cost - fee, 2) > entry)
                    fees += fee
                    slip += abs(price - raw) * amount
                    fills.append(
                        {
                            "signal": rows[i - 1]["time"],
                            "day": row["time"],
                            "side": side,
                            "qty": amount,
                            "price": price,
                            "fee": fee,
                        }
                    )
        closes.append(row["close"])
        equity = cash + qty * row["close"]
        returns.append(equity / last - 1)
        last = equity
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
        curve.append(round((last / capital - 1) * 100, 4))
    return {
        "net": curve[-1],
        "drawdown": round(drawdown * 100, 4),
        "pairs": pairs,
        "win_rate": round(wins / pairs * 100, 2) if pairs else None,
        "fees": round(fees, 2),
        "slippage": round(slip, 2),
        "open_qty": qty,
        "blocked": blocked,
        "fills": fills,
        "curve": curve,
        "returns": returns,
    }


def _summary(result):
    return {k: v for k, v in result.items() if k not in ("curve", "fills", "returns")}


def evaluate(rows, start, rule, spec):
    strategy = simulate(rows, start, rule, spec)
    baseline = simulate(rows, start, ("hold", 1), spec, half_hold=rule == DEFENSIVE)
    return {
        **_summary(strategy),
        "baseline": baseline["net"],
        "excess": round(strategy["net"] - baseline["net"], 4),
        "first": rows[start]["time"],
        "last": rows[-1]["time"],
        "days": len(rows) - start,
        "curve": strategy["curve"],
        "reference": baseline["curve"],
        "dates": [r["time"] for r in rows[start:]],
        "fills": strategy["fills"],
    }


def _held_days(fills, dates):
    positions = {f["day"]: f["side"] == "buy" for f in fills}
    invested = False
    count = 0
    for day in dates:
        invested = positions.get(day, invested)
        count += int(invested)
    return count


def comparison(rows, start, test, spec):
    """An after-the-fact control. Never used by rank, review or selection."""
    fixed = simulate(rows, start, DEFENSIVE, spec)
    reference = simulate(rows, start, ("hold", 1), spec, half_hold=True)
    dates = test["dates"]
    return {
        "held_days": _held_days(test["fills"], dates),
        "half_hold": reference["net"],
        "defensive": {
            **{k: fixed[k] for k in ("net", "drawdown", "pairs", "fees", "slippage", "curve")},
            "held_days": _held_days(fixed["fills"], dates),
        },
    }


def rank(train, spec, rules):
    """Rank training runs only. HAC and FDR are exploratory, within this single batch."""
    trials = []
    reference = simulate(train, WARMUP, ("hold", 1), spec, half_hold=rules == [DEFENSIVE])
    for family, window in rules:
        result = simulate(train, WARMUP, (family, window), spec)
        excess = [a - b for a, b in zip(result["returns"], reference["returns"], strict=True)]
        stats = newey_west_t(excess, 5)
        t = stats[0] if stats else None
        trials.append(
            {
                "family": family,
                "window": window,
                "label": "固定防守" if family == "defensive" else FAMILIES[family],
                "rule": rule_text(family, window),
                **_summary(result),
                "excess": round(result["net"] - reference["net"], 4),
                "t": round(t, 3) if t is not None else None,
                "p": normal_two_sided_p(t) if t is not None else None,
            }
        )
    for item, q in zip(trials, bh_fdr_qvalues([r["p"] for r in trials]), strict=True):
        item["q"] = round(q, 5) if q is not None else None
        item.pop("p")
        item["eligible"] = item["pairs"] > 0
    return sorted(trials, key=lambda x: (x["eligible"], x["net"], x["drawdown"]), reverse=True)
