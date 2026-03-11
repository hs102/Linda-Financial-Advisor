"""
Linda Financial Advisor — Flask application.

Supports two messaging providers, switchable via MESSAGING_PROVIDER in .env:
  • "twilio"   — WhatsApp via Twilio sandbox
  • "telegram" — Telegram Bot (free, no sandbox limits)

Async design:
  The webhook ACKs immediately (200), processes in a background thread,
  then sends the reply via REST API.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime

from flask import Flask, request, Response

from config import (
    FLASK_SECRET_KEY,
    FLASK_PORT,
    FLASK_DEBUG,
    MESSAGING_PROVIDER,
    TWILIO_AUTH_TOKEN,
    TWILIO_ACCOUNT_SID,
    TWILIO_WHATSAPP_NUMBER,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_ALLOWED_CHAT_ID,
    validate_config,
)
from services.memory import init_db
from services.agent import handle_text_message, handle_image_message, get_intro_message

import os
from logging.handlers import RotatingFileHandler

# ── Logging ────────────────────────────────────────────
LOGS_DIR = os.path.join(os.path.dirname(__file__), "logs")
os.makedirs(LOGS_DIR, exist_ok=True)

_LOG_FMT   = "%(asctime)s | %(name)-28s | %(levelname)-8s | %(filename)s:%(lineno)d | %(message)s"
_DATE_FMT  = "%Y-%m-%d %H:%M:%S"
_CON_FMT   = "%(asctime)s │ %(name)-20s │ %(levelname)-7s │ %(message)s"

root_logger = logging.getLogger()
root_logger.setLevel(logging.DEBUG)  # capture everything

# ── Console handler (INFO+) ──────────────────────────────
_console = logging.StreamHandler()
_console.setLevel(logging.INFO)
_console.setFormatter(logging.Formatter(_CON_FMT, datefmt=_DATE_FMT))
root_logger.addHandler(_console)

# ── Rotating file handler (DEBUG+ / 10 MB / 10 backups) ────────────
_file_handler = RotatingFileHandler(
    os.path.join(LOGS_DIR, "linda.log"),
    maxBytes=10 * 1024 * 1024,  # 10 MB
    backupCount=10,
    encoding="utf-8",
)
_file_handler.setLevel(logging.DEBUG)
_file_handler.setFormatter(logging.Formatter(_LOG_FMT, datefmt=_DATE_FMT))
root_logger.addHandler(_file_handler)

# ── Silence noisy third-party loggers (console only — file still gets them at DEBUG)
for _noisy in ("httpx", "httpcore", "google_genai._api_client",
               "google.auth", "langchain", "langgraph",
               "twilio.http_client", "urllib3", "werkzeug"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

log = logging.getLogger("linda")

# ── Flask app ────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY

log.info("📡 Messaging provider: %s", MESSAGING_PROVIDER.upper())


# ═══════════════════════════════════════════════════════════════
#  Health check
# ═══════════════════════════════════════════════════════════════

@app.route("/", methods=["GET"])
def health():
    return {"status": "ok", "agent": "Linda 📊", "provider": MESSAGING_PROVIDER}, 200


# ═══════════════════════════════════════════════════════════════
#  Debug endpoint
# ═══════════════════════════════════════════════════════════════

@app.route("/debug", methods=["GET"])
def debug():
    from services.memory import get_conversation_history
    user_id = request.args.get("user_id", "")
    if not user_id:
        return {"error": "Provide user_id as query param"}, 400
    history = get_conversation_history(user_id, limit=20)
    return {"user_id": user_id, "recent_messages": history, "message_count": len(history), "timestamp": str(datetime.now())}, 200


# ═══════════════════════════════════════════════════════════════
#  Unified reply sender — routes to Twilio or Telegram
# ═══════════════════════════════════════════════════════════════

def _send_reply(user_id: str, body: str) -> None:
    """Send a message back to the user via the configured provider."""
    if MESSAGING_PROVIDER == "telegram":
        from services.telegram_handler import send_message
        send_message(user_id, body)
    else:
        _send_whatsapp(user_id, body)


# ═══════════════════════════════════════════════════════════════
#  Twilio WhatsApp sender
# ═══════════════════════════════════════════════════════════════

_CONN_ERRORS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


def _new_twilio():
    from twilio.rest import Client as TwilioClient
    return TwilioClient(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


def _send_whatsapp(to: str, body: str) -> None:
    import time
    from http.client import RemoteDisconnected

    MAX = 1580
    chunks = [body[i:i + MAX] for i in range(0, len(body), MAX)]

    for chunk in chunks:
        last_exc = None
        client = _new_twilio()

        for attempt in range(1, 5):
            try:
                client.messages.create(from_=TWILIO_WHATSAPP_NUMBER, to=to, body=chunk)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                raw = exc.__cause__ or exc
                is_conn_err = (
                    isinstance(raw, (*_CONN_ERRORS, RemoteDisconnected))
                    or "RemoteDisconnected" in type(raw).__name__
                    or "RemoteDisconnected" in str(exc)
                    or "Connection aborted" in str(exc)
                )
                if is_conn_err:
                    log.info("🔄 Stale connection — fresh Twilio client")
                    client = _new_twilio()
                    wait = 2
                else:
                    wait = attempt * 3
                log.warning(f"⚠️  Twilio attempt {attempt}/4 failed: {exc!s:.120} — retry in {wait}s")
                time.sleep(wait)

        if last_exc:
            log.error(f"❌ Gave up sending to {to} after 4 attempts: {last_exc!s:.200}")


# ═══════════════════════════════════════════════════════════════
#  Shared background message processor
# ═══════════════════════════════════════════════════════════════

def _process_message(user_id: str, body: str, num_media: int, media_url: str, media_type: str) -> None:
    log.info("═" * 60)
    log.info("📱 PROCESSING (async) via %s", MESSAGING_PROVIDER.upper())
    log.info(f"   User: {user_id}  Text: {body[:100]}  Media: {num_media}")

    try:
        if body.lower() in ("hi", "hello", "hey", "start", "linda", "help"):
            reply_text = get_intro_message()
        elif num_media > 0 and media_url:
            # Accept any media_type starting with "image/" OR unknown types
            # (Telegram CDN sometimes returns application/octet-stream for images)
            is_image = media_type.startswith("image/") or not media_type or media_type == "application/octet-stream"
            if is_image:
                log.info(f"   → Image: {media_type or 'unknown mime'}")
                reply_text = handle_image_message(user_id, media_url, caption=body)
            else:
                reply_text = "📎 I can only analyse *images* right now. Please send a portfolio screenshot!\n\n— Linda 📊"
        elif body:
            reply_text = handle_text_message(user_id, body)
        else:
            reply_text = "👋 Send me a message or a portfolio screenshot!\n\n— Linda 📊"

        log.info(f"   ✅ Sending response ({len(reply_text)} chars)")
        log.info("═" * 60)
    except Exception as e:
        log.error("❌ ERROR IN BACKGROUND WORKER", exc_info=True)
        log.info("═" * 60)
        reply_text = "⚠️ I hit an unexpected error. Please try again!\n\n— Linda 📊"

    _send_reply(user_id, reply_text)


# ═══════════════════════════════════════════════════════════════
#  TWILIO webhook  (/webhook)
# ═══════════════════════════════════════════════════════════════

@app.route("/webhook", methods=["POST"])
def whatsapp_webhook():
    """Twilio WhatsApp webhook — ACKs immediately, processes async."""
    user_id    = request.form.get("From", "")
    body       = request.form.get("Body", "").strip()
    num_media  = int(request.form.get("NumMedia", "0"))
    media_url  = request.form.get("MediaUrl0", "")
    media_type = request.form.get("MediaContentType0", "")

    log.info(f"📩 [Twilio] from {user_id}")
    threading.Thread(
        target=_process_message,
        args=(user_id, body, num_media, media_url, media_type),
        daemon=True,
    ).start()
    return Response("", status=200, mimetype="text/plain")


# ═══════════════════════════════════════════════════════════════
#  TELEGRAM webhook  (/telegram)
# ═══════════════════════════════════════════════════════════════

@app.route("/telegram", methods=["POST"])
def telegram_webhook():
    """
    Telegram Bot webhook — receives updates and dispatches async.
    Register this URL with:  python setup_telegram.py
    """
    from services.telegram_handler import download_file

    update = request.get_json(force=True) or {}
    message = update.get("message", {})

    if not message:
        return Response("ok", status=200)

    chat_id  = str(message.get("chat", {}).get("id", ""))
    user_id  = f"telegram:{chat_id}"
    body     = (message.get("text") or message.get("caption") or "").strip()

    # Security: ignore messages from unknown chat IDs if ALLOWED is set
    if TELEGRAM_ALLOWED_CHAT_ID and chat_id != TELEGRAM_ALLOWED_CHAT_ID:
        log.warning("🚫 Blocked Telegram message from unauthorized chat_id: %s", chat_id)
        return Response("ok", status=200)

    # Detect image
    num_media  = 0
    media_url  = ""
    media_type = ""
    photos = message.get("photo", [])
    if photos:
        # Telegram sends multiple sizes — use the largest
        largest = max(photos, key=lambda p: p.get("file_size", 0))
        file_id = largest.get("file_id", "")
        if file_id:
            num_media  = 1
            media_url  = f"tg_file_id:{file_id}"  # sentinel for download
            media_type = "image/jpeg"

    log.info(f"📩 [Telegram] from {user_id} | text='{body[:60]}' | media={num_media}")

    # For Telegram images, download bytes now (before background thread loses context)
    if num_media > 0 and media_url.startswith("tg_file_id:"):
        try:
            file_id = media_url.replace("tg_file_id:", "")
            img_bytes, img_mime = download_file(file_id)
            # Save to a temp file and pass the path to _process_message
            import tempfile, os
            suffix = ".jpg"
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
            tmp.write(img_bytes)
            tmp.close()
            media_url  = tmp.name  # local file path — groq_vision handles this
            media_type = img_mime
        except Exception as exc:
            log.error("❌ Failed to download Telegram image: %s", exc)
            num_media = 0

    threading.Thread(
        target=_process_message,
        args=(user_id, body, num_media, media_url, media_type),
        daemon=True,
    ).start()
    return Response("ok", status=200)


# ═══════════════════════════════════════════════════════════════
#  Setup helper for Telegram (/setup-telegram)
# ═══════════════════════════════════════════════════════════════

@app.route("/setup-telegram", methods=["GET"])
def setup_telegram():
    """
    Registers the Telegram webhook automatically.
    Visit: http://localhost:5000/setup-telegram?url=https://your-ngrok.ngrok-free.app
    """
    from services.telegram_handler import set_webhook
    ngrok_url = request.args.get("url", "").rstrip("/")
    if not ngrok_url:
        return {"error": "Pass ?url=https://your-ngrok-url"}, 400
    if not TELEGRAM_BOT_TOKEN:
        return {"error": "TELEGRAM_BOT_TOKEN not set in .env"}, 400

    webhook_url = f"{ngrok_url}/telegram"
    ok = set_webhook(webhook_url)
    if ok:
        return {"status": "✅ Telegram webhook registered", "webhook": webhook_url}, 200
    return {"status": "❌ Failed — check logs"}, 500


# ═══════════════════════════════════════════════════════════════
#  Local test endpoint (no messaging provider needed)
# ═══════════════════════════════════════════════════════════════

@app.route("/test", methods=["POST"])
def test_endpoint():
    data      = request.get_json(force=True)
    user_id   = data.get("user_id", "test_user")
    message   = data.get("message", "")
    image_url = data.get("image_url", "")

    if image_url:
        reply = handle_image_message(user_id, image_url, caption=message)
    elif message:
        reply = handle_text_message(user_id, message)
    else:
        reply = get_intro_message()

    return {"reply": reply}, 200


# ═══════════════════════════════════════════════════════════════
#  Entry point
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    issues = validate_config()
    if issues:
        log.warning("⚠️  Configuration issues:")
        for issue in issues:
            log.warning("   • %s", issue)

    init_db()

    log.info("🚀 Linda Financial Advisor starting on port %d", FLASK_PORT)
    log.info("   Provider:     %s", MESSAGING_PROVIDER.upper())
    if MESSAGING_PROVIDER == "telegram":
        log.info("   Telegram webhook: POST /telegram")
        log.info("   Register webhook: GET  /setup-telegram?url=https://your-ngrok-url")
    else:
        log.info("   Twilio webhook:   POST /webhook")
    log.info("   Test URL:     POST /test")
    log.info("   Health:       GET  /")

    app.run(host="0.0.0.0", port=FLASK_PORT, debug=FLASK_DEBUG)
