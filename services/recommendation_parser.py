"""
Extract trading recommendations from Linda's responses and save them to the database.

Parsing order:
  1. <LINDA_DECISION> JSON block — structured, authoritative (added by TRADE_ENTRY_MODULE)
  2. Verdict marker regex — fallback for non-TRADE_ENTRY responses

Linda's responses contain verdict markers like:
  🟢 BUY / 🟡 WAIT / HOLD / 🔴 AVOID / SELL / Verdict: [action]
  OR the structured block: <LINDA_DECISION>{"action": "BUY", ...}</LINDA_DECISION>
"""

import re
import json
import logging
from typing import Optional

log = logging.getLogger(__name__)

# Verdict markers Linda uses in her responses
VERDICT_PATTERNS = {
    r'🟢\s*BUY|Verdict:\s*BUY|^BUY\b': 'BUY',
    r'🟡\s*WAIT|🟡\s*HOLD|^HOLD\b|^wait\b': 'HOLD',
    r'🔴\s*SELL|🔴\s*AVOID|^SELL\b|^AVOID\b': 'SELL',
}

# Known crypto and stock symbols — prevents matching common English words
KNOWN_SYMBOLS = {
    # Crypto
    "BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "DOGE", "MATIC", "AVAX", "DOT",
    "LINK", "LTC", "SHIB", "UNI", "ATOM", "XLM", "ETC", "ALGO", "VET", "FTM",
    "NEAR", "SAND", "MANA", "AXS", "HBAR", "ICP", "EGLD", "THETA", "XMR",
    "TRX", "EOS", "AAVE", "COMP", "MKR", "CRV", "SNX", "ZEC", "DASH", "BAT",
    "OP", "ARB", "APT", "SUI", "SEI", "INJ", "TIA", "PEPE", "WIF", "BONK",
    # Stocks / ETFs
    "AAPL", "MSFT", "GOOGL", "GOOG", "AMZN", "TSLA", "NVDA", "META", "NFLX",
    "AMD", "INTC", "ORCL", "CSCO", "IBM", "QCOM", "PYPL", "SQ", "COIN",
    "SPY", "QQQ", "VTI", "GLD", "SLV", "ARKK",
}

# Pattern to find uppercase words of 2-5 chars (potential tickers)
TICKER_PATTERN = re.compile(r'\b([A-Z]{2,5})\b')

_LINDA_DECISION_RE = re.compile(
    r"<LINDA_DECISION>\s*(\{.*?\})\s*</LINDA_DECISION>",
    re.DOTALL | re.IGNORECASE,
)

_ACTION_MAP = {
    "BUY":  "BUY",
    "SELL": "SELL",
    "HOLD": "HOLD",
    "SKIP": "HOLD",   # map SKIP → HOLD for DB consistency
    "WAIT": "HOLD",
    "AVOID": "SELL",
}


def _extract_json_decision(response_text: str) -> Optional[dict]:
    """
    Parse the structured <LINDA_DECISION>...</LINDA_DECISION> block.
    Returns a normalised recommendation dict or None if block not found / malformed.
    """
    match = _LINDA_DECISION_RE.search(response_text)
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
        action_raw = str(data.get("action", "")).upper().strip()
        action = _ACTION_MAP.get(action_raw)
        if not action:
            return None
        symbol = str(data.get("symbol", "")).upper().strip()
        if not symbol:
            return None
        return {
            "symbol":       symbol,
            "action":       action,
            "reasoning":    (
                f"[Structured] conf={data.get('confidence_pct')}% "
                f"rsi={data.get('rsi')} macd={data.get('macd_signal')} "
                f"stop={data.get('stop_loss_pct')}% target={data.get('target_pct')}% "
                f"regime={data.get('regime')} facilitator={data.get('facilitator_verdict','')}"
            )[:500],
            "price": 0,
            # Extra fields for analytics
            "confidence_pct":       data.get("confidence_pct"),
            "stop_loss_pct":        data.get("stop_loss_pct"),
            "target_pct":           data.get("target_pct"),
            "rsi":                  data.get("rsi"),
            "macd_signal":          data.get("macd_signal"),
            "checklist_pass_count": data.get("checklist_pass_count"),
            "regime":               data.get("regime"),
        }
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        log.debug("_extract_json_decision parse failed: %s", exc)
        return None


def _extract_symbol(text: str) -> Optional[str]:
    """Find first known ticker symbol in text."""
    # Check against known symbols first
    for match in TICKER_PATTERN.finditer(text.upper()):
        candidate = match.group(1)
        if candidate in KNOWN_SYMBOLS:
            return candidate
    return None


def extract_recommendation_from_response(response_text: str, query_text: str, price: float = 0) -> Optional[dict]:
    """
    Extract a single trading recommendation from Linda's response text.

    Parsing order:
      1. <LINDA_DECISION> JSON block (structured, authoritative)
      2. Verdict marker regex (fallback)

    Returns:
        {symbol, action, reasoning, price} or None if no verdict found
    """

    if not response_text or len(response_text) < 10:
        return None

    # ── Primary: structured JSON block ────────────────────────
    json_rec = _extract_json_decision(response_text)
    if json_rec:
        json_rec["price"] = price or 0
        log.debug("Extracted recommendation from <LINDA_DECISION> block: %s -> %s", json_rec["symbol"], json_rec["action"])
        return json_rec

    # ── Fallback: verdict marker regex ─────────────────────────
    # Search for verdict markers
    action = None
    for pattern, act in VERDICT_PATTERNS.items():
        if re.search(pattern, response_text, re.IGNORECASE | re.MULTILINE):
            action = act
            break

    if not action:
        return None

    # Extract symbol — query first, then response
    symbol = _extract_symbol(query_text) or _extract_symbol(response_text)

    if not symbol:
        return None

    # Extract reasoning: take up to 200 chars of context around the verdict
    reasoning = ""
    verdict_match = None
    for pattern in VERDICT_PATTERNS.keys():
        verdict_match = re.search(pattern, response_text, re.IGNORECASE | re.MULTILINE)
        if verdict_match:
            break

    if verdict_match:
        start = max(0, verdict_match.start() - 100)
        end = min(len(response_text), verdict_match.end() + 100)
        reasoning = response_text[start:end].strip()

    return {
        'symbol': symbol,
        'action': action,
        'reasoning': reasoning[:500],  # cap at 500 chars for DB
        'price': price or 0
    }


def save_recommendation_to_db(user_id: str, rec: dict) -> bool:
    """
    Save extracted recommendation to the database.

    Args:
        user_id: User identifier
        rec: Dictionary with keys {symbol, action, reasoning, price}

    Returns:
        True if saved successfully, False otherwise
    """
    try:
        from services import memory
        memory.save_recommendation(
            user_id=user_id,
            symbol=rec['symbol'],
            action=rec['action'],
            reasoning=rec['reasoning'],
            price=rec['price']
        )
        log.info(f"✅ Saved recommendation: {rec['symbol']} → {rec['action']} (user={user_id})")
        return True
    except Exception as e:
        log.error(f"❌ Failed to save recommendation: {e}", exc_info=True)
        return False


def extract_and_save_recommendation(user_id: str, response_text: str, query_text: str, price: float = 0) -> bool:
    """
    All-in-one: extract recommendation from Linda's response and save it.

    Args:
        user_id: User ID (Yaseen's Telegram/WhatsApp ID)
        response_text: Linda's full response
        query_text: Original user query (helps identify symbol)
        price: Optional current price (saved with recommendation)

    Returns:
        True if recommendation was extracted and saved
    """
    rec = extract_recommendation_from_response(response_text, query_text, price)

    if not rec:
        return False

    return save_recommendation_to_db(user_id, rec)
