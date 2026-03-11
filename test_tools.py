"""
Linda Tool Health Check
Run this script to verify all agent tools are working correctly.

Usage:
    venv\Scripts\python test_tools.py
"""

import os
import sys
import json
import time
from dotenv import load_dotenv

load_dotenv()

# ── Colour helpers ────────────────────────────────────────────
GREEN  = "\033[92m"
RED    = "\033[91m"
YELLOW = "\033[93m"
BLUE   = "\033[94m"
RESET  = "\033[0m"
BOLD   = "\033[1m"

def ok(msg):    print(f"  {GREEN}✅ PASS{RESET}  {msg}")
def fail(msg):  print(f"  {RED}❌ FAIL{RESET}  {msg}")
def warn(msg):  print(f"  {YELLOW}⚠️  WARN{RESET}  {msg}")
def header(msg):print(f"\n{BOLD}{BLUE}{'═'*55}{RESET}\n{BOLD}  {msg}{RESET}\n{'─'*55}")

results = {"passed": 0, "failed": 0, "warned": 0}

def run_test(name, fn):
    try:
        start = time.time()
        result = fn()
        elapsed = time.time() - start
        ok(f"{name}  ({elapsed:.1f}s)")
        if result:
            print(f"         {YELLOW}{str(result)[:120]}{RESET}")
        results["passed"] += 1
        return True
    except Exception as e:
        fail(f"{name}")
        print(f"         {RED}{type(e).__name__}: {str(e)[:150]}{RESET}")
        results["failed"] += 1
        return False


# ════════════════════════════════════════════════════════
#  1. Environment
# ════════════════════════════════════════════════════════
header("1. Environment Variables")

def test_gemini_key():
    key = os.getenv("GEMINI_API_KEY", "")
    assert key, "GEMINI_API_KEY not set"
    assert len(key) > 10, "GEMINI_API_KEY looks too short"
    return f"Key: {key[:20]}..."

def test_twilio_sid():
    sid = os.getenv("TWILIO_ACCOUNT_SID", "")
    assert sid, "TWILIO_ACCOUNT_SID not set"
    return f"SID: {sid[:15]}..."

def test_twilio_token():
    token = os.getenv("TWILIO_AUTH_TOKEN", "")
    assert token, "TWILIO_AUTH_TOKEN not set"
    assert not token.endswith("s") or len(token) != 33, "Token may have trailing 's' — check .env!"
    return f"Token length: {len(token)} chars"

run_test("GEMINI_API_KEY present",     test_gemini_key)
run_test("TWILIO_ACCOUNT_SID present", test_twilio_sid)
run_test("TWILIO_AUTH_TOKEN present",  test_twilio_token)


# ════════════════════════════════════════════════════════
#  2. Gemini AI
# ════════════════════════════════════════════════════════
header("2. Gemini AI")

def test_gemini_text():
    from google import genai
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents="Reply with exactly: LINDA_OK"
    )
    assert "LINDA_OK" in resp.text, f"Unexpected response: {resp.text}"
    return resp.text.strip()

run_test("Gemini text generation", test_gemini_text)


# ════════════════════════════════════════════════════════
#  3. Crypto Prices (CoinGecko)
#  NOTE: All assertions share a single bulk API call to
#        avoid CoinGecko free-tier rate limiting (10 rpm).
# ════════════════════════════════════════════════════════
header("3. Crypto Prices — CoinGecko")

# ── One bulk fetch, cached for all sub-tests ──────────
_bulk_cache = {}
def _load_bulk():
    if not _bulk_cache:
        from services.crypto_prices import get_prices_bulk
        rows = get_prices_bulk(["BTC", "ETH", "SOL", "BNB"])
        _bulk_cache.update({r["symbol"].upper(): r for r in rows})
    return _bulk_cache

def test_btc_price():
    data = _load_bulk().get("BTC")
    assert data and data["price"] > 0, "BTC not in bulk response"
    return f"BTC = ${data['price']:,.2f}  (24h: {data['change_24h_pct']:+.2f}%)"

def test_eth_price():
    data = _load_bulk().get("ETH")
    assert data and data["price"] > 0, "ETH not in bulk response"
    return f"ETH = ${data['price']:,.2f}"

def test_bulk_crypto():
    bulk = _load_bulk()
    assert len(bulk) >= 3, f"Expected ≥3 coins, got {len(bulk)}"
    return f"{len(bulk)} coins fetched: {', '.join(bulk.keys())}"

def test_crypto_history():
    from services.crypto_prices import get_historical_prices
    data = get_historical_prices("BTC", days=7)
    assert len(data) >= 6, f"Expected ~7 data points, got {len(data)}"
    return f"{len(data)} daily price points"

def test_trending():
    from services.crypto_prices import get_trending
    data = get_trending()
    assert len(data) > 0, "No trending coins returned"
    return f"Trending: {', '.join(c['symbol'] for c in data[:3])}"

run_test("BTC live price",       test_btc_price)   # uses cached bulk
run_test("ETH live price",       test_eth_price)   # uses cached bulk
run_test("Bulk crypto prices",   test_bulk_crypto) # uses cached bulk
time.sleep(1.2)   # small gap before history (separate endpoint)
run_test("BTC 7-day history",    test_crypto_history)
time.sleep(1.2)
run_test("Trending coins",       test_trending)


# ════════════════════════════════════════════════════════
#  4. Stock Prices (yfinance)
# ════════════════════════════════════════════════════════
header("4. Stock Prices — yfinance")

def test_aapl():
    from services.stock_prices import get_stock_price
    data = get_stock_price("AAPL")
    assert data and data["price"] > 0
    return f"AAPL = ${data['price']:,.2f}  Sector: {data.get('sector','?')}"

def test_msft():
    from services.stock_prices import get_stock_price
    data = get_stock_price("MSFT")
    assert data and data["price"] > 0
    return f"MSFT = ${data['price']:,.2f}"

def test_stock_trend():
    from services.stock_prices import compute_trend
    data = compute_trend("AAPL")
    assert "change_7d_pct" in data
    return f"AAPL 7d: {data.get('change_7d_pct','?')}%  30d: {data.get('change_30d_pct','?')}%"

def test_stock_history():
    from services.stock_prices import get_historical_data
    data = get_historical_data("MSFT", period="1mo")
    assert len(data) > 10
    return f"{len(data)} daily OHLCV bars"

run_test("AAPL live price",      test_aapl)
run_test("MSFT live price",      test_msft)
run_test("AAPL trend (7/30/90d)", test_stock_trend)
run_test("MSFT 1-month history", test_stock_history)


# ════════════════════════════════════════════════════════
#  5. News Search
# ════════════════════════════════════════════════════════
header("5. News Search — Google News RSS")

def test_crypto_news():
    from services.news_search import get_crypto_news
    articles = get_crypto_news("BTC")
    assert len(articles) > 0, "No articles returned"
    return f"{len(articles)} articles — '{articles[0]['title'][:60]}'"

def test_stock_news():
    from services.news_search import get_stock_news
    articles = get_stock_news("AAPL")
    assert len(articles) > 0
    return f"{len(articles)} articles — '{articles[0]['title'][:60]}'"

def test_market_news():
    from services.news_search import get_market_overview
    articles = get_market_overview()
    assert len(articles) > 0
    return f"{len(articles)} market headlines"

run_test("BTC news",         test_crypto_news)
run_test("AAPL stock news",  test_stock_news)
run_test("Market overview",  test_market_news)


# ════════════════════════════════════════════════════════
#  6. Halal Checker
# ════════════════════════════════════════════════════════
header("6. Halal Compliance Checker")

def test_halal_stock():
    from services.halal_checker import check_holding
    result = check_holding("AAPL", "stock")
    assert result["halal_status"] == "halal"
    return f"AAPL → {result['halal_status']}"

def test_haram_stock():
    from services.halal_checker import check_holding
    result = check_holding("MGM", "stock")
    assert result["halal_status"] == "haram"
    assert len(result["alternatives"]) > 0
    return f"MGM → {result['halal_status']}  Alt: {result['alternatives'][0]['symbol']}"

def test_halal_crypto():
    from services.halal_checker import check_holding
    result = check_holding("BTC", "crypto")
    assert result["halal_status"] == "halal"
    return f"BTC → {result['halal_status']}"

def test_portfolio_check():
    from services.halal_checker import check_portfolio
    holdings = [
        {"symbol": "AAPL", "asset_type": "stock"},
        {"symbol": "MO",   "asset_type": "stock"},
        {"symbol": "BTC",  "asset_type": "crypto"},
    ]
    results = check_portfolio(holdings)
    statuses = {r["symbol"]: r["halal_status"] for r in results}
    assert statuses["AAPL"] == "halal"
    assert statuses["MO"]   == "haram"
    return f"Portfolio: {statuses}"

run_test("Halal stock (AAPL)",         test_halal_stock)
run_test("Haram stock (MGM gambling)", test_haram_stock)
run_test("Halal crypto (BTC)",         test_halal_crypto)
run_test("Portfolio batch check",      test_portfolio_check)


# ════════════════════════════════════════════════════════
#  7. Memory / SQLite
# ════════════════════════════════════════════════════════
header("7. Memory — SQLite Database")

TEST_USER = "whatsapp:+test_health_check"

def test_db_init():
    from services.memory import init_db
    init_db()
    return "DB initialised"

def test_save_message():
    from services.memory import save_message, get_conversation_history
    save_message(TEST_USER, "user", "test message from health check")
    history = get_conversation_history(TEST_USER, limit=5)
    assert any(m["content"] == "test message from health check" for m in history)
    return f"{len(history)} messages in history"

def test_portfolio_snapshot():
    from services.memory import save_portfolio_snapshot, get_latest_portfolio
    holdings = [{"symbol": "BTC", "quantity": 0.5, "value": 42000}]
    save_portfolio_snapshot(TEST_USER, holdings, total_value=42000)
    latest = get_latest_portfolio(TEST_USER)
    assert latest and latest[0]["symbol"] == "BTC"
    return "Snapshot saved & retrieved"

def test_recommendation_log():
    from services.memory import save_recommendation, get_past_recommendations
    save_recommendation(TEST_USER, "BTC", "BUY", "Strong uptrend", 83000.0)
    recs = get_past_recommendations(TEST_USER, limit=5)
    assert any(r["symbol"] == "BTC" for r in recs)
    return f"{len(recs)} recommendations on record"

run_test("DB initialisation",      test_db_init)
run_test("Save & read messages",   test_save_message)
run_test("Portfolio snapshots",    test_portfolio_snapshot)
run_test("Recommendation logging", test_recommendation_log)


# ════════════════════════════════════════════════════════
#  8. Flask server
# ════════════════════════════════════════════════════════
header("8. Flask Server")

def test_flask_health():
    import requests
    try:
        resp = requests.get("http://localhost:5000/", timeout=5)
        assert resp.status_code == 200
        return f"HTTP {resp.status_code}  {resp.json()}"
    except Exception:
        raise Exception("Flask not running on port 5000 — start it with: python app.py")

run_test("Health check endpoint", test_flask_health)


# ════════════════════════════════════════════════════════
#  Summary
# ════════════════════════════════════════════════════════
total = results["passed"] + results["failed"]
print(f"\n{'═'*55}")
print(f"{BOLD}  RESULTS: {results['passed']}/{total} tests passed{RESET}")

if results["failed"] == 0:
    print(f"  {GREEN}{BOLD}🎉 All tools are working! Linda is ready.{RESET}")
else:
    print(f"  {RED}{BOLD}❌ {results['failed']} test(s) failed — fix above errors first.{RESET}")
print(f"{'═'*55}\n")

sys.exit(0 if results["failed"] == 0 else 1)
