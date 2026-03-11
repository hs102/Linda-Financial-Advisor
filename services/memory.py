"""
Persistent memory service using SQLite.

Tables:
  conversations       — full message log (user + assistant)
  conversations_fts   — FTS5 BM25 index over conversations for smart retrieval
  portfolio_snapshots — per-message portfolio state captured from screenshots
  recommendations     — every BUY/SELL/HOLD Linda has made
  pinned_facts        — key-value store for always-relevant facts (portfolio value, etc.)

Smart context system:
  smart_context(user_id, query) builds a token-efficient memory block using
  4 tiers: pinned facts → recent turns → BM25-relevant history → symbol-filtered recs.
  Total budget ~600 tokens vs naively dumping 30 messages (~3000+ tokens).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import DB_PATH

log = logging.getLogger(__name__)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    """Create all tables and indexes if they don't exist."""
    conn = _connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     TEXT    NOT NULL,
            role        TEXT    NOT NULL,
            content     TEXT    NOT NULL,
            created_at  TEXT    NOT NULL
        );

        -- FTS5 BM25 index for smart memory retrieval
        CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
            conv_id    UNINDEXED,
            user_id    UNINDEXED,
            role       UNINDEXED,
            created_at UNINDEXED,
            content                   -- only this column is indexed for search
        );

        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     TEXT    NOT NULL,
            holdings    TEXT    NOT NULL,
            total_value REAL,
            created_at  TEXT    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS recommendations (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     TEXT    NOT NULL,
            symbol      TEXT    NOT NULL,
            action      TEXT    NOT NULL,
            reasoning   TEXT,
            price_at_rec REAL,
            created_at  TEXT    NOT NULL
        );

        -- Key-value store for always-relevant facts (auto-updated)
        CREATE TABLE IF NOT EXISTS pinned_facts (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    TEXT    NOT NULL,
            key        TEXT    NOT NULL,
            value      TEXT    NOT NULL,
            updated_at TEXT    NOT NULL,
            UNIQUE(user_id, key)
        );

        CREATE INDEX IF NOT EXISTS idx_conv_user   ON conversations(user_id);
        CREATE INDEX IF NOT EXISTS idx_snap_user   ON portfolio_snapshots(user_id);
        CREATE INDEX IF NOT EXISTS idx_rec_user    ON recommendations(user_id);
        CREATE INDEX IF NOT EXISTS idx_facts_user  ON pinned_facts(user_id);
        """
    )
    conn.commit()
    # One-time backfill of FTS index from existing conversations
    _fts_backfill(conn)
    conn.close()
    log.info("Database initialised at %s", DB_PATH)


def _fts_backfill(conn: sqlite3.Connection) -> None:
    """Populate FTS index from existing conversations if FTS is empty."""
    try:
        fts_count = conn.execute("SELECT COUNT(*) FROM conversations_fts").fetchone()[0]
        if fts_count == 0:
            conv_count = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if conv_count > 0:
                conn.execute("""
                    INSERT INTO conversations_fts(conv_id, user_id, role, created_at, content)
                    SELECT id, user_id, role, created_at, content FROM conversations
                """)
                conn.commit()
                log.info("FTS5 index backfilled with %d existing messages", conv_count)
    except Exception as exc:
        log.warning("FTS backfill failed (non-fatal): %s", exc)


# ═══════════════════════════════════════════════════════════════
#  Conversation history
# ═══════════════════════════════════════════════════════════════

def save_message(user_id: str, role: str, content: str) -> None:
    """Save a message and index it in FTS5 for smart retrieval."""
    conn = _connect()
    cur = conn.execute(
        "INSERT INTO conversations (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
        (user_id, role, content, _now()),
    )
    row_id = cur.lastrowid
    # Mirror into FTS index
    try:
        conn.execute(
            "INSERT INTO conversations_fts(conv_id, user_id, role, created_at, content) VALUES (?, ?, ?, ?, ?)",
            (row_id, user_id, role, _now(), content),
        )
    except Exception as exc:
        log.warning("FTS insert failed (non-fatal): %s", exc)
    conn.commit()
    conn.close()


def get_conversation_history(user_id: str, limit: int = 20) -> list[dict[str, str]]:
    """Return the most recent `limit` messages for a user, oldest first."""
    conn = _connect()
    rows = conn.execute(
        "SELECT role, content, created_at FROM conversations "
        "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    conn.close()
    return [{"role": r["role"], "content": r["content"], "created_at": r["created_at"]} for r in reversed(rows)]


def get_conversation_summary(user_id: str, limit: int = 50) -> str:
    """Legacy helper — kept for compatibility. Prefer smart_context()."""
    history = get_conversation_history(user_id, limit)
    if not history:
        return "No previous conversation history with this user."
    lines = []
    for msg in history:
        prefix = "User" if msg["role"] == "user" else "Linda"
        lines.append(f"[{msg['created_at']}] {prefix}: {msg['content'][:300]}")
    return "\n".join(lines)


_STOP_WORDS = {
    'the','a','an','is','are','was','were','be','been','being','have','has','had',
    'do','does','did','will','would','could','should','may','might','can','shall',
    'i','you','he','she','it','we','they','me','him','her','us','them',
    'my','your','his','its','our','their','this','that','these','those',
    'to','of','in','for','on','with','at','by','from','into','about','between',
    'and','or','but','not','no','nor','so','yet','both','either','neither',
    'what','which','who','whom','when','where','why','how','all','any','each',
    'few','more','most','other','some','such','same','than','then','there',
    'right','now','just','get','go','give','please','tell','think','know','want',
    'll','re','ve','don','doesn','didn','won','wouldn','couldn','shouldn',
}

def fts_search(user_id: str, query: str, limit: int = 5) -> list[dict[str, str]]:
    """
    BM25 full-text search over this user's conversation history.
    Strips stop words and searches with OR so partial matches rank well.
    """
    if not query.strip():
        return []
    # Tokenize and remove stop words + punctuation
    tokens = re.sub(r'[^\w\s]', ' ', query).lower().split()
    meaningful = [t for t in tokens if t not in _STOP_WORDS and len(t) > 2]
    if not meaningful:
        return []
    fts_query = " OR ".join(meaningful)  # FTS5 OR for any-term matching

    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT role, content, created_at
            FROM conversations_fts
            WHERE user_id = ? AND conversations_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (user_id, fts_query, limit),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"], "created_at": r["created_at"]} for r in rows]
    except Exception as exc:
        log.warning("FTS search failed (non-fatal): %s", exc)
        return []
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════
#  Pinned facts — always-relevant key-value store
# ═══════════════════════════════════════════════════════════════

def set_pinned_fact(user_id: str, key: str, value: str) -> None:
    """Upsert a pinned fact. These always appear in the system prompt."""
    conn = _connect()
    conn.execute(
        """
        INSERT INTO pinned_facts(user_id, key, value, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, key) DO UPDATE
            SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (user_id, key, str(value), _now()),
    )
    conn.commit()
    conn.close()


def get_pinned_facts(user_id: str) -> dict[str, str]:
    """Return all pinned facts for a user."""
    conn = _connect()
    rows = conn.execute(
        "SELECT key, value FROM pinned_facts WHERE user_id = ? ORDER BY updated_at DESC",
        (user_id,),
    ).fetchall()
    conn.close()
    return {r["key"]: r["value"] for r in rows}


# ═══════════════════════════════════════════════════════════════
#  Smart context builder  ★ main function for the agent ★
# ═══════════════════════════════════════════════════════════════

_KNOWN_TICKERS = re.compile(r'\b([A-Z]{2,5})\b')

def smart_context(user_id: str, query: str = "") -> str:
    """
    Build a token-efficient memory context block for injection into
    the system prompt.  Budget: ~2500 chars ≈ 625 tokens.

    Tier 1 — Pinned facts   (always, ~300 chars):
              last portfolio value/symbols/date, risk profile, etc.
    Tier 2 — Recent turns   (always, last 6 msgs, ~800 chars):
              conversational continuity.
    Tier 3 — BM25 relevant  (dynamic, ~800 chars):
              past messages that keyword-match the current query.
    Tier 4 — Symbol-filtered recs (dynamic, ~600 chars):
              only recommendations for tickers in query or portfolio.
    """
    sections: list[str] = []

    # ── Tier 1: Pinned facts ─────────────────────────────────
    facts = get_pinned_facts(user_id)
    if facts:
        LABEL = {
            "last_portfolio_value":   "💰 Binance Portfolio Value (live)",
            "last_portfolio_date":    "📅 Last Binance Sync",
            "last_portfolio_symbols": "🪙  Binance Holdings",
            "t212_total_value":       "📈 Trading 212 Value (live)",
            "t212_symbols":           "🏦 T212 Holdings",
            "t212_unrealized_pnl":    "💹 T212 Unrealized P&L",
            "risk_profile":           "⚖️  Risk Profile",
        }
        lines = ["📌 *Yaseen's Key Facts (always remembered):*"]
        for key, val in facts.items():
            label = LABEL.get(key, key.replace("_", " ").title())
            lines.append(f"  • {label}: {val}")
        sections.append("\n".join(lines))

    # ── Tier 2: Recent turns (last 6 messages) ───────────────
    recent = get_conversation_history(user_id, limit=6)
    if recent:
        lines = ["💬 *Recent Conversation:*"]
        for msg in recent:
            prefix = "Yaseen" if msg["role"] == "user" else "Linda"
            text = msg["content"][:280].replace("\n", " ")
            lines.append(f"  [{msg['created_at'][11:16]}] {prefix}: {text}")
        sections.append("\n".join(lines))

    # ── Tier 3: BM25 relevant past messages ──────────────────
    if query:
        hits = fts_search(user_id, query, limit=5)
        # Exclude messages already shown in recent turns
        recent_set = {m["content"] for m in recent}
        relevant = [h for h in hits if h["content"] not in recent_set][:3]
        if relevant:
            lines = ["🔍 *Relevant Past Context (matched your question):*"]
            for msg in relevant:
                prefix = "Yaseen" if msg["role"] == "user" else "Linda"
                text = msg["content"][:220].replace("\n", " ")
                lines.append(f"  [{msg['created_at'][:10]}] {prefix}: {text}")
            sections.append("\n".join(lines))

    # ── Tier 4: Symbol-filtered recommendations ───────────────
    # Extract tickers from the current query + from pinned portfolio symbols
    query_syms: set[str] = set(_KNOWN_TICKERS.findall(query.upper())) if query else set()
    portfolio_raw = facts.get("last_portfolio_symbols", "")
    portfolio_syms: set[str] = (
        {s.strip() for s in portfolio_raw.split(",") if s.strip()}
        if portfolio_raw else set()
    )
    target_syms = query_syms | portfolio_syms

    recs = get_past_recommendations(user_id, limit=30)
    relevant_recs = (
        [r for r in recs if r["symbol"] in target_syms][:5]
        if target_syms else recs[:3]
    )
    if relevant_recs:
        lines = ["📋 *Past Recommendations (relevant to current context):*"]
        for r in relevant_recs:
            emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(r["action"], "⚪")
            line = (
                f"  {emoji} {r['action']} {r['symbol']} "
                f"@ ${r['price_at_rec']:,.2f} on {r['created_at'][:10]}"
            )
            if r.get("reasoning"):
                line += f" — {r['reasoning'][:80]}"
            lines.append(line)
        sections.append("\n".join(lines))

    if not sections:
        return "No previous context with Yaseen yet — this is the first interaction."

    total = "\n\n".join(sections)
    log.debug("smart_context: %d chars for user %s (query: %s)", len(total), user_id, query[:40])
    return total


# ═══════════════════════════════════════════════════════════════
#  Portfolio snapshots
# ═══════════════════════════════════════════════════════════════

def save_portfolio_snapshot(user_id: str, holdings: list[dict[str, Any]], total_value: float = 0) -> None:
    """Persist a portfolio snapshot and auto-update pinned facts."""
    conn = _connect()
    conn.execute(
        "INSERT INTO portfolio_snapshots (user_id, holdings, total_value, created_at) VALUES (?, ?, ?, ?)",
        (user_id, json.dumps(holdings), total_value, _now()),
    )
    conn.commit()
    conn.close()

    # Auto-update pinned facts so they always appear in context
    symbols = ", ".join(h.get("symbol", "?") for h in holdings)
    set_pinned_fact(user_id, "last_portfolio_value",   f"${total_value:,.2f}")
    set_pinned_fact(user_id, "last_portfolio_date",    _now()[:10])
    set_pinned_fact(user_id, "last_portfolio_symbols", symbols)
    log.info("Pinned facts updated: portfolio $%.2f, symbols: %s", total_value, symbols)


def get_latest_portfolio(user_id: str) -> list[dict[str, Any]] | None:
    """Return the most recent portfolio snapshot holdings."""
    conn = _connect()
    row = conn.execute(
        "SELECT holdings FROM portfolio_snapshots WHERE user_id = ? ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    conn.close()
    return json.loads(row["holdings"]) if row else None


def get_portfolio_history(user_id: str, limit: int = 10) -> list[dict[str, Any]]:
    """Return recent portfolio snapshots for trend comparison."""
    conn = _connect()
    rows = conn.execute(
        "SELECT holdings, total_value, created_at FROM portfolio_snapshots "
        "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    conn.close()
    return [
        {"holdings": json.loads(r["holdings"]), "total_value": r["total_value"], "created_at": r["created_at"]}
        for r in rows
    ]


# ═══════════════════════════════════════════════════════════════
#  Recommendations log
# ═══════════════════════════════════════════════════════════════

def save_recommendation(user_id: str, symbol: str, action: str, reasoning: str = "", price: float = 0) -> None:
    """Log a recommendation Linda made."""
    conn = _connect()
    conn.execute(
        "INSERT INTO recommendations (user_id, symbol, action, reasoning, price_at_rec, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, symbol.upper(), action.upper(), reasoning, price, _now()),
    )
    conn.commit()
    conn.close()


def get_past_recommendations(user_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """Return the most recent recommendations for a user."""
    conn = _connect()
    rows = conn.execute(
        "SELECT symbol, action, reasoning, price_at_rec, created_at FROM recommendations "
        "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    conn.close()
    return [
        {
            "symbol": r["symbol"],
            "action": r["action"],
            "reasoning": r["reasoning"],
            "price_at_rec": r["price_at_rec"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def format_past_recommendations(user_id: str) -> str:
    """Legacy helper — kept for compatibility."""
    recs = get_past_recommendations(user_id, limit=15)
    if not recs:
        return "No past recommendations on record."
    lines = ["📋 *Past Recommendations:*"]
    for r in recs:
        emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(r["action"], "⚪")
        lines.append(f"  {emoji} {r['action']} {r['symbol']} @ ${r['price_at_rec']:,.2f} — {r['created_at'][:10]}")
    return "\n".join(lines)


# ── Internal helpers ─────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
