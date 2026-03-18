"""
Daily net worth tracker for Linda Financial Advisor.

Takes a daily snapshot of Yaseen's combined net worth across Binance
and Trading 212, stores it in the networth_daily table, and calculates
daily/weekly/monthly performance deltas.  Sends a Telegram alert on
all-time highs.

Scheduled via APScheduler at 07:30 UTC daily.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import requests

log = logging.getLogger(__name__)


# ── Lazy imports ─────────────────────────────────────────────

def _connect():
    from services.memory import _connect as mc
    return mc()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ═══════════════════════════════════════════════════════════════
#  FX helper
# ═══════════════════════════════════════════════════════════════

def _get_usd_to_bhd_rate() -> float:
    """Fetch live USD → BHD rate.  Fallback to 0.377 (pegged)."""
    try:
        resp = requests.get(
            "https://open.er-api.com/v6/latest/USD", timeout=5,
        )
        if resp.ok:
            rate = resp.json().get("rates", {}).get("BHD")
            if rate:
                log.debug("Live USD→BHD rate: %s", rate)
                return float(rate)
    except Exception as exc:
        log.warning("FX fetch failed: %s — using fallback", exc)
    return 0.377  # BHD is pegged to USD


# ═══════════════════════════════════════════════════════════════
#  Core snapshot function
# ═══════════════════════════════════════════════════════════════

def take_daily_networth_snapshot(user_id: str) -> dict[str, Any] | None:
    """
    Take a full net-worth snapshot for one user.

    1. Fetch Binance balances (crypto)
    2. Fetch Trading 212 positions (stocks/ETFs) — already normalised to USD
    3. Fetch BHD rate
    4. Compare to yesterday / 7d / 30d
    5. Check for ATH
    6. Upsert into networth_daily
    7. If ATH → send Telegram celebration message
    """
    from services import binance
    from config import DISABLE_T212

    today = _today()
    bhd_rate = _get_usd_to_bhd_rate()

    # ── Binance ──────────────────────────────────────────────
    binance_usd = 0.0
    crypto_holdings: list[dict] = []
    crypto_symbols: list[str] = []
    try:
        holdings = binance.get_account_balances()
        if holdings:
            binance_usd = sum(h["value_usd"] for h in holdings)
            crypto_holdings = holdings
            crypto_symbols = [h["symbol"] for h in holdings]
    except Exception as exc:
        log.error("Networth snapshot — Binance failed: %s", exc)

    # ── Trading 212 ──────────────────────────────────────────
    t212_usd = 0.0
    stock_positions: list[dict] = []
    stock_symbols: list[str] = []
    t212_cash = 0.0
    if not DISABLE_T212:
        try:
            from services import trading212
            positions = trading212.get_positions()
            summary = trading212.get_account_summary(positions=positions)
            t212_usd = summary.get("total_value", 0.0)
            stock_positions = positions
            stock_symbols = [p["symbol"] for p in positions]
            # Cash balance if available
            if summary.get("cash_available") is not None:
                t212_cash = summary["cash_available"]
        except Exception as exc:
            log.error("Networth snapshot — T212 failed: %s", exc)
    else:
        log.debug("Networth snapshot — T212 skipped (DISABLE_T212=True)")

    # Trading 212 values are already normalized to USD by the T212 service
    t212_usd_converted = t212_usd

    # ── Totals ───────────────────────────────────────────────
    crypto_usd = binance_usd
    stocks_usd = t212_usd_converted
    cash_usd = t212_cash
    total_usd = crypto_usd + stocks_usd + cash_usd
    total_bhd = total_usd * bhd_rate

    # ── Historical comparisons ───────────────────────────────
    conn = _connect()

    def _get_row(date_offset: str) -> dict | None:
        row = conn.execute(
            "SELECT total_usd FROM networth_daily "
            "WHERE user_id = ? AND date <= date(?, ?) "
            "ORDER BY date DESC LIMIT 1",
            (user_id, today, date_offset),
        ).fetchone()
        return dict(row) if row else None

    yesterday = _get_row("-1 day")
    last_week = _get_row("-7 days")
    last_month = _get_row("-30 days")

    def _calc_change(prev_row: dict | None) -> tuple[float, float]:
        if not prev_row or not prev_row["total_usd"]:
            return 0.0, 0.0
        diff = total_usd - prev_row["total_usd"]
        pct = (diff / prev_row["total_usd"]) * 100 if prev_row["total_usd"] else 0.0
        return round(diff, 2), round(pct, 2)

    change_day_usd, change_day_pct = _calc_change(yesterday)
    change_week_usd, change_week_pct = _calc_change(last_week)
    change_month_usd, change_month_pct = _calc_change(last_month)

    # ── All-time high check ──────────────────────────────────
    ath_row = conn.execute(
        "SELECT MAX(total_usd) as ath, date FROM networth_daily "
        "WHERE user_id = ? AND total_usd = (SELECT MAX(total_usd) FROM networth_daily WHERE user_id = ?)",
        (user_id, user_id),
    ).fetchone()

    prev_ath = ath_row["ath"] if ath_row and ath_row["ath"] else 0.0
    prev_ath_date = ath_row["date"] if ath_row and ath_row["date"] else today
    is_ath = 1 if total_usd > prev_ath else 0
    ath_value = total_usd if is_ath else prev_ath
    ath_date = today if is_ath else prev_ath_date

    # ── Full holdings snapshot ───────────────────────────────
    snapshot = {
        "crypto": crypto_holdings,
        "stocks": [
            {"symbol": p["symbol"], "name": p.get("name", ""), "value": p["value"],
             "quantity": p["quantity"], "pnl": p.get("unrealized_pnl", 0)}
            for p in stock_positions
        ],
    }

    # ── Auto-generated daily note ────────────────────────────
    notes_parts = []
    if is_ath:
        notes_parts.append(f"🎉 NEW ALL TIME HIGH!")
    if abs(change_day_pct) >= 3:
        direction = "up" if change_day_pct > 0 else "down"
        notes_parts.append(f"Big move: {direction} {abs(change_day_pct):.1f}% today")
    notes = " | ".join(notes_parts) if notes_parts else None

    # ── Upsert ───────────────────────────────────────────────
    conn.execute("""
        INSERT INTO networth_daily (
            user_id, date,
            binance_usd, t212_usd, t212_usd_converted,
            crypto_usd, stocks_usd, cash_usd,
            total_usd, total_bhd, usd_to_bhd_rate,
            change_from_yesterday_usd, change_from_yesterday_pct,
            change_from_last_week_usd, change_from_last_week_pct,
            change_from_last_month_usd, change_from_last_month_pct,
            is_all_time_high, all_time_high_usd, all_time_high_date,
            holdings_snapshot, crypto_symbols, stock_symbols, notes,
            created_at
        ) VALUES (
            ?, ?,
            ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?,
            ?, ?,
            ?, ?,
            ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?
        )
        ON CONFLICT(user_id, date) DO UPDATE SET
            binance_usd = excluded.binance_usd,
            t212_usd = excluded.t212_usd,
            t212_usd_converted = excluded.t212_usd_converted,
            crypto_usd = excluded.crypto_usd,
            stocks_usd = excluded.stocks_usd,
            cash_usd = excluded.cash_usd,
            total_usd = excluded.total_usd,
            total_bhd = excluded.total_bhd,
            usd_to_bhd_rate = excluded.usd_to_bhd_rate,
            change_from_yesterday_usd = excluded.change_from_yesterday_usd,
            change_from_yesterday_pct = excluded.change_from_yesterday_pct,
            change_from_last_week_usd = excluded.change_from_last_week_usd,
            change_from_last_week_pct = excluded.change_from_last_week_pct,
            change_from_last_month_usd = excluded.change_from_last_month_usd,
            change_from_last_month_pct = excluded.change_from_last_month_pct,
            is_all_time_high = excluded.is_all_time_high,
            all_time_high_usd = excluded.all_time_high_usd,
            all_time_high_date = excluded.all_time_high_date,
            holdings_snapshot = excluded.holdings_snapshot,
            crypto_symbols = excluded.crypto_symbols,
            stock_symbols = excluded.stock_symbols,
            notes = excluded.notes,
            created_at = excluded.created_at
    """, (
        user_id, today,
        round(binance_usd, 2), round(t212_usd, 2), round(t212_usd_converted, 2),
        round(crypto_usd, 2), round(stocks_usd, 2), round(cash_usd, 2),
        round(total_usd, 2), round(total_bhd, 2), bhd_rate,
        change_day_usd, change_day_pct,
        change_week_usd, change_week_pct,
        change_month_usd, change_month_pct,
        is_ath, round(ath_value, 2), ath_date,
        json.dumps(snapshot, default=str),
        ", ".join(crypto_symbols), ", ".join(stock_symbols),
        notes, _now(),
    ))
    conn.commit()
    conn.close()

    log.info("📊 Networth snapshot for %s: $%.2f (BHD %.2f) | ATH: %s",
             user_id, total_usd, total_bhd, "YES 🎉" if is_ath else "no")

    # ── ATH Telegram alert ───────────────────────────────────
    if is_ath and total_usd > 0:
        _send_ath_alert(user_id, total_usd, total_bhd)

    return {
        "date": today,
        "total_usd": round(total_usd, 2),
        "total_bhd": round(total_bhd, 2),
        "binance_usd": round(binance_usd, 2),
        "t212_usd": round(t212_usd_converted, 2),
        "change_day_pct": change_day_pct,
        "is_ath": bool(is_ath),
    }


def _send_ath_alert(user_id: str, total_usd: float, total_bhd: float) -> None:
    """Send ATH celebration message via Telegram (if configured)."""
    try:
        from config import MESSAGING_PROVIDER
        if MESSAGING_PROVIDER != "telegram":
            return
        from services.telegram_handler import send_message
        msg = (
            f"🎉 NEW ALL TIME HIGH!\n\n"
            f"Your net worth just hit *${total_usd:,.2f}* "
            f"(BHD {total_bhd:,.2f})!\n\n"
            f"Keep going Yaseen 💪\n\n— Linda 📊"
        )
        send_message(user_id, msg)
    except Exception as exc:
        log.warning("ATH alert send failed: %s", exc)


# ═══════════════════════════════════════════════════════════════
#  Report functions (called by agent tools)
# ═══════════════════════════════════════════════════════════════

def get_networth_report(user_id: str, period: str = "week") -> dict[str, Any]:
    """
    Get a structured net-worth report for a given period.
    period: "today", "week", "month", "all"
    """
    conn = _connect()
    today = _today()

    # Current / latest row
    current = conn.execute(
        "SELECT * FROM networth_daily WHERE user_id = ? ORDER BY date DESC LIMIT 1",
        (user_id,),
    ).fetchone()

    if not current:
        conn.close()
        return {"error": "No net worth data yet. I'll start tracking from tomorrow's snapshot."}

    current = dict(current)

    # Period comparison row
    period_map = {
        "today": "-0 days",
        "week": "-7 days",
        "month": "-30 days",
        "all": "-3650 days",  # ~10 years
    }
    offset = period_map.get(period, "-7 days")

    comparison = conn.execute(
        "SELECT * FROM networth_daily "
        "WHERE user_id = ? AND date <= date(?, ?) "
        "ORDER BY date DESC LIMIT 1",
        (user_id, today, offset),
    ).fetchone()

    # Best and worst days in the period
    period_rows = conn.execute(
        "SELECT date, total_usd, change_from_yesterday_usd, change_from_yesterday_pct "
        "FROM networth_daily "
        "WHERE user_id = ? AND date >= date(?, ?) "
        "ORDER BY date ASC",
        (user_id, today, offset),
    ).fetchall()

    # ATH
    ath_row = conn.execute(
        "SELECT total_usd, date FROM networth_daily "
        "WHERE user_id = ? ORDER BY total_usd DESC LIMIT 1",
        (user_id,),
    ).fetchone()

    conn.close()

    # Calculate period change
    period_change_usd = 0.0
    period_change_pct = 0.0
    if comparison:
        comp = dict(comparison)
        if comp["total_usd"] and comp["total_usd"] > 0:
            period_change_usd = current["total_usd"] - comp["total_usd"]
            period_change_pct = (period_change_usd / comp["total_usd"]) * 100

    # Best / worst day
    best_day = None
    worst_day = None
    if period_rows:
        rows_list = [dict(r) for r in period_rows]
        best_day = max(rows_list, key=lambda r: r.get("change_from_yesterday_pct") or 0)
        worst_day = min(rows_list, key=lambda r: r.get("change_from_yesterday_pct") or 0)

    # Breakdown percentages
    total = current["total_usd"] or 1  # avoid division by zero
    crypto_pct = (current.get("crypto_usd", 0) / total) * 100
    stocks_pct = (current.get("stocks_usd", 0) / total) * 100
    cash_pct = (current.get("cash_usd", 0) / total) * 100

    return {
        "date": current["date"],
        "period": period,
        "total_usd": round(current["total_usd"], 2),
        "total_bhd": round(current["total_bhd"], 2),
        "platform_breakdown": {
            "binance_usd": round(current.get("binance_usd", 0), 2),
            "t212_usd": round(current.get("t212_usd_converted", 0), 2),
        },
        "asset_class_breakdown": {
            "crypto_usd": round(current.get("crypto_usd", 0), 2),
            "crypto_pct": round(crypto_pct, 1),
            "stocks_usd": round(current.get("stocks_usd", 0), 2),
            "stocks_pct": round(stocks_pct, 1),
            "cash_usd": round(current.get("cash_usd", 0), 2),
            "cash_pct": round(cash_pct, 1),
        },
        "performance": {
            "today_usd": current.get("change_from_yesterday_usd", 0),
            "today_pct": current.get("change_from_yesterday_pct", 0),
            "week_usd": current.get("change_from_last_week_usd", 0),
            "week_pct": current.get("change_from_last_week_pct", 0),
            "month_usd": current.get("change_from_last_month_usd", 0),
            "month_pct": current.get("change_from_last_month_pct", 0),
            "period_usd": round(period_change_usd, 2),
            "period_pct": round(period_change_pct, 2),
        },
        "all_time_high": {
            "usd": round(ath_row["total_usd"], 2) if ath_row else 0,
            "date": ath_row["date"] if ath_row else None,
            "is_current_ath": bool(current.get("is_all_time_high", 0)),
        },
        "best_day": {
            "date": best_day["date"],
            "change_pct": best_day.get("change_from_yesterday_pct", 0),
        } if best_day else None,
        "worst_day": {
            "date": worst_day["date"],
            "change_pct": worst_day.get("change_from_yesterday_pct", 0),
        } if worst_day else None,
        "crypto_symbols": current.get("crypto_symbols", ""),
        "stock_symbols": current.get("stock_symbols", ""),
    }


def get_networth_history(user_id: str, days: int = 30) -> list[dict[str, Any]]:
    """Return last N daily snapshots for trend analysis."""
    conn = _connect()
    rows = conn.execute(
        "SELECT date, total_usd, total_bhd, binance_usd, t212_usd_converted, "
        "crypto_usd, stocks_usd, cash_usd, "
        "change_from_yesterday_usd, change_from_yesterday_pct, "
        "is_all_time_high, notes "
        "FROM networth_daily "
        "WHERE user_id = ? ORDER BY date DESC LIMIT ?",
        (user_id, days),
    ).fetchall()
    conn.close()

    return [
        {
            "date": r["date"],
            "total_usd": r["total_usd"],
            "total_bhd": r["total_bhd"],
            "binance_usd": r["binance_usd"],
            "t212_usd": r["t212_usd_converted"],
            "crypto_usd": r["crypto_usd"],
            "stocks_usd": r["stocks_usd"],
            "daily_change_pct": r["change_from_yesterday_pct"],
            "is_ath": bool(r["is_all_time_high"]),
            "notes": r["notes"],
        }
        for r in reversed(rows)  # oldest first
    ]


# ═══════════════════════════════════════════════════════════════
#  Scheduled job helper
# ═══════════════════════════════════════════════════════════════

def take_daily_networth_snapshot_all_users() -> None:
    """Scheduled daily: snapshot net worth for all active users."""
    from services.performance_tracker import get_all_active_user_ids

    log.info("📅 [Scheduled] Running daily net worth snapshots...")
    user_ids = get_all_active_user_ids()
    for uid in user_ids:
        try:
            take_daily_networth_snapshot(uid)
        except Exception as exc:
            log.error("Networth snapshot failed for %s: %s", uid, exc)
    log.info("📅 [Scheduled] Net worth snapshots complete for %d users", len(user_ids))
