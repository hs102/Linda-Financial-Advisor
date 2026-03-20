"""
Hard-coded risk controls for Linda Financial Advisor.

These checks run BEFORE any trade is executed and CANNOT be overridden
by the agent or by Yaseen's instructions.  They protect against:

  1. Oversized positions (>20% of portfolio in one asset)
  2. Too many concurrent active positions (>5)
  3. Consecutive losing trades (3 in a row → 24h cooling-off)
  4. Daily portfolio drawdown limit (>10% down today)
  5. Buying into a parabolic pump (asset up >40% in 7 days)

Config values are read from config.py.  If they are not yet present,
safe hard-coded defaults are used so the module always works.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from services.memory import _connect

log = logging.getLogger(__name__)

# ── Regime cache (refreshed every 4h) ────────────────────────
_regime_cache: dict[str, Any] = {"data": None, "fetched_at": None}
_REGIME_CACHE_HOURS = 4.0


# ── Load risk thresholds from config with graceful fallbacks ─────────

def _cfg(name: str, default: float) -> float:
    """Read a float config value, returning *default* if not defined."""
    try:
        import config as _cfg_mod
        return float(getattr(_cfg_mod, name, default))
    except Exception:
        return default


def _risk_max_position_pct() -> float:
    return _cfg("RISK_MAX_POSITION_PCT", 0.20)


def _risk_max_daily_loss_pct() -> float:
    return _cfg("RISK_MAX_DAILY_LOSS_PCT", 0.10)


def _risk_max_open_positions() -> int:
    return int(_cfg("RISK_MAX_OPEN_POSITIONS", 5))


def _risk_consecutive_loss_pause() -> int:
    return int(_cfg("RISK_CONSECUTIVE_LOSS_PAUSE", 3))


def _risk_stoploss_cooldown_hours() -> float:
    return _cfg("RISK_STOPLOSS_COOLDOWN_HOURS", 24.0)


def _risk_pump_threshold_7d() -> float:
    return _cfg("RISK_PUMP_THRESHOLD_7D", 0.40)


def _get_market_regime() -> dict[str, Any]:
    """
    Return BTC's market regime (BULL/BEAR/NEUTRAL), cached for 4h to avoid
    hammering Binance on every pre-trade check.
    """
    now = datetime.now(timezone.utc)
    if (
        _regime_cache["data"] is not None
        and _regime_cache["fetched_at"] is not None
        and (now - _regime_cache["fetched_at"]).total_seconds() < _REGIME_CACHE_HOURS * 3600
    ):
        return _regime_cache["data"]
    try:
        from services.crypto_prices import get_btc_regime
        data = get_btc_regime()
        _regime_cache["data"] = data
        _regime_cache["fetched_at"] = now
        return data
    except Exception as exc:
        log.warning("_get_market_regime failed (non-fatal): %s", exc)
        return {"regime": "NEUTRAL", "ma50": 0.0, "ma200": 0.0, "cross": "none", "gap_pct": 0.0}


# ═══════════════════════════════════════════════════════════════
#  Internal helpers
# ═══════════════════════════════════════════════════════════════

def _recent_stoploss_triggered(user_id: str, symbol: str, hours: float) -> tuple[bool, str]:
    """
    Returns (True, timestamp_str) if a stop-loss was triggered on this symbol
    within the last `hours` hours, (False, "") otherwise.
    Detects stop-losses via order_log SELL entries where linda_reasoning mentions 'stop'.
    """
    conn = _connect()
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
        row = conn.execute(
            """SELECT created_at FROM order_log
               WHERE user_id = ? AND symbol = ? AND side = 'SELL'
               AND (LOWER(linda_reasoning) LIKE '%stop%loss%'
                    OR LOWER(linda_reasoning) LIKE '%stop loss%'
                    OR LOWER(linda_reasoning) LIKE '%atr stop%'
                    OR LOWER(linda_reasoning) LIKE '%stop-loss%')
               AND created_at >= ?
               ORDER BY created_at DESC LIMIT 1""",
            (user_id, symbol.upper(), cutoff),
        ).fetchone()
        if row:
            return True, row["created_at"]
        return False, ""
    except Exception as exc:
        log.debug("_recent_stoploss_triggered check failed (non-fatal): %s", exc)
        return False, ""
    finally:
        conn.close()


def _count_active_positions(user_id: str) -> int:
    """Return the number of currently active tracked_trades."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(DISTINCT symbol) AS cnt FROM tracked_trades WHERE user_id = ? AND status = 'active'",
            (user_id,),
        ).fetchone()
        return int(row["cnt"]) if row else 0
    except Exception as exc:
        log.warning("_count_active_positions failed (non-fatal): %s", exc)
        return 0
    finally:
        conn.close()


def _get_last_n_completed_trades(user_id: str, n: int) -> list[dict[str, Any]]:
    """
    Return the last *n* completed tracked_trades ordered by completion time,
    newest first.  Each dict has keys: symbol, final_pnl, completed_at.
    """
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT symbol, final_pnl, completed_at
            FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND final_pnl IS NOT NULL
            ORDER BY completed_at DESC
            LIMIT ?
            """,
            (user_id, n),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as exc:
        log.warning("_get_last_n_completed_trades failed (non-fatal): %s", exc)
        return []
    finally:
        conn.close()


def _get_today_networth_change_pct(user_id: str) -> float | None:
    """
    Look up today's change_from_yesterday_pct from the networth_daily table.
    Returns None if no record exists for today.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT change_from_yesterday_pct FROM networth_daily WHERE user_id = ? AND date = ?",
            (user_id, today),
        ).fetchone()
        return float(row["change_from_yesterday_pct"]) if row else None
    except Exception as exc:
        log.warning("_get_today_networth_change_pct failed (non-fatal): %s", exc)
        return None
    finally:
        conn.close()


def _get_7d_price_change_pct(symbol: str) -> float | None:
    """
    Fetch the 7-day price change percentage for *symbol* from CoinGecko.
    Returns None if the data cannot be retrieved.
    """
    try:
        from services.crypto_prices import get_historical_prices

        prices = get_historical_prices(symbol, days=8)
        if not prices or len(prices) < 2:
            return None

        # prices is a list of {"timestamp": int, "price": float}, oldest first
        price_7d_ago = float(prices[0]["price"])
        price_now    = float(prices[-1]["price"])

        if price_7d_ago <= 0:
            return None

        return ((price_now - price_7d_ago) / price_7d_ago) * 100.0
    except Exception as exc:
        log.warning("_get_7d_price_change_pct(%s) failed (non-fatal): %s", symbol, exc)
        return None


# ═══════════════════════════════════════════════════════════════
#  RiskManager
# ═══════════════════════════════════════════════════════════════

class RiskManager:
    """
    Stateless collection of hard-coded pre-trade risk checks.

    All public methods are @staticmethod so they can be called without
    instantiating the class:

        ok, reason = RiskManager.check_can_trade(
            user_id, symbol, "BUY", 500.0, 5000.0
        )
    """

    @staticmethod
    def check_can_trade(
        user_id: str,
        symbol: str,
        side: str,
        amount_usdt: float,
        portfolio_total_usd: float,
    ) -> tuple[bool, str]:
        """
        Run all pre-trade risk checks in order.  Returns on first failure.

        Args:
            user_id:             The user's identifier.
            symbol:              Asset ticker being traded (e.g. "BTC").
            side:                "BUY" or "SELL".
            amount_usdt:         Size of the intended trade in USD.
            portfolio_total_usd: Current total portfolio value in USD.

        Returns:
            (True, "")            — all checks passed, trade is allowed.
            (False, reason_str)   — a check failed; reason_str explains why.
        """
        symbol = symbol.upper().strip()
        side   = side.upper().strip()

        # ── 1. Side validation ────────────────────────────────────────
        if side not in ("BUY", "SELL"):
            reason = f"Invalid trade side '{side}' — must be BUY or SELL."
            log.warning("Risk check failed [side]: %s", reason)
            return False, reason

        # ── BUY-only checks (1b + 2–6) ───────────────────────────────────
        if side == "BUY":

            # ── 1b. Regime gate (BEAR market = tighter RSI required) ─
            # This check does NOT block the trade — it injects context via the
            # reason string so the agent adjusts RSI threshold and position size.
            # Hard block only when RSI is explicitly known to be above 30 in a BEAR market.
            # (RSI is not passed to risk_manager — that check lives in the prompt module.)
            regime = _get_market_regime()
            if regime["regime"] == "BEAR":
                log.info(
                    "[REGIME] BEAR regime active (Death Cross) — ma50=%.0f < ma200=%.0f. "
                    "Entry criteria tightened.",
                    regime["ma50"], regime["ma200"],
                )
                # Append regime warning to any subsequent failure reasons
                # (stored as module-level state for the duration of this check)
                _bear_regime_note = (
                    f" [BEAR REGIME: BTC Death Cross active — MA50 ${regime['ma50']:,.0f} < "
                    f"MA200 ${regime['ma200']:,.0f}. Tighter entry criteria apply.]"
                )
            else:
                _bear_regime_note = ""

            # ── 2. Position size ─────────────────────────────────────
            max_position_pct = _risk_max_position_pct()
            if portfolio_total_usd > 0:
                position_pct = amount_usdt / portfolio_total_usd
                if position_pct > max_position_pct:
                    reason = (
                        f"Position size too large: ${amount_usdt:,.2f} is "
                        f"{position_pct * 100:.1f}% of portfolio — max allowed is "
                        f"{max_position_pct * 100:.0f}%. "
                        f"Reduce to ${portfolio_total_usd * max_position_pct:,.2f} or less."
                    )
                    log.warning("Risk check failed [position_size]: %s", reason)
                    return False, reason

            # ── 2b. Stop-loss cooldown ────────────────────────────────
            cooldown_hours = _risk_stoploss_cooldown_hours()
            sl_hit, sl_at = _recent_stoploss_triggered(user_id, symbol, cooldown_hours)
            if sl_hit:
                try:
                    sl_dt = datetime.strptime(sl_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    resume_at = (sl_dt + timedelta(hours=cooldown_hours)).strftime("%Y-%m-%d %H:%M UTC")
                    hours_ago = (datetime.now(timezone.utc) - sl_dt).total_seconds() / 3600
                except Exception:
                    resume_at = "unknown"
                    hours_ago = 0
                reason = (
                    f"{symbol} stop-loss was triggered {hours_ago:.1f}h ago. "
                    f"Re-entry blocked for {cooldown_hours:.0f}h to avoid re-entering a losing position. "
                    f"Cooldown lifts at {resume_at}."
                )
                log.warning("Risk check failed [stoploss_cooldown]: %s", reason)
                return False, reason

            # ── 3. Open positions ─────────────────────────────────────
            max_positions = _risk_max_open_positions()
            open_count = _count_active_positions(user_id)
            if open_count >= max_positions:
                reason = (
                    f"Max open positions reached: {open_count}/{max_positions} active trades. "
                    "Close an existing position before opening a new one."
                )
                log.warning("Risk check failed [open_positions]: %s", reason)
                return False, reason

            # ── 4. Consecutive losses ─────────────────────────────────
            loss_pause = _risk_consecutive_loss_pause()
            recent_trades = _get_last_n_completed_trades(user_id, loss_pause)

            if len(recent_trades) >= loss_pause:
                all_losses = all(
                    t["final_pnl"] is not None and float(t["final_pnl"]) < 0
                    for t in recent_trades[:loss_pause]
                )
                if all_losses:
                    # Check if the most recent loss was within the last 24 hours
                    most_recent_completed_at = recent_trades[0].get("completed_at", "")
                    try:
                        completed_dt = datetime.strptime(
                            most_recent_completed_at, "%Y-%m-%d %H:%M:%S"
                        ).replace(tzinfo=timezone.utc)
                        hours_since = (
                            datetime.now(timezone.utc) - completed_dt
                        ).total_seconds() / 3600.0
                        if hours_since <= 24.0:
                            reason = (
                                f"Cooldown active: {loss_pause} consecutive losing trades detected. "
                                f"Last loss was {hours_since:.1f}h ago. "
                                f"Trading paused until {(completed_dt + timedelta(hours=24)).strftime('%Y-%m-%d %H:%M')} UTC."
                            )
                            log.warning("Risk check failed [consecutive_losses]: %s", reason)
                            return False, reason
                    except (ValueError, TypeError) as exc:
                        log.debug("Could not parse completed_at timestamp: %s", exc)

            # ── 5. Daily drawdown ─────────────────────────────────────
            max_daily_loss_pct = _risk_max_daily_loss_pct()
            daily_change = _get_today_networth_change_pct(user_id)
            if daily_change is not None:
                # daily_change is stored as a percentage (e.g. -12.5 means down 12.5%)
                if daily_change < -(max_daily_loss_pct * 100):
                    reason = (
                        f"Daily drawdown limit hit: portfolio is down {abs(daily_change):.1f}% today "
                        f"(limit: {max_daily_loss_pct * 100:.0f}%). "
                        "All new buys are blocked until tomorrow."
                    )
                    log.warning("Risk check failed [daily_drawdown]: %s", reason)
                    return False, reason

            # ── 6. Pump check ─────────────────────────────────────────
            pump_threshold = _risk_pump_threshold_7d()
            change_7d = _get_7d_price_change_pct(symbol)
            if change_7d is not None and change_7d > (pump_threshold * 100):
                reason = (
                    f"{symbol} is up {change_7d:.1f}% in the last 7 days — "
                    f"exceeds the {pump_threshold * 100:.0f}% pump threshold. "
                    "Buying into a parabolic move carries extreme retracement risk."
                )
                log.warning("Risk check failed [pump_check]: %s", reason)
                return False, reason

        log.debug(
            "Risk checks passed: %s %s $%.2f (portfolio $%.2f)",
            side, symbol, amount_usdt, portfolio_total_usd,
        )
        return True, ""

    @staticmethod
    def get_risk_status(user_id: str, portfolio_total_usd: float) -> dict[str, Any]:
        """
        Return a snapshot of current risk metrics for Yaseen to review.

        Returns:
            {
                "open_positions":       int,
                "max_positions":        int,
                "daily_pnl_pct":        float | None,
                "consecutive_losses":   int,
                "risk_level":           "low" | "medium" | "high",
                "risk_flags":           list[str],   # human-readable active concerns
            }
        """
        flags: list[str] = []

        # Open positions
        open_count   = _count_active_positions(user_id)
        max_positions = _risk_max_open_positions()
        if open_count >= max_positions:
            flags.append(f"At max open positions ({open_count}/{max_positions})")

        # Daily P&L
        daily_pnl_pct = _get_today_networth_change_pct(user_id)
        max_daily_loss = _risk_max_daily_loss_pct()
        if daily_pnl_pct is not None and daily_pnl_pct < -(max_daily_loss * 100):
            flags.append(
                f"Daily drawdown limit hit ({daily_pnl_pct:.1f}% / limit -{max_daily_loss * 100:.0f}%)"
            )

        # Consecutive losses
        loss_pause    = _risk_consecutive_loss_pause()
        recent_trades = _get_last_n_completed_trades(user_id, loss_pause)
        consec_losses = 0
        for trade in recent_trades:
            if trade.get("final_pnl") is not None and float(trade["final_pnl"]) < 0:
                consec_losses += 1
            else:
                break  # streak is broken

        if consec_losses >= loss_pause:
            flags.append(f"{consec_losses} consecutive losing trades — cooldown may be active")

        # Risk level heuristic
        risk_score = 0
        if open_count >= max_positions:
            risk_score += 2
        elif open_count >= max_positions * 0.6:
            risk_score += 1
        if daily_pnl_pct is not None and daily_pnl_pct < -5:
            risk_score += 2
        elif daily_pnl_pct is not None and daily_pnl_pct < -2:
            risk_score += 1
        if consec_losses >= loss_pause:
            risk_score += 2
        elif consec_losses >= loss_pause - 1:
            risk_score += 1

        if risk_score >= 4:
            risk_level = "high"
        elif risk_score >= 2:
            risk_level = "medium"
        else:
            risk_level = "low"

        # Market regime
        regime = _get_market_regime()
        if regime["regime"] == "BEAR":
            flags.append(
                f"BEAR market regime (BTC Death Cross) — MA50 ${regime['ma50']:,.0f} < "
                f"MA200 ${regime['ma200']:,.0f}. RSI gate tightens to <30 for new entries."
            )

        return {
            "open_positions":     open_count,
            "max_positions":      max_positions,
            "daily_pnl_pct":      round(daily_pnl_pct, 2) if daily_pnl_pct is not None else None,
            "consecutive_losses": consec_losses,
            "risk_level":         risk_level,
            "risk_flags":         flags,
            "market_regime":      regime["regime"],
            "btc_ma50":           regime["ma50"],
            "btc_ma200":          regime["ma200"],
        }
