# Linda Financial Advisor — Trading Glossary

All technical terms used inside Linda's code, prompts, and logs — explained in plain language.

---

## Technical Indicators

### RSI (Relative Strength Index)
A momentum oscillator that measures how overbought or oversold an asset is, on a scale of 0–100.

- **RSI < 30** — Oversold. The asset has dropped too fast and may bounce. Linda's BEAR regime buy threshold.
- **RSI < 35** — Oversold (NEUTRAL regime threshold). Linda's standard buy gate.
- **RSI < 38** — Oversold (BULL regime threshold). Slightly relaxed during bull markets.
- **RSI 30–50** — Neutral. Hold existing positions, no strong signal.
- **RSI 50–70** — Healthy momentum. Asset is rising steadily.
- **RSI > 70** — Overbought. Asset may have risen too fast; Linda considers partial exits.
- **RSI > 75** — Strongly overbought. Combined with bearish MACD = hard sell signal.

**In Linda:** RSI is calculated over 14 days (RSI-14). It is the primary buy gate — no trade happens without checking RSI first.

---

### MACD (Moving Average Convergence Divergence)
A trend-following momentum indicator that shows the relationship between two moving averages of price.

- **MACD Line** — 12-day EMA minus 26-day EMA.
- **Signal Line** — 9-day EMA of the MACD Line.
- **MACD Histogram** — MACD Line minus Signal Line. This is what Linda uses.

**What Linda looks for:**
- **Histogram > 0** — Bullish momentum. Price is accelerating upward. Required for any buy.
- **Histogram < 0** — Bearish momentum. Linda skips buys and considers sells.
- **Bullish crossover** — Histogram crosses from negative to positive. Strongest buy signal (+2 confidence points).
- **Bearish crossover** — Histogram crosses from positive to negative. Linda exits at least 50%.

**Why it matters:** RSI alone generates false signals. MACD confirmation filters out "oversold traps" — coins that look cheap but keep falling.

---

### ATR (Average True Range)
Measures how much an asset's price moves in a single day on average, over the last 14 days.

- Expressed as a dollar amount and a percentage of current price.
- BTC ATR ≈ 2% → moves about $2,000 per day on a $100k BTC.
- SOL ATR ≈ 6% → moves about 6% per day.

**How Linda uses it:**
- Stop-loss distance = **2.0 × ATR** (updated from 1.5× after strategy review).
- BTC stop ≈ 4% below entry | SOL stop ≈ 12% below entry.
- Different multiplier per coin = smarter stops that don't get hit by normal daily noise.

**ATR Multiplier:** The factor applied to ATR to get stop distance. Linda uses 2.0×.

---

### MA20 (20-Day Moving Average)
The average closing price over the last 20 days. Represents medium-term trend.

- **Price > MA20 by >15%** — Overextended. Asset has run too far, too fast. Linda waits for a pullback.
- **Price near or below MA20** — Healthy entry zone.

---

### MA50 / MA200 (50-Day and 200-Day Moving Averages)
Long-term trend indicators used for market regime detection.

- **Golden Cross** — MA50 crosses above MA200. Signals start of a bull market.
- **Death Cross** — MA50 crosses below MA200. Signals start of a bear market.

**In Linda:** BTC's MA50 vs MA200 determines the overall market regime (BULL / BEAR / NEUTRAL), which adjusts all of Linda's thresholds.

---

### Volume Ratio
Current 24-hour trading volume divided by the 20-day average volume.

- **≥ 1.5** — High volume. Strong confirmation of price move.
- **≥ 0.8** — Normal. Linda proceeds.
- **< 0.7** — Volume drying up. Lack of conviction. Linda skips.

---

## Price Levels & Trade Exits

### TP1 (Take-Profit Level 1)
The first profit target. When reached, Linda sells 50% of the position to lock in gains.

- **Current value:** +15% from entry price.
- Example: Bought BTC at $80,000. TP1 fires at $92,000. Sell half.

### TP2 (Take-Profit Level 2)
Previously a fixed second target (+25%). After strategy optimization, TP2 is now a **hard backstop** at +32%. The remaining 50% position is managed by a trailing stop instead.

- **Current value:** +32% from entry (backstop only — trailing stop should fire first).

### Trailing Stop
A stop-loss that moves upward as the price rises, locking in progressively more profit.

- Set at: **current price − (2 × ATR)**
- As price rises, the stop rises with it. If price falls back to the stop, Linda exits.
- After TP1 fires, Linda trails the remaining 50% instead of targeting a fixed TP2.
- Example: BTC at $95,000. ATR = $2,000. Stop = $91,000. BTC rises to $100,000. Stop moves to $96,000.

### Stop-Loss
A hard floor below entry price. If the price falls to this level, Linda exits the entire position immediately.

- **Current value:** −5% from entry (rule-based, fires without LLM).
- Calculated as: entry price − (2 × ATR). ATR-based to match each coin's volatility.

---

## Market Sentiment

### Fear & Greed Index (FGI)
A 0–100 score measuring overall crypto market sentiment, published daily by alternative.me.

| Score | Label | Linda's Response |
|-------|-------|-----------------|
| 0–24 | Extreme Fear | PREMIUM ENTRY. RSI relaxed to <45 (BTC/ETH). 1.5× position size for BTC/ETH. |
| 25–49 | Fear | Standard criteria apply. |
| 50–74 | Greed | Tighten bar. RSI < 30 + MACD bullish crossover required. |
| 75–100 | Extreme Greed | HARD GATE. No new buys. Market overheated. |

**Why it matters:** FGI < 25 historically gives +40% average return over the next 90 days. FGI > 75 is associated with market tops.

### FGI 1.5× (Extreme Fear Position Boost)
When FGI < 25, Linda uses 1.5× the normal base position size for BTC and ETH only.

- Normal base: $20 → becomes $30 in Extreme Fear.
- Applies only to BTC and ETH (major assets that reliably recover).
- Still subject to 20% portfolio cap and all other risk limits.
- Small-caps excluded — they can continue falling while majors recover.

---

## Market Regimes

### BULL Regime
BTC MA50 > MA200 (Golden Cross). Overall market trend is up.

- Linda's RSI buy threshold: **< 38** (slightly relaxed).
- Score threshold: **≥ 4** for safe coins, **≥ 5** for alts.
- Position size: full adaptive amount.

### BEAR Regime
BTC MA50 < MA200 (Death Cross). Overall market trend is down.

- Linda's RSI buy threshold: **< 28** (tight — only deeply oversold entries).
- Score threshold: **≥ 6** for safe coins, **≥ 7** for alts.
- Position size: **−30%** from normal adaptive amount.
- Confirmed current regime (March 2026): MA50 $69,871 < MA200 $93,016 = BEAR.

### NEUTRAL Regime
MA50 and MA200 are close together with no clear cross. Standard thresholds apply.

---

## Position Sizing

### Adaptive Kelly Sizing
Linda calculates position size based on her historical BUY accuracy, not a fixed dollar amount.

- Formula: Kelly fraction × portfolio value, capped at $50.
- Higher accuracy → larger trades (more confident).
- Lower accuracy → smaller trades (more conservative).

### Confidence Multiplier (RSI-based)
When Linda calls `execute_buy`, she passes the current RSI value. The system automatically adjusts position size:

- RSI < 25: +50% (maximum conviction — deeply oversold).
- RSI < 30: +25%.
- RSI < 35: unchanged.
- RSI > 35: −25%.

---

## Risk Controls

### R:R Ratio (Risk-to-Reward Ratio)
The ratio of potential profit to potential loss.

- Formula: (target price − entry) / (entry − stop-loss price).
- Linda requires minimum **1:2** — risk $1 to potentially gain $2.
- Example: Entry $100, stop $95 (risk $5), target $115 (gain $15) = 1:3 R:R ✅.

### Consecutive Loss Pause
After 3 losing trades in a row, Linda pauses all new buys for 24 hours. Prevents overtrading during losing streaks.

### Daily Drawdown Limit
If Yaseen's portfolio drops more than 10% in a single day, Linda blocks all new buys for the rest of that day.

### Max Open Positions
Linda holds no more than 5 concurrent active trades.

### Stop-Loss Cooldown
After a stop-loss fires on a coin, Linda will not buy that same coin again for 24 hours.

---

## Trade Lifecycle Terms

### TRADE_ENTRY / Trade Entry
The process of deciding whether to buy a new position. Linda's 12-step checklist runs before every entry.

### TRADE_EXIT / Trade Exit
The process of deciding when and how much to sell. Linda evaluates RSI, MACD, P&L, and ATR trailing stops.

### TRADE_LOG
Telling Linda you manually bought something and want her to track it. Creates a new entry in the tracked trades database.

### TRADE_TRACKER
Asking Linda for the status of an existing tracked trade — current P&L, RSI, whether to hold or exit.

### Tracked Trade
A record in the database of an open position: entry price, quantity, entry date, target weeks.

### Complete Trade
Closing a tracked trade in the database after a sell executes. Records exit price and reason.

### Partial Sell (pct=0.5)
Selling 50% of a position (TP1). The tracked trade stays active with the remaining 50%, with quantity and entry value updated.

---

## Scoring & Analysis

### Confidence Score (12-step checklist)
Before entering a trade, Linda tallies points from each of the 12 checklist steps:

| Points | Criteria |
|--------|----------|
| +1 | F&G ≤ 74 |
| +1 | Halal confirmed |
| +1 | RSI below threshold |
| +1 | MACD histogram > 0 |
| +2 | MACD bullish crossover (extra point — strongest signal) |
| +1 | Volume ratio ≥ 0.8 |
| +1 | 7-day trend positive |
| +1 | 30-day trend > −15% |
| +1 | Price not overextended vs MA20 |
| +1 | R:R ≥ 2.0 |
| +1 | Risk gate passed |
| Max: 12 pts |

- **≥ 6 points required to trade** (≥ 55% confidence).
- **< 6 points = WAIT** (Linda explains exactly which signals are missing).

### Debate (Bull vs Bear)
Before every buy, Linda runs two independent AI analysts:

- **Bull analyst:** Argues the strongest possible case for buying.
- **Bear analyst:** Argues the strongest possible case against buying.
- Linda synthesizes both and lets the strongest argument win.
- If Bear prevails → **SKIP**, even if RSI and MACD look good.

### Scan Score (Autonomous Scanner)
The point system used in the autonomous scanner to rank coins as buy candidates:

| Points | Criteria |
|--------|----------|
| +2 | RSI below regime threshold (oversold) |
| +2 | MACD histogram > 0 (bullish) |
| +1 | 7-day trend positive |
| +1 | 30-day trend > −20% |
| +1 | Volume ratio ≥ 0.8 |
| +1 | Positive news catalyst |
| +2 | Fear & Greed < 25 (Extreme Fear bonus) |
| +1 | Safe coin bonus (BTC/ETH/SOL/XRP) |

- **BULL regime threshold:** ≥ 4 (safe coins), ≥ 5 (alts).
- **NEUTRAL threshold:** ≥ 5 (safe coins), ≥ 6 (alts).
- **BEAR regime threshold:** ≥ 6 (safe coins), ≥ 7 (alts).

---

## Rug Risk Terms

### Rug Pull
A scam where token creators drain liquidity or dump their concentrated holdings, crashing the price to near zero. Most common with small-cap or newly launched tokens.

### Holder Concentration
The percentage of a token's total supply held by the top 10 wallets. High concentration = few entities can crash the price by selling simultaneously.

- **Top 10 > 60%** — HIGH RUG RISK. Linda hard-skips. Three wallets could own more than half the supply and coordinate a dump.
- **Top 10 40–60%** — ELEVATED RUG RISK. Linda may proceed but halves position size. Treat as speculative.
- **Top 10 < 40%** — SAFE. Supply is reasonably distributed.

**In Linda:** `check_rug_risk(symbol)` calls the Binance Web3 API (free, no key required) to fetch the top-10 holder percentage for any non-major coin. Fires automatically at Step 1.5 of the pre-entry checklist — after Halal check, before RSI.

**Exempt coins:** BTC, ETH, SOL, XRP, BNB, ADA, DOT, AVAX, MATIC, LINK — these are established major assets on Binance Spot with no meaningful holder concentration risk.

### Binance Web3 Trending
A secondary discovery signal pulled from Binance's own token leaderboard (BSC chain, 24h period). Used in the morning briefing to flag tokens with high inflow and trader activity that may be worth watching. Not a buy trigger — it feeds the watchlist discovery section only.

---

## Rotation Terms

### Rotation
Selling a held coin and using the freed capital to buy a better-positioned coin.

### Sell Score
How strongly a held coin signals it should be sold (RSI overbought, MACD bearish, profit locked).

### Buy Score
How strongly a watchlist coin signals it should be bought (RSI oversold, MACD bullish, strong fundamentals).

### Partial Rotation
Selling 50% of a held position and deploying that capital into a new coin. Used when the sell signal is moderate.

### Full Rotation
Selling 100% of a held position. Used when sell signal is strong (sell_score ≥ 3 for standard coins, ≥ 4 for BTC/ETH).

---

## Halal Compliance Terms

### Halal
Permissible under Islamic law. Assets whose business does not involve interest (riba), gambling, alcohol, weapons, tobacco, or conventional banking.

### Haram
Forbidden. Assets that derive income from prohibited activities. Linda immediately aborts any trade on a Haram asset.

### Questionable
Asset has some permissible and some questionable aspects. Linda flags it and proceeds with caution.

### Riba
Arabic for interest/usury. Earning or paying interest is forbidden in Islamic finance. This is why Linda avoids conventional banks, bonds, and yield-bearing DeFi products.

### AAOIFI Standards
The Accounting and Auditing Organization for Islamic Financial Institutions. Bahrain-based standard-setter for Islamic finance compliance rules (the standard Yaseen follows).

---

## System Terms

### SIMULATION_MODE
When True, all trades go to a fake portfolio with real prices — no real money moves. When False (current state), Linda trades real Binance funds.

### Autonomous Scan
The background process that runs every 1–4 hours, analyzes the market, and executes trades without Yaseen needing to ask. Pre-authorized by Yaseen.

### Hourly Pre-Scan
A free, zero-cost RSI check that runs every hour. If any coin is oversold/overbought, it triggers a full Claude Sonnet scan. Otherwise runs silently.

### Morning Briefing
Daily summary at 09:00 UTC (12:00 Bahrain). Portfolio status, holdings checklist, entry opportunities, news, and trades executed.

### Evening Briefing
Daily end-of-day check at 17:00 UTC (20:00 Bahrain). Today's P&L and 7-day portfolio chart. No LLM cost — pure data.

### OCO Order (One-Cancels-the-Other)
A pair of orders placed simultaneously on Binance: one take-profit order and one trailing stop-loss. When one executes, the other is automatically cancelled.

### Token Budget
The maximum number of output tokens the LLM is allowed to use per response. Linda uses different budgets per model tier to control cost.

### Smart Context
The dynamic memory injected at the start of every Linda response. Contains: accuracy score, pinned facts, recent conversation history, and relevant past recommendations.
