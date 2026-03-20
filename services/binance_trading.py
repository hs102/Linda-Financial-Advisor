"""
Binance SPOT trading execution engine for Linda Financial Advisor.

Separate from the read-only binance.py — uses a dedicated trading API key
with SPOT trading permission.

Endpoints:
  POST /api/v3/order          — place market / limit orders
  POST /api/v3/order/oco      — one-cancels-other (take-profit + stop-loss)
  DELETE /api/v3/order        — cancel an open order
  GET  /api/v3/order          — check order status
  GET  /api/v3/openOrders     — list all open orders
  GET  /api/v3/exchangeInfo   — get symbol filters (stepSize, minQty, minNotional)
  GET  /api/v3/klines         — historical OHLCV candles (for backtesting)

Prerequisites:
  Set BINANCE_TRADING_API_KEY and BINANCE_TRADING_SECRET_KEY in b.env.
  The key MUST have "Spot & Margin Trading" permission enabled in Binance API Management.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import time
from urllib.parse import urlencode

import requests

from config import (
    BINANCE_TRADING_API_KEY,
    BINANCE_TRADING_SECRET_KEY,
    DEFAULT_STOP_LOSS_PCT,
)

log = logging.getLogger(__name__)

BINANCE_BASE = "https://api.binance.com"

_TRADING_KEY    = BINANCE_TRADING_API_KEY.strip()
_TRADING_SECRET = BINANCE_TRADING_SECRET_KEY.strip()

# Cache exchange info (symbol filters) to avoid hammering the API
_exchange_info_cache: dict[str, dict] = {}


# ═══════════════════════════════════════════════════════════════
#  Auth helpers  (duplicated from binance.py — avoids circular import)
# ═══════════════════════════════════════════════════════════════

def _server_time_ms() -> int:
    try:
        resp = requests.get(f"{BINANCE_BASE}/api/v3/time", timeout=5)
        resp.raise_for_status()
        return resp.json()["serverTime"]
    except Exception as exc:
        log.warning("Binance server time fetch failed (%s) — using local clock", exc)
        return int(time.time() * 1000)


def _sign(params: dict) -> str:
    if not _TRADING_SECRET:
        raise RuntimeError(
            "BINANCE_TRADING_SECRET_KEY is not set. "
            "Add it to b.env — create a new Binance API key with Spot trading enabled."
        )
    qs = urlencode(params)
    return hmac.new(_TRADING_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()


def _headers() -> dict:
    if not _TRADING_KEY:
        raise RuntimeError(
            "BINANCE_TRADING_API_KEY is not set. "
            "Add it to b.env — create a new Binance API key with Spot trading enabled."
        )
    return {"X-MBX-APIKEY": _TRADING_KEY}


def _raise_for_binance(resp: requests.Response) -> None:
    if resp.ok:
        return
    try:
        body = resp.json()
        code = body.get("code", 0)
        msg  = body.get("msg", resp.text)
    except Exception:
        code, msg = 0, resp.text

    # Decode the most common trading errors into actionable messages
    error_map = {
        -2010: "Insufficient balance — not enough USDT to place this order.",
        -2011: "Order not found — it may have already been filled or cancelled.",
        -2018: "Insufficient balance for requested action.",
        -2021: "Stop price would trigger immediately — adjust stop price further from current price.",
        -1013: "Order quantity is too small — below Binance's minimum lot size.",
        -1111: "Quantity precision too high — round to the stepSize for this pair.",
        -1100: "Invalid parameter — check symbol, quantity, or price format.",
        -1121: f"Invalid trading pair symbol: {msg}",
        -2015: "API key rejected — check IP whitelist in Binance API Management.",
        -1021: "Timestamp out of range — server clock drift. Try again.",
    }
    if code in error_map:
        raise RuntimeError(f"Binance error {code}: {error_map[code]}")

    raise RuntimeError(f"Binance API error {code}: {msg} (HTTP {resp.status_code})")


# ═══════════════════════════════════════════════════════════════
#  Symbol filters
# ═══════════════════════════════════════════════════════════════

def get_symbol_filters(symbol: str) -> dict:
    """
    Fetch trading rules for a symbol pair (e.g. BTCUSDT).
    Returns: {step_size, min_qty, min_notional, tick_size, max_qty}
    Cached in-process to avoid repeated API calls.
    """
    pair = _to_usdt_pair(symbol)
    if pair in _exchange_info_cache:
        return _exchange_info_cache[pair]

    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/exchangeInfo",
        params={"symbol": pair},
        timeout=10,
    )
    _raise_for_binance(resp)
    data = resp.json()

    filters: dict = {
        "step_size":    0.00000001,
        "min_qty":      0.0,
        "min_notional": 1.0,
        "tick_size":    0.01,
        "max_qty":      9999999.0,
    }

    for sym_info in data.get("symbols", []):
        if sym_info["symbol"] != pair:
            continue
        for f in sym_info.get("filters", []):
            ft = f.get("filterType", "")
            if ft == "LOT_SIZE":
                filters["step_size"] = float(f["stepSize"])
                filters["min_qty"]   = float(f["minQty"])
                filters["max_qty"]   = float(f["maxQty"])
            elif ft in ("MIN_NOTIONAL", "NOTIONAL"):
                filters["min_notional"] = float(f.get("minNotional") or f.get("notional") or 1.0)
            elif ft == "PRICE_FILTER":
                filters["tick_size"] = float(f["tickSize"])
        break

    _exchange_info_cache[pair] = filters
    log.debug("Filters for %s: %s", pair, filters)
    return filters


def _to_usdt_pair(symbol: str) -> str:
    """Convert 'BTC' or 'BTCUSDT' to 'BTCUSDT'."""
    s = symbol.upper()
    return s if s.endswith("USDT") else f"{s}USDT"


def _round_step(qty: float, step_size: float) -> float:
    """Round quantity DOWN to the nearest step_size increment."""
    if step_size <= 0:
        return qty
    precision = int(round(-math.log10(step_size)))
    factor = 10 ** precision
    return math.floor(qty * factor) / factor


def _round_tick(price: float, tick_size: float) -> float:
    """Round price to the nearest tick_size."""
    if tick_size <= 0:
        return price
    precision = int(round(-math.log10(tick_size)))
    return round(round(price / tick_size) * tick_size, precision)


def usdt_to_quantity(symbol: str, usdt_amount: float) -> tuple[float, float]:
    """
    Convert a USDT spend amount to a valid base-asset quantity.
    Returns (quantity, live_price).
    """
    pair = _to_usdt_pair(symbol)
    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/ticker/price",
        params={"symbol": pair},
        timeout=5,
    )
    _raise_for_binance(resp)
    price = float(resp.json()["price"])

    filters  = get_symbol_filters(symbol)
    raw_qty  = usdt_amount / price
    quantity = _round_step(raw_qty, filters["step_size"])

    if quantity < filters["min_qty"]:
        raise ValueError(
            f"Order too small: {quantity:.8f} {symbol} (min {filters['min_qty']:.8f}). "
            f"Increase the USDT amount."
        )
    if quantity * price < filters["min_notional"]:
        raise ValueError(
            f"Order value ${quantity * price:.2f} is below Binance minimum ${filters['min_notional']}."
        )

    return quantity, price


# ═══════════════════════════════════════════════════════════════
#  Order placement
# ═══════════════════════════════════════════════════════════════

def _signed_post(endpoint: str, params: dict) -> dict:
    """Sign params and POST to Binance. Returns parsed JSON."""
    params["timestamp"]  = _server_time_ms()
    params["recvWindow"] = 10_000
    params["signature"]  = _sign(params)
    resp = requests.post(
        f"{BINANCE_BASE}{endpoint}",
        headers=_headers(),
        params=params,
        timeout=15,
    )
    _raise_for_binance(resp)
    return resp.json()


def _parse_order(raw: dict) -> dict:
    """Normalise a Binance order response to a clean dict."""
    fills     = raw.get("fills", [])
    avg_price = (
        sum(float(f["price"]) * float(f["qty"]) for f in fills) /
        sum(float(f["qty"]) for f in fills)
        if fills else float(raw.get("price") or 0)
    )
    return {
        "order_id":      raw.get("orderId") or raw.get("clientOrderId", ""),
        "symbol":        raw.get("symbol", ""),
        "side":          raw.get("side", ""),
        "order_type":    raw.get("type", ""),
        "status":        raw.get("status", ""),
        "quantity":      float(raw.get("origQty") or raw.get("executedQty") or 0),
        "executed_qty":  float(raw.get("executedQty", 0)),
        "executed_price": round(avg_price, 6),
        "total_usdt":    float(raw.get("cummulativeQuoteQty", 0)),
        "time_ms":       raw.get("transactTime") or raw.get("workingTime") or 0,
    }


def place_market_order(symbol: str, side: str, quantity_usdt: float = None, quantity: float = None) -> dict:
    """
    Place a MARKET order.

    Pass either:
      quantity_usdt — spend this many USDT (for BUY). Quantity is auto-calculated.
      quantity      — sell this exact base-asset quantity (for SELL).

    Returns a clean order dict.
    """
    pair     = _to_usdt_pair(symbol)
    side_str = side.upper()

    if side_str == "BUY" and quantity_usdt is not None:
        # Use quoteOrderQty — Binance calculates quantity from USDT amount automatically.
        # This is more accurate than manual calculation and avoids stepSize rounding issues.
        params = {
            "symbol":           pair,
            "side":             "BUY",
            "type":             "MARKET",
            "quoteOrderQty":    f"{quantity_usdt:.2f}",
            "newOrderRespType": "FULL",
        }
        log.info("PLACING MARKET BUY: %s quoteOrderQty=$%.2f", pair, quantity_usdt)
    elif quantity is not None:
        filters = get_symbol_filters(symbol)
        qty     = _round_step(quantity, filters["step_size"])
        params = {
            "symbol":           pair,
            "side":             side_str,
            "type":             "MARKET",
            "quantity":         f"{qty:.8f}".rstrip("0").rstrip("."),
            "newOrderRespType": "FULL",
        }
        log.info("PLACING MARKET %s: %s qty=%.8f", side_str, pair, qty)
    else:
        raise ValueError("Provide quantity_usdt (for BUY) or quantity (for SELL)")

    raw    = _signed_post("/api/v3/order", params)
    result = _parse_order(raw)
    log.info("ORDER FILLED: %s", result)
    return result


def place_limit_order(symbol: str, side: str, quantity: float, price: float, time_in_force: str = "GTC") -> dict:
    """
    Place a LIMIT order.

    Args:
        symbol: Asset ticker (e.g. "BTC")
        side: "BUY" or "SELL"
        quantity: Base asset quantity
        price: Limit price in USDT
        time_in_force: GTC (Good Till Cancel), IOC, FOK

    Returns clean order dict.
    """
    pair = _to_usdt_pair(symbol)
    filters  = get_symbol_filters(symbol)
    qty      = _round_step(quantity, filters["step_size"])
    lim_price = _round_tick(price, filters["tick_size"])

    params = {
        "symbol":           pair,
        "side":             side.upper(),
        "type":             "LIMIT",
        "timeInForce":      time_in_force,
        "quantity":         f"{qty:.8f}".rstrip("0").rstrip("."),
        "price":            f"{lim_price:.8f}".rstrip("0").rstrip("."),
        "newOrderRespType": "FULL",
    }

    log.info("PLACING LIMIT ORDER: %s %s @ %.6f qty=%.8f", side.upper(), symbol, lim_price, qty)
    raw = _signed_post("/api/v3/order", params)
    return _parse_order(raw)


def place_oco_order(
    symbol: str,
    side: str,
    quantity: float,
    take_profit_price: float,
    stop_price: float,
    stop_limit_price: float,
    trailing_delta: int = None,
) -> dict:
    """
    Place an OCO (One-Cancels-Other) order.

    Simultaneously creates:
      - A LIMIT_MAKER order at take_profit_price (take-profit leg)
      - A STOP_LOSS or STOP_LOSS_LIMIT order (stop-loss leg)

    When either fills, Binance cancels the other automatically.

    Args:
        symbol:            Asset ticker (e.g. "BTC")
        side:              "SELL" (OCO protects an existing BUY position)
        quantity:          Amount to sell
        take_profit_price: Limit sell price above current (+15% typical)
        stop_price:        Static stop trigger price (used when trailing_delta is None)
        stop_limit_price:  Limit fill price for static stop (0.5% below stop_price)
        trailing_delta:    If set (int, basis points), uses trailing stop on stop leg instead
                           of static stop. Minimum 10, maximum 3000. Overrides stop_price.

    Returns combined OCO order info including order_list_id.
    """
    pair    = _to_usdt_pair(symbol)
    filters = get_symbol_filters(symbol)
    qty     = _round_step(quantity, filters["step_size"])
    tp      = _round_tick(take_profit_price, filters["tick_size"])

    params = {
        "symbol":               pair,
        "side":                 side.upper(),
        "quantity":             f"{qty:.8f}".rstrip("0").rstrip("."),
        # Above leg — take-profit limit order
        "aboveType":            "LIMIT_MAKER",
        "abovePrice":           f"{tp:.8f}".rstrip("0").rstrip("."),
        "newOrderRespType":     "FULL",
    }

    if trailing_delta is not None:
        # Trailing stop leg — follows price upward
        td = max(10, min(3000, int(trailing_delta)))
        params["belowType"]          = "STOP_LOSS"
        params["belowTrailingDelta"] = td
        log.info("PLACING OCO+TRAILING: %s %s TP=%.6f trailingDelta=%d qty=%.8f",
                 side.upper(), symbol, tp, td, qty)
    else:
        # Static stop leg
        sp  = _round_tick(stop_price,       filters["tick_size"])
        slp = _round_tick(stop_limit_price, filters["tick_size"])
        params["belowType"]         = "STOP_LOSS_LIMIT"
        params["belowStopPrice"]    = f"{sp:.8f}".rstrip("0").rstrip(".")
        params["belowPrice"]        = f"{slp:.8f}".rstrip("0").rstrip(".")
        params["belowTimeInForce"]  = "GTC"
        log.info("PLACING OCO (static): %s %s TP=%.6f STOP=%.6f qty=%.8f",
                 side.upper(), symbol, tp, sp, qty)

    log.info("PLACING OCO (orderList): %s %s TP=%.6f STOP=%.6f qty=%.8f", side.upper(), symbol, tp, sp, qty)
    resp_params = dict(params)
    resp_params["timestamp"]  = _server_time_ms()
    resp_params["recvWindow"] = 10_000
    resp_params["signature"]  = _sign(resp_params)
    resp = requests.post(
        f"{BINANCE_BASE}/api/v3/orderList/oco",
        headers=_headers(),
        params=resp_params,
        timeout=15,
    )
    _raise_for_binance(resp)
    raw = resp.json()

    orders = raw.get("orderReports", [])
    return {
        "order_list_id": raw.get("orderListId"),
        "symbol":        pair,
        "side":          side.upper(),
        "quantity":      qty,
        "take_profit_price": tp,
        "stop_price":        sp,
        "stop_limit_price":  slp,
        "orders": [
            {"order_id": o["orderId"], "type": o["type"], "status": o["status"]}
            for o in orders
        ],
    }


def place_stop_loss_order(symbol: str, quantity: float, stop_price: float,
                          use_trailing: bool = True, stop_loss_pct: float = None) -> dict:
    """
    Place a stop-loss order to protect a BUY position.

    When use_trailing=True (default):
      Places a STOP_LOSS (trailing) order using Binance's trailingDelta parameter.
      trailingDelta = stop_loss_pct * 100 basis points (e.g. 5% → 500 bps).
      Minimum 10 bps (0.1%), maximum 3000 bps (30%).
      Advantage: the stop follows the price upward — locks in profits automatically.

    When use_trailing=False:
      Places a traditional STOP_LOSS_LIMIT order at stop_price with 0.5% slippage buffer.
    """
    filters = get_symbol_filters(symbol)
    qty = _round_step(quantity, filters["step_size"])
    pair = _to_usdt_pair(symbol)

    if use_trailing and stop_loss_pct is not None:
        # Convert stop_loss_pct (e.g. 5.0%) to basis points (500), clamp to Binance limits
        trailing_delta = max(10, min(3000, int(stop_loss_pct * 100)))
        params = {
            "symbol":           pair,
            "side":             "SELL",
            "type":             "STOP_LOSS",
            "quantity":         f"{qty:.8f}".rstrip("0").rstrip("."),
            "trailingDelta":    trailing_delta,
            "newOrderRespType": "FULL",
        }
        log.info("PLACING TRAILING STOP-LOSS: %s trailingDelta=%d bps (%.1f%%) qty=%.8f",
                 symbol, trailing_delta, stop_loss_pct, qty)
    else:
        # Fallback: traditional STOP_LOSS_LIMIT
        sp  = _round_tick(stop_price, filters["tick_size"])
        slp = _round_tick(stop_price * 0.995, filters["tick_size"])
        params = {
            "symbol":           pair,
            "side":             "SELL",
            "type":             "STOP_LOSS_LIMIT",
            "timeInForce":      "GTC",
            "quantity":         f"{qty:.8f}".rstrip("0").rstrip("."),
            "price":            f"{slp:.8f}".rstrip("0").rstrip("."),
            "stopPrice":        f"{sp:.8f}".rstrip("0").rstrip("."),
            "newOrderRespType": "FULL",
        }
        log.info("PLACING STATIC STOP-LOSS: %s stopPrice=%.6f limitPrice=%.6f qty=%.8f",
                 symbol, sp, slp, qty)

    raw = _signed_post("/api/v3/order", params)
    return _parse_order(raw)


# ═══════════════════════════════════════════════════════════════
#  Order management
# ═══════════════════════════════════════════════════════════════

def cancel_order_list(symbol: str, order_list_id: int) -> dict:
    """
    Cancel an entire OCO order list by orderListId.
    Use this when manually selling a position that has an OCO (take-profit + stop-loss)
    instead of cancel_order, which would only cancel one leg.
    """
    pair = _to_usdt_pair(symbol)
    params = {
        "symbol":      pair,
        "orderListId": order_list_id,
        "timestamp":   _server_time_ms(),
        "recvWindow":  10_000,
    }
    params["signature"] = _sign(params)
    resp = requests.delete(
        f"{BINANCE_BASE}/api/v3/orderList",
        headers=_headers(),
        params=params,
        timeout=10,
    )
    _raise_for_binance(resp)
    raw = resp.json()
    return {
        "order_list_id": raw.get("orderListId"),
        "symbol":        pair,
        "status":        raw.get("listOrderStatus"),
        "orders_cancelled": len(raw.get("orderReports", [])),
    }


def cancel_order(symbol: str, order_id: int) -> dict:
    """Cancel an open order by order ID."""
    pair = _to_usdt_pair(symbol)
    params = {
        "symbol":    pair,
        "orderId":   order_id,
        "timestamp": _server_time_ms(),
        "recvWindow": 10_000,
    }
    params["signature"] = _sign(params)
    resp = requests.delete(
        f"{BINANCE_BASE}/api/v3/order",
        headers=_headers(),
        params=params,
        timeout=10,
    )
    _raise_for_binance(resp)
    raw = resp.json()
    return {"order_id": raw["orderId"], "symbol": raw["symbol"], "status": raw["status"]}


def get_order_status(symbol: str, order_id: int) -> dict:
    """Get the current status of an order."""
    pair = _to_usdt_pair(symbol)
    params = {
        "symbol":    pair,
        "orderId":   order_id,
        "timestamp": _server_time_ms(),
        "recvWindow": 10_000,
    }
    params["signature"] = _sign(params)
    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/order",
        headers=_headers(),
        params=params,
        timeout=10,
    )
    _raise_for_binance(resp)
    return _parse_order(resp.json())


def get_open_orders(symbol: str = None) -> list[dict]:
    """Return all open (unfilled) orders, optionally filtered by symbol."""
    params: dict = {"timestamp": _server_time_ms(), "recvWindow": 10_000}
    if symbol:
        params["symbol"] = _to_usdt_pair(symbol)
    params["signature"] = _sign(params)

    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/openOrders",
        headers=_headers(),
        params=params,
        timeout=10,
    )
    _raise_for_binance(resp)
    return [_parse_order(o) for o in resp.json()]


def get_usdt_balance() -> float:
    """Fetch current free USDT balance from the trading account."""
    from services.binance import _server_time_ms as stms, _sign as sg, _headers as hd, BINANCE_BASE as BB
    # Use trading key headers
    params = {"timestamp": _server_time_ms(), "recvWindow": 10_000}
    params["signature"] = _sign(params)
    resp = requests.get(
        f"{BINANCE_BASE}/api/v3/account",
        headers=_headers(),
        params=params,
        timeout=15,
    )
    _raise_for_binance(resp)
    for b in resp.json().get("balances", []):
        if b["asset"] == "USDT":
            return float(b["free"])
    return 0.0


# ═══════════════════════════════════════════════════════════════
#  Historical klines (for backtesting)
# ═══════════════════════════════════════════════════════════════

def get_klines(symbol: str, interval: str = "1d", limit: int = 90,
               start_ms: int = None, end_ms: int = None) -> list[dict]:
    """
    Fetch historical OHLCV candlestick data from Binance.

    No auth required — public endpoint.

    Args:
        symbol:   Asset ticker (e.g. "BTC")
        interval: Candle interval — "1m","5m","15m","1h","4h","1d","1w"
        limit:    Number of candles (max 1000)
        start_ms: Start time in Unix milliseconds (optional)
        end_ms:   End time in Unix milliseconds (optional)

    Returns list of dicts:
        {open_time, open, high, low, close, volume, close_time,
         quote_volume, num_trades, date_str}
    """
    pair   = _to_usdt_pair(symbol)
    params = {"symbol": pair, "interval": interval, "limit": min(limit, 1000)}
    if start_ms:
        params["startTime"] = start_ms
    if end_ms:
        params["endTime"] = end_ms

    resp = requests.get(f"{BINANCE_BASE}/api/v3/klines", params=params, timeout=15)
    resp.raise_for_status()

    candles = []
    for k in resp.json():
        # Binance klines: [openTime, open, high, low, close, volume, closeTime,
        #                  quoteVolume, numTrades, takerBuyBase, takerBuyQuote, ignore]
        import datetime
        open_ts = int(k[0])
        candles.append({
            "open_time":    open_ts,
            "date_str":     datetime.datetime.utcfromtimestamp(open_ts / 1000).strftime("%Y-%m-%d"),
            "open":         float(k[1]),
            "high":         float(k[2]),
            "low":          float(k[3]),
            "close":        float(k[4]),
            "volume":       float(k[5]),
            "close_time":   int(k[6]),
            "quote_volume": float(k[7]),
            "num_trades":   int(k[8]),
        })

    log.info("Fetched %d klines for %s (%s)", len(candles), pair, interval)
    return candles
