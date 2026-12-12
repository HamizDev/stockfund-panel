"""实时指数核心清单 — 产品级固定契约 (单一权威)。

指数展示层 (侧栏指数条 / 市场总览) 固定五只核心指数, 不开放配置:
- 指数行情复用当前实时 provider 的显式代码请求;覆盖范围与可用性取决于已配置 provider;
- 后端消费方 (quote_service / overview / sector_monitor) 引用此处;前端 Layout
  与指数页维护同步清单, 修改时需同步更新, 当前没有自动生成/校验契约。

监控规则的指数标的不受此限 — quote_service 会把启用规则的指数并入显式拉取。
"""

CORE_INDEX_NAMES: dict[str, str] = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000680.SH": "科创综指",
    "000688.SH": "科创50",
}

CORE_INDEX_SYMBOLS: tuple[str, ...] = tuple(CORE_INDEX_NAMES.keys())


def required_index_symbols() -> set[str]:
    """维表未同步时也要让显式补拉与持久化分流覆盖同一组指数。"""
    from app.indicators.pipeline import BENCHMARK_INDEX_SYMBOLS

    return set(CORE_INDEX_SYMBOLS).union(BENCHMARK_INDEX_SYMBOLS)


def known_index_symbols(repo, *, etf_symbols: set[str] | None = None) -> set[str]:
    """按包含交易所的完整证券代码合并固定指数与本地指数维表。"""
    symbols = required_index_symbols()
    read_indices = getattr(repo, "get_index_symbol_set", None)
    if read_indices is not None:
        # Some older index tables also contain ETFs. Never mutate the cached
        # symbol sets, and keep the explicit benchmarks authoritative.
        if etf_symbols is None:
            read_etfs = getattr(repo, "get_etf_symbol_set", None)
            etf_symbols = read_etfs() if read_etfs else set()
        symbols.update(read_indices().difference(etf_symbols))
    return symbols
