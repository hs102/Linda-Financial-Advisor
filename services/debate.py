"""
Trade Debate Module
-------------------
Before every TRADE_ENTRY decision, two independent LLM analysts argue opposite sides
in parallel, then their conclusions are injected into the main Sonnet call.

Why separate calls:
  A single model told to argue both sides will unconsciously bias the bear case toward
  the conclusion it already wants to give. Separate calls force genuine commitment to
  each role — each analyst is wired to win their argument, not hedge toward a verdict.

Flow:
  1. extract_symbol()           — pull ticker from user query
  2. _fetch_debate_data()       — fetch RSI, MACD, F&G, price, volume in one shot
  3. _run_analyst() × 2        — parallel Gemini Flash calls (BULL and BEAR)
  4. run_trade_debate()         — returns formatted context string for system prompt injection
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import json
import requests

from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage

from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, MODEL_STANDARD, MODEL_LITE

log = logging.getLogger(__name__)

# ── Symbol extraction ─────────────────────────────────────────────

# Watchlist + common symbols — checked first (exact match, fast path)
_KNOWN_SYMBOLS: set[str] = {
    "BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "AVAX", "LINK",
    "MATIC", "DOT", "DOGE", "SHIB", "LTC", "ATOM", "UNI", "NEAR",
    "ICP", "FIL", "ALGO", "VET", "HBAR", "SAND", "MANA", "AXS",
    "THETA", "FTM", "ONE", "EGLD", "FLOW", "CAKE", "ENJ", "CHZ",
    "GRT", "BAT", "ZIL", "SUI", "APT", "ARB", "OP", "TON",
    "TRX", "ETC", "BCH", "PEPE", "WIF", "BONK", "FLOKI", "INJ",
    "FET", "RENDER", "TAO", "STX", "CFX", "ROSE",
}

# Words that look like tickers but are common English — skip them
_STOP_WORDS: set[str] = {
    "IS", "IN", "AT", "AN", "OR", "AND", "THE", "FOR", "TO", "OF",
    "BUY", "SELL", "NOW", "MY", "WHAT", "HOW", "SHOULD", "GOOD",
    "TIME", "GET", "DO", "IT", "ON", "IF", "ME", "AM", "I", "A",
    "SO", "UP", "OK", "GO", "NO", "YES", "HI", "CAN", "BE",
}


def extract_symbol(query: str) -> str | None:
    """
    Extract the most likely crypto symbol from a free-text query.
    Returns None if nothing identifiable is found.

    Examples:
      "should I buy ETH?" → "ETH"
      "is BTC a good entry now?" → "BTC"
      "analyze XRP for me" → "XRP"
    """
    upper_q = query.upper()

    # Fast path: exact match against known symbols (word-boundary aware)
    for sym in sorted(_KNOWN_SYMBOLS, key=len, reverse=True):  # longest first to prefer "AVAX" over "AV"
        if re.search(r"\b" + re.escape(sym) + r"\b", upper_q):
            return sym

    # Fallback: any 2–6 char all-uppercase word that isn't a stop word
    for candidate in re.findall(r"\b[A-Z]{2,6}\b", upper_q):
        if candidate not in _STOP_WORDS:
            return candidate

    return None


# ── Market data fetch ─────────────────────────────────────────────

def _calc_rsi(prices: list[float], period: int = 14) -> float | None:
    """Simple RSI(14) calculation."""
    if len(prices) < period + 1:
        return None
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(d, 0) for d in deltas[-period:]]
    losses = [abs(min(d, 0)) for d in deltas[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    return round(100 - (100 / (1 + avg_gain / avg_loss)), 1)


def _calc_macd(prices: list[float]) -> dict | None:
    """MACD(12,26,9)."""
    if len(prices) < 27:
        return None

    def ema(p: list[float], n: int) -> list[float]:
        k = 2.0 / (n + 1)
        result = [p[0]]
        for v in p[1:]:
            result.append(v * k + result[-1] * (1 - k))
        return result

    ema12 = ema(prices, 12)
    ema26 = ema(prices, 26)
    macd_vals = [ema12[i] - ema26[i] for i in range(len(ema26))]
    sig_vals = ema(macd_vals, 9)

    hist = round(macd_vals[-1] - sig_vals[-1], 6)
    prev_hist = round(macd_vals[-2] - sig_vals[-2], 6) if len(macd_vals) >= 2 else None

    if prev_hist is not None:
        if hist > 0 and prev_hist <= 0:
            signal = "bullish_crossover (strongest buy signal)"
        elif hist < 0 and prev_hist >= 0:
            signal = "bearish_crossover (strongest sell signal)"
        elif hist > 0:
            signal = "bullish - momentum positive"
        else:
            signal = "bearish - momentum negative"
    else:
        signal = "bullish" if hist > 0 else "bearish"

    return {"histogram": hist, "signal": signal}


def _fetch_debate_data(symbol: str) -> str | None:
    """
    Fetch all data the debate analysts need and format it as clean text.
    Returns None if we can't get even basic price data.
    """
    lines: list[str] = [f"=== Market Data: {symbol.upper()} ==="]

    # ── CoinGecko: historical prices ──────────────────────────────
    try:
        from services import crypto_prices as _cp
        raw = _cp.get_historical_prices(symbol, days=30)
        if raw:
            prices = [d["price"] for d in raw]
            volumes = [d.get("volume", 0) for d in raw if d.get("volume", 0) > 0]
            current = prices[-1]
            change_7d = round((prices[-1] - prices[-8]) / prices[-8] * 100, 2) if len(prices) >= 8 else None
            change_30d = round((prices[-1] - prices[-30]) / prices[-30] * 100, 2) if len(prices) >= 30 else None

            rsi = _calc_rsi(prices)
            macd = _calc_macd(prices)

            ma20 = sum(prices[-20:]) / 20 if len(prices) >= 20 else None
            ma20_pct = round((current - ma20) / ma20 * 100, 1) if ma20 else None

            vol_ratio = None
            if len(volumes) >= 7:
                recent_vol = sum(volumes[-3:]) / 3
                avg_vol = sum(volumes) / len(volumes)
                vol_ratio = round(recent_vol / avg_vol, 2) if avg_vol > 0 else None

            lines.append(f"Current Price: ${current:,.4f}")
            if change_7d is not None:
                lines.append(f"7d Change: {change_7d:+.2f}%")
            if change_30d is not None:
                lines.append(f"30d Change: {change_30d:+.2f}%")
            if rsi is not None:
                rsi_label = "oversold" if rsi < 35 else "overbought" if rsi > 70 else "neutral"
                lines.append(f"RSI(14): {rsi} - {rsi_label}")
            if macd:
                lines.append(f"MACD histogram: {macd['histogram']} - {macd['signal']}")
            if vol_ratio is not None:
                vol_label = "elevated (breakout)" if vol_ratio > 1.5 else "drying up (weak)" if vol_ratio < 0.7 else "normal"
                lines.append(f"Volume Ratio (3d vs avg): {vol_ratio}x - {vol_label}")
            if ma20_pct is not None:
                lines.append(f"vs MA20: {ma20_pct:+.1f}% ({'overextended' if ma20_pct > 15 else 'near/below MA20' if ma20_pct < -5 else 'near fair value'})")
        else:
            return None  # Can't run debate without price data
    except Exception as exc:
        log.warning("[DEBATE] price data fetch failed for %s: %s", symbol, exc)
        return None

    # ── ATR from Binance klines ────────────────────────────────────
    try:
        r = requests.get(
            "https://api.binance.com/api/v3/klines",
            params={"symbol": f"{symbol.upper()}USDT", "interval": "1d", "limit": 16},
            timeout=10,
        )
        if r.ok:
            candles = r.json()
            trs = []
            for i in range(1, len(candles)):
                h, l, pc = float(candles[i][2]), float(candles[i][3]), float(candles[i - 1][4])
                trs.append(max(h - l, abs(h - pc), abs(l - pc)))
            if len(trs) >= 14:
                atr14 = sum(trs[-14:]) / 14
                atr_pct = round(atr14 / float(candles[-1][4]) * 100, 2)
                stop_pct = round(atr_pct * 1.5, 2)
                lines.append(f"ATR(14): {atr_pct}% daily volatility -> ATR stop: {stop_pct}% below entry")
    except Exception as exc:
        log.debug("[DEBATE] ATR fetch skipped: %s", exc)

    # ── Fear & Greed ───────────────────────────────────────────────
    try:
        fg_r = requests.get("https://api.alternative.me/fng/?limit=1", timeout=8)
        if fg_r.ok:
            fg = fg_r.json()["data"][0]
            score = int(fg["value"])
            label = fg["value_classification"]
            lines.append(f"Fear & Greed Index: {score}/100 - {label}")
    except Exception as exc:
        log.debug("[DEBATE] F&G fetch skipped: %s", exc)

    return "\n".join(lines)


# ── Individual analyst call ───────────────────────────────────────

_BULL_SYSTEM = """\
You are an aggressive crypto BULL analyst. Your only job is to make the \
STRONGEST POSSIBLE CASE for buying {symbol} right now.

Rules (non-negotiable):
- Commit 100% to the bull case. You are wired to find reasons to buy.
- Use every piece of market data provided to support the case.
- Find the most favourable interpretation of every indicator.
- Give exactly 3–4 specific, data-backed points (not vague sentiment).
- End with one line: "Bull Conviction: HIGH / MEDIUM / LOW"
- Max 160 words. Be direct and punchy.
- DO NOT mention risks or hedge. That is the bear analyst's job.\
"""

_BEAR_SYSTEM = """\
You are a skeptical crypto BEAR analyst and risk manager. Your only job is to make \
the STRONGEST POSSIBLE CASE against buying {symbol} right now.

Rules (non-negotiable):
- Commit 100% to the bear case. Challenge every bullish signal aggressively.
- Use every piece of market data provided to find risks.
- Find the most unfavourable interpretation of every indicator.
- Always calculate: "If the ATR stop is hit, Yaseen loses X% of his position."
- Give exactly 3–4 specific, data-backed points (not vague FUD).
- End with one line: "Bear Conviction: HIGH / MEDIUM / LOW"
- Max 160 words. Be direct and skeptical.
- DO NOT mention positives or hedge. That is the bull analyst's job.\
"""


def _run_analyst(role: str, symbol: str, market_data: str) -> str:
    """Make a single LLM call for one analyst role (BULL or BEAR)."""
    system = (_BULL_SYSTEM if role == "BULL" else _BEAR_SYSTEM).format(symbol=symbol.upper())
    try:
        llm = ChatOpenAI(
            model=MODEL_STANDARD,
            api_key=OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL,
            max_tokens=300,
            temperature=0.3,   # slight creativity for distinct arguments, but mostly deterministic
            default_headers={
                "HTTP-Referer": "https://linda-financial-advisor.local",
                "X-Title": "Linda Financial Advisor - Debate",
            },
        )
        messages = [
            SystemMessage(content=system),
            HumanMessage(content=f"Here is the market data:\n\n{market_data}\n\nMake your case."),
        ]
        response = llm.invoke(messages)
        return response.content.strip()
    except Exception as exc:
        log.warning("[DEBATE] %s analyst failed for %s: %s", role, symbol, exc)
        return f"[{role} analysis unavailable — {exc}]"


# ── Unicode sanitiser ─────────────────────────────────────────────

def _sanitise(text: str) -> str:
    """Replace non-ASCII characters that break ASCII-encoded LLM pipelines."""
    return (
        text.replace("\u2014", "-")   # em dash —
            .replace("\u2013", "-")   # en dash -
            .replace("\u2192", "->")  # right arrow ->
            .replace("\u2190", "<-")  # left arrow <-
            .replace("\u00d7", "x")   # multiplication sign x
            .replace("\u2018", "'")   # left single quote
            .replace("\u2019", "'")   # right single quote
            .replace("\u201c", '"')   # left double quote
            .replace("\u201d", '"')   # right double quote
            .replace("\u2022", "-")   # bullet point
            .replace("\u2026", "...") # ellipsis
    )


# ── Facilitator ───────────────────────────────────────────────

_FACILITATOR_SYSTEM = """\
You are a neutral trade arbitrator. You receive a BULL case and a BEAR case for buying a crypto asset.
Your job: commit to which side's argument is stronger based purely on the data.
Output exactly 2 sentences:
1. Which side prevailed and the single most decisive data point (be specific — cite the number).
2. One-sentence acknowledgment of the losing side's strongest point and why it didn't win.
No hedging. No "it depends." Pick a side and commit.\
"""


def _run_facilitator(symbol: str, bull_case: str, bear_case: str, market_data: str) -> str:
    """
    Third LLM call — lightweight arbitrator that commits to which analyst won.
    Uses MODEL_LITE at temperature=0 for cheap, deterministic output.
    """
    try:
        llm = ChatOpenAI(
            model=MODEL_LITE,
            api_key=OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL,
            max_tokens=120,
            temperature=0,
            default_headers={
                "HTTP-Referer": "https://linda-financial-advisor.local",
                "X-Title": "Linda Financial Advisor - Facilitator",
            },
        )
        human_msg = (
            f"Asset: {symbol.upper()}\n\n"
            f"BULL CASE:\n{bull_case}\n\n"
            f"BEAR CASE:\n{bear_case}\n\n"
            f"Commit to which side is stronger. 2 sentences only."
        )
        response = llm.invoke([
            SystemMessage(content=_FACILITATOR_SYSTEM),
            HumanMessage(content=human_msg),
        ])
        return response.content.strip()
    except Exception as exc:
        log.warning("[DEBATE] Facilitator failed for %s: %s", symbol, exc)
        return ""


# ── Public entry point ────────────────────────────────────────────

def run_trade_debate(symbol: str, current_query: str, user_id: str | None = None,
                     triggered_by: str = "conversational") -> str | None:
    """
    Run parallel bull and bear analysis for a TRADE_ENTRY decision.

    Returns a formatted string ready to inject into the main agent's system prompt,
    or None if the symbol is unknown or data fetch fails.

    The two analysts run in parallel (concurrent.futures) to minimise latency.
    Each uses MODEL_STANDARD (Gemini Flash) — cheap and fast.
    The main Sonnet call then synthesizes the two independent perspectives.
    """
    sym = symbol or extract_symbol(current_query)
    if not sym:
        log.info("[DEBATE] No symbol found in query '%s' — skipping debate", current_query[:60])
        return None

    sym = sym.upper()
    log.info("[DEBATE] Starting bull vs bear debate for %s", sym)

    market_data = _fetch_debate_data(sym)
    if not market_data:
        log.warning("[DEBATE] Could not fetch data for %s — skipping debate", sym)
        return None

    # Sanitise market_data BEFORE passing to analysts — em dashes from MACD signal
    # strings crash the ASCII-encoded LangChain/OpenAI HTTP layer
    market_data = _sanitise(market_data)

    # Run bull and bear analysts in parallel
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        bull_future = pool.submit(_run_analyst, "BULL", sym, market_data)
        bear_future = pool.submit(_run_analyst, "BEAR", sym, market_data)
        try:
            bull_case = _sanitise(bull_future.result(timeout=35))
            bear_case = _sanitise(bear_future.result(timeout=35))
        except concurrent.futures.TimeoutError:
            log.warning("[DEBATE] Timeout waiting for analysts — skipping debate")
            return None

    log.info("[DEBATE] Debate complete for %s", sym)

    # Run facilitator — lightweight arbitrator that commits to winner (sequential, fast)
    facilitator_verdict = _sanitise(_run_facilitator(sym, bull_case, bear_case, market_data or ""))
    if facilitator_verdict:
        log.info("[DEBATE] Facilitator verdict for %s: %s", sym, facilitator_verdict[:80])

    # Persist to DB (non-blocking, best-effort)
    if user_id:
        try:
            from services.memory import save_debate_log
            save_debate_log(
                user_id=user_id,
                symbol=sym,
                bull_case=bull_case,
                bear_case=bear_case,
                market_data=market_data or "",
                triggered_by=triggered_by,
            )
        except Exception as exc:
            log.debug("[DEBATE] DB save failed (non-fatal): %s", exc)

    facilitator_block = (
        f"*FACILITATOR VERDICT:* {facilitator_verdict}\n\n"
        if facilitator_verdict else ""
    )

    return (
        f"## Independent Pre-Trade Debate: {sym}\n\n"
        f"Two analysts evaluated this trade independently and in parallel - "
        f"neither knew what the other would say.\n\n"
        f"{facilitator_block}"
        f"*BULL ANALYST - committed to the buy case:*\n{bull_case}\n\n"
        f"*BEAR ANALYST - committed to the risk case:*\n{bear_case}\n\n"
        f"*Your task:* The facilitator has committed to a winner above. You must either agree and "
        f"explain why, or disagree and cite the specific data point that overrides the facilitator's verdict. "
        f"Do NOT hedge. Your verdict must be decisive."
    )
