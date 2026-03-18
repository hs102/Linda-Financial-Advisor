# Linda — User Prompts Guide

What you can ask Linda and how to phrase it for best results.

---

## Quick Commands (Keyword Shortcuts)

These bypass the normal LLM pipeline and trigger dedicated functions directly:

| Phrase | What it does |
|--------|-------------|
| `trade scan` / `market scan` / `scan now` / `check the market` | Runs a full autonomous market scan — checks all holdings + watchlist for buy/sell signals |
| `morning briefing` / `daily briefing` / `daily report` | Generates a full daily portfolio + market summary |

---

## Price Checks

Simple, fast responses (Standard model).

```
What's the price of BTC?
How much is ETH right now?
Price of SOL
XRP price
What's shiba at?
```

---

## Portfolio & Balance

Shows your current holdings, total value, and net worth.

```
What's my balance?
Show my portfolio
How much do I have?
What's my net worth?
Total assets
My crypto values
Binance balance
How much is my portfolio worth?
```

---

## Portfolio Analysis

Deep analysis using the heavy reasoning model. Takes longer but gives thorough insights.

```
Analyze my portfolio
Full portfolio review
What should I do with my holdings?
Review everything
Give me an action plan
How is my portfolio doing?
```

---

## Trade Entry (Should I Buy?)

Triggers full pre-entry checklist: Halal → RSI → MACD → volume → trend → ATR stop → R:R → rotation check → risk status.

```
Should I buy ETH?
Is BTC a good buy right now?
Good time to get SOL?
Analyze XRP for entry
Is ADA worth buying?
Should I enter AVAX?
```

---

## Trade Exit (Should I Sell?)

Checks current P&L, trend direction, and whether to hold or exit.

```
Should I sell my BTC?
Is it time to exit ETH?
Should I take profits on SOL?
Close my XRP position?
```

---

## Trade Logging

Tell Linda about manual trades you made outside the bot.

```
I just bought 0.5 ETH at $3200
Log a trade: bought 100 XRP at $0.55
I sold my SOL at $180
Record that I purchased 0.001 BTC at $68000
```

---

## Trade Tracking

Check how your active (auto-tracked) trades are performing.

```
How are my trades doing?
Show my trade report
Trade tracker
How's my BTC trade?
What's the P&L on my open positions?
```

---

## Price Forecasts

Heavy model analysis of where a coin might go. Uses technical indicators + market context.

```
Where will BTC be in a week?
ETH price prediction
What's the outlook for SOL?
Price forecast for XRP
```

---

## News & Research

```
Any news on ETH?
What's happening in crypto?
Latest BTC news
What's going on with Solana?
```

For deeper web research:

```
Search for latest SEC crypto regulations
Look up Ethereum ETF approval status
Research halal crypto coins
```

---

## Risk Assessment

Check Linda's current risk status — open positions, daily P&L, loss streaks.

```
What's my risk status?
Am I overexposed?
How many positions do I have open?
Check risk limits
```

---

## Show Linda's Reasoning

See why Linda made a specific recommendation or decision.

```
Why did you recommend buying ETH?
Show your reasoning
How did you decide on that trade?
What was your analysis?
```

---

## Screenshot Analysis

Send a **screenshot image** of your portfolio (from Binance app, Trading 212, etc.) and Linda will extract your holdings and analyze them.

Just send the image directly in the chat — no text needed.

---

## Portfolio Rotation

Ask Linda to compare what you're holding against the watchlist and find better opportunities.

```
Should I rotate any of my positions?
Is there a better coin to hold than SOL right now?
Should I swap ETH for something more undervalued?
Check if I should rotate anything
```

Linda will compare RSI + MACD for your held coins against the watchlist and suggest e.g. "Sell ETH (RSI=74, MACD bearish) → Buy ADA (RSI=28, MACD bullish)".

---

## General Questions

Linda can answer general finance and crypto questions.

```
What is RSI?
What is MACD?
What is ATR and why does it matter for stops?
Explain dollar cost averaging
What does halal investing mean?
What's the fear and greed index?
How does stop-loss work?
What is portfolio rotation?
```

---

## What Happens Automatically

You don't need to ask for these — they run on their own:

| Schedule | What | Details |
|----------|------|---------|
| Every hour | RSI pre-scan | Free (no LLM cost) — checks RSI on all watchlist coins, triggers full scan if signal found |
| Every 4 hours | Full market scan | Claude Sonnet analyzes all holdings + watchlist, executes trades if criteria met |
| 09:00 UTC daily | Morning briefing | Full market + portfolio summary sent to Telegram |
| 07:30 UTC daily | Net worth snapshot | Records portfolio value for tracking over time |
| 08:00 UTC daily | Trade P&L update | Updates profit/loss on all open tracked trades |
| Monday 09:00 UTC | Outcome check | Evaluates if past BUY/SELL recommendations were correct |
| 1st of month | Learning notes | Generates lessons from incorrect predictions, updates accuracy score |

---

## Tips

- **Be specific with symbols** — "Should I buy ETH?" works better than "Should I buy something?"
- **One question at a time** gives better results than multi-part questions
- **Scan keywords** are instant triggers — Linda won't try to have a conversation, she'll immediately run the scan
- **Linda learns over time** — her accuracy score and lessons are injected into every analysis she does
- **All trades have stop-losses** — every autonomous buy auto-places a 5% stop-loss
- **Risk limits are hard-coded** — Linda cannot override them even if she wants to (max 20% in one asset, max 5 open positions, pause after 3 consecutive losses)
