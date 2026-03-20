"""
Autonomous market scanner for Linda.

Two-layer design:
  1. market_scan(user_id)   — runs every 2 hours, fast rule-based check,
                               executes trades silently (no Telegram spam).
  2. morning_briefing(user_id) — runs daily at 09:00 UTC, calls Linda's LLM
                                  with web search, sends Telegram summary.

Trade cooldown: Linda will not trade the same coin twice within
TRADE_COOLDOWN_HOURS to prevent over-trading on intraday noise.
"""

from __future__ import annotations

import logging
import re
import threading
import urllib.request as _ur
import json as _json
from datetime import datetime, timezone, timedelta

log = logging.getLogger(__name__)

# ── Scan dedup guard ─────────────────────────────────────────
# Prevents duplicate simultaneous market_scan runs when hourly pre-scan
# AND the 4h safety net both fire at the same time (or within a short window).
_last_market_scan: dict[str, datetime] = {}
_scan_lock = threading.Lock()
_MIN_SCAN_INTERVAL_MINUTES = 120  # skip if last scan was < 2h ago — prevents repeat scans for persistent oversold conditions

# Core watchlist — always scanned. These are Yaseen's main holdings + top halal cryptos.
WATCHLIST = ["BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "AVAX", "LINK"]

# Bonus scan: Linda also checks top trending coins each scan to find breakout opportunities.
# These are fetched live via get_trending_crypto and added on top of WATCHLIST.
SCAN_TRENDING_COUNT = 3   # how many trending coins to add to each scan

# Trade sizes for autonomous buys (USD)
AUTONOMOUS_BUY_AMOUNT_USD = 20.0

# RSI thresholds
RSI_OVERBOUGHT = 70
RSI_OVERSOLD   = 32

# P&L thresholds for automatic exits
TAKE_PROFIT_PCT_1  = 15.0   # At +15%: sell 50% (TP1 — lock half the gain)
TAKE_PROFIT_PCT_2  = 32.0   # At +32%: sell remaining 50% (hard backstop — trailing stop should fire first)
STOP_LOSS_PCT      = -5.0   # At -5%: sell all (stop-loss)

# Minimum hours between trades on the same symbol (prevents churning)
TRADE_COOLDOWN_HOURS = 4


# ═══════════════════════════════════════════════════════════════
#  Trade cooldown helpers
# ═══════════════════════════════════════════════════════════════

def _last_trade_hours_ago(user_id: str, symbol: str) -> float:
    """
    Return how many hours ago Linda last traded this symbol.
    Returns 999 if no trade found (safe to trade).
    Uses order_log table — works for both sim and live trades.
    """
    try:
        from services.memory import _connect
        conn = _connect()
        row = conn.execute(
            "SELECT created_at FROM order_log "
            "WHERE user_id = ? AND symbol = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (user_id, symbol.upper()),
        ).fetchone()
        conn.close()
        if not row:
            return 999.0
        last_str = row["created_at"]
        # created_at is stored as ISO string e.g. "2026-03-16T09:00:00"
        last_dt = datetime.fromisoformat(last_str.replace("Z", "+00:00"))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - last_dt
        return delta.total_seconds() / 3600
    except Exception as exc:
        log.warning("_last_trade_hours_ago failed for %s %s: %s", user_id, symbol, exc)
        return 999.0  # assume safe to trade on error


# ═══════════════════════════════════════════════════════════════
#  RSI calculation (pure Python, no external deps)
# ═══════════════════════════════════════════════════════════════

def _calc_rsi(closes: list[float], period: int = 14) -> float | None:
    """
    Calculate the Relative Strength Index for a list of closing prices.
    Returns None if there are fewer candles than (period + 1).
    """
    if len(closes) < period + 1:
        return None

    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains  = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0

    rs  = avg_gain / avg_loss
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return round(rsi, 2)


def _ema_series(prices: list[float], period: int) -> list[float]:
    """Calculate EMA series."""
    if not prices:
        return []
    k = 2.0 / (period + 1)
    result = [prices[0]]
    for p in prices[1:]:
        result.append(p * k + result[-1] * (1 - k))
    return result


def _calc_macd_histogram(closes: list[float]) -> float | None:
    """Return MACD histogram (MACD line minus signal line). None if insufficient data."""
    if len(closes) < 35:
        return None
    ema12 = _ema_series(closes, 12)
    ema26 = _ema_series(closes, 26)
    macd_vals = [ema12[i] - ema26[i] for i in range(len(ema26))]
    if len(macd_vals) < 9:
        return None
    signal = _ema_series(macd_vals, 9)
    return round(macd_vals[-1] - signal[-1], 8)


def _calc_trend_pct(closes: list[float], lookback: int) -> float | None:
    """
    Calculate percentage price change over the last `lookback` candles.
    Returns None if not enough data.
    """
    if len(closes) < lookback + 1:
        return None
    old   = closes[-(lookback + 1)]
    new   = closes[-1]
    if old <= 0:
        return None
    return round(((new - old) / old) * 100, 2)


# ═══════════════════════════════════════════════════════════════
#  Portfolio helpers
# ═══════════════════════════════════════════════════════════════

def _get_portfolio(user_id: str) -> list[dict]:
    """
    Return current holdings via simulation or real Binance depending on SIMULATION_MODE.
    Each item: {symbol, quantity, price_usd, value_usd, ...}
    Stablecoins (USDT etc.) are filtered out.
    """
    try:
        from config import SIMULATION_MODE
        if SIMULATION_MODE:
            from services.sim_portfolio import get_sim_balances
            holdings = get_sim_balances(user_id)
        else:
            from services import binance
            holdings = binance.get_account_balances()
    except Exception as exc:
        log.error("_get_portfolio failed for %s: %s", user_id, exc)
        return []

    _STABLECOINS = {"USDT", "USDC", "BUSD", "TUSD", "DAI", "FDUSD", "UST"}
    return [h for h in holdings if h.get("symbol", "").upper() not in _STABLECOINS]


def _get_portfolio_total_usd(user_id: str) -> float:
    """Return total portfolio value including stablecoins."""
    try:
        from config import SIMULATION_MODE
        if SIMULATION_MODE:
            from services.sim_portfolio import get_sim_balances
            holdings = get_sim_balances(user_id)
        else:
            from services import binance
            holdings = binance.get_account_balances()
        return sum(h.get("value_usd", 0.0) for h in holdings)
    except Exception as exc:
        log.warning("_get_portfolio_total_usd failed for %s: %s", user_id, exc)
        return 0.0


def _build_and_send_portfolio_chart(
    user_id: str,
    look_back_days: int = 7,
    title: str = "Portfolio Trend",
    note: str = "",
) -> bool:
    """
    Fetch the last `look_back_days` daily snapshots from networth_daily,
    append the current live portfolio value, render a line chart, and send
    it to Telegram as a PNG photo.  Returns True on success.
    """
    try:
        from services.memory import _connect
        from utils.chart_image import create_portfolio_chart
        from services.telegram_handler import send_photo
        from config import TELEGRAM_ALLOWED_CHAT_ID

        # ── Fetch historical snapshots ────────────────────────
        conn = _connect()
        rows = conn.execute(
            "SELECT date, total_usd FROM networth_daily "
            "WHERE user_id = ? ORDER BY date DESC LIMIT ?",
            (user_id, look_back_days),
        ).fetchall()
        conn.close()

        rows = sorted(rows, key=lambda r: r["date"])   # ascending

        labels: list[str] = []
        values: list[float] = []
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        for row in rows:
            try:
                dt = datetime.strptime(row["date"], "%Y-%m-%d")
                lbl = dt.strftime("%-d %b") if row["date"] != today_str else "Today"
            except Exception:
                lbl = row["date"][-5:]   # fallback: "03-20"
            labels.append(lbl)
            values.append(float(row["total_usd"]))

        # ── Append live current value ─────────────────────────
        live_val = _get_portfolio_total_usd(user_id)

        # If today already has a snapshot, replace it with the live reading
        if labels and labels[-1] == "Today":
            values[-1] = live_val
        else:
            labels.append("Now")
            values.append(live_val)

        if not values:
            log.warning("_build_and_send_portfolio_chart: no data for %s", user_id)
            return False

        buf = create_portfolio_chart(labels, values, title=title, note=note)
        ok  = send_photo(TELEGRAM_ALLOWED_CHAT_ID, buf)
        if not ok:
            log.warning("_build_and_send_portfolio_chart: send_photo returned False")
        return ok
    except Exception as exc:
        log.error("_build_and_send_portfolio_chart failed for %s: %s", user_id, exc)
        return False


def _get_avg_entry(user_id: str, symbol: str) -> float | None:
    """
    Retrieve the average entry price for a held asset.
    Uses sim_portfolio in sim mode, falls back to None if unavailable.
    """
    try:
        from config import SIMULATION_MODE
        if SIMULATION_MODE:
            from services.memory import _connect
            conn = _connect()
            row = conn.execute(
                "SELECT avg_entry_price FROM sim_portfolio WHERE user_id = ? AND symbol = ? AND quantity > 0",
                (user_id, symbol.upper()),
            ).fetchone()
            conn.close()
            return float(row["avg_entry_price"]) if row else None
        else:
            # For real trading, try tracked_trades for entry price
            from services.memory import _connect
            conn = _connect()
            row = conn.execute(
                "SELECT entry_price FROM tracked_trades WHERE user_id = ? AND symbol = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (user_id, symbol.upper()),
            ).fetchone()
            conn.close()
            return float(row["entry_price"]) if row else None
    except Exception as exc:
        log.warning("_get_avg_entry failed for %s %s: %s", user_id, symbol, exc)
        return None


# ═══════════════════════════════════════════════════════════════
#  Trade execution helpers
# ═══════════════════════════════════════════════════════════════

def _execute_sell(user_id: str, symbol: str, pct: float, reason: str) -> dict | None:
    """
    Execute a sell order (simulation or real).
    pct: fraction to sell (0.0–1.0, e.g. 0.5 = 50%)
    Returns the order result dict or None on failure.
    """
    try:
        from config import SIMULATION_MODE
        if SIMULATION_MODE:
            from services.sim_portfolio import execute_sim_sell
            order = execute_sim_sell(user_id, symbol, pct=pct)
        else:
            from services import binance_trading
            # Get current quantity
            from services import binance
            holdings = binance.get_account_balances()
            held = next((h for h in holdings if h.get("symbol", "").upper() == symbol.upper()), None)
            if not held or held.get("quantity", 0) <= 0:
                log.warning("Autonomous SELL skipped — no %s position found", symbol)
                return None
            qty_to_sell = held["quantity"] * pct
            order = binance_trading.place_market_order(symbol, "SELL", quantity=qty_to_sell)

        log.info("Autonomous SELL %s %.0f%% | reason: %s | order: %s",
                 symbol, pct * 100, reason, order.get("orderId", order.get("order_id", "?")))

        # Auto-complete tracked trade (sim returns "price", live returns "executed_price")
        try:
            exit_price = float(order.get("price", 0) or order.get("executed_price", 0))
            if exit_price > 0:
                _auto_complete_tracked_trade(user_id, symbol, exit_price, reason)
        except Exception as tc_err:
            log.warning("Tracked trade completion failed for %s: %s", symbol, tc_err)

        return order
    except Exception as exc:
        log.error("Autonomous SELL failed for %s %s (%.0f%%): %s", user_id, symbol, pct * 100, exc)
        return None


def _execute_buy(user_id: str, symbol: str, amount_usd: float, reason: str) -> dict | None:
    """
    Execute a buy order (simulation or real).
    amount_usd: USDT to spend.
    Returns the order result dict or None on failure.
    """
    try:
        from config import SIMULATION_MODE
        if SIMULATION_MODE:
            from services.sim_portfolio import execute_sim_buy
            order = execute_sim_buy(user_id, symbol, quantity_usdt=amount_usd)
        else:
            from services import binance_trading
            order = binance_trading.place_market_order(symbol, "BUY", quantity_usdt=amount_usd)

        log.info("Autonomous BUY %s $%.2f | reason: %s | order: %s",
                 symbol, amount_usd, reason, order.get("orderId", order.get("order_id", "?")))

        # Auto-create tracked trade (sim returns "executedQty"/"price", live returns "executed_qty"/"executed_price")
        try:
            from services import memory
            exec_qty = float(order.get("executedQty", 0) or order.get("executed_qty", 0))
            exec_price = float(order.get("price", 0) or order.get("executed_price", 0))
            if exec_qty > 0 and exec_price > 0:
                memory.create_tracked_trade(
                    user_id, symbol, "crypto", exec_qty,
                    exec_price, target_weeks=2,
                    notes=f"AUTO: {reason[:100]}"
                )
        except Exception as tc_err:
            log.warning("Tracked trade creation failed for %s: %s", symbol, tc_err)

        return order
    except Exception as exc:
        log.error("Autonomous BUY failed for %s %s ($%.2f): %s", user_id, symbol, amount_usd, exc)
        return None


def _auto_complete_tracked_trade(user_id: str, symbol: str, exit_price: float, reason: str):
    """Find the most recent active tracked trade for symbol and complete it."""
    try:
        from services import memory
        conn = memory._connect()
        row = conn.execute(
            "SELECT id FROM tracked_trades WHERE user_id = ? AND symbol = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (user_id, symbol.upper()),
        ).fetchone()
        conn.close()
        if row:
            memory.complete_trade(user_id, row["id"], exit_price, exit_reason=reason[:200])
            log.info("Auto-completed tracked trade #%s for %s @ $%.4f", row["id"], symbol, exit_price)
            try:
                from services.performance_tracker import classify_completed_trade_async
                classify_completed_trade_async(row["id"], user_id)
            except Exception as cl_err:
                log.debug("[classify] Skipped for trade #%s: %s", row["id"], cl_err)
    except Exception as exc:
        log.warning("_auto_complete_tracked_trade failed for %s: %s", symbol, exc)


# ═══════════════════════════════════════════════════════════════
#  Auto-rotation engine (rule-based, no LLM)
# ═══════════════════════════════════════════════════════════════

# Rotation thresholds
_ROT_SELL_RSI_STRONG   = 70   # RSI ≥ 70 + in profit → +3pts
_ROT_SELL_RSI_WEAK     = 65   # RSI ≥ 65 + in profit → +2pts
_ROT_SELL_MACD_BEAR    = 0    # MACD histogram < 0 → +1pt
_ROT_SELL_7D_EXTENDED  = 15.0 # 7d change > 15% + in profit → +1pt
_ROT_SELL_MIN_SCORE    = 3    # minimum sell-side score to consider rotating
_ROT_SELL_MIN_PROFIT   = 1.0  # must be at least +1% in profit before rotating
_ROT_SELL_MIN_HOLD_H   = 24   # must have held position at least 24 hours
_ROT_SELL_MIN_VALUE    = 10.0 # position must be worth at least $10

_ROT_BUY_RSI_STRONG    = 35   # RSI ≤ 35 → +3pts
_ROT_BUY_RSI_WEAK      = 45   # RSI ≤ 45 → +1pt
_ROT_BUY_MACD_BULL     = 0    # MACD histogram > 0 → +2pts
_ROT_BUY_7D_OK_MAX     = 8.0  # 7d change not overextended → +1pt
_ROT_BUY_7D_OK_MIN     = -5.0
_ROT_BUY_MIN_SCORE     = 3    # minimum buy-side score

_ROT_COMBINED_MIN      = 5    # sell_score + buy_score must reach 5 to fire
_ROT_MAX_PER_SCAN      = 1    # max rotations per scan cycle (prevents over-trading)


def _run_auto_rotation(
    user_id: str,
    holdings: list[dict],
    portfolio_total_usd: float,
) -> list[str]:
    """
    Rule-based rotation engine. Fires before the LLM scan.

    For each held coin that is overbought + in profit, checks if a watchlist coin
    is oversold + showing buy signals. If combined score ≥ threshold, executes
    SELL → BUY atomically and returns action lines for the Telegram summary.

    Returns list of action strings (empty if no rotation fired).
    """
    actions: list[str] = []
    rotations_done = 0

    STABLES = {"USDT", "USDC", "BUSD", "TUSD", "DAI", "FDUSD", "UST"}
    held_symbols = {h["symbol"].upper() for h in holdings}

    # Pre-fetch kline data for all held + watchlist symbols to avoid repeated API calls
    all_symbols = list(held_symbols | set(WATCHLIST))
    kline_cache: dict[str, list[float]] = {}
    for sym in all_symbols:
        try:
            from services.binance_trading import get_klines
            candles = get_klines(sym, interval="1d", limit=40)
            if candles and len(candles) >= 15:
                kline_cache[sym] = [c["close"] for c in candles]
        except Exception as exc:
            log.debug("Rotation kline fetch failed for %s: %s", sym, exc)

    for holding in holdings:
        if rotations_done >= _ROT_MAX_PER_SCAN:
            break

        sym        = holding["symbol"].upper()
        value_usd  = holding.get("value_usd", 0.0)
        price_now  = holding.get("price_usd", 0.0)

        if sym in STABLES or value_usd < _ROT_SELL_MIN_VALUE or price_now <= 0:
            continue

        # Must be in profit
        avg_entry = _get_avg_entry(user_id, sym)
        if not avg_entry or avg_entry <= 0:
            continue
        pnl_pct = ((price_now - avg_entry) / avg_entry) * 100
        if pnl_pct < _ROT_SELL_MIN_PROFIT:
            continue  # only rotate profitable positions

        # Must have been held long enough
        hours_held = _last_trade_hours_ago(user_id, sym)  # hours since last BUY
        # hours_held tracks last *any* trade — invert: if we just bought, hours_held is small
        # We want: last BUY was ≥ 24h ago. _last_trade_hours_ago counts from last order, so
        # a small value means recently traded — skip.
        if hours_held < _ROT_SELL_MIN_HOLD_H:
            log.debug("Rotation: skipping %s — only held %.1fh (min %dh)", sym, hours_held, _ROT_SELL_MIN_HOLD_H)
            continue

        closes = kline_cache.get(sym)
        if not closes or len(closes) < 15:
            continue

        rsi_sell  = _calc_rsi(closes)
        macd_sell = _calc_macd_histogram(closes)
        trend_7d  = _calc_trend_pct(closes, 7)

        # ── Sell-side scoring ──
        sell_score = 0
        sell_reasons: list[str] = []

        if rsi_sell is not None:
            if rsi_sell >= _ROT_SELL_RSI_STRONG:
                sell_score += 3
                sell_reasons.append(f"RSI={rsi_sell:.0f} (overbought+)")
            elif rsi_sell >= _ROT_SELL_RSI_WEAK:
                sell_score += 2
                sell_reasons.append(f"RSI={rsi_sell:.0f} (overbought)")

        if macd_sell is not None and macd_sell < _ROT_SELL_MACD_BEAR:
            sell_score += 1
            sell_reasons.append("MACD bearish")

        if trend_7d is not None and trend_7d > _ROT_SELL_7D_EXTENDED and pnl_pct > 0:
            sell_score += 1
            sell_reasons.append(f"+{trend_7d:.1f}% 7d extended")

        if sell_score < _ROT_SELL_MIN_SCORE:
            continue

        # ── Find best buy candidate ──
        best_candidate: str | None = None
        best_combined   = 0
        best_buy_score  = 0
        best_buy_reasons: list[str] = []

        for candidate in WATCHLIST:
            if candidate in held_symbols or candidate == sym:
                continue
            if _last_trade_hours_ago(user_id, candidate) < TRADE_COOLDOWN_HOURS:
                continue

            c_closes = kline_cache.get(candidate)
            if not c_closes or len(c_closes) < 15:
                continue

            rsi_buy  = _calc_rsi(c_closes)
            macd_buy = _calc_macd_histogram(c_closes)
            t7d_buy  = _calc_trend_pct(c_closes, 7)

            buy_score = 0
            buy_reasons: list[str] = []

            if rsi_buy is not None:
                if rsi_buy <= _ROT_BUY_RSI_STRONG:
                    buy_score += 3
                    buy_reasons.append(f"RSI={rsi_buy:.0f} (strongly oversold)")
                elif rsi_buy <= _ROT_BUY_RSI_WEAK:
                    buy_score += 1
                    buy_reasons.append(f"RSI={rsi_buy:.0f} (oversold)")

            if macd_buy is not None and macd_buy > _ROT_BUY_MACD_BULL:
                buy_score += 2
                buy_reasons.append("MACD bullish")

            if t7d_buy is not None and _ROT_BUY_7D_OK_MIN < t7d_buy < _ROT_BUY_7D_OK_MAX:
                buy_score += 1
                buy_reasons.append(f"7d={t7d_buy:+.1f}% not overextended")

            combined = sell_score + buy_score
            if buy_score >= _ROT_BUY_MIN_SCORE and combined > best_combined:
                best_combined    = combined
                best_candidate   = candidate
                best_buy_score   = buy_score
                best_buy_reasons = buy_reasons

        if not best_candidate or best_combined < _ROT_COMBINED_MIN:
            continue

        # ── Risk manager check ──
        ok = True
        try:
            from services.risk_manager import RiskManager
            ok, rm_reason = RiskManager.check_can_trade(
                user_id, sym, "SELL", value_usd, portfolio_total_usd
            )
        except Exception as exc:
            log.warning("RiskManager check failed for rotation SELL %s: %s", sym, exc)

        if not ok:
            log.info("Auto-rotation SELL %s blocked: %s", sym, rm_reason)
            continue

        # ── Execute SELL → BUY ──
        log.info("[rotation] Selling %s (score=%d, pnl=+%.1f%%) → Buying %s (score=%d)",
                 sym, sell_score, pnl_pct, best_candidate, best_buy_score)

        sell_order = _execute_sell(
            user_id, sym, pct=1.0,
            reason=f"rotation→{best_candidate}: {', '.join(sell_reasons)}"
        )
        if not sell_order:
            log.warning("[rotation] SELL %s failed — aborting rotation", sym)
            continue

        sell_price = float(sell_order.get("price", 0) or sell_order.get("executed_price", 0))
        freed_usd  = value_usd  # approximate

        from services.performance_tracker import calculate_kelly_position
        buy_amount = min(freed_usd, max(calculate_kelly_position(user_id, portfolio_total_usd), freed_usd))

        buy_order = _execute_buy(
            user_id, best_candidate, buy_amount,
            reason=f"rotation from {sym}: {', '.join(best_buy_reasons)}"
        )
        if buy_order:
            buy_price = float(buy_order.get("price", 0) or buy_order.get("executed_price", 0))
            msg = (
                f"🔄 *ROTATION:* SOLD {sym} @ ${sell_price:,.2f} (+{pnl_pct:.1f}%) "
                f"→ BOUGHT {best_candidate} @ ${buy_price:,.2f} "
                f"| Confidence: {min(best_combined * 10, 92)}% "
                f"| Sell: {', '.join(sell_reasons)} | Buy: {', '.join(best_buy_reasons)}"
            )
        else:
            msg = f"⚠️ ROTATION PARTIAL: Sold {sym} but {best_candidate} buy failed — USDT freed"

        actions.append(msg)
        rotations_done += 1
        log.info("[rotation] %s", msg)

    return actions


# ═══════════════════════════════════════════════════════════════
#  Core scan engine (shared by both market_scan and daily_autonomous_scan)
# ═══════════════════════════════════════════════════════════════

def _run_scan(user_id: str) -> dict:
    """
    Core rule-based engine: check RSI/trend on all holdings + watchlist,
    execute exits and entries if conditions are met.

    Called every 2 hours (silently) and also by the morning briefing.
    Returns summary dict of what happened.
    """
    actions_taken:   list[str] = []
    portfolio_lines: list[str] = []

    holdings = _get_portfolio(user_id)
    portfolio_total_usd = _get_portfolio_total_usd(user_id)

    if not holdings:
        log.info("No holdings found for user %s — skip exit checks", user_id)

    held_symbols = {h["symbol"].upper() for h in holdings}

    # ── Exit checks on existing holdings ──────────────────────
    for holding in holdings:
        symbol    = holding["symbol"].upper()
        value_usd = holding.get("value_usd", 0.0)
        price_now = holding.get("price_usd", 0.0)

        if price_now <= 0:
            continue

        rsi_val = trend_7d = trend_30d = None
        try:
            from services.binance_trading import get_klines
            candles = get_klines(symbol, interval="1d", limit=35)
            if candles:
                closes    = [c["close"] for c in candles]
                rsi_val   = _calc_rsi(closes)
                trend_7d  = _calc_trend_pct(closes, 7)
                trend_30d = _calc_trend_pct(closes, 30)
        except Exception as exc:
            log.warning("Kline fetch failed for %s: %s", symbol, exc)

        avg_entry = _get_avg_entry(user_id, symbol)
        pnl_pct: float | None = None
        if avg_entry and avg_entry > 0:
            pnl_pct = round(((price_now - avg_entry) / avg_entry) * 100, 2)

        trend_str = f"{trend_7d:+.1f}%" if trend_7d is not None else "N/A"
        pnl_str   = f"{pnl_pct:+.1f}%" if pnl_pct is not None else "N/A"
        rsi_str   = f"{rsi_val:.0f}" if rsi_val is not None else "N/A"
        portfolio_lines.append(
            f"• {symbol}: ${price_now:,.2f} ({pnl_str}) RSI: {rsi_str} 7d: {trend_str}"
        )

        # Stop-loss — no cooldown (always execute immediately)
        if pnl_pct is not None and pnl_pct <= STOP_LOSS_PCT:
            ok, reason_str = True, ""
            try:
                from services.risk_manager import RiskManager
                ok, reason_str = RiskManager.check_can_trade(
                    user_id, symbol, "SELL", value_usd, portfolio_total_usd
                )
            except Exception as exc:
                log.warning("RiskManager check failed for SELL %s: %s", symbol, exc)

            if ok:
                order = _execute_sell(user_id, symbol, pct=1.0,
                                      reason=f"stop-loss at {pnl_pct:.1f}%")
                if order:
                    msg = f"SOLD 100% {symbol} at ${price_now:,.2f} (stop-loss — down {abs(pnl_pct):.1f}%)"
                    actions_taken.append(f"✅ {msg}")
                    log.info(msg)
            else:
                log.info("Stop-loss SELL for %s blocked: %s", symbol, reason_str)
            continue

        # Take-profit +25%: sell 50% — respect cooldown
        if pnl_pct is not None and pnl_pct >= TAKE_PROFIT_PCT_2:
            hours_ago = _last_trade_hours_ago(user_id, symbol)
            if hours_ago < TRADE_COOLDOWN_HOURS:
                log.info("TP2 signal for %s skipped — traded %.1fh ago (cooldown %dh)",
                         symbol, hours_ago, TRADE_COOLDOWN_HOURS)
            else:
                ok, reason_str = True, ""
                try:
                    from services.risk_manager import RiskManager
                    ok, reason_str = RiskManager.check_can_trade(
                        user_id, symbol, "SELL", value_usd * 0.5, portfolio_total_usd
                    )
                except Exception as exc:
                    log.warning("RiskManager check failed for SELL %s: %s", symbol, exc)

                if ok:
                    order = _execute_sell(user_id, symbol, pct=0.5,
                                          reason=f"take-profit at +{pnl_pct:.1f}% (TP2)")
                    if order:
                        msg = f"SOLD 50% {symbol} at ${price_now:,.2f} (take-profit +{pnl_pct:.1f}%)"
                        actions_taken.append(f"✅ {msg}")
                        log.info(msg)

        # RSI overbought + in profit — respect cooldown
        elif (rsi_val is not None and rsi_val > RSI_OVERBOUGHT
              and pnl_pct is not None and pnl_pct >= TAKE_PROFIT_PCT_1):
            hours_ago = _last_trade_hours_ago(user_id, symbol)
            if hours_ago < TRADE_COOLDOWN_HOURS:
                log.info("RSI overbought signal for %s skipped — traded %.1fh ago", symbol, hours_ago)
            else:
                ok, reason_str = True, ""
                try:
                    from services.risk_manager import RiskManager
                    ok, reason_str = RiskManager.check_can_trade(
                        user_id, symbol, "SELL", value_usd * 0.5, portfolio_total_usd
                    )
                except Exception as exc:
                    log.warning("RiskManager check failed for SELL %s: %s", symbol, exc)

                if ok:
                    order = _execute_sell(user_id, symbol, pct=0.5,
                                          reason=f"RSI overbought at {rsi_val:.0f}, up {pnl_pct:.1f}%")
                    if order:
                        msg = f"SOLD 50% {symbol} at ${price_now:,.2f} (RSI overbought at {rsi_val:.0f})"
                        actions_taken.append(f"✅ {msg}")
                        log.info(msg)

    # ── Entry checks on watchlist ──────────────────────────────
    for symbol in WATCHLIST:
        if symbol in held_symbols:
            continue

        rsi_val = trend_7d = None
        try:
            from services.binance_trading import get_klines
            candles = get_klines(symbol, interval="1d", limit=35)
            if candles:
                closes   = [c["close"] for c in candles]
                rsi_val  = _calc_rsi(closes)
                trend_7d = _calc_trend_pct(closes, 7)
        except Exception as exc:
            log.warning("Kline fetch failed for watchlist %s: %s", symbol, exc)

        if not (rsi_val is not None and rsi_val < RSI_OVERSOLD
                and trend_7d is not None and trend_7d > 0):
            continue

        # Cooldown check for buys
        hours_ago = _last_trade_hours_ago(user_id, symbol)
        if hours_ago < TRADE_COOLDOWN_HOURS:
            log.info("BUY signal for %s skipped — traded %.1fh ago (cooldown %dh)",
                     symbol, hours_ago, TRADE_COOLDOWN_HOURS)
            continue

        ok, reason_str = True, ""
        try:
            from services.risk_manager import RiskManager
            ok, reason_str = RiskManager.check_can_trade(
                user_id, symbol, "BUY",
                AUTONOMOUS_BUY_AMOUNT_USD,
                portfolio_total_usd,
            )
        except Exception as exc:
            log.warning("RiskManager check failed for BUY %s: %s", symbol, exc)
            ok = False
            reason_str = str(exc)

        if ok:
            from services.performance_tracker import calculate_kelly_position
            buy_amount = calculate_kelly_position(user_id, portfolio_total_usd)
            order = _execute_buy(user_id, symbol, buy_amount,
                                 reason=f"RSI oversold at {rsi_val:.0f}, 7d trend +{trend_7d:.1f}%")
            if order:
                try:
                    price_bought = float(order.get("price", 0) or order.get("executed_price", 0)) or (
                        float(order["fills"][0]["price"]) if order.get("fills") else 0
                    )
                except (KeyError, TypeError, ValueError):
                    price_bought = 0.0
                price_str = f" at ${price_bought:,.2f}" if price_bought > 0 else ""
                msg = f"BOUGHT ${buy_amount:.0f} {symbol}{price_str} (RSI {rsi_val:.0f})"
                actions_taken.append(f"✅ {msg}")
                log.info(msg)
        else:
            log.info("BUY signal for %s blocked by risk manager: %s", symbol, reason_str)

    return {
        "user_id":             user_id,
        "holdings_count":      len(holdings),
        "portfolio_lines":     portfolio_lines,
        "actions_taken":       actions_taken,
        "portfolio_total_usd": round(portfolio_total_usd, 2),
    }


# ═══════════════════════════════════════════════════════════════
#  Scan intelligence helpers (Fear & Greed, adaptive sizing, trade history)
# ═══════════════════════════════════════════════════════════════

def get_fear_greed_index() -> dict:
    """
    Fetch the Crypto Fear & Greed Index from alternative.me (free, no API key).
    Returns {value, label, signal} or {} on failure.

    Interpretation:
      0-24  = Extreme Fear  → historically strong accumulation zone
      25-44 = Fear          → favorable for selective entries
      45-55 = Neutral       → no macro bias
      56-74 = Greed         → avoid chasing, tighten stops
      75-100 = Extreme Greed → high reversal risk, favor cash/sells
    """
    try:
        with _ur.urlopen("https://api.alternative.me/fng/?limit=1", timeout=5) as resp:
            data = _json.loads(resp.read())
        entry = data["data"][0]
        value = int(entry["value"])
        label = entry["value_classification"]
        if value < 25:
            signal = "EXTREME_FEAR — historically strong accumulation zone, buys have high historical accuracy"
        elif value < 45:
            signal = "FEAR — favorable for selective entries, be picky"
        elif value < 55:
            signal = "NEUTRAL — no macro bias, rely on individual setups"
        elif value < 75:
            signal = "GREED — avoid chasing pumps, tighten stop-losses on existing positions"
        else:
            signal = "EXTREME_GREED — high reversal risk, prefer cash; only sell signals or exits"
        return {"value": value, "label": label, "signal": signal}
    except Exception as exc:
        log.warning("Fear & Greed API failed: %s", exc)
        return {}


def _get_adaptive_buy_amount(user_id: str) -> float:
    """
    Deprecated — replaced by calculate_kelly_position() in performance_tracker.py.
    Kept for backwards compatibility only. No longer called by market_scan or _run_scan.

    Scale the autonomous buy size based on Linda's historical BUY accuracy.
    Reads linda_accuracy_score from pinned_facts (updated weekly by check_recommendation_outcomes).

    Tiers:
      < 5 data points       → $15  (cautious — not enough history)
      BUY accuracy >= 70%   → $30  (high confidence)
      BUY accuracy 50–70%   → $20  (normal)
      BUY accuracy < 50%    → $10  (reduce size until accuracy improves)
    """
    try:
        from services.memory import get_pinned_facts
        facts = get_pinned_facts(user_id)
        score_str = facts.get("linda_accuracy_score", "")
        buy_match = re.search(r"BUY:\s*(\d+)/(\d+)", score_str)
        if buy_match:
            correct = int(buy_match.group(1))
            total   = int(buy_match.group(2))
            if total < 5:
                log.info("[adaptive] Insufficient BUY history (%d trades) — using $15", total)
                return 15.0
            accuracy = correct / total
            if accuracy >= 0.70:
                log.info("[adaptive] BUY accuracy %.0f%% (high) — using $30", accuracy * 100)
                return 30.0
            elif accuracy >= 0.50:
                log.info("[adaptive] BUY accuracy %.0f%% (normal) — using $20", accuracy * 100)
                return 20.0
            else:
                log.info("[adaptive] BUY accuracy %.0f%% (low) — using $10", accuracy * 100)
                return 10.0
    except Exception as exc:
        log.warning("_get_adaptive_buy_amount failed: %s", exc)
    return AUTONOMOUS_BUY_AMOUNT_USD


def _get_recent_trades_context(user_id: str) -> str:
    """
    Return the last 5 executed trades from order_log as a compact string
    for injection into the scan prompt — helps Linda learn from recent decisions.
    """
    try:
        from services.memory import _connect
        conn = _connect()
        rows = conn.execute(
            """
            SELECT symbol, side, total_usdt, executed_price, status, created_at
            FROM order_log
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT 5
            """,
            (user_id,),
        ).fetchall()
        conn.close()
        if not rows:
            return "No recent trades yet."
        lines = []
        for r in rows:
            icon = "✅" if r["status"] in ("FILLED", "SIMULATED") else "❌"
            lines.append(
                f"{icon} {r['side']} {r['symbol']} "
                f"${r['total_usdt']:.0f} @ ${r['executed_price']:,.4f} "
                f"({r['created_at'][:10]})"
            )
        return "\n".join(lines)
    except Exception as exc:
        log.warning("_get_recent_trades_context failed: %s", exc)
        return ""


# ═══════════════════════════════════════════════════════════════
#  Linda LLM invocation helper
# ═══════════════════════════════════════════════════════════════

def _invoke_linda(user_id: str, prompt: str, use_heavy_model: bool = False,
                  force_model: str | None = None, recursion_limit: int | None = None) -> str:
    """
    Invoke Linda's full agent with the given prompt.

    force_model overrides use_heavy_model when provided.
    use_heavy_model=True  → Claude Sonnet 4.6 (MODEL_HEAVY) — deep reasoning
    use_heavy_model=False → Gemini 2.5 Flash (MODEL_STANDARD) — fast & reliable

    force_intents=[] skips the intent classifier module injection entirely.
    The autonomous scan prompts are fully self-contained — injecting modules
    like PORTFOLIO_ANALYSIS_MODULE would conflict with the custom output format.
    """
    try:
        from services.agent import build_agent, _invoke_agent
        from config import MODEL_HEAVY, MODEL_STANDARD
        if force_model:
            model = force_model
        else:
            model = MODEL_HEAVY if use_heavy_model else MODEL_STANDARD
        timeout = 300 if model == MODEL_HEAVY else 240
        # force_intents=[] → no module injection; prompt is self-contained
        agent = build_agent(user_id, current_query=prompt, force_model=model, force_intents=[],
                            force_recursion_limit=recursion_limit)
        return _invoke_agent(agent, user_id, prompt, timeout_seconds=timeout)
    except Exception as exc:
        log.error("Linda LLM invocation failed for %s: %s", user_id, exc)
    return ""


def _parse_decision_candidates(scan_output: str) -> list[str]:
    """
    Extract the DECISION_CANDIDATES line from Phase 2a output.
    Returns list of symbol strings, or [] if none found.
    """
    import re
    match = re.search(r"DECISION_CANDIDATES:\s*([^\n]+)", scan_output, re.IGNORECASE)
    if not match:
        return []
    raw = match.group(1).strip()
    if raw.upper() in ("NONE", "NONE.", ""):
        return []
    # Split by comma or space, strip punctuation, uppercase
    candidates = [c.strip(" .,;").upper() for c in re.split(r"[,\s]+", raw) if c.strip(" .,;")]
    return [c for c in candidates if c and c != "NONE"]


# ═══════════════════════════════════════════════════════════════
#  Public entry points
# ═══════════════════════════════════════════════════════════════

def market_scan(user_id: str) -> dict:
    """
    Runs every 2 hours via APScheduler interval job.

    Two-phase approach:
    1. Rule-based stop-loss check (fast, no LLM — critical exits can't wait 20s)
    2. Linda's full LLM agent makes buy/hold/sell decisions using live prices + news
       She calls execute_buy / execute_sell herself if warranted.

    Telegram is only sent if Linda actually executed a trade.
    """
    # ── Dedup guard: skip if another scan just ran ────────────
    with _scan_lock:
        now = datetime.now(timezone.utc)
        last = _last_market_scan.get(user_id)
        if last and (now - last).total_seconds() < _MIN_SCAN_INTERVAL_MINUTES * 60:
            elapsed = (now - last).total_seconds() / 60
            log.info("[2h scan] Skipped for %s — last scan was %.1f min ago (dedup guard)", user_id, elapsed)
            return {"user_id": user_id, "skipped": True, "reason": f"dedup: last scan {elapsed:.1f}min ago"}
        _last_market_scan[user_id] = now

    log.info("[2h scan] Starting market scan for user %s", user_id)

    # ── Phase 1: Rule-based stop-loss only (fast, no LLM) ────
    stop_loss_actions: list[str] = []
    holdings = _get_portfolio(user_id)
    portfolio_total_usd = _get_portfolio_total_usd(user_id)

    for holding in holdings:
        symbol    = holding["symbol"].upper()
        value_usd = holding.get("value_usd", 0.0)
        price_now = holding.get("price_usd", 0.0)
        if price_now <= 0:
            continue

        avg_entry = _get_avg_entry(user_id, symbol)
        if not avg_entry or avg_entry <= 0:
            continue

        pnl_pct = ((price_now - avg_entry) / avg_entry) * 100
        if pnl_pct <= STOP_LOSS_PCT:
            ok = True
            try:
                from services.risk_manager import RiskManager
                ok, _ = RiskManager.check_can_trade(
                    user_id, symbol, "SELL", value_usd, portfolio_total_usd
                )
            except Exception:
                pass
            if ok:
                order = _execute_sell(user_id, symbol, pct=1.0,
                                      reason=f"stop-loss at {pnl_pct:.1f}%")
                if order:
                    msg = f"STOP-LOSS: SOLD 100% {symbol} at ${price_now:,.2f} (down {abs(pnl_pct):.1f}%)"
                    stop_loss_actions.append(f"🔴 {msg}")
                    log.info(msg)

    # Alert immediately on stop-losses — don't wait for LLM
    if stop_loss_actions:
        try:
            from services.telegram_handler import send_message
            from config import TELEGRAM_ALLOWED_CHAT_ID
            send_message(
                TELEGRAM_ALLOWED_CHAT_ID,
                "🚨 *Stop-loss triggered:*\n" + "\n".join(stop_loss_actions) + "\n\n— Linda 📊",
            )
        except Exception as exc:
            log.error("Failed to send stop-loss alert: %s", exc)

    # ── Phase 2a: Gemini Flash — data gathering & scoring (NO execution) ──
    watchlist_str   = ", ".join(WATCHLIST)
    cooldown_note   = f"Do not include any coin traded in the last {TRADE_COOLDOWN_HOURS} hours as a candidate."
    fear_greed      = get_fear_greed_index()
    from services.performance_tracker import calculate_kelly_position
    adaptive_amount = calculate_kelly_position(user_id, portfolio_total_usd)
    recent_trades   = _get_recent_trades_context(user_id)

    fg_line = (
        f"Market sentiment: *{fear_greed['label']}* ({fear_greed['value']}/100) — {fear_greed['signal']}"
        if fear_greed else "Market sentiment: unavailable"
    )

    # ── Market regime (BTC 50/200 MA) ─────────────────────────
    _regime_label = "NEUTRAL"   # used below to set scoring thresholds
    try:
        from services.crypto_prices import get_btc_regime
        _regime = get_btc_regime()
        _regime_label = _regime.get("regime", "NEUTRAL")
        if _regime_label == "BEAR":
            regime_line = (
                f"MARKET REGIME: BEAR (BTC Death Cross) — MA50 ${_regime['ma50']:,.0f} < "
                f"MA200 ${_regime['ma200']:,.0f}. Tightest criteria only — high-conviction entries only."
            )
        elif _regime_label == "BULL":
            regime_line = (
                f"Market regime: BULL (BTC Golden Cross) — MA50 ${_regime['ma50']:,.0f} > "
                f"MA200 ${_regime['ma200']:,.0f}. Standard thresholds apply."
            )
        else:
            regime_line = "Market regime: NEUTRAL — standard thresholds apply."
    except Exception as _re:
        regime_line = "Market regime: unavailable (assume NEUTRAL)."

    # Regime-conditional scoring thresholds (concrete numbers LLM must follow)
    if _regime_label == "BEAR":
        _rsi_buy_threshold  = 28    # tighter than standard 40 — absorbs bear-market whipsaws
        _score_safe         = 6     # safe coins (BTC/ETH/SOL/XRP) need 6+ in bear
        _score_alt          = 7     # altcoins need 7+ in bear (very high bar)
        _position_note      = "BEAR REGIME: Reduce buy size by 30% from the adaptive amount above."
    elif _regime_label == "BULL":
        _rsi_buy_threshold  = 38    # slightly relaxed — bull trends support higher entries
        _score_safe         = 4     # standard safe coin threshold in bull
        _score_alt          = 5     # standard altcoin threshold in bull
        _position_note      = "BULL REGIME: Full adaptive position size OK."
    else:
        _rsi_buy_threshold  = 35
        _score_safe         = 5
        _score_alt          = 6
        _position_note      = ""

    gather_prompt = (
        f"SCAN DATA GATHERING — collect all market data and score coins. "
        f"DO NOT call execute_buy or execute_sell. This is analysis only.\n\n"
        f"Portfolio total: ${portfolio_total_usd:.2f} | Buy size: ${adaptive_amount:.0f}\n"
        f"{fg_line}\n"
        f"{regime_line}\n"
        f"Core watchlist: {watchlist_str}\n\n"
        f"Recent trades (avoid repeating):\n{recent_trades}\n\n"
        f"TOOL CALL ORDER:\n"
        f"1. get_binance_portfolio — current holdings and free USDT balance\n"
        f"2. get_trending_crypto — top trending coins to add to scan\n"
        f"3. get_multiple_crypto_history('BTC,ETH,SOL,XRP,BNB,ADA,AVAX,LINK,<top3trending>', days=30) — "
        f"ONE call for ALL coins. Returns RSI(14), MACD histogram, volume_ratio, change_pct_7d, "
        f"change_pct_30d, ma20_signal.\n"
        f"4. check_rotation_opportunities() — read as context, not as an order to trade.\n"
        f"   • free_usdt: how much cash is available. Low USDT means rotation is worth considering IF the setup warrants it — not a mandate.\n"
        f"   • rotation_candidates: ranked by confidence. Only act on them if the buy candidate is genuinely stronger than the held coin.\n"
        f"   • BTC and ETH need sell_score >= 4 before considering rotation — do not rotate core stores of value on minor signals.\n"
        f"   • Core watchlist coins (BTC/ETH/SOL/XRP/BNB/ADA/AVAX/LINK) are preferred buy targets over trending coins.\n"
        f"   • Trending coin rotations only if buy_score >= 5 and halal-confirmed. No trade is always valid.\n"
        f"5. search_financial_news('crypto market') — recent headlines\n"
        f"6. HALAL CHECK: For trending coins NOT in the core watchlist, call check_halal_compliance.\n"
        f"   If Haram → skip immediately.\n"
        f"7. RUG RISK CHECK: For any coin NOT in [BTC,ETH,SOL,XRP,BNB,ADA,AVAX,LINK], call check_rug_risk(symbol).\n"
        f"   HIGH (top 10 holders >60%) = hard skip — do not include in DECISION_CANDIDATES.\n"
        f"   ELEVATED (40-60%) = proceed only if score >= threshold+1 AND use half position size.\n\n"
        f"SCORING — tally each coin:\n"
        f"  +2 pts: RSI < {_rsi_buy_threshold} (oversold per current regime) OR RSI < 45 + Fear&Greed < 25\n"
        f"  +2 pts: MACD histogram > 0 (bullish)\n"
        f"  +1 pt:  7d trend positive\n"
        f"  +1 pt:  30d trend not deeply negative (> -20%)\n"
        f"  +1 pt:  volume_ratio >= 0.8\n"
        f"  +1 pt:  Positive news catalyst\n"
        f"  +2 pts: Fear & Greed < 25\n"
        f"  +1 pt:  SAFE COIN BONUS — BTC, ETH, XRP, SOL\n"
        f"  THRESHOLD: score >= {_score_safe} for safe coins (BTC/ETH/SOL/XRP), >= {_score_alt} for altcoins\n"
        f"  If Fear & Greed > 75: raise thresholds by 1 more\n"
        f"  {_position_note}\n"
        f"  {cooldown_note}\n\n"
        f"SELL SIGNALS (note if a held coin meets any):\n"
        f"  • RSI > 72 AND in profit\n"
        f"  • MACD bearish crossover AND RSI > 60\n"
        f"  • Price >15% above MA20\n"
        f"  • Strong confirmed bad news\n"
        f"ROTATION (consider, do not force):\n"
        f"  • Only rotate if: held coin is clearly weakening (sell_score >= 2) AND buy candidate is strong (buy_score >= 5)\n"
        f"  • BTC/ETH: require sell_score >= 4 before even considering rotation\n"
        f"  • Low free_usdt makes rotation worth evaluating — but only if the setup independently justifies it\n"
        f"  • Partial rotation (50%) is preferred over full exit when sell signal is moderate\n\n"
        f"OUTPUT FORMAT — one line per coin scored:\n"
        f"  coin | score=X | RSI=X | MACD=bullish/bearish | 7d=X% | vol=X | news=pos/neg/neutral | verdict\n\n"
        f"FINAL LINE (mandatory, exact format):\n"
        f"DECISION_CANDIDATES: <comma-separated symbols that hit threshold> or NONE\n"
        f"Example: DECISION_CANDIDATES: BTC, SOL\n"
        f"Example: DECISION_CANDIDATES: NONE"
    )

    from config import MODEL_STANDARD
    scan_data = _invoke_linda(user_id, gather_prompt, force_model=MODEL_STANDARD)
    log.info("[2h scan] Phase 2a (Gemini) complete. Output: %s", scan_data[:300] if scan_data else "(empty)")

    # ── Phase 2b: Sonnet — decision + execution (only if candidates exist) ──
    candidates = _parse_decision_candidates(scan_data)
    linda_response = scan_data  # default: use gather output as the response

    if candidates:
        log.info("[2h scan] Phase 2b (Sonnet) triggered for candidates: %s", candidates)
        candidates_str = ", ".join(candidates)

        # ── Pre-fetch everything Sonnet would spend API calls on ──────────────
        # Debate (Gemini Flash), volatility (Binance API), risk (SQLite) are all
        # fetched here in Python — zero Sonnet calls. Sonnet then only needs to
        # read the results and call execute_buy/sell (~2 loops instead of ~4-5).
        from services.debate import run_trade_debate
        from services.agent import get_asset_volatility
        from services.risk_manager import RiskManager

        pre_fetched_blocks = []

        # Risk status — one call covers all candidates
        try:
            rm = RiskManager()
            risk_status = rm.get_risk_status(user_id, portfolio_total_usd)
            pre_fetched_blocks.append(
                f"=== RISK STATUS (pre-fetched) ===\n"
                f"open_positions={risk_status.get('open_positions',0)} | "
                f"daily_pnl_pct={risk_status.get('daily_pnl_pct','?')} | "
                f"can_trade={risk_status.get('can_trade',True)} | "
                f"market_regime={risk_status.get('market_regime','NEUTRAL')} | "
                f"risk_flags={risk_status.get('risk_flags', [])}"
            )
            risk_blocked = not risk_status.get("can_trade", True)
            risk_block_reason = risk_status.get("block_reason", "")
        except Exception as exc:
            log.warning("[2h scan] Pre-fetch risk_status failed: %s", exc)
            risk_blocked = False
            risk_block_reason = ""
            pre_fetched_blocks.append("=== RISK STATUS: unavailable — proceed with caution ===")

        # Debate + volatility per candidate
        for sym in candidates:
            sym = sym.strip().upper()
            sym_block = [f"\n=== {sym} PRE-ANALYSIS ==="]

            # Debate
            try:
                debate_result = run_trade_debate(sym)
                sym_block.append(f"--- DEBATE ---\n{debate_result}")
            except Exception as exc:
                log.warning("[2h scan] Pre-fetch debate failed for %s: %s", sym, exc)
                sym_block.append(f"--- DEBATE: unavailable ({exc}) ---")

            # ATR volatility (pure Binance API — no LLM)
            try:
                import json as _json
                vol_raw = get_asset_volatility(sym)
                vol = _json.loads(vol_raw) if isinstance(vol_raw, str) else vol_raw
                sym_block.append(
                    f"--- VOLATILITY ---\n"
                    f"recommended_stop_pct={vol.get('recommended_stop_pct', 5.0)} | "
                    f"atr_pct={vol.get('atr_pct','?')} | "
                    f"label={vol.get('volatility_label','?')}"
                )
            except Exception as exc:
                log.warning("[2h scan] Pre-fetch volatility failed for %s: %s", sym, exc)
                sym_block.append(f"--- VOLATILITY: unavailable — use fallback stop 5.0% ---")

            pre_fetched_blocks.append("\n".join(sym_block))

        pre_fetched_str = "\n".join(pre_fetched_blocks)

        decide_prompt = (
            f"TRADE DECISION PHASE — all analysis pre-loaded. Yaseen has pre-authorized execution.\n\n"
            f"=== PRE-SCAN DATA ===\n{scan_data}\n=== END PRE-SCAN DATA ===\n\n"
            f"{pre_fetched_str}\n\n"
            f"CANDIDATES: {candidates_str} | Buy size: ${adaptive_amount:.0f}\n\n"
            f"ALL debate verdicts and volatility data are above — do NOT call debate_trade or "
            f"get_asset_volatility or get_risk_status again. That data is already loaded.\n\n"
            f"YOUR ONLY TOOL CALLS:\n"
            f"• execute_buy(symbol, quantity_usdt, stop_loss_pct, linda_reasoning) "
            f"  — use recommended_stop_pct from volatility above\n"
            f"• execute_sell(symbol, quantity, pct, stop_loss_order_id, linda_reasoning)\n\n"
            f"REGIME RULES ({_regime_label}):\n"
            f"{'- BEAR MARKET: Only execute buys with RSI < 28 AND score >= 6 (safe coins) or >= 7 (alts). Reduce position size 30% from the buy size above. When in doubt → SKIP.' if _regime_label == 'BEAR' else ''}"
            f"{'- BULL MARKET: Standard thresholds. Full position size OK. Slightly relaxed RSI (< 38 acceptable).' if _regime_label == 'BULL' else ''}"
            f"{'- NEUTRAL: Standard thresholds (RSI < 35, score >= 5 safe / >= 6 alts).' if _regime_label == 'NEUTRAL' else ''}\n\n"
            f"DECISION RULES:\n"
            f"- If FACILITATOR VERDICT says BEAR prevailed → SKIP\n"
            f"- If risk can_trade=False → SKIP all buys ({risk_block_reason})\n"
            f"- If bear wins debate → SKIP even if RSI is low\n"
            f"- No trade is always valid — do not force\n\n"
            f"ROTATION EXECUTION (if rotating a coin):\n"
            f"- Call execute_sell FIRST, then execute_buy with the freed capital\n"
            f"- PARTIAL rotation: use pct=0.5 in execute_sell (sell 50% of position)\n"
            f"- FULL rotation: use pct=1.0 in execute_sell (sell entire position)\n"
            f"- Always include linda_reasoning in both calls explaining why this coin is being rotated out\n\n"
            f"Reply: one line per candidate. "
            f"Executed: coin | BUY/SELL | $amount | price | Confidence: X% | reason. "
            f"Skipped: coin | SKIP | reason."
        )
        from config import MODEL_SCAN as _MODEL_SCAN
        sonnet_response = _invoke_linda(user_id, decide_prompt, force_model=_MODEL_SCAN,
                                        recursion_limit=5)
        log.info("[2h scan] Phase 2b (%s) complete. Output: %s", _MODEL_SCAN,
                 sonnet_response[:300] if sonnet_response else "(empty)")
        if sonnet_response:
            linda_response = scan_data + "\n\n=== DECISION ===\n" + sonnet_response
    else:
        log.info("[2h scan] No candidates — Sonnet skipped (cost saved)")

    # NOTE: Do NOT send Telegram here when called from manual trigger (app.py handles it)
    # Only send autonomously when this is a scheduled scan (no user query triggered it)
    # The linda_response is returned to the caller - app.py will send it if manually triggered

    return {
        "user_id":             user_id,
        "stop_loss_actions":   stop_loss_actions,
        "linda_response":      linda_response,
        "portfolio_total_usd": round(portfolio_total_usd, 2),
    }


def morning_briefing(user_id: str) -> dict:
    """
    Runs once daily at 09:00 UTC (12:00 Bahrain time).

    Invokes Linda's full agent with a comprehensive morning scan prompt.
    Linda fetches prices, reads news, reviews portfolio, executes trades if
    warranted, and writes a morning briefing — all in one agent call.
    The briefing is sent to Telegram.
    """
    log.info("[morning briefing] Starting for user %s", user_id)

    portfolio_total_usd = _get_portfolio_total_usd(user_id)
    watchlist_str = ", ".join(WATCHLIST)
    fear_greed = get_fear_greed_index()
    fg_line = (
        f"Market sentiment: *{fear_greed['label']}* ({fear_greed['value']}/100) — {fear_greed['signal']}"
        if fear_greed else "Market sentiment: unavailable"
    )

    # Pre-fetch Binance Web3 trending tokens for discovery section
    _binance_trending_line = ""
    try:
        from services.binance_signals import get_trending_tokens_binance
        _bt = get_trending_tokens_binance(chain_id="56", limit=5)
        if _bt:
            _bt_str = ", ".join(
                f"{t['symbol']} ({t['price_change_24h']:+.1f}%)" for t in _bt if t.get("symbol")
            )
            _binance_trending_line = f"Binance Web3 trending (BSC, 24h): {_bt_str}"
    except Exception as _bte:
        log.debug("Binance trending fetch skipped: %s", _bte)

    prompt = (
        f"MORNING BRIEFING — daily report, Yaseen pre-authorized. 09:00 UTC.\n\n"
        f"Portfolio total: ${portfolio_total_usd:.2f} | {fg_line}\n"
        f"Core watchlist (for opportunity scan only): {watchlist_str}\n"
        + (f"{_binance_trending_line}\n" if _binance_trending_line else "")
        + f"\n"
        f"TOOL CALL ORDER — call ALL of these before writing anything:\n"
        f"1. get_binance_portfolio — get ACTUAL current holdings. This defines what goes in Holdings section.\n"
        f"2. get_trending_crypto — top 3 trending coins to check as entry opportunities\n"
        f"3. get_multiple_crypto_history('<held_symbols_from_step1>', days=14) — ONE batch call for ALL held "
        f"coins only (e.g. 'BTC,ADA,LINK,BNB' — use EXACTLY what step 1 returned, not the watchlist). "
        f"Returns RSI(14), MACD histogram, volume_ratio, change_pct_7d, ma20_signal.\n"
        f"4. search_financial_news('crypto market news today') — latest headlines\n"
        f"5. OPTIONAL — if any watchlist or trending coin looks interesting (RSI < 40 or strong news), "
        f"call get_multiple_crypto_history for those coins too.\n\n"
        f"MORNING BRIEFING FORMAT (write using ONLY real numbers from tool calls):\n\n"
        f"Good morning Yaseen! Here's your daily scan 🌅\n\n"
        f"*Portfolio:* $[total from get_binance_portfolio] ([breakdown of held coins])\n\n"
        f"*Holdings Checklist:* (ONLY coins returned by get_binance_portfolio — no others)\n"
        f"• [coin]: $[price] | RSI=[num] ([oversold/neutral/overbought]) | MACD: [bullish/bearish] | "
        f"7d: [%] | P&L: [% vs avg entry if known] → [HOLD or SELL — NEVER BUY; buy decisions go through TRADE_ENTRY] — [1-sentence reason]\n\n"
        f"*Best Entry Opportunities:* (from watchlist + trending — ONLY flag if RSI < 35 AND MACD histogram > 0, or very strong catalyst. Do NOT flag coins with RSI > 55 — they are not oversold.)\n"
        f"• [coin]: $[price] | RSI=[num] | MACD: [histogram] | Halal: ✅/❌ | [why interesting or skip]\n"
        f"  PRIORITY: BTC, ETH, XRP, SOL — prefer these over altcoins when RSI + MACD are comparable.\n"
        f"  RULE: For coins NOT in {watchlist_str}, call check_halal_compliance first. Skip if Haram.\n"
        f"  RULE: Do NOT list watchlist coins here if you do not have fresh data from tool calls — skip them.\n"
        f"  RULE: Before ANY execute_buy, call debate_trade(symbol) first. Only buy if bull case wins.\n\n"
        f"*Trades Executed:*\n"
        f"• [coin | BUY/SELL | $amount | price | stop-loss | reason] — or None\n\n"
        f"*Market News (3 bullets max):*\n"
        f"• [real headlines only — from search_financial_news]\n\n"
        f"*Risk Outlook:* [1-2 sentences — overall market temperature based on Fear&Greed + news]\n\n"
        f"— Linda 📊\n\n"
        f"CRITICAL: Holdings Checklist = ONLY coins actually held (from get_binance_portfolio result). "
        f"Do NOT analyze ETH, SOL, XRP, AVAX or any other watchlist coin as 'holdings' unless "
        f"get_binance_portfolio explicitly returned them as held positions. All numbers from tool calls only."
    )

    linda_response = _invoke_linda(user_id, prompt, use_heavy_model=False)

    if not linda_response:
        linda_response = "Morning scan completed — no significant signals detected today."

    log.info("[morning briefing] Linda response length: %d chars", len(linda_response))

    try:
        from services.telegram_handler import send_message
        from config import TELEGRAM_ALLOWED_CHAT_ID
        send_message(TELEGRAM_ALLOWED_CHAT_ID, f"🌅 {linda_response}")
        log.info("Morning briefing sent to Telegram for user %s", user_id)

        # Send portfolio chart — 7-day trend up to today's live value
        _build_and_send_portfolio_chart(
            user_id,
            look_back_days=7,
            title="Portfolio — 7-Day Trend",
            note="Daily snapshots + live value",
        )
    except Exception as exc:
        log.error("Failed to send morning briefing: %s", exc)

    return {
        "user_id":             user_id,
        "portfolio_total_usd": round(portfolio_total_usd, 2),
        "linda_response":      linda_response,
    }


def daily_autonomous_scan(user_id: str) -> dict:
    """Backwards-compatible alias — calls morning_briefing."""
    return morning_briefing(user_id)


# ═══════════════════════════════════════════════════════════════
#  Multi-user entry points (called by APScheduler)
# ═══════════════════════════════════════════════════════════════

def _run_for_all_users(fn, label: str) -> None:
    """Helper: run fn(user_id) for every active user, log errors per-user."""
    log.info("[Scheduled] %s starting...", label)
    try:
        from services.performance_tracker import get_all_active_user_ids
        user_ids = get_all_active_user_ids()
    except Exception as exc:
        log.error("Could not retrieve active user IDs for %s: %s", label, exc)
        return

    if not user_ids:
        log.info("No active users found — skipping %s", label)
        return

    ok = 0
    for uid in user_ids:
        try:
            fn(uid)
            ok += 1
        except Exception as exc:
            log.error("%s failed for user %s: %s", label, uid, exc)
    log.info("[Scheduled] %s done: %d/%d users", label, ok, len(user_ids))


# ═══════════════════════════════════════════════════════════════
#  Hourly pre-scan filter — free Python rule check, no LLM
# ═══════════════════════════════════════════════════════════════

# RSI thresholds for pre-scan trigger
_PRE_SCAN_RSI_BUY    = 36    # oversold → potential entry
_PRE_SCAN_RSI_SELL   = 70    # overbought → potential exit on held coin
_PRE_SCAN_MOMENTUM   = 10.0  # 14d change % + RSI in 45-65 range → breakout


def _quick_rsi(symbol: str) -> dict:
    """
    Fast RSI + trend check for one coin — pure Python, no LLM, no cost.
    Returns {symbol, rsi, change_pct_14d, price} or {} on failure.
    """
    try:
        from services import crypto_prices as _cp
        data = _cp.get_historical_prices(symbol, days=15)
        if not data or len(data) < 15:
            return {}
        prices = [d["price"] for d in data]
        deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
        gains  = [max(d, 0) for d in deltas[-14:]]
        losses = [abs(min(d, 0)) for d in deltas[-14:]]
        avg_g = sum(gains) / 14
        avg_l = sum(losses) / 14
        rsi = round(100 - (100 / (1 + avg_g / avg_l)), 1) if avg_l else 100.0
        change_pct = round((prices[-1] - prices[0]) / prices[0] * 100, 2) if prices[0] else 0
        return {"symbol": symbol, "rsi": rsi, "change_pct_14d": change_pct, "price": prices[-1]}
    except Exception as exc:
        log.debug("_quick_rsi failed for %s: %s", symbol, exc)
        return {}


def hourly_pre_scan(user_id: str) -> dict:
    """
    Runs every hour — pure Python, zero API cost.

    Quickly checks RSI and momentum for all watchlist coins.
    If any signal clears the threshold → triggers a full Claude Sonnet market_scan().
    If nothing interesting is found → returns silently (no Claude call, no cost).

    Full market_scan also runs every 4 hours independently as a safety net.
    """
    signals: list[str] = []

    # Regime-aware RSI buy threshold — tighter in bear market to avoid false entries
    try:
        from services.crypto_prices import get_btc_regime as _gbr
        _pre_regime = _gbr().get("regime", "NEUTRAL")
    except Exception:
        _pre_regime = "NEUTRAL"
    _effective_rsi_buy = 28 if _pre_regime == "BEAR" else (38 if _pre_regime == "BULL" else _PRE_SCAN_RSI_BUY)

    for symbol in WATCHLIST:
        info = _quick_rsi(symbol)
        if not info:
            continue
        rsi    = info["rsi"]
        change = info["change_pct_14d"]

        if rsi < _effective_rsi_buy:
            signals.append(f"{symbol} RSI={rsi:.0f} (oversold — {_pre_regime} regime)")
        elif rsi > _PRE_SCAN_RSI_SELL:
            signals.append(f"{symbol} RSI={rsi:.0f} (overbought — check holdings)")
        elif change > _PRE_SCAN_MOMENTUM and _effective_rsi_buy < rsi < 65:
            signals.append(f"{symbol} +{change:.1f}% momentum (RSI={rsi:.0f})")

    # Also check any held coins NOT in the watchlist for overbought/rotation signals
    # (covers trending coins Yaseen may hold that aren't in WATCHLIST)
    try:
        held_portfolio = _get_portfolio(user_id)
        watchlist_set = set(WATCHLIST)
        for holding in held_portfolio:
            sym = holding.get("symbol", "").upper()
            if sym in watchlist_set:
                continue  # already checked in the loop above
            info = _quick_rsi(sym)
            if not info:
                continue
            rsi = info["rsi"]
            if rsi > _PRE_SCAN_RSI_SELL:
                signals.append(f"{sym} RSI={rsi:.0f} (held coin overbought — check rotation)")
    except Exception as _exc:
        log.debug("[1h pre-scan] held-coin check failed: %s", _exc)

    if signals:
        log.info("[1h pre-scan] Signals: %s — triggering Claude scan", signals)
        result = market_scan(user_id)
        return {**result, "pre_scan_signals": signals, "claude_triggered": True}

    log.info("[1h pre-scan] No signals detected — skipping Claude (saving cost)")
    return {"pre_scan_signals": [], "claude_triggered": False, "portfolio_total_usd": 0}


def market_scan_all_users() -> None:
    """Runs every 4 hours — full Claude scan regardless (safety net)."""
    _run_for_all_users(market_scan, "4h market scan")


def hourly_pre_scan_all_users() -> None:
    """Runs every hour — free rule check, triggers Claude only when signals exist."""
    _run_for_all_users(hourly_pre_scan, "1h pre-scan")


def morning_briefing_all_users() -> None:
    """Runs at 09:00 UTC — LLM briefing + Telegram summary."""
    _run_for_all_users(morning_briefing, "morning briefing")


def daily_autonomous_scan_all_users() -> None:
    """Backwards-compatible alias — same as morning_briefing_all_users."""
    morning_briefing_all_users()


def evening_briefing(user_id: str) -> dict:
    """
    Runs daily at 17:00 UTC (20:00 Bahrain time).

    Sends a lightweight end-of-day portfolio snapshot to Telegram:
    - Text summary: current value, start-of-day value, today's P&L
    - Chart: 7-day trend with today's live close value as the final point

    No LLM call — pure data, zero AI cost.
    """
    log.info("[evening briefing] Starting for user %s", user_id)
    try:
        from services.memory import _connect
        from services.telegram_handler import send_message
        from config import TELEGRAM_ALLOWED_CHAT_ID

        live_val  = _get_portfolio_total_usd(user_id)
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        conn = _connect()
        row  = conn.execute(
            "SELECT total_usd FROM networth_daily WHERE user_id = ? AND date = ?",
            (user_id, today_str),
        ).fetchone()
        conn.close()

        if row:
            start_val  = float(row["total_usd"])
            change_usd = live_val - start_val
            change_pct = (change_usd / start_val * 100) if start_val > 0 else 0.0
            sign       = "+" if change_usd >= 0 else ""
            arrow      = "↑" if change_usd >= 0 else "↓"
            msg = (
                f"Evening Portfolio Check\n\n"
                f"Current value:  ${live_val:.2f}\n"
                f"Start of day:   ${start_val:.2f}\n"
                f"Today's P&L:    {sign}${change_usd:.2f} ({sign}{change_pct:.1f}%) {arrow}"
            )
        else:
            msg = f"Evening Portfolio Check\n\nCurrent value: ${live_val:.2f}"

        send_message(TELEGRAM_ALLOWED_CHAT_ID, msg)

        # Send today's-progress chart — same 7-day view, "Now" = EOD value
        _build_and_send_portfolio_chart(
            user_id,
            look_back_days=7,
            title="Today's Portfolio Progress",
            note="Start of day snapshot  →  live close",
        )

        return {"user_id": user_id, "live_val": round(live_val, 2), "sent": True}
    except Exception as exc:
        log.error("[evening briefing] Failed for %s: %s", user_id, exc)
        return {"user_id": user_id, "error": str(exc), "sent": False}


def evening_briefing_all_users() -> None:
    """Runs at 17:00 UTC — end-of-day portfolio snapshot + chart."""
    _run_for_all_users(evening_briefing, "evening briefing")
