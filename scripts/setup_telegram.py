"""
Quick setup script for Telegram Bot integration.

Run this ONCE after:
  1. Creating a bot via @BotFather on Telegram
  2. Copying the bot token into .env as TELEGRAM_BOT_TOKEN
  3. Starting ngrok: ngrok.exe http 5000
  4. Running: venv\Scripts\python setup_telegram.py

It will:
  - Detect your chat_id automatically (send any message to your bot first!)
  - Register the ngrok webhook with Telegram
  - Update TELEGRAM_ALLOWED_CHAT_ID in your .env
"""

import os
import sys
import requests
from dotenv import load_dotenv, set_key

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
if not BOT_TOKEN:
    print("❌ TELEGRAM_BOT_TOKEN is not set in .env")
    print("   Create a bot via @BotFather on Telegram, then paste the token into .env")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

print("=" * 60)
print("  Linda — Telegram Setup")
print("=" * 60)

# ── Step 1: Get your chat_id ─────────────────────────────────
print("\n📱 Fetching your chat_id from recent messages...")
print("   (Make sure you sent at least one message to your bot!)")

resp = requests.get(f"{API}/getUpdates", timeout=10)
updates = resp.json().get("result", [])

if not updates:
    print("❌ No messages found. Open Telegram, find your bot, and send it any message first.")
    sys.exit(1)

chat_id = str(updates[-1]["message"]["chat"]["id"])
first_name = updates[-1]["message"]["chat"].get("first_name", "User")
print(f"✅ Found chat_id: {chat_id} (name: {first_name})")

# ── Step 2: Ask for ngrok URL ────────────────────────────────
print()
ngrok_url = input("🌐 Paste your ngrok HTTPS URL (e.g. https://abc123.ngrok-free.app): ").strip().rstrip("/")

if not ngrok_url.startswith("https://"):
    print("❌ URL must start with https://")
    sys.exit(1)

webhook_url = f"{ngrok_url}/telegram"

# ── Step 3: Register webhook ─────────────────────────────────
print(f"\n⚙️  Registering webhook: {webhook_url}")
r = requests.post(f"{API}/setWebhook", json={"url": webhook_url, "allowed_updates": ["message"]}, timeout=10)
data = r.json()

if not data.get("ok"):
    print(f"❌ Failed: {data}")
    sys.exit(1)

print("✅ Webhook registered!")

# ── Step 4: Save chat_id to .env ────────────────────────────
env_path = os.path.join(os.path.dirname(__file__), ".env")
set_key(env_path, "TELEGRAM_ALLOWED_CHAT_ID", chat_id)
print(f"✅ Saved TELEGRAM_ALLOWED_CHAT_ID={chat_id} to .env")

# ── Step 5: Remind user to flip the toggle ───────────────────
provider = os.getenv("MESSAGING_PROVIDER", "twilio")
print()
print("=" * 60)
print("  ✅ Telegram setup complete!")
print("=" * 60)
print()
if provider != "telegram":
    print("⚠️  One more step — open .env and change:")
    print("     MESSAGING_PROVIDER=twilio")
    print("   to:")
    print("     MESSAGING_PROVIDER=telegram")
    print()
print("Then restart Flask:  python app.py")
print()
print("📱 Send your bot a message on Telegram to test Linda!")
