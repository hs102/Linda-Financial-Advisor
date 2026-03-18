"""
Formatting helpers that turn raw data into clean WhatsApp-friendly messages.
"""

from __future__ import annotations
from typing import Any


def format_currency(value: float, symbol: str = "$") -> str:
    """Format a number as currency: $1,234.56"""
    if abs(value) >= 1:
        return f"{symbol}{value:,.2f}"
    return f"{symbol}{value:,.6f}"


def format_percent(value: float) -> str:
    """Format a number as a percentage with an emoji arrow."""
    arrow = "🟢" if value >= 0 else "🔴"
    return f"{arrow} {value:+.2f}%"


def format_portfolio_table(holdings: list[dict[str, Any]]) -> str:
    """
    Turn a list of holdings into a WhatsApp-readable text table.
    Each holding dict should have: name, symbol, quantity, value
    """
    if not holdings:
        return "📭 No holdings detected."

    lines: list[str] = ["📊 *Your Portfolio*\n"]
    total = 0.0
    for h in holdings:
        name = h.get("name", h.get("symbol", "???"))
        symbol = h.get("symbol", "").upper()
        qty = h.get("quantity", 0)
        value = h.get("value", 0)
        total += value
        lines.append(f"• *{symbol}* ({name}) — {qty} units ≈ {format_currency(value)}")

    lines.append(f"\n💰 *Total Value:* {format_currency(total)}")
    return "\n".join(lines)


def format_recommendation(rec: dict[str, Any]) -> str:
    """Format a single BUY / SELL / HOLD recommendation block."""
    action = rec.get("action", "HOLD").upper()
    symbol = rec.get("symbol", "???").upper()
    reason = rec.get("reason", "")
    emoji_map = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}
    emoji = emoji_map.get(action, "⚪")
    parts = [f"{emoji} *{action} {symbol}*"]
    if rec.get("amount"):
        parts.append(f"   Amount: {rec['amount']}")
    if reason:
        parts.append(f"   _{reason}_")
    return "\n".join(parts)


def truncate_for_whatsapp(text: str, max_chars: int = 1500) -> str:
    """
    WhatsApp messages can be up to 65 536 chars, but we keep them concise.
    If text exceeds max_chars we cut and add an ellipsis notice.
    """
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 60] + "\n\n_(message trimmed for readability)_"


def linda_sign(text: str | None) -> str:
    """Ensure every response ends with Linda's signature."""
    if text is None:
        return f"\n\n— Linda 📊"
    sig = "— Linda 📊"
    text = text.rstrip()
    # Check if text already ends with signature (with or without trailing whitespace/newlines)
    if sig in text[-50:]:  # Check last 50 chars for signature presence
        # Remove any trailing signature and re-add properly
        # This handles cases where LLM added it but maybe with extra newlines
        idx = text.rfind(sig)
        if idx != -1:
            text = text[:idx].rstrip()
    return text + f"\n\n{sig}"
