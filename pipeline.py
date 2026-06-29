# HK.AI throwaway — remove after 2026-08-01
"""Daily stock analysis pipeline (per-stock concurrent pattern).

Mirrors the original daily_stock_analysis architecture:
  - Watchlist of N stocks (held positions + LLM-picked from competition universe)
  - ThreadPoolExecutor(max_workers=3) concurrent per-stock LLM analysis
  - Each stock scored 0-100 with signal BUY/SELL/HOLD
  - Threshold-based decision: top scores buy, low scores sell
  - Execute sells → buys → write reports.json

No notifications (competition mode). No user-facing output beyond reports.json.
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from analyzer import build_watchlist, analyze_stock
from strategies_loader import load_strategy_brief
from skills.hk_ai import (
    list_selectable_stocks,
    get_stock_kline,
    get_quote_by_symbols,
    get_account_snapshot,
    get_positions,
    get_market_status,
    get_competition_rules,
    buy_stock,
    sell_stock,
)
from news import search_news


BEIJING_TZ = timezone(timedelta(hours=8))

WATCHLIST_SIZE = 15
MAX_WORKERS = 3
BUY_THRESHOLD = 70        # score >= 70 + signal=BUY → buy candidate
SELL_THRESHOLD = 40       # score < 40 OR signal=SELL → sell holding
MAX_BUY_COUNT = 3
SINGLE_ORDER_CAP_HKD = 500_000  # competition rule default; rules endpoint wins
CASH_BUFFER_RATIO = 0.9   # keep 10% cash buffer when sizing buys
MIN_LOT_SIZE = 10         # HK lot size, must be multiple of 10


def _print_env_status() -> None:
    print("=== Pod Env Status ===")
    print(f"  HKAI_MCP_TOKEN:    {'✓ set' if os.getenv('HKAI_MCP_TOKEN') else '✗ MISSING'}")
    print(f"  OPENAI_BASE_URL:   {os.getenv('OPENAI_BASE_URL') or '✗ MISSING'}")
    print(f"  OPENAI_API_KEY:    {'✓ set' if os.getenv('OPENAI_API_KEY') else '✗ MISSING'}")
    print(f"  LLM_MODEL:         {os.getenv('LLM_MODEL', '(default: gpt-4o-mini)')}")
    print(f"  LLM_API_PARAMS:    {os.getenv('LLM_API_PARAMS') or '(empty)'}")
    watchlist_env = os.getenv("WATCHLIST")
    print(f"  WATCHLIST:         {watchlist_env if watchlist_env else '(empty → LLM auto-pick)'}")
    print()


def _parse_user_watchlist() -> list:
    """Parse comma-separated stock codes from WATCHLIST env var. Empty if unset."""
    raw = (os.getenv("WATCHLIST") or "").strip()
    if not raw:
        return []
    return [c.strip().upper() for c in raw.split(",") if c.strip()]


def _filter_selectable_by_codes(selectable: list, codes: list) -> list:
    """Match user-provided codes against selectable universe (preserves names).

    Codes not present in selectable are added as bare {"stock_code", "stock_name": ""}
    so the user can force-pick stocks the platform didn't list.
    """
    if not codes:
        return []
    code_set = {c.upper() for c in codes}
    matched = [
        s for s in selectable
        if str(s.get("stock_code", "")).upper() in code_set
    ]
    matched_codes = {str(s.get("stock_code", "")).upper() for s in matched}
    for c in codes:
        if c.upper() not in matched_codes:
            matched.append({"stock_code": c, "stock_name": ""})
    return matched


def _llm_config() -> tuple:
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")
    try:
        api_params = json.loads(os.getenv("LLM_API_PARAMS") or "{}")
    except json.JSONDecodeError:
        print("[pipeline] LLM_API_PARAMS parse failed, using empty dict")
        api_params = {}
    return model, api_params


def _extract_holdings(positions_resp: dict) -> list:
    """Extract holdings list from get_positions MCP response.

    Returns [{"stock_code", "quantity", ...}] regardless of MCP wrapper shape.
    """
    if not positions_resp.get("success"):
        return []
    data = positions_resp.get("data") or {}
    # data shape: {"data": {...}} or {"positions": [...]} or just [...]
    inner = data.get("data", data) if isinstance(data, dict) else data
    if isinstance(inner, dict):
        positions = inner.get("positions") or inner.get("holdings") or []
    elif isinstance(inner, list):
        positions = inner
    else:
        positions = []
    return [p for p in positions if isinstance(p, dict)]


def _extract_available_cash(account_resp: dict) -> float:
    if not account_resp.get("success"):
        return 0.0
    data = account_resp.get("data") or {}
    inner = data.get("data", data) if isinstance(data, dict) else data
    if isinstance(inner, dict):
        for key in ("available", "available_cash", "cash", "balance"):
            v = inner.get(key)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    return 0.0


def _extract_last_price(quote_resp: dict, stock_code: str) -> Optional[float]:
    if not quote_resp.get("success"):
        return None
    data = quote_resp.get("data") or {}
    inner = data.get("data", data) if isinstance(data, dict) else data
    quotes = inner if isinstance(inner, list) else []
    for q in quotes:
        if not isinstance(q, dict):
            continue
        q_inner = q.get("quote", q)
        for key in ("price", "last_price", "current_price"):
            v = q_inner.get(key)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    return None


def _format_kline(kline_resp: dict, max_lines: int = 20) -> str:
    if not kline_resp.get("success"):
        return f"kline 获取失败: {kline_resp.get('error', 'unknown')}"
    data = kline_resp.get("data") or {}
    inner = data.get("data", data) if isinstance(data, dict) else data
    bars = inner.get("kline") or inner.get("bars") or []
    if not bars:
        return "kline 数据为空"
    lines = []
    for b in bars[-max_lines:]:
        if not isinstance(b, dict):
            continue
        d = b.get("date") or b.get("time") or "?"
        lines.append(
            f"{d} O:{b.get('open','?')} H:{b.get('high','?')} "
            f"L:{b.get('low','?')} C:{b.get('close','?')} V:{b.get('volume','?')}"
        )
    return "\n".join(lines)


def _format_quote(quote_resp: dict) -> str:
    if not quote_resp.get("success"):
        return f"quote 获取失败: {quote_resp.get('error', 'unknown')}"
    return json.dumps(quote_resp.get("data"), ensure_ascii=False)[:600]


def _analyze_one_stock(
    stock: dict,
    strategies_brief: str,
    model: str,
    api_params: dict,
) -> dict:
    """Worker: fetch kline + quote + news for one stock, then LLM-analyze."""
    code = stock.get("stock_code", "")
    name = stock.get("stock_name") or stock.get("name") or ""
    if not code:
        return {"stock_code": "", "stock_name": name, "score": 0, "signal": "HOLD",
                "reason": "无股票代码"}

    try:
        kline_resp = get_stock_kline(code, "1d", 60)
        quote_resp = get_quote_by_symbols([code])
        news_text = search_news(code, name)
    except Exception as e:
        return {"stock_code": code, "stock_name": name, "score": 50,
                "signal": "HOLD", "reason": f"数据拉取失败: {type(e).__name__}"}

    analysis = analyze_stock(
        stock_code=code,
        stock_name=name,
        kline_text=_format_kline(kline_resp),
        quote_text=_format_quote(quote_resp),
        news_text=news_text[:1500],
        strategies_brief=strategies_brief,
        model=model,
        api_params=api_params,
    )
    return {"stock_code": code, "stock_name": name, **analysis}


def _decide(
    analyses: list,
    holdings: list,
    available_cash: float,
    rules_cap: float,
) -> dict:
    """Rule-based decision: sells first, then buys."""
    held_map = {
        str(h.get("stock_code", "")).upper(): h for h in holdings
    }

    # ── Sells: held stocks where signal=SELL or score < SELL_THRESHOLD ──
    sells = []
    for a in analyses:
        code_key = str(a.get("stock_code", "")).upper()
        if code_key not in held_map:
            continue
        if a.get("signal") == "SELL" or a.get("score", 50) < SELL_THRESHOLD:
            holding = held_map[code_key]
            qty = _extract_holding_quantity(holding)
            if qty > 0:
                sells.append({
                    "stock_code": a["stock_code"],
                    "quantity": qty,
                    "reason": a.get("reason", ""),
                    "score": a.get("score"),
                })

    # ── Buys: signal=BUY AND score>=BUY_THRESHOLD, not already held, top N ──
    buy_candidates = [
        a for a in analyses
        if a.get("signal") == "BUY"
        and a.get("score", 0) >= BUY_THRESHOLD
        and str(a.get("stock_code", "")).upper() not in held_map
    ]
    buy_candidates.sort(key=lambda a: a.get("score", 0), reverse=True)
    top_buys = buy_candidates[:MAX_BUY_COUNT]

    if not top_buys:
        return {"buy": [], "sell": sells, "skip_reason": "无候选达到买入阈值"}

    # ── Quantity sizing: split available cash across top buys ──
    cap = min(rules_cap or SINGLE_ORDER_CAP_HKD, SINGLE_ORDER_CAP_HKD)
    per_stock_budget = (available_cash * CASH_BUFFER_RATIO) / len(top_buys)
    per_stock_budget = min(per_stock_budget, cap)

    buys = []
    for a in top_buys:
        price = _extract_last_price(get_quote_by_symbols([a["stock_code"]]), a["stock_code"])
        if not price or price <= 0:
            # Re-fetch quote (price wasn't cached for fresh candidates)
            qr = get_quote_by_symbols([a["stock_code"]])
            price = _extract_last_price(qr, a["stock_code"])
        if not price or price <= 0:
            print(f"[decide] {a['stock_code']}: 无法获取价格，跳过")
            continue
        raw_qty = int(per_stock_budget // price)
        qty = max(MIN_LOT_SIZE, (raw_qty // MIN_LOT_SIZE) * MIN_LOT_SIZE)
        if qty * price > cap:
            qty = int((cap // price // MIN_LOT_SIZE)) * MIN_LOT_SIZE
        if qty < MIN_LOT_SIZE:
            print(f"[decide] {a['stock_code']}: 预算不足 (price={price}, budget={per_stock_budget})")
            continue
        buys.append({
            "stock_code": a["stock_code"],
            "stock_name": a.get("stock_name", ""),
            "quantity": qty,
            "price": price,
            "reason": a.get("reason", ""),
            "score": a.get("score"),
        })

    return {"buy": buys, "sell": sells, "skip_reason": None if buys else "预算不足"}


def _extract_holding_quantity(holding: dict) -> int:
    for key in ("quantity", "qty", "volume", "shares"):
        v = holding.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return int(v)
    return 0


def _execute_sells(sells: list) -> list:
    executions = []
    for s in sells:
        print(f"\n▶ SELL {s['stock_code']} x{s['quantity']}: {s.get('reason', '')}")
        result = sell_stock(s["stock_code"], s["quantity"])
        ok = result.get("success", False)
        executions.append({
            "action": "sell", **s,
            "success": ok,
            "error": result.get("error") if not ok else None,
        })
        print(f"  {'✓' if ok else '✗'} {result.get('error', 'done') if not ok else 'done'}")
    return executions


def _execute_buys(buys: list) -> list:
    executions = []
    for b in buys:
        print(f"\n▶ BUY  {b['stock_code']} x{b['quantity']} @ ~{b.get('price')}: {b.get('reason', '')}")
        result = buy_stock(b["stock_code"], b["quantity"])
        ok = result.get("success", False)
        executions.append({
            "action": "buy", **b,
            "success": ok,
            "error": result.get("error") if not ok else None,
        })
        print(f"  {'✓' if ok else '✗'} {result.get('error', 'done') if not ok else 'done'}")
    return executions


def _write_report(analyses: list, plan: dict, executions: list, holdings: list) -> None:
    report = {
        "generated_at": datetime.now(BEIJING_TZ).isoformat(),
        "watchlist_size": len(analyses),
        "analyses": sorted(analyses, key=lambda a: a.get("score", 0), reverse=True),
        "plan": plan,
        "executions": executions,
        "summary": {
            "analyzed": len(analyses),
            "buy_count": len(plan.get("buy", [])),
            "sell_count": len(plan.get("sell", [])),
            "buys_executed": sum(1 for e in executions if e["action"] == "buy" and e["success"]),
            "sells_executed": sum(1 for e in executions if e["action"] == "sell" and e["success"]),
            "buys_failed": sum(1 for e in executions if e["action"] == "buy" and not e["success"]),
            "sells_failed": sum(1 for e in executions if e["action"] == "sell" and not e["success"]),
            "skip_reason": plan.get("skip_reason"),
        },
    }
    # Write to log/ so entrypoint.sh bundles it into log.zip → OSS upload.
    # Pod cwd is /app, entrypoint.sh creates log/ before main.py runs.
    # Local dev: log/ may not exist, create it.
    log_dir = Path("log")
    log_dir.mkdir(exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    (log_dir / "reports.json").write_text(payload, encoding="utf-8")
    # Also mirror to cwd root for easy local inspection
    Path("reports.json").write_text(payload, encoding="utf-8")
    print(f"\n=== Report → {log_dir / 'reports.json'} (+ mirror at ./reports.json) ===")


def _extract_rules_cap(rules_resp: dict) -> float:
    """Try to read per-order cap from competition rules. Default to SINGLE_ORDER_CAP_HKD."""
    if not rules_resp.get("success"):
        return SINGLE_ORDER_CAP_HKD
    text = json.dumps(rules_resp.get("data"), ensure_ascii=False)
    import re
    m = re.search(r"(\d{4,})\s*元", text)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return SINGLE_ORDER_CAP_HKD


async def run() -> int:
    _print_env_status()
    model, api_params = _llm_config()

    # ── Phase 1: Pre-flight ──
    print("=" * 60)
    print("Phase 1: Pre-flight")
    print("=" * 60)
    market_resp = get_market_status()
    account_resp = get_account_snapshot()
    positions_resp = get_positions()
    rules_resp = get_competition_rules()

    holdings = _extract_holdings(positions_resp)
    available_cash = _extract_available_cash(account_resp)
    rules_cap = _extract_rules_cap(rules_resp)
    held_codes = [h.get("stock_code") for h in holdings if h.get("stock_code")]

    print(f"  Market: {market_resp.get('data')}")
    print(f"  Available cash: HK${available_cash:,.0f}")
    print(f"  Holdings ({len(holdings)}): {held_codes}")
    print(f"  Rules cap: HK${rules_cap:,.0f}")

    # ── Phase 2: Build watchlist ──
    print("\n" + "=" * 60)
    print(f"Phase 2: Build watchlist (target {WATCHLIST_SIZE})")
    print("=" * 60)

    # Watchlist source priority:
    #   1. WATCHLIST env var (user override, comma-separated codes)
    #   2. Default: held positions + LLM-pick from universe (requires MCP)
    user_codes = _parse_user_watchlist()

    # If user provided watchlist, list_selectable_stocks is optional (used only
    # to enrich codes with stock_name). Failure here is non-fatal.
    selectable = []
    if user_codes:
        selectable_resp = list_selectable_stocks()
        if selectable_resp.get("success"):
            selectable_data = selectable_resp.get("data") or {}
            inner = (
                selectable_data.get("data", selectable_data)
                if isinstance(selectable_data, dict)
                else selectable_data
            )
            if isinstance(inner, list):
                selectable = inner
            print(f"  Selectable universe: {len(selectable)} stocks (used for name lookup)")
        else:
            print(f"  ⚠ list_selectable_stocks failed ({selectable_resp.get('error')}), "
                  f"proceeding with bare codes from WATCHLIST")
        watchlist = _filter_selectable_by_codes(selectable, user_codes)
        print(f"  ✓ Using user-defined WATCHLIST ({len(watchlist)} stocks)")
    else:
        # LLM auto-pick mode: list_selectable_stocks is mandatory
        selectable_resp = list_selectable_stocks()
        if not selectable_resp.get("success"):
            print(f"  ✗ list_selectable_stocks failed: {selectable_resp.get('error')}")
            print(f"  💡 Set WATCHLIST env var to bypass auto-pick and use a fixed list")
            _write_report([], {"buy": [], "sell": [], "skip_reason": "无法获取可选股列表"},
                          [], holdings)
            return 1
        selectable_data = selectable_resp.get("data") or {}
        inner = (
            selectable_data.get("data", selectable_data)
            if isinstance(selectable_data, dict)
            else selectable_data
        )
        selectable = inner if isinstance(inner, list) else []
        print(f"  Selectable universe: {len(selectable)} stocks")
        watchlist = build_watchlist(
            selectable, held_codes, WATCHLIST_SIZE,
            model=model, api_params=api_params,
        )
        print(f"  ✓ LLM auto-picked watchlist ({len(watchlist)} stocks)")
    print(f"  Watchlist ({len(watchlist)}):")
    for s in watchlist:
        marker = " [held]" if str(s.get("stock_code", "")).upper() in {c.upper() for c in held_codes} else ""
        print(f"    - {s.get('stock_code', '?')} {s.get('stock_name', '')}{marker}")

    if not watchlist:
        print("\n[pipeline] Watchlist empty, nothing to analyze.")
        _write_report([], {"buy": [], "sell": [], "skip_reason": "watchlist 为空"},
                      [], holdings)
        return 0

    # ── Phase 3: Concurrent per-stock analysis ──
    print("\n" + "=" * 60)
    print(f"Phase 3: Analyze {len(watchlist)} stocks (max_workers={MAX_WORKERS})")
    print("=" * 60)
    strategies_brief = load_strategy_brief()
    print(f"  Strategies brief: {len(strategies_brief)} chars")

    analyses = []
    start_ts = time.time()
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_stock = {
            executor.submit(
                _analyze_one_stock, stock, strategies_brief, model, api_params,
            ): stock
            for stock in watchlist
        }
        for idx, future in enumerate(as_completed(future_to_stock), 1):
            stock = future_to_stock[future]
            code = stock.get("stock_code", "?")
            try:
                result = future.result()
                analyses.append(result)
                print(f"  [{idx}/{len(watchlist)}] {code}: "
                      f"score={result.get('score')} signal={result.get('signal')}")
            except Exception as e:
                print(f"  [{idx}/{len(watchlist)}] {code}: FAILED ({type(e).__name__})")
                analyses.append({
                    "stock_code": code,
                    "stock_name": stock.get("stock_name", ""),
                    "score": 50, "signal": "HOLD",
                    "reason": f"分析异常: {type(e).__name__}",
                })
    elapsed = time.time() - start_ts
    print(f"\n  Analysis took {elapsed:.1f}s ({len(analyses)} stocks)")

    # ── Phase 4: Decide ──
    print("\n" + "=" * 60)
    print("Phase 4: Decide")
    print("=" * 60)
    plan = _decide(analyses, holdings, available_cash, rules_cap)
    print(f"  Sells ({len(plan['sell'])}):")
    for s in plan["sell"]:
        print(f"    - {s['stock_code']} x{s['quantity']}: {s.get('reason', '')}")
    print(f"  Buys ({len(plan['buy'])}):")
    for b in plan["buy"]:
        print(f"    - {b['stock_code']} x{b['quantity']} @ ~{b.get('price')} "
              f"(score={b.get('score')}): {b.get('reason', '')}")
    if plan.get("skip_reason"):
        print(f"  ⚠ Skip: {plan['skip_reason']}")

    # ── Phase 5: Execute ──
    print("\n" + "=" * 60)
    print("Phase 5: Execute (sells first, then buys)")
    print("=" * 60)
    executions = []
    executions.extend(_execute_sells(plan["sell"]))
    executions.extend(_execute_buys(plan["buy"]))

    # ── Phase 6: Report ──
    print("\n" + "=" * 60)
    print("Phase 6: Report")
    print("=" * 60)
    _write_report(analyses, plan, executions, holdings)

    return 0

