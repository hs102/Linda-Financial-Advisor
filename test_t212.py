"""
Simple Trading 212 API test script.
Checks if credentials are valid and fetches your portfolio.
"""

import sys
import logging
from services import trading212
from config import T212_API_KEY, T212_API_SECRET

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

print("=" * 60)
print("Trading 212 API Test")
print("=" * 60)

# Check credentials
if not T212_API_KEY or not T212_API_SECRET:
    print("❌ ERROR: T212_API_KEY or T212_API_SECRET not set in .env")
    print("   Check your b.env file (should have 212key and 212secret)")
    sys.exit(1)

print(f"✅ Credentials found")

# Test API call
print("\n🔄 Fetching positions from Trading 212...")
try:
    positions = trading212.get_positions()
    print(f"✅ Success! Found {len(positions)} position(s)\n")
    
    if positions:
        print("Your Holdings:")
        print("-" * 80)
        for p in positions:
            print(f"  {p['symbol']:6} | {p['name']:30} | Qty: {p['quantity']:8.4f} | Value: ${p['value']:10.2f} | P&L: {p['unrealized_pnl']:+8.2f}")
        
        print("-" * 80)
        summary = trading212.get_account_summary(positions)
        print(f"\n📊 Account Summary:")
        print(f"   Total Value:      ${summary['total_value']:,.2f}")
        print(f"   Invested Value:   ${summary['invested_value']:,.2f}")
        print(f"   Unrealized P&L:   ${summary['unrealized_pnl']:+,.2f} ({summary['unrealized_pnl_pct']:+.2f}%)")
        print(f"   Positions:        {summary['num_positions']}")
    else:
        print("⚠️  No positions found (empty portfolio)")
        
except Exception as e:
    print(f"❌ ERROR: {type(e).__name__}: {e}")
    sys.exit(1)

print("\n✅ Trading 212 API is working!")
