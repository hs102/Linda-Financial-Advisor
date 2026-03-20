# Linda — AI Financial Advisor & Autonomous Trader

Linda is a Telegram-based AI financial advisor that analyses crypto portfolios, gives Halal-compliant advice, and trades autonomously on Binance. She runs 24/7, learns from her own mistakes, and requires minimal oversight.

---

## What Linda Does

- **Answers questions** about your crypto/stock portfolio in plain language
- **Autonomous trade scans** every 4 hours — buys/sells on Binance if criteria are met
- **Morning briefings** at 09:00 UTC with daily market summary
- **Halal compliance** — refuses to trade or recommend Haram assets
- **Self-learning** — tracks whether her BUY/SELL calls were right, generates lessons monthly
- **Adaptive position sizing** — reduces trade size when accuracy is low, increases when high
- **Full simulation mode** — run everything with fake money before going live

---

## Architecture

```
Telegram message
      │
      ▼
app.py (Flask webhook)
      │
      ├── Intent classifier (Gemini Flash Lite) → classifies query type
      │
      ▼
build_agent(user_id, force_model, force_intents)
      │
      ├── System prompt  = BASE + smart_context() + intent module
      │
      └── LangGraph ReAct agent (30 tools)
            │
            ├── Market data  (CoinGecko, yfinance)
            ├── Portfolio    (Binance API, Trading 212)
            ├── Trade exec   (execute_buy / execute_sell)
            ├── Risk check   (get_risk_status)
            ├── News/search  (Tavily, Bing RSS)
            └── Memory       (SQLite — recommendations, history)

APScheduler (runs in background)
      ├── 07:30 UTC — net worth snapshot
      ├── 08:00 UTC — daily trade P&L update
      ├── 09:00 UTC — morning briefing
      ├── Hourly     — free RSI pre-scan (no LLM cost)
      ├── Every 4h   — full market scan (Claude Sonnet 4.6)
      ├── Monday     — weekly recommendation outcome check
      └── 1st/month  — learning note generation
```

---

## Key Features

| Feature | Detail |
|---------|--------|
| **Simulation mode** | `SIMULATION_MODE=True` — real prices, fake execution. Mirror your real portfolio balance. |
| **Self-learning loop** | Recommendations saved → weekly accuracy check → monthly LLM lessons → injected into every prompt |
| **Adaptive sizing** | Buy $10–$30 per trade based on historical accuracy score |
| **Fear & Greed filter** | Fetches alternative.me index — no new buys above 75 (Extreme Greed) |
| **Technical analysis** | RSI(14), volume ratio, MA20 proximity, 7d/30d trend, RSI divergence, sector concentration |
| **Halal enforcement** | Mandatory `check_halal_compliance` for all non-watchlist coins before any trade. Common coins cached to avoid repeated LLM lookups. |
| **Hard risk controls** | Daily loss limit, max open positions, consecutive loss pause, position size cap |
| **Three-tier model routing** | Heavy analysis → Qwen3 Thinking · Standard → Gemini 2.5 Flash · Simple → Flash Lite |
| **Volatility regime filter** | BTC 50MA vs 200MA (Golden/Death Cross) — Bear regime tightens RSI gate to <30 and reduces position sizes by 30% |
| **Debate facilitator** | 3rd LLM call after Bull+Bear analyst debate commits to the winning argument with a decisive data point |
| **Conviction multiplier** | RSI depth drives position size: RSI<25 = +50%, RSI<30 = +25%, RSI>35 = −25% (capped at 20% portfolio) |
| **Trailing stop-loss** | Binance `trailingDelta` instead of static stop — locks in gains as price rises |
| **OCO orders** | Take-profit limit at +15% + trailing stop placed simultaneously after every buy. Whichever triggers first cancels the other. |
| **Portfolio correlation** | Checks 30-day Pearson correlation before buying — blocks doubling up on correlated coins (>0.85) |
| **Social sentiment** | LunarCrush galaxy score + sentiment adjusts trade confidence ±1 point |
| **Structured JSON output** | Every trade decision includes a `<LINDA_DECISION>` JSON block for reliable parsing |
| **Dashboard charts** | Equity curve with drawdown overlay + P&L attribution bar chart by coin |

---

## Quick Start

### 1. Prerequisites

- Python 3.10+
- Binance account (read-only key for portfolio, trading key for live execution)
- Telegram bot token (`/newbot` via @BotFather)
- OpenRouter API key (for LLM routing)
- Optional: Tavily API key (web search), Trading 212 token

### 2. Install

```bash
git clone <repo-url>
cd Linda-Financial-Advisor
python -m venv venv
venv\Scripts\activate       # Windows
pip install -r requirements.txt
```

### 3. Configure

Copy `b.env.template` to `b.env` (one level above the repo) and fill in:

```env
# Messaging
MESSAGING_PROVIDER=telegram
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id

# LLMs
OPENROUTER_API_KEY=your_openrouter_key

# Binance (read key for portfolio, trading key for execution)
BINANCE_API_KEY=your_read_only_key
BINANCE_SECRET_KEY=your_read_only_secret
BINANCE_TRADING_API_KEY=your_trading_key
BINANCE_TRADING_SECRET_KEY=your_trading_secret

# Optional
TAVILY_API_KEY=your_tavily_key
T212_API_TOKEN=your_t212_token
LUNARCRUSH_API_KEY=your_lunarcrush_key   # free at lunarcrush.com/developers
```

### 4. Start

```bash
# Windows — double-click or run:
start_linda_startup.bat

# Or directly:
python app.py
```

To set up Telegram webhook:
```bash
python scripts/setup_telegram.py
```

---

## Configuration

Key toggles in `config.py`:

| Setting | Default | What it does |
|---------|---------|-------------|
| `SIMULATION_MODE` | `True` | Use fake portfolio execution (set `False` to go live) |
| `DISABLE_T212` | `True` | Disable Trading 212 integration |
| `APPROVAL_THRESHOLD_USD` | `50` | Trades above this USD amount require Telegram approval |
| `SHOW_TOOLS` | `True` | Send debug message showing which model + tools were used |
| `SHOW_THINKING` | `False` | Show heavy model's internal reasoning in Telegram |
| `AUTONOMOUS_BUY_AMOUNT_USD` | `15` | Base buy size (overridden by adaptive sizing) |

---

## Talking to Linda

Normal questions (conversational mode):
```
What's my portfolio worth?
Analyze BTC for me
Should I buy ETH right now?
What's my total net worth?
Log a trade: bought 0.01 BTC at $68000
Show me my trade report
```

Trigger on-demand scans from Telegram:
```
trade scan / market scan / run a scan / scan now
morning briefing / daily briefing / daily report
```

---

## File Structure

```
Linda-Financial-Advisor/
├── app.py                         # Flask webhook, scheduler, message handler
├── config.py                      # All configuration + model routing
├── requirements.txt
│
├── services/
│   ├── agent.py                   # LangGraph agent, all 30 tools, SYSTEM_PROMPT
│   ├── autonomous_scanner.py      # Scheduled scans: hourly pre-scan + market_scan + morning_briefing
│   ├── classifier.py              # Intent classifier (SIMPLE_PRICE, PORTFOLIO_ANALYSIS, etc.)
│   ├── memory.py                  # SQLite DB, smart_context(), conversation history
│   ├── prompt_modules.py          # Per-intent system prompt injections
│   ├── crypto_prices.py           # CoinGecko API (prices + history + volume)
│   ├── stock_prices.py            # yfinance wrapper
│   ├── halal_checker.py           # Halal compliance engine
│   ├── news_search.py             # Bing/Google News RSS scraper
│   ├── groq_vision.py             # Vision LLM for screenshot analysis
│   ├── binance.py                 # Binance API (read + trade execution)
│   ├── sim_portfolio.py           # Fake portfolio with real prices (simulation mode)
│   ├── risk_manager.py            # Hard risk controls (drawdown, position size, etc.)
│   ├── performance_tracker.py     # Weekly outcome checks + monthly learning notes
│   ├── smart_search.py            # Tavily web search integration
│   ├── networth_tracker.py        # Daily net worth snapshots
│   ├── social_sentiment.py        # LunarCrush v4 social sentiment API
│   ├── dashboard_api.py           # Dashboard data endpoints (equity curve, P&L attribution)
│   └── recommendation_parser.py   # Extracts BUY/SELL/HOLD from responses + JSON block parser
│
├── utils/
│   └── formatters.py              # Telegram markdown formatting helpers
│
├── docs/                          # Documentation
│   ├── architecture.md            # System design and workflow overview
│   ├── database_schema.md         # All 15 DB tables with columns and purpose
│   ├── tools_reference.md         # All 30 agent tools with inputs/outputs
│   └── trading_flow.md            # Trading decision flow, prompt layers, checklists
│
├── tests/                         # Test scripts
│   ├── test_classifier.py
│   ├── test_linda_qa.py
│   ├── test_tools.py
│   └── ...
│
├── scripts/                       # Utility scripts (not part of the app)
│   ├── setup_telegram.py          # Register Telegram webhook
│   ├── peek_db.py                 # Inspect SQLite database
│   ├── reset_memory.py            # Wipe Linda's memory
│   └── check_provider.py         # Verify API connections
│
├── backtest/                      # Historical backtesting
│   ├── run_backtest.py            # Replay 90 days of market data
│   └── historical_prices.py      # Download + cache Binance klines
│
└── data/
    └── linda_memory.db            # SQLite database (auto-created)
```

---

## Self-Learning Loop

```
Linda gives BUY/SELL/HOLD
        │
        ▼
recommendation saved to DB (symbol, action, price, reasoning)
        │
        ▼  (every Monday)
check_recommendation_outcomes()
  → fetches current price for recs older than 7 days
  → marks: correct / incorrect / neutral
  → updates linda_accuracy_score in pinned_facts
        │
        ▼  (1st of every month)
generate_learning_note()
  → sends incorrect recs to Gemini Flash Lite
  → gets 3 actionable lessons
  → saves to linda_learning_notes
        │
        ▼  (every agent call)
smart_context() Tier 0
  → injects: "Accuracy: 65% | BUY: 7/10 | Lesson: avoid buying L1s during BTC consolidation"
```

---

## Pre-Entry Checklist (Autonomous Scans)

Before every autonomous buy, Linda enforces:

0. **BTC market regime** — if Death Cross (50MA < 200MA), RSI gate tightens to <30 and position size reduces 30%
1. Halal check — Haram = immediate skip (common coins served from DB cache)
2. RSI(14) < 35 (or < 45 in Extreme Fear; < 30 in Bear regime)
3. MACD histogram > 0 — bearish histogram = skip even if RSI is low
4. Volume ratio >= 0.8 — drying up = skip
5. 7d positive AND 30d not worse than −15%
6. Price not > 15% above MA20
7. Fear & Greed < 75 (Extreme Greed = no new buys)
8. ATR stop-loss calculated via `get_asset_volatility()` — never a flat %
9. R:R ratio >= 1:2 (minimum +15% target)
10. Rotation check before new buy (`check_rotation_opportunities`)
11. Portfolio correlation < 0.85 with existing holdings
12. Position size <= 20% of portfolio (5% for small caps); conviction multiplier applied from RSI depth
13. Risk status OK (daily loss, open positions, consecutive losses)

After buy: OCO order placed (take-profit at +15% + trailing stop-loss simultaneously).

---

## Documentation

- [Architecture & Workflow](docs/architecture.md)
- [Database Schema](docs/database_schema.md)
- [Tools Reference](docs/tools_reference.md)
- [Trading Flow & Prompt Layers](docs/trading_flow.md)

---

*Not financial advice. Built for personal use.*
