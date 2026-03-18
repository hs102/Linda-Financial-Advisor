"""
reset_memory.py — Wipe Linda's conversation memory (keeps trades & net worth history).

Clears:  conversations, portfolio_snapshots, recommendations, pinned_facts
Keeps:   tracked_trades, networth_snapshots, thinking_log, model_usage_log

Usage:
    python reset_memory.py              # wipes ALL users
    python reset_memory.py --user <id>  # wipes one user only
"""

import sys
import argparse
from pathlib import Path

# Make sure project root is on the path
sys.path.insert(0, str(Path(__file__).parent))

from config import DB_PATH
from services import memory

# Tables to wipe — trades, net worth history, and thinking logs are intentionally excluded
WIPE_TABLES = [
    "conversations",
    "conversations_fts",
    "portfolio_snapshots",
    "recommendations",
    "pinned_facts",
]


def reset_all():
    conn = memory._connect()
    try:
        for t in WIPE_TABLES:
            conn.execute(f"DELETE FROM {t}")
        conn.commit()
        print(f"✅ Conversation memory wiped from {DB_PATH}")
        print("   (tracked_trades, networth_snapshots, thinking_log preserved)")
    except Exception as e:
        print(f"❌ Error: {e}")
    finally:
        conn.close()


def reset_user(user_id: str):
    conn = memory._connect()
    try:
        for t in WIPE_TABLES:
            conn.execute(f"DELETE FROM {t} WHERE user_id = ?", (user_id,))
        conn.commit()
        print(f"✅ Conversation memory wiped for user: {user_id}")
        print("   (tracked_trades, networth_snapshots, thinking_log preserved)")
    except Exception as e:
        print(f"❌ Error: {e}")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Reset Linda's memory database.")
    parser.add_argument("--user", type=str, default=None,
                        help="User ID to wipe (e.g. telegram:1614638673). Omit to wipe ALL.")
    args = parser.parse_args()

    if args.user:
        reset_user(args.user)
    else:
        confirm = input("⚠️  Wipe ALL users? Type 'yes' to confirm: ").strip().lower()
        if confirm == "yes":
            reset_all()
        else:
            print("Cancelled.")
