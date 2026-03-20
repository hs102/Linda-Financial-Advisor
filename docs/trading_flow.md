# Linda Trading Flow & System Prompt Guide

## The Two Types of "Analysis"

Linda has two completely different modes that can look similar but work differently:

### 1. Conversational Analysis ("analyze my portfolio")
- **Triggered by:** You asking Linda something in chat
- **Intent:** `PORTFOLIO_ANALYSIS`, `TRADE_ENTRY`, `TRADE_EXIT`, etc.
- **Model:** Depends on intent — heavy analysis uses MiMo-V2-Pro (thinking), simple queries use Gemini Flash Lite
- **Executes trades:** Only if you explicitly ask ("buy me $20 of BTC")
- **Output:** Goes back to your Telegram as a chat reply

### 2. Autonomous Trade Scan (`market_scan()`)
- **Triggered by:** APScheduler every 4h, hourly pre-scan if signals detected, or you saying "trade scan" in Telegram
- **Model:** `MODEL_SCAN` — default `moonshotai/kimi-k2.5` (Phase 2b execution); Phase 2a data gathering uses Gemini 2.5 Flash
- **Executes trades:** Yes, autonomously — if all criteria pass, Linda calls `execute_buy/sell` herself
- **Output:** Only sends Telegram if a trade was executed (or stop-loss triggered)

### 3. Morning Briefing (`morning_briefing()`)
- **Triggered by:** APScheduler at 09:00 UTC, or "morning briefing" in Telegram
- **Model:** `MODEL_STANDARD` — Gemini 2.5 Flash (reporting model — cheaper, faster)
- **Executes trades:** Can, if something is obvious — but primary job is the daily report
- **Output:** Always sends a Telegram message (the briefing) + a 7-day portfolio chart image

---

## What Gets Injected Into the System Prompt Before Every Call

Every call to the LangGraph agent starts with a system prompt built from these layers:

### Layer 1 — Base SYSTEM_PROMPT (always present, ~3000 tokens)
The permanent instructions in `services/agent.py`. Defines Linda's:
- Personality and role ("financial advisor for Yaseen, based in Bahrain")
- Halal Focus rules
- Trading Capabilities checklist
- Expert Trading Intelligence (RSI, volume, MA, divergence, F&G, sector rules)
- Response formatting rules (Telegram markdown)
- Anti-hallucination rules
- Authorized Autonomous Operations (allows scans without flagging them as injection)

### Layer 2 — Smart Context from memory.smart_context() (~600 tokens)
Built fresh before every call. 4 tiers:

| Tier | Content | Size |
|------|---------|------|
| Tier 0 | Linda's self-assessment: accuracy score + latest learning note | ~200 chars |
| Tier 1 | Pinned facts: last portfolio value, symbols, date | ~300 chars |
| Tier 2 | Last 6 messages (Linda's past responses truncated to 120 chars each) | ~800 chars |
| Tier 3 | BM25 search — past messages relevant to current query | ~800 chars |
| Tier 4 | Past recommendations for symbols mentioned in query/portfolio | ~600 chars |

### Layer 3 — Intent Module (conversational only, ~300–500 tokens)
Injected when `force_intents` is not set. Each intent has its own module with specific instructions:
- `PORTFOLIO_ANALYSIS_MODULE` — exact step-by-step analysis format
- `TRADE_ENTRY_MODULE` — pre-entry checklist enforcement
- `TRADE_EXIT_MODULE` — exit evaluation format
- `TRADE_LOG_MODULE` — how to log a new trade
- etc.

**Autonomous scans use `force_intents=[]` — no module injected.** The scan prompt is self-contained.

---

## Pre-Entry Checklist (Before Every Buy)

Both conversational and autonomous scans follow this checklist. The autonomous scan enforces it programmatically in the prompt; conversational Linda follows it from the SYSTEM_PROMPT.

**ALL conditions must pass — failing even one = skip the trade.**

```
0. Market regime filter (pre-loaded by Python before Phase 2b)
   → BTC MA50 vs MA200:
       BEAR (Death Cross): RSI threshold tightens to <30, position size ×0.7, score ≥6 required
       BULL (Golden Cross): RSI threshold relaxes to <38, score ≥4 required
       NEUTRAL: standard thresholds apply (RSI <35, score ≥5)

1. Halal check (check_halal_compliance)
   → If Haram: STOP immediately. Skip the coin entirely.
   → Results are cached in halal_cache table to avoid repeat API calls.

1.5. Rug risk check — NON-MAJOR coins only (check_rug_risk)
   → Calls Binance Web3 API to fetch top-10 holder concentration.
   → Top 10 holders >60% = HIGH RUG RISK → hard skip.
   → Top 10 holders 40–60% = ELEVATED → halve position size.
   → Top 10 holders <40% = SAFE → proceed.
   → Exempt: BTC, ETH, SOL, XRP, BNB, ADA, DOT, AVAX, MATIC, LINK (major assets).

2. RSI check (get_multiple_crypto_history)
   → BEAR regime: RSI < 30 required
   → NEUTRAL: RSI < 35 required
   → BULL: RSI < 38 required
   → With Extreme Fear (F&G < 25): relax to RSI < 45 for BTC/ETH only
   → RSI > 70: overbought — skip or exit

3. MACD confirmation (macd.histogram from get_multiple_crypto_history)
   → histogram > 0: bullish momentum confirmed — proceed
   → histogram < 0: bearish momentum — SKIP even if RSI is low
   → histogram just crossed 0 upward: strongest buy signal (+2 confidence pts)

4. Volume confirmation (volume_ratio)
   → volume_ratio >= 0.8: acceptable
   → volume_ratio < 0.7: drying up — skip even if RSI/MACD look good

5. Trend check (change_pct_7d + change_pct_30d)
   → 7d positive AND 30d not worse than -15%: OK
   → Both negative: downtrend — skip

6. MA20 proximity (ma20_signal)
   → Price > 15% above MA20: overextended, wait for pullback
   → Near or below MA20: favorable entry zone

7. ATR-based stop (get_asset_volatility)
   → Call get_asset_volatility(symbol) to get recommended_stop_pct
   → Use this value in execute_buy(stop_loss_pct=X) — never use a flat %
   → ATR adapts the stop to the coin's actual daily volatility

8. Fear & Greed macro filter
   → Index > 75 (Extreme Greed): NO new buys at all
   → Index < 25 (Extreme Fear): relax RSI threshold (see step 2), 1.5× position for BTC/ETH

9. R:R ratio
   → Entry / ATR stop / target (+15% minimum)
   → R:R must be >= 1:2 to proceed

10. Rotation check (check_rotation_opportunities)
    → Before a new standalone buy, check if a better rotation exists:
       sell an overbought held coin → buy the oversold candidate
    → If rotation candidate found: execute rotation instead of new buy

11. Portfolio correlation (check_portfolio_correlation)
    → If new coin is >0.85 correlated with an existing holding:
       reduce position size by 50% (redundant exposure)

12. Risk status (get_risk_status)
    → Daily loss limit not hit? Open positions under max? Consecutive losses OK?
    → If any limit breached: BLOCKED

Debate (TRADE_ENTRY and scans with candidates):
    → debate_trade(symbol) runs Bull analyst + Bear analyst in parallel (Gemini Flash)
    → Facilitator (Gemini Flash Lite) picks the stronger argument
    → If Bear wins debate: SKIP even if all checklist items pass
    → Bull/Bear verdict is injected into the final decision context
```

---

## Autonomous Scan — Full Flow

```
APScheduler fires hourly
        │
        ▼
hourly_pre_scan()  ← Pure Python, zero cost
  • Calculates RSI for all 8 watchlist coins
  • If RSI < 36 (oversold) or RSI > 70 (overbought) or +10% momentum:
      → triggers market_scan() immediately
  • If nothing interesting:
      → exits silently (no Claude call, no cost)
        │
        ▼ (only if signal found, or every 4h regardless)
market_scan()
  │
  ├── Phase 1: Rule-based stop-loss (no LLM, instant)
  │   • For each holding: check P&L vs entry price
  │   • If down >= ATR stop from entry: execute_sell(pct=1.0) immediately
  │   • If stop-loss triggered: send Telegram alert immediately
  │
  └── Phase 2: MODEL_SCAN (moonshotai/kimi-k2.5) full analysis
      • Prompt contains:
          - Portfolio total
          - Fear & Greed index (from alternative.me)
          - Adaptive buy amount ($10–$30 based on accuracy)
          - Last 5 trades from order_log
          - Full pre-entry checklist (regime, rug risk, RSI, MACD, ATR, rotation, debate)
          - Pre-computed debate verdict (Bull vs Bear) for any candidates
          - Pre-fetched Binance Web3 trending tokens (for discovery)
      • Linda calls tools (~7–10 total, batch-optimised):
          1. get_binance_portfolio
          2. get_trending_crypto + get_binance_trending (Web3 BSC trending)
          3. get_multiple_crypto_history(all coins at once) ← batch, 1 call
          4. check_rotation_opportunities() ← checks held vs watchlist RSI+MACD
          5. search_financial_news + web_search
          6. check_halal_compliance for unknown/non-major coins only
          7. check_rug_risk(symbol) for non-major coins
          8. get_asset_volatility(symbol) before any execute_buy ← ATR stop
          9. debate_trade(symbol) for any buy candidate that passes checklist
      • Rotation takes priority: if a held coin is overbought + MACD bearish
        AND a watchlist coin is oversold + MACD bullish → rotate instead of new buy
      • If setup passes all criteria: calls execute_buy/execute_sell
      • If a trade executed: sends Telegram notification
      • If nothing to do: logs result silently (most scans = 0 trades)
```

---

## Adaptive Position Sizing

Linda scales her autonomous buy size based on her historical BUY accuracy:

| Accuracy | Buy Size | Condition |
|----------|---------|-----------|
| < 5 trades recorded | $15 | Not enough history yet |
| BUY accuracy ≥ 70% | $30 | High confidence |
| BUY accuracy 50–70% | $20 | Normal |
| BUY accuracy < 50% | $10 | Too many mistakes — reduce exposure |

Accuracy is read from `pinned_facts.linda_accuracy_score` which is updated every Monday by the weekly outcome check job.

---

## Self-Learning Loop

```
Linda gives BUY/SELL/HOLD recommendation
        │
        ▼
recommendation_parser.py extracts verdict → saves to recommendations table
        │
        ▼ (every Monday, APScheduler)
check_recommendation_outcomes()
  • Fetches current price for each rec older than 7 days
  • Marks outcome: correct / incorrect / neutral
  • Updates linda_accuracy_score in pinned_facts
        │
        ▼ (every 1st of month, APScheduler)
generate_learning_note()
  • Sends incorrect recs to Gemini Flash Lite
  • Gets 3 actionable lessons
  • Saves to linda_learning_notes
        │
        ▼ (next agent call, any context)
smart_context() Tier 0
  • Injects: "Accuracy: 65% | BUY: 7/10 | Lesson: avoid buying L1s during BTC consolidation"
  • Linda reads this before every response
```

---

## Scheduled Jobs (APScheduler)

| Job | Schedule | Function |
|-----|----------|---------|
| Net worth snapshot | 07:30 UTC daily | `record_daily_networth_all_users()` |
| Daily trade P&L update | 08:00 UTC daily | `daily_trade_update_all_users()` |
| Morning briefing | 09:00 UTC daily | `morning_briefing_all_users()` |
| Hourly pre-scan (free) | Every 1 hour | `hourly_pre_scan_all_users()` |
| Full market scan (safety net) | Every 4 hours | `market_scan_all_users()` |
| Weekly outcome check | Monday 09:00 UTC | `weekly_check_outcomes_all_users()` |
| Monthly learning | 1st of month 10:00 UTC | `monthly_generate_learning_all_users()` |

---

## On-Demand Triggers via Telegram

You can trigger scans and briefings directly from chat:

**Market scan keywords:** "trade scan", "market scan", "scan the market", "conduct a scan", "run a scan", "quick scan", "do a scan", "autonomous scan", "scan now", "check the market", "check market"

**Briefing keywords:** "trade briefing", "morning briefing", "daily briefing", "give me a briefing", "run a briefing", "portfolio briefing", "daily report", "run the briefing", "get briefing", "daily scan", "today's briefing"

Linda sends "Running..." first, then the full result.
