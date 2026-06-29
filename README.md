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

**Where to define the watchlist**: `WATCHLIST` env var (comma-separated HK stock codes).

```bash
# Local dev (.env file)
WATCHLIST=00700.HK,02318.HK,00388.HK,09988.HK,03690.HK

# Or as a shell env var before running
WATCHLIST=00700.HK,02318.HK python main.py
```

**Behavior**:
- `WATCHLIST` **set** → agent uses exactly these codes (held positions are NOT
  added automatically — list exactly what you want analyzed)
- `WATCHLIST` **unset** → agent calls `list_selectable_stocks`, includes all
  current holdings, then LLM picks the remaining slots up to 15 total

Codes not in the platform's `list_selectable_stocks` response are still sent
to MCP for analysis — `get_stock_kline` / `get_quote_by_symbols` will fail for
them, scoring fallback (50/HOLD). Use codes that the competition recognizes.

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
