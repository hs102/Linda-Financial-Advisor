"""
Linda Classifier Sanity Test
─────────────────────────────
Sends a variety of user queries through the AI intent classifier
and verifies the results make sense.

Usage:
    python test_classifier.py

Requires OPENROUTER_API_KEY in .env (uses Flash Lite for classification).
"""

import sys
import time
from pathlib import Path

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from services.classifier import classify_intent, ALL_INTENTS
from config import INTENT_TO_MODEL, INTENT_TO_MODULE, MODEL_TIER_RANK, MODEL_STANDARD

# ── Test cases ────────────────────────────────────────────────────
# (query, list_of_expected_intents)
# The test passes if ALL expected intents appear in the classifier output.
TEST_CASES = [
    # ── SIMPLE_PRICE ─────────────────────────────────────────────
    ("price of BTC",                          ["SIMPLE_PRICE"]),
    ("what's the current price of shiba",     ["SIMPLE_PRICE"]),
    ("how much is ETH",                       ["SIMPLE_PRICE"]),
    ("what's XRP at",                         ["SIMPLE_PRICE"]),
    ("price of SOL",                          ["SIMPLE_PRICE"]),

    # ── SIMPLE_BALANCE ───────────────────────────────────────────
    ("what's my balance",                     ["SIMPLE_BALANCE"]),
    ("how much do I have",                    ["SIMPLE_BALANCE"]),
    ("show binance balance",                  ["SIMPLE_BALANCE"]),

    # ── SIMPLE_NEWS ──────────────────────────────────────────────
    ("any news on ETH",                       ["SIMPLE_NEWS"]),
    ("what's happening in crypto",            ["SIMPLE_NEWS"]),
    ("latest BTC news",                       ["SIMPLE_NEWS"]),

    # ── PORTFOLIO_ANALYSIS ───────────────────────────────────────
    ("analyze my portfolio",                  ["PORTFOLIO_ANALYSIS"]),
    ("what should I do",                      ["PORTFOLIO_ANALYSIS"]),
    ("full overview",                         ["PORTFOLIO_ANALYSIS"]),
    ("review everything",                     ["PORTFOLIO_ANALYSIS"]),

    # ── TRADE_ENTRY ──────────────────────────────────────────────
    ("should I buy XRP",                      ["TRADE_ENTRY"]),
    ("good time to get SOL",                  ["TRADE_ENTRY"]),
    ("is BTC a buy right now",               ["TRADE_ENTRY"]),

    # ── TRADE_EXIT ───────────────────────────────────────────────
    ("should I sell my BTC",                  ["TRADE_EXIT"]),
    ("take profit on SOL",                    ["TRADE_EXIT"]),
    ("when to exit XRP",                      ["TRADE_EXIT"]),

    # ── TRADE_TRACKER ────────────────────────────────────────────
    ("how is my XRP trade doing",             ["TRADE_TRACKER"]),
    ("update on my tracked trades",           ["TRADE_TRACKER"]),
    ("trade report",                          ["TRADE_TRACKER"]),

    # ── TRADE_LOG (creating a NEW tracked trade) ─────────────────
    ("I just bought 10 XRP track it",         ["TRADE_LOG"]),
    ("log this trade for 8 weeks",            ["TRADE_LOG"]),
    ("I purchased SOL add to tracker",        ["TRADE_LOG"]),
    ("just bought BTC track for 4 weeks",     ["TRADE_LOG"]),

    # ── RISK_ASSESSMENT ──────────────────────────────────────────
    ("is my portfolio risky",                 ["RISK_ASSESSMENT"]),
    ("am I too exposed",                      ["RISK_ASSESSMENT"]),
    ("should I be worried",                   ["RISK_ASSESSMENT"]),

    # ── WEB_SEARCH ───────────────────────────────────────────────
    ("is this coin a scam",                   ["WEB_SEARCH"]),
    ("look into this project",                ["WEB_SEARCH"]),
    ("research Cardano for me",               ["WEB_SEARCH"]),

    # ── PRICE_FORECAST ───────────────────────────────────────────
    ("what will BTC be worth in 3 months",    ["PRICE_FORECAST"]),
    ("forecast my portfolio in 8 weeks",      ["PRICE_FORECAST"]),
    ("where do you see SOL in 6 months",      ["PRICE_FORECAST"]),
    ("price prediction for ETH end of year",  ["PRICE_FORECAST"]),

    # ── GENERAL ──────────────────────────────────────────────────
    ("hi",                                    ["GENERAL"]),
    ("thanks",                                ["GENERAL"]),
    ("ok",                                    ["GENERAL"]),
    ("what can you do",                       ["GENERAL"]),
    ("tell me about halal investing",         ["GENERAL"]),

    # ── MULTI-INTENT CASES ───────────────────────────────────────
    ("should I buy XRP and what will it be worth in 6 months",
                                              ["TRADE_ENTRY", "PRICE_FORECAST"]),
    ("analyze my portfolio and show the latest news",
                                              ["PORTFOLIO_ANALYSIS", "SIMPLE_NEWS"]),
]


def resolve_model_and_modules(intents: list[str]) -> tuple[str, list[str]]:
    """Given a list of intents, resolve the model tier and modules — same logic as build_agent."""
    selected_model = max(
        [INTENT_TO_MODEL.get(i, MODEL_STANDARD) for i in intents],
        key=lambda m: MODEL_TIER_RANK.get(m, 0),
    )
    seen: set[str] = set()
    modules: list[str] = []
    for intent in intents:
        mod = INTENT_TO_MODULE.get(intent)
        if mod and mod not in seen:
            modules.append(mod)
            seen.add(mod)
    return selected_model, modules


def run_tests():
    """Run all test cases and print results."""
    passed = 0
    failed = 0
    errors = []

    print("=" * 70)
    print("  Linda Classifier Sanity Test")
    print("=" * 70)
    print()

    for query, expected in TEST_CASES:
        try:
            result = classify_intent(query)
            match = all(e in result for e in expected)
            model, modules = resolve_model_and_modules(result)
            status = "✅" if match else "❌"

            if match:
                passed += 1
            else:
                failed += 1
                errors.append((query, expected, result))

            print(f"  {status}  \"{query}\"")
            print(f"      → intents: {result}  |  model: {model.split('/')[-1]}  |  modules: {modules or 'None'}")
            if not match:
                print(f"      ⚠  EXPECTED: {expected}")
            print()

            # Small delay to avoid hitting rate limits on the classifier LLM
            time.sleep(0.3)

        except Exception as exc:
            failed += 1
            errors.append((query, expected, f"ERROR: {exc}"))
            print(f"  💥  \"{query}\"")
            print(f"      → ERROR: {exc}")
            print()

    # ── Summary ──────────────────────────────────────────────────
    print("=" * 70)
    total = passed + failed
    pct = (passed / total * 100) if total else 0
    print(f"  Results: {passed}/{total} passed ({pct:.0f}%)")
    print(f"  ✅ Passed: {passed}   ❌ Failed: {failed}")

    if errors:
        print()
        print("  Failed cases:")
        for q, exp, got in errors:
            print(f"    • \"{q}\"  expected {exp}  got {got}")

    print("=" * 70)
    return failed == 0


if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
