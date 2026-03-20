"""
CryptoPanic social sentiment integration.

Fetches news sentiment for crypto assets via vote counts (bullish/bearish/important).
Free API — no paid plan required.

API docs: https://cryptopanic.com/developers/api/
Cache TTL: 2h (sentiment doesn't change minute-to-minute).
"""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

from config import CRYPTOPANIC_API_KEY

log = logging.getLogger(__name__)

# ── In-memory cache (2h TTL) ─────────────────────────────────
_cache: dict[str, tuple[dict, float]] = {}
_CACHE_TTL_SECONDS = 7200  # 2 hours

_UNAVAILABLE = {"signal": "unavailable", "source": "unavailable"}


def get_social_sentiment(symbol: str) -> dict[str, Any]:
    """
    Fetch news-based sentiment for a crypto symbol from CryptoPanic.

    Derives sentiment from vote ratios on the latest 20 hot news items:
      - positive_votes / total_votes > 0.55  → "positive"
      - negative_votes / total_votes > 0.45  → "negative"
      - else                                 → "neutral"

    Returns:
        {
            "symbol":           str,
            "sentiment":        float | None,   # 0-1 ratio of positive votes
            "positive_votes":   int,
            "negative_votes":   int,
            "important_votes":  int,
            "news_count":       int,            # articles found in last 24h
            "signal":           str,            # "positive" | "neutral" | "negative" | "unavailable"
            "note":             str,
            "source":           str,            # "cryptopanic" | "unavailable"
        }
    """
    symbol = symbol.upper().strip()

    # ── Cache check ───────────────────────────────────────────
    if symbol in _cache:
        data, fetched_at = _cache[symbol]
        if time.time() - fetched_at < _CACHE_TTL_SECONDS:
            log.debug("[SENTIMENT] Cache hit for %s", symbol)
            return data

    if not CRYPTOPANIC_API_KEY:
        return _unavailable(symbol, "CRYPTOPANIC_API_KEY not set in .env")

    try:
        r = requests.get(
            "https://cryptopanic.com/api/v1/posts/",
            params={
                "auth_token": CRYPTOPANIC_API_KEY,
                "currencies": symbol,
                "filter":     "hot",
                "public":     "true",
            },
            timeout=10,
        )
        if r.status_code == 401:
            return _unavailable(symbol, "invalid API key")
        if r.status_code == 429:
            log.warning("[SENTIMENT] CryptoPanic rate-limited for %s", symbol)
            return _unavailable(symbol, "rate-limited")
        r.raise_for_status()

        results = r.json().get("results", [])
        if not results:
            result = _unavailable(symbol, "no news found")
            _cache[symbol] = (result, time.time())
            return result

        pos = neg = imp = 0
        for item in results:
            votes = item.get("votes", {})
            pos += votes.get("positive", 0)
            neg += votes.get("negative", 0)
            imp += votes.get("important", 0)

        total = pos + neg
        sentiment_ratio = round(pos / total, 3) if total > 0 else 0.5

        if total == 0:
            signal = "neutral"
        elif sentiment_ratio > 0.55:
            signal = "positive"
        elif sentiment_ratio < 0.45:
            signal = "negative"
        else:
            signal = "neutral"

        note = (
            f"{symbol} news sentiment: {signal.upper()} | "
            f"Votes — 👍 {pos} positive / 👎 {neg} negative / ❗ {imp} important | "
            f"{len(results)} articles analysed"
        )
        if signal == "negative":
            note += " — Bearish news flow: consider downgrading confidence by 1 point."
        elif signal == "positive":
            note += " — Bullish news flow: slight confidence boost applicable."

        result = {
            "symbol":          symbol,
            "sentiment":       sentiment_ratio,
            "positive_votes":  pos,
            "negative_votes":  neg,
            "important_votes": imp,
            "news_count":      len(results),
            "signal":          signal,
            "note":            note,
            "source":          "cryptopanic",
        }
        _cache[symbol] = (result, time.time())
        log.info("[SENTIMENT] %s → %s (pos=%d neg=%d imp=%d, %d articles)",
                 symbol, signal, pos, neg, imp, len(results))
        return result

    except requests.exceptions.Timeout:
        log.warning("[SENTIMENT] CryptoPanic timeout for %s", symbol)
        return _unavailable(symbol, "timeout")
    except Exception as exc:
        log.warning("[SENTIMENT] get_social_sentiment(%s) failed: %s", symbol, exc)
        return _unavailable(symbol, str(exc))


def _unavailable(symbol: str, reason: str) -> dict[str, Any]:
    return {
        "symbol":          symbol,
        "sentiment":       None,
        "positive_votes":  None,
        "negative_votes":  None,
        "important_votes": None,
        "news_count":      0,
        "signal":          "unavailable",
        "note":            f"Social sentiment unavailable for {symbol} ({reason}). Proceed without it.",
        "source":          "unavailable",
    }
