"""Quick smoke test for Phase 2 components."""
import sys

print("=" * 60)
print("PHASE 2 SMOKE TEST")
print("=" * 60)

passed = 0
failed = 0

# --- Test 1: binance_trading public endpoints ---
try:
    from services.binance_trading import get_klines, get_symbol_filters, _to_usdt_pair, _round_step

    candles = get_klines("BTC", interval="1d", limit=5)
    assert len(candles) == 5, f"Expected 5 candles, got {len(candles)}"
    assert "close" in candles[0], "Missing close price"
    assert "date_str" in candles[0], "Missing date_str"
    print(f"[PASS] klines: {len(candles)} candles, latest BTC close ${candles[-1]['close']:,.2f} on {candles[-1]['date_str']}")
    passed += 1
except Exception as e:
    print(f"[FAIL] klines: {e}")
    failed += 1

# --- Test 2: symbol filters ---
try:
    from services.binance_trading import get_symbol_filters
    f = get_symbol_filters("BTC")
    assert f["step_size"] > 0
    assert f["min_notional"] > 0
    print(f"[PASS] filters: BTC stepSize={f['step_size']} minQty={f['min_qty']} minNotional=${f['min_notional']}")
    passed += 1
except Exception as e:
    print(f"[FAIL] symbol filters: {e}")
    failed += 1

# --- Test 3: quantity rounding ---
try:
    from services.binance_trading import _round_step, _round_tick
    q = _round_step(0.00123456789, 0.00001)
    assert q == 0.00123, f"Expected 0.00123, got {q}"
    p = _round_tick(68523.77, 0.01)
    assert p == 68523.77
    print(f"[PASS] rounding: qty={q} price={p}")
    passed += 1
except Exception as e:
    print(f"[FAIL] rounding: {e}")
    failed += 1

# --- Test 4: risk_manager import ---
try:
    from services.risk_manager import RiskManager
    print(f"[PASS] RiskManager imported successfully")
    passed += 1
except Exception as e:
    print(f"[FAIL] RiskManager: {e}")
    failed += 1

# --- Test 5: sim_portfolio import and DB init ---
try:
    from services.sim_portfolio import get_sim_summary
    print(f"[PASS] sim_portfolio imported, tables created")
    passed += 1
except Exception as e:
    print(f"[FAIL] sim_portfolio: {e}")
    failed += 1

# --- Test 6: memory order_log table exists ---
try:
    from services.memory import init_db, save_order_log, get_order_history
    init_db()
    row_id = save_order_log(
        user_id="test_user", symbol="BTC", side="BUY", order_type="TEST",
        quantity=0.001, executed_price=68000, total_usdt=68, status="TEST",
        linda_reasoning="smoke test", is_simulation=1,
    )
    history = get_order_history("test_user", limit=1)
    assert len(history) > 0
    assert history[0]["symbol"] == "BTC"
    print(f"[PASS] order_log: row saved (id={row_id}), retrieved ok")
    passed += 1
except Exception as e:
    print(f"[FAIL] order_log: {e}")
    failed += 1

# --- Test 7: config new constants ---
try:
    from config import (
        SIMULATION_MODE, APPROVAL_THRESHOLD_USD, DEFAULT_STOP_LOSS_PCT,
        BINANCE_TRADING_API_KEY, RISK_MAX_POSITION_PCT, RISK_MAX_DAILY_LOSS_PCT,
    )
    print(f"[PASS] config: SIMULATION_MODE={SIMULATION_MODE}, APPROVAL_THRESHOLD=${APPROVAL_THRESHOLD_USD}, STOP_LOSS={DEFAULT_STOP_LOSS_PCT*100}%")
    passed += 1
except Exception as e:
    print(f"[FAIL] config constants: {e}")
    failed += 1

print()
print("=" * 60)
print(f"Results: {passed} passed, {failed} failed")
print("=" * 60)
sys.exit(0 if failed == 0 else 1)
