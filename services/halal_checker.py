"""
Halal compliance checker.
Flags holdings that belong to Haram sectors and suggests
Halal alternatives.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

# ── Haram sectors / industries ────────────────────────────────
HARAM_SECTORS: set[str] = {
    "alcohol",
    "alcoholic beverages",
    "gambling",
    "casinos",
    "casino & gaming",
    "tobacco",
    "adult entertainment",
    "weapons",
    "defense",
    "aerospace & defense",
    "conventional banking",
    "banks",
    "insurance",
    "diversified financials",
    "pork",
}

# Known Haram or questionable tickers
HARAM_TICKERS: dict[str, str] = {
    # Alcohol
    "BUD": "Anheuser-Busch — Alcohol producer",
    "DEO": "Diageo — Alcohol producer",
    "STZ": "Constellation Brands — Alcohol",
    "SAM": "Boston Beer — Alcohol",
    "TAP": "Molson Coors — Alcohol",
    # Gambling
    "MGM": "MGM Resorts — Gambling/Casino",
    "WYNN": "Wynn Resorts — Gambling/Casino",
    "LVS": "Las Vegas Sands — Gambling/Casino",
    "CZR": "Caesars Entertainment — Gambling",
    "DKNG": "DraftKings — Sports betting/Gambling",
    "FLUT": "Flutter Entertainment — Gambling",
    # Tobacco
    "MO": "Altria — Tobacco",
    "PM": "Philip Morris — Tobacco",
    "BTI": "British American Tobacco — Tobacco",
    # Conventional banking / interest-heavy
    "JPM": "JPMorgan Chase — Conventional banking",
    "BAC": "Bank of America — Conventional banking",
    "WFC": "Wells Fargo — Conventional banking",
    "C": "Citigroup — Conventional banking",
    "GS": "Goldman Sachs — Conventional banking",
    "MS": "Morgan Stanley — Conventional banking",
    # Defense / weapons
    "LMT": "Lockheed Martin — Defense/Weapons",
    "RTX": "RTX Corporation — Defense/Weapons",
    "NOC": "Northrop Grumman — Defense/Weapons",
    "BA": "Boeing — Defense/Weapons",
    "GD": "General Dynamics — Defense/Weapons",
}

# Crypto tokens associated with gambling or interest
HARAM_CRYPTO: dict[str, str] = {
    "FUN": "FunFair — Gambling platform token",
    "ROLLBIT": "Rollbit — Crypto casino",
    "WINR": "WINR Protocol — Gambling",
    "CEFI": "Various CeFi lending tokens that pay interest",
}

# ── Halal-friendly alternatives by sector ────────────────────
HALAL_ALTERNATIVES: dict[str, list[dict[str, str]]] = {
    "alcohol": [
        {"symbol": "KO", "name": "Coca-Cola", "reason": "Halal beverage giant"},
        {"symbol": "PEP", "name": "PepsiCo", "reason": "Halal beverage & snacks"},
    ],
    "gambling": [
        {"symbol": "DIS", "name": "Disney", "reason": "Halal entertainment"},
        {"symbol": "NFLX", "name": "Netflix", "reason": "Halal streaming"},
    ],
    "tobacco": [
        {"symbol": "JNJ", "name": "Johnson & Johnson", "reason": "Healthcare — Halal"},
        {"symbol": "PG", "name": "Procter & Gamble", "reason": "Consumer goods — Halal"},
    ],
    "conventional banking": [
        {"symbol": "V", "name": "Visa", "reason": "Payment network — generally Halal"},
        {"symbol": "MA", "name": "Mastercard", "reason": "Payment network — generally Halal"},
        {"symbol": "SQ", "name": "Block (Square)", "reason": "Fintech — generally Halal"},
    ],
    "defense": [
        {"symbol": "AAPL", "name": "Apple", "reason": "Tech — Halal"},
        {"symbol": "MSFT", "name": "Microsoft", "reason": "Tech — Halal"},
    ],
}

# Well-known Halal-screened tickers (commonly accepted)
# Questionable tickers — not clearly Haram but have notable concerns
QUESTIONABLE_TICKERS: dict[str, str] = {
    "TSLA": "Tesla offers interest-bearing auto loans via Tesla Financial Services (riba concern). Core EV/tech business is Halal, but financial services subsidiary raises questions.",
    "PYPL": "PayPal offers interest-bearing credit products (Buy Now Pay Later). Core payment processing is Halal.",
    "SQ": "Block/Square offers lending products with interest. Core payments business is Halal.",
}

HALAL_TICKERS: set[str] = {
    "AAPL", "MSFT", "GOOGL", "GOOG", "AMZN", "NVDA", "META",
    "AVGO", "ORCL", "CRM", "ADBE", "AMD", "INTC", "QCOM", "TXN",
    "CSCO", "NFLX", "SHOP", "SQ", "PYPL", "V", "MA",
    "JNJ", "UNH", "PFE", "ABBV", "MRK", "LLY", "TMO",
    "KO", "PEP", "PG", "COST", "WMT", "HD", "NKE",
    "XOM", "CVX", "COP", "NEE", "DUK",
}

HALAL_CRYPTO: set[str] = {
    "BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOT",
    "AVAX", "LINK", "MATIC", "NEAR", "ARB", "OP", "APT",
    "SUI", "ATOM", "LTC", "TRX", "TON", "FIL", "RENDER",
    "INJ", "FET", "DOGE",
}


def check_holding(
    symbol: str,
    asset_type: str = "stock",
    sector: str | None = None,
    industry: str | None = None,
) -> dict[str, Any]:
    """
    Check a single holding for Halal compliance.

    Returns:
        {
            "symbol": str,
            "halal_status": "halal" | "haram" | "questionable",
            "reason": str,
            "alternatives": [...]
        }
    """
    symbol = symbol.upper().strip()

    # ── Crypto check ──────────────────────────────────────────
    if asset_type.lower() == "crypto":
        if symbol in HARAM_CRYPTO:
            return {
                "symbol": symbol,
                "halal_status": "haram",
                "reason": HARAM_CRYPTO[symbol],
                "alternatives": [
                    {"symbol": "BTC", "name": "Bitcoin", "reason": "Established, Halal crypto"},
                    {"symbol": "ETH", "name": "Ethereum", "reason": "Established, Halal crypto"},
                ],
            }
        if symbol in HALAL_CRYPTO:
            return {
                "symbol": symbol,
                "halal_status": "halal",
                "reason": "Established cryptocurrency — generally considered Halal",
                "alternatives": [],
            }
        # Stablecoins held as trading cash are Halal
        if symbol in ("USDT", "USDC", "DAI", "BUSD"):
            return {
                "symbol": symbol,
                "halal_status": "halal",
                "reason": "Halal to hold as trading cash. Only Haram if used for interest-bearing activities (yield farming, lending protocols). Simple holding and trading use is permissible.",
                "alternatives": [],
            }
        # Check DB cache for previously verified unknown coins
        try:
            from services.memory import get_halal_cache
            cached = get_halal_cache(symbol, "crypto")
            if cached:
                return {
                    "symbol": symbol,
                    "halal_status": cached["halal_status"],
                    "reason": cached["reason"],
                    "alternatives": [],
                    "source": cached["source"],
                }
        except Exception:
            pass
        return {
            "symbol": symbol,
            "halal_status": "questionable",
            "reason": "Not a well-known coin — research its use case for Halal compliance",
            "alternatives": [],
        }

    # ── Stock check ───────────────────────────────────────────
    if symbol in HARAM_TICKERS:
        reason = HARAM_TICKERS[symbol]
        category = _categorize_haram(reason)
        return {
            "symbol": symbol,
            "halal_status": "haram",
            "reason": reason,
            "alternatives": HALAL_ALTERNATIVES.get(category, []),
        }

    if symbol in QUESTIONABLE_TICKERS:
        return {
            "symbol": symbol,
            "halal_status": "questionable",
            "reason": QUESTIONABLE_TICKERS[symbol],
            "alternatives": [
                {"symbol": "AAPL", "name": "Apple", "reason": "Pure tech — fully Halal"},
                {"symbol": "MSFT", "name": "Microsoft", "reason": "Pure tech — fully Halal"},
                {"symbol": "NVDA", "name": "NVIDIA", "reason": "AI/chips — fully Halal"},
            ],
        }

    if symbol in HALAL_TICKERS:
        return {
            "symbol": symbol,
            "halal_status": "halal",
            "reason": "Commonly accepted as Halal-compliant",
            "alternatives": [],
        }

    # Check by sector / industry
    if sector or industry:
        combined = f"{sector or ''} {industry or ''}".lower()
        for haram in HARAM_SECTORS:
            if haram in combined:
                category = haram
                return {
                    "symbol": symbol,
                    "halal_status": "haram",
                    "reason": f"Sector/industry ({sector}/{industry}) is Haram",
                    "alternatives": HALAL_ALTERNATIVES.get(category, []),
                }

    # Check DB cache for previously verified unknown stocks
    try:
        from services.memory import get_halal_cache
        cached = get_halal_cache(symbol, "stock")
        if cached:
            return {
                "symbol": symbol,
                "halal_status": cached["halal_status"],
                "reason": cached["reason"],
                "alternatives": [],
                "source": cached["source"],
            }
    except Exception:
        pass
    return {
        "symbol": symbol,
        "halal_status": "questionable",
        "reason": "Not in known Halal or Haram lists — manual screening recommended",
        "alternatives": [],
    }


def check_portfolio(holdings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check an entire portfolio and return compliance results."""
    results = []
    for h in holdings:
        result = check_holding(
            symbol=h.get("symbol", ""),
            asset_type=h.get("asset_type", "stock"),
            sector=h.get("sector"),
            industry=h.get("industry"),
        )
        result["quantity"] = h.get("quantity", 0)
        result["value"] = h.get("value", 0)
        results.append(result)
    return results


def format_halal_report(results: list[dict[str, Any]]) -> str:
    """Format the Halal compliance report for WhatsApp."""
    if not results:
        return "No holdings to check."

    haram = [r for r in results if r["halal_status"] == "haram"]
    questionable = [r for r in results if r["halal_status"] == "questionable"]
    halal = [r for r in results if r["halal_status"] == "halal"]

    lines = ["☪️ *Halal Compliance Report*\n"]

    if haram:
        lines.append("🚫 *HARAM — Action Required:*")
        for r in haram:
            lines.append(f"  • *{r['symbol']}* — {r['reason']}")
            if r.get("alternatives"):
                alts = ", ".join(a["symbol"] for a in r["alternatives"])
                lines.append(f"    ➡️ Halal alternatives: {alts}")
        lines.append("")

    if questionable:
        lines.append("⚠️ *QUESTIONABLE — Review:*")
        for r in questionable:
            lines.append(f"  • *{r['symbol']}* — {r['reason']}")
        lines.append("")

    if halal:
        lines.append(f"✅ *HALAL ({len(halal)} holdings):*")
        symbols = ", ".join(r["symbol"] for r in halal)
        lines.append(f"  {symbols}")

    return "\n".join(lines)


def _categorize_haram(reason: str) -> str:
    """Map a reason string to a sector category for alternatives lookup."""
    reason_lower = reason.lower()
    if "alcohol" in reason_lower:
        return "alcohol"
    if "gambling" in reason_lower or "casino" in reason_lower or "betting" in reason_lower:
        return "gambling"
    if "tobacco" in reason_lower:
        return "tobacco"
    if "banking" in reason_lower or "interest" in reason_lower:
        return "conventional banking"
    if "defense" in reason_lower or "weapon" in reason_lower:
        return "defense"
    return ""
