"""
Central configuration for Linda Financial Advisor.
Loads environment variables and exposes them as module-level constants.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# ── Load .env files ──────────────────────────────────────────
# Main config: c:\Users\Mrher\code\Linda-Financial-Advisor\.env (current directory)
load_dotenv()

# Binance secrets ONLY: c:\Users\Mrher\code\b.env (parent directory, isolated)
binance_env = Path(__file__).resolve().parent.parent / "b.env"
load_dotenv(binance_env)

# ── Paths ────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "linda_memory.db"

# ── Messaging Provider ───────────────────────────────────────
# Set to "twilio" or "telegram" in .env to switch providers
MESSAGING_PROVIDER: str = os.getenv("MESSAGING_PROVIDER", "twilio").lower()

# ── Telegram ─────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_ALLOWED_CHAT_ID: str = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "")

# ── OpenRouter ───────────────────────────────────────────────
OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
# OpenRouter models — ordered by preference
# llama-3.3-70b-instruct: $0.10/M in, $0.32/M out, massive usage, excellent tool-calling — PRIMARY
# gemini-2.5-flash-lite:  Finance #6, $0.10/M in, $0.40/M out — FALLBACK 1
# gemini-2.5-flash:       Finance #3, $0.30/M in, has thinking — FALLBACK 2
# deepseek/deepseek-chat: slow (~10-15s) but reliable — LAST RESORT
OPENROUTER_MODELS: list[str] = [
    "google/gemini-2.5-flash",               # ⭐ PRIMARY: Finance #3, strong reasoning + Halal logic
    "google/gemini-2.5-flash-lite",          # FALLBACK 1: Finance #6, $0.10/M, fast
    "meta-llama/llama-3.3-70b-instruct",     # FALLBACK 2: $0.10/M, tool-calling
    "deepseek/deepseek-chat",                # LAST RESORT: slow but reliable
]
OPENROUTER_MODEL: str = OPENROUTER_MODELS[0]

# Vision: Llama 4 Scout — dirt cheap ($0.08/M), native vision, multimodal
OPENROUTER_VISION_MODELS: list[str] = [
    "meta-llama/llama-4-scout",              # ⭐ PRIMARY VISION: $0.08/M, cheapest with vision
    "google/gemini-2.5-flash-lite",          # Fallback vision: $0.10/M
]

# ── Gemini (backup) ──────────────────────────────────────────
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL: str = "gemini-2.0-flash-lite"
# ── Groq (PRIMARY LLM + Vision) — fastest inference, 1-3s ───
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL: str = "llama-3.3-70b-versatile"          # tool-calling LLM, free tier
GROQ_VISION_MODEL: str = "meta-llama/llama-4-scout-17b-16e-instruct"  # vision
# ── Twilio ───────────────────────────────────────────────────
TWILIO_ACCOUNT_SID: str = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN: str = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_NUMBER: str = os.getenv("TWILIO_WHATSAPP_NUMBER", "whatsapp:+14155238886")

# ── Flask ────────────────────────────────────────────────────
FLASK_SECRET_KEY: str = os.getenv("FLASK_SECRET_KEY", "linda-secret-key-change-me")
FLASK_PORT: int = int(os.getenv("FLASK_PORT", "5000"))
FLASK_DEBUG: bool = os.getenv("FLASK_DEBUG", "false").lower() == "true"

# ── CoinGecko ────────────────────────────────────────────────
COINGECKO_BASE_URL: str = "https://api.coingecko.com/api/v3"

# ── Binance (read-only API for live portfolio sync) ──────────
BINANCE_API_KEY: str = os.getenv("BINANCE_API_KEY", "")
BINANCE_SECRET_KEY: str = os.getenv("BINANCE_SECRET_KEY", "")

# ── Trading 212 (read-only API for stocks/ETFs) ───────────────
# Loaded from b.env: 212key and 212secret
T212_API_KEY: str = os.getenv("212key", "")
T212_API_SECRET: str = os.getenv("212secret", "")

# ── Validation ───────────────────────────────────────────────
def validate_config() -> list[str]:
    """Return a list of missing-but-required config keys."""
    issues: list[str] = []
    if not OPENROUTER_API_KEY:
        issues.append("OPENROUTER_API_KEY is not set — Linda needs this to think!")
    if not TWILIO_ACCOUNT_SID:
        issues.append("TWILIO_ACCOUNT_SID is not set")
    if not TWILIO_AUTH_TOKEN:
        issues.append("TWILIO_AUTH_TOKEN is not set")
    return issues
