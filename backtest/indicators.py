"""
Technical indicators used by Linda's trading rules.
All functions operate on price lists (floats, oldest -> newest).
No external dependencies — pure Python math only.
"""

from __future__ import annotations


def calculate_rsi(prices: list[float], period: int = 14) -> float | None:
    """
    Standard RSI calculation.

    Args:
        prices: Price list, oldest first.
        period: RSI period (default 14).

    Returns:
        RSI value 0-100, or None if not enough data (< period + 1 prices).
    """
    if len(prices) < period + 1:
        return None

    # Use only the tail we need — keeps calculation efficient
    relevant = prices[-(period + 1):]

    gains = []
    losses = []
    for i in range(1, len(relevant)):
        delta = relevant[i] - relevant[i - 1]
        if delta > 0:
            gains.append(delta)
            losses.append(0.0)
        else:
            gains.append(0.0)
            losses.append(abs(delta))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return round(rsi, 2)


def calculate_trend(prices: list[float]) -> dict:
    """
    Calculate 7d, 30d, 90d percentage change from the current (last) price.

    Args:
        prices: Price list, oldest first.

    Returns:
        Dict with keys change_7d_pct, change_30d_pct, change_90d_pct.
        A key's value is None if there is not enough history for that period.
    """
    if not prices:
        return {"change_7d_pct": None, "change_30d_pct": None, "change_90d_pct": None}

    current = prices[-1]

    def pct_change(days: int) -> float | None:
        if len(prices) < days + 1:
            return None
        past_price = prices[-(days + 1)]
        if past_price == 0:
            return None
        return round(((current - past_price) / past_price) * 100, 2)

    return {
        "change_7d_pct":  pct_change(7),
        "change_30d_pct": pct_change(30),
        "change_90d_pct": pct_change(90),
    }


def calculate_support_resistance(prices: list[float], days: int = 90) -> dict:
    """
    Calculate support and resistance levels from recent price history.

    Args:
        prices: Price list, oldest first.
        days:   Number of recent days to consider (default 90).

    Returns:
        {"support": float, "resistance": float}
    """
    window = prices[-days:] if len(prices) >= days else prices
    if not window:
        return {"support": 0.0, "resistance": 0.0}
    return {
        "support":    min(window),
        "resistance": max(window),
    }


def calculate_rr_ratio(entry: float, target: float, stop_loss: float) -> float:
    """
    Calculate reward-to-risk ratio.

    R:R = (target - entry) / (entry - stop_loss)

    Args:
        entry:     Entry price.
        target:    Take-profit price.
        stop_loss: Stop-loss price.

    Returns:
        R:R ratio as a float. Returns 0.0 if stop_loss >= entry (invalid setup).
    """
    if stop_loss >= entry:
        return 0.0
    risk   = entry - stop_loss
    reward = target - entry
    if risk == 0:
        return 0.0
    return round(reward / risk, 2)


def check_pump(prices: list[float], threshold: float = 0.40) -> bool:
    """
    Detect if an asset has pumped more than `threshold` from 7 days ago.

    Args:
        prices:    Price list, oldest first.
        threshold: Fraction increase threshold (default 0.40 = 40%).

    Returns:
        True if current price is > threshold above the price 7 days ago.
    """
    if len(prices) < 8:
        return False
    price_7d_ago = prices[-8]
    current      = prices[-1]
    if price_7d_ago <= 0:
        return False
    return ((current - price_7d_ago) / price_7d_ago) >= threshold


def is_above_30d_average(prices: list[float], threshold: float = 0.15) -> bool:
    """
    Detect if current price is significantly above 30-day average ("chasing" detection).

    Args:
        prices:    Price list, oldest first.
        threshold: How far above the 30d average counts as chasing (default 0.15 = 15%).

    Returns:
        True if current price > 30d average * (1 + threshold).
    """
    if len(prices) < 30:
        return False
    window    = prices[-30:]
    avg_30d   = sum(window) / len(window)
    current   = prices[-1]
    if avg_30d <= 0:
        return False
    return current > avg_30d * (1.0 + threshold)
