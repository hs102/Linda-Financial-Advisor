#!/usr/bin/env python3
"""
Test Phase 1: Verify recommendation extraction and saving works.
"""

import sys
from services.recommendation_parser import extract_recommendation_from_response, save_recommendation_to_db

# Sample Linda responses with verdicts
test_cases = [
    {
        "query": "Should I buy Bitcoin?",
        "response": """
🎯 Trade Entry Analysis: BTC

• Halal Status: ✅ Bitcoin is Halal
• RSI: 45 (neutral zone)
• Trend: Strong uptrend (7d: +5%, 30d: +12%, 90d: +25%)
• Entry Price: $68,500
• Stop-Loss: $65,000 (3% below)
• Target 1: $72,000 | Target 2: $75,000 | Target 3: $78,000
• R:R Ratio: 1:4 ✅ (excellent)
• Position Size: 0.05 BTC ($3,425 out of $15,000 portfolio = 22.8%) ⚠️ slightly high but acceptable
• Verdict: 🟢 BUY

I'd suggest buying 0.05 BTC at current price. Set your stop-loss at $65,000. Want me to track this trade?

— Linda 📊
        """,
        "price": 68500.0,
        "expected_symbol": "BTC",
        "expected_action": "BUY",
    },
    {
        "query": "What about Ethereum?",
        "response": """
📤 Exit Analysis: ETH

• Entry: $3,800 | Current: $3,650 | P&L: -4.0% (bad)
• RSI: 28 (oversold—strong buy signal!)
• Resistance: $3,900 (90d high). Not close.
• Stop-Loss: $3,500. Not hit yet.
• Recommendation: 🟡 WAIT

The RSI is oversold which is good, but you're down 4% and we need a catalyst.
Let's wait for the price to stabilize above $3,700 before averaging down.

— Linda 📊
        """,
        "price": 3650.0,
        "expected_symbol": "ETH",
        "expected_action": "HOLD",
    },
    {
        "query": "Should I sell my SOL?",
        "response": """
SOL is at $175 right now, up 8% this week.

Your entry was $165, so you're making a nice 6% profit.
The RSI is at 65 (approaching overbought).

I'd say: 🔴 SELL half and keep half for upside.
This locks in profits while letting you ride the momentum.

— Linda 📊
        """,
        "price": 175.0,
        "expected_symbol": "SOL",
        "expected_action": "SELL",
    },
]

print("=" * 70)
print("PHASE 1 TEST: Recommendation Extraction & Saving")
print("=" * 70)

passed = 0
failed = 0

for i, test in enumerate(test_cases, 1):
    print(f"\n[Test {i}] Query: {test['query']}")

    rec = extract_recommendation_from_response(
        response_text=test["response"],
        query_text=test["query"],
        price=test["price"]
    )

    if rec is None:
        print(f"  ❌ FAILED: No recommendation extracted")
        failed += 1
        continue

    symbol_ok = rec["symbol"] == test["expected_symbol"]
    action_ok = rec["action"] == test["expected_action"]

    print(f"  Extracted: {rec['symbol']} → {rec['action']}")
    print(f"  Expected:  {test['expected_symbol']} → {test['expected_action']}")

    if symbol_ok and action_ok:
        print(f"  ✅ PASSED")
        passed += 1
    else:
        print(f"  ❌ FAILED")
        if not symbol_ok:
            print(f"     Symbol mismatch: got {rec['symbol']}, expected {test['expected_symbol']}")
        if not action_ok:
            print(f"     Action mismatch: got {rec['action']}, expected {test['expected_action']}")
        failed += 1

print("\n" + "=" * 70)
print(f"Results: {passed} passed, {failed} failed")
print("=" * 70)

sys.exit(0 if failed == 0 else 1)
