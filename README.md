# daily_stock_analysis_hkai

HK.AI competition trading agent. For each stock in a 15-name watchlist,
calls the LLM with 15 strategy YAMLs as a scoring framework, then executes
buys/sells by threshold rules.

Job mode — pod runs `python main.py` once and exits. No FastAPI server, no
WebUI, no notification bots; that's the main divergence from upstream.

## Run

```bash
pip install -r requirements.txt
cp .env.example .env   # fill HKAI_MCP_TOKEN, OPENAI_*, optional WATCHLIST
python main.py
```

## Files

| File | Purpose |
|---|---|
| `main.py` | Entry point — `asyncio.run(pipeline.run())` |
| `pipeline.py` | Orchestrator, concurrent per-stock analysis |
| `analyzer.py` | Per-stock LLM call + watchlist picker |
| `news.py` | DuckDuckGo news / sentiment search |
| `strategies_loader.py` | Loads `strategies/*.yaml` into the LLM prompt |
| `skills/hk_ai/` | Official HK.AI MCP toolkit (do not modify) |
| `strategies/` | 15 strategy YAML configs |

## Watchlist

- **Auto (default)** — `WATCHLIST` unset: LLM picks 15 from `list_selectable_stocks`; current holdings always included.
- **Fixed** — `WATCHLIST=00700.HK,02318.HK,...`: analyze exactly those each run (list holdings explicitly).

## Env vars

- `HKAI_MCP_TOKEN` — MCP auth
- `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_MODEL` / `LLM_API_PARAMS` — LLM
- `OSS_POD_*` / `AGENT_ID` / `RUN_ID` — auto-injected on the platform

Throwaway — remove after 2026-08-01.

## Attribution

Forked from [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis), licensed under MIT.
