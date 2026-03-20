# Linda Database Schema

**Location:** `data/linda_memory.db` (SQLite)
**Single user ID:** `telegram:1614638673`

---

## Tables at a Glance

| Table | Purpose | Typical Size |
|-------|---------|-------------|
| `conversations` | Every message between Yaseen and Linda | Grows daily |
| `conversations_fts` | Full-text search index over conversations (BM25) | Mirrors conversations |
| `pinned_facts` | Always-on key-value memory (portfolio value, accuracy score) | ~5–10 rows |
| `recommendations` | Every BUY/SELL/HOLD Linda has given | Grows with usage |
| `recommendation_outcomes` | Was Linda right after 7/30 days? | 1 row per checked rec |
| `linda_learning_notes` | LLM-generated lessons from mistakes | 1 new row per month |
| `order_log` | Every trade executed (real or simulation) | 1 row per order |
| `tracked_trades` | Active trade tracker with ongoing P&L | Small (max ~5–10 active) |
| `trade_daily_logs` | Daily P&L snapshot per tracked trade | 1 row per trade per day |
| `sim_cash` | Fake USDT balance for simulation mode | 1 row per user |
| `sim_portfolio` | Fake coin holdings in simulation | 1 row per coin per user |
| `networth_daily` | Daily total wealth snapshot (Binance + T212) | 1 row per day |
| `portfolio_snapshots` | Portfolio data saved on each Binance fetch | Last 10 kept |
| `model_usage_log` | Debug log: which LLM model was used per call | Grows with usage |
| `thinking_logs` | Model's internal reasoning (SHOW_THINKING=True) | 1 row per thinking call |
| `halal_cache` | Cached Halal/Haram verdicts per symbol (avoids repeat API calls) | 1 row per symbol |

---

## Table Definitions

### `conversations`
Every message exchanged. Used by `smart_context()` to build memory context.

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER PK | Auto-increment |
| `user_id` | TEXT | e.g. `telegram:1614638673` |
| `role` | TEXT | `user` or `assistant` |
| `content` | TEXT | Full message text |
| `created_at` | TEXT | UTC ISO timestamp |

---

### `conversations_fts` (SQLite FTS5 virtual table)
BM25 full-text search index over `conversations.content`. Used by `smart_context()` Tier 3 to find past messages relevant to the current query. The 5 shadow tables (`_config`, `_content`, `_data`, `_docsize`, `_idx`) are SQLite internals — ignore them.

---

### `pinned_facts`
Key-value store. Injected into every system prompt via `smart_context()` Tier 1. Always-fresh reference for Linda.

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER PK | |
| `user_id` | TEXT | |
| `key` | TEXT | Unique per user |
| `value` | TEXT | |
| `updated_at` | TEXT | Updated on each write |
| | | UNIQUE on `(user_id, key)` — upsert on conflict |

**Active keys:**
- `last_portfolio_value` — e.g. `$1,043.56` (updated every `get_binance_portfolio` call)
- `last_portfolio_date` — Date of last Binance sync
- `last_portfolio_symbols` — Comma-separated holdings (e.g. `USDT, BTC`)
- `linda_accuracy_score` — e.g. `Overall: 7/10 (70%) | BUY: 5/7 | SELL: 2/3` (updated weekly)
- `t212_total_value` — Trading 212 value (only if T212 enabled)
- `t212_symbols` — T212 holdings
- `t212_unrealized_pnl` — T212 P&L

> **Note:** `last_portfolio_value` may be slightly stale but Linda always calls `get_binance_portfolio` for live data in real queries. The pinned value is a hint, not the source of truth.

---

### `recommendations`
Every BUY/SELL/HOLD Linda has said. Saved automatically by `recommendation_parser.py` after every response.

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER PK | |
| `user_id` | TEXT | |
| `symbol` | TEXT | e.g. `BTC`, `ETH` |
| `action` | TEXT | `BUY`, `SELL`, or `HOLD` |
| `reasoning` | TEXT | Why (extracted from response) |
| `price_at_rec` | REAL | Price at time of recommendation |
| `created_at` | TEXT | |

---

### `recommendation_outcomes`
Populated weekly by `check_recommendation_outcomes()`. Was Linda right?

| Column | Type | Notes |
|--------|------|-------|
| `recommendation_id` | INTEGER | FK → recommendations.id |
| `symbol` / `action` | TEXT | Copied from recommendation |
| `price_at_rec` | REAL | Entry price |
| `price_7d` / `price_30d` | REAL | Price after 7 / 30 days |
| `outcome_7d` / `outcome_30d` | TEXT | `correct`, `incorrect`, or `neutral` |
| `pnl_7d_pct` / `pnl_30d_pct` | REAL | % change |
| `checked_at` | TEXT | When this row was evaluated |

**Accuracy logic:**
- BUY + price up >2% = correct. Price down >2% = incorrect.
- SELL + price down >2% = correct. Price up >2% = incorrect.
- HOLD + abs(change) <5% = correct.

---

### `linda_learning_notes`
LLM-written lessons generated monthly from incorrect recommendations. Injected into `smart_context()` Tier 0.

| Column | Type | Notes |
|--------|------|-------|
| `user_id` | TEXT | |
| `note` | TEXT | 3 specific actionable lessons (~200 words) |
| `category` | TEXT | Usually `pattern` |
| `created_at` | TEXT | |

---

### `order_log`
Every trade executed — real or simulation. The authoritative trade history.

| Column | Type | Notes |
|--------|------|-------|
| `order_id` | TEXT | Binance order ID (null for sim) |
| `symbol` | TEXT | e.g. `BTC`, `ETH` |
| `side` | TEXT | `BUY` or `SELL` |
| `order_type` | TEXT | `MARKET`, `LIMIT`, `SIM_MARKET` |
| `quantity` | REAL | Coin quantity |
| `executed_price` | REAL | Actual fill price |
| `total_usdt` | REAL | Total USD value of trade |
| `status` | TEXT | `FILLED`, `SIM_FILLED`, `REJECTED`, `CANCELLED` |
| `linda_reasoning` | TEXT | Why Linda made this trade |
| `is_simulation` | INTEGER | `0` = real, `1` = simulation |
| `created_at` | TEXT | |

---

### `tracked_trades`
Trades actively monitored with P&L. Created when Linda calls `create_tracked_trade()`.

| Column | Type | Notes |
|--------|------|-------|
| `symbol` / `action` | TEXT | |
| `quantity` / `entry_price` / `entry_value` | REAL | Buy details |
| `target_weeks` / `withdraw_date` | | Planned hold duration |
| `status` | TEXT | `active` or `completed` |
| `last_price` / `last_value` | REAL | Updated daily |
| `current_pnl` / `current_pnl_pct` | REAL | Live P&L |
| `peak_price` / `lowest_price` | REAL | Historical extremes |
| `stop_loss_order_id` | TEXT | Binance stop-loss order ID (cancelled on sell) |
| `oco_order_list_id` | TEXT | Binance OCO order list ID (if OCO order placed) |
| `exit_price` / `exit_reason` / `completed_at` | | Filled on exit |
| `final_pnl` / `final_pnl_pct` | REAL | Closed P&L |

---

### `sim_cash`
Fake USDT balance for simulation mode (`SIMULATION_MODE=True` in `.env`).

| Column | Notes |
|--------|-------|
| `user_id` | PK |
| `usdt_balance` | Current fake USDT (starts at your real portfolio value) |
| `initialized_at` | When sim was seeded |

---

### `sim_portfolio`
Fake coin holdings for simulation. Prices are always live (real CoinGecko data).

| Column | Notes |
|--------|-------|
| `user_id` + `symbol` | Unique pair |
| `quantity` | Fake coin quantity |
| `avg_entry_price` | Weighted average entry |

---

### `networth_daily`
Daily wealth snapshot across both platforms. Snapshot runs at 07:30 UTC via scheduler.

Key columns: `binance_usd`, `t212_usd`, `total_usd`, `total_bhd`, `change_from_yesterday_pct`, `is_all_time_high`, `holdings_snapshot`.

---

### `model_usage_log`
Debug log. Every LLM call recorded here.

| Column | Notes |
|--------|-------|
| `model_used` | e.g. `anthropic/claude-sonnet-4-6` |
| `task_type` | Intent(s) e.g. `PORTFOLIO_ANALYSIS` |
| `query_preview` | First 100 chars of the query |

---

### `thinking_logs`
Model's internal reasoning saved when `SHOW_THINKING=True` in `config.py`. Currently populated by thinking-capable models (MiMo-V2-Pro, Qwen3, Claude Haiku/Sonnet when thinking is enabled).

| Column | Notes |
|--------|-------|
| `thinking_content` | Full reasoning text |
| `thinking_tokens_used` | Token budget consumed |
| `model_used` | Which model produced the thinking |

---

### `halal_cache`
Cached Halal compliance verdicts. Avoids repeat LLM/API calls for coins already checked. Populated by `check_halal_compliance()`.

| Column | Notes |
|--------|-------|
| `symbol` | Coin symbol (PK) |
| `verdict` | `Halal`, `Haram`, or `Questionable` |
| `reason` | Short explanation |
| `cached_at` | UTC timestamp of last check |
