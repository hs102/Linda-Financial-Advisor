# Linda Financial Advisor — Architecture & Workflow

## Architecture at a Glance

```
Telegram message
       │
       ▼
app.py (Flask webhook)
  ACKs 200 immediately → spawns background thread
       │
       ▼
_process_message()
  ├── keyword shortcut? ("trade scan", "morning briefing")
  │       └── calls market_scan() or morning_briefing() directly
  │
  ├── image? → groq_vision.py → extract holdings → build analysis prompt
  │
  └── text → handle_text_message()
                    │
                    ▼
         ┌─────────────────────┐
         │  Intent Classifier  │  (services/classifier.py)
         │  Model: Gemini      │  temp=0, no tools
         │  Flash Lite         │
         └──────────┬──────────┘
                    │  returns one of:
                    │  SIMPLE_PRICE · SIMPLE_BALANCE · TRADE_LOG
                    │  PORTFOLIO_ANALYSIS · PRICE_FORECAST
                    │  TRADE_ENTRY · TRADE_EXIT · GENERAL ...
                    │
                    ▼
         intent → selects model + prompt module
         ┌─────────────────────────────────┐
         │  Intent → Model mapping         │
         │  SIMPLE_PRICE    → MODEL_LITE   │
         │  SIMPLE_BALANCE  → MODEL_STD    │
         │  TRADE_LOG       → MODEL_STD    │
         │  PORTFOLIO_ANALYSIS → MODEL_HVY │
         │  PRICE_FORECAST  → MODEL_HVY    │
         │  GENERAL         → MODEL_LITE   │
         └──────────┬──────────────────────┘
                    │
                    ▼
         build_agent(user_id, force_model, force_intents)
           │
           ├── Layer 1: BASE SYSTEM_PROMPT (~3000 tokens)
           │     Personality, Halal rules, trading techniques,
           │     response formatting, anti-hallucination rules
           │
           ├── Layer 2: smart_context() (~600 tokens)
           │     Tier 0: accuracy score + latest learning note
           │     Tier 1: pinned facts (portfolio value, symbols)
           │     Tier 2: last 6 messages (truncated, labelled PAST)
           │     Tier 3: BM25 relevant past messages (FTS5)
           │     Tier 4: past recs for symbols in query/portfolio
           │
           └── Layer 3: Intent Module (~300–500 tokens)
                 Injected per intent — step-by-step instructions
                 that guide which tools to call and in what order.
                 Examples:
                   PORTFOLIO_ANALYSIS_MODULE → exact analysis steps
                   TRADE_ENTRY_MODULE → pre-entry checklist enforcement
                   SIMPLE_BALANCE_MODULE → balance query only, no trades
                 (Autonomous scans use force_intents=[] → no module)
                    │
                    ▼
         LangGraph ReAct Agent (36 tools)
           Reason → Act → Observe → Repeat until answer ready
                    │
                    ▼
         Reply sent via Telegram API
                    │
                    ▼
         Post-response:
           save to conversations DB
           recommendation_parser extracts BUY/SELL/HOLD → saves to recs
           SHOW_TOOLS → sends debug message (model used, tools called)
           SHOW_THINKING → sends Claude's reasoning (if heavy model)
```

---

## Autonomous Scanner (APScheduler — runs in background)

These run independently of user messages:

```
Every 1 hour → hourly_pre_scan()   (pure Python, zero LLM cost)
  • Calculates RSI for all watchlist coins
  • RSI < 36 or > 70 or +10% momentum → triggers market_scan() immediately
  • Nothing interesting → exits silently

Every 4 hours → market_scan()      (safety net — runs even if no signal)
  Phase 1: Rule-based stop-loss (no LLM, instant)
    • For each holding: check P&L vs entry price
    • If down >= 5% → execute_sell immediately + Telegram alert

  Phase 2: MODEL_SCAN (moonshotai/kimi-k2.5 by default, configurable via .env)
    • Prompt injected with:
        - Portfolio total, Fear & Greed index, adaptive buy amount
        - Last 5 trades from order_log
        - Full pre-entry checklist (regime, rug risk, RSI, MACD, debate, ATR)
        - Pre-computed debate verdict (Bull vs Bear) for candidates
        - Binance Web3 trending tokens (BSC, pre-fetched in Python)
    • force_intents=[] — no module, prompt is self-contained
    • Linda calls tools: get_binance_portfolio → get_trending_crypto
      → get_multiple_crypto_history (batch) → check_rotation_opportunities
      → check_rug_risk (non-major coins) → debate_trade → get_asset_volatility
      → execute_buy/execute_sell if criteria pass
    • Trade executed → Telegram notification
    • Nothing to do → logs silently (no Telegram message)

09:00 UTC → morning_briefing()     (Gemini 2.5 Flash)
  • Full daily portfolio + market summary
  • Can execute trades if something obvious
  • Always sends Telegram message

07:30 UTC → record_daily_networth_all_users()
08:00 UTC → daily_trade_update_all_users()
Monday 09:00 → weekly_check_outcomes_all_users()
1st/month → monthly_generate_learning_all_users()
```

---

## Intent Classifier

**File:** `services/classifier.py`

The classifier is a **separate LLM call** made before the main agent call. It uses Gemini Flash Lite at temperature=0 (deterministic, cheap) to classify the user's query into one of ~10 intent categories.

**Why it exists:** Different intents need different models and different prompt modules. Routing a simple price check to the heavy Qwen3 thinking model wastes ~$0.10 per message. Routing a portfolio analysis to Flash Lite gets a bad answer. The classifier solves this.

**What it outputs:** One intent string + optional symbols extracted from the query.

**How it feeds the agent:**
1. Intent → model selection (cheap vs standard vs heavy)
2. Intent → prompt module selection (which step-by-step instructions to inject)
3. Intent → the prompt module tells the LLM which tools to prioritize

Example flow:
```
User: "Should I buy ETH right now?"
    │
    ▼ classifier
Intent: TRADE_ENTRY  →  MODEL_HEAVY (xiaomi/mimo-v2-pro, thinking)
                     →  TRADE_ENTRY_MODULE injected:
                           "Step 1: get_crypto_history(ETH, 30)
                            Step 2: check RSI, volume, trend
                            Step 3: check_halal_compliance
                            Step 4: check_risk_status
                            Step 5: give verdict with R:R"
```

---

## Model Routing

Three tiers + one background tier:

| Tier | Config Key | Model | Used For |
|------|-----------|-------|---------|
| Heavy | `MODEL_HEAVY` | `xiaomi/mimo-v2-pro` (configurable via `MODEL_HEAVY_PROVIDER` in .env) | Portfolio analysis, forecasts, TRADE_ENTRY, TRADE_EXIT |
| Scan | `MODEL_SCAN` | `moonshotai/kimi-k2.5` (configurable via `MODEL_SCAN` in .env) | Autonomous scan Phase 2b execution only |
| Standard | `MODEL_STANDARD` | `google/gemini-2.5-flash` | Balance queries, trade logging, morning briefing |
| Lite | `MODEL_LITE` | `google/gemini-2.5-flash-lite` | Simple price checks, general questions, classifier |
| Background | `MODEL_BACKGROUND` | `google/gemini-2.5-flash-lite` | Batch jobs (outcome checks, learning notes) |
| Vision | `MODEL_VISION` | `google/gemini-2.5-flash` | Screenshot portfolio extraction |

**Switching heavy model:** Set `MODEL_HEAVY_PROVIDER` in `.env` to one of:
`mimo_pro` (default) · `sonnet` (Claude Sonnet 4.6) · `haiku` (Claude Haiku 4.5) · `kimi` (Kimi K2.5) · `mimo` (MiMo-V2-Omni) · `qwen` (Qwen3-235B)

---

## Smart Context (5-Tier Memory)

Built fresh before every agent call by `memory.smart_context()`. Injected as Layer 2 of the system prompt.

| Tier | Content | Purpose | Size |
|------|---------|---------|------|
| 0 | Accuracy score + latest learning note | Self-assessment — Linda knows how she's been doing | ~200 chars |
| 1 | Pinned facts: portfolio value, symbols, date | Always-fresh reference data | ~300 chars |
| 2 | Last 6 messages (Linda's truncated to 120 chars, labelled [PAST — DO NOT REPEAT]) | Conversational continuity | ~800 chars |
| 3 | BM25 FTS5 search — past messages relevant to current query | Long-term relevant memory | ~800 chars |
| 4 | Past recommendations for symbols in query or portfolio | Context for repeat analysis | ~600 chars |

---

## Self-Learning Loop

```
Agent gives response with BUY/SELL/HOLD verdict
        │
        ▼
recommendation_parser.py (post-response hook in app.py)
  Extracts: symbol, action, reasoning, price_at_rec
  Saves to: recommendations table
        │
        ▼  (every Monday, APScheduler)
check_recommendation_outcomes()
  For each rec older than 7 days:
    Fetch current price → compare to price_at_rec
    BUY + up >2% = correct  |  BUY + down >2% = incorrect
    SELL + down >2% = correct  |  SELL + up >2% = incorrect
    HOLD + <5% change = correct
  Updates: linda_accuracy_score in pinned_facts
        │
        ▼  (1st of each month, APScheduler)
generate_learning_note()
  Sends incorrect recs to Gemini Flash Lite
  Gets 3 actionable lessons
  Saves to: linda_learning_notes table
        │
        ▼  (injected into every agent call)
smart_context() Tier 0
  "Accuracy: 65% | BUY: 7/10 | Lesson: avoid buying L1s during BTC consolidation"
```

---

## Trade Execution Flow

```
execute_buy(symbol, quantity_usdt, stop_loss_pct, linda_reasoning)
        │
        ├── check_halal_compliance → Haram? ABORT
        ├── get_risk_status → limits hit? ABORT
        │     • daily loss limit
        │     • max open positions
        │     • consecutive losses
        │
        ├── SIMULATION_MODE=True?
        │       └── sim_portfolio.execute_sim_buy() (fake, real prices)
        └── SIMULATION_MODE=False?
                └── binance.place_market_order()
                    ├── place stop-loss order automatically
                    └── create_tracked_trade()
        │
        ▼
Saves to order_log (symbol, side, price, qty, reasoning, is_simulation)
```

---

## Flask Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/` | Health check |
| POST | `/telegram` | Telegram webhook (incoming messages) |
| POST | `/webhook` | Twilio WhatsApp webhook |
| GET | `/setup-telegram?url=X` | Register Telegram webhook |
| POST | `/test` | Local testing — send `{message, user_id}` JSON |
| GET | `/debug?user_id=X` | View recent conversation history |

---

## Key Files

| File | Role |
|------|------|
| `app.py` | Flask webhook, APScheduler setup, message routing, post-response hooks |
| `config.py` | All model routing, token budgets, feature flags (SIMULATION_MODE, SHOW_TOOLS, etc.) |
| `services/agent.py` | LangGraph agent, all 36 tools, SYSTEM_PROMPT, build_agent() |
| `services/classifier.py` | Intent classification (cheap LLM call before main agent) |
| `services/autonomous_scanner.py` | Scheduled scans: hourly_pre_scan, market_scan, morning_briefing |
| `services/memory.py` | SQLite DB, smart_context(), conversation + recommendation storage |
| `services/prompt_modules.py` | Per-intent prompt injections (TRADE_ENTRY_MODULE, etc.) |
| `services/binance.py` | Binance API (portfolio read + order execution) |
| `services/binance_signals.py` | Binance Web3 APIs: rug risk check + trending token discovery |
| `services/debate.py` | Bull/Bear debate module — parallel analysts + facilitator verdict |
| `services/sim_portfolio.py` | Fake portfolio with real prices (simulation mode) |
| `services/risk_manager.py` | Hard risk controls checked before every trade |
| `services/performance_tracker.py` | Weekly outcome checks + monthly learning note generation |
| `services/recommendation_parser.py` | Extracts BUY/SELL/HOLD verdicts from responses → saves to DB |
| `services/networth_tracker.py` | Daily net worth snapshots (Binance + T212) |
| `services/crypto_prices.py` | CoinGecko (prices, history with RSI/volume/MA, trending) |
| `services/groq_vision.py` | Vision LLM for screenshot portfolio extraction |
