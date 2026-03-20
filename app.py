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

from flask import Flask, request, Response, render_template, jsonify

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
    SHOW_TOOLS,
    SHOW_THINKING,
    validate_config,
)
from services.memory import init_db
from services.agent import handle_text_message, handle_image_message, get_intro_message, get_last_invocation_meta
import services.memory as _memory_mod

import os
from logging.handlers import RotatingFileHandler

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    HAS_SCHEDULER = True
except ImportError:
    HAS_SCHEDULER = False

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
            # ── Scan / briefing keyword shortcuts ─────────────────────────
            # Yaseen can trigger the autonomous functions directly from chat
            _body_lc = body.lower()

            _SCAN_KEYWORDS = [
                "trade scan", "market scan", "scan the market", "conduct a scan",
                "run a scan", "quick scan", "do a scan", "autonomous scan",
                "scan now", "check the market", "check market",
            ]
            _BRIEFING_KEYWORDS = [
                "trade briefing", "morning briefing", "daily briefing",
                "give me a briefing", "run a briefing", "portfolio briefing",
                "daily report", "run the briefing", "get briefing",
                "daily scan", "today's briefing",
            ]

            if any(kw in _body_lc for kw in _SCAN_KEYWORDS):
                log.info("[SHORTCUT] Market scan triggered by: %s", body[:60])
                _send_reply(user_id, "⚡ Running a market scan now — checking BTC, ETH, SOL, XRP and trending coins. Give me a moment...")
                from services.autonomous_scanner import market_scan
                _result = market_scan(user_id)
                reply_text = _result.get("linda_response") or "Scan completed — no significant signals detected."
                if _result.get("stop_loss_actions"):
                    reply_text = "🚨 *Stop-losses triggered:*\n" + "\n".join(_result["stop_loss_actions"]) + "\n\n" + reply_text

            elif any(kw in _body_lc for kw in _BRIEFING_KEYWORDS):
                log.info("[SHORTCUT] Morning briefing triggered by: %s", body[:60])
                _send_reply(user_id, "🌅 Generating your daily briefing — fetching prices, news, and running the checklist...")
                from services.autonomous_scanner import morning_briefing
                _result = morning_briefing(user_id)
                reply_text = _result.get("linda_response") or "Briefing completed."

            else:
                # ── Send loading message if a thinking model will handle this ──
                if not body.startswith("__background__"):
                    from services.classifier import classify_intent as _clf
                    from config import INTENT_TO_MODEL, THINKING_MODELS, MODEL_TIER_RANK, MODEL_STANDARD
                    _recent_ctx_preview = ""
                    try:
                        _hist_preview = _memory_mod.get_conversation_history(user_id, limit=4)
                        if _hist_preview:
                            _recent_ctx_preview = " | ".join(
                                f"[{m['role'].upper()}]: {m['content'][:120]}" for m in _hist_preview[-2:]
                            )
                    except Exception:
                        pass
                    _preview_intents = _clf(body, recent_context=_recent_ctx_preview)
                    _preview_model = max(
                        [INTENT_TO_MODEL.get(i, MODEL_STANDARD) for i in _preview_intents],
                        key=lambda m: MODEL_TIER_RANK.get(m, 0),
                    )
                    if _preview_model in THINKING_MODELS:
                        _send_reply(user_id, (
                            "🧠 *Thinking...*\n"
                            "Running deep analysis — this may take 15-30 seconds. "
                            "I'll send my full response shortly!"
                        ))
                        log.info("[THINKING] Loading message sent to %s", user_id)
                reply_text = handle_text_message(user_id, body)

            # ── Extract and save recommendation from Linda's response ──
            from services.recommendation_parser import extract_and_save_recommendation
            extract_and_save_recommendation(user_id, reply_text, body)
        else:
            reply_text = "👋 Send me a message or a portfolio screenshot!\n\n— Linda 📊"

        log.info(f"   ✅ Sending response ({len(reply_text)} chars)")
        log.info("═" * 60)
    except Exception as e:
        log.error("❌ ERROR IN BACKGROUND WORKER", exc_info=True)
        log.info("═" * 60)
        reply_text = "⚠️ I hit an unexpected error. Please try again!\n\n— Linda 📊"

    _send_reply(user_id, reply_text)

    # ── ShowTools follow-up (config toggle) ──────────────────────
    if SHOW_TOOLS:
        _meta = get_last_invocation_meta(user_id)
        if _meta:
            _tools_str = ", ".join(_meta.get("tools_used", [])) or "none"
            _model_str  = _meta.get("model", "unknown")
            _send_reply(user_id,
                f"🔧 *Model:* `{_model_str}`\n"
                f"🛠️ *Tools called:* {_tools_str}"
            )

    # ── ShowThinking follow-up (config toggle) ───────────────────
    if SHOW_THINKING:
        _meta = get_last_invocation_meta(user_id)
        if _meta.get("is_thinking_model") or _meta.get("is_claude_thinking"):
            _logs = _memory_mod.get_thinking_log(user_id, limit=1)
            if _logs and _logs[0].get("thinking_content"):
                # Only show if saved within the last 90s — prevents stale DB entries
                # (e.g. old simulation logs) from showing when current run had no thinking
                import time as _time_mod
                _log_ts = _logs[0].get("created_at", "")
                try:
                    from datetime import datetime, timezone
                    _ts = datetime.fromisoformat(_log_ts.replace("Z", "+00:00"))
                    _age_s = (datetime.now(timezone.utc) - _ts.replace(tzinfo=timezone.utc)
                              if _ts.tzinfo is None else
                              datetime.now(timezone.utc) - _ts).total_seconds()
                    _fresh = _age_s < 90
                except Exception:
                    _fresh = True  # can't parse timestamp — show it
                if _fresh:
                    _thinking = _logs[0]["thinking_content"]
                    from datetime import datetime
                    _fname = f"reasoning_{datetime.now().strftime('%Y%m%d_%H%M')}.txt"
                    if MESSAGING_PROVIDER == "telegram":
                        from services.telegram_handler import send_document as _tg_doc
                        _tg_doc(user_id, _thinking, filename=_fname, caption="🧠 Linda's reasoning for this response")
        elif _meta:
            # Had metadata but not a thinking model — stay silent (don't spam)
            pass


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

@app.route("/scan", methods=["POST"])
def trigger_scan():
    """
    Manually trigger the autonomous market scan for a user.
    POST /scan  body: {"user_id": "..."}  (optional, defaults to TELEGRAM_ALLOWED_CHAT_ID)
    """
    from services.autonomous_scanner import daily_autonomous_scan
    data    = request.get_json(force=True) or {}
    user_id = data.get("user_id", TELEGRAM_ALLOWED_CHAT_ID)
    if not user_id:
        return {"error": "Provide user_id in body or set TELEGRAM_ALLOWED_CHAT_ID"}, 400
    threading.Thread(target=daily_autonomous_scan, args=(user_id,), daemon=True).start()
    return {"status": "✅ Autonomous scan triggered", "user_id": user_id}, 200


@app.route("/backtest", methods=["POST"])
def trigger_backtest():
    """
    Run a quick backtest and return results.
    POST /backtest  body: {"symbols": "BTC,ETH", "days": 90, "starting_usdt": 100}
    """
    data          = request.get_json(force=True) or {}
    symbols_raw   = data.get("symbols", "BTC,ETH,SOL,XRP")
    symbols       = [s.strip().upper() for s in symbols_raw.split(",") if s.strip()]
    days          = int(data.get("days", 90))
    starting_usdt = float(data.get("starting_usdt", 100.0))

    try:
        from backtest.run_backtest import run_backtest
        results = run_backtest(symbols=symbols, days=days, starting_usdt=starting_usdt)
        return {"status": "✅ Backtest complete", "results": results}, 200
    except Exception as exc:
        log.error("Backtest failed: %s", exc, exc_info=True)
        return {"status": "❌ Backtest failed", "error": str(exc)}, 500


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
#  Dashboard routes
# ═══════════════════════════════════════════════════════════════

_DASH_USER_ID = (f"telegram:{TELEGRAM_ALLOWED_CHAT_ID}"
                 if TELEGRAM_ALLOWED_CHAT_ID and not TELEGRAM_ALLOWED_CHAT_ID.startswith("telegram:")
                 else TELEGRAM_ALLOWED_CHAT_ID)


@app.route("/dashboard/")
@app.route("/dashboard")
def dashboard_home():
    return render_template("dashboard/index.html")


@app.route("/dashboard/api/overview")
def dashboard_overview():
    from services.dashboard_api import get_overview
    return jsonify(get_overview(_DASH_USER_ID))


@app.route("/dashboard/api/networth")
def dashboard_networth():
    from services.dashboard_api import get_networth_chart
    days = int(request.args.get("days", 30))
    return jsonify(get_networth_chart(_DASH_USER_ID, days=days))


@app.route("/dashboard/api/trades/active")
def dashboard_trades_active():
    from services.dashboard_api import get_active_trades
    return jsonify(get_active_trades(_DASH_USER_ID))


@app.route("/dashboard/api/trades/completed")
def dashboard_trades_completed():
    from services.dashboard_api import get_completed_trades
    limit = int(request.args.get("limit", 100))
    return jsonify(get_completed_trades(_DASH_USER_ID, limit=limit))


@app.route("/dashboard/api/stats")
def dashboard_stats():
    from services.dashboard_api import get_stats
    return jsonify(get_stats(_DASH_USER_ID))


@app.route("/dashboard/api/failures")
def dashboard_failures():
    from services.dashboard_api import get_failure_breakdown
    return jsonify(get_failure_breakdown(_DASH_USER_ID))


@app.route("/dashboard/api/orders")
def dashboard_orders():
    from services.dashboard_api import get_order_log
    limit = int(request.args.get("limit", 50))
    return jsonify(get_order_log(_DASH_USER_ID, limit=limit))


@app.route("/dashboard/api/learning")
def dashboard_learning():
    from services.dashboard_api import get_learning_notes
    return jsonify(get_learning_notes(_DASH_USER_ID))

@app.route("/dashboard/api/assets")
def dashboard_assets():
    from services.dashboard_api import get_assets
    return jsonify(get_assets(_DASH_USER_ID))

@app.route("/dashboard/api/debate/<symbol>")
def dashboard_debate_symbol(symbol):
    from services.dashboard_api import get_debate_for_symbol
    result = get_debate_for_symbol(_DASH_USER_ID, symbol.upper())
    return jsonify(result or {})

@app.route("/dashboard/api/debates")
def dashboard_debates():
    from services.dashboard_api import get_recent_debates
    limit = request.args.get("limit", 20, type=int)
    return jsonify(get_recent_debates(_DASH_USER_ID, limit=limit))


@app.route("/dashboard/api/equity")
def dashboard_equity():
    """Equity curve with drawdown — for the equity curve chart."""
    from services.dashboard_api import get_equity_curve
    days = request.args.get("days", 90, type=int)
    return jsonify(get_equity_curve(_DASH_USER_ID, days=days))


@app.route("/dashboard/api/pnl-attribution")
def dashboard_pnl_attribution():
    """P&L breakdown by symbol — for the P&L attribution bar chart."""
    from services.dashboard_api import get_pnl_attribution
    return jsonify(get_pnl_attribution(_DASH_USER_ID))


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

    # ── Scheduled jobs (APScheduler) ──────────────────────
    if HAS_SCHEDULER:
        from services.performance_tracker import (
            daily_trade_update_all_users,
            weekly_check_outcomes_all_users,
            monthly_generate_learning_all_users,
            compact_weekly_memory_all_users,
        )
        from services.networth_tracker import take_daily_networth_snapshot_all_users
        from services.autonomous_scanner import (
            market_scan_all_users, morning_briefing_all_users,
            hourly_pre_scan_all_users, evening_briefing_all_users,
        )
        scheduler = BackgroundScheduler()

        # Daily at 07:30 UTC — net worth snapshot (runs BEFORE trade update)
        scheduler.add_job(
            take_daily_networth_snapshot_all_users, 'cron',
            hour=7, minute=30, id='daily_networth_snapshot', replace_existing=True,
        )
        # Daily at 08:00 UTC — update all tracked trade prices
        scheduler.add_job(
            daily_trade_update_all_users, 'cron',
            hour=8, minute=0, id='daily_trade_update', replace_existing=True,
        )
        # Every 1 hour — FREE rule-based pre-scan (RSI + momentum check).
        # Triggers Claude Sonnet only when a real signal is found. Zero cost otherwise.
        scheduler.add_job(
            hourly_pre_scan_all_users, 'interval',
            hours=1, id='hourly_pre_scan', replace_existing=True,
        )
        # Every 4 hours — full Claude Sonnet scan regardless (safety net).
        # Catches opportunities the pre-scan thresholds might miss.
        scheduler.add_job(
            market_scan_all_users, 'interval',
            hours=4, id='market_scan_4h', replace_existing=True,
        )
        # Daily at 09:00 UTC (12:00 Bahrain) — Gemini Flash morning briefing + 7-day chart
        scheduler.add_job(
            morning_briefing_all_users, 'cron',
            hour=9, minute=0, id='morning_briefing', replace_existing=True,
        )
        # Daily at 17:00 UTC (20:00 Bahrain) — end-of-day snapshot + today's progress chart
        scheduler.add_job(
            evening_briefing_all_users, 'cron',
            hour=17, minute=0, id='evening_briefing', replace_existing=True,
        )
        # Weekly on Monday at 09:30 UTC — check recommendation outcomes
        scheduler.add_job(
            weekly_check_outcomes_all_users, 'cron',
            day_of_week='mon', hour=9, minute=30,
            id='weekly_outcomes', replace_existing=True,
        )
        # Monthly on the 1st at 10:00 UTC — generate learning notes + send review
        scheduler.add_job(
            monthly_generate_learning_all_users, 'cron',
            day=1, hour=10, minute=0,
            id='monthly_learning', replace_existing=True,
        )
        # Weekly on Sunday at 06:00 UTC — compact old conversation history into pinned summary
        scheduler.add_job(
            compact_weekly_memory_all_users, 'cron',
            day_of_week='sun', hour=6, minute=0,
            id='weekly_memory_compact', replace_existing=True,
        )
        scheduler.start()
        log.info(
            "📅 APScheduler started with 8 jobs: "
            "networth snapshot, daily trades, "
            "1h pre-scan (free), 4h Claude scan (safety net), "
            "morning briefing (09:00 UTC), weekly outcomes, monthly learning, "
            "weekly memory compaction (Sun 06:00 UTC)"
        )
    else:
        log.warning("⚠️  APScheduler not installed — scheduled jobs disabled. Run: pip install apscheduler")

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
