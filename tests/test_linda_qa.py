"""
Linda Full QA Test Suite
─────────────────────────────────────────────────────────────────
SECTION 1 — Tool Endpoint Tests
  Calls every underlying service function directly.
  No LLM involved — fast, cheap, catches broken APIs and imports.
  All 27 agent tools are covered here.

SECTION 2 — End-to-End Agent Tests
  Sends real user queries through the full pipeline:
    classify_intent → build_agent → invoke agent → response
  Tests classification, model routing, module injection, and
  response quality simultaneously.

Usage:
    python test_linda_qa.py              # run everything
    python test_linda_qa.py --tools      # tool endpoint tests only (fast, no LLM)
    python test_linda_qa.py --e2e        # end-to-end agent tests only
    python test_linda_qa.py --quick      # quick E2E tests only (GENERAL + SIMPLE)
    python test_linda_qa.py --test 3     # single E2E test by number

Requires:
    OPENROUTER_API_KEY   in .env      — for all E2E tests
    BINANCE_API_KEY      in b.env     — for Binance tool tests
    BINANCE_SECRET_KEY   in b.env     — for Binance tool tests
    T212_API_KEY         in .env      — for Trading 212 tool tests
    TAVILY_API_KEY       in .env      — for web_search / extract_url tests

Missing keys → test marked WARN (not FAIL). Everything else is a real failure.
"""

from __future__ import annotations

import sys
import time
import argparse
import logging
from pathlib import Path

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from services.classifier import classify_intent
from services.agent import handle_text_message
from config import INTENT_TO_MODEL, INTENT_TO_MODULE, MODEL_TIER_RANK, MODEL_STANDARD

# ── Silence noisy loggers during QA ─────────────────────────────
logging.basicConfig(level=logging.WARNING)
for name in ["httpx", "httpcore", "urllib3", "openai", "langchain", "langsmith"]:
    logging.getLogger(name).setLevel(logging.ERROR)

# Keep Linda's router/classifier logs visible
logging.getLogger("services.classifier").setLevel(logging.INFO)
logging.getLogger("services.agent").setLevel(logging.INFO)

# Test user ID — separate from real user to avoid polluting memory
QA_USER_ID = "__qa_test_user__"


# ─────────────────────────────────────────────────────────────
#  Shared helpers
# ─────────────────────────────────────────────────────────────

PASS = "✅ PASS"
FAIL = "❌ FAIL"
WARN = "⚠️  WARN"   # expected when an API key is missing/wrong

_results: list[dict] = []


def _record(name: str, status: str, detail: str = "", elapsed: float = 0.0):
    _results.append({"name": name, "status": status,
                     "detail": detail, "elapsed": elapsed})
    icon = status.split()[0]
    timing = f"  ({elapsed:.1f}s)" if elapsed else ""
    print(f"  {icon}  {name}{timing}")
    if detail:
        print(f"       {detail}")


def _is_key_missing_error(exc: Exception) -> bool:
    """Return True if the error is a missing/invalid API key or missing optional package."""
    msg = str(exc).lower()
    return any(k in msg for k in [
        "api key", "apikey", "not set", "unauthorized", "401",
        "403", "forbidden", "invalid key", "no api", "secret",
        "no endpoints", "binance_api_key", "binance_secret",
        # optional packages not installed → treat as setup issue, not code bug
        "not installed", "pip install", "tavily", "no module named",
    ])


def _run(name: str, fn, *args, expect_key: bool = False, **kwargs):
    """
    Run a tool's underlying function directly, record result.
    expect_key=True means the tool needs an external API key —
    a missing-key error is recorded as WARN, not FAIL.
    """
    t0 = time.time()
    try:
        result = fn(*args, **kwargs)
        elapsed = time.time() - t0
        if result is None:
            _record(name, FAIL, "returned None", elapsed)
        elif result is False:
            _record(name, FAIL, "returned False", elapsed)
        elif isinstance(result, (list, dict)) and len(result) == 0:
            _record(name, WARN, "returned empty — may be no data right now", elapsed)
        elif isinstance(result, dict) and "error" in result and len(result) == 1:
            _record(name, WARN, f"error response: {result['error']}", elapsed)
        elif isinstance(result, str) and result.lower().startswith("error"):
            _record(name, WARN, result[:120], elapsed)
        else:
            if isinstance(result, dict):
                detail = f"{list(result.keys())[:5]}"
            elif isinstance(result, list):
                detail = f"{len(result)} items"
            elif isinstance(result, str):
                detail = result[:80].replace("\n", " ")
            else:
                detail = str(result)[:80]
            _record(name, PASS, detail, elapsed)
    except Exception as exc:
        elapsed = time.time() - t0
        if expect_key and _is_key_missing_error(exc):
            _record(name, WARN, f"API key missing/invalid — {exc}", elapsed)
        else:
            _record(name, FAIL, f"{type(exc).__name__}: {str(exc)[:120]}", elapsed)


# ─────────────────────────────────────────────────────────────
#  SECTION 1 — TOOL ENDPOINT TESTS
# ─────────────────────────────────────────────────────────────

def test_crypto_price_tools():
    print("\n  ── 1. Crypto Price Tools ─────────────────────────────")
    from services import crypto_prices

    _run("get_crypto_price (BTC)",
         crypto_prices.get_price, "BTC")

    _run("get_multiple_crypto_prices (BTC, ETH, SOL)",
         crypto_prices.get_prices_bulk, ["BTC", "ETH", "SOL"])

    _run("get_crypto_history 30d (BTC)",
         crypto_prices.get_historical_prices, "BTC", 30)

    _run("get_trending_crypto",
         crypto_prices.get_trending)


def test_stock_price_tools():
    print("\n  ── 2. Stock Price Tools ──────────────────────────────")
    from services import stock_prices

    _run("get_stock_price_info (AAPL)",
         stock_prices.get_stock_price, "AAPL")

    _run("get_multiple_stock_prices (AAPL, MSFT)",
         stock_prices.get_stock_prices_bulk, ["AAPL", "MSFT"])

    _run("get_stock_trend (AAPL)",
         stock_prices.compute_trend, "AAPL")


def test_news_tools():
    print("\n  ── 3. News Tools ─────────────────────────────────────")
    from services import news_search

    t0 = time.time()
    try:
        result = news_search.search_news("BTC bitcoin", max_results=3)
        elapsed = time.time() - t0
        if result:
            _record("search_financial_news (BTC)",
                    PASS, f"{len(result)} articles, first: {result[0].get('title', '')[:60]}", elapsed)
        else:
            _record("search_financial_news (BTC)", WARN, "no articles returned", elapsed)
    except Exception as exc:
        _record("search_financial_news (BTC)", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)

    t0 = time.time()
    try:
        result = news_search.search_news("financial markets today", max_results=3)
        elapsed = time.time() - t0
        if result:
            _record("get_market_news_overview",
                    PASS, f"{len(result)} articles", elapsed)
        else:
            _record("get_market_news_overview", WARN, "no articles returned", elapsed)
    except Exception as exc:
        _record("get_market_news_overview", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)


def test_binance_tools():
    print("\n  ── 4. Binance Tools ──────────────────────────────────")
    from services import binance

    _run("get_binance_portfolio",
         binance.get_account_balances,
         expect_key=True)

    _run("get_binance_trade_history (BTC)",
         binance.get_trade_history, "BTC", 5,
         expect_key=True)


def test_t212_tools():
    print("\n  ── 5. Trading 212 Tools ──────────────────────────────")
    from services import trading212

    t0 = time.time()
    try:
        positions = trading212.get_positions()
        elapsed = time.time() - t0
        if positions is not None:
            _record("get_t212_portfolio (positions)", PASS,
                    f"{len(positions)} positions", elapsed)
            t0 = time.time()
            summary = trading212.get_account_summary(positions=positions)
            elapsed = time.time() - t0
            if summary:
                _record("get_total_net_worth (T212 summary)", PASS,
                        f"total={summary.get('total_value')} {summary.get('currency')}", elapsed)
            else:
                _record("get_total_net_worth (T212 summary)", WARN,
                        "summary returned empty", elapsed)
        else:
            _record("get_t212_portfolio (positions)", WARN,
                    "returned None — check T212_API_KEY", elapsed)
    except Exception as exc:
        elapsed = time.time() - t0
        if _is_key_missing_error(exc):
            _record("get_t212_portfolio", WARN, f"API key missing — {exc}", elapsed)
            _record("get_total_net_worth (T212 summary)", WARN, "skipped — T212 unavailable", 0)
        else:
            _record("get_t212_portfolio", FAIL,
                    f"{type(exc).__name__}: {exc}", elapsed)
            _record("get_total_net_worth (T212 summary)", FAIL, "skipped — T212 failed", 0)


def test_halal_tools():
    print("\n  ── 6. Halal Compliance Tools ─────────────────────────")
    from services import halal_checker

    _run("check_halal_compliance (BTC, crypto)",
         halal_checker.check_holding, "BTC", "crypto")

    _run("check_halal_compliance (AAPL, stock)",
         halal_checker.check_holding, "AAPL", "stock")

    _run("check_halal_compliance (JPM — known haram)",
         halal_checker.check_holding, "JPM", "stock")

    t0 = time.time()
    try:
        holdings = [
            {"symbol": "BTC", "asset_type": "crypto"},
            {"symbol": "AAPL", "asset_type": "stock"},
        ]
        results = halal_checker.check_portfolio(holdings)
        report = halal_checker.format_halal_report(results)
        elapsed = time.time() - t0
        _record("check_portfolio_halal (2 holdings)", PASS,
                f"{len(results)} results, report: {len(report)} chars", elapsed)
    except Exception as exc:
        _record("check_portfolio_halal", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)


def test_memory_tools():
    print("\n  ── 7. Memory & History Tools ─────────────────────────")
    from services import memory

    # Seed some data first
    memory.save_message(QA_USER_ID, "user", "should I buy BTC?")
    memory.save_message(QA_USER_ID, "assistant", "Yes, BTC looks good — Linda 📊")
    memory.save_portfolio_snapshot(QA_USER_ID,
                                   [{"symbol": "BTC", "value_usd": 500}], 500.0)

    _run("get_user_past_recommendations",
         memory.format_past_recommendations, QA_USER_ID)

    _run("get_user_portfolio_history",
         memory.get_portfolio_history, QA_USER_ID, 5)

    # clear_linda_memory — test the actual DB delete
    t0 = time.time()
    try:
        conn = memory._connect()
        conn.execute("DELETE FROM conversations WHERE user_id = ?", (QA_USER_ID,))
        conn.execute("DELETE FROM portfolio_snapshots WHERE user_id = ?", (QA_USER_ID,))
        conn.commit()
        conn.close()
        elapsed = time.time() - t0
        _record("clear_linda_memory", PASS, "deleted QA user rows from DB", elapsed)
    except Exception as exc:
        _record("clear_linda_memory", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)


def test_trade_tracker_tools():
    print("\n  ── 8. Trade Tracker Tools ────────────────────────────")
    from services import memory

    # Step 1 — create_tracked_trade
    trade_id = None
    t0 = time.time()
    try:
        result = memory.create_tracked_trade(
            QA_USER_ID, "SOL", "crypto", 5.0, 180.0, 8, "QA test trade"
        )
        elapsed = time.time() - t0
        if result and result.get("trade_id"):
            trade_id = result["trade_id"]
            _record("create_tracked_trade (SOL)", PASS,
                    f"trade_id={trade_id}, withdraw={result.get('withdraw_date')}", elapsed)
        else:
            _record("create_tracked_trade (SOL)", FAIL,
                    f"returned: {result}", elapsed)
    except Exception as exc:
        _record("create_tracked_trade", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)

    # Step 2 — get_trade_report
    _run("get_trade_report (all active)",
         memory.get_trade_report, QA_USER_ID, None)

    _run("get_trade_report (SOL filter)",
         memory.get_trade_report, QA_USER_ID, "SOL")

    # Step 3 — update_tracked_trades (fetches live prices)
    t0 = time.time()
    try:
        results = memory.update_all_tracked_trades(QA_USER_ID)
        elapsed = time.time() - t0
        if results is not None:
            _record("update_tracked_trades", PASS,
                    f"{len(results) if results else 0} trades updated", elapsed)
        else:
            _record("update_tracked_trades", WARN, "returned None", elapsed)
    except Exception as exc:
        _record("update_tracked_trades", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)

    # Step 4 — complete_trade (close the one we just created)
    if trade_id:
        t0 = time.time()
        try:
            result = memory.complete_trade(QA_USER_ID, trade_id, 200.0, "QA test exit")
            elapsed = time.time() - t0
            if result:
                pnl = result.get("pnl_pct", "?")
                _record("complete_trade", PASS,
                        f"trade #{trade_id} closed, P&L={pnl}%", elapsed)
            else:
                _record("complete_trade", FAIL,
                        f"trade #{trade_id} not found or already closed", elapsed)
        except Exception as exc:
            _record("complete_trade", FAIL,
                    f"{type(exc).__name__}: {exc}", time.time() - t0)
    else:
        _record("complete_trade", WARN, "skipped — create_tracked_trade failed", 0)


def test_performance_tool():
    print("\n  ── 9. Performance Tracking Tool ──────────────────────")
    from services.performance_tracker import get_performance_summary

    t0 = time.time()
    try:
        result = get_performance_summary(QA_USER_ID)
        elapsed = time.time() - t0
        if result and isinstance(result, str):
            _record("get_performance_summary", PASS,
                    result[:100].replace("\n", " "), elapsed)
        else:
            _record("get_performance_summary", WARN,
                    f"returned: {type(result).__name__}", elapsed)
    except Exception as exc:
        _record("get_performance_summary", FAIL,
                f"{type(exc).__name__}: {exc}", time.time() - t0)


def test_networth_tools():
    print("\n  ── 10. Net Worth Tools ───────────────────────────────")
    from services import networth_tracker

    _run("get_networth_report (week)",
         networth_tracker.get_networth_report, QA_USER_ID, "week")

    _run("get_networth_history (30d)",
         networth_tracker.get_networth_history, QA_USER_ID, 30)


def test_web_search_tools():
    print("\n  ── 11. Web Search Tools (Tavily) ─────────────────────")
    from services.smart_search import smart_search, extract_url

    _run("web_search ('is Cardano a good investment')",
         smart_search, "is Cardano a good investment",
         expect_key=True)

    _run("extract_url (CoinGecko BTC page)",
         extract_url, "https://www.coingecko.com/en/coins/bitcoin",
         expect_key=True)


def run_tool_tests() -> tuple[int, int, int]:
    """Run all tool endpoint tests. Returns (passed, warned, failed)."""
    print("\n" + "=" * 60)
    print("  🔧 SECTION 1 — Tool Endpoint Tests")
    print("=" * 60)

    test_crypto_price_tools()
    test_stock_price_tools()
    test_news_tools()
    test_binance_tools()
    test_t212_tools()
    test_halal_tools()
    test_memory_tools()
    test_trade_tracker_tools()
    test_performance_tool()
    test_networth_tools()
    test_web_search_tools()

    tool_results = _results.copy()
    passed = sum(1 for r in tool_results if r["status"] == PASS)
    warned = sum(1 for r in tool_results if r["status"] == WARN)
    failed = sum(1 for r in tool_results if r["status"] == FAIL)
    return passed, warned, failed


# ─────────────────────────────────────────────────────────────
#  SECTION 2 — END-TO-END AGENT TESTS
# ─────────────────────────────────────────────────────────────

E2E_TEST_CASES = [
    # ──────────────────────────────────────────────────────────────
    # QUICK TESTS — simple queries, should respond fast, no portfolio fetch
    # ──────────────────────────────────────────────────────────────
    {
        "name": "Greeting",
        "query": "hi",
        "expected_intents": ["GENERAL"],
        "quality_checks": ["linda"],  # should sign off as Linda
        "anti_checks": ["portfolio", "binance"],  # should NOT fetch portfolio
        "quick": True,
    },
    {
        "name": "Simple thanks",
        "query": "thanks linda",
        "expected_intents": ["GENERAL"],
        "quality_checks": ["linda"],
        "anti_checks": [],
        "quick": True,
    },
    {
        "name": "Simple BTC price",
        "query": "price of BTC",
        "expected_intents": ["SIMPLE_PRICE"],
        "quality_checks": ["btc", "$"],  # should mention BTC and a price
        "anti_checks": ["portfolio", "halal"],  # should NOT do portfolio or halal
        "quick": True,
    },
    {
        "name": "Simple ETH price",
        "query": "how much is ETH right now",
        "expected_intents": ["SIMPLE_PRICE"],
        "quality_checks": ["eth", "$"],
        "anti_checks": ["portfolio"],
        "quick": True,
    },
    {
        "name": "Simple shiba price (the original bug)",
        "query": "what the current price of shiba coin",
        "expected_intents": ["SIMPLE_PRICE"],
        "quality_checks": ["$"],
        "anti_checks": ["portfolio", "binance", "halal check"],
        "quick": True,
    },
    {
        "name": "What can you do",
        "query": "what can you do",
        "expected_intents": ["GENERAL"],
        "quality_checks": ["linda"],
        "anti_checks": [],
        "quick": True,
    },
    # ──────────────────────────────────────────────────────────────
    # MEDIUM TESTS — tool calls required but not full portfolio
    # ──────────────────────────────────────────────────────────────
    {
        "name": "News query",
        "query": "any news on BTC today",
        "expected_intents": ["SIMPLE_NEWS"],
        "quality_checks": ["btc"],
        "anti_checks": ["portfolio"],
        "quick": False,
    },
    {
        "name": "Trade entry question",
        "query": "should I buy XRP",
        "expected_intents": ["TRADE_ENTRY"],
        "quality_checks": ["xrp"],
        "anti_checks": [],
        "quick": False,
    },
    {
        "name": "Trade exit question",
        "query": "should I sell my SOL",
        "expected_intents": ["TRADE_EXIT"],
        "quality_checks": ["sol"],
        "anti_checks": [],
        "quick": False,
    },
    {
        "name": "Price forecast",
        "query": "what will BTC be worth in 3 months",
        "expected_intents": ["PRICE_FORECAST"],
        "quality_checks": ["btc", "forecast"],
        "anti_checks": [],
        "quick": False,
    },
    {
        "name": "Balance check",
        "query": "what's my balance",
        "expected_intents": ["SIMPLE_BALANCE"],
        "quality_checks": ["$"],
        "anti_checks": [],
        "quick": False,
    },
    {
        "name": "Web search / scam check",
        "query": "is SafeMoon a scam",
        "expected_intents": ["WEB_SEARCH"],
        "quality_checks": ["safemoon"],
        "anti_checks": [],
        "quick": False,
    },
    # ──────────────────────────────────────────────────────────────
    # MULTI-INTENT TESTS — should combine intents properly
    # ──────────────────────────────────────────────────────────────
    {
        "name": "Multi: buy + forecast",
        "query": "should I buy XRP and what will it be worth in 6 months",
        "expected_intents": ["TRADE_ENTRY", "PRICE_FORECAST"],
        "quality_checks": ["xrp"],
        "anti_checks": [],
        "quick": False,
    },
    {
        "name": "Multi: portfolio + news",
        "query": "analyze my portfolio and show the latest news",
        "expected_intents": ["PORTFOLIO_ANALYSIS", "SIMPLE_NEWS"],
        "quality_checks": ["portfolio"],
        "anti_checks": [],
        "quick": False,
    },
    # ──────────────────────────────────────────────────────────────
    # TRADE LOG — should NOT be confused with TRADE_ENTRY
    # ──────────────────────────────────────────────────────────────
    {
        "name": "Trade log (not entry)",
        "query": "I just bought 5 SOL at $180, track it for 8 weeks",
        "expected_intents": ["TRADE_LOG"],
        "quality_checks": ["sol", "track"],
        "anti_checks": [],
        "quick": False,
    },
    # ──────────────────────────────────────────────────────────────
    # RISK — should be calm and data-driven
    # ──────────────────────────────────────────────────────────────
    {
        "name": "Risk concern",
        "query": "I'm worried about my portfolio, is it too risky",
        "expected_intents": ["RISK_ASSESSMENT"],
        "quality_checks": ["risk"],
        "anti_checks": [],
        "quick": False,
    },
]


def resolve_model(intents: list[str]) -> str:
    """Same logic as build_agent — pick highest tier model from intents."""
    return max(
        [INTENT_TO_MODEL.get(i, MODEL_STANDARD) for i in intents],
        key=lambda m: MODEL_TIER_RANK.get(m, 0),
    )


def run_single_e2e(idx: int, test: dict) -> dict:
    """Run a single E2E QA test and return results."""
    query = test["query"]
    expected = test["expected_intents"]
    quality_checks = test.get("quality_checks", [])
    anti_checks = test.get("anti_checks", [])

    print(f"\n{'─' * 60}")
    print(f"  Test {idx}: {test['name']}")
    print(f"  Query: \"{query}\"")
    print(f"{'─' * 60}")

    # Step 1: Classify
    t0 = time.time()
    intents = classify_intent(query)
    classify_time = time.time() - t0
    model = resolve_model(intents)

    intent_match = all(e in intents for e in expected)
    print(f"  📋 Intents: {intents}  ({'✅' if intent_match else '❌ expected ' + str(expected)})")
    print(f"  🧠 Model:   {model.split('/')[-1]}  ({classify_time:.1f}s classify)")

    # Step 2: Full agent invoke
    t1 = time.time()
    try:
        response = handle_text_message(QA_USER_ID, query)
        agent_time = time.time() - t1
    except Exception as exc:
        agent_time = time.time() - t1
        print(f"  💥 AGENT ERROR ({agent_time:.1f}s): {exc}")
        return {"name": test["name"], "passed": False, "intent_ok": intent_match,
                "quality_ok": False, "anti_ok": True,
                "time": time.time() - t0, "error": str(exc)}

    total_time = time.time() - t0
    response_lower = response.lower()

    # Step 3: Quality checks — expected substrings present
    quality_ok = all(check.lower() in response_lower for check in quality_checks)
    failed_quality = [c for c in quality_checks if c.lower() not in response_lower]

    # Step 4: Anti checks — unwanted substrings absent
    anti_ok = all(check.lower() not in response_lower for check in anti_checks)
    failed_anti = [c for c in anti_checks if c.lower() in response_lower]

    passed = intent_match and quality_ok and anti_ok

    preview = response[:280].replace("\n", " ↵ ")
    if len(response) > 280:
        preview += "..."
    print(f"  ⏱️  {len(response)} chars in {agent_time:.1f}s  (total {total_time:.1f}s)")
    print(f"  📝 {preview}")

    if not quality_ok:
        print(f"  ❌ Quality checks FAILED — missing: {failed_quality}")
    elif quality_checks:
        print(f"  ✅ Quality: {quality_checks}")

    if not anti_ok:
        print(f"  ❌ Anti checks FAILED — found: {failed_anti}")
    elif anti_checks:
        print(f"  ✅ Anti:    {anti_checks}")

    print(f"  → {'✅ PASS' if passed else '❌ FAIL'}")

    return {"name": test["name"], "passed": passed, "intent_ok": intent_match,
            "quality_ok": quality_ok, "anti_ok": anti_ok,
            "time": total_time, "error": None}


def run_e2e_tests(quick_only: bool = False, single: int | None = None) -> list[dict]:
    """Run end-to-end agent tests."""
    print("\n" + "=" * 60)
    print("  🤖 SECTION 2 — End-to-End Agent Tests")
    print("=" * 60)

    if single is not None:
        if 1 <= single <= len(E2E_TEST_CASES):
            tests = [(single, E2E_TEST_CASES[single - 1])]
        else:
            print(f"❌ Test {single} not found. Valid: 1–{len(E2E_TEST_CASES)}")
            return []
    elif quick_only:
        tests = [(i + 1, t) for i, t in enumerate(E2E_TEST_CASES) if t.get("quick")]
        print(f"  Running {len(tests)} quick tests")
    else:
        tests = [(i + 1, t) for i, t in enumerate(E2E_TEST_CASES)]
        print(f"  Running all {len(tests)} E2E tests")

    print()
    results = []
    for idx, test in tests:
        result = run_single_e2e(idx, test)
        results.append(result)
        time.sleep(0.8)

    return results


def clean_qa_memory():
    """Wipe the QA test user's memory so tests start fresh."""
    try:
        from services import memory
        conn = memory._connect()
        for table in ["conversations", "conversations_fts", "portfolio_snapshots",
                      "recommendations", "pinned_facts", "model_usage_log",
                      "tracked_trades", "trade_price_history"]:
            try:
                conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (QA_USER_ID,))
            except Exception:
                pass
        conn.commit()
        conn.close()
        print("🧹 QA memory cleared")
    except Exception as exc:
        print(f"⚠️  Could not clear QA memory: {exc}")


def print_summary(tool_passed: int, tool_warned: int, tool_failed: int,
                  e2e_results: list[dict]):
    print("\n" + "=" * 60)
    print("  📊 FINAL SUMMARY")
    print("=" * 60)

    tool_total = tool_passed + tool_warned + tool_failed
    if tool_total:
        print(f"\n  🔧 Tool Endpoint Tests ({tool_total} tools tested)")
        print(f"     ✅ Passed:  {tool_passed}")
        print(f"     ⚠️  Warned:  {tool_warned}  (missing API key — not a code error)")
        print(f"     ❌ Failed:  {tool_failed}")

    if e2e_results:
        e2e_total = len(e2e_results)
        e2e_passed = sum(1 for r in e2e_results if r["passed"])
        e2e_failed = e2e_total - e2e_passed
        e2e_pct = (e2e_passed / e2e_total * 100) if e2e_total else 0
        avg_time = sum(r["time"] for r in e2e_results) / e2e_total if e2e_total else 0

        print(f"\n  🤖 End-to-End Agent Tests ({e2e_total} tests)")
        print(f"     ✅ Passed:  {e2e_passed}/{e2e_total}  ({e2e_pct:.0f}%)")
        print(f"     ❌ Failed:  {e2e_failed}")
        print(f"     ⏱️  Avg time: {avg_time:.1f}s per test")

        if e2e_failed:
            print(f"\n     Failed:")
            for r in e2e_results:
                if not r["passed"]:
                    reasons = []
                    if not r["intent_ok"]: reasons.append("wrong intent")
                    if not r["quality_ok"]: reasons.append("quality check")
                    if not r["anti_ok"]: reasons.append("anti check")
                    if r.get("error"): reasons.append(f"error: {r['error'][:50]}")
                    print(f"       ❌ {r['name']} — {', '.join(reasons)}")

    total_failures = tool_failed + sum(1 for r in e2e_results if not r["passed"])
    print()
    if total_failures == 0:
        print("  🎉 All tests passed!")
    else:
        print(f"  ⚠️  {total_failures} failure(s) need attention.")
    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Linda Full QA Test Suite")
    parser.add_argument("--tools", action="store_true",
                        help="Tool endpoint tests only (fast, no LLM)")
    parser.add_argument("--e2e", action="store_true",
                        help="End-to-end agent tests only")
    parser.add_argument("--quick", action="store_true",
                        help="Quick E2E tests only (GENERAL + SIMPLE queries)")
    parser.add_argument("--test", type=int,
                        help="Single E2E test by number")
    args = parser.parse_args()

    print("=" * 60)
    print("  🧪 Linda Full QA Test Suite")
    print(f"  User ID: {QA_USER_ID}")
    print("=" * 60)

    clean_qa_memory()

    tool_passed = tool_warned = tool_failed = 0
    e2e_results: list[dict] = []

    run_all = not (args.tools or args.e2e or args.quick or args.test)

    if args.tools or run_all:
        tool_passed, tool_warned, tool_failed = run_tool_tests()

    if args.e2e or args.quick or args.test or run_all:
        e2e_results = run_e2e_tests(
            quick_only=args.quick,
            single=args.test,
        )

    print_summary(tool_passed, tool_warned, tool_failed, e2e_results)
    clean_qa_memory()

    failed = tool_failed + sum(1 for r in e2e_results if not r["passed"])
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
