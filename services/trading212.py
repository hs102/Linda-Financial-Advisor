"""
Trading 212 read-only API integration for Linda Financial Advisor.

Auth: HTTP Basic Authentication — Authorization: Basic base64(api_key:api_secret)
Only reads positions and account cash — no trading capabilities used.

Live base URL: https://live.trading212.com/api/v0
Rate limits:
  GET /equity/positions          → 1 req / 1s
  GET /equity/account/cash       → 1 req / 5s
"""

from __future__ import annotations

import base64
import logging
from typing import Any

import requests

from config import T212_API_KEY, T212_API_SECRET

log = logging.getLogger(__name__)

T212_BASE = "https://live.trading212.com/api/v0"


def _get_fx_rate(currency: str) -> float:
    """
    T212 API returns values in the position's native currency.
    Most positions are USD. If we encounter non-USD, fetch live rate and cache.
    """
    currency = currency.upper()
    if currency == "USD":
        return 1.0
    
    # For non-USD currencies, fetch live conversion rate
    try:
        resp = requests.get(
            f"https://open.er-api.com/v6/latest/USD",
            timeout=5,
        )
        if resp.status_code == 200:
            data = resp.json()
            rates = data.get("rates", {})
            if currency in rates:
                rate = 1.0 / rates[currency]  # Convert to USD
                log.info(f"Fetched live FX rate: 1 {currency} = {rate:.4f} USD")
                return rate
    except Exception as exc:
        log.warning(f"Failed to fetch live FX rate for {currency}: {exc}")
    
    return 1.0


# ═══════════════════════════════════════════════════════════════
#  Auth
# ═══════════════════════════════════════════════════════════════

def _headers() -> dict[str, str]:
    """Build HTTP Basic Auth header: Authorization: Basic base64(key:secret)."""
    key = (T212_API_KEY or "").strip()
    secret = (T212_API_SECRET or "").strip()
    if not key or not secret:
        raise RuntimeError(
            "T212 credentials missing — set 212key and 212secret in b.env"
        )
    encoded = base64.b64encode(f"{key}:{secret}".encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {encoded}",
        "Content-Type": "application/json",
    }


# ═══════════════════════════════════════════════════════════════
#  Helpers
# ═══════════════════════════════════════════════════════════════

def _clean_ticker(raw: str) -> str:
    """
    T212 tickers look like 'AAPL_US_EQ', 'NVDA_US_EQ', 'VOO_US_EQ'.
    Strip the exchange/type suffix to get the plain symbol: 'AAPL'.
    """
    return raw.split("_")[0] if "_" in raw else raw


# ═══════════════════════════════════════════════════════════════
#  Public API
# ═══════════════════════════════════════════════════════════════

def get_positions() -> list[dict[str, Any]]:
    """
    Fetch all open equity positions from Trading 212.

    T212 API v0 endpoint: GET /equity/positions
    Real response structure:
      {
        "instrument": {"ticker": "TSLA_US_EQ", "name": "Tesla", "currency": "USD"},
        "quantity": 0.047,
        "currentPrice": 400.19,
        "averagePricePaid": 218.93,
        "walletImpact": {"currentValue": 18.85, "totalCost": 10.31, "unrealizedProfitLoss": 8.54}
      }
    """
    resp = requests.get(
        f"{T212_BASE}/equity/positions",
        headers=_headers(),
        timeout=15,
    )
    if not resp.ok:
        log.error("T212 positions error %s: %s", resp.status_code, resp.text[:300])
        resp.raise_for_status()

    raw_positions: list[dict] = resp.json()
    log.debug("T212 raw positions response: %s", str(raw_positions)[:500])

    positions: list[dict[str, Any]] = []
    for p in raw_positions:
        instrument = p.get("instrument", {})
        raw_ticker = instrument.get("ticker", "UNKNOWN")
        symbol = _clean_ticker(raw_ticker)
        name = instrument.get("name", symbol)
        currency = instrument.get("currency", "USD").upper()

        qty = float(p.get("quantity", 0))
        avg_price = float(p.get("averagePricePaid", 0))
        cur_price = float(p.get("currentPrice", 0))

        wallet = p.get("walletImpact", {})
        value = float(wallet.get("currentValue", qty * cur_price))
        cost_basis = float(wallet.get("totalCost", qty * avg_price))
        pnl = float(wallet.get("unrealizedProfitLoss", value - cost_basis))

        # Convert to USD if currency is not USD
        fx_rate = _get_fx_rate(currency)
        value_usd = value * fx_rate
        cost_basis_usd = cost_basis * fx_rate
        pnl_usd = pnl * fx_rate

        positions.append({
            "symbol": symbol,
            "name": name,
            "ticker": raw_ticker,
            "currency": "USD",  # Always normalize to USD
            "quantity": round(qty, 6),
            "avg_price_paid": round(avg_price * fx_rate, 4),
            "current_price": round(cur_price * fx_rate, 4),
            "value": round(value_usd, 2),
            "cost_basis": round(cost_basis_usd, 2),
            "unrealized_pnl": round(pnl_usd, 2),
            "unrealized_pnl_pct": round((pnl_usd / cost_basis_usd * 100), 2) if cost_basis_usd else 0.0,
            "created_at": p.get("createdAt", ""),
        })

    positions.sort(key=lambda x: x["value"], reverse=True)
    log.info("T212: fetched %d positions, total value ~%.2f",
             len(positions), sum(p["value"] for p in positions))
    return positions


def get_account_summary(positions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """
    Compute account summary from positions (API key only has portfolio read access).
    Totals are derived from walletImpact data in each position.
    Pass `positions` to avoid a second API call (reuse already-fetched data).
    """
    if positions is None:
        positions = get_positions()

    total_value = sum(p["value"] for p in positions)
    total_cost = sum(p["cost_basis"] for p in positions)
    total_pnl = sum(p["unrealized_pnl"] for p in positions)

    return {
        "currency": "USD",  # Always USD (normalized)
        "total_value": round(total_value, 2),
        "invested_value": round(total_cost, 2),
        "unrealized_pnl": round(total_pnl, 2),
        "unrealized_pnl_pct": round((total_pnl / total_cost * 100), 2) if total_cost else 0.0,
        "num_positions": len(positions),
        "cash_available": None,   # requires account-level API permission
        "note": "Cash balance unavailable — API key has portfolio read access only.",
    }
