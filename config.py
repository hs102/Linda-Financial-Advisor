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

# ============================================================
# LINDA MODEL ROSTER — DO NOT CHANGE THESE STRINGS
# ============================================================

# ── Heavy model toggle ────────────────────────────────────
# Set MODEL_HEAVY_PROVIDER in .env to switch between:
#   "mimo_pro" → Xiaomi MiMo-V2-Pro     ($1/$3 per M, thinking, near-Opus agentic quality) ← RECOMMENDED
#   "sonnet"   → Claude Sonnet 4.6      ($3/$15 per M, best agentic quality, most expensive)
#   "haiku"    → Claude Haiku 4.5       ($1/$5 per M, fastest Claude, good quality)
#   "kimi"     → Kimi K2.5              ($0.45/$2.20 per M, thinking, strong tool calling)
#   "mimo"     → Xiaomi MiMo-V2-Omni   ($0.40/$2.00 per M, thinking, cheapest option)
#   "qwen"     → Qwen3 235B A22B        ($0.15/$1.50 per M, slow ~2min, internal reasoning)
HEAVY_MODEL_PROVIDER: str = os.getenv("MODEL_HEAVY_PROVIDER", "sonnet").lower()

MODEL_HEAVY_QWEN: str        = "qwen/qwen3-235b-a22b-thinking-2507"
MODEL_HEAVY_SONNET: str      = "anthropic/claude-sonnet-4-6"
MODEL_HEAVY_SONNET_PREV: str = "anthropic/claude-sonnet-4.5"   # fallback if Sonnet 4.6 rate-limited
MODEL_HEAVY_HAIKU: str       = "anthropic/claude-haiku-4.5"
MODEL_HEAVY_KIMI: str        = "moonshotai/kimi-k2.5"          # thinking, excellent tool calling
MODEL_HEAVY_MIMO: str        = "xiaomi/mimo-v2-omni"           # cheapest with thinking
MODEL_HEAVY_MIMO_PRO: str    = "xiaomi/mimo-v2-pro"            # near-Opus quality, $1/$3

# Tier 1 — Heavy reasoning (deep portfolio analysis, complex strategy, conversational TRADE_ENTRY)
MODEL_HEAVY: str = {
    "sonnet":   MODEL_HEAVY_SONNET,
    "haiku":    MODEL_HEAVY_HAIKU,
    "kimi":     MODEL_HEAVY_KIMI,
    "mimo":     MODEL_HEAVY_MIMO,
    "mimo_pro": MODEL_HEAVY_MIMO_PRO,
}.get(HEAVY_MODEL_PROVIDER, MODEL_HEAVY_QWEN)

# Autonomous scan Phase 2b execution model (separate from MODEL_HEAVY)
# All analysis is pre-loaded — this model only needs to call execute_buy/sell and write summary.
# Kimi K2.5 default: thinking + excellent tool calling at 85% cheaper than Sonnet.
# Override via .env: MODEL_SCAN=anthropic/claude-sonnet-4-6 to use Sonnet for scan execution.
MODEL_SCAN: str = os.getenv("MODEL_SCAN", "moonshotai/kimi-k2.5")

# Tier 2 — Standard tasks (most of Linda's daily work)
# Gemini 2.5 Flash: proven workhorse, great for agentic tool calling
MODEL_STANDARD: str = "google/gemini-2.5-flash"

# Tier 3 — Simple/fast tasks (price checks, quick lookups, greetings)
# Gemini 2.5 Flash Lite: $0.10/$0.40, near instant
MODEL_LITE: str = "google/gemini-2.5-flash-lite"

# Tier 4 — Vision (screenshot reading, image analysis)
# Llama 4 Scout: cheapest good vision model on OpenRouter
MODEL_VISION: str = "google/gemini-2.5-flash"

# Tier 5 — Background jobs (performance tracking, learning notes, summarization)
# Gemini 2.5 Flash Lite handles summarization and background tasks perfectly
MODEL_BACKGROUND: str = "google/gemini-2.5-flash-lite"

# Fallback chain for NON-CLAUDE models (price checks, news, etc.)
# Claude models have their own failover: Sonnet 4.6 → Sonnet 4.5 → refuse.
MODEL_FALLBACK_CHAIN: list[str] = [
    "deepseek/deepseek-chat-v3-0324",
]

# Models known to have unreliable tool calling — use lower recursion limit
TOOL_CALL_UNRELIABLE_MODELS: list[str] = []

# ── Model tier ranking (used to pick highest tier across multiple intents) ──
MODEL_TIER_RANK: dict[str, int] = {
    MODEL_BACKGROUND:   0,
    MODEL_LITE:         1,
    MODEL_STANDARD:     2,
    MODEL_HEAVY_QWEN:   3,
    MODEL_HEAVY_SONNET: 3,
    MODEL_HEAVY_HAIKU:  3,
    MODEL_HEAVY:        3,
    # NOTE: MODEL_VISION intentionally omitted — it currently resolves to the same
    # string as MODEL_STANDARD (gemini-2.5-flash). Including it with rank 4 would
    # cause Gemini Flash to outrank Sonnet in the intent→model selector.
}

# ── Models that use thinking/reasoning mode internally ───────
# These receive extra reasoning config (max_tokens split into thinking + output)
THINKING_MODELS: list[str] = [
    MODEL_HEAVY_QWEN,
]

# ── Claude models — use extended thinking via OpenRouter anthropic-beta ──────
# When SHOW_THINKING=True, these models get thinking budget injected and
# thinking content is extracted from content blocks (type="thinking").
CLAUDE_THINKING_MODELS: list[str] = [
    MODEL_HEAVY_SONNET,
    MODEL_HEAVY_HAIKU,
]

# ── Token budgets per model tier ─────────────────────────────
# These are MAXIMUMS — the model uses only what it needs, never pads to hit the limit
TOKEN_BUDGETS: dict[str, dict] = {
    "heavy":        {"max_tokens": 12000, "thinking_tokens": 4000, "output_tokens": 8000},
    "heavy_claude": {"max_tokens": 16000, "thinking_tokens": 10000, "output_tokens": 6000},
    "standard":     {"max_tokens": 3000, "thinking_tokens": 0,    "output_tokens": 3000},
    "lite":         {"max_tokens": 2000, "thinking_tokens": 0,    "output_tokens": 2000},
    "background":   {"max_tokens": 1000, "thinking_tokens": 0,    "output_tokens": 1000},
    "vision":       {"max_tokens": 2000, "thinking_tokens": 0,    "output_tokens": 2000},
}
# Note: heavy max_tokens = thinking_tokens + output_tokens = 4000 + 3000 = 7000
# heavy_claude uses anthropic extended thinking — thinking_tokens is the budget_tokens param.
# lite was 500 — far too small for Gemini 2.5 Flash Lite which uses internal reasoning
# tokens that count against the budget, leaving nothing for tool calls or responses.

# ── Intent → Model mapping ────────────────────────────────────
INTENT_TO_MODEL: dict[str, str] = {
    "SIMPLE_PRICE":       MODEL_STANDARD,   # lite model (Gemini 2.5 Flash Lite) has unreliable tool calling — returns empty content
    "SIMPLE_BALANCE":     MODEL_STANDARD,   # needs tool calling for balance fetch — lite was too unreliable
    "SIMPLE_NEWS":        MODEL_STANDARD,
    "PORTFOLIO_ANALYSIS": MODEL_HEAVY,
    "TRADE_ENTRY":        MODEL_HEAVY,   # needs debate step + full 12-step checklist — Sonnet quality required
    "TRADE_EXIT":         MODEL_HEAVY,   # hard exit triggers + ATR trailing stop — Sonnet quality required
    "TRADE_TRACKER":      MODEL_STANDARD,
    "TRADE_LOG":          MODEL_STANDARD,   # needs to chain get_price → create_trade — lite skipped price fetch
    "RISK_ASSESSMENT":    MODEL_STANDARD,
    "WEB_SEARCH":         MODEL_STANDARD,
    "PRICE_FORECAST":     MODEL_HEAVY,
    "GENERAL":            MODEL_LITE,
    "SHOW_REASONING":     MODEL_LITE,   # just reading from DB, no heavy thinking needed
}

# ── Intent → Module mapping ───────────────────────────────────
# None = no module injected for this intent
# Two intents can share the same module (e.g. TRADE_LOG + TRADE_TRACKER)
# Multiple intents = all their modules injected together (deduplicated)
INTENT_TO_MODULE: dict[str, str | None] = {
    "SIMPLE_PRICE":       None,
    "SIMPLE_BALANCE":     "SIMPLE_BALANCE_MODULE",  # needs instructions to call balance tools
    "SIMPLE_NEWS":        "NEWS_MODULE",
    "PORTFOLIO_ANALYSIS": "PORTFOLIO_ANALYSIS_MODULE",
    "TRADE_ENTRY":        "TRADE_ENTRY_MODULE",
    "TRADE_EXIT":         "TRADE_EXIT_MODULE",
    "TRADE_TRACKER":      "TRADE_TRACKER_MODULE",
    "TRADE_LOG":          "TRADE_LOG_MODULE",       # dedicated module — fetch live price THEN create trade
    "RISK_ASSESSMENT":    "RISK_MODULE",
    "WEB_SEARCH":         None,                     # no module — Linda uses web_search tool directly
    "PRICE_FORECAST":     "PRICE_FORECAST_MODULE",
    "GENERAL":            None,
    "SHOW_REASONING":     None,
}

# ── Groq (Vision only) ────────────────────────────────────────
# Groq API used ONLY for groq_vision.py (image extraction via Llama 4 Scout).
# All other LLM calls go through OpenRouter.
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
GROQ_VISION_MODEL: str = "meta-llama/llama-4-scout-17b-16e-instruct"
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

# ── Binance TRADING API (separate key with SPOT trading permission) ───────────
# Create a new API key in Binance → API Management with "Spot & Margin Trading" enabled.
# Store as BINANCE_TRADING_API_KEY and BINANCE_TRADING_SECRET_KEY in b.env
# Falls back to read-only key if not set (will fail on order placement — intentional)
BINANCE_TRADING_API_KEY: str    = os.getenv("BINANCE_TRADING_API_KEY",    BINANCE_API_KEY)
BINANCE_TRADING_SECRET_KEY: str = os.getenv("BINANCE_TRADING_SECRET_KEY", BINANCE_SECRET_KEY)

# ── Trading 212 toggle ───────────────────────────────────────────────────────
# Flip to False when you want T212 stocks/ETFs back in Linda's toolkit.
DISABLE_T212: bool = True

# ── Trade execution settings ──────────────────────────────────────────────────
# Trades above this USD value require Telegram confirmation before execution
# Set to 0 to disable approval gate (fully autonomous), or 9999 to require all approvals
APPROVAL_THRESHOLD_USD: float = float(os.getenv("APPROVAL_THRESHOLD_USD", "9999"))
# Default stop-loss % below entry price (e.g. 0.05 = 5%)
DEFAULT_STOP_LOSS_PCT: float  = float(os.getenv("DEFAULT_STOP_LOSS_PCT",   "0.05"))

# ── Trading 212 (read-only API for stocks/ETFs) ───────────────
# Loaded from b.env: 212key and 212secret
T212_API_KEY: str = os.getenv("212key", "")
T212_API_SECRET: str = os.getenv("212secret", "")

# ── Tavily (web search / URL extraction) ─────────────────────
TAVILY_API_KEY: str = os.getenv("TAVILY_API_KEY", "")

# ── CryptoPanic (news-based social sentiment per coin) ───────
# Free tier: https://cryptopanic.com/developers/api/
# Set CRYPTOPANIC_API_KEY in .env to enable social sentiment tool.
# Without it, the tool returns "unavailable" (non-fatal, trades still proceed).
CRYPTOPANIC_API_KEY: str = os.getenv("CRYPTOPANIC_API_KEY", "")

# ── Jina Reader (URL extraction) ─────────────────────────────
# USE_JINA_EXTRACT=True  → route extract_url through r.jina.ai (free, no key, better JS handling)
# USE_JINA_EXTRACT=False → use Tavily extract (default, costs Tavily credits)
USE_JINA_EXTRACT: bool = os.getenv("USE_JINA_EXTRACT", "true").lower() == "true"

# ─────────────────────────────────────────────────────────────
#  DEBUG / TESTING TOGGLES
# ─────────────────────────────────────────────────────────────
# Set these to True to enable debug output after every response
SHOW_TOOLS: bool = True          # Show model + tools used after response
SHOW_THINKING: bool = True       # Show thinking model's internal reasoning after response

# ─────────────────────────────────────────────────────────────
#  SIMULATION MODE
# ─────────────────────────────────────────────────────────────
# Set SIMULATION_MODE=True to make Linda trade against a fake portfolio
# seeded from the real Binance holdings.  She never knows it's fake.
SIMULATION_MODE: bool = os.getenv("SIMULATION_MODE", "false").lower() == "true"

# ─────────────────────────────────────────────────────────────
#  RISK MANAGEMENT — hard limits enforced before every trade
# ─────────────────────────────────────────────────────────────
RISK_MAX_POSITION_PCT: float      = float(os.getenv("RISK_MAX_POSITION_PCT",      "0.20"))  # max 20% of portfolio in one asset
RISK_MAX_DAILY_LOSS_PCT: float    = float(os.getenv("RISK_MAX_DAILY_LOSS_PCT",    "0.10"))  # stop buying if down 10% today
RISK_MAX_OPEN_POSITIONS: int      = int(os.getenv("RISK_MAX_OPEN_POSITIONS",      "5"))     # max concurrent active tracked_trades
RISK_CONSECUTIVE_LOSS_PAUSE: int  = int(os.getenv("RISK_CONSECUTIVE_LOSS_PAUSE",  "3"))     # pause 24h after N consecutive losses
RISK_PUMP_THRESHOLD_7D: float     = float(os.getenv("RISK_PUMP_THRESHOLD_7D",     "0.40"))  # block buys if up 40%+ in 7 days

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
