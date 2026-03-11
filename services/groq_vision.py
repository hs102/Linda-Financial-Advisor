"""
Vision service — sends wallet screenshots to OpenRouter (google/gemini-2.5-flash:free)
and extracts structured portfolio data. Uses OpenAI-compatible API.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from pathlib import Path
from typing import Any

import requests
from openai import OpenAI

from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_MODELS, OPENROUTER_VISION_MODELS, TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN

log = logging.getLogger(__name__)

# Configure OpenRouter client
_client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url=OPENROUTER_BASE_URL,
    default_headers={
        "HTTP-Referer": "https://linda-financial-advisor.local",
        "X-Title": "Linda Financial Advisor",
    },
)


def _get_client():
    return _client


def _get_vision_model() -> str:
    """Return the best available VISION-capable model.
    
    Uses the agent's rotation index but clamps to the vision-only
    model list so we never accidentally send an image to a text-only
    model (e.g. llama-3.3-70b, gpt-oss-120b) which would error.
    """
    try:
        from services.agent import _model_idx, _model_idx_lock
        with _model_idx_lock:
            idx = _model_idx % len(OPENROUTER_VISION_MODELS)
        return OPENROUTER_VISION_MODELS[idx]
    except Exception:
        return OPENROUTER_VISION_MODELS[0]


_EXTRACT_PROMPT = """You are a financial portfolio parser. Analyze the wallet/portfolio screenshot and extract EVERY holding you can see.

Return ONLY a valid JSON array. Each element must have:
{"symbol": "<ticker UPPER CASE>", "name": "<full name>", "quantity": <float>, "value": <USD float>, "asset_type": "<crypto or stock>"}

Rules:
- Use standard ticker symbols (BTC, ETH, AAPL, MSFT, etc.)
- If a value is partially hidden, estimate from context
- If the screenshot is not a portfolio, return an empty array []
- Return ONLY the JSON array, no markdown, no explanation"""


def extract_portfolio_from_image(image_source: str) -> list[dict[str, Any]]:
    try:
        image_data, mime_type = _load_image(image_source)
        client = _get_client()
        image_base64 = base64.standard_b64encode(image_data).decode('utf-8')
        image_url = f"data:{mime_type};base64,{image_base64}"

        response = client.chat.completions.create(
            model=_get_vision_model(),
            extra_body={
                "models": OPENROUTER_VISION_MODELS[1:],  # Fallback to other vision models only
                "provider": {
                    "data_collection": "deny",
                    "allow_fallbacks": True,
                    "order": ["deepinfra", "together", "fireworks"],
                },
            },
            messages=[{"role": "user", "content": [
                {"type": "text", "text": _EXTRACT_PROMPT},
                {"type": "image_url", "image_url": {"url": image_url}}
            ]}],
            temperature=0.1,
            max_tokens=2048,
        )

        raw = response.choices[0].message.content.strip()
        raw = re.sub(r"^{3}(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*{3}$", "", raw)

        holdings = json.loads(raw)
        if not isinstance(holdings, list):
            return []

        for h in holdings:
            h["symbol"] = str(h.get("symbol", "")).upper()
            h["quantity"] = float(h.get("quantity", 0))
            h["value"] = float(h.get("value", 0))
            h.setdefault("asset_type", "crypto")
            h["asset_type"] = h["asset_type"].lower()

        return holdings

    except Exception as exc:
        log.error("Vision extraction failed (model=%s): %s", _get_vision_model(), exc, exc_info=True)
        return []


def analyze_image_general(image_source: str, user_prompt: str) -> str:
    try:
        image_data, mime_type = _load_image(image_source)
        client = _get_client()
        image_base64 = base64.standard_b64encode(image_data).decode('utf-8')
        image_url = f"data:{mime_type};base64,{image_base64}"

        response = client.chat.completions.create(
            model=_get_vision_model(),
            extra_body={
                "models": OPENROUTER_VISION_MODELS[1:],  # Fallback to other vision models only
                "provider": {
                    "data_collection": "deny",
                    "allow_fallbacks": True,
                    "order": ["deepinfra", "together", "fireworks"],
                },
            },
            messages=[{"role": "user", "content": [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": image_url}}
            ]}],
        )
        return response.choices[0].message.content.strip()
    except Exception as exc:
        log.error("Vision analysis failed (model=%s): %s", _get_vision_model(), exc, exc_info=True)
        return f"Sorry, I couldn't analyze that image: {exc}"


def _load_image(source: str) -> tuple[bytes, str]:
    if source.startswith("http://") or source.startswith("https://"):
        resp = requests.get(source, auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN), timeout=30)
        resp.raise_for_status()
        mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        return resp.content, mime

    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"Image not found: {source}")
    suffix = path.suffix.lower()
    mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
    return path.read_bytes(), mime_map.get(suffix, "image/jpeg")
