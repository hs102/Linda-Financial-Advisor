"""
Dashboard API — pure SQLite query functions for the Linda dashboard.
No Flask here — these are data-only functions called by the dashboard routes in app.py.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from services.memory import _connect

log = logging.getLogger(__name__)


# ── Helpers ───────────────────────────────────────────────────


def _days_between(a: str, b: str) -> int:
    """Days between two ISO datetime strings."""
    try:
        fmt = "%Y-%m-%d %H:%M:%S"
        dt_a = datetime.strptime(a, fmt).replace(tzinfo=timezone.utc)
        dt_b = datetime.strptime(b, fmt).replace(tzinfo=timezone.utc)
        return abs((dt_b - dt_a).days)
    except Exception:
        return 0


def _fmt_ts(ts: str | None) -> str:
    """Trim ISO timestamp to YYYY-MM-DD."""
    if not ts:
        return ""
    return ts[:10]


# ── API functions ─────────────────────────────────────────────


def get_overview(user_id: str) -> dict:
    """
    4 overview cards:
      portfolio_total, today_pnl, today_pnl_pct, win_rate, active_count
    """
    conn = _connect()
    result = {
        "portfolio_total": None,
        "today_pnl": None,
        "today_pnl_pct": None,
        "week_pnl_pct": None,
        "win_rate": None,
        "win_count": 0,
        "total_completed": 0,
        "active_count": 0,
        "is_all_time_high": False,
        "all_time_high_usd": None,
    }

    # Live portfolio total from Binance
    try:
        from services import binance as _binance
        balances = _binance.get_account_balances()
        live_total = sum(float(b.get("value_usd", 0)) for b in balances)
        result["portfolio_total"] = round(live_total, 2)
    except Exception as exc:
        log.debug("get_overview live binance failed: %s", exc)

    # P&L deltas + ATH from latest networth_daily snapshot
    try:
        row = conn.execute("""
            SELECT total_usd, change_from_yesterday_usd, change_from_yesterday_pct,
                   change_from_last_week_pct, is_all_time_high, all_time_high_usd
            FROM networth_daily WHERE user_id = ?
            ORDER BY date DESC LIMIT 1
        """, (user_id,)).fetchone()
        if row:
            result["today_pnl"]         = round(float(row["change_from_yesterday_usd"] or 0), 2)
            result["today_pnl_pct"]     = round(float(row["change_from_yesterday_pct"] or 0), 2)
            result["week_pnl_pct"]      = round(float(row["change_from_last_week_pct"] or 0), 2)
            result["is_all_time_high"]  = bool(row["is_all_time_high"])
            result["all_time_high_usd"] = round(float(row["all_time_high_usd"] or 0), 2) if row["all_time_high_usd"] else None
            # Fallback if live fetch failed
            if result["portfolio_total"] is None:
                result["portfolio_total"] = round(float(row["total_usd"] or 0), 2)
    except Exception as exc:
        log.debug("get_overview networth failed: %s", exc)

    # Active trade count
    try:
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM tracked_trades WHERE user_id = ? AND status = 'active'",
            (user_id,)
        ).fetchone()
        result["active_count"] = row["cnt"] if row else 0
    except Exception as exc:
        log.debug("get_overview active_count failed: %s", exc)

    # Win rate from completed BUY trades
    try:
        rows = conn.execute("""
            SELECT final_pnl_pct FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND action = 'BUY'
              AND final_pnl_pct IS NOT NULL
        """, (user_id,)).fetchall()
        if rows:
            total = len(rows)
            wins  = sum(1 for r in rows if float(r["final_pnl_pct"]) > 0)
            result["win_count"]       = wins
            result["total_completed"] = total
            result["win_rate"]        = round(wins / total * 100, 1)
    except Exception as exc:
        log.debug("get_overview win_rate failed: %s", exc)

    conn.close()
    return result


def get_networth_chart(user_id: str, days: int = 30) -> list[dict]:
    """Net worth over time from networth_daily. Returns [{date, total_usd, change_pct}]."""
    conn = _connect()
    try:
        if days == 0:
            rows = conn.execute("""
                SELECT date, total_usd, change_from_yesterday_pct
                FROM networth_daily WHERE user_id = ?
                ORDER BY date ASC
            """, (user_id,)).fetchall()
        else:
            rows = conn.execute("""
                SELECT date, total_usd, change_from_yesterday_pct
                FROM networth_daily WHERE user_id = ?
                  AND date >= date('now', ? || ' days')
                ORDER BY date ASC
            """, (user_id, f"-{days}")).fetchall()
        return [
            {
                "date":       r["date"],
                "total_usd":  round(float(r["total_usd"] or 0), 2),
                "change_pct": round(float(r["change_from_yesterday_pct"] or 0), 2),
            }
            for r in rows
        ]
    except Exception as exc:
        log.debug("get_networth_chart failed: %s", exc)
        return []
    finally:
        conn.close()


def get_active_trades(user_id: str) -> list[dict]:
    """All active tracked trades with live price data."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT symbol, entry_price, last_price, current_pnl, current_pnl_pct,
                   peak_price, lowest_price, notes, created_at, target_weeks, withdraw_date
            FROM tracked_trades
            WHERE user_id = ? AND status = 'active'
            ORDER BY created_at DESC
        """, (user_id,)).fetchall()

        result = []
        now = datetime.now(timezone.utc)
        for r in rows:
            created = r["created_at"] or ""
            try:
                dt = datetime.strptime(created, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                days_held = (now - dt).days
            except Exception:
                days_held = 0

            pnl_pct = float(r["current_pnl_pct"] or 0)
            result.append({
                "symbol":        r["symbol"],
                "entry_price":   round(float(r["entry_price"] or 0), 4),
                "last_price":    round(float(r["last_price"] or 0), 4) if r["last_price"] else None,
                "current_pnl":   round(float(r["current_pnl"] or 0), 2),
                "current_pnl_pct": round(pnl_pct, 2),
                "peak_price":    round(float(r["peak_price"] or 0), 4) if r["peak_price"] else None,
                "lowest_price":  round(float(r["lowest_price"] or 0), 4) if r["lowest_price"] else None,
                "days_held":     days_held,
                "withdraw_date": r["withdraw_date"] or "",
                "notes":         (r["notes"] or "")[:80],
                "profitable":    pnl_pct > 0,
            })
        return result
    except Exception as exc:
        log.debug("get_active_trades failed: %s", exc)
        return []
    finally:
        conn.close()


def get_completed_trades(user_id: str, limit: int = 100) -> list[dict]:
    """Completed trades with P&L and failure classification."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT symbol, entry_price, exit_price, final_pnl, final_pnl_pct,
                   failure_category, exit_reason, created_at, completed_at, notes
            FROM tracked_trades
            WHERE user_id = ? AND status = 'completed'
            ORDER BY completed_at DESC
            LIMIT ?
        """, (user_id, limit)).fetchall()

        result = []
        for r in rows:
            held = _days_between(r["created_at"] or "", r["completed_at"] or "")
            pnl_pct = float(r["final_pnl_pct"] or 0)
            cat = r["failure_category"] or ("WIN" if pnl_pct > 0 else "STOP_HIT")
            result.append({
                "symbol":           r["symbol"],
                "entry_price":      round(float(r["entry_price"] or 0), 4),
                "exit_price":       round(float(r["exit_price"] or 0), 4) if r["exit_price"] else None,
                "final_pnl":        round(float(r["final_pnl"] or 0), 2),
                "final_pnl_pct":    round(pnl_pct, 2),
                "failure_category": cat,
                "exit_reason":      (r["exit_reason"] or "")[:100],
                "entry_date":       _fmt_ts(r["created_at"]),
                "exit_date":        _fmt_ts(r["completed_at"]),
                "days_held":        held,
                "won":              pnl_pct > 0,
            })
        return result
    except Exception as exc:
        log.debug("get_completed_trades failed: %s", exc)
        return []
    finally:
        conn.close()


def get_stats(user_id: str) -> dict:
    """Aggregate statistics: win rate, avg P&L, Kelly, best/worst asset."""
    conn = _connect()
    result = {
        "total_trades":    0,
        "win_count":       0,
        "loss_count":      0,
        "win_rate":        None,
        "avg_win_pct":     None,
        "avg_loss_pct":    None,
        "total_realized_pnl": None,
        "kelly_fraction":  None,
        "best_symbol":     None,
        "worst_symbol":    None,
        "best_symbol_avg": None,
        "worst_symbol_avg": None,
        "rec_accuracy":    None,
        "rec_total":       0,
    }

    try:
        rows = conn.execute("""
            SELECT symbol, final_pnl, final_pnl_pct FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND action = 'BUY'
              AND final_pnl_pct IS NOT NULL
        """, (user_id,)).fetchall()

        if rows:
            pnl_vals = [float(r["final_pnl_pct"]) for r in rows]
            wins     = [p for p in pnl_vals if p > 0]
            losses   = [abs(p) for p in pnl_vals if p <= 0]
            total_pnl = sum(float(r["final_pnl"] or 0) for r in rows)

            result["total_trades"]       = len(pnl_vals)
            result["win_count"]          = len(wins)
            result["loss_count"]         = len(losses)
            result["win_rate"]           = round(len(wins) / len(pnl_vals) * 100, 1)
            result["avg_win_pct"]        = round(sum(wins) / len(wins), 2) if wins else None
            result["avg_loss_pct"]       = round(sum(losses) / len(losses), 2) if losses else None
            result["total_realized_pnl"] = round(total_pnl, 2)

            # Kelly fraction
            if wins and losses:
                p = len(wins) / len(pnl_vals)
                q = 1 - p
                b = (sum(wins) / len(wins)) / (sum(losses) / len(losses))
                kelly = max(0, (p * b - q) / b)
                result["kelly_fraction"] = round(kelly * 100, 1)  # as %

            # Best / worst symbol
            sym_pnl: dict[str, list[float]] = {}
            for r in rows:
                sym = r["symbol"]
                sym_pnl.setdefault(sym, []).append(float(r["final_pnl_pct"]))
            sym_avg = {s: sum(v) / len(v) for s, v in sym_pnl.items() if len(v) >= 1}
            if sym_avg:
                best  = max(sym_avg, key=sym_avg.get)
                worst = min(sym_avg, key=sym_avg.get)
                result["best_symbol"]      = best
                result["best_symbol_avg"]  = round(sym_avg[best], 1)
                result["worst_symbol"]     = worst
                result["worst_symbol_avg"] = round(sym_avg[worst], 1)
    except Exception as exc:
        log.debug("get_stats trades failed: %s", exc)

    # Recommendation accuracy
    try:
        rec_rows = conn.execute("""
            SELECT outcome_7d FROM recommendation_outcomes
            WHERE user_id = ? AND outcome_7d IS NOT NULL
        """, (user_id,)).fetchall()
        if rec_rows:
            total   = len(rec_rows)
            correct = sum(1 for r in rec_rows if r["outcome_7d"] == "correct")
            result["rec_accuracy"] = round(correct / total * 100, 1)
            result["rec_total"]    = total
    except Exception as exc:
        log.debug("get_stats rec_accuracy failed: %s", exc)

    conn.close()
    return result


def get_failure_breakdown(user_id: str) -> list[dict]:
    """Failure category distribution for the doughnut chart."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT failure_category, COUNT(*) as cnt FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND failure_category IS NOT NULL
            GROUP BY failure_category ORDER BY cnt DESC
        """, (user_id,)).fetchall()
        if not rows:
            return []
        total = sum(r["cnt"] for r in rows)
        return [
            {
                "category": r["failure_category"],
                "count":    r["cnt"],
                "pct":      round(r["cnt"] / total * 100, 1),
            }
            for r in rows
        ]
    except Exception as exc:
        log.debug("get_failure_breakdown failed: %s", exc)
        return []
    finally:
        conn.close()


def get_order_log(user_id: str, limit: int = 50) -> list[dict]:
    """Recent orders from order_log table."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT symbol, side, order_type, executed_price, executed_qty,
                   total_usdt, status, linda_reasoning, is_simulation, created_at
            FROM order_log WHERE user_id = ?
            ORDER BY created_at DESC LIMIT ?
        """, (user_id, limit)).fetchall()
        return [
            {
                "symbol":          r["symbol"],
                "side":            r["side"],
                "order_type":      r["order_type"] or "",
                "executed_price":  round(float(r["executed_price"] or 0), 4) if r["executed_price"] else None,
                "executed_qty":    round(float(r["executed_qty"] or 0), 6) if r["executed_qty"] else None,
                "total_usdt":      round(float(r["total_usdt"] or 0), 2) if r["total_usdt"] else None,
                "status":          r["status"] or "",
                "reasoning":       (r["linda_reasoning"] or "")[:120],
                "is_simulation":   bool(r["is_simulation"]),
                "date":            _fmt_ts(r["created_at"]),
                "datetime":        (r["created_at"] or "")[:16],
            }
            for r in rows
        ]
    except Exception as exc:
        log.debug("get_order_log failed: %s", exc)
        return []
    finally:
        conn.close()


def get_debate_for_symbol(user_id: str, symbol: str) -> dict | None:
    """Latest debate log entry for a symbol."""
    try:
        from services.memory import get_debate_log
        rows = get_debate_log(user_id, symbol=symbol, limit=1)
        return rows[0] if rows else None
    except Exception as exc:
        log.debug("get_debate_for_symbol failed: %s", exc)
        return None


def get_recent_debates(user_id: str, limit: int = 20) -> list[dict]:
    """Recent debates across all symbols."""
    try:
        from services.memory import get_debate_log
        rows = get_debate_log(user_id, limit=limit)
        return [
            {
                "symbol":       r["symbol"],
                "bull_case":    r["bull_case"] or "",
                "bear_case":    r["bear_case"] or "",
                "triggered_by": r["triggered_by"] or "",
                "date":         _fmt_ts(r["created_at"]),
                "datetime":     (r["created_at"] or "")[:16],
            }
            for r in rows
        ]
    except Exception as exc:
        log.debug("get_recent_debates failed: %s", exc)
        return []


def get_assets(user_id: str) -> list[dict]:
    """Live Binance balances with portfolio allocation %."""
    try:
        from services import binance as _binance
        balances = _binance.get_account_balances()
        total = sum(float(b.get("value_usd", 0)) for b in balances)
        result = []
        for b in balances:
            val = float(b.get("value_usd", 0))
            result.append({
                "symbol":           b.get("symbol", ""),
                "quantity":         round(float(b.get("quantity", 0)), 6),
                "price_usd":        round(float(b.get("price_usd", 0)), 4),
                "value_usd":        round(val, 2),
                "pct_of_portfolio": round(val / total * 100, 1) if total > 0 else 0,
                "free":             round(float(b.get("free", 0)), 6),
                "locked":           round(float(b.get("locked", 0)), 6),
            })
        result.sort(key=lambda x: x["value_usd"], reverse=True)
        return result
    except Exception as exc:
        log.debug("get_assets failed: %s", exc)
        return []


def get_learning_notes(user_id: str) -> list[dict]:
    """Latest Linda learning notes."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT note, category, created_at FROM linda_learning_notes
            WHERE user_id = ? ORDER BY created_at DESC LIMIT 10
        """, (user_id,)).fetchall()
        return [
            {
                "note":       r["note"],
                "category":   r["category"] or "general",
                "date":       _fmt_ts(r["created_at"]),
            }
            for r in rows
        ]
    except Exception as exc:
        log.debug("get_learning_notes failed: %s", exc)
        return []
    finally:
        conn.close()


def get_equity_curve(user_id: str, days: int = 90) -> list[dict]:
    """
    Equity curve from networth_daily.

    Returns [{date, total_usd, drawdown_pct}] ordered oldest→newest.
    drawdown_pct = how far below the all-time peak we are today (0 = at peak, -ve = drawdown).
    """
    conn = _connect()
    try:
        if days == 0:
            rows = conn.execute(
                "SELECT date, total_usd FROM networth_daily WHERE user_id = ? ORDER BY date ASC",
                (user_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT date, total_usd FROM networth_daily WHERE user_id = ? "
                "  AND date >= date('now', ? || ' days') ORDER BY date ASC",
                (user_id, f"-{days}"),
            ).fetchall()

        if not rows:
            return []

        result = []
        peak = 0.0
        for r in rows:
            value = float(r["total_usd"] or 0)
            if value > peak:
                peak = value
            drawdown_pct = round((value - peak) / peak * 100, 2) if peak > 0 else 0.0
            result.append({
                "date":          r["date"],
                "total_usd":     round(value, 2),
                "drawdown_pct":  drawdown_pct,
                "at_peak":       drawdown_pct >= -0.1,
            })
        return result
    except Exception as exc:
        log.debug("get_equity_curve failed: %s", exc)
        return []
    finally:
        conn.close()


def get_pnl_attribution(user_id: str) -> list[dict]:
    """
    P&L breakdown by symbol from completed tracked trades.

    Returns [{symbol, total_pnl, trade_count, win_count, win_rate}]
    ordered by total_pnl descending (best performers first).
    """
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT symbol,
                   SUM(final_pnl)        AS total_pnl,
                   COUNT(*)              AS trade_count,
                   SUM(CASE WHEN final_pnl > 0 THEN 1 ELSE 0 END) AS win_count
            FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND final_pnl IS NOT NULL
            GROUP BY symbol
            ORDER BY total_pnl DESC
        """, (user_id,)).fetchall()

        return [
            {
                "symbol":      r["symbol"],
                "total_pnl":   round(float(r["total_pnl"] or 0), 2),
                "trade_count": int(r["trade_count"]),
                "win_count":   int(r["win_count"]),
                "win_rate":    round(int(r["win_count"]) / max(int(r["trade_count"]), 1) * 100, 1),
                "profitable":  float(r["total_pnl"] or 0) > 0,
            }
            for r in rows
        ]
    except Exception as exc:
        log.debug("get_pnl_attribution failed: %s", exc)
        return []
    finally:
        conn.close()
