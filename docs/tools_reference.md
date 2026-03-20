# Linda Tools Reference

Linda has **36 tools** registered in the LangGraph ReAct agent. Some are stateless (defined at module level, available in all contexts including scans), others are user-scoped closures (user_id pre-bound inside `build_agent()`).

---

## Market Data Tools (Stateless)

| Tool | Source | What It Returns |
|------|--------|-----------------|
| `get_crypto_price(symbol)` | CoinGecko | Live price, 24h/7d/30d change, market cap, volume |
| `get_multiple_crypto_prices(symbols)` | CoinGecko | Bulk price fetch for comma-separated symbols |
| `get_crypto_history(symbol, days=30)` | CoinGecko | RSI(14), MACD, volume_ratio, change_pct_7d/30d, MA20 signal. Single-coin analysis. |
| `get_multiple_crypto_history(symbols, days=30)` | CoinGecko | **Batch version** — fetches RSI, MACD, volume, trend for ALL coins in one call. Use this during scans instead of looping `get_crypto_history`. |
| `get_asset_volatility(symbol)` | Binance OHLCV | ATR(14) in USD and %, recommended stop-loss % (1.5× ATR). Use before every `execute_buy`. |
| `get_trending_crypto()` | CoinGecko | Top trending coins right now (symbol, name, market cap rank) |
| `get_stock_price_info(symbol)` | Yahoo Finance | Live price, sector, market cap, P/E, 52-week range |
| `get_multiple_stock_prices(symbols)` | Yahoo Finance | Bulk stock data |
| `get_stock_trend(symbol)` | Yahoo Finance | 7d, 30d, 90d price change % |

### `get_crypto_history` / `get_multiple_crypto_history` — Output Fields

```json
{
  "symbol": "BTC",
  "current_price": 73269.52,
  "change_pct_7d": 7.03,
  "change_pct_30d": 6.63,
  "rsi_14": 61.7,
  "rsi_signal": "neutral",
  "volume_ratio": 0.75,
  "volume_signal": "normal",
  "ma20_signal": "price +5.9% vs MA20 — near fair value",
  "macd": {
    "macd_line": 312.4,
    "signal_line": 290.1,
    "histogram": 22.3,
    "macd_signal": "bullish — momentum positive"
  }
}
```

**volume_ratio interpretation:**
- `> 1.5` = elevated volume — breakout confirmed
- `0.7–1.5` = normal
- `< 0.7` = drying up — weak move, treat with caution

**MACD histogram interpretation:**
- `> 0` = bullish momentum — required for every buy entry
- `< 0` = bearish momentum — skip even if RSI is oversold
- Crosses from negative → positive = strongest buy signal
- Crosses from positive → negative = strongest sell signal

### `get_asset_volatility` — Output Fields

```json
{
  "symbol": "SOL",
  "current_price": 142.30,
  "atr_14_usd": 8.52,
  "atr_pct": 5.99,
  "volatility": "HIGH — typical altcoin volatility. ATR stop is important here.",
  "recommended_stop_pct": 8.98,
  "recommended_stop_price": 129.54,
  "note": "Pass stop_loss_pct=8.98 to execute_buy. Adapts to SOL's actual daily volatility (5.99% ATR)."
}
```

Why ATR stops are better than fixed 5%:
- BTC (low volatility, ATR ~2%) → stop at ~3% — tight because BTC doesn't swing much
- SOL (high volatility, ATR ~6%) → stop at ~9% — wide enough to survive normal daily noise
- A fixed 5% stop on SOL gets hit constantly by normal price swings and exits positions early

---

## Rug Risk & Discovery Tools (Stateless — available in scans)

| Tool | Source | What It Returns |
|------|--------|-----------------|
| `check_rug_risk(symbol)` | Binance Web3 API | Top-10 holder concentration for non-major coins. Returns `HIGH` (>60%, hard skip), `ELEVATED` (40–60%, halve position), or `SAFE` (<40%). Major coins (BTC/ETH/SOL/XRP/BNB etc.) return instantly as `MAJOR_COIN`. |
| `get_binance_trending()` | Binance Web3 API (BSC) | Top trending tokens on Binance Smart Chain (24h): symbol, price change, volume. Used in morning briefing discovery. Conversational context only. |

---

## Debate Tools (Stateless — available in all contexts)

| Tool | Source | What It Returns |
|------|--------|-----------------|
| `debate_trade(symbol)` | `services/debate.py` | Runs Bull analyst + Bear analyst in parallel (both Gemini 2.5 Flash, 160 words each). Facilitator (Gemini Flash Lite, temp=0) picks the stronger argument. Returns a structured verdict: winner, key argument, key counterargument. Called before any execute_buy as the final gate. |

---

## News & Compliance Tools (Stateless)

| Tool | Source | What It Returns |
|------|--------|-----------------|
| `search_financial_news(query)` | Bing News RSS → Google News RSS | Headlines + article snippets for query |
| `get_market_news_overview()` | Same | General "financial markets today" overview |
| `check_halal_compliance(symbol, asset_type)` | Rule-based + yfinance | Halal/Haram/Questionable + reason + alternatives |
| `check_portfolio_halal(holdings_json)` | Same | Full compliance report for a holdings array |

---

## Portfolio Tools (User-Scoped)

These are closures — `user_id` is pre-bound. They interact with live APIs and the DB.

| Tool | Source | What It Does |
|------|--------|-------------|
| `get_binance_portfolio()` | Binance API | Live crypto holdings, quantities, USD values. Also saves snapshot + updates pinned_facts. |
| `get_binance_trade_history(symbol)` | Binance API | Last 10 trades for a specific coin (entry/exit prices, timestamps) |
| `get_t212_portfolio()` | Trading 212 API | Stock/ETF positions, P&L, entry prices. **Disabled when `DISABLE_T212=True`** |
| `get_total_net_worth()` | Binance + T212 | Combined total wealth. When T212 disabled, shows Binance only. |
| `clear_linda_memory()` | SQLite | Wipes all conversations, snapshots, recommendations, and pinned facts |
| `get_user_past_recommendations()` | SQLite | Linda's past BUY/SELL/HOLD calls |
| `get_user_portfolio_history()` | SQLite | Last 5 portfolio snapshots for trend comparison |

---

## Trade Execution Tools (User-Scoped)

| Tool | What It Does |
|------|-------------|
| `execute_buy(symbol, quantity_usdt, stop_loss_pct, linda_reasoning)` | Buys on Binance (or sim). Runs Halal + risk checks first. Places stop-loss automatically. Creates tracked trade. `stop_loss_pct` should come from `get_asset_volatility`. |
| `execute_sell(symbol, quantity, pct, stop_loss_order_id, linda_reasoning)` | Sells on Binance (or sim). Cancels stop-loss order. Completes tracked trade. |
| `get_open_orders(symbol)` | Lists active limit/stop-loss orders on Binance |
| `get_risk_status()` | Returns current risk limits state (daily loss, open positions, consecutive losses) |
| `check_rotation_opportunities()` | Compares held coins vs watchlist using RSI + MACD to find swap candidates. Returns e.g. "SELL ETH (RSI=74, MACD bearish) → BUY ADA (RSI=29, MACD bullish)". Called every scan. |

**Simulation mode:** When `SIMULATION_MODE=True` in `.env`, `execute_buy/sell` hit `sim_portfolio.py` instead of Binance. Linda doesn't know the difference.

---

## Trade Tracker Tools (User-Scoped)

| Tool | What It Does |
|------|-------------|
| `create_tracked_trade(symbol, action, quantity, entry_price, target_weeks)` | Creates a new tracked trade in `tracked_trades` |
| `update_tracked_trades()` | Refreshes P&L on all active trades with live prices |
| `get_trade_report(symbol)` | Returns formatted P&L report for all active (or specific) trades |
| `complete_trade(trade_id, exit_price, exit_reason)` | Marks a trade as completed, records final P&L |

---

## Performance & Net Worth Tools (User-Scoped)

| Tool | What It Does |
|------|-------------|
| `get_performance_summary()` | Linda's accuracy stats (win rate, best/worst asset, latest learning note) |
| `get_networth_report(period)` | Total wealth today vs yesterday/week/month. Shows BHD + USD. |
| `get_networth_history(days)` | Daily wealth trend chart data |

---

## Web Search Tools (Tavily-Powered)

| Tool | When to Use |
|------|------------|
| `web_search(query)` | Deep research, scam checks, Halal fatwa lookups, project legitimacy. Freely available during autonomous scans. |
| `extract_url(url)` | Read a specific URL (handles JS-heavy sites: Twitter, Bloomberg, Reddit) |
| `crawl_website(url)` | Multi-page site research (whitepapers, documentation) |

---

## Tool Availability by Context

| Context | Models Used | Tools Available |
|---------|-------------|-----------------|
| Conversational chat | Depends on intent (see config.py) | All 36 tools |
| AUTONOMOUS TRADE SCAN | MODEL_SCAN (Kimi K2.5 by default) | All 36 tools |
| MORNING BRIEFING | MODEL_STANDARD (Gemini 2.5 Flash) | All 36 tools |
| Image analysis | MODEL_VISION (Gemini 2.5 Flash) | Vision LLM only (no ReAct tools) |

**Note on stateless vs user-scoped:** Stateless tools (market data, rug risk, debate, news/compliance, web search) are available to ALL contexts including autonomous scans. User-scoped tools (portfolio, trade execution, tracker, performance, net worth) require `user_id` and are closures built inside `build_agent()`.
