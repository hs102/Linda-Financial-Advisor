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

        -- ── Trade tracker ────────────────────────────────
        CREATE TABLE IF NOT EXISTS tracked_trades (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         TEXT    NOT NULL,
            symbol          TEXT    NOT NULL,
            asset_type      TEXT    NOT NULL,
            action          TEXT    NOT NULL,
            quantity        REAL    NOT NULL,
            entry_price     REAL    NOT NULL,
            entry_value     REAL    NOT NULL,
            target_weeks    INTEGER NOT NULL,
            withdraw_date   TEXT    NOT NULL,
            status          TEXT    DEFAULT 'active',
            notes           TEXT,
            created_at      TEXT    NOT NULL,
            last_checked_at TEXT,
            last_price      REAL,
            last_value      REAL,
            current_pnl     REAL,
            current_pnl_pct REAL,
            peak_price      REAL,
            lowest_price    REAL,
            exit_price       REAL,
            exit_reason      TEXT,
            completed_at     TEXT,
            final_pnl        REAL,
            final_pnl_pct    REAL,
            failure_category TEXT
        );

        CREATE TABLE IF NOT EXISTS trade_daily_logs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_id    INTEGER NOT NULL REFERENCES tracked_trades(id),
            logged_date TEXT    NOT NULL,
            price       REAL    NOT NULL,
            value       REAL    NOT NULL,
            pnl         REAL    NOT NULL,
            pnl_pct     REAL    NOT NULL,
            note        TEXT
        );

        -- ── Performance tracking ─────────────────────────
        CREATE TABLE IF NOT EXISTS recommendation_outcomes (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            recommendation_id INTEGER,
            user_id           TEXT    NOT NULL,
            symbol            TEXT    NOT NULL,
            action            TEXT    NOT NULL,
            recommended_at    TEXT    NOT NULL,
            price_at_rec      REAL    NOT NULL,
            price_7d          REAL,
            price_30d         REAL,
            outcome_7d        TEXT,
            outcome_30d       TEXT,
            pnl_7d_pct        REAL,
            pnl_30d_pct       REAL,
            checked_at        TEXT
        );

        CREATE TABLE IF NOT EXISTS linda_learning_notes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     TEXT    NOT NULL,
            note        TEXT    NOT NULL,
            category    TEXT,
            created_at  TEXT    NOT NULL
        );

        -- ── Daily net worth tracker ──────────────────────
        CREATE TABLE IF NOT EXISTS networth_daily (
            id                          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id                     TEXT    NOT NULL,
            date                        TEXT    NOT NULL,
            binance_usd                 REAL    DEFAULT 0,
            t212_usd                    REAL    DEFAULT 0,
            t212_usd_converted          REAL    DEFAULT 0,
            crypto_usd                  REAL    DEFAULT 0,
            stocks_usd                  REAL    DEFAULT 0,
            cash_usd                    REAL    DEFAULT 0,
            total_usd                   REAL    DEFAULT 0,
            total_bhd                   REAL    DEFAULT 0,
            usd_to_bhd_rate             REAL    DEFAULT 0.377,
            change_from_yesterday_usd   REAL    DEFAULT 0,
            change_from_yesterday_pct   REAL    DEFAULT 0,
            change_from_last_week_usd   REAL    DEFAULT 0,
            change_from_last_week_pct   REAL    DEFAULT 0,
            change_from_last_month_usd  REAL    DEFAULT 0,
            change_from_last_month_pct  REAL    DEFAULT 0,
            is_all_time_high            INTEGER DEFAULT 0,
            all_time_high_usd           REAL    DEFAULT 0,
            all_time_high_date          TEXT,
            holdings_snapshot           TEXT,
            crypto_symbols              TEXT,
            stock_symbols               TEXT,
            notes                       TEXT,
            created_at                  TEXT    NOT NULL,
            UNIQUE(user_id, date)
        );

        -- ── Model usage cost tracking ─────────────────────
        CREATE TABLE IF NOT EXISTS model_usage_log (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         TEXT,
            model_used      TEXT    NOT NULL,
            task_type       TEXT,
            query_preview   TEXT,
            created_at      TEXT    NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_trades_user    ON tracked_trades(user_id);
        CREATE INDEX IF NOT EXISTS idx_tradelog_trade  ON trade_daily_logs(trade_id);
        CREATE INDEX IF NOT EXISTS idx_outcomes_user   ON recommendation_outcomes(user_id);
        CREATE INDEX IF NOT EXISTS idx_learning_user   ON linda_learning_notes(user_id);
        CREATE INDEX IF NOT EXISTS idx_networth_user   ON networth_daily(user_id, date);
        CREATE INDEX IF NOT EXISTS idx_model_log_user  ON model_usage_log(user_id);

        -- ── Thinking model reasoning logs ──────────────
        CREATE TABLE IF NOT EXISTS thinking_logs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id             TEXT    NOT NULL,
            query               TEXT    NOT NULL,
            intent              TEXT,
            thinking_content    TEXT    NOT NULL,
            final_response      TEXT    NOT NULL,
            thinking_tokens_used INTEGER,
            output_tokens_used  INTEGER,
            model_used          TEXT,
            created_at          TEXT    NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_thinking_user ON thinking_logs(user_id);

        -- ── Debate logs (bull vs bear pre-trade analysis) ──
        CREATE TABLE IF NOT EXISTS debate_log (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         TEXT    NOT NULL,
            symbol          TEXT    NOT NULL,
            bull_case       TEXT,
            bear_case       TEXT,
            market_data     TEXT,
            triggered_by    TEXT,   -- 'conversational' or 'autonomous_scan'
            created_at      TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_debate_user ON debate_log(user_id);
        CREATE INDEX IF NOT EXISTS idx_debate_symbol ON debate_log(symbol);

        -- ── Order execution log (real + simulation) ─────
        CREATE TABLE IF NOT EXISTS order_log (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id             TEXT    NOT NULL,
            order_id            TEXT,
            symbol              TEXT    NOT NULL,
            side                TEXT    NOT NULL,      -- BUY or SELL
            order_type          TEXT    NOT NULL,      -- MARKET, LIMIT, OCO, SIM_MARKET
            quantity            REAL,
            price               REAL,                  -- requested price (NULL for market)
            executed_price      REAL,                  -- actual fill price
            executed_qty        REAL,
            total_usdt          REAL,
            status              TEXT,                  -- FILLED, REJECTED, CANCELLED, PENDING, SIM_FILLED
            error_message       TEXT,
            linda_reasoning     TEXT,                  -- why Linda made this trade
            is_simulation       INTEGER DEFAULT 0,     -- 0 = real, 1 = simulation
            created_at          TEXT    NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_order_log_user   ON order_log(user_id);
        CREATE INDEX IF NOT EXISTS idx_order_log_symbol ON order_log(user_id, symbol);

        -- ── Halal verdict cache ──────────────────────────────
        -- Caches verified halal/haram/questionable verdicts for crypto and stock symbols.
        -- Avoids re-running LLM lookups for known coins; seed data loaded at startup.
        CREATE TABLE IF NOT EXISTS halal_cache (
            symbol      TEXT    NOT NULL,
            asset_type  TEXT    NOT NULL DEFAULT 'crypto',
            status      TEXT    NOT NULL,   -- 'halal' | 'haram' | 'questionable'
            reason      TEXT,
            source      TEXT    DEFAULT 'static',   -- 'static' | 'llm' | 'manual'
            verified_at TEXT    NOT NULL,
            PRIMARY KEY (symbol, asset_type)
        );
        CREATE INDEX IF NOT EXISTS idx_halal_cache ON halal_cache(symbol);
        """
    )
    conn.commit()
    # ── Schema migrations (safe on every startup) ────────────
    try:
        conn.execute("ALTER TABLE tracked_trades ADD COLUMN failure_category TEXT")
        conn.commit()
        log.info("Migration: added failure_category column to tracked_trades")
    except Exception:
        pass  # Column already exists — normal after first run
    # ── Schema migrations (continued) ────────────────────────
    try:
        conn.execute("ALTER TABLE tracked_trades ADD COLUMN oco_order_list_id INTEGER")
        conn.commit()
        log.info("Migration: added oco_order_list_id column to tracked_trades")
    except Exception:
        pass  # Already exists
    # ── Seed halal cache with known verdicts ─────────────────
    _seed_halal_cache(conn)
    # One-time backfill of FTS index from existing conversations
    _fts_backfill(conn)
    conn.close()
    log.info("Database initialised at %s", DB_PATH)


def _seed_halal_cache(conn: sqlite3.Connection) -> None:
    """
    Seed halal_cache with known verdicts for common crypto/stocks.
    Uses INSERT OR IGNORE so existing overrides (source='manual'/'llm') are preserved.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    halal_crypto = [
        ("BTC",  "halal",        "Bitcoin — established PoW network, widely accepted as Halal by Islamic scholars"),
        ("ETH",  "halal",        "Ethereum — smart contract platform, considered Halal by most scholars"),
        ("BNB",  "halal",        "Binance Coin — exchange utility token, generally considered Halal"),
        ("SOL",  "halal",        "Solana — fast L1 blockchain, generally considered Halal"),
        ("XRP",  "halal",        "Ripple — cross-border payment network, considered Halal"),
        ("ADA",  "halal",        "Cardano — PoS blockchain, considered Halal"),
        ("AVAX", "halal",        "Avalanche — L1 blockchain, considered Halal"),
        ("LINK", "halal",        "Chainlink — oracle network, considered Halal"),
        ("MATIC","halal",        "Polygon — L2 scaling, considered Halal"),
        ("DOT",  "halal",        "Polkadot — multi-chain protocol, considered Halal"),
        ("NEAR", "halal",        "NEAR Protocol — L1 blockchain, considered Halal"),
        ("ARB",  "halal",        "Arbitrum — L2 scaling solution, considered Halal"),
        ("OP",   "halal",        "Optimism — L2 scaling solution, considered Halal"),
        ("ATOM", "halal",        "Cosmos — interoperability protocol, considered Halal"),
        ("LTC",  "halal",        "Litecoin — PoW network, considered Halal"),
        ("FIL",  "halal",        "Filecoin — decentralised storage, considered Halal"),
        ("RENDER","halal",       "Render Network — decentralised GPU rendering, considered Halal"),
        ("INJ",  "halal",        "Injective — DeFi L1 (derivatives exposure — screen for riba)"),
        ("FET",  "halal",        "Fetch.AI — AI agent network, considered Halal"),
        ("DOGE", "questionable", "Dogecoin — meme coin with no intrinsic utility; scholars divided on speculative assets"),
        ("SHIB", "questionable", "Shiba Inu — meme coin, highly speculative; questionable under AAOIFI principles"),
        ("PEPE", "questionable", "PEPE — purely speculative meme coin; questionable under Islamic finance principles"),
    ]
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO halal_cache(symbol, asset_type, status, reason, source, verified_at) VALUES (?,?,?,?,'static',?)",
            [(sym, "crypto", status, reason, now) for sym, status, reason in halal_crypto],
        )
        conn.commit()
    except Exception as exc:
        log.debug("_seed_halal_cache failed (non-fatal): %s", exc)


def get_halal_cache(symbol: str, asset_type: str = "crypto") -> dict | None:
    """
    Return cached halal verdict for a symbol, or None if not cached.
    Only returns entries verified within the last 30 days.
    """
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT status, reason, source, verified_at FROM halal_cache "
            "WHERE symbol = ? AND asset_type = ? AND verified_at >= ?",
            (symbol.upper(), asset_type.lower(), cutoff),
        ).fetchone()
        if row:
            return {"halal_status": row["status"], "reason": row["reason"],
                    "source": row["source"], "verified_at": row["verified_at"]}
        return None
    except Exception as exc:
        log.debug("get_halal_cache failed (non-fatal): %s", exc)
        return None
    finally:
        conn.close()


def save_halal_cache(symbol: str, status: str, reason: str,
                     asset_type: str = "crypto", source: str = "llm") -> None:
    """
    Save or update a halal verdict in the cache.
    source should be 'static', 'llm', or 'manual'.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO halal_cache(symbol, asset_type, status, reason, source, verified_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(symbol, asset_type) DO UPDATE SET "
            "status=excluded.status, reason=excluded.reason, source=excluded.source, verified_at=excluded.verified_at",
            (symbol.upper(), asset_type.lower(), status, reason, source, now),
        )
        conn.commit()
    except Exception as exc:
        log.warning("save_halal_cache failed (non-fatal): %s", exc)
    finally:
        conn.close()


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


def set_user_setting(user_id: str, key: str, value: str) -> None:
    """Persist a user preference (toggle etc.) using the pinned_facts store."""
    set_pinned_fact(user_id, f"setting:{key}", value)


def get_user_setting(user_id: str, key: str, default: str = "off") -> str:
    """Read a user preference; returns *default* if never set."""
    conn = _connect()
    row = conn.execute(
        "SELECT value FROM pinned_facts WHERE user_id = ? AND key = ?",
        (user_id, f"setting:{key}"),
    ).fetchone()
    conn.close()
    return row["value"] if row else default


# ═══════════════════════════════════════════════════════════════
#  Smart context builder  ★ main function for the agent ★
# ═══════════════════════════════════════════════════════════════

_KNOWN_TICKERS = re.compile(r'\b([A-Z]{2,5})\b')

_HEAVY_INTENTS = {"TRADE_ENTRY", "PORTFOLIO_ANALYSIS", "TRADE_EXIT", "PRICE_FORECAST"}


def get_trade_context_block(user_id: str) -> str:
    """
    Pull structured trading state from DB and format as a compact ~150-token string.
    Injected into Tier 0 of smart_context() only for heavy intents.
    Zero LLM cost — pure SQL + string formatting.
    """
    conn = _connect()
    lines: list[str] = []

    # 1. Active positions P&L
    try:
        rows = conn.execute(
            """SELECT symbol, entry_price, current_price, unrealized_pnl,
                      unrealized_pnl_pct, quantity_usd
               FROM tracked_trades
               WHERE user_id = ? AND status = 'active'
               ORDER BY unrealized_pnl_pct DESC""",
            (user_id,),
        ).fetchall()
        if rows:
            parts = []
            for r in rows:
                pct = r["unrealized_pnl_pct"] or 0.0
                pnl = r["unrealized_pnl"] or 0.0
                sign = "+" if pct >= 0 else ""
                parts.append(f"{r['symbol']} {sign}{pct:.1f}% (${pnl:+.0f})")
            lines.append("Active trades: " + " | ".join(parts))
        else:
            lines.append("Active trades: none")
    except Exception:
        lines.append("Active trades: unavailable")

    # 2. Net worth trend
    try:
        rows = conn.execute(
            """SELECT total_usd, recorded_at FROM networth_daily
               WHERE user_id = ? ORDER BY recorded_at DESC LIMIT 7""",
            (user_id,),
        ).fetchall()
        if rows:
            today_usd = rows[0]["total_usd"]
            wow_usd = rows[-1]["total_usd"] if len(rows) >= 7 else None
            dod_usd = rows[1]["total_usd"] if len(rows) >= 2 else None
            # ATH
            ath_row = conn.execute(
                "SELECT MAX(total_usd) as ath FROM networth_daily WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            ath = ath_row["ath"] if ath_row else today_usd
            drawdown = ((ath - today_usd) / ath * 100) if ath and ath > 0 else 0.0

            nw_parts = [f"Portfolio: ${today_usd:,.0f}"]
            if dod_usd:
                dod_chg = today_usd - dod_usd
                nw_parts.append(f"DoD: ${dod_chg:+,.0f}")
            if wow_usd:
                wow_chg = today_usd - wow_usd
                wow_pct = (wow_chg / wow_usd * 100) if wow_usd else 0
                nw_parts.append(f"WoW: ${wow_chg:+,.0f} ({wow_pct:+.1f}%)")
            nw_parts.append(f"ATH: ${ath:,.0f} | Drawdown: {drawdown:.1f}%")
            lines.append(" | ".join(nw_parts))
    except Exception:
        pass

    # 3. Recent trade stats (last 10 completed)
    try:
        rows = conn.execute(
            """SELECT symbol, final_pnl, unrealized_pnl_pct
               FROM tracked_trades
               WHERE user_id = ? AND status = 'completed'
               ORDER BY closed_at DESC LIMIT 10""",
            (user_id,),
        ).fetchall()
        if rows:
            wins = [r for r in rows if (r["final_pnl"] or 0) > 0]
            losses = [r for r in rows if (r["final_pnl"] or 0) <= 0]
            net = sum(r["final_pnl"] or 0 for r in rows)
            best = max(rows, key=lambda r: r["final_pnl"] or 0)
            worst = min(rows, key=lambda r: r["final_pnl"] or 0)
            lines.append(
                f"Last {len(rows)} trades: {len(wins)}W/{len(losses)}L | "
                f"Net: ${net:+.0f} | "
                f"Best: {best['symbol']} ${best['final_pnl']:+.0f} | "
                f"Worst: {worst['symbol']} ${worst['final_pnl']:+.0f}"
            )
    except Exception:
        pass

    conn.close()
    if not lines:
        return ""
    return "📊 *Trading Snapshot:*\n" + "\n".join(f"  • {l}" for l in lines)


def smart_context(user_id: str, query: str = "", intents: list | None = None) -> str:
    """
    Build a token-efficient memory context block for injection into
    the system prompt.  Budget: ~2500 chars ≈ 625 tokens (775 for heavy intents).

    Tier 0 — Self-assessment + trading snapshot (heavy intents only, ~400 chars):
              accuracy %, lessons, active P&L, net worth trend, recent trade stats.
    Tier 1 — Pinned facts   (always, ~300 chars):
              last portfolio value/symbols/date, risk profile, weekly summary.
    Tier 2 — Recent turns   (always, last 6 msgs, ~800 chars):
              conversational continuity.
    Tier 3 — BM25 relevant  (dynamic, ~800 chars):
              past messages that keyword-match the current query.
    Tier 4 — Symbol-filtered recs (dynamic, ~600 chars):
              only recommendations for tickers in query or portfolio.
    """
    sections: list[str] = []

    # ── Tier 0: Linda's self-assessment + trading snapshot ────
    try:
        from services.performance_tracker import get_linda_self_assessment
        assessment = get_linda_self_assessment(user_id)
        if assessment:
            sections.append(assessment)
    except Exception:
        pass

    # Trading snapshot — only for heavy intents (saves tokens for lite/standard)
    if intents and any(i in _HEAVY_INTENTS for i in intents):
        try:
            trade_block = get_trade_context_block(user_id)
            if trade_block:
                sections.append(trade_block)
        except Exception:
            pass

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
        lines = ["💬 *Recent Conversation (context only — DO NOT copy or repeat Linda's past responses):*"]
        for msg in recent:
            if msg["role"] == "user":
                prefix = "Yaseen"
                text = msg["content"][:280].replace("\n", " ")
            else:
                # Truncate Linda's past responses aggressively — just enough for context,
                # not enough to tempt the model into copy-pasting
                prefix = "Linda [PAST — DO NOT REPEAT]"
                text = msg["content"][:120].replace("\n", " ")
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

def save_order_log(
    user_id: str, symbol: str, side: str, order_type: str,
    quantity: float = 0, price: float = 0, executed_price: float = 0,
    executed_qty: float = 0, total_usdt: float = 0, status: str = "PENDING",
    order_id: str = "", error_message: str = "", linda_reasoning: str = "",
    is_simulation: int = 0,
) -> int:
    """Log an order attempt (both real and simulated) to the order_log table."""
    conn = _connect()
    cur = conn.execute(
        """INSERT INTO order_log
           (user_id, order_id, symbol, side, order_type, quantity, price,
            executed_price, executed_qty, total_usdt, status, error_message,
            linda_reasoning, is_simulation, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, order_id, symbol.upper(), side.upper(), order_type.upper(),
         quantity, price, executed_price, executed_qty, total_usdt, status,
         error_message, linda_reasoning, is_simulation, _now()),
    )
    row_id = cur.lastrowid
    conn.commit()
    conn.close()
    return row_id


def get_order_history(user_id: str, symbol: str = "", limit: int = 20) -> list[dict]:
    """Return recent orders from order_log, optionally filtered by symbol."""
    conn = _connect()
    if symbol:
        rows = conn.execute(
            "SELECT * FROM order_log WHERE user_id=? AND symbol=? ORDER BY id DESC LIMIT ?",
            (user_id, symbol.upper(), limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM order_log WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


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


# ═══════════════════════════════════════════════════════════════
#  Trade tracker
# ═══════════════════════════════════════════════════════════════

def create_tracked_trade(
    user_id: str, symbol: str, asset_type: str, quantity: float,
    entry_price: float, target_weeks: int, notes: str = "",
    oco_order_list_id: int = None,
) -> dict[str, Any]:
    """Create a new tracked trade and return its details."""
    from datetime import timedelta

    entry_value = quantity * entry_price
    withdraw_date = (
        datetime.now(timezone.utc) + timedelta(weeks=target_weeks)
    ).strftime("%Y-%m-%d")

    conn = _connect()
    cur = conn.execute("""
        INSERT INTO tracked_trades
            (user_id, symbol, asset_type, action, quantity, entry_price, entry_value,
             target_weeks, withdraw_date, status, notes, created_at,
             peak_price, lowest_price, last_price, last_value, oco_order_list_id)
        VALUES (?, ?, ?, 'BUY', ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)
    """, (
        user_id, symbol.upper(), asset_type.lower(), quantity,
        entry_price, entry_value, target_weeks, withdraw_date,
        notes, _now(), entry_price, entry_price, entry_price, entry_value,
        oco_order_list_id,
    ))
    trade_id = cur.lastrowid
    conn.commit()
    conn.close()

    # Calculate target levels
    target_10 = entry_price * 1.10
    target_20 = entry_price * 1.20
    target_30 = entry_price * 1.30

    log.info("Tracked trade created: #%d %s %s @ $%.4f x %.4f",
             trade_id, symbol.upper(), asset_type, entry_price, quantity)

    return {
        "trade_id": trade_id,
        "symbol": symbol.upper(),
        "asset_type": asset_type,
        "quantity": quantity,
        "entry_price": entry_price,
        "entry_value": round(entry_value, 2),
        "withdraw_date": withdraw_date,
        "target_weeks": target_weeks,
        "price_for_10pct": round(target_10, 4),
        "price_for_20pct": round(target_20, 4),
        "price_for_30pct": round(target_30, 4),
    }


def update_all_tracked_trades(user_id: str) -> list[dict[str, Any]]:
    """
    Update all active trades with current prices.
    Returns list of updated trade summaries.
    """
    from services.crypto_prices import get_price as get_crypto_price_data
    from services.stock_prices import get_stock_price as get_stock_price_data

    conn = _connect()
    trades = conn.execute("""
        SELECT id, symbol, asset_type, quantity, entry_price, entry_value,
               peak_price, lowest_price, withdraw_date
        FROM tracked_trades
        WHERE user_id = ? AND status = 'active'
    """, (user_id,)).fetchall()

    results = []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for trade in trades:
        # Fetch current price
        try:
            if trade["asset_type"] == "stock":
                price_data = get_stock_price_data(trade["symbol"])
            else:
                price_data = get_crypto_price_data(trade["symbol"])
        except Exception as exc:
            log.warning("Price fetch failed for tracked trade %s: %s", trade["symbol"], exc)
            continue

        if not price_data:
            continue

        current_price = price_data.get("price", 0)
        if not current_price:
            continue

        current_value = trade["quantity"] * current_price
        pnl = current_value - trade["entry_value"]
        pnl_pct = ((current_price - trade["entry_price"]) / trade["entry_price"]) * 100

        peak = max(trade["peak_price"] or current_price, current_price)
        lowest = min(trade["lowest_price"] or current_price, current_price)

        # Update tracked_trades
        conn.execute("""
            UPDATE tracked_trades
            SET last_checked_at = ?, last_price = ?, last_value = ?,
                current_pnl = ?, current_pnl_pct = ?,
                peak_price = ?, lowest_price = ?
            WHERE id = ?
        """, (_now(), current_price, round(current_value, 2),
              round(pnl, 2), round(pnl_pct, 2), peak, lowest, trade["id"]))

        # Insert daily log (skip if already logged today)
        existing_log = conn.execute("""
            SELECT id FROM trade_daily_logs
            WHERE trade_id = ? AND logged_date = ?
        """, (trade["id"], today)).fetchone()

        if not existing_log:
            conn.execute("""
                INSERT INTO trade_daily_logs
                    (trade_id, logged_date, price, value, pnl, pnl_pct)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (trade["id"], today, current_price, round(current_value, 2),
                  round(pnl, 2), round(pnl_pct, 2)))

        results.append({
            "trade_id": trade["id"],
            "symbol": trade["symbol"],
            "entry_price": trade["entry_price"],
            "current_price": current_price,
            "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl_pct, 2),
            "peak_price": peak,
            "lowest_price": lowest,
            "withdraw_date": trade["withdraw_date"],
        })

    conn.commit()
    conn.close()
    return results


def get_trade_report(
    user_id: str, symbol: str | None = None,
) -> list[dict[str, Any]]:
    """
    Get detailed report of active trades, optionally filtered by symbol.
    Includes last 7 daily logs for each trade.
    """
    conn = _connect()

    if symbol:
        trades = conn.execute("""
            SELECT * FROM tracked_trades
            WHERE user_id = ? AND status = 'active' AND symbol = ?
            ORDER BY created_at DESC
        """, (user_id, symbol.upper())).fetchall()
    else:
        trades = conn.execute("""
            SELECT * FROM tracked_trades
            WHERE user_id = ? AND status = 'active'
            ORDER BY created_at DESC
        """, (user_id,)).fetchall()

    results = []
    now = datetime.now(timezone.utc)

    for trade in trades:
        # Get last 7 daily logs
        logs = conn.execute("""
            SELECT logged_date, price, value, pnl, pnl_pct
            FROM trade_daily_logs
            WHERE trade_id = ?
            ORDER BY logged_date DESC
            LIMIT 7
        """, (trade["id"],)).fetchall()

        created = datetime.strptime(
            trade["created_at"], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=timezone.utc)
        days_elapsed = (now - created).days

        withdraw_dt = datetime.strptime(
            trade["withdraw_date"], "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc)
        days_remaining = max(0, (withdraw_dt - now).days)

        results.append({
            "trade_id": trade["id"],
            "symbol": trade["symbol"],
            "asset_type": trade["asset_type"],
            "quantity": trade["quantity"],
            "entry_price": trade["entry_price"],
            "entry_value": trade["entry_value"],
            "current_price": trade["last_price"],
            "current_value": trade["last_value"],
            "pnl_usd": trade["current_pnl"],
            "pnl_pct": trade["current_pnl_pct"],
            "peak_price": trade["peak_price"],
            "lowest_price": trade["lowest_price"],
            "days_elapsed": days_elapsed,
            "days_remaining": days_remaining,
            "withdraw_date": trade["withdraw_date"],
            "notes": trade["notes"],
            "daily_logs": [
                {"date": l["logged_date"], "price": l["price"], "pnl_pct": l["pnl_pct"]}
                for l in reversed(logs)
            ],
        })

    conn.close()
    return results


def complete_trade(
    user_id: str, trade_id: int, exit_price: float, exit_reason: str = "",
) -> dict[str, Any] | None:
    """Mark a tracked trade as completed and calculate final P&L."""
    conn = _connect()
    trade = conn.execute("""
        SELECT * FROM tracked_trades
        WHERE id = ? AND user_id = ? AND status = 'active'
    """, (trade_id, user_id)).fetchone()

    if not trade:
        conn.close()
        return None

    exit_value = trade["quantity"] * exit_price
    final_pnl = exit_value - trade["entry_value"]
    final_pnl_pct = ((exit_price - trade["entry_price"]) / trade["entry_price"]) * 100

    conn.execute("""
        UPDATE tracked_trades
        SET status = 'completed', exit_price = ?, exit_reason = ?,
            completed_at = ?, final_pnl = ?, final_pnl_pct = ?,
            last_price = ?, last_value = ?,
            current_pnl = ?, current_pnl_pct = ?
        WHERE id = ?
    """, (
        exit_price, exit_reason, _now(),
        round(final_pnl, 2), round(final_pnl_pct, 2),
        exit_price, round(exit_value, 2),
        round(final_pnl, 2), round(final_pnl_pct, 2),
        trade_id,
    ))
    conn.commit()
    conn.close()

    log.info("Trade #%d completed: %s exit @ $%.4f, P&L: $%.2f (%.2f%%)",
             trade_id, trade["symbol"], exit_price, final_pnl, final_pnl_pct)

    return {
        "trade_id": trade_id,
        "symbol": trade["symbol"],
        "entry_price": trade["entry_price"],
        "exit_price": exit_price,
        "quantity": trade["quantity"],
        "final_pnl_usd": round(final_pnl, 2),
        "final_pnl_pct": round(final_pnl_pct, 2),
        "held_days": (
            datetime.now(timezone.utc)
            - datetime.strptime(trade["created_at"], "%Y-%m-%d %H:%M:%S")
              .replace(tzinfo=timezone.utc)
        ).days,
        "exit_reason": exit_reason,
    }


# ── Internal helpers ─────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

# ── Thinking log ────────────────────────────────────────────────────

def save_thinking_log(
    user_id: str,
    query: str,
    intent: str,
    thinking_content: str,
    final_response: str,
    thinking_tokens_used: int,
    model_used: str,
) -> None:
    """Persist a thinking model's internal reasoning chain alongside its final response."""
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO thinking_logs
                (user_id, query, intent, thinking_content, final_response,
                 thinking_tokens_used, model_used, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id, query, intent, thinking_content, final_response,
                thinking_tokens_used, model_used,
                _now(),
            ),
        )
        conn.commit()
    except Exception as exc:
        log.warning("save_thinking_log failed (non-fatal): %s", exc)
    finally:
        conn.close()


def save_debate_log(
    user_id: str,
    symbol: str,
    bull_case: str,
    bear_case: str,
    market_data: str,
    triggered_by: str = "conversational",
) -> None:
    """Persist a bull vs bear debate for a symbol."""
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO debate_log
                (user_id, symbol, bull_case, bear_case, market_data, triggered_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, symbol.upper(), bull_case, bear_case, market_data, triggered_by, _now()),
        )
        conn.commit()
    except Exception as exc:
        log.warning("save_debate_log failed (non-fatal): %s", exc)
    finally:
        conn.close()


def get_debate_log(user_id: str, symbol: str | None = None, limit: int = 10) -> list[dict]:
    """Return recent debate logs, optionally filtered by symbol."""
    conn = _connect()
    try:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM debate_log WHERE user_id = ? AND symbol = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, symbol.upper(), limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM debate_log WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]
    except Exception as exc:
        log.warning("get_debate_log failed: %s", exc)
        return []
    finally:
        conn.close()


def get_thinking_log(user_id: str, limit: int = 5) -> list[dict]:
    """Return the most recent thinking logs for a user, newest first."""
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT query, thinking_content, final_response,
                   thinking_tokens_used, created_at
            FROM thinking_logs
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as exc:
        log.warning("get_thinking_log failed (non-fatal): %s", exc)
        return []
    finally:
        conn.close()