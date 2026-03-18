# CLAUDE.md — Linda Financial Advisor

## Mission

Linda exists for one purpose: **help Yaseen (based in Bahrain) grow his wealth through educated, Halal-compliant crypto investment decisions.**

She is not just a chatbot. She is a 24/7 autonomous trading agent that:
- Analyses market conditions every hour (free, pure Python)
- Runs a full AI-powered scan every 4 hours and executes trades autonomously if criteria pass
- Sends a morning briefing every day at 09:00 UTC
- Learns from her own mistakes weekly and monthly
- Adapts her position size based on her own historical accuracy

Every line of code you write should serve this mission. The goal is not clever code — it is Yaseen making money.

---

## Stack

```
Telegram → Flask (app.py) → Intent Classifier → LangGraph ReAct Agent → Binance / CoinGecko / OpenRouter
                                                       ↑
                                              APScheduler (background jobs)
```

- **Backend:** Python 3.10+, Flask, LangGraph
- **LLMs:** OpenRouter (Gemini / Qwen3) + Anthropic direct (Claude Sonnet for scans)
- **DB:** SQLite at `data/linda_memory.db`
- **Platform:** Telegram (primary), Twilio WhatsApp (secondary)
- **Trading:** Binance API (spot only)
- **Pricing:** CoinGecko (primary), Binance klines (fallback)
- **Search:** Tavily (web), Bing/Google News RSS (news)

---

## Key Files

| File | Role |
|------|------|
| `app.py` | Flask webhook, APScheduler setup, message routing, post-response hooks |
| `config.py` | All model routing, TOKEN_BUDGETS, feature flags (SIMULATION_MODE, SHOW_TOOLS, etc.) |
| `services/agent.py` | LangGraph agent, all 34 tools, SYSTEM_PROMPT, build_agent(), model router |
| `services/classifier.py` | Intent classification — cheap LLM call before main agent, skipped for scans |
| `services/autonomous_scanner.py` | hourly_pre_scan(), market_scan(), morning_briefing() |
| `services/memory.py` | SQLite DB, smart_context(), conversation + recommendation storage |
| `services/prompt_modules.py` | Per-intent prompt injections (TRADE_ENTRY_MODULE, PORTFOLIO_ANALYSIS_MODULE, etc.) |
| `services/crypto_prices.py` | CoinGecko: prices, history with RSI/MACD/volume/MA20, trending |
| `services/binance.py` | Binance API: portfolio read + order execution |
| `services/sim_portfolio.py` | Fake portfolio with real prices — mirrors real portfolio for safe testing |
| `services/risk_manager.py` | Hard risk controls: daily loss limit, max open positions, consecutive losses |
| `services/performance_tracker.py` | Weekly outcome checks + monthly learning note generation |
| `services/recommendation_parser.py` | Extracts BUY/SELL/HOLD from Linda's responses → saves to DB |
| `services/groq_vision.py` | Vision LLM for screenshot portfolio extraction |
| `services/networth_tracker.py` | Daily net worth snapshots (Binance + T212) |
| `utils/formatters.py` | Telegram markdown formatting helpers |
| `docs/architecture.md` | Full system architecture diagram |
| `docs/tools_reference.md` | All 34 tools with inputs/outputs |
| `docs/trading_flow.md` | Pre-entry checklist, prompt layers, autonomous scan flow |
| `docs/session_handoff.md` | Latest session notes — always read this when picking up new work |

---

## Model Routing

**Never hardcode a model string in agent.py unless it's the scan model. All routing goes through config.py.**

| Tier | Config Key | Current Model | Used For |
|------|-----------|--------------|---------|
| Heavy | `MODEL_HEAVY` | `anthropic/claude-sonnet-4-6` | Portfolio analysis, forecasts, TRADE_ENTRY (12-step + debate), TRADE_EXIT |
| Standard | `MODEL_STANDARD` | `google/gemini-2.5-flash` | Balance queries, trade logging, scan briefings |
| Lite | `MODEL_LITE` | `google/gemini-2.5-flash-lite` | Simple price checks, GENERAL, intent classifier |
| Background | `MODEL_BACKGROUND` | `google/gemini-2.5-flash-lite` | Weekly/monthly batch jobs |
| **Trade Scan** | hardcoded | `anthropic/claude-sonnet-4-6` | Autonomous scan Phase 2 (via Anthropic SDK directly) |
| Vision | `MODEL_VISION` | `google/gemini-2.5-flash` | Screenshot portfolio extraction |

**Intent → Model mapping:**

| Intent | Model | Reason |
|--------|-------|--------|
| `SIMPLE_PRICE` | Lite | Pure price lookup, no reasoning needed |
| `SIMPLE_BALANCE` | Standard | Needs reliable tool calling (Gemini Flash Lite drops tools) |
| `TRADE_LOG` | Standard | Must chain get_price → create_trade reliably |
| `PORTFOLIO_ANALYSIS` | Heavy | Needs deep reasoning across multiple coins |
| `PRICE_FORECAST` | Heavy | Same |
| `TRADE_ENTRY` | Heavy | 12-step checklist + Fear&Greed gate + MACD gate + ATR stop + devil's advocate debate |
| `TRADE_EXIT` | Heavy | Hard exit triggers (MACD crossover, RSI>75+MACD<0) + ATR trailing stop |
| `GENERAL` | Lite | Conversational, no tools needed |

**TOKEN_BUDGETS (do not lower these — lowering caused silent tool-call failures):**
- `lite` = 2000
- `standard` = 3000
- `heavy` = 5000
- `background` = 1000
- `vision` = 2000

---

## Prompt Architecture (3 Layers)

Every agent call builds the system prompt from:

```
Layer 1: BASE SYSTEM_PROMPT (~3000 tokens) — always present
  Personality, Halal rules, trading techniques, anti-hallucination, anti-regurgitation

Layer 2: smart_context() (~600 tokens) — built fresh every call
  Tier 0: Linda's accuracy score + latest learning note ("Accuracy: 65% | Lesson: avoid L1s during BTC consolidation")
  Tier 1: Pinned facts (last portfolio value, symbols, date)
  Tier 2: Last 6 messages — Linda's past responses labelled [PAST — DO NOT REPEAT], truncated to 120 chars
  Tier 3: BM25 FTS5 search — past messages relevant to current query
  Tier 4: Past recommendations for symbols in query/portfolio

Layer 3: Intent Module (~300-500 tokens) — injected per intent
  PORTFOLIO_ANALYSIS_MODULE, TRADE_ENTRY_MODULE, SIMPLE_BALANCE_MODULE, etc.
  Autonomous scans use force_intents=[] — NO module injected (scan prompt is self-contained)
```

---

## Autonomous Scanner

Three background processes, all in `services/autonomous_scanner.py`:

### hourly_pre_scan() — Zero cost, pure Python
- Runs every hour via APScheduler
- Calculates RSI for all 8 watchlist coins using Binance klines
- If RSI < 36 (oversold) or RSI > 70 (overbought) or +10% momentum → triggers market_scan()
- If nothing interesting → exits silently (no Claude call, no API cost)

### market_scan() — Full AI analysis
- Triggered by: hourly pre-scan signal, or every 4h safety net, or "trade scan" keyword in Telegram
- **Dedup guard**: if last scan for this user was < 30 min ago → returns `{"skipped": True}` immediately
- Phase 1: Rule-based stop-loss — checks P&L on all holdings vs entry price. If down >= ATR stop → execute_sell immediately, no LLM.
- Phase 2: Claude Sonnet 4.6 full analysis (via Anthropic SDK directly, not OpenRouter)
  - Pre-loaded with: portfolio total, Fear & Greed index, adaptive buy amount, last 5 trades, 12-step checklist
  - Calls ~7 tools total: get_binance_portfolio → get_trending_crypto → get_multiple_crypto_history (batch) → check_rotation_opportunities → search_financial_news → get_asset_volatility → execute_buy/sell
  - Only sends Telegram if a trade was executed
  - Most scans = 0 trades (silent)

### morning_briefing() — Daily report
- Runs at 09:00 UTC
- Uses Gemini 2.5 Flash (cheaper than Sonnet)
- Calls get_binance_portfolio FIRST, uses those symbols for Holdings section
- Watchlist coins are "opportunity scan" only — never labelled as holdings unless get_binance_portfolio returned them
- Always sends a Telegram message
- Can execute trades if setup is obvious

### Scheduled Jobs (APScheduler in app.py)

| Job | Time | Function |
|-----|------|---------|
| Net worth snapshot | 07:30 UTC daily | `record_daily_networth_all_users()` |
| Trade P&L update | 08:00 UTC daily | `daily_trade_update_all_users()` |
| Morning briefing | 09:00 UTC daily | `morning_briefing_all_users()` |
| Hourly pre-scan | Every 1h | `hourly_pre_scan_all_users()` |
| Full market scan | Every 4h | `market_scan_all_users()` |
| Outcome check | Monday 09:00 UTC | `weekly_check_outcomes_all_users()` |
| Learning notes | 1st of month 10:00 UTC | `monthly_generate_learning_all_users()` |

---

## Pre-Entry Checklist (ALL must pass — failing one = skip)

**Used by both autonomous scans and conversational TRADE_ENTRY queries.**

```
1.  Halal check (check_halal_compliance) → Haram = ABORT immediately
2.  RSI(14) < 35 (or < 45 if Fear & Greed < 25, BTC/ETH only)
3.  MACD histogram > 0 (bullish momentum) → histogram < 0 = SKIP even if RSI is low
4.  Volume ratio >= 0.8 → < 0.7 = drying up = skip
5.  7d positive AND 30d not worse than -15%
6.  Price not > 15% above MA20 (overextended = wait)
7.  Fear & Greed < 75 (Extreme Greed = no new buys at all)
8.  ATR stop: call get_asset_volatility(symbol) → pass recommended_stop_pct to execute_buy
    → NEVER use a flat 5% stop — BTC ATR ~2%, SOL ATR ~6%, fixed stop gets hit on noise
9.  R:R ratio >= 1:2 (minimum +15% target)
10. Rotation check: if a held coin is overbought + MACD bearish AND a watchlist coin is
    oversold + MACD bullish → rotate instead of new buy
11. Position size <= 20% of portfolio (5% for small/unknown caps)
12. Risk status OK: daily loss limit, max open positions, consecutive loss pause
```

---

## Trade Execution

```python
execute_buy(symbol, quantity_usdt, stop_loss_pct, linda_reasoning)
# → Halal check → risk check → SIMULATION_MODE? → sim_portfolio OR binance.place_market_order()
# → Places stop-loss automatically → create_tracked_trade()

execute_sell(symbol, quantity, pct, stop_loss_order_id, linda_reasoning)
# → Cancels stop-loss order → binance.sell OR sim → complete_trade()
```

**SIMULATION_MODE=True** in `.env` → Linda uses sim_portfolio.py with real prices, fake execution. Linda doesn't know the difference. Use this for testing.

**Adaptive position sizing:**
- < 5 trades recorded → $15
- BUY accuracy >= 70% → $30
- BUY accuracy 50-70% → $20
- BUY accuracy < 50% → $10

---

## Self-Learning Loop

```
Response given (BUY/SELL/HOLD) → recommendation_parser.py extracts verdict + price → saved to recommendations table
         ↓ (every Monday)
check_recommendation_outcomes() → fetches current price → marks correct/incorrect/neutral → updates linda_accuracy_score
         ↓ (every 1st of month)
generate_learning_note() → sends incorrect recs to Gemini Flash Lite → 3 actionable lessons → saved to linda_learning_notes
         ↓ (every agent call)
smart_context() Tier 0 injects: "Accuracy: 65% | BUY: 7/10 | Lesson: avoid buying L1s during BTC consolidation"
```

---

## Database

**Location:** `data/linda_memory.db` (SQLite)
**Yaseen's user_id:** `telegram:1614638673`

Key tables:
- `conversations` + `conversations_fts` — All messages, BM25 full-text search
- `pinned_facts` — Key-value always injected into every prompt (portfolio value, accuracy score)
- `recommendations` — Every BUY/SELL/HOLD Linda gave
- `recommendation_outcomes` — Was she right after 7/30 days?
- `linda_learning_notes` — Monthly lessons from mistakes
- `order_log` — Every trade executed (real or sim), with linda_reasoning
- `tracked_trades` — Active trade tracker with live P&L
- `networth_daily` — Daily wealth snapshot (BHD + USD)
- `model_usage_log` — Debug: which model per call
- `sim_cash` / `sim_portfolio` — Fake portfolio for SIMULATION_MODE

---

## Tools Reference (34 total)

### Market Data (stateless)
- `get_crypto_price(symbol)` — live price, 24h/7d/30d change, market cap
- `get_multiple_crypto_prices(symbols)` — bulk price fetch
- `get_crypto_history(symbol, days=30)` — RSI(14), MACD, volume_ratio, MA20. Single coin.
- `get_multiple_crypto_history(symbols, days=30)` — **batch version. Always use this in scans instead of looping get_crypto_history**
- `get_asset_volatility(symbol)` — ATR(14) in USD and %, recommended_stop_pct. **Call before every execute_buy.**
- `get_trending_crypto()` — top trending coins
- `get_fear_greed_index()` — alternative.me Fear & Greed score (0–100). **Call this first in every TRADE_ENTRY. Hard gate at 75+.**
- `get_stock_price_info(symbol)` / `get_multiple_stock_prices(symbols)` — Yahoo Finance
- `get_stock_trend(symbol)` — 7d/30d/90d change %

### News & Compliance (stateless)
- `search_financial_news(query)` — Bing/Google News RSS headlines + snippets
- `get_market_news_overview()` — general market news
- `check_halal_compliance(symbol, asset_type)` — Halal/Haram/Questionable + reason
- `check_portfolio_halal(holdings_json)` — full compliance report for holdings array

### Portfolio (user-scoped closures)
- `get_binance_portfolio()` — live holdings, quantities, USD values. Also saves snapshot + updates pinned_facts.
- `get_binance_trade_history(symbol)` — last 10 trades for a coin
- `get_t212_portfolio()` — stocks/ETFs (disabled when DISABLE_T212=True)
- `get_total_net_worth()` — combined Binance + T212 total
- `clear_linda_memory()` — wipes all conversations, snapshots, recommendations
- `get_user_past_recommendations()` — Linda's past BUY/SELL/HOLD calls
- `get_user_portfolio_history()` — last 5 portfolio snapshots

### Trade Execution (user-scoped)
- `execute_buy(symbol, quantity_usdt, stop_loss_pct, linda_reasoning)` — buy with auto stop-loss
- `execute_sell(symbol, quantity, pct, stop_loss_order_id, linda_reasoning)` — sell + cancel stop
- `get_open_orders(symbol)` — active orders on Binance
- `get_risk_status()` — current risk limits state
- `check_rotation_opportunities()` — compares held coins vs watchlist RSI+MACD for swap candidates

### Trade Tracker (user-scoped)
- `create_tracked_trade(symbol, action, quantity, entry_price, target_weeks)`
- `update_tracked_trades()` — refresh P&L with live prices
- `get_trade_report(symbol)` — formatted P&L for active/specific trades
- `complete_trade(trade_id, exit_price, exit_reason)`

### Performance & Net Worth (user-scoped)
- `get_performance_summary()` — accuracy stats, win rate, best/worst asset, latest lesson
- `get_networth_report(period)` — today vs yesterday/week/month in BHD + USD
- `get_networth_history(days)` — daily wealth trend

### Web Search (Tavily)
- `web_search(query)` — deep research, scam checks, Halal fatwa lookups
- `extract_url(url)` — read a specific URL (handles JS-heavy sites)
- `crawl_website(url)` — multi-page research

---

## Important Rules for Development

### Things That Break Linda Silently

1. **Lowering TOKEN_BUDGETS** — Gemini 2.5 Flash Lite uses internal reasoning tokens first. If budget is too low (< 2000 for lite), the model returns a response with no tools called and may silently repeat past responses. **Do not lower token budgets below current values.**

2. **Changing the `force_intents` logic in build_agent()** — The elif chain in the intent block is intentional. Autonomous scans pass `force_intents=[]` to skip the classifier entirely. If you break this back to a flat `if` statement, the classifier gets called on every scan step (billing 4-8 extra API calls per scan).

3. **Adding `force_intents=None` as default when it shouldn't be** — `force_intents=None` means "run classifier". `force_intents=[]` means "skip classifier, no module". These are different. Know which one you want.

4. **Making smart_context() return more than ~600 tokens** — The total system prompt budget is ~4000 tokens for lite, 6000 for standard. Smart context is Layer 2. Bloating it pushes the model into cutting its own response short.

5. **Morning briefing listing watchlist coins as "holdings"** — The fix is fragile. The briefing prompt explicitly says "call get_binance_portfolio FIRST, use those symbols for Holdings". Any regression here means Yaseen gets told he holds ETH/SOL when he doesn't.

6. **Duplicate scan runs** — The `_last_market_scan` dedup guard in autonomous_scanner.py prevents two simultaneous scans. Don't remove it. At hourly boundaries, both the hourly pre-scan AND the 4h safety net fire at the same time.

### Patterns to Follow

- **Always use `get_multiple_crypto_history` in scans** — not a loop of `get_crypto_history`. One batch call vs 8 sequential calls.
- **Always use ATR stop** — `get_asset_volatility(symbol)` before every `execute_buy`. Never pass a flat 5%.
- **Halal first** — `check_halal_compliance` is always Step 1 before any trade decision.
- **Rotation before new buy** — `check_rotation_opportunities()` should always be called before executing a new standalone buy.
- **`force_intents=[]` for all autonomous calls** — scans, briefings, scheduled jobs. Only conversational user messages go through the classifier.

### Halal Rules (Hard Constraints)
- No interest-bearing assets (bonds, lending protocols)
- No conventional financial companies (banks, insurance)
- No gambling/entertainment tokens
- No weapons/tobacco/alcohol companies
- When uncertain → check_halal_compliance → if Haram: ABORT, no exceptions
- Yaseen is in Bahrain — Bahrain follows AAOIFI Halal standards

---

## Config Flags (from .env + config.py)

| Flag | Current | Meaning |
|------|---------|---------|
| `SIMULATION_MODE` | True | All trades go to sim_portfolio, not real Binance |
| `MESSAGING_PROVIDER` | `telegram` | Which platform (telegram/twilio) |
| `SHOW_TOOLS` | True | Sends debug message: model used + tools called |
| `SHOW_THINKING` | False | Shows Claude's internal reasoning in Telegram |
| `DISABLE_T212` | True | Trading 212 integration disabled |
| `APPROVAL_THRESHOLD_USD` | 50 | Trades above this need Telegram confirmation |

---

## Pending Work (as of 2026-03-18)

### P1 — Monitor token usage after scan dedup fix
Scan cost should now be ~4 Sonnet calls per scan (was 8 due to duplicate simultaneous runs). Check OpenRouter dashboard after next scan cycle.

### P2 — CoinGecko 429 rate limiting
`services/crypto_prices.py` intermittently hits 429 errors on free tier. Binance kline fallback is working but a 5-minute response cache would eliminate the problem entirely. File to modify: `services/crypto_prices.py`.

### P3 — Self-learning loop data verification
`save_recommendation()` is wired up. Verify the recommendations table is actually accumulating rows:
```bash
python -c "
from services.memory import _connect
conn = _connect()
rows = conn.execute('SELECT symbol, action, created_at FROM recommendations ORDER BY created_at DESC LIMIT 5').fetchall()
print([dict(r) for r in rows])
"
```
If empty, recommendation_parser.py may not be extracting BUY/SELL/HOLD verdicts correctly.

---

## Known Bugs Fixed (Do Not Reintroduce)

1. **TOKEN_BUDGETS["lite"] = 500** → caused "Tools called: none" + regurgitation of past responses. Fixed: lite=2000.

2. **Classifier called during autonomous scans** → was billing 4-8 extra Gemini Lite calls per scan. Fixed: elif chain in build_agent() — `force_intents is not None` branch skips classifier entirely.

3. **Duplicate scan runs at hourly boundaries** → both hourly pre-scan AND 4h safety net fired simultaneously = 2× Sonnet scans. Fixed: `_last_market_scan` dedup guard with 30-minute minimum interval.

4. **Anti-regurgitation failure** → Linda's long trade reports sat in smart_context and the Lite model copied them verbatim. Fixed: past Linda responses labelled [PAST — DO NOT REPEAT] + truncated to 120 chars.

5. **Morning briefing listing wrong coins as holdings** → briefing analyzed all watchlist coins as if held. Fixed: briefing now calls get_binance_portfolio first and uses only returned symbols for Holdings section.

6. **Classifier misrouting networth queries** → "my total networth", "total assets" were classified as GENERAL → MODEL_LITE. Fixed: added explicit SIMPLE_BALANCE examples in classifier for all networth/asset queries.

---

## Verification Commands

```bash
# Import checks (run after any change to agent.py or scanner)
python -c "from services.agent import handle_text_message; print('agent OK')"
python -c "from services.autonomous_scanner import market_scan, morning_briefing; print('scanner OK')"

# Check DB tables
python -c "
from services.memory import _connect
conn = _connect()
print([r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()])
"

# Check recommendations are saving
python -c "
from services.memory import _connect
conn = _connect()
rows = conn.execute('SELECT symbol, action, created_at FROM recommendations ORDER BY created_at DESC LIMIT 5').fetchall()
print([dict(r) for r in rows])
"

# Test dedup guard
python -c "
from services.autonomous_scanner import _last_market_scan
from datetime import datetime, timezone
_last_market_scan['test'] = datetime.now(timezone.utc)
from services.autonomous_scanner import market_scan
print('skipped:', market_scan('test').get('skipped'))  # should be True
"

# Local message test (app must be running)
curl -s -X POST http://localhost:5000/test -H 'Content-Type: application/json' \
  -d '{"message": "whats the price of BTC", "user_id": "telegram:1614638673"}'
```

---

## Claude Code Skills Useful for This Project

- `/simplify` — run after adding any new service file to check for code quality issues
- `/debug` — when Linda's tool calls stop working or models return unexpected responses
- `/loop 5m /debug` — monitor a live Linda session during testing

## Useful Context When Resuming

- Always read `docs/session_handoff.md` first — it contains the latest session notes and pending tasks
- Yaseen's Telegram user_id: `telegram:1614638673`
- Linda is in simulation mode by default — safe to test trades without real money
- The most sensitive files: `services/agent.py` (tools + routing), `services/autonomous_scanner.py` (scan logic), `config.py` (model + budget config)
