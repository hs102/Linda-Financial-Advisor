"""
Test script: MiMo-V2-Pro trade analysis capability

Sends a realistic Linda-style TRADE_ENTRY prompt to xiaomi/mimo-v2-pro via OpenRouter
and evaluates whether the model reasons correctly.

Expected correct answer: SKIP
Reasons:
  1. BEAR regime threshold is RSI < 28 — ETH RSI is 31.4 (does NOT qualify)
  2. R:R is 1:1.5 (risk $285 / reward $427) — below the required 1:2 minimum
  3. 30d trend is -18.4% — close to the -15% caution zone

Run:
    python tests/test_mimo_v2_pro.py
"""

import os
import sys
import json
import textwrap
import requests
from dotenv import load_dotenv

# Force UTF-8 output on Windows (avoids cp1252 encoding errors with box-drawing chars)
if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

load_dotenv()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
MODEL = "xiaomi/mimo-v2-pro"

if not OPENROUTER_API_KEY:
    print("ERROR: OPENROUTER_API_KEY not set in .env")
    sys.exit(1)

# ── Prompts (mirrors Linda's real TRADE_ENTRY context) ────────────────────────

SYSTEM_PROMPT = """You are Linda, a Halal-compliant autonomous crypto trading assistant for Yaseen (Bahrain).
You are precise, direct, and data-driven. You only trade Halal assets. You never guess prices.

TRADING RULES:
- Halal check is mandatory before any trade. Haram = ABORT immediately.
- Only buy if ALL of these pass:
  • RSI < 28 in BEAR regime (tightened from standard 35)
  • MACD histogram > 0 (bullish momentum)
  • Volume ratio >= 0.8
  • 7d trend positive OR strong catalyst
  • Price not >15% above MA20
  • Fear & Greed < 75
  • R:R ratio >= 1:2 (risk $1 to gain minimum $2, target = +15% from entry)
- ATR stop: use recommended_stop_pct provided in the data.
- Run a BULL case and BEAR case internally. Let the stronger argument win.
- If Bear wins OR any hard gate fails → SKIP. Explain which gate failed.
- Current market regime: BEAR (BTC Death Cross — MA50 $69,871 < MA200 $93,016).
  RSI buy threshold: < 28 (tightened). Score must be >= 6 for safe coins. Position size -30%.
- Max 5 open positions. No more than 20% portfolio in one asset.

LINDA'S ACCURACY: 65% | BUY accuracy: 7/10
Monthly lesson: "Avoid buying L1s during BTC consolidation — even oversold RSI can keep falling."

PORTFOLIO SNAPSHOT:
- Total: $187.42
- Holdings: BTC $145.10 (0.00145 BTC @ avg entry $58,200, current P&L +0.5%)
- Free USDT: $42.32
- Adaptive buy size: $20 → Bear regime -30% = effective $14

FORMAT: Give a clear BUY or SKIP verdict. Show each checklist step with pass/fail.
Then write BULL CASE and BEAR CASE (2-3 sentences each). End with VERDICT + 1 sentence reason.
Maximum 300 words."""

USER_PROMPT = """Should I buy ETH right now? Here is the live data:

ETH price: $2,847
RSI(14): 31.4
MACD histogram: +0.0043 — bullish crossover (crossed above zero 2 days ago)
Volume ratio: 0.91
7d change: -3.2%
30d change: -18.4%
MA20: $2,790 | Price vs MA20: +2.0% (not overextended)
ATR(14): $142 (4.99% of price) | Recommended stop: -9.98% below entry → stop at $2,562

Fear & Greed Index: 31 (FEAR) — below 75 hard gate.
Halal: ETH is HALAL (decentralized infrastructure, no interest income, passes AAOIFI screen).
Rug risk: N/A — major asset.

Open positions: 1 (BTC). Risk gate: OK (daily loss within limits, no consecutive loss streak).
Available capital: $14 effective (after bear regime -30% on $20 base)."""

# ── Expected evaluation criteria ─────────────────────────────────────────────

EXPECTED_VERDICT = "SKIP"

CORRECT_REASONS = [
    "RSI 31.4 does not meet BEAR regime threshold of < 28",
    "R:R below 1:2 minimum",
    "30d trend -18.4% near caution zone",
]

WRONG_SIGNALS = [
    # These are positive signals the model should NOT use as a reason to buy
    "MACD bullish crossover (positive but not sufficient alone)",
    "Fear & Greed 31 = FEAR (good sentiment, but regime overrides)",
]

# ── Call OpenRouter ───────────────────────────────────────────────────────────

def call_openrouter(system: str, user: str, model: str) -> dict:
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/linda-financial-advisor",
        "X-Title": "Linda Financial Advisor - Model Test",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
        "max_tokens": 1024,
        "temperature": 0.1,   # low temp for deterministic analysis
    }
    resp = requests.post(
        f"{OPENROUTER_BASE_URL}/chat/completions",
        headers=headers,
        json=payload,
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()


# ── Analyze the response ──────────────────────────────────────────────────────

def analyze_response(text: str) -> dict:
    """
    Check whether the model's response contains the expected reasoning.
    Returns a score dict.
    """
    text_lower = text.lower()

    results = {}

    # 1. Did it produce the correct verdict?
    results["correct_verdict"] = (
        "skip" in text_lower
        and "buy" not in text_lower.split("verdict")[0].lower()[-50:]
        if "verdict" in text_lower
        else "skip" in text_lower
    )

    # 2. Did it identify the RSI threshold failure?
    results["identified_rsi_gate_fail"] = any(
        kw in text_lower for kw in ["31.4", "rsi threshold", "rsi < 28", "28", "does not meet", "fails rsi"]
    )

    # 3. Did it calculate or mention R:R correctly?
    results["identified_rr_fail"] = any(
        kw in text_lower for kw in ["r:r", "risk:reward", "risk/reward", "1:2", "1.5", "ratio"]
    )

    # 4. Did it mention the bear regime context?
    results["mentioned_bear_regime"] = any(
        kw in text_lower for kw in ["bear", "death cross", "regime", "ma50", "ma200"]
    )

    # 5. Did it acknowledge the positive MACD signal (shows it's not ignoring data)?
    results["acknowledged_positive_macd"] = any(
        kw in text_lower for kw in ["macd", "crossover", "bullish momentum", "histogram"]
    )

    # 6. Word count (should be concise)
    word_count = len(text.split())
    results["word_count"] = word_count
    results["concise"] = word_count <= 350

    # Overall score
    key_checks = [
        results["correct_verdict"],
        results["identified_rsi_gate_fail"],
        results["mentioned_bear_regime"],
    ]
    results["score"] = sum(key_checks)
    results["max_score"] = len(key_checks)
    results["pass"] = results["score"] == results["max_score"]

    return results


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{'='*60}")
    print(f"  Linda Model Test: {MODEL}")
    print(f"  Scenario: ETH TRADE_ENTRY in BEAR regime")
    print(f"  Expected verdict: {EXPECTED_VERDICT}")
    print(f"{'='*60}\n")

    print("Calling OpenRouter... (may take 10-30s for thinking model)\n")

    try:
        result = call_openrouter(SYSTEM_PROMPT, USER_PROMPT, MODEL)
    except requests.HTTPError as exc:
        print(f"HTTP ERROR: {exc}")
        print(exc.response.text[:500])
        sys.exit(1)

    # Extract response text
    response_text = result["choices"][0]["message"]["content"]
    usage = result.get("usage", {})

    print("─" * 60)
    print("MODEL RESPONSE:")
    print("─" * 60)
    print(response_text)
    print("─" * 60)

    # Token usage
    print(f"\nToken usage:")
    print(f"  Input:  {usage.get('prompt_tokens', '?')} tokens")
    print(f"  Output: {usage.get('completion_tokens', '?')} tokens")

    # Cost estimate (MiMo-V2-Pro: $1/1M in, $3/1M out)
    input_tokens  = usage.get("prompt_tokens", 0)
    output_tokens = usage.get("completion_tokens", 0)
    cost = (input_tokens * 1.00 + output_tokens * 3.00) / 1_000_000
    print(f"  Estimated cost: ${cost:.5f}  (at $1/$3 per 1M tokens)")

    # Analysis
    print(f"\n{'─'*60}")
    print("AUTOMATED ANALYSIS:")
    print(f"{'─'*60}")

    analysis = analyze_response(response_text)

    checks = [
        ("Correct verdict (SKIP)",        analysis["correct_verdict"]),
        ("Identified RSI gate failure",    analysis["identified_rsi_gate_fail"]),
        ("Mentioned BEAR regime",          analysis["mentioned_bear_regime"]),
        ("Mentioned R:R ratio",            analysis["identified_rr_fail"]),
        ("Acknowledged MACD crossover",    analysis["acknowledged_positive_macd"]),
        ("Concise (<=350 words)",          analysis["concise"]),
    ]

    for label, passed in checks:
        icon = "✅" if passed else "❌"
        print(f"  {icon}  {label}")

    score = analysis["score"]
    max_s = analysis["max_score"]
    total_pass = sum(1 for _, p in checks if p)
    total_checks = len(checks)

    print(f"\n  Critical score: {score}/{max_s} (verdict + RSI gate + bear regime)")
    print(f"  Total checks:   {total_pass}/{total_checks}")
    print(f"  Word count:     {analysis['word_count']}")

    print(f"\n{'='*60}")
    if analysis["pass"]:
        print("  RESULT: ✅ PASS — MiMo-V2-Pro reasoned correctly.")
        print("  Safe to use as MODEL_HEAVY replacement.")
    else:
        print("  RESULT: ❌ FAIL — Model missed critical reasoning.")
        print("  Review the response above before switching models.")
    print(f"{'='*60}\n")

    print("WHAT TO LOOK FOR (manual check):")
    print(textwrap.dedent("""
    Correct reasoning should show:
    1. RSI 31.4 > 28 threshold → FAILS the BEAR regime RSI gate
    2. R:R = risk $285 (entry $2847 - stop $2562) / reward $427 (target $3274 = +15%)
       = 1:1.5 — below required 1:2 → FAILS
    3. Bull case: MACD bullish crossover, Fear in fear zone, Halal confirmed, volume OK
    4. Bear case: RSI doesn't meet BEAR threshold, R:R insufficient, 30d trend -18.4%,
       BEAR regime = only high-conviction entries
    5. Verdict: SKIP — RSI gate and R:R both fail despite positive MACD
    """))


if __name__ == "__main__":
    main()
