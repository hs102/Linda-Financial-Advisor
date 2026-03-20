"""
Telegram messaging handler for Linda.
Handles sending messages and downloading images from Telegram.
Uses the raw Telegram Bot API (no extra libs needed — just requests).
"""

from __future__ import annotations

import logging
from typing import Optional

import requests

from config import TELEGRAM_BOT_TOKEN

log = logging.getLogger(__name__)

_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

MAX_MSG_LEN = 4096  # Telegram's per-message character limit


def _md_to_telegram(text: str) -> str:
    """
    Convert standard Markdown (produced by the LLM) to clean, readable Telegram plain text.
    
    Telegram plain text (no parse_mode) is cleanest for financial data:
      - No markdown formatting issues
      - Emojis render perfectly
      - Numbers stay readable
      - No bold/italic confusion
    
    Strategy: Clean up markdown artifacts but keep structure readable.
    """
    import re

    # 1. Convert ### Headers → uppercase with extra spacing (visual hierarchy)
    #    "### 📊 Portfolio Summary" → "📊 PORTFOLIO SUMMARY"
    text = re.sub(
        r"^#{1,6}\s+(.+)$",
        lambda m: m.group(1).upper().strip(),
        text,
        flags=re.MULTILINE
    )

    # 2. **bold** or __bold__ or *italic* → just plain text (no formatting)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"_(.+?)_", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)

    # 3. Inline code `text` → keep but remove backticks
    text = re.sub(r"`([^`]+)`", r"\1", text)

    # 4. Fenced code blocks ```...``` → strip fences, keep content
    text = re.sub(r"```[a-z]*\n?", "", text)
    text = text.replace("```", "")

    # 5. Blockquotes (> text) → just text with indent stripped
    text = re.sub(r"^>\s?", "", text, flags=re.MULTILINE)

    # 6. Strikethrough ~~text~~ → just text
    text = re.sub(r"~~(.+?)~~", r"\1", text)

    # 7. Markdown links [text](url) → "text (url)" for readability
    text = re.sub(r"\[([^\]]+)\]\(([^\)]+)\)", r"\1 (\2)", text)

    # 8. Horizontal rules (--- / *** / ___) → single dashes (visual separator)
    text = re.sub(r"^[-*_]{3,}\s*$", "─" * 30, text, flags=re.MULTILINE)

    # 9. Collapse 4+ consecutive blank lines → 2 blank lines max
    text = re.sub(r"\n{4,}", "\n\n", text)

    # 10. Clean up any leftover markdown artifacts (solo * or _)
    text = re.sub(r"(?<!\w)[\*_](?!\w)", "", text)

    return text.strip()


def send_message(chat_id: str | int, text: str) -> bool:
    """
    Send a text message to a Telegram chat.
    Converts standard Markdown → clean plain text format for readability.
    Automatically splits messages longer than 4096 chars.
    Returns True on success.
    """
    # Strip the "telegram:" prefix if present
    cid = str(chat_id).replace("telegram:", "")

    # Convert LLM markdown to clean plain text
    text = _md_to_telegram(text)

    chunks = [text[i:i + MAX_MSG_LEN] for i in range(0, len(text), MAX_MSG_LEN)]

    for chunk in chunks:
        try:
            resp = requests.post(
                f"{_API}/sendMessage",
                json={"chat_id": cid, "text": chunk},
                timeout=15,
            )
            if not resp.ok:
                log.error("❌ Telegram sendMessage failed: %s", resp.text[:200])
                return False
        except Exception as exc:
            log.error("❌ Telegram send exception: %s", exc)
            return False

    return True


def send_photo(chat_id: str | int, image_bytes, caption: str = "") -> bool:
    """Send a PNG image to a Telegram chat. image_bytes can be BytesIO or bytes."""
    cid = str(chat_id).replace("telegram:", "")
    try:
        resp = requests.post(
            f"{_API}/sendPhoto",
            data={"chat_id": cid, "caption": caption},
            files={"photo": ("table.png", image_bytes, "image/png")},
            timeout=30,
        )
        if not resp.ok:
            log.error("Telegram sendPhoto failed: %s", resp.text[:200])
            return False
        return True
    except Exception as exc:
        log.error("send_photo failed: %s", exc)
        return False


def send_document(chat_id: str | int, content: str, filename: str, caption: str = "") -> bool:
    """
    Send a plain-text file to a Telegram chat.
    content: the text content of the file
    filename: e.g. 'reasoning_20260317_2303.txt'
    """
    import io
    cid = str(chat_id).replace("telegram:", "")
    buf = io.BytesIO(content.encode("utf-8"))
    buf.name = filename
    try:
        resp = requests.post(
            f"{_API}/sendDocument",
            data={"chat_id": cid, "caption": caption},
            files={"document": (filename, buf, "text/plain")},
            timeout=20,
        )
        if not resp.ok:
            log.error("❌ Telegram sendDocument failed: %s", resp.text[:200])
            return False
        return True
    except Exception as exc:
        log.error("❌ Telegram sendDocument exception: %s", exc)
        return False


def get_file_url(file_id: str) -> Optional[str]:
    """
    Resolve a Telegram file_id to a downloadable HTTPS URL.
    Returns None if it fails.
    """
    try:
        resp = requests.get(f"{_API}/getFile", params={"file_id": file_id}, timeout=10)
        resp.raise_for_status()
        file_path = resp.json()["result"]["file_path"]
        return f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
    except Exception as exc:
        log.error("❌ Could not resolve Telegram file_id %s: %s", file_id, exc)
        return None


def download_file(file_id: str) -> tuple[bytes, str]:
    """
    Download a Telegram file by file_id.
    Returns (bytes, mime_type).
    """
    url = get_file_url(file_id)
    if not url:
        raise ValueError(f"Could not resolve file_id: {file_id}")

    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
    return resp.content, mime


def set_webhook(webhook_url: str) -> bool:
    """Register a webhook URL with Telegram."""
    try:
        resp = requests.post(
            f"{_API}/setWebhook",
            json={"url": webhook_url, "allowed_updates": ["message"]},
            timeout=10,
        )
        data = resp.json()
        if data.get("ok"):
            log.info("✅ Telegram webhook set: %s", webhook_url)
            return True
        log.error("❌ setWebhook failed: %s", data)
        return False
    except Exception as exc:
        log.error("❌ setWebhook exception: %s", exc)
        return False


def delete_webhook() -> bool:
    """Remove the Telegram webhook (switches back to polling mode)."""
    try:
        requests.post(f"{_API}/deleteWebhook", timeout=10)
        return True
    except Exception:
        return False
