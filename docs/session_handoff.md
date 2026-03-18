# Linda Session Handoff — 2026-03-18

This document captures all work done in the previous session and what remains to be done.
Pick up from here without needing to re-read the full transcript.

---

## What Was Done This Session

### 1. Fixed: Classifier Called During Every Autonomous Scan (Token Waste)
**File:** `services/agent.py` — `build_agent()` lines ~897–918

**Problem:** `classify_intent()` (Gemini Lite API call) was being called on EVERY `build_agent()` invocation, even when `force_intents=[]` was passed (autonomous scans). The result was immediately thrown away and overridden by `force_intents`. This was billing one Gemini Lite call per scan step — and scans have 4–8 steps, so each full scan wasted 4–8 classifier calls.

**Fix:** Restructured the intent classification block from:
```python
# BAD: always calls classifier, then overrides
else:
    intents = classify_intent(...)  # always called
if force_intents is not None:
    intents = force_intents          # then immediately thrown away
```
To:
```python
# GOOD: elif chain skips classifier entirely when force_intents provided
elif force_intents is not None:
    intents = force_intents
    selected_model = MODEL_STANDARD  # overridden by force_model below
    log.info("[ROUTER] force_intents=%s (classifier skipped)", ...)
else:
    intents = classify_intent(...)   # only called for conversational messages
```

---

### 2. Fixed: Duplicate Market Scan Runs (Root Cause of 403 Token Limit)
**File:** `services/autonomous_scanner.py` — top of file + `market_scan()`

**Problem:** At hourly boundaries (e.g., 04:00, 08:00 etc.), both the **hourly pre-scan** AND the **4h safety net** fire simultaneously. When hourly pre-scan finds signals, it calls `market_scan()`. The 4h job ALSO calls `market_scan()` at the same moment. Result: two full Sonnet scans run in parallel.

OpenRouter CSV confirmed this: identical prompt token counts (e.g., `10,286 → 200` appearing twice, `9,449 → 61` appearing twice) at the same timestamp. Two scans × ~4 Sonnet steps each = 8 Sonnet calls when 4 was correct.

**Fix:** Added module-level dedup guard:
```python
_last_market_scan: dict[str, datetime] = {}
_scan_lock = threading.Lock()
_MIN_SCAN_INTERVAL_MINUTES = 30
```
At the top of `market_scan()`, checks if last scan for this user was < 30 min ago — if yes, returns immediately with `{"skipped": True}`.

---

### 3. Fixed: Morning Briefing Analyzing Wrong Coins
**File:** `services/autonomous_scanner.py` — `morning_briefing()` prompt

**Problem:** Morning briefing prompt told Linda to call `get_crypto_history` for every coin in `WATCHLIST = ["BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "AVAX", "LINK"]`. It then labeled all those results "Holdings Checklist". So even though Yaseen only holds BTC, ADA, LINK, BNB — the briefing showed ETH, SOL, XRP, AVAX as "holdings".

**Fix:** Rewrote the morning briefing prompt to:
1. Explicitly call `get_binance_portfolio` FIRST, use those symbols for Holdings section
2. Use `get_multiple_crypto_history('<held_symbols>', days=14)` — batch call for held coins ONLY
3. Watchlist labeled clearly as "for opportunity scan only — not holdings"
4. Added hard CRITICAL line: "Do NOT analyze ETH, SOL, XRP, AVAX as 'holdings' unless get_binance_portfolio returned them"
5. Also added Fear & Greed index into the briefing context (was missing)

---

### 4. Unified: PORTFOLIO_ANALYSIS_MODULE with Autonomous Scan Logic
**File:** `services/prompt_modules.py` — `PORTFOLIO_ANALYSIS_MODULE`

**Problem:** Conversational "analyze my portfolio" used different (older) tools and logic than the autonomous scan — no MACD check, individual `get_crypto_history` per coin instead of batch, no rotation check, no ATR reference.

**Fix:** Updated `PORTFOLIO_ANALYSIS_MODULE` to:
- `get_multiple_crypto_history` batch call for ALL held coins in ONE call (was: loop)
- Added `check_rotation_opportunities()` step (Step 4)
- MACD histogram analysis in Technical Analysis section
- Volume ratio interpretation (0.7–1.5 normal, >1.5 breakout, <0.7 weak)
- MA20 signal usage (>15% above = overextended = avoid adding)
- Output format now shows MACD column next to RSI
- ATR note: call `get_asset_volatility` when recommending a buy to get stop-loss %

---

## Confirmed Done (From Previous Session — Yaseen confirmed these are complete)
- Flask startup verification ✅
- groq_vision.py migration to OpenRouter ✅
- Self-learning loop wire-up (save_recommendation called after each response) ✅

---

## Pending Tasks

### P1 — Monitor Token Usage After Today's Fixes
The three root causes of the 403 key limit exceeded were:
1. Duplicate simultaneous scans (2× Sonnet calls) → Fixed by dedup guard
2. Classifier called during every scan step → Fixed by force_intents elif
3. Each ReAct loop step = one Sonnet API call (this is NORMAL and expected — not a bug)

**Expected result:** Each scan should now cost ~4 Sonnet calls instead of 8. Check OpenRouter dashboard after the next scan cycle.

### P2 — CoinGecko Rate Limiting (429 errors)
Logs show CoinGecko returning 429 (rate limit) → fallback to Binance klines for AVAX and LINK.
This is intermittent and the Binance fallback is working, but long-term fix would be:
- Add a CoinGecko response cache (TTL = 5 minutes) to avoid hammering the free tier
- `services/crypto_prices.py` is the file to modify

### P3 — Self-Learning Loop Data Verification
`save_recommendation()` is now called after each response (confirmed by Yaseen). Verify:
```bash
python -c "
from services.memory import _connect
conn = _connect()
rows = conn.execute('SELECT * FROM recommendations ORDER BY created_at DESC LIMIT 5').fetchall()
for r in rows: print(dict(r))
"
```
Should show rows being saved. If empty, the recommendation parser may not be extracting BUY/SELL/HOLD verdicts correctly.

---

## Key Architecture Reminders

### Why Multiple Sonnet Calls Per Scan is NORMAL
LangGraph ReAct loop: each time the agent calls a tool → LangGraph calls the LLM again with the tool result. One full market scan with 4 tool calls = 4–5 Sonnet API calls. This is expected. The bug was TWO scans running simultaneously → 8–10 calls.

### Scan Architecture
```
Every 1h: hourly_pre_scan()
  → Pure Python RSI check, no LLM
  → If signal found: calls market_scan() (Claude Sonnet, ~4-5 API calls)
  → Dedup guard: skips if market_scan ran < 30 min ago

Every 4h: market_scan_all_users()
  → Calls market_scan() (safety net)
  → Dedup guard prevents duplicate if hourly just ran

Every day 09:00 UTC: morning_briefing()
  → Gemini 2.5 Flash (reporting model, cheaper)
  → Now correctly shows only held coins in Holdings section
```

### Model Usage Per Call Type
| Trigger | Model | Approx API Calls |
|---------|-------|-----------------|
| Autonomous market scan | Claude Sonnet 4.6 | 4–5 per scan |
| Morning briefing | Gemini 2.5 Flash | 3–4 per briefing |
| Conversational query | Depends on intent | 2–4 |
| Intent classifier | Gemini 2.5 Flash Lite | 1 (now skipped for scans) |

### Key Files
| File | Role |
|------|------|
| `services/agent.py` | LangGraph agent, all tools, SYSTEM_PROMPT, model routing |
| `services/autonomous_scanner.py` | market_scan(), morning_briefing(), hourly_pre_scan() |
| `services/memory.py` | SQLite DB, smart_context(), save_recommendation() |
| `services/classifier.py` | Intent classification (Gemini Lite, now skipped for scans) |
| `services/prompt_modules.py` | Per-intent prompt text — PORTFOLIO_ANALYSIS_MODULE updated |
| `services/groq_vision.py` | Screenshot analysis (migrated to OpenRouter this session) |
| `config.py` | Model roster, TOKEN_BUDGETS, INTENT_TO_MODEL |
| `app.py` | Flask webhook, APScheduler jobs |

### Simulation Mode
`SIMULATION_MODE=True` in `.env` → all execute_buy/sell hit `sim_portfolio.py` instead of real Binance. Linda doesn't know the difference. Real prices, fake portfolio.

### Model Roster (OpenRouter)
- Heavy: `qwen/qwen3-235b-a22b-thinking-2507`
- Standard: `google/gemini-2.5-flash`
- Lite: `google/gemini-2.5-flash-lite`
- Trading (scan): `anthropic/claude-sonnet-4-6`
- Vision: `google/gemini-2.5-flash` (migrated from Groq/llama-4-scout)

### WATCHLIST vs Holdings
`WATCHLIST = ["BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "AVAX", "LINK"]`
Yaseen's actual holdings (as of last known state): BTC, ADA, LINK, BNB + USDT
The morning briefing fix ensures these are NOT confused anymore.

---

## Verification Commands
```bash
# Import check
python -c "from services.agent import handle_text_message; print('OK')"
python -c "from services.autonomous_scanner import market_scan; print('OK')"

# Check recommendations table has data
python -c "
from services.memory import _connect
conn = _connect()
rows = conn.execute('SELECT symbol, action, created_at FROM recommendations ORDER BY created_at DESC LIMIT 5').fetchall()
print([dict(r) for r in rows])
"

# Verify dedup guard works (second call should return skipped=True immediately)
python -c "
from services.autonomous_scanner import _last_market_scan
from datetime import datetime, timezone
_last_market_scan['test_user'] = datetime.now(timezone.utc)
from services.autonomous_scanner import market_scan
result = market_scan('test_user')
print('skipped:', result.get('skipped'))  # should print: skipped: True
"
```
