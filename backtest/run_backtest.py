"""
Linda Backtest Engine

Downloads 90+ days of historical OHLCV data from Binance and simulates
Linda's trading decisions day-by-day using her exact entry/exit rules.

Usage:
    python -m backtest.run_backtest
    python -m backtest.run_backtest --symbols BTC,ETH,SOL --days 90
    python -m backtest.run_backtest --symbols BTC --days 30 --starting-usdt 100
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone

# ── Path bootstrap so sibling `services/` imports work ──────────────────
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.indicators import (
    calculate_rsi,
    calculate_rr_ratio,
    calculate_support_resistance,
    calculate_trend,
    check_pump,
    is_above_30d_average,
)
from services.binance_trading import get_klines
from services.memory import _connect, save_recommendation

log = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

# ── Constants ────────────────────────────────────────────────────────────

BACKTEST_USER_ID = "backtest_user"
DEFAULT_SYMBOLS  = ["BTC", "ETH", "SOL", "XRP"]
DEFAULT_DAYS     = 90
DEFAULT_USDT     = 100.0   # starting USDT balance

# Entry rule thresholds (mirrors Linda's TRADE_ENTRY_MODULE)
RSI_BUY_THRESHOLD   = 35    # RSI < 35 = BUY signal
RSI_STRONG_BUY      = 30    # RSI < 30 overrides 7d trend filter
RSI_SELL_THRESHOLD  = 68    # RSI > 68 = sell signal
MAX_POSITION_PCT    = 0.25  # max 25% of USDT balance per trade
TARGET_PCT          = 0.10  # take-profit at +10%
STOP_LOSS_PCT       = 0.05  # stop-loss at -5%
MIN_RR_RATIO        = 2.0   # minimum R:R to enter
PARTIAL_SELL_PCT    = 0.50  # sell 50% on partial exits
GAIN_TAKE_PROFIT    = 0.20  # take 50% at +20% gain

# Extra warm-up candles to download so 30d indicators are ready on day 1
WARMUP_DAYS = 30


# ── DB helpers ───────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _reset_backtest_portfolio(starting_usdt: float) -> None:
    """Wipe and re-seed the backtest sim portfolio in SQLite."""
    from services.sim_portfolio import _init_sim_tables

    _init_sim_tables()
    conn = _connect()
    try:
        conn.execute("DELETE FROM sim_portfolio WHERE user_id = ?", (BACKTEST_USER_ID,))
        conn.execute("DELETE FROM sim_cash    WHERE user_id = ?", (BACKTEST_USER_ID,))
        conn.execute(
            "INSERT INTO sim_cash (user_id, usdt_balance, initialized_at) VALUES (?, ?, ?)",
            (BACKTEST_USER_ID, starting_usdt, _now()),
        )
        conn.commit()
        log.info("Backtest portfolio reset with $%.2f USDT", starting_usdt)
    finally:
        conn.close()


def _get_usdt_balance() -> float:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT usdt_balance FROM sim_cash WHERE user_id = ?",
            (BACKTEST_USER_ID,),
        ).fetchone()
        return float(row["usdt_balance"]) if row else 0.0
    finally:
        conn.close()


def _get_coin_quantity(symbol: str) -> float:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT quantity FROM sim_portfolio WHERE user_id = ? AND symbol = ?",
            (BACKTEST_USER_ID, symbol.upper()),
        ).fetchone()
        return float(row["quantity"]) if row and row["quantity"] else 0.0
    finally:
        conn.close()


def _sim_buy_historical(symbol: str, usdt_amount: float, price: float) -> float:
    """
    Execute a historical (backtested) BUY directly in the DB using a known price,
    bypassing the live price fetch inside execute_sim_buy().

    Returns quantity of coins bought.
    """
    if price <= 0 or usdt_amount <= 0:
        return 0.0

    coins = usdt_amount / price
    conn = _connect()
    try:
        # Deduct USDT
        conn.execute(
            "UPDATE sim_cash SET usdt_balance = usdt_balance - ? WHERE user_id = ?",
            (usdt_amount, BACKTEST_USER_ID),
        )

        # Upsert with weighted-average entry price
        existing = conn.execute(
            "SELECT quantity, avg_entry_price FROM sim_portfolio WHERE user_id = ? AND symbol = ?",
            (BACKTEST_USER_ID, symbol.upper()),
        ).fetchone()

        if existing and float(existing["quantity"]) > 0:
            old_qty   = float(existing["quantity"])
            old_entry = float(existing["avg_entry_price"])
            new_qty   = old_qty + coins
            new_avg   = ((old_qty * old_entry) + (coins * price)) / new_qty
            conn.execute(
                "UPDATE sim_portfolio SET quantity = ?, avg_entry_price = ?, updated_at = ? "
                "WHERE user_id = ? AND symbol = ?",
                (new_qty, new_avg, _now(), BACKTEST_USER_ID, symbol.upper()),
            )
        else:
            conn.execute(
                "INSERT INTO sim_portfolio (user_id, symbol, quantity, avg_entry_price, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, symbol) DO UPDATE "
                "SET quantity = excluded.quantity, avg_entry_price = excluded.avg_entry_price, "
                "    updated_at = excluded.updated_at",
                (BACKTEST_USER_ID, symbol.upper(), coins, price, _now()),
            )

        conn.commit()
        return coins
    except Exception as exc:
        conn.rollback()
        log.error("_sim_buy_historical failed for %s: %s", symbol, exc)
        return 0.0
    finally:
        conn.close()


def _sim_sell_historical(symbol: str, quantity: float, price: float) -> float:
    """
    Execute a historical (backtested) SELL directly in the DB using a known price.

    Returns USDT received.
    """
    if price <= 0 or quantity <= 0:
        return 0.0

    usdt_received = quantity * price
    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT quantity FROM sim_portfolio WHERE user_id = ? AND symbol = ?",
            (BACKTEST_USER_ID, symbol.upper()),
        ).fetchone()

        if not existing or float(existing["quantity"]) < quantity:
            log.warning("Sell skipped — not enough %s in sim (have %.8f, want %.8f)",
                        symbol, float(existing["quantity"]) if existing else 0, quantity)
            return 0.0

        new_qty = float(existing["quantity"]) - quantity
        conn.execute(
            "UPDATE sim_portfolio SET quantity = ?, updated_at = ? WHERE user_id = ? AND symbol = ?",
            (max(0.0, new_qty), _now(), BACKTEST_USER_ID, symbol.upper()),
        )
        conn.execute(
            "UPDATE sim_cash SET usdt_balance = usdt_balance + ? WHERE user_id = ?",
            (usdt_received, BACKTEST_USER_ID),
        )
        conn.commit()
        return usdt_received
    except Exception as exc:
        conn.rollback()
        log.error("_sim_sell_historical failed for %s: %s", symbol, exc)
        return 0.0
    finally:
        conn.close()


def _save_backtest_recommendation(
    symbol: str, action: str, reasoning: str, price: float, date_str: str
) -> None:
    """Save a recommendation with a backdated timestamp (the simulated trade date)."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO recommendations (user_id, symbol, action, reasoning, price_at_rec, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (BACKTEST_USER_ID, symbol.upper(), action.upper(), reasoning, price,
             f"{date_str} 00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()


# ── Core backtest logic ──────────────────────────────────────────────────

def _get_portfolio_value(open_positions: list[dict], current_prices: dict[str, float]) -> float:
    """
    Calculate total portfolio value: USDT cash + open position values at current prices.
    """
    usdt = _get_usdt_balance()
    coins_value = sum(
        pos["quantity"] * current_prices.get(pos["symbol"], pos["entry_price"])
        for pos in open_positions
    )
    return usdt + coins_value


def _simulate_symbol(
    symbol: str,
    klines: list[dict],
) -> dict:
    """
    Run the day-by-day simulation for a single symbol.

    Args:
        symbol: Asset ticker.
        klines: Full list of candles (includes warmup period), oldest first.

    Returns:
        Per-symbol results dict.
    """
    trades: list[dict] = []
    # open_positions is a list of active buys not yet exited
    open_positions: list[dict] = []

    prices = [k["close"] for k in klines]
    total_candles = len(klines)

    log.info("Simulating %s over %d candles (warmup=%d)",
             symbol, total_candles, WARMUP_DAYS)

    for day_idx in range(WARMUP_DAYS, total_candles):
        candle = klines[day_idx]
        date_str    = candle["date_str"]
        close_price = candle["close"]
        high_price  = candle["high"]
        low_price   = candle["low"]

        # Price series up to and including today (for indicator calculation)
        prices_so_far = prices[:day_idx + 1]

        rsi           = calculate_rsi(prices_so_far)
        trend         = calculate_trend(prices_so_far)
        sr            = calculate_support_resistance(prices_so_far)
        pumped        = check_pump(prices_so_far)
        chasing       = is_above_30d_average(prices_so_far)
        resistance    = sr["resistance"]

        # ── EXIT CHECK: evaluate all open positions for this symbol ────────
        still_open = []
        for pos in open_positions:
            entry   = pos["entry_price"]
            qty     = pos["quantity"]
            gain_pct = (close_price - entry) / entry if entry > 0 else 0

            exit_reason = None
            sell_qty    = 0.0
            sell_pct    = 0.0

            # Rule 1: Stop-loss hit (use low of day for realism)
            if low_price <= pos["stop_loss"]:
                exit_reason = "stop_loss"
                sell_qty    = qty   # full exit
                sell_pct    = 1.0

            # Rule 2: +20% gain — take 50% profit, trail the rest
            elif gain_pct >= GAIN_TAKE_PROFIT and not pos.get("partial_taken"):
                exit_reason = "take_50pct_at_20pct"
                sell_qty    = qty * PARTIAL_SELL_PCT
                sell_pct    = PARTIAL_SELL_PCT
                pos["partial_taken"] = True

            # Rule 3: RSI > 68 overbought
            elif rsi is not None and rsi > RSI_SELL_THRESHOLD:
                exit_reason = "rsi_overbought"
                sell_qty    = qty   # full exit

            # Rule 4: Price at or above 90d resistance → partial sell
            elif resistance > 0 and close_price >= resistance and not pos.get("resistance_sold"):
                exit_reason = "at_resistance"
                sell_qty    = qty * PARTIAL_SELL_PCT
                sell_pct    = PARTIAL_SELL_PCT
                pos["resistance_sold"] = True

            if exit_reason and sell_qty > 0:
                usdt_received = _sim_sell_historical(symbol, sell_qty, close_price)
                pnl_pct = ((close_price - entry) / entry) * 100

                trade_record = {
                    "symbol":       symbol,
                    "action":       "SELL",
                    "entry_price":  entry,
                    "exit_price":   close_price,
                    "quantity":     sell_qty,
                    "usdt_received": usdt_received,
                    "pnl_pct":      round(pnl_pct, 2),
                    "pnl_usdt":     round(usdt_received - (sell_qty * entry), 2),
                    "date":         date_str,
                    "reason":       exit_reason,
                    "win":          pnl_pct > 0,
                }
                trades.append(trade_record)

                _save_backtest_recommendation(
                    symbol, "SELL",
                    f"Backtest exit: {exit_reason} | RSI={rsi} | gain={gain_pct*100:.1f}%",
                    close_price, date_str,
                )

                # Update remaining position quantity
                pos["quantity"] -= sell_qty
                if pos["quantity"] > 1e-10:
                    still_open.append(pos)
                # else: fully closed, don't keep
            else:
                still_open.append(pos)

        open_positions = still_open

        # ── ENTRY CHECK: should we open a new position? ─────────────────────
        usdt_balance = _get_usdt_balance()

        # Already have an open position for this symbol — skip entry
        already_long = any(p["symbol"] == symbol for p in open_positions)
        if already_long:
            continue

        # Not enough USDT to trade meaningfully
        if usdt_balance < 1.0:
            continue

        if rsi is None:
            continue

        # Entry rule 1: RSI < RSI_BUY_THRESHOLD
        if rsi >= RSI_BUY_THRESHOLD:
            continue

        # Entry rule 2: not chasing (price not >15% above 30d avg)
        if chasing:
            continue

        # Entry rule 3: not a pump (>40% in 7 days)
        if pumped:
            continue

        # Entry rule 4: 7d trend must be positive (no override)
        # Prevents buying into sustained downtrends even at extreme RSI oversold levels.
        # The RSI_STRONG_BUY override was removed because it caused DCA into crashes.
        trend_7d = trend.get("change_7d_pct")
        if trend_7d is None or trend_7d <= 0:
            continue

        # Entry rule 5: position sizing — max 25% of available USDT
        spend_usdt = min(usdt_balance * MAX_POSITION_PCT, usdt_balance)
        if spend_usdt < 1.0:
            continue

        # Entry rule 6: R:R must be >= 1:2
        target_price    = close_price * (1 + TARGET_PCT)
        stop_loss_price = close_price * (1 - STOP_LOSS_PCT)
        rr = calculate_rr_ratio(close_price, target_price, stop_loss_price)
        if rr < MIN_RR_RATIO:
            continue

        # All rules passed — BUY
        qty_bought = _sim_buy_historical(symbol, spend_usdt, close_price)
        if qty_bought <= 0:
            continue

        position = {
            "symbol":         symbol,
            "entry_price":    close_price,
            "entry_date":     date_str,
            "quantity":       qty_bought,
            "stop_loss":      stop_loss_price,
            "target":         target_price,
            "partial_taken":  False,
            "resistance_sold": False,
        }
        open_positions.append(position)

        trade_record = {
            "symbol":      symbol,
            "action":      "BUY",
            "entry_price": close_price,
            "quantity":    qty_bought,
            "usdt_spent":  spend_usdt,
            "stop_loss":   stop_loss_price,
            "target":      target_price,
            "date":        date_str,
            "rsi":         rsi,
            "rr":          rr,
        }
        trades.append(trade_record)

        _save_backtest_recommendation(
            symbol, "BUY",
            f"Backtest entry: RSI={rsi:.1f} | 7d={trend_7d}% | R:R={rr}",
            close_price, date_str,
        )

        log.info("[%s] BUY %s @ $%.4f | RSI=%.1f | spend=$%.2f",
                 date_str, symbol, close_price, rsi, spend_usdt)

    # ── Close any remaining open positions at the last candle price ────────
    if open_positions and klines:
        last_candle = klines[-1]
        last_price  = last_candle["close"]
        last_date   = last_candle["date_str"]

        for pos in open_positions:
            qty       = pos["quantity"]
            if qty <= 1e-10:
                continue
            entry     = pos["entry_price"]
            usdt_received = _sim_sell_historical(pos["symbol"], qty, last_price)
            pnl_pct   = ((last_price - entry) / entry) * 100

            trades.append({
                "symbol":        pos["symbol"],
                "action":        "SELL",
                "entry_price":   entry,
                "exit_price":    last_price,
                "quantity":      qty,
                "usdt_received": usdt_received,
                "pnl_pct":       round(pnl_pct, 2),
                "pnl_usdt":      round(usdt_received - (qty * entry), 2),
                "date":          last_date,
                "reason":        "end_of_backtest",
                "win":           pnl_pct > 0,
            })

            log.info("[%s] End-of-backtest CLOSE %s @ $%.4f | P&L=%.2f%%",
                     last_date, pos["symbol"], last_price, pnl_pct)

    # ── Aggregate per-symbol stats ─────────────────────────────────────────
    sell_trades = [t for t in trades if t["action"] == "SELL"]
    buy_count   = len([t for t in trades if t["action"] == "BUY"])

    wins    = [t for t in sell_trades if t.get("win")]
    losses  = [t for t in sell_trades if not t.get("win")]
    pnl_pcts = [t["pnl_pct"] for t in sell_trades if "pnl_pct" in t]
    avg_pnl  = round(sum(pnl_pcts) / len(pnl_pcts), 2) if pnl_pcts else 0.0

    best  = max(sell_trades, key=lambda t: t.get("pnl_pct", -999), default=None)
    worst = min(sell_trades, key=lambda t: t.get("pnl_pct",  999), default=None)

    return {
        "symbol":       symbol,
        "total_trades": buy_count,
        "wins":         len(wins),
        "losses":       len(losses),
        "avg_pnl_pct":  avg_pnl,
        "best_trade":   best,
        "worst_trade":  worst,
        "all_trades":   trades,
    }


# ── Main backtest orchestrator ───────────────────────────────────────────

def run_backtest(
    symbols: list[str] = DEFAULT_SYMBOLS,
    days:    int        = DEFAULT_DAYS,
    starting_usdt: float = DEFAULT_USDT,
) -> dict:
    """
    Run the full backtest and return a comprehensive results dict.

    For each symbol:
      1. Download klines (days + WARMUP_DAYS extra for indicator warmup)
      2. Starting on day WARMUP_DAYS, simulate trading day by day:
         - Calculate indicators from all data up to that day
         - Check entry/exit conditions
         - Execute sim buy/sell via direct DB writes (historical price)
         - Save recommendation to DB
      3. After all days: check outcomes, generate learning note

    Returns:
        {
            "symbols_tested":   [...],
            "days":             90,
            "starting_usdt":    100.0,
            "final_value_usd":  117.50,
            "total_return_pct": 17.5,
            "total_trades":     12,
            "wins":             7,
            "losses":           4,
            "neutral":          1,
            "win_rate_pct":     58.3,
            "best_trade":       {"symbol": "BTC", "pnl_pct": 22.1, "date": "2024-10-15"},
            "worst_trade":      {"symbol": "ETH", "pnl_pct": -4.8, "date": "2024-11-03"},
            "per_symbol":       {...},
            "learning_notes":   "...",
        }
    """
    log.info("=== Linda Backtest starting: symbols=%s days=%d starting_usdt=%.2f ===",
             symbols, days, starting_usdt)

    # 1. Wipe previous backtest data and seed fresh portfolio
    _reset_backtest_portfolio(starting_usdt)

    # Also clear old backtest recommendations so outcomes are fresh
    conn = _connect()
    try:
        conn.execute("DELETE FROM recommendations       WHERE user_id = ?", (BACKTEST_USER_ID,))
        conn.execute("DELETE FROM recommendation_outcomes WHERE user_id = ?", (BACKTEST_USER_ID,))
        conn.commit()
    finally:
        conn.close()

    per_symbol: dict[str, dict] = {}
    all_sell_trades: list[dict] = []

    fetch_limit = days + WARMUP_DAYS + 5   # +5 buffer

    # 2. Run per-symbol simulation
    for symbol in symbols:
        log.info("--- Fetching klines for %s (limit=%d) ---", symbol, fetch_limit)
        try:
            klines = get_klines(symbol, interval="1d", limit=fetch_limit)
        except Exception as exc:
            log.error("Failed to fetch klines for %s: %s — skipping", symbol, exc)
            continue

        if len(klines) < WARMUP_DAYS + 5:
            log.warning("Not enough kline data for %s (%d candles) — skipping",
                        symbol, len(klines))
            continue

        result = _simulate_symbol(symbol, klines)
        per_symbol[symbol] = result

        # Collect all sell trades for overall stats
        for t in result["all_trades"]:
            if t["action"] == "SELL":
                all_sell_trades.append(t)

    # 3. Calculate final portfolio value
    # Any remaining open coins were already closed at end-of-backtest,
    # so the DB should now reflect only USDT.
    final_usdt  = _get_usdt_balance()
    final_value = final_usdt   # all positions liquidated in _simulate_symbol

    total_return_pct = (
        ((final_value - starting_usdt) / starting_usdt) * 100
        if starting_usdt > 0 else 0.0
    )

    # 4. Overall stats
    total_trades = sum(r["total_trades"] for r in per_symbol.values())
    total_wins   = sum(r["wins"] for r in per_symbol.values())
    total_losses = sum(r["losses"] for r in per_symbol.values())
    neutral      = total_trades - total_wins - total_losses
    win_rate     = (total_wins / (total_wins + total_losses) * 100) if (total_wins + total_losses) > 0 else 0.0

    best_trade = (
        max(all_sell_trades, key=lambda t: t.get("pnl_pct", -999))
        if all_sell_trades else None
    )
    worst_trade = (
        min(all_sell_trades, key=lambda t: t.get("pnl_pct",  999))
        if all_sell_trades else None
    )

    # 5. Check recommendation outcomes (for learning notes)
    try:
        from services.performance_tracker import check_recommendation_outcomes
        check_recommendation_outcomes(BACKTEST_USER_ID)
    except Exception as exc:
        log.warning("check_recommendation_outcomes failed (non-fatal): %s", exc)

    # 6. Generate learning note from outcomes
    learning_notes = ""
    try:
        from services.performance_tracker import generate_learning_note
        note = generate_learning_note(BACKTEST_USER_ID)
        if note:
            learning_notes = note
    except Exception as exc:
        log.warning("generate_learning_note failed (non-fatal): %s", exc)

    results = {
        "symbols_tested":   symbols,
        "days":             days,
        "starting_usdt":    round(starting_usdt, 2),
        "final_value_usd":  round(final_value, 2),
        "total_return_pct": round(total_return_pct, 2),
        "total_trades":     total_trades,
        "wins":             total_wins,
        "losses":           total_losses,
        "neutral":          max(0, neutral),
        "win_rate_pct":     round(win_rate, 1),
        "best_trade": {
            "symbol":  best_trade["symbol"],
            "pnl_pct": best_trade["pnl_pct"],
            "date":    best_trade["date"],
        } if best_trade else None,
        "worst_trade": {
            "symbol":  worst_trade["symbol"],
            "pnl_pct": worst_trade["pnl_pct"],
            "date":    worst_trade["date"],
        } if worst_trade else None,
        "per_symbol": {
            sym: {
                "trades":       r["total_trades"],
                "wins":         r["wins"],
                "losses":       r["losses"],
                "avg_pnl_pct":  r["avg_pnl_pct"],
            }
            for sym, r in per_symbol.items()
        },
        "learning_notes": learning_notes,
    }

    # 7. Save JSON results
    _save_results_json(results)

    return results


# ── Output helpers ───────────────────────────────────────────────────────

def _save_results_json(results: dict) -> None:
    """Write results to backtest/results/latest.json."""
    results_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
    os.makedirs(results_dir, exist_ok=True)
    path = os.path.join(results_dir, "latest.json")

    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=2, default=str)
        log.info("Results written to %s", path)
    except Exception as exc:
        log.error("Failed to write results JSON: %s", exc)


def _print_results(results: dict) -> None:
    """Print a formatted backtest results banner to stdout."""
    import sys
    out = sys.stdout

    width = 54  # inner width between the box walls
    sep = "=" * (width + 4)

    def row(text: str) -> str:
        return f"| {text:<{width}} |"

    sign = "+" if results["total_return_pct"] >= 0 else ""
    return_str = f"{sign}{results['total_return_pct']:.1f}%"

    bt = results.get("best_trade")
    wt = results.get("worst_trade")

    best_str  = (
        f"{bt['symbol']} +{bt['pnl_pct']:.1f}% on {bt['date']}" if bt else "N/A"
    )
    worst_str = (
        f"{wt['symbol']} {wt['pnl_pct']:.1f}% on {wt['date']}" if wt else "N/A"
    )

    def p(s=""):
        print(s, file=out)

    p(f"\n{sep}")
    p(row(f"LINDA BACKTEST RESULTS -- {results['days']} DAYS".center(width)))
    p(sep)
    p(row(f"Starting balance:   ${results['starting_usdt']:.2f}"))
    p(row(f"Final balance:      ${results['final_value_usd']:.2f}  ({return_str})"))
    p(row(
        f"Total trades:       {results['total_trades']}  "
        f"({results['wins']}W / {results['losses']}L / {results['neutral']}N)"
    ))
    p(row(f"Win rate:           {results['win_rate_pct']:.1f}%"))
    p(row(f"Best trade:         {best_str}"))
    p(row(f"Worst trade:        {worst_str}"))

    if results.get("per_symbol"):
        p(sep)
        p(row("PER SYMBOL:"))
        for sym, stats in results["per_symbol"].items():
            sign_s = "+" if stats["avg_pnl_pct"] >= 0 else ""
            line = (
                f"  {sym}: {stats['trades']} trades, "
                f"{sign_s}{stats['avg_pnl_pct']:.1f}% avg"
            )
            p(row(line))

    p(f"{sep}\n")

    if results.get("learning_notes"):
        p("Learning Notes:")
        p(results["learning_notes"])
        p()


# ── CLI entry point ───────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Linda Backtest Engine — simulate trading rules on historical data",
    )
    parser.add_argument(
        "--symbols",
        type=str,
        default=",".join(DEFAULT_SYMBOLS),
        help=f"Comma-separated list of symbols (default: {','.join(DEFAULT_SYMBOLS)})",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help=f"Number of backtest days (default: {DEFAULT_DAYS})",
    )
    parser.add_argument(
        "--starting-usdt",
        type=float,
        default=DEFAULT_USDT,
        dest="starting_usdt",
        help=f"Starting USDT balance (default: {DEFAULT_USDT})",
    )

    args = parser.parse_args()
    symbol_list = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    results = run_backtest(
        symbols=symbol_list,
        days=args.days,
        starting_usdt=args.starting_usdt,
    )
    _print_results(results)
