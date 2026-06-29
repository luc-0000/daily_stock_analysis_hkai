# HK.AI throwaway — remove after 2026-08-01
"""News / sentiment search via DuckDuckGo.

Original project had src/search_service.py with multiple paid providers
(Tavily / SerpAPI / Bocha / Brave / SearXNG / MiniMax / Anspire). It was
tightly coupled to src.config + src.services.run_diagnostics + data_provider
cascading deps. Lifted fresh here with DDG only — covers 80% of the value
with 1% of the code. If the user later wants the original Tavily/Brave
integration, they can lift search_service.py separately.
"""
from typing import Optional


def _ddg(query: str, max_results: int = 5) -> str:
    try:
        from ddgs import DDGS
    except ImportError:
        return "搜索不可用: ddgs 未安装"

    try:
        results = list(DDGS().text(query, max_results=max_results))
    except Exception as e:
        # DDG errors don't leak secrets, but keep pattern consistent
        return f"搜索失败: {type(e).__name__}"

    if not results:
        return f"搜索 '{query}' 无结果"

    lines = [f"=== 搜索: {query} ==="]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.get('title', '?')}")
        body = r.get('body', '') or ''
        lines.append(f"   {body[:300]}")
        href = r.get('href') or r.get('link') or ''
        if href:
            lines.append(f"   {href}")
    return "\n".join(lines)


def search_news(stock_code: str, stock_name: Optional[str] = None) -> str:
    """搜索指定港股的最新新闻。输入 stock_code 如 '00700.HK'，stock_name 如 '腾讯'（可选）。
    返回新闻列表文本。"""
    parts = [stock_code]
    if stock_name:
        parts.append(stock_name)
    parts.append("港股")
    parts.append("最新消息")
    return _ddg(" ".join(parts), max_results=5)


def search_sentiment(stock_code: str, stock_name: Optional[str] = None) -> str:
    """搜索指定港股的舆情和社交媒体情绪。输入 stock_code 如 '00700.HK'，stock_name 如 '腾讯'（可选）。
    返回相关舆情文本。"""
    parts = [stock_code]
    if stock_name:
        parts.append(stock_name)
    parts.append("港股")
    parts.append("舆情 分析")
    return _ddg(" ".join(parts), max_results=5)
