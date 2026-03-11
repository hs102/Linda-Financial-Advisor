"""Quick DB inspector — run anytime to see what Linda remembers."""
import sqlite3

conn = sqlite3.connect("data/linda_memory.db")
conn.row_factory = sqlite3.Row

print("=== TABLES ===")
tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
for t in tables:
    try:
        count = conn.execute(f'SELECT COUNT(*) FROM "{t["name"]}"').fetchone()[0]
    except Exception:
        count = "?"
    print(f"  {t['name']:<30} {count} rows")

print("\n=== PINNED FACTS (always in prompt) ===")
rows = conn.execute(
    "SELECT key, value, updated_at, user_id FROM pinned_facts ORDER BY user_id, key, updated_at DESC"
).fetchall()
if rows:
    seen = set()
    for r in rows:
        k = (r["user_id"], r["key"])
        if k not in seen:
            seen.add(k)
            uid_short = r["user_id"].replace("whatsapp:", "")
            print(f"  [{uid_short}]  {r['key']:<30} {r['value']}")
else:
    print("  (none yet — send a portfolio screenshot to populate)")

print("\n=== LAST 10 MESSAGES ===")
rows = conn.execute(
    "SELECT user_id, role, content, created_at FROM conversations ORDER BY id DESC LIMIT 10"
).fetchall()
if rows:
    for r in rows:
        snippet = r["content"].replace("\n", " ")[:70]
        print(f"  [{r['created_at'][11:16]}] {r['role']:<10} {snippet}")
else:
    print("  (no messages yet)")

print("\n=== LAST 5 RECOMMENDATIONS ===")
rows = conn.execute(
    "SELECT symbol, action, price_at_rec, reasoning, created_at FROM recommendations ORDER BY id DESC LIMIT 5"
).fetchall()
if rows:
    for r in rows:
        emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(r["action"], "⚪")
        print(f"  {emoji} {r['action']} {r['symbol']:<6} @ ${r['price_at_rec']:>10,.2f}  ({r['created_at'][:10]})")
else:
    print("  (no recommendations yet)")

print("\n=== PORTFOLIO SNAPSHOTS ===")
rows = conn.execute(
    "SELECT total_value, created_at FROM portfolio_snapshots ORDER BY id DESC LIMIT 5"
).fetchall()
if rows:
    for r in rows:
        print(f"  ${r['total_value']:>12,.2f}  saved {r['created_at']}")
else:
    print("  (no portfolio snapshots yet — send a screenshot)")

conn.close()
