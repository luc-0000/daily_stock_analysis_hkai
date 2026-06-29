# HK.AI throwaway — remove after 2026-08-01
"""Per-stock LLM analyzer + watchlist builder.

Two LLM call shapes:
  - build_watchlist(selectable, held_codes, size): one quick call to pick `size`
    candidates from the full universe (held stocks pass through automatically).
  - analyze_stock(code, name, kline, quote, news, strategies): one call per stock,
    applies the 15 strategy frameworks and returns {score, signal, reason, ...}.

Output JSON shape (per stock):
  {"score": 0-100, "signal": "BUY"|"SELL"|"HOLD",
   "reason": "...", "stop_loss": float, "target_price": float}
"""
import json
import re
from typing import Optional

from openai import OpenAI


_WATCHLIST_SYSTEM = """你是港股模拟炒股大赛的选股助手。从给定股票池中挑出最有交易机会的标的。

挑选标准（按重要性）：
1. 流动性好、有题材或事件驱动的标的
2. 行业分散（不要全押一个板块）
3. 优先大型蓝筹和近期有新闻热度的

输出纯 JSON（不要 markdown），格式：
{"picks": ["00700.HK", "02318.HK", ...]}
只输出代码列表，不超过指定数量。"""


_ANALYSIS_SYSTEM_TEMPLATE = """你是港股技术分析师。对给定股票按以下策略框架综合分析。

策略框架（自然语言，按市场情况选用合适的）：
{strategies}

输出纯 JSON（不要 markdown 代码块），格式：
{{"score": 0到100的整数, "signal": "BUY"|"SELL"|"HOLD", "reason": "一句话核心逻辑", "stop_loss": float或null, "target_price": float或null}}

评分标准：
- 70-100：强烈看好，多策略共振（如均线金叉+放量突破+龙头），signal=BUY
- 50-69：观望，信号不明确或位置不理想，signal=HOLD
- 0-49：看跌或风险高（跌破支撑、量价背离、消息面利空），signal=SELL

reason 要简洁，引用具体策略名称（如"均线金叉+龙头地位"）。"""


def _get_client():
    return OpenAI()


def _parse_json(text: str) -> dict:
    """Extract first JSON object from text. Returns {} if none."""
    if not text:
        return {}
    for m in re.finditer(r'\{[^{}]*\}', text, re.DOTALL):
        try:
            return json.loads(m.group())
        except json.JSONDecodeError:
            continue
    return {}


def _parse_watchlist(text: str) -> list:
    obj = _parse_json(text)
    picks = obj.get("picks") if isinstance(obj, dict) else None
    if not isinstance(picks, list):
        return []
    return [str(p).strip() for p in picks if str(p).strip()]


def build_watchlist(
    selectable: list,
    held_codes: list,
    size: int,
    *,
    model: str,
    api_params: dict,
) -> list:
    """Pick `size` stocks from `selectable`, always including `held_codes`.

    Returns list of {"stock_code", "stock_name"} dicts.
    """
    held_set = {c.upper() for c in (held_codes or [])}
    held_in_selectable = [
        s for s in selectable
        if str(s.get("stock_code", "")).upper() in held_set
    ]
    remaining_slots = max(0, size - len(held_in_selectable))

    if remaining_slots <= 0:
        return held_in_selectable[:size]

    # If selectable is small enough, just take all
    if len(selectable) <= size:
        return selectable[:size]

    # Otherwise let LLM pick the remaining slots from non-held
    candidates = [
        s for s in selectable
        if str(s.get("stock_code", "")).upper() not in held_set
    ]
    try:
        text = _summarize_for_picking(candidates)
        client = _get_client()
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": _WATCHLIST_SYSTEM},
                {"role": "user", "content": f"从下面股票池挑 {remaining_slots} 只：\n\n{text}"},
            ],
            **api_params,
        )
        picks = _parse_watchlist(resp.choices[0].message.content or "")
        picked_set = {p.upper() for p in picks}
        picked = [
            s for s in candidates
            if str(s.get("stock_code", "")).upper() in picked_set
        ][:remaining_slots]
        # Fill shortfall with first-come from candidates
        if len(picked) < remaining_slots:
            picked_codes = {str(s.get("stock_code", "")).upper() for s in picked}
            for s in candidates:
                if len(picked) >= remaining_slots:
                    break
                if str(s.get("stock_code", "")).upper() not in picked_codes:
                    picked.append(s)
        return held_in_selectable + picked
    except Exception as e:
        # Don't print {e} — OpenAI SDK 401 leaks partial key
        print(f"[watchlist] LLM pick failed ({type(e).__name__}), using first-N fallback")
        return held_in_selectable + candidates[:remaining_slots]


def _summarize_for_picking(candidates: list) -> str:
    """Compress selectable list for the watchlist-picker prompt."""
    lines = []
    for s in candidates[:200]:  # cap to keep prompt sane
        code = s.get("stock_code", "?")
        name = s.get("stock_name") or s.get("name") or ""
        lines.append(f"- {code} {name}".rstrip())
    return "\n".join(lines)


def analyze_stock(
    *,
    stock_code: str,
    stock_name: str,
    kline_text: str,
    quote_text: str,
    news_text: str,
    strategies_brief: str,
    model: str,
    api_params: dict,
) -> dict:
    """Single LLM call to analyze one stock. Returns {score, signal, reason, ...}."""
    system_prompt = _ANALYSIS_SYSTEM_TEMPLATE.format(strategies=strategies_brief)
    user_content = (
        f"股票：{stock_code} {stock_name}\n\n"
        f"=== 日K线（最近数据）===\n{kline_text}\n\n"
        f"=== 实时行情 ===\n{quote_text}\n\n"
        f"=== 近期新闻 ===\n{news_text}\n\n"
        f"按策略框架分析，输出 JSON。"
    )

    try:
        client = _get_client()
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            **api_params,
        )
        content = resp.choices[0].message.content or ""
        # Reasoning models may put output in reasoning_content when max_tokens tight
        if not content.strip():
            reasoning = getattr(resp.choices[0].message, "reasoning_content", None)
            if reasoning:
                content = reasoning
    except Exception as e:
        return {
            "score": 50,
            "signal": "HOLD",
            "reason": f"分析失败: {type(e).__name__}",
        }

    parsed = _parse_json(content)
    if not parsed:
        return {
            "score": 50,
            "signal": "HOLD",
            "reason": "LLM 输出解析失败",
        }

    return {
        "score": _safe_int(parsed.get("score"), 50),
        "signal": _normalize_signal(parsed.get("signal")),
        "reason": str(parsed.get("reason", ""))[:300],
        "stop_loss": _safe_float(parsed.get("stop_loss")),
        "target_price": _safe_float(parsed.get("target_price")),
    }


def _safe_int(value, default: int) -> int:
    try:
        v = int(value)
        return max(0, min(100, v))
    except (TypeError, ValueError):
        return default


def _safe_float(value) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_signal(value) -> str:
    s = str(value or "").upper().strip()
    if s in ("BUY", "SELL", "HOLD"):
        return s
    return "HOLD"
