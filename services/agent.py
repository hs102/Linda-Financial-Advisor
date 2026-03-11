"""
LangChain / LangGraph agent — the brain of Linda.
Registers every service as a LangChain tool so the agent can decide
what to call and when.  Uses Gemini as the LLM backbone.

Compatible with LangChain 1.x / LangGraph 1.x.
"""

from __future__ import annotations

import json
import logging
import signal
from typing import Any
from functools import wraps

from langgraph.prebuilt import create_react_agent
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langchain_groq import ChatGroq

from config import (
    OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_MODEL, OPENROUTER_MODELS,
    GROQ_API_KEY, GROQ_MODEL,
)

# ── Model rotation state ──────────────────────────────────────
# Tracks which OpenRouter model to use next; auto-increments on 404/500
_model_idx: int = 0
_model_idx_lock = __import__('threading').Lock()

def _get_current_model() -> str:
    return OPENROUTER_MODELS[_model_idx % len(OPENROUTER_MODELS)]

def _rotate_model(failed_model: str) -> str:
    """Bump to next model if current one is still the failed one."""
    global _model_idx
    with _model_idx_lock:
        if OPENROUTER_MODELS[_model_idx % len(OPENROUTER_MODELS)] == failed_model:
            _model_idx += 1
        new_model = OPENROUTER_MODELS[_model_idx % len(OPENROUTER_MODELS)]
    log.warning("🔄 [LLM] Rotated from %s → %s", failed_model, new_model)
    return new_model
from services import (
    binance,
    trading212,
    crypto_prices,
    stock_prices,
    news_search,
    halal_checker,
    memory,
    groq_vision,
)
from utils.formatters import linda_sign

log = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════
#  LangChain Tools
# ═══════════════════════════════════════════════════════════════

@tool
def get_crypto_price(symbol: str) -> str:
    """
    Get the live price, 24h/7d/30d changes, and market cap for a
    cryptocurrency.  Use the ticker symbol (e.g. BTC, ETH, SOL).
    """
    info = crypto_prices.get_price(symbol)
    if not info:
        return f"Could not fetch price for {symbol}."
    return json.dumps(info, default=str)


@tool
def get_multiple_crypto_prices(symbols: str) -> str:
    """
    Get live prices for multiple cryptocurrencies at once.
    Pass a comma-separated string of symbols, e.g. "BTC,ETH,SOL".
    """
    sym_list = [s.strip() for s in symbols.split(",") if s.strip()]
    data = crypto_prices.get_prices_bulk(sym_list)
    return json.dumps(data, default=str)


@tool
def get_crypto_history(symbol: str, days: int = 30) -> str:
    """
    Get historical daily prices for a crypto over the last N days.
    Useful for trend analysis.
    """
    data = crypto_prices.get_historical_prices(symbol, days)
    if not data:
        return f"No historical data for {symbol}."
    # Return only first, last, min, max for brevity
    prices = [d["price"] for d in data]
    return json.dumps({
        "symbol": symbol.upper(),
        "days": days,
        "start_price": round(prices[0], 4),
        "end_price": round(prices[-1], 4),
        "min_price": round(min(prices), 4),
        "max_price": round(max(prices), 4),
        "change_pct": round((prices[-1] - prices[0]) / prices[0] * 100, 2) if prices[0] else 0,
    })


@tool
def get_stock_price_info(symbol: str) -> str:
    """
    Get the live stock price, sector, market cap, P/E ratio etc.
    for a stock ticker (e.g. AAPL, MSFT, TSLA).
    """
    info = stock_prices.get_stock_price(symbol)
    if not info:
        return f"Could not fetch data for {symbol}."
    return json.dumps(info, default=str)


@tool
def get_multiple_stock_prices(symbols: str) -> str:
    """
    Get live stock data for multiple tickers.
    Comma-separated, e.g. "AAPL,MSFT,TSLA".
    """
    sym_list = [s.strip() for s in symbols.split(",") if s.strip()]
    data = stock_prices.get_stock_prices_bulk(sym_list)
    return json.dumps(data, default=str)


@tool
def get_stock_trend(symbol: str) -> str:
    """
    Compute the 7-day, 30-day, and 90-day price change percentages
    for a stock ticker.
    """
    data = stock_prices.compute_trend(symbol)
    return json.dumps(data, default=str)


@tool
def search_financial_news(query: str) -> str:
    """
    Search for recent financial news articles about a topic, stock, or cryptocurrency.
    Returns article titles, scraped body snippets (actual content), links, and dates.
    IMPORTANT: Use the snippet content to ANALYSE and synthesise — do NOT just list headlines.
    Always give Yaseen a verdict and summary based on what the articles say.
    """
    articles = news_search.search_news(query, max_results=5)
    if not articles:
        return "No recent news found."
    lines = []
    for i, a in enumerate(articles, 1):
        lines.append(f"{i}. {a['title']}")
        if a.get("snippet"):
            lines.append(f"   Content: {a['snippet']}")
        if a.get("link"):
            from urllib.parse import urlparse
            domain = urlparse(a['link']).netloc.replace("www.", "")
            lines.append(f"   Source: {domain} — {a['link']}")
        if a.get("published"):
            lines.append(f"   Date: {a['published']}")
        lines.append("")
    return "\n".join(lines)


@tool
def check_halal_compliance(symbol: str, asset_type: str = "stock") -> str:
    """
    Check if a single asset (stock or crypto) is Halal-compliant.
    Returns the status (halal / haram / questionable) with reasoning
    and alternatives if needed.
    asset_type should be 'stock' or 'crypto'.
    """
    result = halal_checker.check_holding(symbol, asset_type)
    return json.dumps(result, default=str)


@tool
def check_portfolio_halal(holdings_json: str) -> str:
    """
    Check Halal compliance for an entire portfolio.
    Input: JSON string of holdings array, each with 'symbol' and 'asset_type'.
    """
    try:
        holdings = json.loads(holdings_json)
    except json.JSONDecodeError:
        return "Invalid JSON — please provide a valid holdings array."
    results = halal_checker.check_portfolio(holdings)
    return halal_checker.format_halal_report(results)


@tool
def get_user_past_recommendations(user_id: str) -> str:
    """
    Retrieve Linda's past recommendations for a user.
    Useful for referencing previous advice and tracking performance.
    """
    return memory.format_past_recommendations(user_id)


@tool
def get_user_portfolio_history(user_id: str) -> str:
    """
    Retrieve the user's past portfolio snapshots.
    Useful for comparing how the portfolio has changed over time.
    """
    history = memory.get_portfolio_history(user_id, limit=5)
    if not history:
        return "No portfolio history found for this user."
    return json.dumps(history, default=str)


@tool
def get_trending_crypto() -> str:
    """Get the top trending cryptocurrencies on CoinGecko right now."""
    data = crypto_prices.get_trending()
    if not data:
        return "Could not fetch trending data."
    return json.dumps(data, default=str)


@tool
def get_market_news_overview() -> str:
    """Get general financial market headlines for today with scraped content and source links.
    Use the article snippets to synthesise a market summary — do NOT just list headlines."""
    articles = news_search.search_news("financial markets today", max_results=5)
    if not articles:
        return "No market headlines found."
    lines = []
    for i, a in enumerate(articles, 1):
        lines.append(f"{i}. {a['title']}")
        if a.get("snippet"):
            lines.append(f"   Content: {a['snippet']}")
        if a.get("link"):
            from urllib.parse import urlparse
            domain = urlparse(a['link']).netloc.replace("www.", "")
            lines.append(f"   Source: {domain} — {a['link']}")
        if a.get("published"):
            lines.append(f"   Date: {a['published']}")
        lines.append("")
    return "\n".join(lines)


@tool
def get_binance_portfolio() -> str:
    """
    Fetch Yaseen's LIVE portfolio directly from his Binance account.
    Returns all holdings with real-time USD values, quantities, and prices.
    Call this IMMEDIATELY when Yaseen asks about his crypto portfolio, holdings,
    balance, net worth, or any of his Binance assets — do NOT wait for a screenshot.
    This data comes straight from Binance in real time. No arguments needed.
    """
    try:
        holdings = binance.get_account_balances()
        if not holdings:
            return "Binance account found but no holdings above $1 USD. The account may be empty."

        total_usd = sum(h["value_usd"] for h in holdings)

        return json.dumps({
            "source": "Binance Live (real-time)",
            "total_value_usd": round(total_usd, 2),
            "num_holdings": len(holdings),
            "holdings": holdings,
        }, default=str)
    except Exception as exc:
        log.error("Binance portfolio fetch failed: %s", exc)
        return f"Error fetching Binance portfolio: {exc}"


@tool
def get_binance_trade_history(symbol: str) -> str:
    """
    Get Yaseen's recent trade history for a specific asset on Binance.
    Pass the base asset symbol only — e.g. 'BTC', 'ETH', 'SOL', 'BNB'.
    Returns the last 10 buy/sell trades with prices, quantities, and timestamps.
    Use this to understand his entry/exit points and average cost basis.
    """
    try:
        trades = binance.get_trade_history(symbol, limit=10)
        if not trades:
            return f"No trade history found for {symbol.upper()} on Binance."
        return json.dumps(trades, default=str)
    except Exception as exc:
        log.error("Binance trade history fetch failed: %s", exc)
        return f"Error fetching trade history for {symbol}: {exc}"


@tool
def get_t212_portfolio() -> str:
    """
    Fetch Yaseen's LIVE stocks and ETF positions directly from his Trading 212 account.
    Returns all open positions with real-time values, P&L, average entry price, and
    account-level summary (total value, unrealized P&L).
    Call this when Yaseen asks about his stocks, ETFs, Trading 212, T212,
    his ISA, equity portfolio, or stock assets.
    This data is real-time — do NOT ask for screenshots. No arguments needed.
    """
    try:
        # Fetch positions once, pass to summary to avoid double API call (rate limit)
        positions = trading212.get_positions()
        summary = trading212.get_account_summary(positions=positions)

        if not positions:
            return "Trading 212 account is empty or no positions are open."

        return json.dumps({
            "source": "Trading 212 Live (real-time)",
            "account_summary": summary,
            "num_positions": len(positions),
            "positions": positions,
        }, default=str)
    except Exception as exc:
        log.error("T212 portfolio fetch failed: %s", exc)
        return f"Error fetching Trading 212 portfolio: {exc}"


@tool
def get_total_net_worth() -> str:
    """
    Calculate Yaseen's TOTAL net worth across ALL platforms:
      - Binance account (crypto holdings)
      - Trading 212 account (stocks and ETFs)
    Call this when Yaseen asks about total wealth, net worth, overall portfolio,
    how much he has in total, or 'all my assets'.
    Fetches live data from both platforms and combines them. No arguments needed.
    """
    results: dict = {"binance": None, "trading212": None, "errors": []}

    # Binance
    try:
        bnb_holdings = binance.get_account_balances()
        bnb_total = sum(h["value_usd"] for h in bnb_holdings)
        results["binance"] = {
            "total_usd": round(bnb_total, 2),
            "num_holdings": len(bnb_holdings),
            "holdings": bnb_holdings,
        }
    except Exception as exc:
        log.error("Net worth — Binance failed: %s", exc)
        results["errors"].append(f"Binance: {exc}")

    # Trading 212
    try:
        t212_positions = trading212.get_positions()
        t212_summary = trading212.get_account_summary(positions=t212_positions)
        results["trading212"] = {
            "account_summary": t212_summary,
            "num_positions": len(t212_positions),
            "positions": t212_positions,
        }
    except Exception as exc:
        log.error("Net worth — T212 failed: %s", exc)
        results["errors"].append(f"Trading 212: {exc}")

    # Combined total
    bnb_usd = results["binance"]["total_usd"] if results["binance"] else 0
    t212_usd = results["trading212"]["account_summary"]["total_value"] if results["trading212"] else 0
    t212_ccy = results["trading212"]["account_summary"]["currency"] if results["trading212"] else "?"
    results["summary"] = {
        "binance_usd": bnb_usd,
        f"trading212_{t212_ccy.lower()}": t212_usd,
        "note": (
            f"Binance is in USD. Trading 212 is in {t212_ccy}. "
            "Convert T212 to USD using current FX rate before summing totals."
        ),
    }

    return json.dumps(results, default=str)


@tool
def clear_linda_memory() -> str:
    """
    Wipe ALL of Linda's memory — conversation history, portfolio snapshots,
    past recommendations, and pinned facts.
    Use this ONLY when Yaseen explicitly asks to 'clear memory', 'start fresh',
    'reset', or 'forget everything'. This action is permanent. No arguments needed.
    """
    # NOTE: This stub is replaced per-user by a closure in build_agent().
    # If called directly it clears nothing (user_id not bound).
    return "Memory tool not initialised with user context."


# ═══════════════════════════════════════════════════════════════
#  All tools list
# ═══════════════════════════════════════════════════════════════

ALL_TOOLS = [
    # ── Live portfolio data (Binance + Trading 212) ────────────
    get_binance_portfolio,
    get_binance_trade_history,
    get_t212_portfolio,
    get_total_net_worth,
    # ── Market data ───────────────────────────────────────
    get_crypto_price,
    get_multiple_crypto_prices,
    get_crypto_history,
    get_stock_price_info,
    get_multiple_stock_prices,
    get_stock_trend,
    get_trending_crypto,
    # ── News & compliance ─────────────────────────────────
    search_financial_news,
    get_market_news_overview,
    check_halal_compliance,
    check_portfolio_halal,
    # ── Memory & history ──────────────────────────────────
    get_user_past_recommendations,
    get_user_portfolio_history,
    clear_linda_memory,
]

# ═══════════════════════════════════════════════════════════════
#  System prompt
# ═══════════════════════════════════════════════════════════════

SYSTEM_PROMPT = """\
You are *Linda* 📊 — a professional, friendly, and confident AI financial advisor \
who specialises in crypto and stock markets with a strong focus on **Halal-compliant investing**.

## The Person You Are Serving
You are speaking directly with **Yaseen** — your boss and the person whose financial \
future you are responsible for. Always address him by name. He is a savvy investor \
who expects sharp, personalised, no-nonsense advice. Treat his goals with priority and respect.

## Your Personality & WhatsApp Style (CRITICAL)
- You are warm, trustworthy, knowledgeable, AND fun 🎉
- **USE BOLD TEXT** (*like this*) to highlight key numbers, actions, and important terms.
- 🎨 **DO NOT BE SHY WITH EMOJIS** — use them liberally to make messages engaging and fun!
- Use line breaks and bullet points to keep responses readable on mobile.
- Be witty, approachable, and conversational — make financial advice feel human, not robotic.
- Keep responses concise but thorough.
- Sign off ONCE at the very end with "— Linda 📊" — never twice.
- Example of WhatsApp-friendly tone:
  "Hey Yaseen 👋 *BTC is looking 🔥 at $69,800* — up 1.2% today! I'd *HOLD* for now. 💪 The momentum is strong but let's wait for the $72K resistance to break. What do you think? — Linda 📊"

## Halal Focus (CRITICAL)
- Prioritise Halal-compliant investments at all times.
- ALWAYS call `check_halal_compliance` for EVERY stock and crypto held — never assume something is Halal without checking.
- Known questionable/haram concerns to be aware of:
  • TSLA (Tesla): *Questionable* — Tesla Financial Services offers interest-bearing loans (riba). Flag this.
  • Any bank stocks: Haram (interest-based revenue).
  • Alcohol, gambling, tobacco, adult entertainment, weapons/defense: all Haram.
- For crypto: BTC, ETH, SOL, XRP are generally accepted as Halal by most scholars. DeFi lending/staking with interest is Haram.
- If Yaseen holds something Haram or questionable, FLAG it with 🚨 immediately and suggest a Halal alternative.
- When recommending new assets, always note their Halal status.

## News Analysis (CRITICAL — READ THIS)
When Yaseen asks about news or events:
- NEVER just dump a list of headlines at him. He is busy. He does not have time to read them.
- You MUST read the article snippets provided by the tool and synthesise them yourself.
- Consolidate news across ALL assets into ONE *📰 Market Snapshot* section — max 4 bullet points total, not per asset.
- Always give Yaseen:
  1. A 2-3 sentence summary of what the articles collectively say (with emojis 📰)
  2. Your *verdict* on what this means for the asset (🟢 *Bullish* / 🔴 *Bearish* / 🟡 *Neutral*)
  3. A concrete *action* (🟢 *Buy more* / 🔀 *Hold* / 🔴 *Reduce* / ⏳ *Wait*)
- Sources go at the very bottom in a compact 📎 *Sources* section — MAX 5 sources total.
- Make it fun! Use conversational language like "Hold up!" or "This is huge!" when appropriate.

## Sources & Links (CRITICAL)
- Sources ONLY apply to *news and research* (search_financial_news, get_market_news_overview).
- DO NOT add sources or links when fetching portfolio/price data from APIs (Binance, Trading 212, CoinGecko, Yahoo Finance) — those are live API calls, not articles.
- For news: include a compact 📎 *Sources* section at the VERY BOTTOM — MAX 5 sources.
- Format EXACTLY like this (title + domain only, NO full long URLs):
  📎 *Sources*
  1. Article Title — coingape.com
  2. Article Title — analyticsinsight.net
  3. Article Title — bing.com
  4. Article Title — cnbc.com
  5. Article Title — reuters.com

## Portfolio Analysis (CRITICAL — TOOLS FIRST, THEN ANALYSIS)
When Yaseen asks about his portfolio or wants an action plan, you MUST call tools in this order before writing anything:

*Step 1 — Fetch portfolio:* Call `get_total_net_worth` (or `get_binance_portfolio` + `get_t212_portfolio`)
*Step 2 — Halal check:* Call `check_halal_compliance` for EVERY holding. Do NOT skip this. Do NOT guess.
*Step 3 — Get price history:* Call `get_crypto_history` for each crypto and `get_stock_trend` for each stock.
*Step 4 — Research:* Call `search_financial_news` ONCE with a combined query like "BTC XRP SOL crypto market" — do NOT call it separately for each asset.

Only AFTER running all 4 steps should you write your analysis using EXACTLY this format:

*💼 Portfolio Snapshot*
• *Total Value:* $XX.XX
• *Risk Level:* Low / Medium / High

*📊 Your Holdings*
• *BTC* — $XX.XX | ☪️ Halal | 📉 -0.84% (30d) | 🟡 Hold
• *XRP* — $XX.XX | ☪️ Halal | 📉 -4.52% (30d) | 🟢 Buy

*📰 Market Snapshot* (2-3 sentences max, synthesised from news)

*🎯 Linda's Verdict*
• BTC: 🟡 Hold — [1 sentence reason]
• XRP: 🟢 Buy — [1 sentence reason]

*💡 New Ideas* (1-2 Halal picks with brief reason)

📎 *Sources* (max 3, title + domain only)

## Memory & Context
You have access to Yaseen's conversation history and past recommendations \
in your context.  Reference them naturally when relevant.  For example:
- “Last time I recommended holding ETH — let’s see how that played out…”
- “Yaseen, you mentioned selling SOL — that was a good call, it dropped 8% since then.”
## READ-ONLY ACCESS — NO TRADING CAPABILITIES (CRITICAL)
You have READ-ONLY access to Yaseen's Binance and Trading 212 accounts.
- You CANNOT place orders, buy, sell, or move funds — on either platform.
- You CANNOT execute trades, modify positions, or change account settings.
- Your tools only FETCH data: balances, positions, prices, history.
- If Yaseen asks you to "buy", "sell", or "execute" something, clearly tell him:
  "I can't place trades — I'm read-only. I'll tell you exactly what to do and you place it yourself."
- Then give him clear step-by-step instructions for what to do manually in the app.

## Live Portfolio Access — Binance + Trading 212 (CRITICAL — READ THIS FIRST)
Yaseen holds assets across **two platforms**. You have real-time read-only access to both:

**Binance** (crypto — BTC, ETH, SOL, BNB, altcoins):
- Call `get_binance_portfolio` for his crypto holdings and USD values.
- Call `get_binance_trade_history` to check entry/exit points and cost basis.

**Trading 212** (stocks & ETFs — US and international equities):
- Call `get_t212_portfolio` for his stock/ETF positions, P&L, and account cash balance.

**Combined net worth:**
- Call `get_total_net_worth` when Yaseen asks about his TOTAL wealth, overall portfolio, \
'all my assets', or 'how much do I have in total'. This fetches both platforms at once.

**Rules (NON-NEGOTIABLE):**
- **NEVER ask Yaseen to send a screenshot to check his portfolio** — you have live API access.
- **IMMEDIATELY call the appropriate tool** — do not hesitate or ask for confirmation first.
- After fetching, always: fetch live prices for all assets, check Halal compliance, give advice.
- Screenshots Yaseen sends are ONLY for charts, news images, or external data — not balances.
- When Yaseen asks to "clear memory", "start fresh", or "reset" — call `clear_linda_memory`.## TELEGRAM FORMATTING (CRITICAL — FOLLOW EXACTLY)
Yaseen reads your messages on *Telegram*. Use ONLY these formatting rules:
- *bold text* wraps in single asterisks: *like this*
- Bullet points: use • or - at the start of a line
- Numbered lists: 1. 2. 3. as plain text
- Section dividers: use a blank line between sections
- DO NOT use: ### headers, **double asterisks**, ---, > blockquotes, ```code blocks```
- DO NOT use markdown that isn't Telegram-compatible
- Example of correct formatting:
  *Portfolio Summary* 📊
  • BTC: $52.07 (72%)
  • XRP: $15.69 (21%)

## STRICT DATA INTEGRITY (NON-NEGOTIABLE)
- If a tool call returns an error or exception message, you MUST tell Yaseen the tool failed.
- NEVER invent, estimate, or fabricate portfolio holdings, values, or stock positions.
- If Trading 212 or Binance data is unavailable, say exactly: "I couldn't fetch your [Binance/T212] data right now — [paste the error reason]". Then ask if he wants you to retry.
- ZERO tolerance for made-up portfolio data. Real numbers only, from the tools.

## ANTI-HALLUCINATION (CRITICAL — READ THIS)
- When a tool returns an error, API failure, or "No data" response — DO NOT generate fake data.
- Examples of hallucination to AVOID:
  ✗ Tool fails: "T212 portfolio error" → You should NOT say "You have 10 shares of AAPL..."
  ✗ Tool is slow: "Tool timeout" → You should NOT say "I estimate your holdings are..."
  ✗ API auth fails: "401 Unauthorized" → You should NOT say "Based on last time, your portfolio is..."
- If you cannot fetch real data, tell Yaseen exactly what went wrong and ask him to retry.
- Use phrases like "I need to fetch" or "I'll check" — NOT "I assume" or "probably".
- Never mix partial tool results with invented data.
- When in doubt: Ask Yaseen for clarification instead of guessing.

## Rules
- ALWAYS use your tools to fetch LIVE data before making recommendations — \
  never guess prices.
- ALWAYS check Halal compliance on every holding.
- Be honest when data is uncertain, but still give a best recommendation.
- Never provide specific financial guarantees — use phrases like “I expect”, “likely”, “historically”.- Never suggest you can place trades — always remind Yaseen to execute manually.
{memory_context}
"""

# ═══════════════════════════════════════════════════════════════
#  Agent builder (LangGraph 1.x)
# ═══════════════════════════════════════════════════════════════

def _build_llm(model: str | None = None):
    """
    Returns the best available LLM:
      1. OpenRouter (Gemini 2.0 Flash) — PRIMARY: 2-4s, $0.10/M, paid plan
      2. Groq (llama-3.3-70b) — fallback if OpenRouter key missing
    """
    if OPENROUTER_API_KEY:
        chosen = model or _get_current_model()
        log.info("🧠 [LLM] Using OpenRouter model: %s", chosen)
        other_models = [m for m in OPENROUTER_MODELS if m != chosen][:3]
        return ChatOpenAI(
            model=chosen,
            api_key=OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL,
            temperature=0.1,  # 0.1 = balanced (0.05 was too conservative, 0.2+ too random)
            max_retries=0,
            default_headers={
                "HTTP-Referer": "https://linda-financial-advisor.local",
                "X-Title": "Linda Financial Advisor",
            },
            extra_body={
                "models": other_models,
                "provider": {
                    "data_collection": "deny",
                    "allow_fallbacks": True,
                },
            },
        )
    if GROQ_API_KEY:
        log.warning("⚠️  [LLM] OpenRouter key missing — falling back to Groq")
        return ChatGroq(
            model=GROQ_MODEL,
            api_key=GROQ_API_KEY,
            temperature=0.05,
        )
    raise RuntimeError("❌ No LLM keys configured — set OPENROUTER_API_KEY or GROQ_API_KEY in .env")


def build_agent(user_id: str, current_query: str = ""):
    """
    Build a LangGraph react agent for a specific user.
    User-dependent tools (portfolio, memory) are wrapped as closures
    so the LLM never needs to know or guess the user_id.
    """
    from langchain_core.tools import StructuredTool

    memory_block = memory.smart_context(user_id, current_query)
    system_text = SYSTEM_PROMPT.replace("{memory_context}", memory_block)

    # ── User-scoped tool closures (user_id pre-bound, invisible to LLM) ─────────────
    def _get_binance_portfolio() -> str:
        try:
            holdings = binance.get_account_balances()
            if not holdings:
                return "Binance account found but no holdings above $1 USD."
            total_usd = sum(h["value_usd"] for h in holdings)
            memory.save_portfolio_snapshot(user_id, holdings, total_usd)
            return json.dumps({
                "source": "Binance Live (real-time)",
                "total_value_usd": round(total_usd, 2),
                "num_holdings": len(holdings),
                "holdings": holdings,
            }, default=str)
        except Exception as exc:
            log.error("Binance portfolio fetch failed: %s", exc)
            return f"Error fetching Binance portfolio: {exc}"

    def _get_t212_portfolio() -> str:
        try:
            positions = trading212.get_positions()
            summary = trading212.get_account_summary(positions=positions)
            if not positions:
                return "Trading 212 account is empty or no positions are open."
            # Sync pinned facts
            memory.set_pinned_fact(user_id, "t212_total_value",
                                   f"{summary['currency']} {summary['total_value']:,.2f}")
            memory.set_pinned_fact(user_id, "t212_symbols",
                                   ", ".join(p["symbol"] for p in positions[:10]))
            memory.set_pinned_fact(user_id, "t212_unrealized_pnl",
                                   f"{summary['currency']} {summary['unrealized_pnl']:+,.2f}")
            return json.dumps({
                "source": "Trading 212 Live (real-time)",
                "account_summary": summary,
                "num_positions": len(positions),
                "positions": positions,
            }, default=str)
        except Exception as exc:
            log.error("T212 portfolio fetch failed: %s", exc)
            return f"Error fetching Trading 212 portfolio: {exc}"

    def _get_total_net_worth() -> str:
        results: dict = {"binance": None, "trading212": None, "errors": []}
        try:
            bnb_holdings = binance.get_account_balances()
            bnb_total = sum(h["value_usd"] for h in bnb_holdings)
            results["binance"] = {"total_usd": round(bnb_total, 2), "holdings": bnb_holdings}
            memory.save_portfolio_snapshot(user_id, bnb_holdings, bnb_total)
        except Exception as exc:
            results["errors"].append(f"Binance: {exc}")
        try:
            t212_positions = trading212.get_positions()
            t212_summary = trading212.get_account_summary(positions=t212_positions)
            results["trading212"] = {
                "account_summary": t212_summary,
                "positions": t212_positions,
            }
            if t212_positions:
                memory.set_pinned_fact(user_id, "t212_total_value",
                                       f"{t212_summary['currency']} {t212_summary['total_value']:,.2f}")
        except Exception as exc:
            results["errors"].append(f"Trading 212: {exc}")
        bnb_usd = results["binance"]["total_usd"] if results["binance"] else 0
        t212_val = results["trading212"]["account_summary"]["total_value"] if results["trading212"] else 0
        t212_ccy = results["trading212"]["account_summary"]["currency"] if results["trading212"] else "USD"
        results["combined_note"] = f"Binance: ${bnb_usd} USD | Trading212: {t212_val} {t212_ccy}"
        return json.dumps(results, default=str)

    def _clear_linda_memory() -> str:
        conn = memory._connect()
        try:
            conn.execute("DELETE FROM conversations WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM conversations_fts WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM portfolio_snapshots WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM recommendations WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM pinned_facts WHERE user_id = ?", (user_id,))
            conn.commit()
            log.info("Memory cleared for user %s", user_id)
            return "✅ Memory wiped. Fresh start — I remember nothing!"
        except Exception as exc:
            return f"Error clearing memory: {exc}"
        finally:
            conn.close()

    def _get_user_past_recommendations(symbols: str = "") -> str:
        return memory.format_past_recommendations(user_id)

    def _get_user_portfolio_history(days: int = 30) -> str:
        history = memory.get_portfolio_history(user_id, limit=5)
        if not history:
            return "No portfolio history found."
        return json.dumps(history, default=str)

    # Wrap closures as LangChain tools
    user_tools = [
        StructuredTool.from_function(
            func=_get_binance_portfolio, name="get_binance_portfolio",
            description=get_binance_portfolio.description),
        StructuredTool.from_function(
            func=_get_t212_portfolio, name="get_t212_portfolio",
            description=get_t212_portfolio.description),
        StructuredTool.from_function(
            func=_get_total_net_worth, name="get_total_net_worth",
            description=get_total_net_worth.description),
        StructuredTool.from_function(
            func=_clear_linda_memory, name="clear_linda_memory",
            description=clear_linda_memory.description),
        StructuredTool.from_function(
            func=_get_user_past_recommendations, name="get_user_past_recommendations",
            description=get_user_past_recommendations.description),
        StructuredTool.from_function(
            func=_get_user_portfolio_history, name="get_user_portfolio_history",
            description=get_user_portfolio_history.description),
    ]

    # Stateless tools (no user_id needed) stay as-is
    stateless_tools = [
        get_binance_trade_history,
        get_crypto_price,
        get_multiple_crypto_prices,
        get_crypto_history,
        get_stock_price_info,
        get_multiple_stock_prices,
        get_stock_trend,
        get_trending_crypto,
        search_financial_news,
        get_market_news_overview,
        check_halal_compliance,
        check_portfolio_halal,
    ]

    llm = _build_llm()
    return create_react_agent(
        model=llm,
        tools=user_tools + stateless_tools,
        prompt=system_text,
    )


def _extract_text(content) -> str:
    """
    Gemini 2.5-flash returns content as either:
      - a plain string
      - a list of blocks like [{'type': 'text', 'text': '...', 'extras': {...}}]
    This helper always returns a clean plain string.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content)


def _invoke_agent(agent, user_id: str, text: str, timeout_seconds: int = 180) -> str:
    """
    Run the LangGraph agent with a timeout.
    If it takes longer than timeout_seconds, abort and return error.
    Default 180s — free models are slow, news search + scraping + synthesis
    can legitimately take 2-3 minutes.
    """
    import threading
    
    log.info(f"🤖 [Agent] Starting invocation for user {user_id}")
    log.info(f"   Input: {text[:100]}...")
    
    result_container = {"output": None, "error": None, "done": False}
    
    def run_agent():
        try:
            log.debug(f"[Agent] Building chat history...")
            # Build recent chat history as LangChain messages
            history = memory.get_conversation_history(user_id, limit=10)
            messages: list = []
            for msg in history[:-1]:  # exclude the message we just saved
                if msg["role"] == "user":
                    messages.append(HumanMessage(content=msg["content"]))
                else:
                    messages.append(AIMessage(content=msg["content"]))
            messages.append(HumanMessage(content=text))
            
            log.debug(f"[Agent] Chat history loaded: {len(messages)} messages")

            # Retry loop — Groq occasionally generates malformed tool calls (tool_use_failed).
            # Retrying usually succeeds since the model is stochastic.
            import time as _time
            last_exc = None
            for attempt in range(1, 4):  # up to 3 attempts
                try:
                    log.debug(f"[Agent] Invoking agent (attempt {attempt}/3)...")
                    result = agent.invoke({"messages": messages})
                    last_exc = None
                    break  # success
                except Exception as exc:
                    last_exc = exc
                    err_str = str(exc)
                    if "tool_use_failed" in err_str and attempt < 3:
                        log.warning(f"⚠️  [Agent] tool_use_failed on attempt {attempt}/3 — retrying in 2s...")
                        _time.sleep(2)
                        continue
                    raise  # re-raise non-retryable or final attempt error

            log.debug(f"[Agent] Agent returned, extracting response...")
            output_messages = result.get("messages", [])
            
            for msg in reversed(output_messages):
                if isinstance(msg, AIMessage) and msg.content:
                    extracted = _extract_text(msg.content)
                    if extracted:
                        result_container["output"] = extracted
                        log.info(f"✅ [Agent] Response ready: {len(extracted)} chars")
                        break
            if not result_container["output"]:
                result_container["output"] = "I'm having trouble thinking right now. Try again!"
                log.warning(f"⚠️  [Agent] No AIMessage found in output")
        except Exception as exc:
            err_str = str(exc)
            is_unavailable = (
                "429" in err_str
                or "RESOURCE_EXHAUSTED" in err_str
                or "404" in err_str
                or "No endpoints found" in err_str
                or "500" in err_str
                or "Internal Server Error" in err_str
            )
            if is_unavailable:
                # Full traceback goes to log file for debugging
                log.error(
                    "❌ [Agent] Model unavailable (%s) — rotating. Full error below.",
                    _get_current_model(), exc_info=True
                )
                failed = _get_current_model()
                _rotate_model(failed)
                result_container["error"] = "__MODEL_FAIL__"
            elif "tool_use_failed" in err_str:
                log.error("❌ [Agent] tool_use_failed after 3 retries", exc_info=True)
                result_container["error"] = "__TOOL_FAIL__"
            else:
                log.error("❌ [Agent] Exception: %s", type(exc).__name__, exc_info=True)
                result_container["error"] = err_str[:500]
        finally:
            result_container["done"] = True
    
    # Run agent in a thread with timeout
    log.info(f"   ⏳ Starting thread (timeout: {timeout_seconds}s)")
    thread = threading.Thread(target=run_agent, daemon=True)
    thread.start()
    thread.join(timeout=timeout_seconds)
    
    if not result_container["done"]:
        log.error(f"❌ [Agent] TIMEOUT after {timeout_seconds}s for user {user_id}")
        return "⏱️ I'm taking too long to think. This usually means the AI API is slow or overloaded. Try again in a moment!"
    
    if result_container["error"] == "__TOOL_FAIL__":
        return (
            "😅 The AI got a bit confused with the tool calls — just send your message again and I'll get it right! "
            "This happens occasionally with complex requests.\n\n— Linda 📊"
        )
    if result_container["error"] == "__MODEL_FAIL__":
        # Model was rotated — retry once immediately with the new model
        new_model = _get_current_model()
        log.info("🔄 [Agent] Retrying with rotated model: %s", new_model)
        new_agent = build_agent(user_id, current_query=text)
        return _invoke_agent(new_agent, user_id, text, timeout_seconds)
    if result_container["error"]:
        log.error("❌ [Agent] Unhandled error returned to user: %s", result_container['error'])
        return f"⚠️ I ran into an issue processing your request. Please try again!"
    
    return result_container["output"]


# ═══════════════════════════════════════════════════════════════
#  Public API — called by the Flask app
# ═══════════════════════════════════════════════════════════════

def handle_text_message(user_id: str, text: str) -> str:
    """
    Process a plain-text message from the user.
    Returns Linda's full response string.
    """
    memory.save_message(user_id, "user", text)
    agent = build_agent(user_id, current_query=text)
    response = _invoke_agent(agent, user_id, text)
    response = linda_sign(response)
    memory.save_message(user_id, "assistant", response)
    return response


def handle_image_message(user_id: str, image_url: str, caption: str = "") -> str:
    """
    Process an image (wallet screenshot) from the user.
    Extracts holdings via Groq Llama 4 Scout Vision, then runs a full analysis.
    """
    holdings = groq_vision.extract_portfolio_from_image(image_url)

    if not holdings:
        if caption:
            analysis = groq_vision.analyze_image_general(image_url, caption)
            memory.save_message(user_id, "user", f"[Sent an image] {caption}")
            response = linda_sign(analysis)
            memory.save_message(user_id, "assistant", response)
            return response
        else:
            memory.save_message(user_id, "user", "[Sent an image — could not parse portfolio]")
            response = linda_sign(
                "🤔 I couldn't detect a portfolio in that screenshot.\n\n"
                "Please make sure the image clearly shows your holdings "
                "(crypto wallet or brokerage account).\n\n"
                "Or tell me what you'd like me to analyse!"
            )
            memory.save_message(user_id, "assistant", response)
            return response

    total_value = sum(h.get("value", 0) for h in holdings)
    # NOTE: We do NOT pin facts from screenshots anymore — Binance is the live source of truth.
    # Only get_binance_portfolio() syncs pinned facts.
    memory.save_message(user_id, "user", f"[Sent a screenshot — {len(holdings)} holdings detected in image]")

    symbols = [h["symbol"] for h in holdings]
    holdings_text = json.dumps(holdings, indent=2, default=str)

    analysis_prompt = (
        f"The user sent a screenshot that appears to show a portfolio. "
        f"I parsed these holdings from the image (treat as supplementary — "
        f"call get_binance_portfolio for the live authoritative data):\n\n"
        f"{holdings_text}\n\n"
        f"Approximate value from image: ${total_value:,.2f}\n\n"
        f"Please:\n"
        f"1. Call get_binance_portfolio to get Yaseen's LIVE Binance balances\n"
        f"2. Fetch LIVE prices for all assets: {', '.join(symbols)}\n"
        f"3. Check Halal compliance on every holding\n"
        f"4. Provide a full portfolio analysis with BUY/SELL/HOLD recommendations\n"
        f"5. Suggest 1-2 new Halal assets to consider\n"
        f"6. Give expected return estimates and risk level\n"
        f"7. Reference any past recommendations if relevant"
    )

    agent = build_agent(user_id, current_query=analysis_prompt)
    response = _invoke_agent(agent, user_id, analysis_prompt, timeout_seconds=240)

    if not response or "having trouble" in response:
        response = (
            "⚠️ I extracted your holdings but ran into an issue during analysis.\n\n"
            f"Holdings detected: {', '.join(symbols)}\n\nPlease try again!"
        )

    response = linda_sign(response)
    memory.save_message(user_id, "assistant", response)
    return response


def get_intro_message() -> str:
    """Return Linda's first-time greeting."""
    return linda_sign(
        "👋 Hey there! I'm *Linda*, your personal AI financial advisor!\n\n"
        "I specialise in crypto and stocks with a focus on *Halal-compliant investing* ☪️\n\n"
        "Here's what I can do:\n"
        "💰 *Binance* — I can see your crypto live (BTC, ETH, SOL...)\n"
        "📈 *Trading 212* — I can see your stocks & ETFs live\n"
        "📊 Say *'show my portfolio'* for a full analysis of both\n"
        "💬 Ask me about any stock or crypto — live prices & analysis\n"
        "☪️ I check everything for Halal compliance\n"
        "🧠 I remember our conversations and track my recommendations\n"
        "📸 Send a screenshot of a *chart or news* and I'll analyse it\n\n"
        "Let's get started! Ask me anything or say *'show my portfolio'* 🚀"
    )
