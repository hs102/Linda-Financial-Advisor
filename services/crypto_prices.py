"""
Crypto price client — Binance primary, CoinGecko fallback.

Binance public endpoints are faster, have no rate limits for basic use,
and return OHLCV data ideal for technical analysis.
CoinGecko is used as fallback and for trending coins (Binance has no equivalent).

Primary → Fallback:
  get_price            → Binance ticker  → CoinGecko /coins/markets
  get_historical_prices → Binance klines → CoinGecko /market_chart
  get_trending          → CoinGecko only (no Binance equivalent)
"""

from __future__ import annotations

import logging
from typing import Any

import requests

from config import COINGECKO_BASE_URL

BINANCE_BASE = "https://api.binance.com"

log = logging.getLogger(__name__)

# ── Mapping of common ticker symbols → CoinGecko IDs ────────
_SYMBOL_TO_ID: dict[str, str] = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "SOL": "solana",
    "BNB": "binancecoin",
    "XRP": "ripple",
    "ADA": "cardano",
    "DOGE": "dogecoin",
    "AVAX": "avalanche-2",
    "DOT": "polkadot",
    "MATIC": "matic-network",
    "LINK": "chainlink",
    "UNI": "uniswap",
    "ATOM": "cosmos",
    "LTC": "litecoin",
    "NEAR": "near",
    "ARB": "arbitrum",
    "OP": "optimism",
    "APT": "aptos",
    "SUI": "sui",
    "SHIB": "shiba-inu",
    "PEPE": "pepe",
    "TRX": "tron",
    "TON": "the-open-network",
    "ICP": "internet-computer",
    "FIL": "filecoin",
    "RENDER": "render-token",
    "INJ": "injective-protocol",
    "FET": "fetch-ai",
    "USDT": "tether",
    "USDC": "usd-coin",
}

SESSION = requests.Session()
SESSION.headers.update({"Accept": "application/json"})

_BINANCE_SESSION = requests.Session()
_BINANCE_SESSION.headers.update({"Accept": "application/json"})


def _get(endpoint: str, params: dict | None = None) -> tuple[Any, bool]:
    """
    Low-level CoinGecko GET. Returns (data, rate_limited).
    rate_limited=True when CoinGecko returns 429 so callers can route to fallback.
    """
    url = f"{COINGECKO_BASE_URL}{endpoint}"
    try:
        r = SESSION.get(url, params=params or {}, timeout=15)
        if r.status_code == 429:
            log.warning("CoinGecko rate-limited (429) — will use Binance fallback")
            return None, True
        r.raise_for_status()
        return r.json(), False
    except requests.RequestException as exc:
        log.error("CoinGecko request failed: %s", exc)
        return None, False


# ── Binance fallback helpers (public endpoints, no API key) ──────────────────

def _binance_price(symbol: str) -> dict[str, Any] | None:
    """Fetch current price from Binance public ticker endpoint."""
    pair = f"{symbol.upper()}USDT"
    try:
        r = _BINANCE_SESSION.get(
            f"{BINANCE_BASE}/api/v3/ticker/24hr",
            params={"symbol": pair},
            timeout=10,
        )
        r.raise_for_status()
        d = r.json()
        price = float(d.get("lastPrice", 0))
        if price == 0:
            return None
        return {
            "symbol": symbol.upper(),
            "name":   symbol.upper(),
            "price":  price,
            "market_cap": 0,
            "volume_24h": float(d.get("quoteVolume", 0)),
            "change_24h_pct": float(d.get("priceChangePercent", 0)),
            "change_7d_pct":  0,
            "change_30d_pct": 0,
            "ath": 0,
            "ath_change_pct": 0,
            "source": "binance_fallback",
        }
    except Exception as exc:
        log.warning("Binance price fallback failed for %s: %s", symbol, exc)
        return None


def _binance_history(symbol: str, days: int = 30) -> list[dict[str, Any]]:
    """Fetch daily OHLCV from Binance klines — mirrors get_historical_prices output."""
    pair = f"{symbol.upper()}USDT"
    try:
        r = _BINANCE_SESSION.get(
            f"{BINANCE_BASE}/api/v3/klines",
            params={"symbol": pair, "interval": "1d", "limit": min(days + 1, 1000)},
            timeout=15,
        )
        r.raise_for_status()
        result = []
        for k in r.json():
            result.append({
                "timestamp": k[0],         # open_time ms
                "price":     float(k[4]),   # close price
                "volume":    float(k[5]),   # base asset volume
            })
        log.info("Binance klines fallback: got %d candles for %s", len(result), symbol)
        return result
    except Exception as exc:
        log.warning("Binance klines fallback failed for %s: %s", symbol, exc)
        return []


def resolve_id(symbol: str) -> str:
    """Resolve a ticker symbol to a CoinGecko coin ID."""
    symbol = symbol.upper().strip()
    if symbol in _SYMBOL_TO_ID:
        return _SYMBOL_TO_ID[symbol]
    # Try the /search endpoint as a fallback
    data, _ = _get("/search", {"query": symbol})
    if data and data.get("coins"):
        coin_id = data["coins"][0]["id"]
        _SYMBOL_TO_ID[symbol] = coin_id  # cache it
        return coin_id
    return symbol.lower()


def get_price(symbol: str) -> dict[str, Any] | None:
    """
    Get the current price, 24h change, market cap, and volume for a single symbol.
    Binance primary (fast, no rate limit) → CoinGecko fallback (richer metadata).
    """
    # Primary: Binance ticker
    result = _binance_price(symbol)
    if result:
        # Supplement with CoinGecko for 7d/30d/market_cap if Binance succeeded
        try:
            coin_id = resolve_id(symbol)
            cg_data, _ = _get(
                "/coins/markets",
                {
                    "vs_currency": "usd",
                    "ids": coin_id,
                    "sparkline": "false",
                    "price_change_percentage": "7d,30d",
                },
            )
            if cg_data and isinstance(cg_data, list) and cg_data:
                c = cg_data[0]
                result["market_cap"]     = c.get("market_cap", 0)
                result["change_7d_pct"]  = c.get("price_change_percentage_7d_in_currency", 0)
                result["change_30d_pct"] = c.get("price_change_percentage_30d_in_currency", 0)
                result["ath"]            = c.get("ath", 0)
                result["ath_change_pct"] = c.get("ath_change_percentage", 0)
        except Exception:
            pass  # Binance data is good enough without CoinGecko supplement
        return result

    # Fallback: CoinGecko
    coin_id = resolve_id(symbol)
    data, _ = _get(
        "/coins/markets",
        {
            "vs_currency": "usd",
            "ids": coin_id,
            "sparkline": "false",
            "price_change_percentage": "24h,7d,30d",
        },
    )
    if not data or not isinstance(data, list) or len(data) == 0:
        return None
    c = data[0]
    return {
        "symbol": c.get("symbol", symbol).upper(),
        "name": c.get("name", symbol),
        "price": c.get("current_price", 0),
        "market_cap": c.get("market_cap", 0),
        "volume_24h": c.get("total_volume", 0),
        "change_24h_pct": c.get("price_change_percentage_24h", 0),
        "change_7d_pct": c.get("price_change_percentage_7d_in_currency", 0),
        "change_30d_pct": c.get("price_change_percentage_30d_in_currency", 0),
        "ath": c.get("ath", 0),
        "ath_change_pct": c.get("ath_change_percentage", 0),
    }


def get_prices_bulk(symbols: list[str]) -> list[dict[str, Any]]:
    """Fetch prices for multiple symbols. Binance primary, CoinGecko fallback."""
    results = []
    binance_failed: list[str] = []
    for s in symbols:
        fb = _binance_price(s)
        if fb:
            results.append(fb)
        else:
            binance_failed.append(s)

    if binance_failed:
        # Fallback to CoinGecko for any symbols Binance couldn't serve
        ids_str = ",".join(resolve_id(s) for s in binance_failed)
        data, _ = _get(
            "/coins/markets",
            {
                "vs_currency": "usd",
                "ids": ids_str,
                "sparkline": "false",
                "price_change_percentage": "24h,7d,30d",
            },
        )
        if data and isinstance(data, list):
            for c in data:
                results.append({
                    "symbol": c.get("symbol", "").upper(),
                    "name": c.get("name", ""),
                    "price": c.get("current_price", 0),
                    "market_cap": c.get("market_cap", 0),
                    "volume_24h": c.get("total_volume", 0),
                    "change_24h_pct": c.get("price_change_percentage_24h", 0),
                    "change_7d_pct": c.get("price_change_percentage_7d_in_currency", 0),
                    "change_30d_pct": c.get("price_change_percentage_30d_in_currency", 0),
                })
    return results


def get_historical_prices(symbol: str, days: int = 30) -> list[dict[str, Any]]:
    """
    Return daily [timestamp, price, volume] records for the last `days` days.
    Binance klines primary (OHLCV, faster) → CoinGecko fallback.
    """
    # Primary: Binance klines
    result = _binance_history(symbol, days)
    if result:
        return result

    # Fallback: CoinGecko
    coin_id = resolve_id(symbol)
    data, _ = _get(
        f"/coins/{coin_id}/market_chart",
        {"vs_currency": "usd", "days": str(days), "interval": "daily"},
    )
    if not data or "prices" not in data:
        return []
    prices  = data["prices"]
    volumes = data.get("total_volumes", [])
    result  = []
    for i, p in enumerate(prices):
        entry: dict[str, Any] = {"timestamp": p[0], "price": p[1]}
        if i < len(volumes):
            entry["volume"] = volumes[i][1]
        result.append(entry)
    return result


def get_trending() -> list[dict[str, Any]]:
    """Return the top-7 trending coins on CoinGecko right now."""
    data, _ = _get("/search/trending")
    if not data or "coins" not in data:
        return []
    return [
        {
            "symbol": c["item"].get("symbol", "").upper(),
            "name": c["item"].get("name", ""),
            "market_cap_rank": c["item"].get("market_cap_rank"),
        }
        for c in data["coins"]
    ]


def get_btc_regime() -> dict[str, Any]:
    """
    Compute BTC's market regime using the 50-day vs 200-day MA (Golden/Death Cross).

    Returns:
        {
            "regime": "BULL" | "BEAR" | "NEUTRAL",
            "ma50":   float,   # 50-day moving average price
            "ma200":  float,   # 200-day moving average price
            "cross":  "golden" | "death" | "none",
            "gap_pct": float,  # (ma50 - ma200) / ma200 * 100 — how far apart the MAs are
        }
    NEUTRAL is returned when data is insufficient or the fetch fails.
    """
    try:
        history = _binance_history("BTC", days=210)  # extra buffer in case some candles missing
        if not history or len(history) < 201:
            log.warning("[REGIME] Insufficient BTC history (%d candles) — returning NEUTRAL", len(history) if history else 0)
            return {"regime": "NEUTRAL", "ma50": 0.0, "ma200": 0.0, "cross": "none", "gap_pct": 0.0}

        prices = [d["price"] for d in history]
        ma50  = sum(prices[-50:])  / 50
        ma200 = sum(prices[-200:]) / 200
        gap_pct = round((ma50 - ma200) / ma200 * 100, 2)

        if ma50 > ma200:
            regime = "BULL"
            cross  = "golden"
        elif ma50 < ma200:
            regime = "BEAR"
            cross  = "death"
        else:
            regime = "NEUTRAL"
            cross  = "none"

        log.info("[REGIME] BTC regime=%s | MA50=%.0f | MA200=%.0f | gap=%.2f%%", regime, ma50, ma200, gap_pct)
        return {"regime": regime, "ma50": round(ma50, 2), "ma200": round(ma200, 2),
                "cross": cross, "gap_pct": gap_pct}
    except Exception as exc:
        log.warning("[REGIME] get_btc_regime failed (returning NEUTRAL): %s", exc)
        return {"regime": "NEUTRAL", "ma50": 0.0, "ma200": 0.0, "cross": "none", "gap_pct": 0.0}


def get_price_correlation(symbol_a: str, symbol_b: str, days: int = 30) -> float | None:
    """
    Compute the Pearson correlation between two coins' daily closing prices over `days`.

    Returns a float in [-1, 1], or None if data cannot be fetched.
    Pure-Python, no numpy required (30 data points is trivially fast).
    """
    try:
        hist_a = _binance_history(symbol_a, days=days + 2)
        hist_b = _binance_history(symbol_b, days=days + 2)

        if not hist_a or not hist_b or len(hist_a) < days or len(hist_b) < days:
            return None

        # Align to same length using the most recent `days` candles
        prices_a = [d["price"] for d in hist_a[-days:]]
        prices_b = [d["price"] for d in hist_b[-days:]]
        n = min(len(prices_a), len(prices_b))
        prices_a = prices_a[-n:]
        prices_b = prices_b[-n:]

        if n < 5:
            return None

        mean_a = sum(prices_a) / n
        mean_b = sum(prices_b) / n

        cov   = sum((prices_a[i] - mean_a) * (prices_b[i] - mean_b) for i in range(n))
        var_a = sum((v - mean_a) ** 2 for v in prices_a)
        var_b = sum((v - mean_b) ** 2 for v in prices_b)

        denom = (var_a * var_b) ** 0.5
        if denom == 0:
            return None
        return round(cov / denom, 4)
    except Exception as exc:
        log.warning("get_price_correlation(%s, %s) failed: %s", symbol_a, symbol_b, exc)
        return None


def format_crypto_summary(info: dict[str, Any]) -> str:
    """Turn a price dict into a short WhatsApp-friendly summary."""
    if not info:
        return "❌ Could not fetch crypto data."
    return (
        f"*{info['name']}* ({info['symbol']})\n"
        f"💲 Price: ${info['price']:,.4f}\n"
        f"24h: {info.get('change_24h_pct', 0):+.2f}% | "
        f"7d: {info.get('change_7d_pct', 0):+.2f}% | "
        f"30d: {info.get('change_30d_pct', 0):+.2f}%\n"
        f"🏦 MCap: ${info.get('market_cap', 0):,.0f}"
    )
