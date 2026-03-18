"""
Simulation portfolio manager for Linda Financial Advisor.

When SIMULATION_MODE=True in config, Linda operates on this fake portfolio
instead of the real Binance account. She never knows it's fake — the return
formats are identical to services/binance.py get_account_balances().

All holdings are stored in SQLite alongside the rest of the app's data.
Prices are always LIVE from CoinGecko via services/crypto_prices.get_price().
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from services.crypto_prices import get_price
from services.memory import _connect

log = logging.getLogger(__name__)

# Assets treated as $1.00 — kept consistent with binance.py behaviour
_STABLECOINS = {"USDT", "USDC", "BUSD", "TUSD", "DAI", "FDUSD", "UST"}


# ═══════════════════════════════════════════════════════════════
#  Schema initialisation
# ═══════════════════════════════════════════════════════════════

def _init_sim_tables() -> None:
    """Create simulation tables if they don't exist yet (idempotent)."""
    conn = _connect()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS sim_portfolio (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id         TEXT    NOT NULL,
                symbol          TEXT    NOT NULL,
                quantity        REAL    DEFAULT 0,
                avg_entry_price REAL    DEFAULT 0,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, symbol)
            );

            CREATE TABLE IF NOT EXISTS sim_cash (
                user_id         TEXT    PRIMARY KEY,
                usdt_balance    REAL    DEFAULT 0,
                initialized_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_sim_portfolio_user
                ON sim_portfolio(user_id);
        """)
        conn.commit()
        log.debug("sim_portfolio tables ensured")
    except Exception as exc:
        log.warning("_init_sim_tables failed (non-fatal): %s", exc)
    finally:
        conn.close()


# Ensure tables exist at import time
_init_sim_tables()


# ═══════════════════════════════════════════════════════════════
#  Internal helpers
# ═══════════════════════════════════════════════════════════════

def _now_ts() -> str:
    """Return UTC timestamp string for DB storage."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _get_live_price(symbol: str) -> float:
    """
    Fetch live USD price for a symbol.
    Primary: CoinGecko via crypto_prices.get_price()
    Fallback: Binance public ticker (no auth required) — avoids CoinGecko 429s.
    Stablecoins always return 1.0.
    Returns 0.0 if all price fetches fail.
    """
    if symbol.upper() in _STABLECOINS:
        return 1.0
    # Primary: CoinGecko
    try:
        data = get_price(symbol)
        if data and data.get("price"):
            return float(data["price"])
    except Exception as exc:
        log.warning("_get_live_price CoinGecko failed for %s: %s — trying Binance", symbol, exc)
    # Fallback: Binance public ticker (no auth, no rate limit concerns)
    try:
        import requests
        pair = f"{symbol.upper()}USDT"
        resp = requests.get(
            "https://api.binance.com/api/v3/ticker/price",
            params={"symbol": pair},
            timeout=5,
        )
        if resp.ok:
            return float(resp.json().get("price", 0))
    except Exception as exc:
        log.warning("_get_live_price Binance fallback failed for %s: %s", symbol, exc)
    return 0.0


# ═══════════════════════════════════════════════════════════════
#  Public API
# ═══════════════════════════════════════════════════════════════

def initialize_from_real_portfolio(
    user_id: str,
    real_holdings: list[dict],
    total_usdt: float,
) -> dict[str, Any]:
    """
    Seed the simulation portfolio from Yaseen's real Binance holdings.

    Called once when simulation mode is first activated.  If the user
    already has a sim portfolio (sim_cash row exists), this is a no-op
    and returns the current state instead.

    Args:
        user_id:       The user's identifier.
        real_holdings: List of dicts from binance.get_account_balances()
                       (each has keys: symbol, quantity, price_usd, value_usd).
        total_usdt:    Starting USDT/cash balance to inject into sim_cash.

    Returns:
        {
            "already_initialized": bool,
            "symbols_copied": int,
            "total_value_usd": float,
            "usdt_balance": float,
        }
    """
    _init_sim_tables()
    conn = _connect()
    try:
        # Check if already initialised
        existing = conn.execute(
            "SELECT usdt_balance FROM sim_cash WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        if existing:
            log.info("Sim portfolio already initialised for user %s — skipping seed", user_id)
            # Return current state
            holdings = conn.execute(
                "SELECT symbol, quantity, avg_entry_price FROM sim_portfolio WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            total_value = existing["usdt_balance"]
            for row in holdings:
                price = _get_live_price(row["symbol"])
                total_value += row["quantity"] * price
            return {
                "already_initialized": True,
                "symbols_copied": len(holdings),
                "total_value_usd": round(total_value, 2),
                "usdt_balance": round(existing["usdt_balance"], 2),
            }

        # Seed sim_cash with the provided USDT balance
        conn.execute(
            """
            INSERT INTO sim_cash (user_id, usdt_balance, initialized_at)
            VALUES (?, ?, ?)
            """,
            (user_id, total_usdt, _now_ts()),
        )

        # Copy non-stablecoin holdings into sim_portfolio
        symbols_copied = 0
        total_value = total_usdt

        for holding in real_holdings:
            symbol = holding.get("symbol", "").upper()
            if not symbol or symbol in _STABLECOINS:
                continue  # USDT already in sim_cash

            quantity = float(holding.get("quantity", 0))
            if quantity <= 0:
                continue

            # Use the price_usd from the holding snapshot as the entry price
            avg_entry = float(holding.get("price_usd", 0))
            if avg_entry <= 0:
                # Fallback to live price if snapshot is missing
                avg_entry = _get_live_price(symbol)

            conn.execute(
                """
                INSERT INTO sim_portfolio (user_id, symbol, quantity, avg_entry_price, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, symbol) DO UPDATE
                    SET quantity        = excluded.quantity,
                        avg_entry_price = excluded.avg_entry_price,
                        updated_at      = excluded.updated_at
                """,
                (user_id, symbol, quantity, avg_entry, _now_ts()),
            )
            symbols_copied += 1
            total_value += quantity * _get_live_price(symbol)

        conn.commit()

        log.info(
            "Sim portfolio seeded for user %s: %d symbols, $%.2f USDT cash, ~$%.2f total",
            user_id, symbols_copied, total_usdt, total_value,
        )

        return {
            "already_initialized": False,
            "symbols_copied": symbols_copied,
            "total_value_usd": round(total_value, 2),
            "usdt_balance": round(total_usdt, 2),
        }

    except Exception as exc:
        log.error("initialize_from_real_portfolio failed: %s", exc)
        conn.rollback()
        raise
    finally:
        conn.close()


def get_sim_balances(user_id: str) -> list[dict]:
    """
    Return simulation holdings in the exact same format as
    binance.get_account_balances() so Linda cannot tell the difference.

    Each item:
        symbol      — asset ticker (e.g. "BTC")
        quantity    — total qty held
        price_usd   — live spot price in USD
        value_usd   — total holding value in USD
        free        — same as quantity (sim has no open orders)
        locked      — always 0.0 in simulation

    Sorted by value_usd descending.
    """
    _init_sim_tables()
    conn = _connect()
    try:
        holdings_rows = conn.execute(
            "SELECT symbol, quantity, avg_entry_price FROM sim_portfolio WHERE user_id = ? AND quantity > 0",
            (user_id,),
        ).fetchall()

        cash_row = conn.execute(
            "SELECT usdt_balance FROM sim_cash WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        holdings: list[dict] = []

        # Add coin holdings with live prices
        for row in holdings_rows:
            symbol = row["symbol"]
            quantity = float(row["quantity"])
            price = _get_live_price(symbol)
            value_usd = quantity * price

            if value_usd < 1.0:
                # Filter dust the same way binance.py does
                continue

            holdings.append({
                "symbol":    symbol,
                "quantity":  round(quantity, 8),
                "price_usd": round(price, 6),
                "value_usd": round(value_usd, 2),
                "free":      round(quantity, 8),
                "locked":    0.0,
            })

        # Add USDT from sim_cash
        if cash_row:
            usdt_balance = float(cash_row["usdt_balance"])
            if usdt_balance >= 1.0:
                holdings.append({
                    "symbol":    "USDT",
                    "quantity":  round(usdt_balance, 2),
                    "price_usd": 1.0,
                    "value_usd": round(usdt_balance, 2),
                    "free":      round(usdt_balance, 2),
                    "locked":    0.0,
                })

        holdings.sort(key=lambda x: x["value_usd"], reverse=True)

        log.info(
            "Sim balances for %s: %d holdings, $%.2f total",
            user_id, len(holdings), sum(h["value_usd"] for h in holdings),
        )
        return holdings

    except Exception as exc:
        log.error("get_sim_balances failed: %s", exc)
        return []
    finally:
        conn.close()


def execute_sim_buy(
    user_id: str,
    symbol: str,
    quantity_usdt: float,
) -> dict[str, Any]:
    """
    Simulate buying `quantity_usdt` worth of `symbol`.

    Deducts USDT from sim_cash and adds coins to sim_portfolio using the
    weighted-average entry price formula.

    Returns a Binance-compatible order response dict:
        orderId, symbol, side, status, executedQty,
        cummulativeQuoteQty, price, fills

    Raises:
        ValueError — if sim_cash doesn't have enough USDT.
    """
    symbol = symbol.upper().strip()
    _init_sim_tables()

    live_price = _get_live_price(symbol)
    if live_price <= 0:
        raise ValueError(f"Could not fetch live price for {symbol} — cannot simulate buy.")

    coins_bought = quantity_usdt / live_price

    conn = _connect()
    try:
        # Check USDT balance
        cash_row = conn.execute(
            "SELECT usdt_balance FROM sim_cash WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        if not cash_row:
            raise ValueError(
                f"Simulation portfolio not initialised for user {user_id}. "
                "Call initialize_from_real_portfolio() first."
            )

        current_usdt = float(cash_row["usdt_balance"])
        if current_usdt < quantity_usdt:
            raise ValueError(
                f"Insufficient sim USDT: have ${current_usdt:,.2f}, need ${quantity_usdt:,.2f}."
            )

        # Deduct from sim_cash
        conn.execute(
            "UPDATE sim_cash SET usdt_balance = usdt_balance - ? WHERE user_id = ?",
            (quantity_usdt, user_id),
        )

        # Fetch existing position for weighted-average calc
        existing = conn.execute(
            "SELECT quantity, avg_entry_price FROM sim_portfolio WHERE user_id = ? AND symbol = ?",
            (user_id, symbol),
        ).fetchone()

        if existing:
            old_qty   = float(existing["quantity"])
            old_entry = float(existing["avg_entry_price"])
            new_qty   = old_qty + coins_bought
            # Weighted average: (old_cost + new_cost) / new_total_qty
            new_avg   = ((old_qty * old_entry) + (coins_bought * live_price)) / new_qty

            conn.execute(
                """
                UPDATE sim_portfolio
                SET quantity = ?, avg_entry_price = ?, updated_at = ?
                WHERE user_id = ? AND symbol = ?
                """,
                (new_qty, new_avg, _now_ts(), user_id, symbol),
            )
        else:
            conn.execute(
                """
                INSERT INTO sim_portfolio (user_id, symbol, quantity, avg_entry_price, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, symbol, coins_bought, live_price, _now_ts()),
            )

        conn.commit()

        order_id = f"SIM_{int(time.time() * 1000)}"
        log.info(
            "Sim BUY: %s %.8f coins @ $%.4f (spent $%.2f USDT) | orderId=%s",
            symbol, coins_bought, live_price, quantity_usdt, order_id,
        )

        return {
            "orderId":              order_id,
            "symbol":               f"{symbol}USDT",
            "side":                 "BUY",
            "status":               "FILLED",
            "executedQty":          str(round(coins_bought, 8)),
            "cummulativeQuoteQty":  str(round(quantity_usdt, 2)),
            "price":                str(round(live_price, 6)),
            "fills": [
                {
                    "price":           str(round(live_price, 6)),
                    "qty":             str(round(coins_bought, 8)),
                    "commission":      "0",
                    "commissionAsset": "USDT",
                    "tradeId":         order_id,
                }
            ],
        }

    except ValueError:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        log.error("execute_sim_buy failed for %s %s: %s", user_id, symbol, exc)
        raise
    finally:
        conn.close()


def execute_sim_sell(
    user_id: str,
    symbol: str,
    quantity: float | None = None,
    pct: float | None = None,
) -> dict[str, Any]:
    """
    Simulate selling a position.

    Exactly one of `quantity` or `pct` must be provided.

    Args:
        user_id:  The user's identifier.
        symbol:   The asset to sell (e.g. "BTC").
        quantity: Exact number of coins to sell.
        pct:      Fraction of holdings to sell (0.0 – 1.0, e.g. 0.5 = 50%).

    Returns a Binance-compatible order response dict.

    Raises:
        ValueError — if neither or both of quantity/pct are provided,
                     or if the position doesn't have enough coins.
    """
    symbol = symbol.upper().strip()

    if quantity is None and pct is None:
        raise ValueError("Provide either quantity or pct, not neither.")
    if quantity is not None and pct is not None:
        raise ValueError("Provide either quantity or pct, not both.")

    _init_sim_tables()

    live_price = _get_live_price(symbol)
    if live_price <= 0:
        raise ValueError(f"Could not fetch live price for {symbol} — cannot simulate sell.")

    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT quantity FROM sim_portfolio WHERE user_id = ? AND symbol = ?",
            (user_id, symbol),
        ).fetchone()

        if not existing or float(existing["quantity"]) <= 0:
            raise ValueError(f"No {symbol} position found in simulation portfolio.")

        held_qty = float(existing["quantity"])

        # Resolve the sell quantity
        if pct is not None:
            if not (0.0 < pct <= 1.0):
                raise ValueError(f"pct must be between 0.0 and 1.0, got {pct}.")
            sell_qty = held_qty * pct
        else:
            sell_qty = quantity  # type: ignore[assignment]

        if sell_qty > held_qty:
            raise ValueError(
                f"Cannot sell {sell_qty:.8f} {symbol} — only {held_qty:.8f} in sim portfolio."
            )

        usdt_received = sell_qty * live_price
        remaining_qty = held_qty - sell_qty

        # Update sim_portfolio
        if remaining_qty > 0:
            conn.execute(
                "UPDATE sim_portfolio SET quantity = ?, updated_at = ? WHERE user_id = ? AND symbol = ?",
                (remaining_qty, _now_ts(), user_id, symbol),
            )
        else:
            # Fully sold — keep the row at 0 (easier to reinstate later) or remove it
            conn.execute(
                "UPDATE sim_portfolio SET quantity = 0, updated_at = ? WHERE user_id = ? AND symbol = ?",
                (_now_ts(), user_id, symbol),
            )

        # Add USDT to sim_cash
        conn.execute(
            "UPDATE sim_cash SET usdt_balance = usdt_balance + ? WHERE user_id = ?",
            (usdt_received, user_id),
        )

        conn.commit()

        order_id = f"SIM_{int(time.time() * 1000)}"
        log.info(
            "Sim SELL: %s %.8f coins @ $%.4f (received $%.2f USDT) | orderId=%s",
            symbol, sell_qty, live_price, usdt_received, order_id,
        )

        return {
            "orderId":              order_id,
            "symbol":               f"{symbol}USDT",
            "side":                 "SELL",
            "status":               "FILLED",
            "executedQty":          str(round(sell_qty, 8)),
            "cummulativeQuoteQty":  str(round(usdt_received, 2)),
            "price":                str(round(live_price, 6)),
            "fills": [
                {
                    "price":           str(round(live_price, 6)),
                    "qty":             str(round(sell_qty, 8)),
                    "commission":      "0",
                    "commissionAsset": "USDT",
                    "tradeId":         order_id,
                }
            ],
        }

    except ValueError:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        log.error("execute_sim_sell failed for %s %s: %s", user_id, symbol, exc)
        raise
    finally:
        conn.close()


def get_sim_summary(user_id: str) -> dict[str, Any]:
    """
    Return a full portfolio summary with P&L vs the initialisation snapshot.

    Returns:
        {
            "total_value_usd":    float,
            "usdt_balance":       float,
            "coins_value_usd":    float,
            "asset_count":        int,
            "breakdown": [
                {
                    "symbol":          str,
                    "quantity":        float,
                    "avg_entry_price": float,
                    "current_price":   float,
                    "value_usd":       float,
                    "pnl_usd":         float,
                    "pnl_pct":         float,
                }
            ],
        }
    """
    _init_sim_tables()
    conn = _connect()
    try:
        holdings_rows = conn.execute(
            "SELECT symbol, quantity, avg_entry_price FROM sim_portfolio WHERE user_id = ? AND quantity > 0",
            (user_id,),
        ).fetchall()

        cash_row = conn.execute(
            "SELECT usdt_balance FROM sim_cash WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        usdt_balance = float(cash_row["usdt_balance"]) if cash_row else 0.0
        breakdown: list[dict] = []
        coins_value = 0.0

        for row in holdings_rows:
            symbol      = row["symbol"]
            quantity    = float(row["quantity"])
            avg_entry   = float(row["avg_entry_price"])
            live_price  = _get_live_price(symbol)
            value_usd   = quantity * live_price
            cost_basis  = quantity * avg_entry
            pnl_usd     = value_usd - cost_basis
            pnl_pct     = ((live_price - avg_entry) / avg_entry * 100) if avg_entry > 0 else 0.0

            coins_value += value_usd

            breakdown.append({
                "symbol":          symbol,
                "quantity":        round(quantity, 8),
                "avg_entry_price": round(avg_entry, 6),
                "current_price":   round(live_price, 6),
                "value_usd":       round(value_usd, 2),
                "pnl_usd":         round(pnl_usd, 2),
                "pnl_pct":         round(pnl_pct, 2),
            })

        breakdown.sort(key=lambda x: x["value_usd"], reverse=True)
        total_value = coins_value + usdt_balance

        log.info(
            "Sim summary for %s: $%.2f total (%d assets + $%.2f USDT)",
            user_id, total_value, len(breakdown), usdt_balance,
        )

        return {
            "total_value_usd": round(total_value, 2),
            "usdt_balance":    round(usdt_balance, 2),
            "coins_value_usd": round(coins_value, 2),
            "asset_count":     len(breakdown),
            "breakdown":       breakdown,
        }

    except Exception as exc:
        log.error("get_sim_summary failed for %s: %s", user_id, exc)
        return {
            "total_value_usd": 0.0,
            "usdt_balance":    0.0,
            "coins_value_usd": 0.0,
            "asset_count":     0,
            "breakdown":       [],
        }
    finally:
        conn.close()


def reset_sim_portfolio(user_id: str) -> None:
    """
    Wipe all simulation data for a user so the simulation can be re-run
    from scratch (e.g. after calling initialize_from_real_portfolio() again).

    Removes all rows from sim_portfolio and sim_cash for this user_id.
    """
    _init_sim_tables()
    conn = _connect()
    try:
        conn.execute("DELETE FROM sim_portfolio WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM sim_cash WHERE user_id = ?", (user_id,))
        conn.commit()
        log.info("Sim portfolio reset for user %s", user_id)
    except Exception as exc:
        conn.rollback()
        log.error("reset_sim_portfolio failed for %s: %s", user_id, exc)
        raise
    finally:
        conn.close()
