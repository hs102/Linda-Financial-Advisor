"""
Binance account API integration for Linda Financial Advisor.

Fetches live portfolio balances and trade history using HMAC-SHA256 signed requests.
Uses the TRADING key to read from the same account Linda trades on.

Endpoints used:
  GET /api/v3/account      — spot account balances
  GET /api/v3/myTrades     — trade history per symbol
  GET /api/v3/ticker/price — current market prices (no auth needed)
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from urllib.parse import urlencode

import requests

from config import BINANCE_TRADING_API_KEY, BINANCE_TRADING_SECRET_KEY

log = logging.getLogger(__name__)

BINANCE_BASE = "https://api.binance.com"

# Filter out "dust" — ignore balances worth less than this in USD
MIN_VALUE_USD = 1.0

# Assets treated as $1.00 USD (stablecoins)
STABLECOINS = {"USDT", "USDC", "BUSD", "TUSD", "DAI", "FDUSD", "UST"}

# Stripped keys (guard against accidental whitespace in b.env)
# Using TRADING keys to read from the same account Linda trades on
_API_KEY = BINANCE_TRADING_API_KEY.strip()
_SECRET_KEY = BINANCE_TRADING_SECRET_KEY.strip()


# ═══════════════════════════════════════════════════════════════
#  Auth helpers
# ═══════════════════════════════════════════════════════════════

def _server_time_ms() -> int:
    """Return Binance server time in milliseconds.

    Using server time instead of local time avoids 401 errors caused by
    clock skew (Binance rejects requests outside ±1 s of their clock).
    Falls back to local time if the request fails.
    """
    try:
        resp = requests.get(f"{BINANCE_BASE}/api/v3/time", timeout=5)
        resp.raise_for_status()
        return resp.json()["serverTime"]
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not fetch Binance server time (%s) — using local clock", exc)
        return int(time.time() * 1000)


def _sign(params: dict) -> str:
    """HMAC-SHA256 sign a parameter dict. Returns hex digest."""
    if not _SECRET_KEY:
        raise RuntimeError("BINANCE_SECRET_KEY is not set — check b.env in the parent directory.")
    query_string = urlencode(params)
    return hmac.new(
        _SECRET_KEY.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _headers() -> dict[str, str]:
    if not _API_KEY:
        raise RuntimeError("BINANCE_TRADING_API_KEY is not set — check b.env in the parent directory.")
    return {"X-MBX-APIKEY": _API_KEY}


def _raise_for_binance(resp: requests.Response) -> None:
    """Raise a descriptive RuntimeError for Binance API errors.

    Translates the most common error codes into actionable messages so
    the bot can surface them clearly to the user.
    """
    if resp.ok:
        return

    try:
        body = resp.json()
        code = body.get("code", 0)
        msg  = body.get("msg", resp.text)
    except Exception:  # noqa: BLE001
        code, msg = 0, resp.text

    if code == -2015 or resp.status_code == 401:
        try:
            pub_ip = requests.get("https://api.ipify.org?format=json", timeout=5).json()["ip"]
        except Exception:  # noqa: BLE001
            pub_ip = "<could not determine>"
        raise RuntimeError(
            f"Binance API key rejected (code {code}): {msg}.\n"
            f"Your current public IP is {pub_ip}.\n"
            "Fix: Log into Binance → API Management → Edit key → update IP whitelist "
            f"to {pub_ip} (or remove the whitelist for unrestricted access)."
        )
    if code == -1021:
        raise RuntimeError(
            "Binance timestamp out of range — system clock may be drifting. "
            "The code already uses Binance server time; if this persists, sync your OS clock."
        )
    resp.raise_for_status()


# ═══════════════════════════════════════════════════════════════
#  Price helpers (no auth required)
# ═══════════════════════════════════════════════════════════════

def _get_usdt_prices(assets: list[str]) -> dict[str, float]:
    """
    Fetch spot USDT prices for a list of asset symbols.
    - Stablecoins → $1.00 automatically.
    - Tries XUSDT pair first, then XBTC * BTCUSDT for obscure pairs.
    - Unknown assets default to $0.00 with a warning log.
    """
    prices: dict[str, float] = {}

    for asset in assets:
        if asset in STABLECOINS:
            prices[asset] = 1.0

    non_stables = [a for a in assets if a not in STABLECOINS]
    if not non_stables:
        return prices

    try:
        resp = requests.get(f"{BINANCE_BASE}/api/v3/ticker/price", timeout=10)
        resp.raise_for_status()
        ticker_map: dict[str, float] = {
            item["symbol"]: float(item["price"]) for item in resp.json()
        }

        btc_usd = ticker_map.get("BTCUSDT", 0.0)

        for asset in non_stables:
            usdt_pair = f"{asset}USDT"
            btc_pair = f"{asset}BTC"

            if usdt_pair in ticker_map:
                prices[asset] = ticker_map[usdt_pair]
            elif btc_pair in ticker_map and btc_usd:
                # Convert via BTC (e.g. XBTC pair × BTC/USD)
                prices[asset] = ticker_map[btc_pair] * btc_usd
            else:
                prices[asset] = 0.0
                log.debug("No USDT price found for %s — defaulting to $0", asset)

    except Exception as exc:
        log.error("Failed to fetch Binance ticker prices: %s", exc)

    return prices


# ═══════════════════════════════════════════════════════════════
#  Public API
# ═══════════════════════════════════════════════════════════════

def get_account_balances() -> list[dict]:
    """
    Return all Binance spot holdings with live USD values.

    Filters out dust (<$1 USD). Sorted by value descending.

    Each item:
        symbol      — asset ticker (e.g. "BTC")
        quantity    — total qty (free + locked)
        price_usd   — live spot price in USD
        value_usd   — total holding value in USD
        free        — available (not in open order)
        locked      — in open orders
    """
    params: dict = {
        "timestamp": _server_time_ms(),
        "recvWindow": 10_000,  # 10 s tolerance — avoids spurious -1021 errors
    }
    params["signature"] = _sign(params)

    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/account",
        headers=_headers(),
        params=params,
        timeout=15,
    )
    _raise_for_binance(resp)
    data = resp.json()

    raw = [
        b for b in data.get("balances", [])
        if float(b["free"]) + float(b["locked"]) > 0
    ]

    if not raw:
        return []

    prices = _get_usdt_prices([b["asset"] for b in raw])

    holdings: list[dict] = []
    for b in raw:
        asset = b["asset"]
        qty = float(b["free"]) + float(b["locked"])
        price = prices.get(asset, 0.0)
        value_usd = qty * price

        if value_usd >= MIN_VALUE_USD:
            holdings.append({
                "symbol": asset,
                "quantity": round(qty, 8),
                "price_usd": round(price, 6),
                "value_usd": round(value_usd, 2),
                "free": round(float(b["free"]), 8),
                "locked": round(float(b["locked"]), 8),
            })

    holdings.sort(key=lambda x: x["value_usd"], reverse=True)
    log.info("Binance: fetched %d holdings, total $%.2f",
             len(holdings), sum(h["value_usd"] for h in holdings))
    return holdings


def get_trade_history(symbol: str, limit: int = 10) -> list[dict]:
    """
    Return recent trades for a given asset on Binance.

    Pass the base asset only — e.g. "BTC", "ETH", "SOL".
    If user passes "BTCUSDT" that works too (handled automatically).
    limit: 1–500 (capped at 500 by Binance API).

    Each trade:
        symbol          — e.g. "BTCUSDT"
        side            — "BUY" or "SELL"
        quantity        — base asset qty
        price           — fill price in USDT
        total_usdt      — quote qty (price × qty)
        commission      — fee paid
        commission_asset— fee asset (usually BNB or base asset)
        time_ms         — Unix ms timestamp
    """
    sym = symbol.upper()
    # Normalise: user may pass "BTC", "BTCUSDT" — always use "BTCUSDT" form
    if sym.endswith("USDT"):
        pair = sym
    else:
        pair = sym + "USDT"

    params: dict = {
        "symbol": pair,
        "limit": min(limit, 500),
        "timestamp": _server_time_ms(),
        "recvWindow": 10_000,
    }
    params["signature"] = _sign(params)

    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/myTrades",
        headers=_headers(),
        params=params,
        timeout=15,
    )
    _raise_for_binance(resp)

    return [
        {
            "symbol": t["symbol"],
            "side": "BUY" if t["isBuyer"] else "SELL",
            "quantity": float(t["qty"]),
            "price": float(t["price"]),
            "total_usdt": float(t["quoteQty"]),
            "commission": float(t["commission"]),
            "commission_asset": t["commissionAsset"],
            "time_ms": t["time"],
        }
        for t in resp.json()
    ]
