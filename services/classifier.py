"""
Linda Intent Classifier
-----------------------
Classifies every query into 1, 2, or 3 intent categories.
Most queries will be a single intent.
Multi-intent only when the query genuinely combines multiple needs.
Uses Gemini 2.5 Flash Lite at temperature=0 — deterministic, cheap, fast.
"""

import logging
from langchain_openai import ChatOpenAI
from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, MODEL_LITE

logger = logging.getLogger(__name__)

# ── Intent categories ─────────────────────────────────────────────
INTENT_SIMPLE_PRICE   = "SIMPLE_PRICE"
INTENT_SIMPLE_BALANCE = "SIMPLE_BALANCE"
INTENT_SIMPLE_NEWS    = "SIMPLE_NEWS"
INTENT_PORTFOLIO      = "PORTFOLIO_ANALYSIS"
INTENT_TRADE_ENTRY    = "TRADE_ENTRY"
INTENT_TRADE_EXIT     = "TRADE_EXIT"
INTENT_TRADE_TRACKER  = "TRADE_TRACKER"
INTENT_TRADE_LOG      = "TRADE_LOG"
INTENT_RISK           = "RISK_ASSESSMENT"
INTENT_WEB_SEARCH     = "WEB_SEARCH"
INTENT_PRICE_FORECAST = "PRICE_FORECAST"
INTENT_GENERAL        = "GENERAL"
INTENT_SHOW_REASONING = "SHOW_REASONING"

ALL_INTENTS = [
    INTENT_SIMPLE_PRICE,
    INTENT_SIMPLE_BALANCE,
    INTENT_SIMPLE_NEWS,
    INTENT_PORTFOLIO,
    INTENT_TRADE_ENTRY,
    INTENT_TRADE_EXIT,
    INTENT_TRADE_TRACKER,
    INTENT_TRADE_LOG,
    INTENT_RISK,
    INTENT_WEB_SEARCH,
    INTENT_PRICE_FORECAST,
    INTENT_GENERAL,
    INTENT_SHOW_REASONING,
]

# ── Classifier prompt ─────────────────────────────────────────────
CLASSIFIER_PROMPT = """You are a query classifier for a financial advisor chatbot.

Classify the user message into 1, 2, or 3 categories — whatever is actually needed.
Most messages need only ONE category. Only use multiple if the message GENUINELY combines multiple distinct needs.
Do NOT force multiple categories on a simple question.

Reply with ONLY the category names as a comma-separated list.
No explanation. No punctuation other than commas. No extra words.

Examples of single-intent responses:  SIMPLE_PRICE
Examples of multi-intent responses:   TRADE_ENTRY,PRICE_FORECAST
Maximum 3 categories. Order them by priority (most important first).

Categories:

- SIMPLE_PRICE
  Asking for the current price of one or more assets. Nothing more.
  Examples: "price of shiba", "how much is BTC", "what's XRP at"

- SIMPLE_BALANCE
  Asking for account balance, total value, net worth, or total assets.
  Examples: "what's my balance", "how much do I have", "show binance balance",
  "what's my total networth", "show me my networth", "what is my net worth",
  "total value of my assets", "what are my assets worth", "total assets",
  "my crypto values", "how much is my portfolio worth", "what's my portfolio value",
  "show my assets", "how much do I have in total", "total holdings value"

- SIMPLE_NEWS
  Asking for news or market updates about specific assets or the market generally.
  Examples: "any news on ETH", "what's happening in crypto", "latest BTC news"

- PORTFOLIO_ANALYSIS
  Asking for full portfolio review, action plan, or overall what to do.
  Also triggered when Yaseen deposits capital and wants Linda to take action, or when asking for daily briefing/report.
  Examples: "analyze my portfolio", "what should I do", "full overview", "review everything",
  "do your thing", "put it to work", "make a move", "deploy my USDT", "take action",
  "I just deposited X do what you think is best", "invest my capital", "manage it",
  "give me the briefing", "morning report", "daily update", "what happened today",
  "send me the daily briefing", "run the briefing", "evening report"

- TRADE_ENTRY
  Asking whether to buy something or when to enter a position.
  Also triggered when Yaseen explicitly asks Linda to deploy fresh capital or do analysis on whether to buy.
  Examples: "should I buy XRP", "good time to get SOL", "is BTC a buy right now",
  "find me something to buy", "look for opportunities", "deploy the USDT",
  "do your due diligence on ETH", "analyze XRP and tell me if I should buy",
  "is now a good time to enter BTC", "what's your read on SOL right now",
  "check if ETH is worth buying", "do a full analysis on BTC"

- TRADE_EXIT
  Asking whether to sell, take profit, or exit a position.
  Examples: "should I sell my BTC", "take profit on SOL", "when to exit XRP"

- TRADE_TRACKER
  Asking about the status or performance of an EXISTING tracked trade.
  Examples: "how is my XRP trade doing", "update on my tracked trades", "trade report",
  "what's happening with my trades", "any updates on my positions",
  "how are my open trades doing", "check my active trades"

- TRADE_LOG
  Telling Linda they JUST MADE a trade and want to LOG or CREATE a new tracked trade.
  This is creating a new entry — NOT checking an existing one.
  Examples: "I just bought 10 XRP track it", "log this trade for 8 weeks",
  "I purchased SOL add to tracker", "just bought BTC track for 4 weeks"

- RISK_ASSESSMENT
  Asking about portfolio risk, safety, or worried about losses.
  Examples: "is my portfolio risky", "am I too exposed", "should I be worried"

- WEB_SEARCH
  Asking Linda to search, research, or investigate something on the web.
  Not a simple price or news query — deeper research needed.
  Examples: "is this coin a scam", "look into this project", "research X for me",
  "find out about this token", "what do people say about X"

- PRICE_FORECAST
  Asking for a price prediction or what something will be worth after a time period.
  Examples: "what will BTC be worth in 3 months", "forecast my portfolio in 8 weeks",
  "where do you see SOL in 6 months", "expected return on my XRP after 2 months",
  "price prediction for ETH end of year"

- GENERAL
  Greetings, thanks, general questions, unclear queries, or anything else.
  Examples: "hi", "thanks", "ok", "what can you do", "tell me about halal investing"

- SHOW_REASONING
  Asking to see how Linda reached a conclusion or her internal reasoning process.
  Examples: "how did you reach that", "show me your thinking",
  "why did you recommend that", "explain your reasoning",
  "how did you conclude that", "walk me through your analysis",
  "show me why you said that", "what was your reasoning"

CLASSIFICATION RULES (read carefully):
- "I just bought X" or "I purchased X" → TRADE_LOG (not TRADE_ENTRY)
- "Should I buy X" or "Is X worth buying" or "analyze X and tell me if I should buy" → TRADE_ENTRY (not SIMPLE_PRICE, not TRADE_LOG)
- "Do your due diligence on X" or "check if X is a good buy" → TRADE_ENTRY (not PORTFOLIO_ANALYSIS)
- "What will X be worth" → PRICE_FORECAST (not TRADE_ENTRY)
- "Search for / look up / research X" → WEB_SEARCH (not SIMPLE_NEWS)
- "How is my X trade" → TRADE_TRACKER (not TRADE_LOG)
- "How did you decide / why did you say / show your reasoning" → SHOW_REASONING (not GENERAL)
- "networth" / "net worth" / "total networth" / "my networth" → SIMPLE_BALANCE (not GENERAL)
- "total assets" / "my assets" / "asset value" / "total value" → SIMPLE_BALANCE (not GENERAL)
- "my crypto values" / "crypto balance" / "binance balance" → SIMPLE_BALANCE (not GENERAL)
- "how much do I have" / "how much is my portfolio worth" → SIMPLE_BALANCE (not GENERAL)
- Simple greetings or thanks → GENERAL alone, never combine with other intents
- Do NOT add SIMPLE_NEWS to every financial question — only if news is explicitly requested
- Short follow-ups like "ok", "yes", "do it", "go ahead", "option 1/2/3", "proceed", "execute", "deploy usdt" — look at the RECENT CONVERSATION CONTEXT to determine what action they are confirming and return the same intent as the prior conversation
- "I just deposited X" / "I added funds" / "here's fresh capital" → PORTFOLIO_ANALYSIS,TRADE_ENTRY (Linda should act, not just summarize)
- "do your thing" / "put it to work" / "make a move" / "deploy" (without prior context) → PORTFOLIO_ANALYSIS,TRADE_ENTRY
- When genuinely unsure → use GENERAL

{context_section}User message: "{query}"

Categories:"""


# ── Classifier LLM ────────────────────────────────────────────────
def _get_classifier_llm():
    """Build a lightweight LLM for classification — temperature=0, max 20 tokens."""
    return ChatOpenAI(
        model=MODEL_LITE,
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL,
        max_tokens=20,       # enough for up to 3 intent names
        temperature=0,       # MUST be 0 — deterministic classification
                             # no creativity needed, same query = same result always
        default_headers={
            "HTTP-Referer": "https://linda-financial-advisor.local",
            "X-Title": "Linda Financial Advisor",
        },
    )


# ── Main classify function ────────────────────────────────────────
def classify_intent(query: str, recent_context: str = "") -> list[str]:
    """
    Classifies a query into 1, 2, or 3 intent categories.
    Returns a list — most of the time it will be a single-item list.
    Falls back to [GENERAL] if anything goes wrong.

    recent_context: last 1-2 messages from the conversation — used to resolve
    short follow-ups like "ok do option 3" or "yes proceed" that have no meaning
    without knowing what was just discussed.
    """
    if not query or not query.strip():
        return [INTENT_GENERAL]

    try:
        llm = _get_classifier_llm()

        # Inject recent context for short follow-up messages
        context_section = ""
        if recent_context and len(query.strip()) <= 60:
            context_section = (
                f"[RECENT CONVERSATION CONTEXT — use this to classify short follow-ups]\n"
                f"{recent_context[:400]}\n"
                f"[END CONTEXT]\n\n"
            )

        prompt = CLASSIFIER_PROMPT.format(query=query.strip(), context_section=context_section)
        response = llm.invoke(prompt)
        raw = response.content.strip().upper().replace("\n", "")

        # Parse comma-separated list
        parts = [p.strip().replace(".", "") for p in raw.split(",")]

        # Validate each part against known intents
        valid_intents = []
        for part in parts:
            if part in ALL_INTENTS:
                valid_intents.append(part)
            else:
                # Fuzzy match — check if a known intent is contained in the part
                for intent in ALL_INTENTS:
                    if intent in part and intent not in valid_intents:
                        valid_intents.append(intent)
                        break

        # Cap at 3 intents
        valid_intents = valid_intents[:3]

        # Remove GENERAL if combined with real intents
        # (GENERAL should only appear alone)
        if len(valid_intents) > 1 and INTENT_GENERAL in valid_intents:
            valid_intents.remove(INTENT_GENERAL)

        # ── Conflict guard ────────────────────────────────────────────────
        # Remove nonsensical or contradictory intent combinations
        CONFLICTING_PAIRS = [
            {"TRADE_ENTRY", "TRADE_EXIT"},  # can't recommend buy and sell simultaneously
        ]

        for pair in CONFLICTING_PAIRS:
            if pair.issubset(set(valid_intents)):
                # Keep the first one found (higher priority), remove the second
                for intent in list(valid_intents):
                    if intent in pair:
                        valid_intents.remove(intent)
                        logger.warning(
                            "[CLASSIFIER] Conflicting intents %s detected — "
                            "removed '%s', keeping the other",
                            pair, intent,
                        )
                        break

        if valid_intents:
            logger.info("[CLASSIFIER] '%s' → %s", query[:50], valid_intents)
            return valid_intents

        logger.warning("[CLASSIFIER] No valid intents in '%s' — defaulting to GENERAL", raw)
        return [INTENT_GENERAL]

    except Exception as e:
        logger.error("[CLASSIFIER] Failed: %s — defaulting to GENERAL", e)
        return [INTENT_GENERAL]
