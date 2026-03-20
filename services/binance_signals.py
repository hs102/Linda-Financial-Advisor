"""
Binance AI Agent Skills — adapted for direct REST API use.

Two features pulled from github.com/binance/binance-skills-hub:
  1. check_token_rug_risk(symbol)  — holder concentration check (rug prevention)
  2. get_trending_tokens_binance() — Binance's own trending token leaderboard

All endpoints are public/free (no API key required).
These APIs focus on BSC/Solana DeFi tokens. For Linda's core watchlist
(BTC/ETH/SOL/XRP on Binance Spot) this is a no-op — the rug check only
fires for small-cap alts that have a BSC contract address.
"""

from __future__ import annotations

import logging
from typing import Optional

import requests

log = logging.getLogger(__name__)

# Major coins that don't need rug-risk checks (they're established spot assets)
_MAJOR_COINS = {"BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "DOT", "AVAX", "MATIC", "LINK"}

_HEADERS = {
    "Accept-Encoding": "identity",
    "User-Agent": "binance-web3/1.1 (Skill)",
    "Content-Type": "application/json",
}

_SEARCH_URL = (
    "https://web3.binance.com/bapi/defi/v5/public/wallet-direct/"
    "buw/wallet/market/token/search/ai"
)
_DYNAMIC_URL = (
    "https://web3.binance.com/bapi/defi/v4/public/wallet-direct/"
    "buw/wallet/market/token/dynamic/info/ai"
)
_UNIFIED_RANK_URL = (
    "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/"
    "buw/wallet/market/token/pulse/unified/rank/list/ai"
)

# Threshold: if top 10 holders own more than this % → HIGH RUG RISK
_RUG_THRESHOLD_PCT = 60.0


def _safe_float(val, default: float = 0.0) -> float:
    """Convert string or numeric value to float, return default on failure."""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def check_token_rug_risk(symbol: str) -> dict:
    """
    Check holder concentration for a token to detect rug-pull risk.

    Returns a dict with keys:
      - risk_level: "SAFE" | "ELEVATED" | "HIGH" | "MAJOR_COIN" | "NOT_FOUND" | "ERROR"
      - top10_pct: float (percentage held by top 10 wallets, 0.0 if unknown)
      - holder_count: int
      - contract_address: str
      - chain_id: str
      - recommendation: str (human-readable summary)

    Skips check for major coins (BTC, ETH, etc.) — returns MAJOR_COIN immediately.
    Only works for tokens that exist on BSC (chainId=56). For Binance spot-only
    assets like BTC/ETH, returns MAJOR_COIN which means "no rug risk concern".
    """
    sym = symbol.upper().replace("USDT", "").replace("BUSD", "").strip()

    # Skip check for established major coins
    if sym in _MAJOR_COINS:
        return {
            "risk_level": "MAJOR_COIN",
            "top10_pct": 0.0,
            "holder_count": 0,
            "contract_address": "",
            "chain_id": "",
            "recommendation": f"{sym} is a major established asset — no rug risk concern.",
        }

    try:
        # Step 1: Search for the token to get its contract address on BSC
        resp = requests.get(
            _SEARCH_URL,
            headers=_HEADERS,
            params={"keyword": sym, "chainIds": "56"},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()

        token_list = data.get("data", {}).get("tokenList", []) or []
        if not token_list:
            # Try without chain filter in case it's on Solana
            resp2 = requests.get(
                _SEARCH_URL,
                headers=_HEADERS,
                params={"keyword": sym},
                timeout=10,
            )
            resp2.raise_for_status()
            data2 = resp2.json()
            token_list = data2.get("data", {}).get("tokenList", []) or []

        if not token_list:
            return {
                "risk_level": "NOT_FOUND",
                "top10_pct": 0.0,
                "holder_count": 0,
                "contract_address": "",
                "chain_id": "",
                "recommendation": (
                    f"{sym} not found in Binance Web3 token search. "
                    "Likely a Binance spot-only asset — treat as safe, verify manually."
                ),
            }

        # Pick the best match (first result with highest market cap)
        token = token_list[0]
        contract_address = token.get("address") or token.get("contractAddress", "")
        chain_id = str(token.get("chainId", "56"))

        if not contract_address:
            return {
                "risk_level": "NOT_FOUND",
                "top10_pct": 0.0,
                "holder_count": 0,
                "contract_address": "",
                "chain_id": chain_id,
                "recommendation": f"{sym} found but has no contract address. Cannot check holder concentration.",
            }

        # Step 2: Fetch dynamic token info (holder concentration)
        resp3 = requests.get(
            _DYNAMIC_URL,
            headers=_HEADERS,
            params={"chainId": chain_id, "contractAddress": contract_address},
            timeout=10,
        )
        resp3.raise_for_status()
        ddata = resp3.json().get("data", {}) or {}

        top10_pct = _safe_float(
            ddata.get("holdersTop10Percent") or ddata.get("top10HoldersPercentage"), 0.0
        )
        holder_count = int(_safe_float(ddata.get("holders", 0)))

        # Classify risk
        if top10_pct >= _RUG_THRESHOLD_PCT:
            risk_level = "HIGH"
            recommendation = (
                f"HIGH RUG RISK: Top 10 wallets hold {top10_pct:.1f}% of {sym} supply. "
                f"Holder count: {holder_count:,}. "
                "Ownership is dangerously concentrated — a coordinated dump could crater price. SKIP."
            )
        elif top10_pct >= 40.0:
            risk_level = "ELEVATED"
            recommendation = (
                f"ELEVATED RUG RISK: Top 10 wallets hold {top10_pct:.1f}% of {sym} supply. "
                f"Holder count: {holder_count:,}. "
                "Proceed with caution — use reduced position size."
            )
        else:
            risk_level = "SAFE"
            recommendation = (
                f"Holder distribution OK: Top 10 wallets hold {top10_pct:.1f}% of {sym} supply. "
                f"Holder count: {holder_count:,}. No rug-risk flag."
            )

        return {
            "risk_level": risk_level,
            "top10_pct": top10_pct,
            "holder_count": holder_count,
            "contract_address": contract_address,
            "chain_id": chain_id,
            "recommendation": recommendation,
        }

    except requests.RequestException as exc:
        log.warning("check_token_rug_risk(%s) network error: %s", sym, exc)
        return {
            "risk_level": "ERROR",
            "top10_pct": 0.0,
            "holder_count": 0,
            "contract_address": "",
            "chain_id": "",
            "recommendation": f"Could not fetch rug risk data for {sym}: {exc}. Proceed with manual caution.",
        }
    except Exception as exc:
        log.error("check_token_rug_risk(%s) unexpected error: %s", sym, exc)
        return {
            "risk_level": "ERROR",
            "top10_pct": 0.0,
            "holder_count": 0,
            "contract_address": "",
            "chain_id": "",
            "recommendation": f"Rug risk check failed for {sym}: {exc}.",
        }


def get_trending_tokens_binance(chain_id: str = "56", limit: int = 20) -> list[dict]:
    """
    Fetch the top trending tokens from Binance's Unified Token Rank API.

    Returns a list of dicts, each with:
      - symbol: str
      - name: str
      - price: float
      - market_cap: float
      - volume_24h: float
      - price_change_24h: float (%)
      - chain_id: str

    This API covers BSC (chainId=56) and Solana (chainId=CT_501) DeFi tokens.
    Useful for morning briefing discovery — not a trading trigger on its own.
    Returns empty list on any error (silent degradation, don't block briefing).
    """
    try:
        payload = {
            "rankType": 10,   # 10 = Trending
            "chainId": chain_id,
            "period": 50,     # 50 = 24h window
            "page": 1,
            "size": limit,
        }
        resp = requests.post(
            _UNIFIED_RANK_URL,
            headers=_HEADERS,
            json=payload,
            timeout=10,
        )
        resp.raise_for_status()
        raw = resp.json()

        token_list = raw.get("data", {}).get("list", []) or []
        results = []
        for t in token_list:
            results.append({
                "symbol": t.get("symbol", ""),
                "name": t.get("name", ""),
                "price": _safe_float(t.get("price")),
                "market_cap": _safe_float(t.get("marketCap")),
                "volume_24h": _safe_float(t.get("volume24h") or t.get("volume")),
                "price_change_24h": _safe_float(t.get("priceChangePercent24h") or t.get("priceChange24h")),
                "chain_id": chain_id,
            })
        return results

    except Exception as exc:
        log.warning("get_trending_tokens_binance(chainId=%s) failed: %s", chain_id, exc)
        return []
