# Linda Session Handoff — 2026-03-20

This document captures all work done in the previous sessions. Pick up from here.

---

## What Was Done This Session (2026-03-19)

### Feature Expansion Patch — 10 New Features Implemented

All 10 features from the approved plan were implemented and verified. Summary below:

#### Feature 9 — Halal Verdict Cache
- `services/memory.py`: `halal_cache` table added to `init_db()`, seeded with 22 verdicts at startup
- `services/memory.py`: `get_halal_cache()` + `save_halal_cache()` added
- `services/halal_checker.py`: cache lookup before fallback for unknown coins/stocks
- **Impact:** Eliminates redundant lookups for BTC/ETH/SOL etc. on every trade scan

#### Feature 1 — Volatility Regime Filter (BTC 50/200 MA)
- `services/crypto_prices.py`: `get_btc_regime()` — fetches 210 days BTC klines, computes MA50/MA200
- `services/risk_manager.py`: `_get_market_regime()` with 4h cache; regime added to `get_risk_status()`
- `services/autonomous_scanner.py`: regime context injected into scan prompt
- `services/prompt_modules.py`: Step 0 added to TRADE_ENTRY_MODULE
- **Current state:** BEAR regime (Death Cross active as of 2026-03-19 — BTC 50MA ~$70K < 200MA ~$93K)

#### Feature 4 — Debate Facilitator Node
- `services/debate.py`: `_run_facilitator()` added — Gemini Flash Lite at temp=0, 120 tokens
- Returns committed 2-sentence verdict prepended to debate output
- **Impact:** Prevents Sonnet from silently discounting the debate conclusions

#### Feature 6 — Structured JSON Trade Output
- `services/prompt_modules.py`: `<LINDA_DECISION>` block added to TRADE_ENTRY_MODULE output format
- `services/recommendation_parser.py`: `_extract_json_decision()` + fallback to regex

#### Feature 5 — Conviction Multiplier
- `services/agent.py` `_execute_buy()`: RSI-based multiplier on Kelly output
  - RSI < 25: ×1.5 | RSI < 30: ×1.25 | RSI < 35: ×1.0 | RSI ≥ 35: ×0.75
  - Hard cap: never exceeds 20% of portfolio

#### Feature 7 — Portfolio Correlation Check
- `services/crypto_prices.py`: `get_price_correlation(symbol_a, symbol_b, days=30)` — pure Python Pearson
- `services/agent.py`: `_check_portfolio_correlation()` closure + registered as tool
- `services/prompt_modules.py`: added to Step 11

#### Feature 8 — LunarCrush Social Sentiment
- `services/social_sentiment.py`: NEW FILE — `get_social_sentiment()` with 2h cache, graceful degradation
- `config.py`: `LUNARCRUSH_API_KEY` added
- `services/agent.py`: registered as tool `get_social_sentiment`
- `services/prompt_modules.py`: Step 2.5 added (confidence ±1 based on sentiment)
- **Setup required:** Add `LUNARCRUSH_API_KEY=...` to `.env` (free key at lunarcrush.com/developers)

#### Feature 2 — Trailing Stop-Loss
- `services/binance_trading.py`: `place_stop_loss_order()` now accepts `use_trailing=True`
  - Uses `trailingDelta` in basis points (e.g. 7.91% → 791bps), clamped to Binance limits (10–3000)
- `services/agent.py` `_execute_buy()`: passes `use_trailing=True` automatically

#### Feature 3 — OCO Orders
- `services/binance_trading.py`: `place_oco_order()` extended with `trailing_delta` param
- `services/binance_trading.py`: `cancel_order_list()` added (DELETE `/api/v3/orderList`)
- `services/memory.py`: `oco_order_list_id` column added to `tracked_trades`
- `services/agent.py` `_execute_buy()`: OCO placed after every real buy (TP at +15% + trailing stop)
- `services/agent.py` `_execute_sell()`: cancels OCO list if `oco_order_list_id` present

#### Feature 10 — Dashboard: Equity Curve + P&L Attribution
- `services/dashboard_api.py`: `get_equity_curve()` + `get_pnl_attribution()` added
- `app.py`: `/dashboard/api/equity` + `/dashboard/api/pnl-attribution` routes added
- `templates/dashboard/index.html`: Equity curve card (purple, green/red segment coloring, drawdown overlay on y2) + P&L attribution horizontal bar chart (green/red by profit/loss)

#### Bug Fixed During Implementation
- `services/agent.py` line 932: closing `"""` of SYSTEM_PROMPT had been replaced with Unicode curly quotes (`\xe2\x80\x9c\xe2\x80\x9d\xe2\x80\x9d`) — Python couldn't parse the file at all. Fixed by replacing with straight ASCII `"""`.

---

## Session 2026-03-20 — What Changed

### Model Roster Optimisation
- **MODEL_HEAVY** switched to `xiaomi/mimo-v2-pro` (from Qwen3). Set via `MODEL_HEAVY_PROVIDER=mimo_pro` in `.env`. 67% cheaper than Sonnet, near-Opus quality (ClawBench 61.5 vs 66.3). Validated with test script (`tests/test_mimo_v2_pro.py`) — passed 6/6.
- **MODEL_SCAN** (new) = `moonshotai/kimi-k2.5` — autonomous scan Phase 2b only. 85% cheaper than Sonnet. Set via `MODEL_SCAN` in `.env`.
- **TOKEN_BUDGETS["heavy"]** raised to max_tokens=12000 (was 7000) to give MiMo-Pro room to think internally and still produce full output.

### Binance AI Skills — Rug Risk + Trending Discovery
- `services/binance_signals.py` — NEW: `check_token_rug_risk(symbol)` (Binance Web3 holder concentration) + `get_trending_tokens_binance(chain_id, limit)` (BSC trending tokens).
- `check_rug_risk` added to stateless tools (available in scans). HIGH (>60% top-10 holders) = hard skip.
- `get_binance_trending` added to conversational tools (morning briefing discovery).
- Morning briefing: pre-fetches BSC trending tokens in Python, injects top 5 into briefing prompt.

### Bug Fixes
- **MiMo-Pro truncated responses**: MiMo-V2-Pro uses internal thinking tokens. Without enough max_tokens, thinking ate the budget leaving nothing for output. Fixed by raising heavy budget to 12000.
- **Morning briefing false buy**: Holdings verdict template now explicitly says `HOLD or SELL — NEVER BUY`. Entry Opportunities RSI threshold tightened from `<40` to `<35`, added `Do NOT flag RSI > 55`.
- **Classifier gaps**: Added examples for "do your due diligence on X" → TRADE_ENTRY, "give me the briefing" → PORTFOLIO_ANALYSIS, "how are my open trades doing" → TRADE_TRACKER. Added classification rule to prevent SIMPLE_PRICE from capturing buy-intent queries.

### Pre-Entry Checklist (Step 1.5 — Rug Risk)
Added Step 1.5 between Halal check and RSI: `check_rug_risk(symbol)` for any non-major coin. Exempt: BTC, ETH, SOL, XRP, BNB, ADA, DOT, AVAX, MATIC, LINK.

---

## Pending Tasks

### P1 — Add LunarCrush API Key
Register free key at https://lunarcrush.com/developers and add to `.env`:
```
LUNARCRUSH_API_KEY=your_key_here
```
Without this, `get_social_sentiment()` returns `{"signal": "unavailable"}` (non-blocking — trades still proceed).

### P2 — CoinGecko Rate Limiting (429 errors)
Still present. Binance klines fallback works. Long-term fix: add 5-minute response cache in `services/crypto_prices.py`.

### P3 — Self-Learning Loop Verification
Check that recommendations table is accumulating:
```bash
python -c "
from services.memory import _connect
conn = _connect()
rows = conn.execute('SELECT symbol, action, created_at FROM recommendations ORDER BY created_at DESC LIMIT 5').fetchall()
print([dict(r) for r in rows])
"
```

### P4 — Monitor MiMo-Pro Quality
MiMo-V2-Pro is now live as MODEL_HEAVY. Monitor TRADE_ENTRY quality over the next week. Rollback command: set `MODEL_HEAVY_PROVIDER=sonnet` in `.env`.

---

## Verification Commands

```bash
# Import checks
python -c "from services.agent import handle_text_message; print('agent OK')"
python -c "from services.autonomous_scanner import market_scan, morning_briefing; print('scanner OK')"

# Regime filter
python -c "
from services.crypto_prices import get_btc_regime
r = get_btc_regime()
print('Regime:', r['regime'], '| 50MA:', round(r['ma50'],0), '| 200MA:', round(r['ma200'],0))
"

# Correlation
python -c "
from services.crypto_prices import get_price_correlation
c = get_price_correlation('ETH', 'BTC', days=30)
print('ETH-BTC 30d correlation:', round(c, 3))
"

# Halal cache
python -c "
from services.halal_checker import check_holding
r = check_holding('BTC', 'crypto')
print('BTC halal:', r.get('halal_status'))
"

# Dashboard API
python -c "
from services.dashboard_api import get_equity_curve, get_pnl_attribution
print('equity points:', len(get_equity_curve('telegram:1614638673', days=30)))
print('pnl symbols:', len(get_pnl_attribution('telegram:1614638673')))
"
```

---

## Architecture Notes

### New Tool Count
Agent now has 36 tools (was 34):
- `check_portfolio_correlation(symbol)` — correlation check before buys
- `get_social_sentiment(symbol)` — LunarCrush sentiment

### Bear Regime Flow
```
get_risk_status() → reads _get_market_regime() (4h cached)
→ injects market_regime into risk status return
→ TRADE_ENTRY Step 0 reads market_regime from get_risk_status()
→ If BEAR: RSI gate = <30, confidence threshold +1, position size ×0.70
```

### OCO Order Flow
```
execute_buy() real mode:
  → market_order() → get fill price
  → place_oco_order(take_profit=entry×1.15, trailing_delta=stop_loss_pct×100)
    → fallback: trailing stop-only if OCO fails
  → create_tracked_trade(oco_order_list_id=...)

execute_sell():
  → if oco_order_list_id: cancel_order_list()
  → else: cancel_order(stop_loss_order_id)
  → market sell
```

### Debate Flow
```
run_trade_debate(symbol):
  → bull_case (MODEL_STANDARD = Gemini 2.5 Flash, 160 words, parallel)
  → bear_case (MODEL_STANDARD = Gemini 2.5 Flash, 160 words, parallel)
  → _run_facilitator(bull, bear) → 2-sentence verdict (MODEL_LITE = Gemini Flash Lite, temp=0)
  → return "FACILITATOR VERDICT: ...\n\n## Bull:\n...\n\n## Bear:\n..."
  Output is injected into MODEL_HEAVY (MiMo-V2-Pro) context for final synthesis
```
