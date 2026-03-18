"""
Extract trading recommendations from Linda's responses and save them to the database.

Linda's responses contain verdict markers like:
  🟢 BUY / 🟡 WAIT / HOLD / 🔴 AVOID / SELL / Verdict: [action]

This parser detects these patterns, extracts the symbol from context, and persists them.
"""

import re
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

    Returns:
        {symbol, action, reasoning, price} or None if no verdict found
    """

    if not response_text or len(response_text) < 10:
        return None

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
