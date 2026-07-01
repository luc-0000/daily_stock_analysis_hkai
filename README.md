# Daily Stock Analysis — HK.AI Competition Agent

> HK.AI throwaway — remove after 2026-08-01

Job-mode daily analysis + trade execution agent for the HK stock trading
simulation competition (港股模拟炒股大赛). Mirrors the architecture of
[ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis):
per-stock concurrent LLM analysis with strategy-based scoring, then
threshold-based trade execution.

## Deltas vs original

- **Server mode → Job mode**: removed FastAPI/uvicorn/WebUI/notification bots.
  Pod runs `python main.py` once and exits.
- **Data layer**: replaced 7-layer fetcher chain (Tushare/AKShare/Efinance/...)
  with the official `skills/hk_ai/` MCP toolkit.
- **News**: replaced multi-provider search with DuckDuckGo (`ddgs`).
- **Watchlist**: derived from `list_selectable_stocks` (held positions always
  included, LLM picks the rest from the competition universe).
- **Notifications**: removed (competition mode — no user-facing push).
- **Strategies**: kept the 15 YAML strategy configs as analysis frameworks.

## Files

- `main.py` — entry point, `asyncio.run(pipeline.run())`
- `pipeline.py` — orchestrator, ThreadPoolExecutor concurrent per-stock analysis
- `analyzer.py` — per-stock LLM call + watchlist picker
- `news.py` — DuckDuckGo news/sentiment search
- `strategies_loader.py` — loads YAMLs from `strategies/` into the LLM prompt
- `skills/hk_ai/` — official HK.AI MCP toolkit (do not modify)
- `strategies/` — 15 strategy YAML configs

## Pipeline

```
Phase 1: Pre-flight
  ├─ get_market_status, get_account_snapshot, get_positions, get_competition_rules
  └─ Extract holdings + available cash + per-order cap

Phase 2: Build watchlist (15 stocks)
  ├─ list_selectable_stocks → full universe
  ├─ All held positions → watchlist (always)
  └─ LLM picks remaining slots from universe by name + sector diversity

Phase 3: Concurrent per-stock analysis (ThreadPoolExecutor, max_workers=3)
  For each stock (3 in flight, rest queued):
    ├─ get_stock_kline(日K 60 bars) + get_quote_by_symbols + search_news(DDG)
    └─ Single LLM call with 15 strategies as framework → {score, signal, reason}

Phase 4: Decide (rule-based, no LLM)
  ├─ SELL: signal=SELL OR score<40 (full position)
  ├─ BUY: signal=BUY AND score>=70, top 3 by score, not already held
  ├─ Quantity: split available cash × 0.9 / num_buys, round to 10
  └─ Skip if no candidate meets threshold ("分数都很低就不买")

Phase 5: Execute (sells first, then buys)
  └─ buy_stock / sell_stock via MCP

Phase 6: Report
  └─ reports.json with all 15 analyses + plan + executions + summary
```

## Decision Thresholds (pipeline.py)

| Constant | Value | Effect |
|---|---|---|
| `WATCHLIST_SIZE` | 15 | Stocks analyzed per run |
| `MAX_WORKERS` | 3 | Concurrent LLM calls (low to respect API rate limits) |
| `BUY_THRESHOLD` | 70 | `score >= 70` + `signal=BUY` → buy candidate |
| `SELL_THRESHOLD` | 40 | `score < 40` OR `signal=SELL` → sell holding |
| `MAX_BUY_COUNT` | 3 | Max buys per run |
| `SINGLE_ORDER_CAP_HKD` | 500,000 | Per-order cap (overridden by `get_competition_rules`) |
| `CASH_BUFFER_RATIO` | 0.9 | Keep 10% cash buffer when sizing buys |

## Platform-Injected Env Vars

| Variable | Source |
|---|---|
| `HKAI_MCP_TOKEN` | https://www.fin-meta.net/competitions/hkai |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_MODEL` / `LLM_API_PARAMS` | LLM config page |
| `OSS_POD_AK_ID` / `OSS_POD_AK_SECRET` / `OSS_POD_BUCKET` / `OSS_POD_ENDPOINT` | auto (entrypoint.sh) |
| `AGENT_ID` / `RUN_ID` | auto |

## Watchlist Configuration

The agent supports **two watchlist modes** — pick one by setting (or not setting)
the `WATCHLIST` env var. No code changes needed.

### Mode A: LLM auto-pick each run (`WATCHLIST` unset)

Default behavior. Every run:

1. Calls `list_selectable_stocks` to fetch the competition universe
2. Always includes your current holdings (so they get re-evaluated for sell signals)
3. LLM picks the remaining slots (up to `WATCHLIST_SIZE=15` total) based on
   stock name + sector diversity

```bash
# .env — leave WATCHLIST unset
HKAI_MCP_TOKEN=...
OPENAI_API_KEY=...
# (no WATCHLIST line)
```

**Pros**: adapts to market shifts, no manual tuning.
**Cons**: targets may change day-to-day, harder to track per-stock score trends.
**Cost**: +1 LLM call (the picker) + 1 `list_selectable_stocks` MCP call per run.

### Mode B: User-defined watchlist (`WATCHLIST` set)

You hard-code the list. Agent analyzes exactly those stocks every run.

```bash
# .env — 15 HK codes, comma-separated
WATCHLIST=00700.HK,02318.HK,00388.HK,09988.HK,03690.HK,00762.HK,00883.HK,00005.HK,01038.HK,00386.HK,00688.HK,01810.HK,00001.HK,01766.HK,0941.HK
```

```bash
# Or inline before running
WATCHLIST=00700.HK,02318.HK python main.py
```

**Pros**: stable targets, easy to track score trends across days, no extra LLM call.
**Cons**: doesn't adapt if you ignore it for weeks.
**Note**: in this mode, held positions are NOT auto-added — list everything you
want analyzed (including current holdings if you want sell signals on them).

### Comparison

| | Mode A (auto-pick) | Mode B (user-defined) |
|---|---|---|
| Watchlist stability | changes each run | fixed |
| Holdings included | automatically | only if you list them |
| LLM calls per run | N+1 | N |
| `list_selectable_stocks` call | required | optional (name lookup only) |
| Best for | "find today's strongest" | "track my focus list" |

### Invalid codes

Codes not in the platform's `list_selectable_stocks` response are still sent
to MCP — `get_stock_kline` / `get_quote_by_symbols` will fail for them,
scoring fallback (50/HOLD). Use codes the competition recognizes.

### Recommendation

- **First run**: use Mode A — see what the LLM picks, learn the universe.
- **Steady state**: switch to Mode B with the codes you want to track daily.

## Local Dev

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env: fill HKAI_MCP_TOKEN, OPENAI_API_KEY, optional WATCHLIST
python main.py
```

`.env` is auto-loaded by `main.py` (via python-dotenv). On the platform the
container has no `.env` file — env vars are injected directly at Pod creation
by `ali_acs_utils.py`.

## Execution Model

Job mode. Pod starts → runs `python main.py` → exits when done. 30-min
hard kill (`active_deadline_seconds=1800`). No HTTP server.

Estimated runtime: 15 stocks / 3 concurrent × ~30s LLM per stock ≈ 3 min
analysis + ~30s pre-flight/execute = ~4 min total (well within 30 min cap).

## 出处

本项目 fork 自 [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)，原项目采用 MIT 协议。
