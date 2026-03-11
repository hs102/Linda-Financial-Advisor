"""
Stock price service using yfinance.
Provides live quotes, historical data, and basic fundamentals.
"""

from __future__ import annotations

import logging
from typing import Any

import yfinance as yf

log = logging.getLogger(__name__)


def get_stock_price(symbol: str) -> dict[str, Any] | None:
    """
    Fetch current price, day change, 52-week range, market cap,
    and sector for a single stock ticker.
    """
    try:
        ticker = yf.Ticker(symbol.upper().strip())
        info = ticker.info
        if not info or info.get("regularMarketPrice") is None:
            # Try fast_info as fallback
            fast = ticker.fast_info
            if not fast:
                return None
            return {
                "symbol": symbol.upper(),
                "name": symbol.upper(),
                "price": getattr(fast, "last_price", 0) or 0,
                "change_pct": 0,
                "market_cap": getattr(fast, "market_cap", 0) or 0,
                "sector": "Unknown",
                "industry": "Unknown",
                "52w_high": getattr(fast, "year_high", 0) or 0,
                "52w_low": getattr(fast, "year_low", 0) or 0,
            }

        price = info.get("regularMarketPrice") or info.get("currentPrice", 0)
        prev_close = info.get("regularMarketPreviousClose", price)
        change_pct = ((price - prev_close) / prev_close * 100) if prev_close else 0

        return {
            "symbol": info.get("symbol", symbol.upper()),
            "name": info.get("shortName", symbol.upper()),
            "price": price,
            "change_pct": round(change_pct, 2),
            "market_cap": info.get("marketCap", 0),
            "sector": info.get("sector", "Unknown"),
            "industry": info.get("industry", "Unknown"),
            "52w_high": info.get("fiftyTwoWeekHigh", 0),
            "52w_low": info.get("fiftyTwoWeekLow", 0),
            "pe_ratio": info.get("trailingPE"),
            "dividend_yield": info.get("dividendYield"),
            "currency": info.get("currency", "USD"),
        }
    except Exception as exc:
        log.error("yfinance error for %s: %s", symbol, exc)
        return None


def get_stock_prices_bulk(symbols: list[str]) -> list[dict[str, Any]]:
    """Fetch info for multiple tickers."""
    results = []
    for s in symbols:
        info = get_stock_price(s)
        if info:
            results.append(info)
    return results


def get_historical_data(
    symbol: str, period: str = "3mo", interval: str = "1d"
) -> list[dict[str, Any]]:
    """
    Return historical OHLCV data for a stock.
    period: 7d, 1mo, 3mo, 6mo, 1y, etc.
    """
    try:
        ticker = yf.Ticker(symbol.upper().strip())
        df = ticker.history(period=period, interval=interval)
        if df.empty:
            return []
        records = []
        for date, row in df.iterrows():
            records.append(
                {
                    "date": str(date.date()),
                    "open": round(row["Open"], 4),
                    "high": round(row["High"], 4),
                    "low": round(row["Low"], 4),
                    "close": round(row["Close"], 4),
                    "volume": int(row["Volume"]),
                }
            )
        return records
    except Exception as exc:
        log.error("yfinance history error for %s: %s", symbol, exc)
        return []


def compute_trend(symbol: str) -> dict[str, Any]:
    """
    Compute 7-day, 30-day, and 90-day price change percentages
    for a stock ticker.
    """
    try:
        ticker = yf.Ticker(symbol.upper().strip())
        df = ticker.history(period="3mo", interval="1d")
        if df.empty or len(df) < 2:
            return {"symbol": symbol.upper(), "error": "Not enough data"}

        current = df["Close"].iloc[-1]
        changes: dict[str, Any] = {"symbol": symbol.upper(), "price": round(current, 4)}

        for label, n_days in [("7d", 7), ("30d", 30), ("90d", 90)]:
            if len(df) > n_days:
                past = df["Close"].iloc[-(n_days + 1)]
                pct = (current - past) / past * 100
                changes[f"change_{label}_pct"] = round(pct, 2)
            else:
                changes[f"change_{label}_pct"] = None

        return changes
    except Exception as exc:
        log.error("trend error for %s: %s", symbol, exc)
        return {"symbol": symbol.upper(), "error": str(exc)}


def format_stock_summary(info: dict[str, Any]) -> str:
    """Turn a stock info dict into a WhatsApp-friendly string."""
    if not info:
        return "❌ Could not fetch stock data."
    parts = [
        f"*{info['name']}* ({info['symbol']})",
        f"💲 Price: ${info['price']:,.2f}",
        f"Day: {info.get('change_pct', 0):+.2f}%",
        f"Sector: {info.get('sector', 'N/A')}",
        f"MCap: ${info.get('market_cap', 0):,.0f}",
    ]
    if info.get("pe_ratio"):
        parts.append(f"P/E: {info['pe_ratio']:.1f}")
    return "\n".join(parts)
