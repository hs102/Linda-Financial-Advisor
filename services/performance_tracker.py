"""
Self-improvement system for Linda Financial Advisor.

Tracks recommendation outcomes, calculates accuracy scores,
and generates learning notes from mistakes using a secondary LLM call.

Scheduled jobs run automatically via APScheduler:
  - Daily:   Update all tracked trade prices
  - Weekly:  Check recommendation outcomes (was Linda right?)
  - Monthly: Generate learning notes from mistakes via LLM
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)


# ── Lazy imports to avoid circular dependency with memory.py ──

def _connect():
    from services.memory import _connect as mc
    return mc()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _fetch_current_price(symbol: str, asset_type: str = "crypto") -> float | None:
    """Fetch current price for a symbol. Tries crypto first, then stocks."""
    try:
        if asset_type == "stock":
            from services.stock_prices import get_stock_price
            data = get_stock_price(symbol)
            return data["price"] if data else None
        else:
            from services.crypto_prices import get_price
            data = get_price(symbol)
            return data["price"] if data else None
    except Exception as exc:
        log.warning("Price fetch failed for %s: %s", symbol, exc)
        return None


# ═══════════════════════════════════════════════════════════════
#  Function 1 — Check recommendation outcomes
# ═══════════════════════════════════════════════════════════════

def check_recommendation_outcomes(user_id: str) -> dict[str, Any]:
    """
    Check outcomes of past recommendations that are at least 7 days old.
    Fetches current price and determines if each call was correct.

    Logic:
      BUY  + price up >2%  = correct  |  price down >2% = incorrect
      SELL + price down >2% = correct  |  price up >2%   = incorrect
      HOLD + abs(change) <5% = correct |  else = neutral
    """
    conn = _connect()

    # Find recommendations older than 7 days without an outcome recorded
    recs = conn.execute("""
        SELECT r.id, r.symbol, r.action, r.price_at_rec, r.reasoning, r.created_at
        FROM recommendations r
        LEFT JOIN recommendation_outcomes ro
            ON ro.recommendation_id = r.id AND ro.user_id = r.user_id
        WHERE r.user_id = ?
          AND ro.id IS NULL
          AND r.created_at <= datetime('now', '-7 days')
        ORDER BY r.created_at DESC
        LIMIT 20
    """, (user_id,)).fetchall()

    results = {"checked": 0, "correct": 0, "incorrect": 0, "neutral": 0}

    for rec in recs:
        symbol = rec["symbol"]
        action = rec["action"].upper()
        price_at_rec = rec["price_at_rec"]

        if not price_at_rec or price_at_rec <= 0:
            continue

        current_price = _fetch_current_price(symbol)
        if current_price is None:
            continue

        pnl_pct = ((current_price - price_at_rec) / price_at_rec) * 100

        # Determine outcome
        if action == "BUY":
            if pnl_pct > 2:
                outcome = "correct"
            elif pnl_pct < -2:
                outcome = "incorrect"
            else:
                outcome = "neutral"
        elif action == "SELL":
            if pnl_pct < -2:
                outcome = "correct"
            elif pnl_pct > 2:
                outcome = "incorrect"
            else:
                outcome = "neutral"
        else:  # HOLD
            if abs(pnl_pct) < 5:
                outcome = "correct"
            else:
                outcome = "neutral"

        # Store outcome
        conn.execute("""
            INSERT INTO recommendation_outcomes
                (recommendation_id, user_id, symbol, action, recommended_at,
                 price_at_rec, price_7d, outcome_7d, pnl_7d_pct, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            rec["id"], user_id, symbol, action, rec["created_at"],
            price_at_rec, current_price, outcome, round(pnl_pct, 2), _now(),
        ))

        results["checked"] += 1
        results[outcome] += 1

    conn.commit()
    conn.close()

    # Update pinned fact with accuracy score
    if results["checked"] > 0:
        _update_accuracy_pinned_fact(user_id)

    log.info("Checked %d recommendation outcomes for user %s: %s",
             results["checked"], user_id, results)

    # Also check 30-day outcomes for recommendations that are 30+ days old
    _check_30day_outcomes(user_id)

    return results


def _check_30day_outcomes(user_id: str) -> None:
    """
    Check 30-day outcomes for recommendations that are 30+ days old.
    Updates the price_30d, outcome_30d, pnl_30d_pct columns.
    """
    conn = _connect()

    # Find outcomes that already have 7-day data but not 30-day data
    outcomes = conn.execute("""
        SELECT id, symbol, action, price_at_rec
        FROM recommendation_outcomes
        WHERE user_id = ?
          AND outcome_7d IS NOT NULL
          AND outcome_30d IS NULL
          AND recommended_at <= datetime('now', '-30 days')
        ORDER BY recommended_at DESC
        LIMIT 20
    """, (user_id,)).fetchall()

    for outcome in outcomes:
        symbol = outcome["symbol"]
        action = outcome["action"].upper()
        price_at_rec = outcome["price_at_rec"]

        if not price_at_rec or price_at_rec <= 0:
            continue

        current_price = _fetch_current_price(symbol)
        if current_price is None:
            continue

        pnl_pct = ((current_price - price_at_rec) / price_at_rec) * 100

        # Determine 30-day outcome (same logic as 7-day)
        if action == "BUY":
            outcome_30d = "correct" if pnl_pct > 2 else ("incorrect" if pnl_pct < -2 else "neutral")
        elif action == "SELL":
            outcome_30d = "correct" if pnl_pct < -2 else ("incorrect" if pnl_pct > 2 else "neutral")
        else:  # HOLD
            outcome_30d = "correct" if abs(pnl_pct) < 5 else "neutral"

        # Update the outcome row with 30-day data
        conn.execute("""
            UPDATE recommendation_outcomes
            SET price_30d = ?, outcome_30d = ?, pnl_30d_pct = ?, checked_at = ?
            WHERE id = ?
        """, (current_price, outcome_30d, round(pnl_pct, 2), _now(), outcome["id"]))

    conn.commit()
    conn.close()
    log.info("Updated 30-day outcomes for user %s", user_id)


def _update_accuracy_pinned_fact(user_id: str) -> None:
    """Calculate rolling accuracy from last 20 outcomes and pin it."""
    from services.memory import set_pinned_fact

    conn = _connect()
    rows = conn.execute("""
        SELECT action, outcome_7d
        FROM recommendation_outcomes
        WHERE user_id = ? AND outcome_7d IS NOT NULL
        ORDER BY checked_at DESC
        LIMIT 20
    """, (user_id,)).fetchall()
    conn.close()

    if not rows:
        return

    total = len(rows)
    correct = sum(1 for r in rows if r["outcome_7d"] == "correct")

    buy_rows = [r for r in rows if r["action"] == "BUY"]
    sell_rows = [r for r in rows if r["action"] == "SELL"]
    buy_correct = sum(1 for r in buy_rows if r["outcome_7d"] == "correct")
    sell_correct = sum(1 for r in sell_rows if r["outcome_7d"] == "correct")

    accuracy_str = f"Overall: {correct}/{total} ({correct/total*100:.0f}%)"
    if buy_rows:
        accuracy_str += f" | BUY: {buy_correct}/{len(buy_rows)}"
    if sell_rows:
        accuracy_str += f" | SELL: {sell_correct}/{len(sell_rows)}"

    set_pinned_fact(user_id, "linda_accuracy_score", accuracy_str)


# ═══════════════════════════════════════════════════════════════
#  Function 2 — Generate learning notes from mistakes
# ═══════════════════════════════════════════════════════════════

def generate_learning_note(user_id: str) -> str | None:
    """
    Analyse incorrect recommendations from the past month and generate
    a learning note using a secondary (cheap) LLM call.
    Returns the learning note text, or None if no mistakes to learn from.
    """
    conn = _connect()
    mistakes = conn.execute("""
        SELECT symbol, action, recommended_at, price_at_rec, price_7d,
               pnl_7d_pct, outcome_7d
        FROM recommendation_outcomes
        WHERE user_id = ? AND outcome_7d = 'incorrect'
          AND checked_at >= datetime('now', '-30 days')
        ORDER BY checked_at DESC
        LIMIT 10
    """, (user_id,)).fetchall()
    conn.close()

    if not mistakes:
        log.info("No incorrect recommendations to learn from for user %s", user_id)
        return None

    # Build mistake summary for the LLM
    mistake_lines = []
    for m in mistakes:
        direction = "went up" if m["pnl_7d_pct"] and m["pnl_7d_pct"] > 0 else "went down"
        pnl = abs(m["pnl_7d_pct"]) if m["pnl_7d_pct"] else 0
        price_7d = m["price_7d"] if m["price_7d"] else 0
        mistake_lines.append(
            f"- {m['action']} {m['symbol']} at ${m['price_at_rec']:.2f} "
            f"on {m['recommended_at'][:10]}. "
            f"Price {direction} {pnl:.1f}% to ${price_7d:.2f}."
        )
    mistakes_text = "\n".join(mistake_lines)

    prompt = (
        "You are analyzing the mistakes of an AI financial advisor named Linda. "
        "Here are her incorrect recommendations and what actually happened:\n\n"
        f"{mistakes_text}\n\n"
        "Write 3 specific, actionable lessons she should apply going forward. "
        "Be concrete and reference the specific patterns you see. Max 200 words."
    )

    # Use the cheapest available model for this secondary call
    try:
        from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, MODEL_BACKGROUND
        from openai import OpenAI

        client = OpenAI(
            api_key=OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL,
            default_headers={
                "HTTP-Referer": "https://linda-financial-advisor.local",
                "X-Title": "Linda Learning System",
            },
        )
        response = client.chat.completions.create(
            model=MODEL_BACKGROUND,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=400,
        )
        note_text = response.choices[0].message.content.strip()
    except Exception as exc:
        log.error("Learning note LLM call failed: %s", exc)
        return None

    # Save the learning note
    conn = _connect()
    conn.execute("""
        INSERT INTO linda_learning_notes (user_id, note, category, created_at)
        VALUES (?, ?, 'pattern', ?)
    """, (user_id, note_text, _now()))
    conn.commit()
    conn.close()

    log.info("Generated learning note for user %s: %s", user_id, note_text[:100])
    return note_text


# ═══════════════════════════════════════════════════════════════
#  Function 3 — Performance summary (tool-callable)
# ═══════════════════════════════════════════════════════════════

def get_performance_summary(user_id: str) -> str:
    """
    Return Linda's performance stats formatted for display.
    Includes accuracy, best/worst assets, learning notes, trend.
    """
    conn = _connect()

    # Overall accuracy (last 20)
    try:
        outcomes = conn.execute("""
            SELECT symbol, action, outcome_7d, pnl_7d_pct
            FROM recommendation_outcomes
            WHERE user_id = ? AND outcome_7d IS NOT NULL
            ORDER BY checked_at DESC
            LIMIT 20
        """, (user_id,)).fetchall()
    except Exception:
        conn.close()
        return "📊 Performance tracking tables not yet created. Send a message first to initialise."

    if not outcomes:
        conn.close()
        return (
            "📊 No recommendation outcomes tracked yet. "
            "I need at least 7 days of recommendations before I can score myself! "
            "Keep asking me for advice and I'll start tracking my accuracy."
        )

    total = len(outcomes)
    correct = sum(1 for o in outcomes if o["outcome_7d"] == "correct")
    incorrect = sum(1 for o in outcomes if o["outcome_7d"] == "incorrect")
    accuracy_pct = (correct / total * 100) if total > 0 else 0

    # Per-action accuracy
    buy_total = sum(1 for o in outcomes if o["action"] == "BUY")
    buy_correct = sum(1 for o in outcomes if o["action"] == "BUY" and o["outcome_7d"] == "correct")
    sell_total = sum(1 for o in outcomes if o["action"] == "SELL")
    sell_correct = sum(1 for o in outcomes if o["action"] == "SELL" and o["outcome_7d"] == "correct")

    # Best and worst assets
    asset_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})
    for o in outcomes:
        asset_stats[o["symbol"]]["total"] += 1
        if o["outcome_7d"] == "correct":
            asset_stats[o["symbol"]]["correct"] += 1

    best_asset = max(
        asset_stats.items(),
        key=lambda x: (x[1]["correct"] / x[1]["total"] if x[1]["total"] > 0 else 0, x[1]["total"]),
        default=None,
    )
    worst_asset = min(
        asset_stats.items(),
        key=lambda x: (x[1]["correct"] / x[1]["total"] if x[1]["total"] > 0 else 1, -x[1]["total"]),
        default=None,
    )

    # Latest learning note
    try:
        note_row = conn.execute("""
            SELECT note, created_at FROM linda_learning_notes
            WHERE user_id = ?
            ORDER BY created_at DESC LIMIT 1
        """, (user_id,)).fetchone()
    except Exception:
        note_row = None

    conn.close()

    # Build formatted output
    lines = [
        "📊 *Linda's Performance Report*\n",
        f"• *Overall Accuracy:* {correct}/{total} ({accuracy_pct:.0f}%)",
    ]
    if buy_total > 0:
        lines.append(f"• *BUY Accuracy:* {buy_correct}/{buy_total} ({buy_correct/buy_total*100:.0f}%)")
    if sell_total > 0:
        lines.append(f"• *SELL Accuracy:* {sell_correct}/{sell_total} ({sell_correct/sell_total*100:.0f}%)")

    if best_asset:
        bs, bd = best_asset
        lines.append(f"• *Strongest Asset:* {bs} ({bd['correct']}/{bd['total']} correct)")
    if worst_asset and worst_asset != best_asset:
        ws, wd = worst_asset
        lines.append(f"• *Weakest Asset:* {ws} ({wd['correct']}/{wd['total']} correct)")

    if note_row:
        lines.append(f"\n🧠 *Latest Learning Note ({note_row['created_at'][:10]}):*")
        lines.append(note_row["note"][:300])

    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════
#  Tier 0 — Self-assessment for smart_context injection
# ═══════════════════════════════════════════════════════════════

def get_linda_self_assessment(user_id: str) -> str:
    """
    Build compact self-assessment string for injection into smart_context Tier 0.
    Returns empty string if no data exists yet.
    """
    conn = _connect()

    # Safety check — tables might not exist on first run
    try:
        outcomes = conn.execute("""
            SELECT symbol, action, outcome_7d
            FROM recommendation_outcomes
            WHERE user_id = ? AND outcome_7d IS NOT NULL
            ORDER BY checked_at DESC
            LIMIT 20
        """, (user_id,)).fetchall()
    except Exception:
        conn.close()
        return ""

    if not outcomes:
        conn.close()
        return ""

    total = len(outcomes)
    correct = sum(1 for o in outcomes if o["outcome_7d"] == "correct")
    accuracy_pct = (correct / total * 100) if total > 0 else 0

    # Per-asset stats
    asset_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})
    for o in outcomes:
        asset_stats[o["symbol"]]["total"] += 1
        if o["outcome_7d"] == "correct":
            asset_stats[o["symbol"]]["correct"] += 1

    best = max(
        asset_stats.items(),
        key=lambda x: (x[1]["correct"] / x[1]["total"] if x[1]["total"] > 0 else 0, x[1]["total"]),
        default=None,
    )
    worst = min(
        asset_stats.items(),
        key=lambda x: (x[1]["correct"] / x[1]["total"] if x[1]["total"] > 0 else 1, -x[1]["total"]),
        default=None,
    )

    # Latest learning note
    try:
        note_row = conn.execute("""
            SELECT note FROM linda_learning_notes
            WHERE user_id = ?
            ORDER BY created_at DESC LIMIT 1
        """, (user_id,)).fetchone()
    except Exception:
        note_row = None

    conn.close()

    # Build compact assessment
    lines = ["🧠 *Linda's Self-Assessment (auto-tracked):*"]
    lines.append(f"  • Accuracy (last {total} calls): {accuracy_pct:.0f}% correct")

    if best:
        bs, bd = best
        lines.append(f"  • Strongest: {bs} ({bd['correct']}/{bd['total']} correct)")
    if worst and worst != best:
        ws, wd = worst
        if wd["total"] >= 2:  # Only show if enough data
            lines.append(f"  • Weakest: {ws} ({wd['correct']}/{wd['total']} correct — be more conservative)")

    if note_row:
        note_text = note_row["note"].replace("\n", " ")[:200]
        lines.append(f"  • Lesson: \"{note_text}\"")

    # ── Failure Analysis (show when >= 5 classified losses exist) ──
    try:
        conn2 = _connect()
        loss_rows = conn2.execute("""
            SELECT failure_category, COUNT(*) as cnt FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND action = 'BUY'
              AND failure_category IS NOT NULL AND failure_category != 'WIN'
            GROUP BY failure_category ORDER BY cnt DESC
        """, (user_id,)).fetchall()
        conn2.close()
        if loss_rows and sum(r["cnt"] for r in loss_rows) >= 5:
            dist = ", ".join(f"{r['failure_category']}:{r['cnt']}" for r in loss_rows)
            lines.append(f"\n🔍 *Failure Analysis:* {dist}")
            top = loss_rows[0]["failure_category"]
            lessons = {
                "RSI_WRONG":    "RSI oversold alone is not enough — wait for MACD confirmation before entry.",
                "ENTRY_TIMING": "Valid setups but entering too early. Wait for the first green candle after the RSI trough.",
                "MACD_WRONG":   "MACD reversing quickly. Require volume_ratio ≥ 1.0 to filter weak momentum signals.",
                "STOP_HIT":     "Stops hitting on normal volatility. Consider widening ATR multiplier from 1.5× to 2.0×.",
            }
            if top in lessons:
                lines.append(f"  → *Lesson:* {lessons[top]}")
    except Exception as fa_err:
        log.debug("Failure analysis section failed (non-fatal): %s", fa_err)

    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════
#  Scheduled job helpers (called by APScheduler from app.py)
# ═══════════════════════════════════════════════════════════════

def get_all_active_user_ids() -> list[str]:
    """Return distinct user_ids that have had conversations in the last 60 days."""
    conn = _connect()
    rows = conn.execute("""
        SELECT DISTINCT user_id FROM conversations
        WHERE created_at >= datetime('now', '-60 days')
    """).fetchall()
    conn.close()
    return [r["user_id"] for r in rows]


def calculate_kelly_position(user_id: str, portfolio_total_usd: float) -> float:
    """
    Calculate optimal buy size using the Half-Kelly Criterion.

    Formula: f* = (p * b - q) / b  where:
      p = win rate (fraction of completed BUY trades with positive P&L)
      q = 1 - p (loss rate)
      b = avg_win_pct / avg_loss_pct (reward-to-risk ratio)
    Returns f*/2 (half-Kelly) to reduce variance while keeping ~75% of optimal growth.

    Hard constraints:
      floor = max($10, 2% of portfolio)
      cap   = min($50, 12% of portfolio)

    Requires 10+ completed BUY trades; returns $20 flat if insufficient data.
    Uses tracked_trades.final_pnl_pct (real executed P&L including stop-loss hits).
    """
    FALLBACK = 20.0
    try:
        conn = _connect()
        rows = conn.execute("""
            SELECT final_pnl_pct FROM tracked_trades
            WHERE user_id = ? AND status = 'completed' AND action = 'BUY'
              AND final_pnl_pct IS NOT NULL
            ORDER BY completed_at DESC LIMIT 50
        """, (user_id,)).fetchall()
        conn.close()

        if not rows or len(rows) < 10:
            log.info("[Kelly] Insufficient data (%d trades) — using flat $%.0f",
                     len(rows) if rows else 0, FALLBACK)
            return FALLBACK

        pnl  = [float(r["final_pnl_pct"]) for r in rows]
        wins = [p for p in pnl if p > 0]
        loss = [abs(p) for p in pnl if p <= 0]

        if not wins or not loss:
            log.info("[Kelly] No wins or no losses in sample — using flat $%.0f", FALLBACK)
            return FALLBACK

        p = len(wins) / len(pnl)
        q = 1.0 - p
        b = (sum(wins) / len(wins)) / (sum(loss) / len(loss))

        kelly_f = (p * b - q) / b
        half_f  = max(0.0, kelly_f / 2.0)

        floor = max(10.0, portfolio_total_usd * 0.02)
        cap   = min(50.0, portfolio_total_usd * 0.12)
        size  = max(floor, min(cap, half_f * portfolio_total_usd))

        log.info("[Kelly] p=%.2f b=%.2f f*=%.4f half=%.4f raw=$%.2f → $%.2f (portfolio=$%.2f)",
                 p, b, kelly_f, half_f, half_f * portfolio_total_usd, size, portfolio_total_usd)
        return round(size, 2)

    except Exception as exc:
        log.warning("[Kelly] Calculation failed — using fallback $%.0f: %s", FALLBACK, exc)
        return FALLBACK


def classify_completed_trade(trade_id: int, user_id: str) -> str | None:
    """
    Classify why a trade succeeded or failed. Updates tracked_trades.failure_category.

    Categories:
      WIN          — profitable exit (fast path, no LLM)
      STOP_HIT     — stop triggered by normal volatility, entry logic was valid
      RSI_WRONG    — RSI oversold but price continued declining
      MACD_WRONG   — MACD bullish at entry but reversed within 48h
      NEWS_EVENT   — post-entry bad news (unpredictable at entry time)
      ENTRY_TIMING — valid setup but entered too early in the move
      MARKET_CRASH — broad market selloff affected all coins simultaneously
      MANUAL_EXIT  — trade closed early by user request

    Runs synchronously. Call via classify_completed_trade_async() to avoid blocking.
    """
    VALID_CATEGORIES = {
        "STOP_HIT", "RSI_WRONG", "MACD_WRONG", "NEWS_EVENT",
        "ENTRY_TIMING", "MARKET_CRASH", "MANUAL_EXIT",
    }
    try:
        conn = _connect()
        trade = conn.execute("""
            SELECT id, symbol, notes, exit_reason, final_pnl_pct, created_at, completed_at
            FROM tracked_trades WHERE id = ? AND user_id = ? AND status = 'completed'
        """, (trade_id, user_id)).fetchone()
        conn.close()
        if not trade:
            log.warning("[classify_trade] Trade #%d not found for user %s", trade_id, user_id)
            return None

        pnl = float(trade["final_pnl_pct"] or 0)

        # Fast path — WIN requires no LLM
        if pnl > 0:
            conn = _connect()
            conn.execute("UPDATE tracked_trades SET failure_category = 'WIN' WHERE id = ?", (trade_id,))
            conn.commit()
            conn.close()
            log.info("[classify_trade] #%d %s → WIN (%.2f%%)", trade_id, trade["symbol"], pnl)
            return "WIN"

        # Loss — use LLM for classification
        try:
            from datetime import datetime, timezone as _tz
            created   = datetime.strptime(trade["created_at"],  "%Y-%m-%d %H:%M:%S").replace(tzinfo=_tz.utc)
            completed = datetime.strptime(trade["completed_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=_tz.utc)
            hold_days = (completed - created).days
        except Exception:
            hold_days = -1

        user_msg = (
            f"Trade: {trade['symbol']} | Loss: {pnl:.2f}% | Held: {hold_days} days\n"
            f"Entry notes: {(trade['notes'] or 'none')[:200]}\n"
            f"Exit reason: {(trade['exit_reason'] or 'none')[:200]}"
        )
        system_msg = (
            "You are a trade post-mortem classifier for a crypto trading bot. "
            "Return ONLY valid JSON with this exact structure: "
            '{"category":"<STOP_HIT|RSI_WRONG|MACD_WRONG|NEWS_EVENT|ENTRY_TIMING|MARKET_CRASH|MANUAL_EXIT>",'
            '"one_line_reason":"<max 80 chars>"}\n\n'
            "STOP_HIT=normal volatility triggered stop (entry logic was sound), "
            "RSI_WRONG=RSI showed oversold but price kept falling, "
            "MACD_WRONG=MACD was bullish at entry but reversed within 48h, "
            "NEWS_EVENT=bad news emerged after entry (unknowable at entry time), "
            "ENTRY_TIMING=valid setup but entered too early, price dipped further first, "
            "MARKET_CRASH=broad simultaneous market drop (Bitcoin-led selloff), "
            "MANUAL_EXIT=user closed the trade before thesis resolved. "
            "Return ONLY the JSON — no markdown, no explanation."
        )

        category = "STOP_HIT"  # safe default if LLM fails
        try:
            from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, MODEL_BACKGROUND
            import json as _json
            from openai import OpenAI
            client = OpenAI(
                api_key=OPENROUTER_API_KEY,
                base_url=OPENROUTER_BASE_URL,
                default_headers={
                    "HTTP-Referer": "https://linda-financial-advisor.local",
                    "X-Title": "Linda Trade Classifier",
                },
            )
            resp = client.chat.completions.create(
                model=MODEL_BACKGROUND,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user",   "content": user_msg},
                ],
                temperature=0.0,
                max_tokens=120,
            )
            raw = resp.choices[0].message.content.strip()
            # Strip any markdown fences
            if raw.startswith("```"):
                raw = raw.split("```")[1].lstrip("json").strip()
            parsed = _json.loads(raw)
            cat = parsed.get("category", "").upper()
            if cat in VALID_CATEGORIES:
                category = cat
        except Exception as llm_err:
            log.warning("[classify_trade] LLM call failed for #%d: %s", trade_id, llm_err)

        conn = _connect()
        conn.execute("UPDATE tracked_trades SET failure_category = ? WHERE id = ?", (category, trade_id))
        conn.commit()
        conn.close()
        log.info("[classify_trade] #%d %s → %s", trade_id, trade["symbol"], category)
        return category

    except Exception as exc:
        log.error("[classify_trade] Unexpected error for #%d: %s", trade_id, exc)
        return None


def classify_completed_trade_async(trade_id: int, user_id: str) -> None:
    """
    Fire-and-forget wrapper: run classify_completed_trade in a background daemon thread.
    Safe to call from _auto_complete_tracked_trade() and _execute_sell() — non-blocking.
    """
    import threading
    threading.Thread(
        target=classify_completed_trade,
        args=(trade_id, user_id),
        daemon=True,
        name=f"classify_trade_{trade_id}",
    ).start()
    log.debug("[classify_trade] Background thread started for trade #%d", trade_id)


def daily_trade_update_all_users() -> None:
    """Scheduled daily: update all active tracked trades with latest prices."""
    from services.memory import update_all_tracked_trades

    log.info("📅 [Scheduled] Running daily trade update...")
    user_ids = get_all_active_user_ids()
    for uid in user_ids:
        try:
            update_all_tracked_trades(uid)
        except Exception as exc:
            log.error("Daily trade update failed for %s: %s", uid, exc)
    log.info("📅 [Scheduled] Daily trade update complete for %d users", len(user_ids))


def weekly_check_outcomes_all_users() -> None:
    """Scheduled weekly: check recommendation outcomes for all active users."""
    log.info("📅 [Scheduled] Running weekly outcome check...")
    user_ids = get_all_active_user_ids()
    for uid in user_ids:
        try:
            check_recommendation_outcomes(uid)
        except Exception as exc:
            log.error("Weekly outcome check failed for %s: %s", uid, exc)
    log.info("📅 [Scheduled] Weekly outcome check complete for %d users", len(user_ids))


def compact_weekly_memory(user_id: str) -> None:
    """
    Compress the last 7 days of conversation history into a bullet-point summary
    and save it to pinned_facts as 'weekly_memory_summary'.

    Runs once per week (Sunday 06:00 UTC). Uses MODEL_BACKGROUND (Gemini Flash Lite).
    Summary is injected automatically into Tier 1 of smart_context() on next call.
    Cost: ~$0.0001 per run (one cheap LLM call).
    """
    from services.memory import _connect, get_conversation_history, set_pinned_fact
    from datetime import datetime, timezone, timedelta
    from config import MODEL_BACKGROUND, OPENROUTER_API_KEY, OPENROUTER_BASE_URL

    conn = _connect()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

    # Fetch conversations from the last 7 days
    rows = conn.execute(
        """SELECT role, content, created_at FROM conversations
           WHERE user_id = ? AND created_at >= ?
           ORDER BY created_at ASC""",
        (user_id, cutoff),
    ).fetchall()
    conn.close()

    if not rows or len(rows) < 4:
        log.info("[COMPACT] Not enough conversation history for %s — skipping", user_id)
        return

    # Build conversation text (truncate each message to keep tokens low)
    convo_text = "\n".join(
        f"{'Yaseen' if r['role'] == 'user' else 'Linda'}: {r['content'][:200]}"
        for r in rows
    )
    if len(convo_text) > 8000:
        convo_text = convo_text[:8000] + "\n[truncated]"

    prompt = (
        "The following is a week of trading conversations between Yaseen and his AI advisor Linda.\n"
        "Summarize the key points in 5 bullet points max. Each bullet ≤ 20 words.\n"
        "Focus on: coins discussed, buy/sell decisions made, portfolio concerns, goals mentioned.\n"
        "Be concise and factual. No filler.\n\n"
        f"CONVERSATION:\n{convo_text}\n\nSUMMARY:"
    )

    try:
        import requests as _req
        resp = _req.post(
            f"{OPENROUTER_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
            json={
                "model": MODEL_BACKGROUND,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 250,
                "temperature": 0.3,
            },
            timeout=30,
        )
        resp.raise_for_status()
        summary = resp.json()["choices"][0]["message"]["content"].strip()
        set_pinned_fact(user_id, "weekly_memory_summary", summary)
        log.info("[COMPACT] Weekly memory compacted for %s (%d chars)", user_id, len(summary))
    except Exception as exc:
        log.error("[COMPACT] Failed to compact memory for %s: %s", user_id, exc)


def compact_weekly_memory_all_users() -> None:
    """Scheduled weekly (Sunday 06:00 UTC): compact conversation memory for all users."""
    log.info("📅 [Scheduled] Running weekly memory compaction...")
    user_ids = get_all_active_user_ids()
    for uid in user_ids:
        try:
            compact_weekly_memory(uid)
        except Exception as exc:
            log.error("Weekly memory compaction failed for %s: %s", uid, exc)
    log.info("📅 [Scheduled] Weekly memory compaction complete for %d users", len(user_ids))


def monthly_generate_learning_all_users() -> None:
    """Scheduled monthly: generate learning notes for all active users."""
    log.info("📅 [Scheduled] Running monthly learning note generation...")
    user_ids = get_all_active_user_ids()
    for uid in user_ids:
        try:
            generate_learning_note(uid)
        except Exception as exc:
            log.error("Monthly learning note failed for %s: %s", uid, exc)
        try:
            send_monthly_performance_review(uid)
        except Exception as exc:
            log.error("Monthly performance review failed for %s: %s", uid, exc)
    log.info("📅 [Scheduled] Monthly learning complete for %d users", len(user_ids))


# ═══════════════════════════════════════════════════════════════
#  Function 4 — Monthly performance review (Telegram summary)
# ═══════════════════════════════════════════════════════════════

def send_monthly_performance_review(user_id: str) -> str:
    """
    Generate and send a monthly performance review to Yaseen via Telegram.
    Called after generate_learning_note() runs on the 1st of each month.

    Returns the review message text.
    """
    conn = _connect()

    # ── 1. Recommendation outcomes for last 30 days ──────────
    try:
        outcomes = conn.execute("""
            SELECT symbol, action, outcome_7d, pnl_7d_pct
            FROM recommendation_outcomes
            WHERE user_id = ?
              AND recommended_at >= datetime('now', '-30 days')
              AND outcome_7d IS NOT NULL
            ORDER BY recommended_at DESC
        """, (user_id,)).fetchall()
    except Exception as exc:
        log.warning("Could not fetch recommendation_outcomes for %s: %s", user_id, exc)
        outcomes = []

    # ── 2. Calculate stats ────────────────────────────────────
    total_recs = len(outcomes)
    wins       = sum(1 for o in outcomes if o["outcome_7d"] == "correct")
    losses     = sum(1 for o in outcomes if o["outcome_7d"] == "incorrect")
    win_rate   = round((wins / total_recs * 100), 1) if total_recs > 0 else 0.0

    # Average P&L across all tracked outcomes
    pnl_values = [o["pnl_7d_pct"] for o in outcomes if o["pnl_7d_pct"] is not None]
    avg_pnl    = round(sum(pnl_values) / len(pnl_values), 2) if pnl_values else 0.0

    # Best and worst symbol by average P&L
    symbol_pnls: dict[str, list[float]] = {}
    for o in outcomes:
        sym = o["symbol"]
        pnl = o["pnl_7d_pct"]
        if pnl is not None:
            symbol_pnls.setdefault(sym, []).append(pnl)

    best_symbol  = None
    best_pnl     = None
    worst_symbol = None
    worst_pnl    = None

    if symbol_pnls:
        sym_avg = {sym: round(sum(vals) / len(vals), 2) for sym, vals in symbol_pnls.items()}
        best_sym_name  = max(sym_avg, key=lambda s: sym_avg[s])
        worst_sym_name = min(sym_avg, key=lambda s: sym_avg[s])
        best_symbol  = best_sym_name
        best_pnl     = sym_avg[best_sym_name]
        worst_symbol = worst_sym_name
        worst_pnl    = sym_avg[worst_sym_name]

    # ── 3. Latest learning note ───────────────────────────────
    learning_note_text = None
    try:
        note_row = conn.execute("""
            SELECT note FROM linda_learning_notes
            WHERE user_id = ?
            ORDER BY created_at DESC LIMIT 1
        """, (user_id,)).fetchone()
        if note_row:
            learning_note_text = note_row["note"]
    except Exception as exc:
        log.warning("Could not fetch learning note for %s: %s", user_id, exc)

    # ── 4. Order count for this month ─────────────────────────
    order_count = 0
    try:
        order_row = conn.execute("""
            SELECT COUNT(*) AS cnt FROM order_log
            WHERE user_id = ?
              AND created_at >= datetime('now', '-30 days')
        """, (user_id,)).fetchone()
        if order_row:
            order_count = int(order_row["cnt"])
    except Exception as exc:
        log.warning("Could not fetch order_log count for %s: %s", user_id, exc)

    conn.close()

    # ── 5. Format Telegram message ────────────────────────────
    pnl_sign    = "+" if avg_pnl >= 0 else ""
    best_str    = f"{best_symbol} ({'+' if best_pnl >= 0 else ''}{best_pnl}%)"  if best_symbol  else "N/A"
    worst_str   = f"{worst_symbol} ({'+' if worst_pnl >= 0 else ''}{worst_pnl}%)" if worst_symbol else "N/A"

    if learning_note_text:
        learning_section = learning_note_text[:800]   # Telegram-friendly length
    else:
        learning_section = "No mistakes this month — keep it up!"

    if total_recs == 0:
        results_section = (
            "• No recommendations tracked yet this month.\n"
            "• Ask me for trading advice and I'll start scoring myself!"
        )
    else:
        results_section = (
            f"• Win rate: {win_rate}% ({wins} wins / {losses} losses)\n"
            f"• Total recommendations: {total_recs}\n"
            f"• Average P&L: {pnl_sign}{avg_pnl}%\n"
            f"• Best asset: {best_str}\n"
            f"• Worst asset: {worst_str}\n"
            f"• Orders executed: {order_count}"
        )

    message = (
        "📊 *Linda's Monthly Performance Review*\n\n"
        "💰 *Trading Results (Last 30 Days)*\n"
        f"{results_section}\n\n"
        "🧠 *Lessons Learned This Month*\n"
        f"{learning_section}\n\n"
        "🎯 *Strategy Adjustments*\n"
        "Linda has updated her internal approach based on this month's data.\n\n"
        "— Linda 📊"
    )

    # ── 6. Send via Telegram ──────────────────────────────────
    try:
        from services.telegram_handler import send_message
        from config import TELEGRAM_ALLOWED_CHAT_ID
        send_message(TELEGRAM_ALLOWED_CHAT_ID, message)
        log.info("Monthly performance review sent to Telegram for user %s", user_id)
    except Exception as exc:
        log.error("Failed to send monthly review Telegram message for %s: %s", user_id, exc)

    return message
