"""内置概念/行业 preset 启动不得自动拉取 (#199)。

ensure_builtin_presets 的契约是「只创建 config.json, 不拉取数据, 等待用户手动获取」;
但 preset 出厂 PullConfig.enabled=True 会让 PullScheduler.refresh 在启动时立即调度
_run_loop 并马上执行一次网络拉取 (启用后立即执行一次), 与契约矛盾。

回归断言: 内置 preset 出厂 pull.enabled 必须为 False —— scheduler 的 enabled 过滤
(ext_pull.refresh) 会因此跳过它们; 手动获取走 fetch_preset 独立路径, 不经过本开关
(该路径行为由 test_ext_preset_dimension_values / test_ext_pull_refresh 覆盖)。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.services import board_membership, strategy_cache
from app.services.ext_data import ExtConfigStore
from app.services.ext_presets import (
    _concept_preset,
    _industry_preset,
    ensure_builtin_presets,
)
from app.services.ext_pull import PullScheduler

_PRESET_IDS = ("ext_gn_ths", "ext_hy_ths")


def test_builtin_presets_ship_disabled() -> None:
    """出厂 preset 的 pull.enabled 必须为 False, 否则启动即网络拉取 (#199)。"""
    for preset in (_concept_preset(), _industry_preset()):
        assert preset.pull is not None
        assert preset.pull.url, "禁用归禁用, 手动获取仍需 url 配方"
        assert preset.pull.enabled is False, f"{preset.id} 启动即自动拉取, 违反启动契约"


def test_ensure_builtin_presets_writes_disabled_configs(tmp_path: Path) -> None:
    """全新数据目录: 启动只落禁用的 pull 配置, scheduler 扫描后无任务可建。"""
    asyncio.run(ensure_builtin_presets(tmp_path))

    store = ExtConfigStore(tmp_path)
    for cid in _PRESET_IDS:
        config = store.get(cid)
        assert config is not None, f"{cid} 配置未创建"
        assert config.pull is not None
        assert config.pull.enabled is False


def test_ensure_builtin_presets_keeps_existing_user_config(tmp_path: Path) -> None:
    """老用户/已存在的配置一律不动: 即使保留 enabled=True 也不被覆盖。"""
    asyncio.run(ensure_builtin_presets(tmp_path))
    store = ExtConfigStore(tmp_path)
    config = store.get("ext_gn_ths")
    assert config is not None and config.pull is not None
    config.pull.enabled = True
    store.upsert(config)

    asyncio.run(ensure_builtin_presets(tmp_path))

    refreshed = ExtConfigStore(tmp_path).get("ext_gn_ths")
    assert refreshed is not None and refreshed.pull is not None
    assert refreshed.pull.enabled is True, "已存在配置被静默改写, 违反「绝不覆盖」原则"


@pytest.mark.parametrize("enabled", [True, False])
async def test_migrating_legacy_url_preserves_user_schedule(tmp_path, enabled):
    await ensure_builtin_presets(tmp_path)
    store = ExtConfigStore(tmp_path)
    cfg = store.get("ext_gn_ths")
    cfg.label = "概念归属"
    cfg.pull.url = "https://shy313.com/api/plugins/market_flow/exports/ths-concepts"
    cfg.pull.enabled = enabled
    cfg.pull.schedule_minutes = 180
    store.upsert(cfg)

    await ensure_builtin_presets(tmp_path)
    migrated = store.get(cfg.id)
    assert migrated.pull.url == _concept_preset().pull.url
    assert migrated.pull.enabled is enabled
    assert migrated.pull.schedule_minutes == 180
    assert migrated.label == cfg.label
    config_file = tmp_path / "ext_data" / cfg.id / "config.json"
    saved = config_file.read_bytes()
    await ensure_builtin_presets(tmp_path)
    assert config_file.read_bytes() == saved


async def test_saved_schedule_fetches_membership_and_keeps_strategy_results(tmp_path, monkeypatch):
    await ensure_builtin_presets(tmp_path)
    store = ExtConfigStore(tmp_path)
    cfg = store.get("ext_hy_ths")
    cfg.pull.enabled = True
    store.upsert(cfg)
    strategy_cache.write_cache(tmp_path, "2026-01-05", {"sample": {"total": 1, "rows": []}})

    finished = asyncio.Event()
    upsert = ExtConfigStore.upsert

    def observe_write(self, item, **kwargs):
        upsert(self, item, **kwargs)
        if item.pull and item.pull.last_status in {"success", "error"}:
            finished.set()

    def snapshot(kind, data_dir, *, refresh):
        assert (kind, data_dir, refresh) == ("industry", tmp_path, True)
        edited = store.get(cfg.id)
        edited.label = "行业数据"
        edited.pull.schedule_minutes = 180
        upsert(store, edited, keep_strategy_cache=True)
        return {"rows": [{"symbol": "600000.SH", "industries": ["金融", "银行"]}]}

    monkeypatch.setattr(board_membership, "get_snapshot", snapshot)
    monkeypatch.setattr(ExtConfigStore, "upsert", observe_write)
    runner = PullScheduler()
    runner.start(tmp_path)
    try:
        runner.refresh(tmp_path)
        await asyncio.sleep(0)
        assert set(runner._tasks) == {cfg.id}
        await asyncio.wait_for(finished.wait(), timeout=10)
        saved = store.get(cfg.id)
        assert saved.pull.last_status == "success", saved.pull.last_message
        assert saved.pull.last_rows == 1
        assert saved.label == "行业数据"
        assert saved.pull.schedule_minutes == 180
        assert datetime.fromisoformat(saved.pull.next_run) - datetime.fromisoformat(saved.pull.last_run) == timedelta(hours=3)
        rows = pl.read_parquet(tmp_path / "ext_data" / cfg.id / "part.parquet")
        assert rows["所属同花顺行业"].to_list() == ["金融;银行"]
        assert strategy_cache.read_cache(tmp_path)["results"]["sample"]["total"] == 1
    finally:
        tasks = tuple(runner._tasks.values())
        runner.stop()
        await asyncio.gather(*tasks, return_exceptions=True)
