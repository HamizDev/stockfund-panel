"""复盘行情日期、榜单来源日期与新闻发布时间的因果边界。"""
# ruff: noqa: RUF001 -- Chinese punctuation in assertions is intentional.

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from app.services import ai_provider, auction_benchmark, dragon_tiger, market_recap


def _repo(data_dir):
    return SimpleNamespace(store=SimpleNamespace(data_dir=data_dir))


async def _events(stream):
    return [json.loads(event) async for event in stream]


@pytest.mark.asyncio
async def test_requested_date_mismatch_stops_before_ai(tmp_path, monkeypatch):
    monkeypatch.setattr(market_recap, "build_market_overview", lambda *_, **__: {
        "as_of": "2026-08-26", "indices": [], "emotion": {},
    })
    ai_calls = []

    async def fake_stream(*args, **kwargs):
        ai_calls.append((args, kwargs))
        yield "should not run"

    monkeypatch.setattr(ai_provider, "stream_ai_text", fake_stream)
    events = await _events(market_recap.recap_market_stream(
        _repo(tmp_path), as_of=date(2026, 8, 27),
    ))

    assert events == [{
        "type": "error",
        "message": "复盘日期不匹配：请求 2026-08-27，实际行情日期 2026-08-26。请先同步对应日期行情后重试。",
    }]
    assert ai_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("breadth", [{"total": 0}, {}, None])
async def test_empty_breadth_stops_before_ai(tmp_path, monkeypatch, breadth):
    monkeypatch.setattr(market_recap, "build_market_overview", lambda *_, **__: {
        "as_of": "2026-08-27", "breadth": breadth, "indices": [], "emotion": {},
    })
    ai_calls = []

    async def fake_stream(*args, **kwargs):
        ai_calls.append((args, kwargs))
        yield "should not run"

    monkeypatch.setattr(ai_provider, "stream_ai_text", fake_stream)
    events = await _events(market_recap.recap_market_stream(
        _repo(tmp_path), as_of=date(2026, 8, 27),
    ))

    assert events == [{
        "type": "error",
        "message": "2026-08-27 的复盘行情样本为空或不完整，已停止生成。请先同步该日 A 股日 K 后重试。",
    }]
    assert ai_calls == []


@pytest.mark.asyncio
async def test_recap_uses_same_day_contexts_and_filters_future_or_unverifiable_news(tmp_path, monkeypatch):
    as_of = date(2026, 8, 27)
    overview_calls = []

    def build_overview(*args, **kwargs):
        overview_calls.append(kwargs)
        return {"as_of": as_of.isoformat(), "breadth": {"total": 1}, "indices": [], "emotion": {}}

    monkeypatch.setattr(market_recap, "build_market_overview", build_overview)
    lhb_dates = []
    benchmark_dates = []

    def lhb_context(_data_dir, target):
        lhb_dates.append(target)
        return "当日龙虎榜"

    def benchmark_context(_data_dir, target):
        benchmark_dates.append(target)
        return "当日竞价榜"

    monkeypatch.setattr(dragon_tiger, "build_recap_context", lhb_context)
    monkeypatch.setattr(auction_benchmark, "build_recap_context", benchmark_context)
    prompts = []

    async def fake_stream(messages, **kwargs):
        prompts.append(messages[1]["content"])
        yield "完成"

    monkeypatch.setattr(ai_provider, "stream_ai_text", fake_stream)
    news = [
        {
            "title": "当日新闻", "summary": "真实摘要", "published_at": "2026-08-27T15:30:00Z",
            "origins": [
                {"label": "财联社", "published_at": "2026-08-27T15:30:00Z"},
                {"label": "东财", "published_at": "2026-08-27T16:30:00Z"},
            ],
        },
        {"title": "更早新闻", "snippet": "早前摘要", "published_date": "2026/08/26"},
        {"title": "中文日期新闻", "summary": "中文日期摘要", "published_date": "2026年08月27日"},
        {"title": "北京时间新闻", "summary": "东八区摘要", "published_at": "2026-08-27T23:50:00+08:00"},
        {"title": "次日新闻", "summary": "未来内容", "published_at": "2026-08-27T16:30:00Z"},
        {"title": "无日期新闻", "summary": "无法核对的内容"},
        {"title": "无效日期新闻", "summary": "无法解析的内容", "published_at": "昨天"},
    ]
    events = await _events(market_recap.recap_market_stream(
        _repo(tmp_path), as_of=as_of, news=news,
    ))

    assert events[-1] == {"type": "done"}
    assert overview_calls[0]["recap_session"] is True
    assert lhb_dates == [as_of]
    assert benchmark_dates == [as_of]
    prompt = prompts[0]
    assert "当日龙虎榜" in prompt and "当日竞价榜" in prompt
    assert "当日新闻" in prompt and "真实摘要" in prompt
    assert "财联社" in prompt
    assert "东财" not in prompt
    assert "更早新闻" in prompt and "早前摘要" in prompt
    assert "中文日期新闻" in prompt and "中文日期摘要" in prompt
    assert "北京时间新闻" in prompt and "东八区摘要" in prompt
    assert "次日新闻" not in prompt
    assert "无日期新闻" not in prompt
    assert "无效日期新闻" not in prompt


def test_no_news_prompt_does_not_invent_specific_catalysts():
    prompt = market_recap._build_user_prompt({"as_of": "2026-08-27"}, [], "")

    assert "无可核验新闻数据" in prompt
    assert "不要编造具体新闻或催化因果" in prompt


def test_recap_summary_does_not_turn_missing_index_change_into_flat():
    summary = market_recap._recap_summary({
        "indices": [
            {"name": "上证指数", "change_pct": None},
            {"name": "深证成指", "change_pct": 0.0},
        ],
    })

    assert "上—" in summary
    assert "深+0.00%" in summary
