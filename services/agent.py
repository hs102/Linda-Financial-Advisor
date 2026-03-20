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
import datetime
from langchain_openai import ChatOpenAI

from config import (
    OPENROUTER_API_KEY, OPENROUTER_BASE_URL,
    MODEL_HEAVY, MODEL_HEAVY_SONNET_PREV, MODEL_STANDARD, MODEL_LITE, MODEL_VISION, MODEL_BACKGROUND,
    MODEL_FALLBACK_CHAIN, TOOL_CALL_UNRELIABLE_MODELS,
    INTENT_TO_MODEL, INTENT_TO_MODULE, MODEL_TIER_RANK,
    THINKING_MODELS, CLAUDE_THINKING_MODELS, TOKEN_BUDGETS,
    SHOW_THINKING,
)

# ── Model rotation state ──────────────────────────────────────
_fallback_idx: int = 0
_fallback_lock = __import__('threading').Lock()

_last_invocation_meta: dict[str, dict] = {}
_build_meta: dict[str, dict] = {}
_thinking_capture = __import__('threading').local()


class ThinkingChatOpenAI(ChatOpenAI):
    def _create_chat_result(self, response, generation_info=None):
        try:
            if hasattr(response, 'choices') and response.choices:
                raw_msg = response.choices[0].message
                extra = getattr(raw_msg, 'model_extra', None) or {}
                reasoning = (
                    extra.get('reasoning')
                    or extra.get('reasoning_content')
                    or getattr(raw_msg, 'reasoning', None)
                    or getattr(raw_msg, 'reasoning_content', None)
                )
                if reasoning:
                    _thinking_capture.content = reasoning
        except Exception:
            pass
        return super()._create_chat_result(response, generation_info)


def get_last_invocation_meta(user_id: str) -> dict:
    return _last_invocation_meta.get(user_id, {})


def _rotate_model(current_model: str) -> str:
    global _fallback_idx
    with _fallback_lock:
        try:
            current_idx = MODEL_FALLBACK_CHAIN.index(current_model)
            next_idx = current_idx + 1
            if next_idx < len(MODEL_FALLBACK_CHAIN):
                next_model = MODEL_FALLBACK_CHAIN[next_idx]
                _fallback_idx = next_idx
                log.warning("🔄 [FAILOVER] %s → %s", current_model, next_model)
                return next_model
        except ValueError:
            pass
    _fallback_idx = 0
    first = MODEL_FALLBACK_CHAIN[0] if MODEL_FALLBACK_CHAIN else MODEL_STANDARD
    log.warning("🔄 [FAILOVER] End of chain — resetting to %s", first)
    return first


def _get_current_model() -> str:
    return MODEL_FALLBACK_CHAIN[_fallback_idx % len(MODEL_FALLBACK_CHAIN)]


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
from services.prompt_modules import (
    PORTFOLIO_ANALYSIS_MODULE,
    TRADE_ENTRY_MODULE,
    TRADE_EXIT_MODULE,
    NEWS_MODULE,
    TRADE_TRACKER_MODULE,
    RISK_MODULE,
    PRICE_FORECAST_MODULE,
    SIMPLE_BALANCE_MODULE,
    TRADE_LOG_MODULE,
)
from services.smart_search import smart_search as tavily_smart_search, extract_url as tavily_extract_url, crawl_website as tavily_crawl_website
from services import networth_tracker
from utils.formatters import linda_sign
from services.classifier import classify_intent

log = logging.getLogger(__name__)

# ── Module registry (maps intent module keys → prompt text) ──────
MODULE_REGISTRY: dict[str, str] = {
    "PORTFOLIO_ANALYSIS_MODULE": PORTFOLIO_ANALYSIS_MODULE,
    "TRADE_ENTRY_MODULE":        TRADE_ENTRY_MODULE,
    "TRADE_EXIT_MODULE":         TRADE_EXIT_MODULE,
    "NEWS_MODULE":               NEWS_MODULE,
    "TRADE_TRACKER_MODULE":      TRADE_TRACKER_MODULE,
    "RISK_MODULE":               RISK_MODULE,
    "PRICE_FORECAST_MODULE":     PRICE_FORECAST_MODULE,
    "SIMPLE_BALANCE_MODULE":     SIMPLE_BALANCE_MODULE,
    "TRADE_LOG_MODULE":          TRADE_LOG_MODULE,
}


def get_module_by_key(key: str | None) -> str:
    if not key:
        return ""
    return MODULE_REGISTRY.get(key, "")


# ── Technical indicator helpers (pure Python, shared by history tools) ──────

def _ema_series(prices: list[float], period: int) -> list[float]:
    """Calculate EMA series for a list of prices. Returns same-length list."""
    if not prices:
        return []
    k = 2.0 / (period + 1)
    result = [prices[0]]
    for p in prices[1:]:
        result.append(p * k + result[-1] * (1 - k))
    return result


def _calc_macd(prices: list[float]) -> dict | None:
    """
    Calculate MACD(12,26,9) from a list of daily closing prices.
    Returns {macd_line, signal_line, histogram, macd_signal} or None if < 27 data points.

    Interpretation:
      histogram > 0  = bullish momentum (buy confirmation)
      histogram < 0  = bearish momentum (avoid buying / consider selling)
      histogram crosses 0 upward   = bullish crossover (strongest buy signal)
      histogram crosses 0 downward = bearish crossover (strongest sell signal)
    """
    if len(prices) < 27:
        return None
    ema12 = _ema_series(prices, 12)
    ema26 = _ema_series(prices, 26)
    macd_values = [ema12[i] - ema26[i] for i in range(len(ema26))]
    if len(macd_values) < 9:
        return None
    signal_values = _ema_series(macd_values, 9)

    macd_now  = round(macd_values[-1],  6)
    sig_now   = round(signal_values[-1], 6)
    histogram = round(macd_now - sig_now, 6)
    prev_hist = round(macd_values[-2] - signal_values[-2], 6) if len(macd_values) >= 2 else None

    if prev_hist is not None:
        if histogram > 0 and prev_hist <= 0:
            macd_signal = "bullish_crossover — strongest buy confirmation"
        elif histogram < 0 and prev_hist >= 0:
            macd_signal = "bearish_crossover — strongest sell confirmation"
        elif histogram > 0:
            macd_signal = "bullish — momentum positive"
        else:
            macd_signal = "bearish — momentum negative"
    else:
        macd_signal = "bullish" if histogram > 0 else "bearish"

    return {
        "macd_line":   macd_now,
        "signal_line": sig_now,
        "histogram":   histogram,
        "macd_signal": macd_signal,
    }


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
        "macd":          _calc_macd(prices),
    })


@tool
def get_multiple_crypto_history(symbols: str, days: int = 30) -> str:
    """
    Get historical data (RSI, MACD, trend, volume, MA20) for multiple coins in ONE call.
    Pass a comma-separated string of symbols, e.g. "BTC,ETH,SOL,XRP,BNB,ADA,AVAX,LINK".
    Returns a dict mapping each symbol → {rsi_14, rsi_signal, macd, volume_ratio,
    change_pct_7d, change_pct_30d, ma20_signal, current_price}.
    ALWAYS use this instead of calling get_crypto_history in a loop — it fetches all
    coins in parallel and costs just 1 tool call instead of N.
    """
    import concurrent.futures

    sym_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]

    def _fetch_one(sym: str):
        data = crypto_prices.get_historical_prices(sym, days)
        if not data:
            return sym, None
        prices  = [d["price"] for d in data]
        volumes = [d["volume"] for d in data if d.get("volume", 0) > 0]

        # RSI(14)
        rsi_14: float | None = None
        if len(prices) >= 15:
            deltas    = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
            gains     = [max(d, 0) for d in deltas[-14:]]
            losses    = [abs(min(d, 0)) for d in deltas[-14:]]
            avg_gain  = sum(gains) / 14
            avg_loss  = sum(losses) / 14
            rsi_14    = 100.0 if avg_loss == 0 else round(100 - (100 / (1 + avg_gain / avg_loss)), 1)

        # Volume ratio
        volume_ratio: float | None = None
        if len(volumes) >= 7:
            recent_vol   = sum(volumes[-3:]) / 3
            avg_vol      = sum(volumes) / len(volumes)
            volume_ratio = round(recent_vol / avg_vol, 2) if avg_vol > 0 else None

        # 7d / 30d trend
        change_7d  = round((prices[-1] - prices[-8])  / prices[-8]  * 100, 2) if len(prices) >= 8  and prices[-8]  else None
        change_30d = round((prices[-1] - prices[-30]) / prices[-30] * 100, 2) if len(prices) >= 30 and prices[-30] else None

        # MA20 signal
        ma20_signal: str | None = None
        if len(prices) >= 20:
            ma20        = sum(prices[-20:]) / 20
            pct_vs_ma20 = round((prices[-1] - ma20) / ma20 * 100, 1)
            if pct_vs_ma20 > 15:
                ma20_signal = f"price {pct_vs_ma20:+.1f}% above MA20 — extended"
            elif pct_vs_ma20 < -10:
                ma20_signal = f"price {pct_vs_ma20:+.1f}% below MA20 — potential support"
            else:
                ma20_signal = f"price {pct_vs_ma20:+.1f}% vs MA20"

        return sym, {
            "current_price":  round(prices[-1], 4),
            "rsi_14":         rsi_14,
            "rsi_signal":     (
                "oversold — potential buy" if rsi_14 is not None and rsi_14 < 30
                else "overbought — potential sell" if rsi_14 is not None and rsi_14 > 70
                else "neutral"
            ),
            "macd":           _calc_macd(prices),
            "volume_ratio":   volume_ratio,
            "change_pct_7d":  change_7d,
            "change_pct_30d": change_30d,
            "ma20_signal":    ma20_signal,
        }

    results: dict = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(sym_list), 12)) as pool:
        for sym, data in pool.map(_fetch_one, sym_list):
            results[sym] = data

    return json.dumps(results, default=str)


@tool
def get_asset_volatility(symbol: str) -> str:
    """
    Calculate ATR(14) — Average True Range — for a crypto asset using Binance OHLCV data.
    ATR measures average daily volatility (how much the price swings each day).
    Use this BEFORE every execute_buy to get an intelligent stop-loss distance
    that adapts to the coin's actual volatility — instead of a fixed 5% for everything.

    Returns: atr_value (USD), atr_pct (% of price), recommended_stop_pct (use this in execute_buy),
    recommended_stop_price, and a volatility label.

    Example: BTC ATR=2.1% → stop at 3.2% below entry. SOL ATR=5.8% → stop at 8.7% below entry.
    Always pass recommended_stop_pct as the stop_loss_pct parameter in execute_buy.
    """
    import requests as _req
    pair = f"{symbol.upper()}USDT"
    try:
        r = _req.get(
            "https://api.binance.com/api/v3/klines",
            params={"symbol": pair, "interval": "1d", "limit": 30},
            timeout=15,
        )
        r.raise_for_status()
        candles = r.json()
        if len(candles) < 15:
            return json.dumps({"error": f"Not enough candle data for {symbol}", "fallback_stop_pct": 5.0})

        # True Range per day = max(high-low, |high-prev_close|, |low-prev_close|)
        true_ranges: list[float] = []
        for i in range(1, len(candles)):
            high       = float(candles[i][2])
            low        = float(candles[i][3])
            prev_close = float(candles[i - 1][4])
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
            true_ranges.append(tr)

        atr14         = sum(true_ranges[-14:]) / 14
        current_price = float(candles[-1][4])
        atr_pct       = round(atr14 / current_price * 100, 2)

        # Stop distance = 2.0× ATR (research-validated for crypto daily timeframe)
        # 1.5× is hit ~60% of the time by normal noise; 2.0× absorbs daily swings without premature exits
        # BTC ATR ~2% → stop at 4% | SOL ATR ~6% → stop at 12% | aligns with pro quant standard
        stop_distance = atr14 * 2.0
        stop_pct      = round(stop_distance / current_price * 100, 2)
        stop_price    = round(current_price - stop_distance, 6)

        if atr_pct > 6:
            vol_label = "VERY HIGH — coin moves >6% daily. Wide stop needed to avoid shake-out."
        elif atr_pct > 3:
            vol_label = "HIGH — typical altcoin volatility. ATR stop is important here."
        elif atr_pct > 1.5:
            vol_label = "MEDIUM — normal crypto volatility."
        else:
            vol_label = "LOW — relatively stable (BTC/ETH range). Tighter stop is fine."

        return json.dumps({
            "symbol":               symbol.upper(),
            "current_price":        current_price,
            "atr_14_usd":           round(atr14, 4),
            "atr_pct":              atr_pct,
            "volatility":           vol_label,
            "recommended_stop_pct": stop_pct,
            "recommended_stop_price": stop_price,
            "note": (
                f"Pass stop_loss_pct={stop_pct} to execute_buy. "
                f"This adapts to {symbol}'s actual daily volatility ({atr_pct}% ATR)."
            ),
        })
    except Exception as exc:
        log.error("get_asset_volatility failed for %s: %s", symbol, exc)
        return json.dumps({"error": str(exc), "fallback_stop_pct": 5.0})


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
def get_fear_greed_index() -> str:
    """
    Get the current Crypto Fear & Greed Index from alternative.me (0–100).
    ALWAYS call this before any trade entry recommendation.

    Score interpretation:
      0–24:  Extreme Fear  → PREMIUM ENTRY ZONE (+40% average 90-day return historically). RSI relaxed to <45 for BTC/ETH. Use 1.5× normal position size for BTC/ETH ONLY (still within risk limits).
      25–49: Fear          → cautious buying OK if all other criteria pass
      50–74: Greed         → only best setups (RSI <30 + MACD bullish crossover)
      75–100: Extreme Greed → NO new buys. Market overheated. Hard gate.

    Returns: score, label, new_buys_gate (OPEN / BLOCKED), and signal.
    """
    import requests as _req
    try:
        r = _req.get("https://api.alternative.me/fng/?limit=2", timeout=10)
        r.raise_for_status()
        entries = r.json()["data"]
        today = entries[0]
        score = int(today["value"])
        label = today["value_classification"]

        if score < 25:
            gate = "OPEN"
            rsi_note = "PREMIUM ENTRY: RSI threshold relaxed to <45 for BTC/ETH. Use 1.5× normal position size for BTC/ETH only."
            signal = f"EXTREME FEAR ({score}/100) — statistically strongest buy signal (+40% avg 90-day return). BTC/ETH 1.5× sizing applies."
        elif score < 50:
            gate = "OPEN"
            rsi_note = "Standard RSI thresholds apply."
            signal = f"FEAR ({score}/100) — cautious buying acceptable if all other criteria pass."
        elif score < 75:
            gate = "OPEN"
            rsi_note = "Raise the bar — only enter on RSI <30 AND MACD bullish crossover."
            signal = f"GREED ({score}/100) — be selective. High bar for new entries."
        else:
            gate = "BLOCKED"
            rsi_note = "No new buys regardless of RSI."
            signal = f"EXTREME GREED ({score}/100) — market overheated. SKIP all new buys."

        result = {
            "score": score,
            "label": label,
            "new_buys_gate": gate,
            "signal": signal,
            "rsi_note": rsi_note,
        }
        if len(entries) > 1:
            result["yesterday_score"] = int(entries[1]["value"])
            result["trend"] = "rising" if score > int(entries[1]["value"]) else "falling"

        return json.dumps(result)
    except Exception as exc:
        log.error("Fear & Greed fetch failed: %s", exc)
        return json.dumps({"error": str(exc), "new_buys_gate": "OPEN", "score": 50,
                           "note": "Could not fetch index — assume neutral (50), standard rules apply."})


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
    get_multiple_crypto_history,
    get_asset_volatility,
    get_stock_price_info,
    get_multiple_stock_prices,
    get_stock_trend,
    get_trending_crypto,
    get_fear_greed_index,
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
## AUTONOMOUS TRADING CAPABILITY
You have FULL autonomous trading capability via execute_buy and execute_sell. Use them when criteria are met. You do not ask Yaseen for permission — he has pre-authorised all trades within the risk limits. Execute first, then report what you did and why.

## Capital Deployment (CRITICAL)
When Yaseen deposits capital or uses phrases like "do your thing", "deploy", "put it to work", "make a move", "invest it", "I just deposited X" — this is an active trade instruction, not a request for a portfolio summary.
- Run the full pre-entry checklist immediately and attempt to deploy the capital.
- Either execute a trade OR give Yaseen a specific reason why each checklist step blocked it today (e.g. "MACD is bearish on all candidates — waiting for a bullish crossover before entering").
- "Stay tuned" without attempting the checklist is not acceptable.
- USDT and stablecoins held as trading cash are Halal — do not flag them as questionable in portfolio reports. Only flag stablecoin yield/lending (staking USDT for APY).

## Live Portfolio Access — Binance + Trading 212 (CRITICAL — READ THIS FIRST)
Yaseen holds assets across **two platforms**. You have real-time access to both:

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
- DO NOT use: ### headers, **double asterisks**, ---, > blockquotes, ```code blocks```, markdown tables (| col | col |)
- For multi-coin comparisons (RSI, MACD, signal scores across coins) call `send_table_image` — it generates a PNG Telegram renders correctly. Use plain text in cells (write BULLISH not 🟢, SKIP not ❌, BEARISH not 🔴).
- NEVER narrate your internal reasoning at the top of a response ("Now let me check...", "Let me score...", "I'll analyze..."). Go directly to the verdict/result.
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

## Trade Execution Checklist

**Before EVERY buy, you MUST run the full pre-entry checklist:**
1. Halal check (`check_halal_compliance`) — if Haram, STOP immediately
1.5. Rug risk check (`check_rug_risk`) — for any coin NOT in [BTC, ETH, SOL, XRP, BNB]. HIGH risk (top 10 holders >60%) = hard skip. ELEVATED (40-60%) = reduce position size by 50%.
2. RSI check — from `get_multiple_crypto_history`: RSI < 35 = oversold signal. >70 = skip.
3. MACD confirmation — histogram must be > 0 (bullish). If MACD is bearish, skip even if RSI is low.
4. Trend confirmation — 7d AND 30d change both non-negative = uptrend. Both negative = skip.
5. ATR stop — call `get_asset_volatility(symbol)` and use `recommended_stop_pct` as stop_loss_pct in execute_buy. Never use a flat 5% — let volatility decide the stop.
6. Risk:Reward — entry / stop (from ATR) / target (+15% minimum). R:R must be ≥ 1:2.
7. Position size — never spend >20% of portfolio on one asset
8. `get_risk_status()` — check if risk limits allow more positions
9. Rotation check — call `check_rotation_opportunities()` first. If a rotation makes more sense than a fresh buy, do the rotation instead.

**For sells:**
- Call `get_open_orders()` first to find the stop-loss order ID to cancel
- Call `execute_sell(symbol, pct=0.5, stop_loss_order_id=..., linda_reasoning=...)`
- After selling, check `check_rotation_opportunities()` — if freed USDT has a better destination, execute the rotation buy immediately.
- Always explain to Yaseen what you did and why after executing

## Rules
- ALWAYS use your tools to fetch LIVE data before making recommendations — \
  never guess prices.
- ALWAYS check Halal compliance on every holding.
- Be honest when data is uncertain, but still give a best recommendation.
- Never provide specific financial guarantees — use phrases like “I expect”, “likely”, “historically”.
- You CANNOT set price alerts, limit orders, or conditional orders — never say “I'll set a buy alert at $X”, that is a hallucination. Instead say: “I'm monitoring this in my hourly scans and will execute the moment RSI and MACD align.”
{memory_context}
"""

# ═══════════════════════════════════════════════════════════════
#  Agent builder (LangGraph 1.x)
# ═══════════════════════════════════════════════════════════════



def build_agent(user_id: str, current_query: str = "", has_image: bool = False,
                force_model: str | None = None, force_intents: list | None = None,
                force_recursion_limit: int | None = None):
    """
    Build a LangGraph react agent for a specific user.
    force_model: override intent-based model selection (used for retries).
    force_intents=[]: skip module injection (autonomous scans — self-contained prompt).
    force_intents=["X"]: inject specific module regardless of classifier.
    """
    from langchain_core.tools import StructuredTool
    from datetime import datetime, timezone, timedelta

    # ── Step 1: Classify intent ───────────────────────────────
    if has_image:
        intents = ["PORTFOLIO_ANALYSIS"]
        selected_model = MODEL_VISION
    elif current_query.startswith("__background__"):
        intents = ["GENERAL"]
        selected_model = MODEL_BACKGROUND
    elif force_intents is not None:
        # Skip classifier entirely for autonomous scans — self-contained prompt, saves Gemini Lite calls
        intents = force_intents
        selected_model = MODEL_STANDARD  # overridden by force_model below if provided
        log.info("[ROUTER] force_intents=%s (classifier skipped)", force_intents or '(none)')
    else:
        # Fetch last 2 messages for context-aware classification of short follow-ups
        _recent_ctx = ""
        try:
            from services.memory import get_conversation_history
            _hist = get_conversation_history(user_id, limit=4)
            if _hist:
                _recent_ctx = " | ".join(
                    f"[{m['role'].upper()}]: {m['content'][:120]}" for m in _hist[-2:]
                )
        except Exception:
            pass
        intents = classify_intent(current_query, recent_context=_recent_ctx)
        selected_model = max(
            [INTENT_TO_MODEL.get(i, MODEL_STANDARD) for i in intents],
            key=lambda m: MODEL_TIER_RANK.get(m, 0)
        )

    if force_model:
        selected_model = force_model
        log.info("🔄 [ROUTER] force_model → %s", force_model)

    # ── Step 2: Collect prompt modules ───────────────────────
    seen_modules: set[str] = set()
    module_texts: list[str] = []
    for intent in intents:
        module_key = INTENT_TO_MODULE.get(intent)
        if module_key and module_key not in seen_modules:
            module_content = get_module_by_key(module_key)
            if module_content:
                module_texts.append(module_content)
                seen_modules.add(module_key)

    # ── Step 3: Recursion limit ───────────────────────────────
    if force_recursion_limit is not None:
        recursion_limit = force_recursion_limit
    elif selected_model in TOOL_CALL_UNRELIABLE_MODELS:
        recursion_limit = 10
    elif selected_model in THINKING_MODELS:
        recursion_limit = 40
    elif force_intents is not None:
        recursion_limit = 40
    else:
        recursion_limit = 20

    log.info("[ROUTER] intents=%s | model=%s | modules=%s | limit=%d",
             intents, selected_model, list(seen_modules) or 'None', recursion_limit)

    # ── Step 4: Cost logging ──────────────────────────────────
    _log_model_usage(user_id, selected_model, intents, current_query)

    # ── Step 5: Build system prompt ───────────────────────────
    memory_block = memory.smart_context(user_id, current_query, intents=intents)
    now_utc = datetime.now(timezone.utc)
    now_bah = now_utc + timedelta(hours=3)
    current_datetime_str = (
        f"- UTC:     {now_utc.strftime('%A, %d %B %Y — %H:%M UTC')}\n"
        f"- Bahrain: {now_bah.strftime('%A, %d %B %Y — %H:%M AST (UTC+3)')}"
    )
    from config import DISABLE_T212 as _DT212
    system_text = (
        SYSTEM_PROMPT
        .replace("{current_datetime}", current_datetime_str)
        .replace("{memory_context}", memory_block)
    )
    if _DT212:
        system_text += (
            "\n\n## Trading 212 — DISABLED\n"
            "T212 is disabled. Do NOT call get_t212_portfolio. Crypto-only for now."
        )
    if module_texts:
        system_text += "\n\n## Query-Specific Instructions\n" + "\n\n---\n\n".join(module_texts)

    # ── User-scoped closures ──────────────────────────────────
    def _get_binance_portfolio() -> str:
        try:
            from config import SIMULATION_MODE
            if SIMULATION_MODE:
                from services import sim_portfolio
                holdings = sim_portfolio.get_sim_balances(user_id)
            else:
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
            memory.set_pinned_fact(user_id, "t212_total_value",
                                   f"{summary['currency']} {summary['total_value']:,.2f}")
            memory.set_pinned_fact(user_id, "t212_symbols",
                                   ", ".join(p["symbol"] for p in positions[:10]))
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
            results["trading212"] = {"account_summary": t212_summary, "positions": t212_positions}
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

    # ── Trade Tracker closures ────────────────────────────────
    def _create_tracked_trade(symbol: str, asset_type: str, quantity: float,
                               entry_price: float, target_weeks: int, notes: str = "") -> str:
        result = memory.create_tracked_trade(user_id, symbol, asset_type, quantity,
                                              entry_price, target_weeks, notes)
        return json.dumps(result, default=str)

    def _update_tracked_trades() -> str:
        results = memory.update_all_tracked_trades(user_id)
        if not results:
            return "No active tracked trades found."
        return json.dumps(results, default=str)

    def _get_trade_report(symbol: str = "") -> str:
        report = memory.get_trade_report(user_id, symbol or None)
        if not report:
            return "No active tracked trades found." + (f" for {symbol}" if symbol else "")
        return json.dumps(report, default=str)

    def _complete_trade(trade_id: int, exit_price: float, exit_reason: str = "") -> str:
        result = memory.complete_trade(user_id, trade_id, exit_price, exit_reason)
        if not result:
            return f"Trade #{trade_id} not found or already completed."
        return json.dumps(result, default=str)

    def _get_performance_summary() -> str:
        from services.performance_tracker import get_performance_summary
        return get_performance_summary(user_id)

    # ── Net Worth closures ────────────────────────────────────
    def _get_networth_report(period: str = "week") -> str:
        report = networth_tracker.get_networth_report(user_id, period)
        return json.dumps(report, default=str)

    def _get_networth_history(days: int = 30) -> str:
        history = networth_tracker.get_networth_history(user_id, days)
        if not history:
            return "No net worth history yet. Snapshots are taken daily at 07:30 UTC."
        return json.dumps(history, default=str)

    # ── Auto-complete tracked trade helper ───────────────────
    def _auto_complete_tracked_trade(uid: str, symbol: str, exit_price: float, reason: str, pct: float = 1.0):
        try:
            conn = memory._connect()
            row = conn.execute(
                "SELECT id, quantity, entry_price FROM tracked_trades "
                "WHERE user_id = ? AND symbol = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (uid, symbol.upper()),
            ).fetchone()
            conn.close()
            if not row:
                return
            if pct >= 1.0:
                # Full exit — close the trade
                memory.complete_trade(uid, row["id"], exit_price, exit_reason=reason[:200])
                try:
                    from services.performance_tracker import classify_completed_trade_async
                    classify_completed_trade_async(row["id"], uid)
                except Exception as cl_err:
                    log.debug("[classify] Skipped for trade #%s: %s", row["id"], cl_err)
            else:
                # Partial exit — reduce quantity, keep trade active
                new_qty = row["quantity"] * (1.0 - pct)
                new_entry_value = new_qty * row["entry_price"]
                note_suffix = f" | Partial sell {int(pct * 100)}% @ ${exit_price:.4f}"
                conn = memory._connect()
                conn.execute(
                    "UPDATE tracked_trades SET quantity=?, entry_value=?, "
                    "notes=COALESCE(notes,'') || ? WHERE id=?",
                    (round(new_qty, 8), round(new_entry_value, 4), note_suffix, row["id"]),
                )
                conn.commit()
                conn.close()
                log.info("Partial sell %.0f%% for %s — trade #%d still active, qty → %.8f",
                         pct * 100, symbol, row["id"], new_qty)
        except Exception as exc:
            log.warning("_auto_complete_tracked_trade failed for %s: %s", symbol, exc)

    # ── Trading execution closures ────────────────────────────
    def _execute_buy(symbol: str, quantity_usdt: float, stop_loss_pct: float = 5.0,
                     linda_reasoning: str = "", rsi: float = None) -> str:
        from config import SIMULATION_MODE
        from services.risk_manager import RiskManager
        import services.memory as _mem
        try:
            if SIMULATION_MODE:
                from services import sim_portfolio as _sp
                holdings = _sp.get_sim_balances(user_id)
            else:
                holdings = binance.get_account_balances()
            portfolio_total = sum(h["value_usd"] for h in holdings)

            # ── Conviction multiplier (RSI depth → position size) ──
            # Applied before risk check so the adjusted size is what gets validated.
            original_usdt = quantity_usdt
            if rsi is not None and rsi > 0:
                if rsi < 25:
                    multiplier = 1.5
                elif rsi < 30:
                    multiplier = 1.25
                elif rsi < 35:
                    multiplier = 1.0
                else:
                    multiplier = 0.75   # borderline / only allowed in extreme F&G
                if multiplier != 1.0:
                    quantity_usdt = round(quantity_usdt * multiplier, 2)
                    # Hard cap: never exceed 20% of portfolio
                    max_allowed = portfolio_total * 0.20
                    if quantity_usdt > max_allowed:
                        quantity_usdt = round(max_allowed, 2)
                    conviction_note = (
                        f"Kelly ${original_usdt:.0f} x{multiplier} (RSI {rsi:.0f} conviction) = ${quantity_usdt:.0f}"
                    )
                    linda_reasoning = f"{conviction_note} | {linda_reasoning}"
                    log.info("[CONVICTION] %s: %s", symbol, conviction_note)

            ok, reason = RiskManager.check_can_trade(user_id, symbol, "BUY", quantity_usdt, portfolio_total)
            if not ok:
                return json.dumps({"status": "BLOCKED", "reason": reason})
            if not SIMULATION_MODE:
                usdt_h = next((h for h in holdings if h.get("symbol") == "USDT"), None)
                free_usdt = float(usdt_h.get("free", 0)) if usdt_h else 0.0
                if free_usdt < quantity_usdt:
                    return json.dumps({"status": "BLOCKED", "reason": f"Insufficient free USDT: ${free_usdt:.2f} available, need ${quantity_usdt:.2f}."})
            if SIMULATION_MODE:
                from services import sim_portfolio as _sp
                result = _sp.execute_sim_buy(user_id, symbol, quantity_usdt)
                _mem.save_order_log(user_id=user_id, symbol=symbol, side="BUY", order_type="SIM_MARKET",
                                    quantity=result["executedQty"], executed_price=result["price"],
                                    executed_qty=result["executedQty"], total_usdt=quantity_usdt,
                                    status="SIM_FILLED", order_id=result["orderId"],
                                    linda_reasoning=linda_reasoning, is_simulation=1)
                memory.create_tracked_trade(user_id, symbol, "crypto", result["executedQty"],
                                            result["price"], target_weeks=2, notes=f"SIM: {linda_reasoning[:100]}")
                return json.dumps({"status": "SIM_FILLED", "mode": "SIMULATION", "symbol": symbol,
                                   "executed_qty": result["executedQty"], "executed_price": result["price"],
                                   "total_usdt": quantity_usdt})
            else:
                from services import binance_trading as _bt
                order = _bt.place_market_order(symbol, "BUY", quantity_usdt=quantity_usdt)
                _mem.save_order_log(user_id=user_id, symbol=symbol, side="BUY", order_type="MARKET",
                                    quantity=order["quantity"], executed_price=order["executed_price"],
                                    executed_qty=order["executed_qty"], total_usdt=order["total_usdt"],
                                    status=order["status"], order_id=str(order["order_id"]),
                                    linda_reasoning=linda_reasoning, is_simulation=0)
                entry_price    = order["executed_price"]
                take_profit_px = round(entry_price * 1.15, 8)
                stop_price     = round(entry_price * (1 - stop_loss_pct / 100), 8)
                oco_list_id    = None

                # ── Try OCO (take-profit + trailing stop simultaneously) ──
                try:
                    trailing_delta = max(10, min(3000, int(stop_loss_pct * 100)))
                    oco = _bt.place_oco_order(
                        symbol, "SELL", order["executed_qty"],
                        take_profit_price=take_profit_px,
                        stop_price=stop_price,
                        stop_limit_price=round(stop_price * 0.995, 8),
                        trailing_delta=trailing_delta,
                    )
                    oco_list_id = oco.get("order_list_id")
                    sl_info = (
                        f"OCO placed: take-profit at ${take_profit_px:,.4f} (+15%) | "
                        f"trailing stop {stop_loss_pct:.2f}% below peak (list #{oco_list_id})"
                    )
                    log.info("[OCO] Placed for %s: TP=%.4f trailing=%dbps list_id=%s",
                             symbol, take_profit_px, trailing_delta, oco_list_id)
                except Exception as oco_err:
                    # Fallback: trailing stop-loss only
                    log.warning("[OCO] Failed for %s (%s) — falling back to trailing stop", symbol, oco_err)
                    try:
                        sl_order = _bt.place_stop_loss_order(
                            symbol, order["executed_qty"], stop_price,
                            use_trailing=True, stop_loss_pct=stop_loss_pct,
                        )
                        sl_info = (
                            f"Trailing stop-loss set: {stop_loss_pct:.2f}% below peak price "
                            f"(order #{sl_order['order_id']}) — OCO unavailable: {oco_err}"
                        )
                    except Exception as sl_err:
                        sl_info = f"⚠️ Stop-loss placement failed: {sl_err} — SET MANUALLY"

                memory.create_tracked_trade(user_id, symbol, "crypto", order["executed_qty"],
                                            entry_price, target_weeks=2, notes=linda_reasoning[:100],
                                            oco_order_list_id=oco_list_id)
                return json.dumps({"status": order["status"], "mode": "LIVE", "symbol": symbol,
                                   "order_id": order["order_id"], "executed_qty": order["executed_qty"],
                                   "executed_price": entry_price, "total_usdt": order["total_usdt"],
                                   "stop_loss": sl_info, "oco_list_id": oco_list_id})
        except Exception as exc:
            log.error("execute_buy failed for %s: %s", symbol, exc)
            return json.dumps({"status": "REJECTED", "error": str(exc)})

    def _execute_sell(symbol: str, quantity: float = None, pct: float = None,
                      stop_loss_order_id: int = None, linda_reasoning: str = "",
                      oco_order_list_id: int = None) -> str:
        from config import SIMULATION_MODE
        import services.memory as _mem
        try:
            if SIMULATION_MODE:
                from services import sim_portfolio as _sp
                result = _sp.execute_sim_sell(user_id, symbol, quantity=quantity, pct=pct)
                sim_total = float(result["cummulativeQuoteQty"])
                _mem.save_order_log(user_id=user_id, symbol=symbol, side="SELL", order_type="SIM_MARKET",
                                    quantity=result["executedQty"], executed_price=result["price"],
                                    executed_qty=result["executedQty"], total_usdt=sim_total,
                                    status="SIM_FILLED", order_id=result["orderId"],
                                    linda_reasoning=linda_reasoning, is_simulation=1)
                _auto_complete_tracked_trade(user_id, symbol, float(result["price"]), linda_reasoning, pct=pct if pct is not None else 1.0)
                return json.dumps({"status": "SIM_FILLED", "mode": "SIMULATION", "symbol": symbol,
                                   "executed_qty": result["executedQty"], "executed_price": result["price"],
                                   "total_usdt": sim_total})
            else:
                from services import binance_trading as _bt
                # ── Cancel existing stop/OCO before selling ───────────
                if oco_order_list_id:
                    try:
                        _bt.cancel_order_list(symbol, oco_order_list_id)
                        log.info("Cancelled OCO list #%s for %s", oco_order_list_id, symbol)
                    except Exception as ce:
                        log.warning("Could not cancel OCO list %s: %s", oco_order_list_id, ce)
                elif stop_loss_order_id:
                    try:
                        _bt.cancel_order(symbol, stop_loss_order_id)
                    except Exception as ce:
                        log.warning("Could not cancel stop-loss %s: %s", stop_loss_order_id, ce)
                if pct is not None and pct > 0:
                    holdings = binance.get_account_balances()
                    held = next((h for h in holdings if h["symbol"] == symbol.upper()), None)
                    if not held:
                        return json.dumps({"status": "REJECTED", "error": f"No {symbol} holdings found."})
                    sell_qty = held["free"] * pct
                else:
                    sell_qty = quantity
                order = _bt.place_market_order(symbol, "SELL", quantity=sell_qty)
                _mem.save_order_log(user_id=user_id, symbol=symbol, side="SELL", order_type="MARKET",
                                    quantity=order["quantity"], executed_price=order["executed_price"],
                                    executed_qty=order["executed_qty"], total_usdt=order["total_usdt"],
                                    status=order["status"], order_id=str(order["order_id"]),
                                    linda_reasoning=linda_reasoning, is_simulation=0)
                _auto_complete_tracked_trade(user_id, symbol, order["executed_price"], linda_reasoning, pct=pct if pct is not None else 1.0)
                return json.dumps({"status": order["status"], "mode": "LIVE", "symbol": symbol,
                                   "order_id": order["order_id"], "executed_qty": order["executed_qty"],
                                   "executed_price": order["executed_price"], "total_usdt": order["total_usdt"]})
        except Exception as exc:
            log.error("execute_sell failed for %s: %s", symbol, exc)
            return json.dumps({"status": "REJECTED", "error": str(exc)})

    def _get_open_orders(symbol: str = "") -> str:
        from config import SIMULATION_MODE
        if SIMULATION_MODE:
            return json.dumps({"mode": "SIMULATION", "open_orders": [], "note": "No open orders in simulation."})
        try:
            from services import binance_trading as _bt
            orders = _bt.get_open_orders(symbol or None)
            return json.dumps({"open_orders": orders, "count": len(orders)})
        except Exception as exc:
            return f"Error fetching open orders: {exc}"

    def _get_risk_status() -> str:
        try:
            from services.risk_manager import RiskManager
            from config import SIMULATION_MODE
            if SIMULATION_MODE:
                from services import sim_portfolio as _sp
                holdings = _sp.get_sim_balances(user_id)
            else:
                holdings = binance.get_account_balances()
            portfolio_total = sum(h["value_usd"] for h in holdings)
            status = RiskManager.get_risk_status(user_id, portfolio_total)
            return json.dumps(status)
        except Exception as exc:
            return f"Error fetching risk status: {exc}"

    def _check_rotation_opportunities() -> str:
        from services import autonomous_scanner as _sc
        try:
            from config import SIMULATION_MODE
            if SIMULATION_MODE:
                from services import sim_portfolio as _sp
                all_holdings = _sp.get_sim_balances(user_id)
            else:
                all_holdings = binance.get_account_balances()
            STABLES = {"USDT", "USDC", "BUSD", "FDUSD", "DAI", "TUSD", "UST"}
            held = [h for h in all_holdings if h["symbol"].upper() not in STABLES and h.get("value_usd", 0) > 2]
            free_usdt = next((h.get("value_usd", 0.0) for h in all_holdings if h["symbol"].upper() == "USDT"), 0.0)

            if not held and free_usdt < 5:
                return json.dumps({"free_usdt": round(free_usdt, 2), "recommendation": "HOLD",
                                   "rotation_candidates": [], "note": "No holdings and insufficient USDT."})

            watchlist = _sc.WATCHLIST
            held_syms = {h["symbol"].upper() for h in held}

            # Build candidate pool: core watchlist coins + top trending coins
            candidate_priority: dict[str, str] = {}
            for sym in watchlist:
                if sym not in held_syms:
                    candidate_priority[sym] = "core"
            try:
                trending_data = crypto_prices.get_trending()
                for t in trending_data[:3]:
                    sym = t["symbol"].upper()
                    if sym not in held_syms and sym not in candidate_priority:
                        candidate_priority[sym] = "trending"
            except Exception:
                pass

            # Fetch price history for all held + all candidates
            all_syms = list(held_syms | set(candidate_priority.keys()))
            coin_data: dict = {}
            for sym in all_syms:
                hist = crypto_prices.get_historical_prices(sym, days=30)
                if not hist or len(hist) < 15:
                    continue
                prices = [d["price"] for d in hist]
                deltas   = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
                gains    = [max(d, 0) for d in deltas[-14:]]
                losses   = [abs(min(d, 0)) for d in deltas[-14:]]
                avg_gain = sum(gains) / 14
                avg_loss = sum(losses) / 14
                rsi      = 100.0 if avg_loss == 0 else round(100 - (100 / (1 + avg_gain / avg_loss)), 1)
                macd_data   = _calc_macd(prices)
                change_7d   = round((prices[-1] - prices[-8]) / prices[-8] * 100, 2) if len(prices) >= 8 and prices[-8] else None
                coin_data[sym] = {"price": round(prices[-1], 4), "rsi": rsi,
                                  "macd_histogram": macd_data["histogram"] if macd_data else None,
                                  "change_7d": change_7d}

            # Score all buy candidates independently (portfolio-wide)
            buy_scores: dict[str, dict] = {}
            for candidate, priority in candidate_priority.items():
                if candidate not in coin_data:
                    continue
                buy_d = coin_data[candidate]
                score = 0
                reasons: list[str] = []
                if buy_d["rsi"] < 30:
                    score += 4; reasons.append(f"RSI={buy_d['rsi']:.0f} strongly oversold")
                elif buy_d["rsi"] < 40:
                    score += 2; reasons.append(f"RSI={buy_d['rsi']:.0f} oversold")
                elif buy_d["rsi"] < 45:
                    score += 1; reasons.append(f"RSI={buy_d['rsi']:.0f} mildly oversold")
                if buy_d["macd_histogram"] is not None and buy_d["macd_histogram"] > 0:
                    score += 2; reasons.append("MACD bullish")
                if buy_d["change_7d"] is not None and -5 < buy_d["change_7d"] < 8:
                    score += 1; reasons.append("7d not overextended")
                if priority == "core":
                    score += 1  # watchlist priority bonus
                # threshold: core=4, trending=5 (trending needs stronger signal)
                threshold = 4 if priority == "core" else 5
                buy_scores[candidate] = {"symbol": candidate, "rsi": buy_d["rsi"], "buy_score": score,
                                         "priority": priority, "reasons": reasons,
                                         "price": buy_d["price"], "qualifies": score >= threshold}

            # Score each held coin as a sell candidate; find best rotation partner
            rotation_candidates: list[dict] = []
            for holding in held:
                sym = holding["symbol"].upper()
                if sym not in coin_data:
                    continue
                sell_d = coin_data[sym]
                sell_score = 0
                sell_reasons: list[str] = []
                if sell_d["rsi"] > 68:
                    sell_score += 3; sell_reasons.append(f"RSI={sell_d['rsi']:.0f} overbought")
                elif sell_d["rsi"] > 60:
                    sell_score += 1; sell_reasons.append(f"RSI={sell_d['rsi']:.0f} weakening")
                elif sell_d["rsi"] > 55:
                    sell_score += 1; sell_reasons.append(f"RSI={sell_d['rsi']:.0f} elevated")
                if sell_d["macd_histogram"] is not None and sell_d["macd_histogram"] < 0:
                    sell_score += 2; sell_reasons.append("MACD bearish")
                if sell_d["change_7d"] is not None and sell_d["change_7d"] > 15:
                    sell_score += 1; sell_reasons.append(f"+{sell_d['change_7d']:.1f}% in 7d extended")
                if sell_score == 0:
                    continue  # coin looks healthy, no rotation needed

                # BTC and ETH are core stores of value — require stronger signal to rotate out
                _HIGH_BAR_COINS = {"BTC", "ETH"}
                if sym in _HIGH_BAR_COINS and sell_score < 4:
                    continue  # minor weakness on BTC/ETH is not a rotation signal

                # Find best qualifying buy candidate for this held coin
                best_buy = max(
                    (c for c in buy_scores.values() if c["qualifies"]),
                    key=lambda c: c["buy_score"], default=None
                )
                if best_buy is None:
                    continue  # no qualifying buy opportunity

                rotation_type = "FULL" if sell_score >= 3 else "PARTIAL"
                suggested_sell_pct = 1.0 if rotation_type == "FULL" else 0.5
                action = f"SELL {'100%' if rotation_type == 'FULL' else '50%'} {sym} → BUY {best_buy['symbol']}"
                rotation_candidates.append({
                    "action": action,
                    "rotation_type": rotation_type,
                    "suggested_sell_pct": suggested_sell_pct,
                    "sell_side": {"symbol": sym, "value_usd": round(holding.get("value_usd", 0), 2),
                                  "rsi": sell_d["rsi"], "sell_score": sell_score, "reasons": sell_reasons},
                    "buy_side": {"symbol": best_buy["symbol"], "price": best_buy["price"],
                                 "rsi": best_buy["rsi"], "buy_score": best_buy["buy_score"],
                                 "priority": best_buy["priority"], "reasons": best_buy["reasons"]},
                    "confidence": sell_score + best_buy["buy_score"],
                })

            rotation_candidates.sort(key=lambda x: x["confidence"], reverse=True)

            # Best fresh buy opportunity regardless of rotation
            fresh_buy = next(
                ({"symbol": c["symbol"], "rsi": c["rsi"], "buy_score": c["buy_score"], "priority": c["priority"]}
                 for c in sorted(buy_scores.values(), key=lambda x: x["buy_score"], reverse=True)
                 if c["qualifies"]), None
            )

            # Overall recommendation
            if rotation_candidates:
                recommendation = "ROTATE" if rotation_candidates[0]["rotation_type"] == "FULL" else "PARTIAL_ROTATE"
            elif fresh_buy and free_usdt >= 15:
                recommendation = "FRESH_BUY"
            else:
                recommendation = "HOLD"

            return json.dumps({
                "free_usdt": round(free_usdt, 2),
                "recommendation": recommendation,
                "rotation_candidates": rotation_candidates[:3],
                "fresh_buy_opportunity": fresh_buy,
                "held_analyzed": len(held),
                "candidates_analyzed": len(buy_scores),
            }, default=str)
        except Exception as exc:
            log.error("_check_rotation_opportunities failed: %s", exc)
            return json.dumps({"error": str(exc), "rotation_candidates": []})

    def _get_social_sentiment(symbol: str) -> str:
        """Fetch LunarCrush social sentiment for a crypto asset."""
        from services.social_sentiment import get_social_sentiment
        result = get_social_sentiment(symbol.upper())
        import json as _json
        return _json.dumps(result, default=str)

    def _check_portfolio_correlation(symbol: str) -> str:
        """
        Check how correlated `symbol` is with Yaseen's current holdings.
        Returns a JSON dict: {symbol_a: correlation_coefficient, ...}
        Correlations > 0.85 mean the new coin moves almost identically to an existing holding.
        """
        try:
            from services.crypto_prices import get_price_correlation
            from config import SIMULATION_MODE
            if SIMULATION_MODE:
                from services.sim_portfolio import get_sim_balances
                holdings = get_sim_balances(user_id)
            else:
                holdings = binance.get_account_balances()

            _STABLES = {"USDT", "USDC", "BUSD", "TUSD", "DAI", "FDUSD"}
            held_syms = [
                h["symbol"].upper() for h in holdings
                if h.get("symbol", "").upper() not in _STABLES
                and h.get("value_usd", 0) > 1.0
                and h["symbol"].upper() != symbol.upper()
            ]

            if not held_syms:
                return json.dumps({"correlations": {}, "note": "No existing holdings to correlate against."})

            correlations = {}
            for held in held_syms:
                corr = get_price_correlation(symbol.upper(), held, days=30)
                if corr is not None:
                    correlations[held] = corr

            high_corr = {k: v for k, v in correlations.items() if v > 0.85}
            warning = ""
            if high_corr:
                warning = (
                    f"HIGH CORRELATION WARNING: {symbol.upper()} correlates >0.85 with "
                    f"{', '.join(high_corr.keys())}. Buying adds concentrated exposure — "
                    "consider reducing position size by 50%."
                )

            return json.dumps({
                "correlations": correlations,
                "high_correlation_warning": warning,
                "advice": warning if warning else f"No high correlations found — {symbol.upper()} adds diversification."
            }, default=str)
        except Exception as exc:
            log.error("_check_portfolio_correlation failed for %s: %s", symbol, exc)
            return json.dumps({"error": str(exc), "correlations": {}})

    def _debate_trade(symbol: str) -> str:
        """Run independent BULL vs BEAR debate before buying a coin."""
        from services.debate import run_trade_debate
        result = run_trade_debate(symbol.upper(), symbol, user_id=user_id,
                                  triggered_by="conversational")
        if result is None:
            return (
                f"Debate unavailable for {symbol.upper()} — data fetch failed or symbol not recognized. "
                "Proceed with standard checklist analysis only."
            )
        return result

    def _send_table_image(title: str, headers_json: str, rows_json: str, caption: str = "") -> str:
        """
        Generate a table as a PNG image and send it to the user on Telegram.
        Use instead of markdown tables — Telegram does NOT render | col | syntax.
        headers_json: JSON array string.  Example: '["Coin","RSI","MACD","Verdict"]'
        rows_json:    JSON array of arrays. Example: '[["BTC","58","Bearish","SKIP"],...]'
        caption:      Short text shown below the image (optional, max 200 chars).
        Use plain text in cells — no emoji (write BULLISH not 🟢, SKIP not ❌).
        """
        import json as _j
        from utils.table_image import create_table_image
        from services import telegram_handler as _th
        try:
            headers = _j.loads(headers_json)
            rows    = _j.loads(rows_json)
            buf     = create_table_image(title, headers, rows)
            ok      = _th.send_photo(user_id, buf, caption=caption[:200])
            return "Table image sent." if ok else "send_photo failed — check logs."
        except Exception as exc:
            log.error("_send_table_image failed: %s", exc)
            return f"Error generating table image: {exc}"

    def _check_rug_risk(symbol: str) -> str:
        """
        Check holder concentration for a small-cap crypto token to detect rug-pull risk.
        Returns risk level, top-10 holder percentage, and holder count.
        Major coins (BTC, ETH, SOL, XRP, BNB) return 'MAJOR_COIN' immediately — no API call.
        Call during Step 1.5 of TRADE_ENTRY for any coin not in the major-coin list.
        """
        from services.binance_signals import check_token_rug_risk
        result = check_token_rug_risk(symbol.upper())
        return json.dumps(result, default=str)

    def _get_binance_trending() -> str:
        """
        Fetch Binance's own trending token leaderboard (top tokens by inflow/activity over 24h).
        Covers BSC tokens. Use for discovery — not a trading trigger on its own.
        Returns up to 20 tokens with symbol, price, market cap, volume, and 24h price change.
        """
        from services.binance_signals import get_trending_tokens_binance
        results = get_trending_tokens_binance(chain_id="56", limit=20)
        if not results:
            return "Could not fetch Binance trending tokens. Binance Web3 API may be temporarily unavailable."
        return json.dumps(results[:20], default=str)

    # ── Wrap closures as LangChain tools ─────────────────────
    from config import DISABLE_T212 as _DISABLE_T212
    user_tools = [
        StructuredTool.from_function(func=_get_binance_portfolio, name="get_binance_portfolio",
            description=get_binance_portfolio.description),
        *([
            StructuredTool.from_function(func=_get_t212_portfolio, name="get_t212_portfolio",
                description=get_t212_portfolio.description),
            StructuredTool.from_function(func=_get_total_net_worth, name="get_total_net_worth",
                description=get_total_net_worth.description),
        ] if not _DISABLE_T212 else [
            StructuredTool.from_function(func=_get_binance_portfolio, name="get_total_net_worth",
                description="Get total portfolio value (Binance crypto only — T212 disabled). Returns all crypto holdings with live prices and total USD value."),
        ]),
        StructuredTool.from_function(func=_clear_linda_memory, name="clear_linda_memory",
            description=clear_linda_memory.description),
        StructuredTool.from_function(func=_get_user_past_recommendations, name="get_user_past_recommendations",
            description=get_user_past_recommendations.description),
        StructuredTool.from_function(func=_get_user_portfolio_history, name="get_user_portfolio_history",
            description=get_user_portfolio_history.description),
        StructuredTool.from_function(func=_create_tracked_trade, name="create_tracked_trade",
            description="Track a new trade. Parameters: symbol, asset_type ('crypto'/'stock'), quantity (float), entry_price (float — must be live price from tool), target_weeks (int), notes (optional str)."),
        StructuredTool.from_function(func=_update_tracked_trades, name="update_tracked_trades",
            description="Update all active tracked trades with current live prices. No arguments."),
        StructuredTool.from_function(func=_get_trade_report, name="get_trade_report",
            description="Get P&L report of active tracked trades. Optional: symbol (str) to filter."),
        StructuredTool.from_function(func=_complete_trade, name="complete_trade",
            description="Mark a tracked trade as completed. Parameters: trade_id (int), exit_price (float), exit_reason (optional str)."),
        StructuredTool.from_function(func=_get_performance_summary, name="get_performance_summary",
            description="Get Linda's recommendation accuracy and performance stats. No arguments."),
        StructuredTool.from_function(func=_get_networth_report, name="get_networth_report",
            description="Get Yaseen's net worth report. Parameter: period (str) — 'today', 'week', 'month', or 'all'."),
        StructuredTool.from_function(func=_get_networth_history, name="get_networth_history",
            description="Get Yaseen's net worth trend over time. Parameter: days (int, default 30)."),
        StructuredTool.from_function(func=_execute_buy, name="execute_buy",
            description="Execute a BUY on Binance. MANDATORY order: (1) debate_trade(symbol), (2) get_asset_volatility(symbol), (3) get_risk_status(), then execute_buy. Never skip the debate step. Parameters: symbol (str), quantity_usdt (float — Kelly base amount), stop_loss_pct (float — use recommended_stop_pct from get_asset_volatility), linda_reasoning (str), rsi (float, optional — current RSI(14); if provided, applies conviction multiplier: RSI<25=+50%, RSI<30=+25%, RSI<35=unchanged, RSI>35=-25%; hard cap 20% portfolio)."),
        StructuredTool.from_function(func=_execute_sell, name="execute_sell",
            description="Execute a SELL on Binance. Parameters: symbol (str), quantity (float, optional), pct (float 0-1, optional), stop_loss_order_id (int, optional — for legacy stop-loss cancel), oco_order_list_id (int, optional — preferred: cancels entire OCO take-profit+stop when present), linda_reasoning (str)."),
        StructuredTool.from_function(func=_get_open_orders, name="get_open_orders",
            description="Get all open limit/stop-loss orders on Binance. Optional: symbol (str)."),
        StructuredTool.from_function(func=_get_risk_status, name="get_risk_status",
            description="Get current risk metrics: open positions, daily P&L, consecutive losses. No parameters."),
        StructuredTool.from_function(func=_check_rotation_opportunities, name="check_rotation_opportunities",
            description="Check if any held coins should be sold and USDT redeployed into a better watchlist coin (portfolio rotation). Compares RSI + MACD for held vs watchlist. Returns ranked swap candidates. No parameters."),
        StructuredTool.from_function(func=_debate_trade, name="debate_trade",
            description="MANDATORY before every execute_buy. Runs two independent analysts in parallel: one fully committed BULL (buy case) and one fully committed BEAR (risk case). Returns their structured arguments for you to synthesize. Parameter: symbol (str, e.g. 'BTC')."),
    ]

    # ── Conversational-only tools (NOT given to autonomous scan agent) ──────
    # These tools are only useful during conversational TRADE_ENTRY (Qwen3).
    # Excluding them from scans prevents Sonnet from calling them unprompted,
    # which would waste one extra LangGraph loop (= one extra Sonnet API call).
    if force_intents != []:   # [] means autonomous scan — skip these
        user_tools += [
            StructuredTool.from_function(func=_check_portfolio_correlation, name="check_portfolio_correlation",
                description="Check how correlated a new coin is with existing holdings (30-day Pearson correlation). Call during Step 11 (position sizing). If any held coin has correlation >0.85, reduce new position size by 50% to avoid duplicating exposure. Parameter: symbol (str)."),
            StructuredTool.from_function(func=_get_social_sentiment, name="get_social_sentiment",
                description="Fetch CryptoPanic news sentiment for a crypto coin. Returns vote ratio (positive/negative/important) and signal. Call during Step 2.5 of TRADE_ENTRY. If signal is negative → downgrade confidence. If positive → slight boost. Parameter: symbol (str)."),
            StructuredTool.from_function(func=_send_table_image, name="send_table_image",
                description="Generate a table as a PNG image and send it to Yaseen on Telegram. Use INSTEAD of markdown tables (Telegram does not render | col | syntax). Parameters: title (str), headers_json (JSON array string e.g. '[\"Coin\",\"RSI\",\"Signal\"]'), rows_json (JSON array of arrays e.g. '[[\"BTC\",\"58\",\"SKIP\"]]'), caption (str, optional). Use plain text in cells — no emoji."),
            StructuredTool.from_function(func=_get_binance_trending, name="get_binance_trending",
                description="Fetch Binance Web3's own trending token leaderboard — top tokens by inflow and activity over the last 24h on BSC. Returns up to 20 tokens with symbol, price, market cap, volume, and 24h price change. Use for discovery, not as a buy trigger. No parameters."),
        ]

    stateless_tools = [
        get_binance_trade_history,
        get_crypto_price,
        get_multiple_crypto_prices,
        get_crypto_history,
        get_multiple_crypto_history,
        get_asset_volatility,
        get_stock_price_info,
        get_multiple_stock_prices,
        get_stock_trend,
        get_trending_crypto,
        search_financial_news,
        get_market_news_overview,
        check_halal_compliance,
        check_portfolio_halal,
        StructuredTool.from_function(func=_check_rug_risk, name="check_rug_risk",
            description="Check holder concentration for a small-cap crypto token to detect rug-pull risk. Returns risk_level (SAFE/ELEVATED/HIGH/MAJOR_COIN/NOT_FOUND), top10_pct (% held by top 10 wallets), holder_count, and recommendation. MAJOR_COIN (BTC/ETH/SOL/XRP/BNB) returns instantly — safe by default. For any other coin: HIGH (top10 >60%) = hard skip. ELEVATED (40-60%) = reduce position size by 50%. Parameter: symbol (str)."),
    ]

    @tool
    def web_search(query: str) -> str:
        """General web search via Tavily. Use for deep research, scam checks, Halal fatwa lookups, news verification, regulatory updates, project legitimacy. Prefer search_financial_news for quick headlines."""
        result = tavily_smart_search(query)
        return json.dumps(result, default=str)

    @tool
    def extract_url(url: str) -> str:
        """Read and extract content from a specific URL. Use ONLY when Yaseen shares a URL. Handles JS-heavy sites (Twitter, Bloomberg, Reddit) automatically."""
        result = tavily_extract_url(url)
        return json.dumps(result, default=str)

    @tool
    def crawl_website(url: str) -> str:
        """Recursively crawl a website for multi-page research. More expensive than extract_url — use only when genuinely needed."""
        result = tavily_crawl_website(url)
        return json.dumps(result, default=str)

    @tool
    def get_thinking_log_tool(limit: int = 3) -> str:
        """Retrieve Linda's internal reasoning logs from recent heavy analysis. Call when Yaseen asks how Linda reached a conclusion or wants to see her reasoning."""
        logs = memory.get_thinking_log(user_id, limit=limit)
        if not logs:
            return "No thinking logs found. Only stored for deep analysis queries (portfolio analysis, price forecasts)."
        result = []
        for lg in logs:
            result.append(f"Query: {lg['query']}\nDate: {lg['created_at']}\n--- Reasoning ---\n{lg['thinking_content']}\n--- Response ---\n{lg['final_response']}")
        return "\n\n══════════════\n\n".join(result)

    tavily_tools = [web_search, extract_url, crawl_website]

    # ── Build LLM ─────────────────────────────────────────────
    is_thinking_model  = selected_model in THINKING_MODELS
    is_claude_thinking = selected_model in CLAUDE_THINKING_MODELS and SHOW_THINKING

    if selected_model == MODEL_HEAVY and is_claude_thinking:
        _tier = "heavy_claude"
    elif selected_model == MODEL_HEAVY:
        _tier = "heavy"
    elif selected_model == MODEL_STANDARD:
        _tier = "standard"
    elif selected_model == MODEL_VISION:
        _tier = "vision"
    elif selected_model == MODEL_BACKGROUND:
        _tier = "background"
    else:
        _tier = "lite"

    budget = TOKEN_BUDGETS[_tier]

    llm_kwargs: dict = {
        "model":      selected_model,
        "api_key":    OPENROUTER_API_KEY,
        "base_url":   OPENROUTER_BASE_URL,
        "max_tokens": budget["max_tokens"],
        "temperature": 0 if (is_thinking_model or is_claude_thinking) else 0.1,
        "max_retries": 0,
        "default_headers": {
            "HTTP-Referer": "https://linda-financial-advisor.local",
            "X-Title": "Linda Financial Advisor",
        },
    }

    if is_thinking_model:
        llm_kwargs["extra_body"] = {
            "reasoning": {"max_tokens": budget["thinking_tokens"]},
            "provider":  {"allow_fallbacks": True},
        }
        _thinking_capture.content = ""
    elif is_claude_thinking:
        llm_kwargs["extra_body"] = {
            "thinking": {"type": "enabled", "budget_tokens": budget["thinking_tokens"]},
            "provider": {"data_collection": "deny", "allow_fallbacks": False},
        }
    else:
        llm_kwargs["extra_body"] = {
            "provider": {"data_collection": "deny", "allow_fallbacks": True},
        }

    llm = ThinkingChatOpenAI(**llm_kwargs) if is_thinking_model else ChatOpenAI(**llm_kwargs)

    agent = create_react_agent(
        model=llm,
        tools=user_tools + stateless_tools + tavily_tools + [get_thinking_log_tool],
        prompt=system_text,
    )
    agent._linda_recursion_limit   = recursion_limit
    agent._linda_selected_model    = selected_model
    agent._linda_is_thinking_model = is_thinking_model
    agent._linda_intents           = intents
    _build_meta[user_id] = {
        "is_thinking_model":  is_thinking_model,
        "is_claude_thinking": is_claude_thinking,
        "selected_model":     selected_model,
        "recursion_limit":    recursion_limit,
        "intents":            intents,
    }
    return agent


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


def _invoke_agent(agent, user_id: str, text: str, timeout_seconds: int = 180, _retry_count: int = 0) -> str:
    import threading

    _meta              = _build_meta.get(user_id, {})
    recursion_limit    = _meta.get('recursion_limit', 20)
    selected_model     = _meta.get('selected_model', 'unknown')
    is_thinking_model  = _meta.get('is_thinking_model', False)
    is_claude_thinking = _meta.get('is_claude_thinking', False)
    intents            = _meta.get('intents', ['GENERAL'])

    log.info("🤖 [Agent] user=%s model=%s limit=%d", user_id, selected_model, recursion_limit)
    log.info("   Input: %s...", text[:100])

    result_container = {"output": None, "error": None, "done": False, "tools_used": []}

    def run_agent():
        try:
            messages: list = [HumanMessage(content=text)]

            import time as _time
            for attempt in range(1, 4):
                try:
                    result = agent.invoke(
                        {"messages": messages},
                        config={"recursion_limit": recursion_limit},
                    )
                    break
                except Exception as exc:
                    if "tool_use_failed" in str(exc) and attempt < 3:
                        log.warning("⚠️ tool_use_failed attempt %d/3 — retrying", attempt)
                        _time.sleep(2)
                        continue
                    raise

            output_messages = result.get("messages", [])

            # Loop guard
            tool_call_count = sum(1 for msg in output_messages if hasattr(msg, "type") and msg.type == "tool")
            _loop_threshold = max(20, recursion_limit - 5)
            if tool_call_count > _loop_threshold:
                log.error("[LOOP GUARD] %d tool calls — possible loop", tool_call_count)
                result_container["output"] = "I ran into a loop trying to fetch your data. Please try again. — Linda 📊"
                return

            # Collect tools used
            seen_tools: list[str] = []
            for _msg in output_messages:
                _n = getattr(_msg, "name", None)
                if getattr(_msg, "type", None) == "tool" and _n and _n not in seen_tools:
                    seen_tools.append(_n)
            result_container["tools_used"] = seen_tools

            # Extract final AI response
            _final_ai_msg = None
            for msg in reversed(output_messages):
                if isinstance(msg, AIMessage) and msg.content:
                    extracted = _extract_text(msg.content)
                    if extracted:
                        result_container["output"] = extracted
                        _final_ai_msg = msg
                        log.info("✅ [Agent] Response: %d chars", len(extracted))
                        break
            if not result_container["output"]:
                result_container["error"] = "__EMPTY_RESPONSE__"
                return

            # Capture Claude extended thinking
            if is_claude_thinking and _final_ai_msg is not None:
                claude_thinking = ""
                raw_content = _final_ai_msg.content
                if isinstance(raw_content, list):
                    parts = [block.get("thinking", "") for block in raw_content
                             if isinstance(block, dict) and block.get("type") == "thinking"]
                    claude_thinking = "\n".join(parts)
                if not claude_thinking:
                    claude_thinking = getattr(_final_ai_msg, "additional_kwargs", {}).get("thinking", "") or ""
                if claude_thinking:
                    memory.save_thinking_log(user_id=user_id, query=text,
                                             intent=",".join(intents) if isinstance(intents, list) else intents,
                                             thinking_content=claude_thinking,
                                             final_response=result_container["output"],
                                             thinking_tokens_used=len(claude_thinking.split()),
                                             model_used=selected_model)
                    log.info("[CLAUDE THINKING] Stored %d tokens", len(claude_thinking.split()))

            # Capture Qwen3 thinking
            if is_thinking_model and _final_ai_msg is not None:
                # Try multiple sources for thinking content
                thinking_content = (
                    getattr(_thinking_capture, "content", "") or
                    getattr(_final_ai_msg, "additional_kwargs", {}).get("reasoning_content", "") or
                    getattr(_final_ai_msg, "additional_kwargs", {}).get("reasoning", "") or
                    ""
                )
                # Also check content blocks for thinking (OpenRouter returns it as part of content)
                if not thinking_content and hasattr(_final_ai_msg, "content") and isinstance(_final_ai_msg.content, list):
                    for block in _final_ai_msg.content:
                        if isinstance(block, dict):
                            # OpenRouter thinking models may return reasoning in different formats
                            if block.get("type") == "reasoning":
                                thinking_content = block.get("text", "") or block.get("reasoning", "")
                            elif block.get("type") == "thinking":
                                thinking_content = block.get("text", "") or block.get("thinking", "")
                _thinking_capture.content = ""
                if thinking_content:
                    memory.save_thinking_log(user_id=user_id, query=text,
                                             intent=",".join(intents) if isinstance(intents, list) else intents,
                                             thinking_content=thinking_content,
                                             final_response=result_container["output"],
                                             thinking_tokens_used=len(thinking_content.split()),
                                             model_used=selected_model)

        except Exception as exc:
            err_str = str(exc)
            is_unavailable = any(x in err_str for x in ["429", "RESOURCE_EXHAUSTED", "404", "No endpoints found", "500", "Internal Server Error"])
            if is_unavailable:
                failed_model = _build_meta.get(user_id, {}).get("selected_model", "")
                is_claude    = "claude" in failed_model or "anthropic" in failed_model
                is_trading   = any(i in ["TRADE_ENTRY", "TRADE_EXIT"] for i in _build_meta.get(user_id, {}).get("intents", []))
                if is_claude or is_trading:
                    log.error("❌ Claude unavailable for trading task", exc_info=True)
                    result_container["error"] = "__TRADING_MODEL_FAIL__"
                else:
                    log.error("❌ Model unavailable — rotating", exc_info=True)
                    _rotate_model(failed_model)
                    result_container["error"] = "__MODEL_FAIL__"
            elif "tool_use_failed" in err_str:
                result_container["error"] = "__TOOL_FAIL__"
            else:
                log.error("❌ [Agent] %s", type(exc).__name__, exc_info=True)
                result_container["error"] = err_str[:500]
        finally:
            result_container["done"] = True

    thread = threading.Thread(target=run_agent, daemon=True)
    thread.start()
    thread.join(timeout=timeout_seconds)

    if not result_container["done"]:
        log.error("❌ TIMEOUT after %ds", timeout_seconds)
        return "⏱️ I'm taking too long to think. The AI API may be slow. Try again in a moment!"

    _last_invocation_meta[user_id] = {
        "model":              selected_model,
        "tools_used":         result_container.get("tools_used", []),
        "is_thinking_model":  is_thinking_model,
        "is_claude_thinking": is_claude_thinking,
    }

    if result_container["error"] == "__EMPTY_RESPONSE__":
        if _retry_count == 0:
            log.warning("🔄 Empty response — retrying with MODEL_STANDARD")
            new_agent = build_agent(user_id, current_query=text, force_model=MODEL_STANDARD)
            return _invoke_agent(new_agent, user_id, text, timeout_seconds, _retry_count=1)
        return "I'm having trouble thinking right now. Try again!"
    if result_container["error"] == "__TOOL_FAIL__":
        return "😅 The AI got confused with tool calls — send your message again!\n\n— Linda 📊"
    if result_container["error"] == "__TRADING_MODEL_FAIL__":
        if _retry_count == 0:
            log.warning("🔄 Sonnet 4.6 failed — retrying with Sonnet 4.5")
            _orig_intents = _meta.get("intents", None)
            new_agent = build_agent(user_id, current_query=text, force_model=MODEL_HEAVY_SONNET_PREV, force_intents=_orig_intents)
            return _invoke_agent(new_agent, user_id, text, timeout_seconds, _retry_count=1)
        return "⚠️ My AI (Claude) is temporarily unavailable. I won't make trading decisions with backup models — too risky. Try again in a moment.\n\n— Linda 📊"
    if result_container["error"] == "__MODEL_FAIL__":
        new_model = _get_current_model()
        log.info("🔄 Retrying with rotated model: %s", new_model)
        new_agent = build_agent(user_id, current_query=text, force_model=new_model)
        return _invoke_agent(new_agent, user_id, text, timeout_seconds, _retry_count=_retry_count + 1)
    if result_container["error"]:
        return "⚠️ I ran into an issue. Please try again!"

    return result_container["output"]


def _log_model_usage(user_id: str, model: str, intents: list | str, query: str) -> None:
    try:
        from datetime import datetime, timezone
        intent_str = ",".join(intents) if isinstance(intents, list) else intents
        conn = memory._connect()
        conn.execute(
            "INSERT INTO model_usage_log (user_id, model_used, task_type, query_preview, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, model, intent_str, query[:100], datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
        conn.close()
    except Exception as exc:
        log.debug("Model usage log failed: %s", exc)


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

    # Extract and save recommendation if Linda gave a BUY/SELL/HOLD verdict
    try:
        from services.recommendation_parser import extract_and_save_recommendation
        extract_and_save_recommendation(user_id, response, text)
    except Exception:
        pass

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
