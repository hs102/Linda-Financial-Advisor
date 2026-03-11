"""
Gemini Vision service — sends wallet screenshots to Google Gemini
and extracts structured portfolio data.
Uses the new google-genai SDK.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import requests
from google import genai
from google.genai import types

from config import GEMINI_API_KEY, GEMINI_MODEL

log = logging.getLogger(__name__)

# ── Configure Gemini client ──────────────────────────────────
_client = genai.Client(api_key=GEMINI_API_KEY)


def _get_client():
    return _client


_EXTRACT_PROMPT = """\
You are a financial portfolio parser. Analyze the wallet/portfolio screenshot
and extract EVERY holding you can see.

Return ONLY a valid JSON array. Each element must have:
{
  "symbol": "<ticker or coin symbol in UPPER CASE>",
  "name": "<full asset name>",
  "quantity": <number of units held — float>,
  "value": <total USD value of that holding — float>,
  "asset_type": "<crypto or stock>"
}

Rules:
- Use standard ticker symbols (BTC, ETH, AAPL, MSFT, etc.)
- If a value is partially hidden, estimate from context
- If the screenshot is not a portfolio, return an empty array []
- Return ONLY the JSON array, no markdown, no explanation
"""


def extract_portfolio_from_image(image_source: str) -> list[dict[str, Any]]:
    """
    Accepts either a local file path or a URL (e.g. Twilio media URL).
    Returns a list of holding dicts extracted by Gemini Vision.
    """
    try:
        image_data, mime_type = _load_image(image_source)
        client = _get_client()

        image_part = types.Part.from_bytes(data=image_data, mime_type=mime_type)

        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[_EXTRACT_PROMPT, image_part],
            config=types.GenerateContentConfig(
                temperature=0.1,
                max_output_tokens=2048,
            ),
        )

        raw = response.text.strip()
        # Strip markdown code fences if present
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)

        holdings = json.loads(raw)
        if not isinstance(holdings, list):
            log.warning("Gemini returned non-list: %s", type(holdings))
            return []

        # Normalise
        for h in holdings:
            h["symbol"] = str(h.get("symbol", "")).upper()
            h["quantity"] = float(h.get("quantity", 0))
            h["value"] = float(h.get("value", 0))
            h.setdefault("asset_type", "crypto")
            h["asset_type"] = h["asset_type"].lower()

        return holdings

    except Exception as exc:
        log.error("Gemini vision extraction failed: %s", exc)
        return []


def analyze_image_general(image_source: str, user_prompt: str) -> str:
    """
    Send an arbitrary image + text prompt to Gemini Vision and
    return the raw text response.  Used when the user sends an image
    that isn't necessarily a wallet screenshot.
    """
    try:
        image_data, mime_type = _load_image(image_source)
        client = _get_client()
        image_part = types.Part.from_bytes(data=image_data, mime_type=mime_type)
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[user_prompt, image_part],
        )
        return response.text.strip()
    except Exception as exc:
        log.error("Gemini general analysis failed: %s", exc)
        return f"Sorry, I couldn't analyze that image: {exc}"


# ── Internal helpers ─────────────────────────────────────────

def _load_image(source: str) -> tuple[bytes, str]:
    """
    Load image bytes from a URL or local path.
    Returns (raw_bytes, mime_type).
    """
    if source.startswith("http://") or source.startswith("https://"):
        from config import TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN
        resp = requests.get(
            source,
            auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN),
            timeout=30,
        )
        resp.raise_for_status()
        mime = resp.headers.get("Content-Type", "image/jpeg")
        return resp.content, mime

    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"Image not found: {source}")
    suffix = path.suffix.lower()
    mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
    mime = mime_map.get(suffix, "image/jpeg")
    return path.read_bytes(), mime
