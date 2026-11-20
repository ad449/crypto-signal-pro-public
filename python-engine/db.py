"""
db.py — SQLite database for signal storage and performance tracking  (v2)

Changes from v1:
  • Added trail_activate and trail_distance columns
  • init_db() runs ALTER TABLE migrations so existing signals.db is upgraded
    without destroying historical data
  • get_performance_stats() now returns profit_factor and avg_trail_r
"""
import sqlite3
import json
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / "signals.db"

# ── Outcome callbacks — registered by telegram_bot, etc. ─────────────────────
_outcome_callbacks: list = []

def register_outcome_callback(fn):
    """Register a function to be called when a signal resolves WIN/LOSS/EXPIRED.
    Signature: fn(row: dict, status: str, close_price: float, rr: float)
    """
    _outcome_callbacks.append(fn)


def get_conn():
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()

    # Create table (first run)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS signals (
        id             TEXT PRIMARY KEY,
        pair           TEXT NOT NULL,
        timeframe      TEXT NOT NULL,
        type           TEXT NOT NULL,
        tier           TEXT NOT NULL,
        confidence     INTEGER NOT NULL,
        entry          REAL NOT NULL,
        stop_loss      REAL NOT NULL,
        take_profit    REAL NOT NULL,
        risk_reward    REAL NOT NULL,
        trail_activate REAL,
        trail_distance REAL,
        reasons        TEXT NOT NULL,
        indicators     TEXT NOT NULL,
        timestamp      INTEGER NOT NULL,
        candle_time    INTEGER NOT NULL,
        status         TEXT DEFAULT 'PENDING',
        close_price    REAL,
        closed_at      INTEGER,
        rr_achieved    REAL,
        source         TEXT DEFAULT 'live'
    );

    CREATE TABLE IF NOT EXISTS candle_cache (
        key        TEXT PRIMARY KEY,
        data       TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_signals_status    ON signals(status);
    CREATE INDEX IF NOT EXISTS idx_signals_timestamp ON signals(timestamp);
    CREATE INDEX IF NOT EXISTS idx_signals_pair      ON signals(pair, timeframe);
    """)

    # Safe migrations — ADD COLUMN only if not already present
    # (needed when upgrading an existing signals.db from v1)
    existing_cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(signals)").fetchall()
    }
    migrations = [
        ("trail_activate", "ALTER TABLE signals ADD COLUMN trail_activate REAL"),
        ("trail_distance", "ALTER TABLE signals ADD COLUMN trail_distance REAL"),
    ]
    for col, sql in migrations:
        if col not in existing_cols:
            conn.execute(sql)

    conn.commit()
    conn.close()


def cleanup_duplicates() -> int:
    """
    Remove duplicate PENDING signals — keep only the highest-confidence one
    per (pair, timeframe, type). Also removes test signals.
    Returns number of rows deleted.
    """
    conn = get_conn()
    conn.execute("DELETE FROM signals WHERE reasons LIKE '%TEST%'")
    conn.execute("""
        DELETE FROM signals
        WHERE status = 'PENDING'
          AND id NOT IN (
            SELECT id FROM (
              SELECT id,
                ROW_NUMBER() OVER (
                  PARTITION BY pair, timeframe, type
                  ORDER BY confidence DESC, timestamp DESC
                ) AS rn
              FROM signals
              WHERE status = 'PENDING'
            ) sub
            WHERE rn = 1
          )
    """)
    deleted = conn.total_changes
    conn.commit()
    conn.close()
    return deleted


def save_signal(sig: dict):
    """
    Save a signal, but first check for duplicates by (pair, timeframe, type, candle_time).
    A duplicate = same pair + TF + direction that was already saved within 5 candle periods.
    This prevents the same signal firing multiple times from repeated analysis calls.
    """
    conn = get_conn()

    tf_secs = {
        '1m': 60, '5m': 300, '15m': 900, '30m': 1800,
        '1h': 3600, '4h': 14400, '6h': 21600, '1d': 86400,
    }.get(sig.get('timeframe', '1h'), 3600)

    # Check if an identical or near-duplicate signal already exists
    # "near-duplicate" = same pair + TF + type with candle_time within 5 candle periods
    window = 5 * tf_secs
    existing = conn.execute("""
        SELECT id FROM signals
        WHERE pair = ? AND timeframe = ? AND type = ?
          AND status = 'PENDING'
          AND ABS(candle_time - ?) < ?
        LIMIT 1
    """, (
        sig['pair'],
        sig['timeframe'],
        sig['type'],
        sig['candleTime'],
        window,
    )).fetchone()

    if existing:
        conn.close()
        return  # duplicate — skip silently

    conn.execute("""
        INSERT OR REPLACE INTO signals
        (id, pair, timeframe, type, tier, confidence,
         entry, stop_loss, take_profit, risk_reward,
         trail_activate, trail_distance,
         reasons, indicators, timestamp, candle_time, status, source)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        sig['id'],
        sig['pair'],
        sig['timeframe'],
        sig['type'],
        sig['tier'],
        sig['confidence'],
        sig['entry'],
        sig['stopLoss'],
        sig['takeProfit'],
        sig['riskReward'],
        sig.get('trailActivate'),
        sig.get('trailDistance'),
        json.dumps(sig['reasons']),
        json.dumps(sig['indicators']),
        sig['timestamp'],
        sig['candleTime'],
        'PENDING',
        sig.get('source', 'live'),
    ))
    conn.commit()
    conn.close()


def get_recent_signals(limit: int = 50) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM signals "
        "WHERE (source IS NULL OR source != 'test') "
        "AND confidence >= 65 "
        "ORDER BY timestamp DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_pending_signals() -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM signals WHERE status='PENDING' ORDER BY timestamp DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_signal_outcome(sig_id: str, status: str,
                          close_price: float, rr: float):
    conn = get_conn()
    # Fetch the full row BEFORE updating so outcome callbacks have all the data
    row = conn.execute("SELECT * FROM signals WHERE id=?", (sig_id,)).fetchone()
    conn.execute("""
        UPDATE signals
        SET status=?, close_price=?, closed_at=?, rr_achieved=?
        WHERE id=?
    """, (status, close_price,
          int(datetime.now().timestamp() * 1000), rr, sig_id))
    conn.commit()
    conn.close()
    # Notify outcome callbacks (e.g. Telegram bot)
    if row:
        row_dict = dict(row)
        for fn in _outcome_callbacks:
            try:
                fn(row_dict, status, close_price, rr)
            except Exception:
                pass


BACKTEST_SOURCES = ('backtest', 'bt_pattern', 'backtest_good', 'backtest_ema', 'backtest_seed', 'test')


def _is_live(source: str | None) -> bool:
    """Return True if the signal came from live engine activity (not a backtest seed)."""
    if source is None:
        return True
    return source.lower() not in BACKTEST_SOURCES


def _passes_current_rules(r: dict) -> bool:
    """
    Apply the current engine filter rules to a historical signal row.
    Returns True if the signal would have been allowed under today's rules.
    Used to compute 'new_rules' WR on the performance board.

    Rules (from main.py v1.3.4):
      - MIN_CONFIDENCE = 70
      - Block conf 85-89% (dead zone: 12.9% WR)
      - ML score >= 0.56  (ML<0.56 = 18% WR)
      - RSI only on 4h/6h (1h = 25% WR, 15m/30m blocked)
    """
    conf = r.get('confidence', 0)
    tf   = r.get('timeframe', '')

    # Confidence filters
    if conf < 70:
        return False
    if 85 <= conf < 90:
        return False

    # Timeframe filter — small TFs blocked entirely
    if tf in ('15m', '30m', '1h'):
        return False

    # ML score filter
    try:
        ind = json.loads(r['indicators']) if isinstance(r.get('indicators'), str) else (r.get('indicators') or {})
        ml  = float(ind.get('ml_score') or 0)
        if 0 < ml < 0.56:
            return False
    except Exception:
        pass

    return True


def get_performance_stats() -> dict:
    conn = get_conn()

    # ── ALL resolved signals (includes backtest) — kept for legacy/debug ──────
    all_rows = conn.execute(
        "SELECT * FROM signals WHERE status IN ('WIN','LOSS','EXPIRED') "
        "AND (source IS NULL OR source NOT IN ('test')) "
        "AND confidence >= 65 "
        "ORDER BY timestamp DESC"
    ).fetchall()

    # ── LIVE-only resolved signals — exclude all backtest seeds ───────────────
    placeholders = ','.join('?' for _ in BACKTEST_SOURCES)
    live_rows = conn.execute(
        f"SELECT * FROM signals WHERE status IN ('WIN','LOSS','EXPIRED') "
        f"AND (source IS NULL OR source NOT IN ({placeholders})) "
        f"AND confidence >= 65 "
        f"ORDER BY timestamp DESC",
        BACKTEST_SOURCES,
    ).fetchall()

    # ── PENDING (all live) ────────────────────────────────────────────────────
    pending_rows = conn.execute(
        f"SELECT * FROM signals WHERE status = 'PENDING' "
        f"AND (source IS NULL OR source NOT IN ({placeholders})) "
        f"AND confidence >= 65 "
        f"ORDER BY timestamp DESC",
        BACKTEST_SOURCES,
    ).fetchall()
    conn.close()

    # ── Live stats (all historical live signals) ──────────────────────────────
    live_results    = [dict(r) for r in live_rows]
    pending_results = [dict(r) for r in pending_rows]

    wins    = [r for r in live_results if r['status'] == 'WIN']
    losses  = [r for r in live_results if r['status'] == 'LOSS']
    expired = [r for r in live_results if r['status'] == 'EXPIRED']
    total   = len(live_results)

    win_rate      = round(len(wins) / total * 100, 1) if total > 0 else 0
    avg_rr_win    = round(sum(r['rr_achieved'] or 0 for r in wins)   / len(wins),   2) if wins   else 0
    avg_rr_loss   = round(sum(r['rr_achieved'] or 0 for r in losses) / len(losses), 2) if losses else 0
    total_r_won   = sum(r['rr_achieved'] or 0 for r in wins)
    total_r_lost  = abs(sum(r['rr_achieved'] or 0 for r in losses))
    profit_factor = round(total_r_won / total_r_lost, 2) if total_r_lost > 0 else (
        99.0 if total_r_won > 0 else 0.0
    )

    # ── New-rules stats — apply current thresholds to history ─────────────────
    # Shows what WR would look like if today's rules had been in place from day 1
    nr_wins   = [r for r in wins   if _passes_current_rules(r)]
    nr_losses = [r for r in losses if _passes_current_rules(r)]
    nr_total  = len(nr_wins) + len(nr_losses)
    nr_wr     = round(len(nr_wins) / nr_total * 100, 1) if nr_total > 0 else 0
    nr_r_won  = sum(r['rr_achieved'] or 0 for r in nr_wins)
    nr_r_lost = abs(sum(r['rr_achieved'] or 0 for r in nr_losses))
    nr_pf     = round(nr_r_won / nr_r_lost, 2) if nr_r_lost > 0 else (99.0 if nr_r_won > 0 else 0.0)

    # ── Backtest summary (for reference only, shown separately) ──────────────
    all_results = [dict(r) for r in all_rows]
    bt_results  = [r for r in all_results if not _is_live(r.get('source'))]
    bt_wins     = sum(1 for r in bt_results if r['status'] == 'WIN')
    bt_total    = len(bt_results)

    return {
        # Live-only stats (all historical — includes pre-fix signals)
        'total':         total,
        'wins':          len(wins),
        'losses':        len(losses),
        'expired':       len(expired),
        'pending':       len(pending_results),
        'win_rate':      win_rate,
        'avg_rr_win':    avg_rr_win,
        'avg_rr_loss':   avg_rr_loss,
        'profit_factor': profit_factor,
        'total_r':       round(total_r_won - total_r_lost, 2),
        # New-rules stats — signals that pass today's filters (forward-looking WR)
        'new_rules': {
            'wins':          len(nr_wins),
            'losses':        len(nr_losses),
            'total':         nr_total,
            'win_rate':      nr_wr,
            'profit_factor': nr_pf,
            'total_r':       round(nr_r_won - nr_r_lost, 2),
            'avg_rr_win':    round(nr_r_won / len(nr_wins), 2) if nr_wins else 0,
        },
        # Full signal list for the history tab — resolved + pending
        'recent': sorted(
            live_results + pending_results,
            key=lambda x: x['timestamp'], reverse=True
        ),
        # Backtest breakdown shown as a separate info block
        'backtest_summary': {
            'total':    bt_total,
            'wins':     bt_wins,
            'win_rate': round(bt_wins / bt_total * 100, 1) if bt_total > 0 else 0,
        },
    }
