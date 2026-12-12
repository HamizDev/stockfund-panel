# ruff: noqa: RUF001 -- Chinese UI copy.
"""On-demand experiments with isolated evidence and immutable rule selection."""

from __future__ import annotations

import json
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import polars as pl
from starlette.concurrency import run_in_threadpool

from app.market_time import CN_TZ, cn_now
from app.services.fs_utils import atomic_write_text

from . import engine, evidence

_gate = threading.Lock()
_active: str | None = None


class BusyError(Exception):
    pass


def _root(repo) -> Path:
    base = Path(repo.store.data_dir).resolve()
    path = base / "user_data" / "quant_lab_research"
    if not path.resolve().is_relative_to(base):
        raise OSError("研究目录不在数据区")
    return path


def _file(repo, identifier):
    if not re.fullmatch("[a-f0-9]{32}", identifier):
        raise ValueError("无效实验编号")
    root = _root(repo)
    path = root / f"{identifier}.json"
    if path.is_symlink() or path.with_suffix(".json.tmp").is_symlink():
        raise OSError("无效研究文件")
    return path


def save(repo, report):
    path = _file(repo, report["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"report": report, "checksum": evidence.digest(report)}
    atomic_write_text(
        path,
        json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        mode=0o600,
    )


def read(repo, identifier):
    path = _file(repo, identifier)
    if not path.is_file():
        raise FileNotFoundError
    if path.stat().st_size > 1_000_000:
        raise ValueError("实验归档过大")
    data = json.loads(path.read_text("utf-8"))
    report = data["report"]
    if report["id"] != identifier or data["checksum"] != evidence.digest(report):
        raise ValueError("实验归档完整性校验失败")
    if report["status"] == "running" and identifier != _active:
        report.update(status="failed", message="任务已中断，未自动重跑")
    return report


def public(report):
    fields = ("id", "created", "version", "spec", "policy", "status", "message", "trials",
              "test", "evidence", "locked", "forward", "forward_source", "forward_crosscheck_pp")
    return {key: report[key] for key in fields if key in report}


def _names(repo, symbols):
    if not symbols:
        return {}
    try:
        names = repo.get_name_map(list(dict.fromkeys(symbols)))
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return {}
    return {key: name.strip() for key, name in names.items() if isinstance(name, str)}


def present(repo, report):
    """Enrich one detail without updating the archive, rankings or historical verdict."""
    result = public(report)
    symbol = report["spec"]["symbol"]
    result["name"] = _names(repo, [symbol]).get(symbol, "")
    if (
        report.get("test")
        and report["status"] in ("rejected", "insufficient", "observe")
        and report["version"] == engine.VERSION
        and report["policy"] == engine.POLICY
        and report.get("_prices")
        and evidence.digest(report["_prices"]) == report["evidence"]["digest"]
    ):
        result["comparison"] = engine.comparison(
            report["_prices"], report["cut"], report["test"], report["spec"]
        )
    return result


def history(repo):
    items = []
    damaged = 0
    paths = sorted(
        (p for p in _root(repo).glob("*.json") if re.fullmatch("[0-9a-f]{32}", p.stem)),
        key=lambda p: p.stat().st_mtime_ns,
        reverse=True,
    )
    for path in paths[:40]:
        try:
            r = read(repo, path.stem)
            items.append(
                {
                    "id": r["id"],
                    "symbol": r["spec"]["symbol"],
                    "created": r["created"],
                    "spec": r["spec"],
                    "status": r["status"],
                    "mode": r["spec"]["mode"],
                    "count": len(r["trials"]),
                    "net": r["test"]["net"] if r.get("test") else None,
                }
            )
        except (OSError, ValueError, KeyError, TypeError):
            damaged += 1
    names = _names(repo, [item["symbol"] for item in items])
    for item in items:
        item["name"] = names.get(item["symbol"], "")
    return {"items": items, "damaged": damaged, "active": _active}


def _rule(report):
    best = report["trials"][0]
    return best["family"], best["window"]


def _verdict(report):
    result = report["test"]
    if not result["pairs"]:
        return "insufficient", "留出段没有完成交易，暂不判断"
    if result["net"] <= 0 or result["excess"] <= 0:
        return "rejected", "留出段未同时盈利且跑赢同费用基准，本轮淘汰"
    if result["pairs"] < 10:
        return "insufficient", "留出段不足 10 笔完整交易，证据有限"
    return "observe", "留出段通过初筛，仍需锁定后观察"


async def run(repo, spec):
    global _active
    if not _gate.acquire(blocking=False):
        raise BusyError
    try:
        identifier = uuid4().hex
        _active = identifier
        report = {
            "id": identifier,
            "created": cn_now().isoformat(timespec="seconds"),
            "version": engine.VERSION,
            "spec": spec,
            "policy": engine.POLICY.copy(),
            "status": "running",
            "message": "核验交易日与行情",
            "trials": [],
            "test": None,
        }
        await run_in_threadpool(save, repo, report)
        try:
            spec, rows, cut, facts = await run_in_threadpool(evidence.prepare, repo, spec, cn_now())
            report.update(spec=spec, evidence=facts, _prices=rows, cut=cut)
            train = rows[:cut]
            if spec["mode"] == "defensive":
                ideas = {engine.DEFENSIVE: "事先固定的防守对照，不搜索参数"}
            else:
                ideas = dict.fromkeys(engine.DEFAULTS, "预先定义的对照规则")
            trials = await run_in_threadpool(engine.rank, train, spec, list(ideas))
            for trial in trials:
                trial["reason"] = ideas[(trial["family"], trial["window"])]
            report.update(trials=trials, message="研究段排名已固定")
            # Only a search needs a qualifying training trade. The predeclared
            # control remains informative even when it stays entirely in cash.
            if spec["mode"] != "defensive" and not trials[0]["eligible"]:
                report.update(
                    status="insufficient", message="所有候选在研究段均无完整交易，未打开留出段"
                )
            else:
                report.update(
                    locked=cn_now().isoformat(timespec="seconds"),
                    message="规则已锁定，正在计算留出段",
                )
                await run_in_threadpool(save, repo, report)
                result = await run_in_threadpool(engine.evaluate, rows, cut, _rule(report), spec)
                report["test"] = result
                status, message = _verdict(report)
                report.update(status=status, message=message)
        except evidence.EvidenceError as exc:
            report.update(status="failed", message=str(exc))
        except Exception:
            report.update(status="failed", message="研究中断，数据或本地计算异常。没有生成可用结论")
        await run_in_threadpool(save, repo, report)
        return await run_in_threadpool(present, repo, report)
    finally:
        _active = None
        _gate.release()


def observe(repo, identifier):
    """Replay only newly closed days after the lock. Keep original test and previous observations."""
    if not _gate.acquire(blocking=False):
        raise BusyError
    try:
        report = read(repo, identifier)
        if not report.get("test") or report["status"] not in (
            "observe",
            "insufficient",
            "rejected",
        ):
            raise evidence.EvidenceError("只有已完成留出检验的规则可以跟踪")
        if report["version"] != engine.VERSION or report["policy"] != engine.POLICY:
            raise evidence.EvidenceError("研究引擎或费用版本已变更，请新建实验")
        prices = report["_prices"]
        if evidence.digest(prices) != report["evidence"]["digest"]:
            raise evidence.EvidenceError("锁定行情指纹不一致")
        spec = report["spec"]
        previous = report.get("_observed", [])
        if report.get("forward", {}).get("days", 0) >= 30:
            return present(repo, report)
        locked = datetime.fromisoformat(report["locked"]).astimezone(CN_TZ).date()
        end = date.fromisoformat(prices[-1]["time"])
        # From the anchor day, at most three future months are needed to observe 30 sessions.
        stop = min(
            cn_now(), datetime.combine(end + timedelta(days=100), datetime.max.time(), CN_TZ)
        )
        timeline = evidence.sessions(stop, 100)
        if end not in timeline:
            raise evidence.EvidenceError("无法对齐观察起点")
        fresh = [d for d in timeline if d > end]
        allowed = [d for d in fresh if d > locked][:30]
        if not allowed:
            raise evidence.EvidenceError("锁定后还没有新的完整交易日")
        days = [end] + [d for d in fresh if d <= allowed[-1]]
        if previous and [row["time"] for row in previous] != [
            d.isoformat() for d in days[1 : len(previous) + 1]
        ]:
            raise evidence.EvidenceError("观察日历与归档不一致，保留原记录")
        if len(previous) == len(days) - 1:
            return present(repo, report)
        extension, source = evidence.get_prices(repo, spec, days)
        if extension[0] != prices[-1] or extension[1 : len(previous) + 1] != previous:
            raise evidence.EvidenceError("行情与已归档的观察记录不一致，保留原记录")
        if spec["check"]:
            report["forward_crosscheck_pp"] = evidence.crosscheck(extension, days, spec["symbol"])
        extra = extension[1:]
        all_rows = prices + extra
        start = len(all_rows) - len(allowed)
        observed = engine.evaluate(all_rows, start, _rule(report), spec)
        report.update(forward=observed, _observed=extra, forward_source=source)
        save(repo, report)
        return present(repo, report)
    finally:
        _gate.release()
