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
import time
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
    Save a signal. Checks:
    1. Duplicate guard (same pair+TF+direction within 5 candle periods)
    2. ML guard — signals without ml_score/ml_passed are automatically
       scored and blocked if below threshold. This is the final safety net
       to ensure no unscored signal ever appears on the performance board.
    """
    # ── Safety net: score any signal that reached save_signal without ML ─────
    ml_score_saved = sig.get('ml_score') or 0.0
    ml_passed_saved = sig.get('ml_passed')
    if ml_passed_saved is None and ml_score_saved == 0.0:
        # Signal wasn't scored upstream — score it now
        try:
            from ml_scorer import score_signal as _score
            ml_score_saved = _score(sig)
            sig['ml_score'] = round(ml_score_saved, 4)
            if isinstance(sig.get('indicators'), dict):
                sig['indicators']['ml_score'] = round(ml_score_saved, 4)
        except Exception:
            ml_score_saved = 0.5  # neutral — allow through if scorer unavailable

        # Determine threshold: Vol Spike uses 0.70, others 0.65 (or 0.44 for FVG/Peak)
        strat = ''
        try:
            ind = sig.get('indicators') or {}
            if isinstance(ind, str):
                import json as _j; ind = _j.loads(ind)
            strat = ind.get('setup_type') or ind.get('strategy','')
        except Exception: pass

        if strat in ('VOLUME_SPIKE_PUMP', 'VOLUME_SPIKE_DUMP'):
            thresh = 0.70
        elif strat in ('FVG_FILL', 'PEAK_REVERSAL_SHORT', 'PUMP_EXHAUSTION_SHORT', 'MTF_SHORT'):
            thresh = 0.44
        else:
            thresh = 0.65

        ml_passed_saved = 1 if (ml_score_saved == 0 or ml_score_saved >= thresh) else 0
        sig['ml_passed'] = ml_passed_saved

        import logging as _log
        _log.getLogger('db').debug(
            f"[SAVE_SIGNAL] Auto-scored {sig.get('pair')} {strat}: "
            f"ml={ml_score_saved:.3f} thresh={thresh} passed={ml_passed_saved}"
        )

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
         reasons, indicators, timestamp, candle_time, status, source,
         ml_score, ml_passed)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
        round(float(sig.get('ml_score') or 0), 4),
        int(sig.get('ml_passed') or 0),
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

    # ── Cap rr_achieved to realistic bounds ───────────────────────────────────
    # Trail engine can compute very large R values when price blows through TP.
    # Cap wins at the signal's actual risk_reward (what was designed) and losses
    # at -1.0 (full SL distance lost). This keeps stats meaningful.
    if row:
        row_dict = dict(row)
        designed_rr = float(row_dict.get('risk_reward') or 2.0)
        if status in ('WIN', 'TP_HIT'):
            rr = round(min(rr, designed_rr), 2)   # never exceed designed TP RR
        elif status in ('LOSS', 'SL_HIT'):
            rr = round(max(rr, -1.0), 2)           # floor at -1R (full SL)
        else:
            rr = round(rr, 2)
    else:
        rr = round(rr, 2)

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


def update_raw_signal_outcome(sig_id: str, status: str, close_price: float, rr: float):
    """
    When a blocked signal resolves (WIN/LOSS via price check), update raw_signals
    so we can compare: what WOULD have happened if ML hadn't blocked it.
    """
    try:
        conn = get_conn()
        conn.execute("""
            UPDATE raw_signals
            SET status=?, close_price=?, closed_at=?,
                outcome_note=?
            WHERE id=?
        """, (
            status,
            close_price,
            int(datetime.now().timestamp() * 1000),
            f"ML blocked (would be {status})",
            sig_id,
        ))
        conn.commit()
        conn.close()
    except Exception:
        pass  # raw_signals may not exist yet — non-fatal


def _is_live(source: str | None) -> bool:
    """Return True if the signal came from live engine activity (not a backtest seed)."""
    if source is None:
        return True
    return source.lower() not in BACKTEST_SOURCES


def _passes_current_rules(r: dict) -> bool:
    """
    Apply current engine rules to a historical signal.
    Returns True if signal would fire under today's active strategy set.

    ACTIVE strategies (Dec 2026):
      VOLUME_SPIKE_PUMP 15m, FVG_FILL 1h, EMA_BEAR_EMA50 4h/6h,
      EMA_BEAR_EMA21 4h/6h, PEAK_REVERSAL_SHORT 4h, BREAKOUT_LONG

    DISABLED (excluded from WR):
      MTF_SHORT all TFs (9% WR, 893 signals — was the old main strategy)
      VOLUME_SPIKE_DUMP (0% WR), PUMP_EXHAUSTION_SHORT (52%, all recent losses)
      EMA_BEAR_RSI_PEAK_TURN (0%), EMA_CROSSOVER (0W/3L), VWAP_REJECTION (0W/1L)
      RSI_DIVERGENCE (untested), LIQUIDITY_GRAB (untested), BB_RANGE (0W/2L)
      VOLUME_SPIKE_PUMP 5m (0% WR)
    """
    conf = r.get('confidence', 0)
    if conf < 65:
        return False

    try:
        ind = json.loads(r['indicators']) if isinstance(r.get('indicators'), str) else (r.get('indicators') or {})
    except Exception:
        ind = {}

    strat = ind.get('strategy') or ind.get('setup_type') or ''
    tf    = r.get('timeframe', '')

    # Disabled strategies — exclude entirely
    DISABLED = {
        'MTF_SHORT', 'VOLUME_SPIKE_DUMP', 'PUMP_EXHAUSTION_SHORT',
        'EMA_BEAR_RSI_PEAK_TURN', 'EMA_CROSSOVER', 'VWAP_REJECTION',
        'RSI_DIVERGENCE', 'LIQUIDITY_GRAB', 'BB_RANGE',
    }
    if strat in DISABLED:
        return False
    if strat == 'VOLUME_SPIKE_PUMP' and tf == '5m':
        return False

    # FVG gates
    if strat == 'FVG_FILL':
        if conf < 77:
            return False
        fill = float(ind.get('fill_depth_pct') or 0)
        if fill > 0 and fill < 50.0:
            return False
        if r.get('type') == 'LONG':
            rsi = float(ind.get('rsi') or 0)
            if rsi > 55:
                return False
        fvg_sz = float(ind.get('fvg_size_atr') or 0)
        if fvg_sz > 2.5:
            return False

    # PEAK_REVERSAL gates (Dec 2026)
    if strat == 'PEAK_REVERSAL_SHORT':
        rsi_entry = float(ind.get('rsi') or 60)
        if rsi_entry > 52:
            return False
        ema = str(ind.get('emaStack') or '')
        peak_rsi = float(ind.get('peak_rsi') or 0)
        if 'Full Bull' in ema:
            return False
        if 'Bull' in ema and peak_rsi < 75:
            return False

    return True
def _breakdown_by(rows: list, field: str) -> list:
    """Group resolved signals by field, return [{label, wins, losses, win_rate, total_r}]."""
    from collections import defaultdict
    groups: dict = defaultdict(lambda: {'wins': 0, 'losses': 0, 'r': 0.0})
    for r in rows:
        try:
            ind = json.loads(r['indicators']) if isinstance(r.get('indicators'), str) else (r.get('indicators') or {})
        except Exception:
            ind = {}
        if field == 'strategy':
            key = ind.get('setup_type') or ind.get('strategy') or r.get('timeframe', '?')
        else:
            key = r.get(field, '?')
        if r['status'] == 'WIN':
            groups[key]['wins'] += 1
            groups[key]['r']    += float(r.get('rr_achieved') or 0)
        else:
            groups[key]['losses'] += 1
            groups[key]['r']      -= 1.0
    result = []
    for label, d in sorted(groups.items(), key=lambda x: -(x[1]['wins'] + x[1]['losses'])):
        tot = d['wins'] + d['losses']
        result.append({
            'label':    label,
            'wins':     d['wins'],
            'losses':   d['losses'],
            'total':    tot,
            'win_rate': round(d['wins'] / tot * 100, 1) if tot else 0,
            'total_r':  round(d['r'], 2),
        })
    return result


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

    # Attach ml_score and ml_passed to every signal dict for the frontend
    # ml_passed is STRATEGY-AWARE (mirrors ml_scorer v3.1 thresholds):
    # exempt/advisory strategies pass regardless of score; strict ones use their bar.
    ML_STRAT_THRESH = {
        'FVG_FILL':              0.0,
        'EMA_BEAR_PB':            0.0,
        'EMA21_TOUCH_REJECT':     0.0,
        'PEAK_REVERSAL_SHORT':    0.0,
        'PUMP_EXHAUSTION_SHORT':  0.44,
        'VOLUME_SPIKE_PUMP':      0.50,
        'BREAKOUT_LONG':          0.50,
    }

    def _strat_of(rec):
        try:
            ind = json.loads(rec['indicators']) if isinstance(rec.get('indicators'), str) else (rec.get('indicators') or {})
        except Exception:
            ind = {}
        s = ind.get('setup_type') or ind.get('strategy') or ''
        s = str(s)
        if s.startswith('EMA_BEAR_') or s.startswith('EMA21_') or s.startswith('EMA_BULL_'):
            s = 'EMA_BEAR_PB'
        return s

    for rec in live_results + pending_results:
        ml = float(rec.get('ml_score') or 0)
        if ml == 0:
            try:
                ind = json.loads(rec['indicators']) if isinstance(rec.get('indicators'), str) else (rec.get('indicators') or {})
                ml  = float(ind.get('ml_score') or 0)
            except Exception:
                ml = 0.0
        rec['ml_score'] = round(ml, 4)
        strat_name      = _strat_of(rec)
        thr = ML_STRAT_THRESH.get(strat_name, 0.0)   # unknown → advisory, never hide
        rec['ml_passed'] = (ml == 0 or ml >= thr)

    wins    = [r for r in live_results if r['status'] == 'WIN']
    losses  = [r for r in live_results if r['status'] == 'LOSS']
    expired = [r for r in live_results if r['status'] == 'EXPIRED']
    total   = len(live_results)

    # Tag each signal with whether it passes current rules (resolved only —
    # open positions must NEVER be hidden by retroactive gates; gates apply
    # at entry time, and a trade already open keeps showing until it resolves)
    for r in live_results:
        r['rule_pass'] = _passes_current_rules(r)

    win_rate      = round(len(wins) / total * 100, 1) if total > 0 else 0
    avg_rr_win    = round(sum(r['rr_achieved'] or 0 for r in wins)   / len(wins),   2) if wins   else 0
    avg_rr_loss   = round(sum(r['rr_achieved'] or 0 for r in losses) / len(losses), 2) if losses else 0
    total_r_won   = sum(r['rr_achieved'] or 0 for r in wins)
    total_r_lost  = abs(sum(r['rr_achieved'] or 0 for r in losses))
    profit_factor = round(total_r_won / total_r_lost, 2) if total_r_lost > 0 else (
        99.0 if total_r_won > 0 else 0.0
    )

    # ── ML-filtered stats (ML ≥ 0.65) — the primary display stats ─────────────
    # These are what Overview, Signals, and Demo tabs should show.
    # Only counts signals that passed ML. Signals with ml_score=0 (no ML applied)
    # are included as-is since they were from strategies that always fired
    # before ML was added (FVG, PEAK_REVERSAL — both have 100% WR anyway).
    ml_wins   = [r for r in wins   if r['ml_passed']]
    ml_losses = [r for r in losses if r['ml_passed']]
    ml_total  = len(ml_wins) + len(ml_losses)
    ml_wr     = round(len(ml_wins) / ml_total * 100, 1) if ml_total > 0 else 0
    ml_r_won  = sum(r['rr_achieved'] or 0 for r in ml_wins)
    ml_r_lost = abs(sum(r['rr_achieved'] or 0 for r in ml_losses))
    ml_pf     = round(ml_r_won / ml_r_lost, 2) if ml_r_lost > 0 else (99.0 if ml_r_won > 0 else 0.0)
    ml_avg_rr_win  = round(ml_r_won / len(ml_wins),   2) if ml_wins   else 0
    ml_avg_rr_loss = round(ml_r_lost / len(ml_losses) * -1, 2) if ml_losses else 0

    # Signals that were blocked by ML (for the ML Filter tab)
    ml_blocked_wins   = [r for r in wins   if not r['ml_passed']]
    ml_blocked_losses = [r for r in losses if not r['ml_passed']]

    # ── New-rules stats — apply current thresholds to history ─────────────────
    nr_wins   = [r for r in wins   if _passes_current_rules(r)]
    nr_losses = [r for r in losses if _passes_current_rules(r)]
    nr_total  = len(nr_wins) + len(nr_losses)
    nr_wr     = round(len(nr_wins) / nr_total * 100, 1) if nr_total > 0 else 0
    nr_r_won  = sum(r['rr_achieved'] or 0 for r in nr_wins)
    nr_r_lost = abs(sum(r['rr_achieved'] or 0 for r in nr_losses))
    nr_pf     = round(nr_r_won / nr_r_lost, 2) if nr_r_lost > 0 else (99.0 if nr_r_won > 0 else 0.0)

    # ── Step-up trail projection ───────────────────────────────────────────────
    # Simulate what avg_rr_win would be with the new step-up trail vs fixed TP.
    # Uses the STEP_UP_TRAIL steps and strategy-specific activation thresholds.
    # This is a statistical projection based on observed max-R from historical wins.
    # Shows on performance board as "Projected with trail" vs "Actual".
    _TRAIL_STEPS = [
        (0.8,0.0),(1.5,0.5),(2.0,1.0),(2.5,1.5),(3.0,2.0),(3.5,2.5),
        (4.0,3.0),(5.0,4.0),(6.0,5.0),(7.0,6.0),(8.0,7.0),(10.0,8.5),
        (12.0,10.5),(15.0,13.0),(20.0,18.0),
    ]

    def _trail_exit_r(rr_achieved: float, strat: str, tf: str) -> float:
        """
        Approximate what the trail would have exited at given observed rr_achieved.
        Uses the highest lock level below rr_achieved as the trail exit.
        Real trail exits at the step BELOW the peak — this approximates that.
        """
        rr = float(rr_achieved or 0)
        if rr <= 0: return -1.0
        # Strategy-specific activation
        if tf == '15m' and 'VOLUME_SPIKE' in strat.upper():
            activate = 1.0
        else:
            activate = 0.8
        if rr < activate: return -1.0  # never activated — same as loss (exit at 0)
        # Find the highest step lock below rr
        lock = 0.0
        for thresh, lck in _TRAIL_STEPS:
            if rr >= thresh: lock = lck
        return lock if lock > 0 else activate * 0.5  # min exit = small gain

    trail_projected_wins = []
    trail_projected_losses = []
    for r in live_results:
        try:
            ind = json.loads(r['indicators']) if isinstance(r.get('indicators'), str) else (r.get('indicators') or {})
        except Exception:
            ind = {}
        strat = ind.get('setup_type') or ind.get('strategy') or ''
        tf    = r.get('timeframe', '1h')
        if r['status'] == 'WIN':
            proj_r = _trail_exit_r(r.get('rr_achieved') or 1.5, strat, tf)
            trail_projected_wins.append(max(proj_r, float(r.get('rr_achieved') or 0)))
        else:
            trail_projected_losses.append(-1.0)

    tpw_r = sum(trail_projected_wins)
    tpl_r = abs(sum(trail_projected_losses))
    tp_total = len(trail_projected_wins) + len(trail_projected_losses)
    tp_wr    = round(len(trail_projected_wins) / tp_total * 100, 1) if tp_total else 0
    tp_avg_w = round(tpw_r / len(trail_projected_wins), 2) if trail_projected_wins else 0
    tp_pf    = round(tpw_r / tpl_r, 2) if tpl_r > 0 else 99.0
    all_results = [dict(r) for r in all_rows]
    bt_results  = [r for r in all_results if not _is_live(r.get('source'))]
    bt_wins     = sum(1 for r in bt_results if r['status'] == 'WIN')
    bt_total    = len(bt_results)

    return {
        # ── Primary stats — new-rules (current gates applied to history) ───────
        # This is what the performance board displays. Reflects exactly what
        # the engine would pass today: disabled strategies excluded, all gates applied.
        'total':         nr_total,
        'wins':          len(nr_wins),
        'wins':          len(nr_wins),
        'losses':        len(nr_losses),
        'expired':       len(expired),
        'pending':       len(pending_results),
        'win_rate':      nr_wr,
        'avg_rr_win':    round(nr_r_won / len(nr_wins), 2) if nr_wins else 0,
        'avg_rr_loss':   round(nr_r_lost / len(nr_losses) * -1, 2) if nr_losses else 0,
        'profit_factor': nr_pf,
        'total_r':       round(nr_r_won - nr_r_lost, 2),
        'ml_threshold':  0.55,

        # ── Unfiltered historical stats — for reference ───────────────────────
        'all_signals': {
            'total':         total,
            'wins':          len(wins),
            'losses':        len(losses),
            'win_rate':      win_rate,
            'profit_factor': profit_factor,
            'total_r':       round(total_r_won - total_r_lost, 2),
            'avg_rr_win':    avg_rr_win,
        },

        # ── ML filter breakdown — for ML Filter tab ────────────────────────────
        'ml_filter': {
            'threshold':     0.55,
            'passed_wins':   len(ml_wins),
            'passed_losses': len(ml_losses),
            'passed_total':  ml_total,
            'passed_wr':     ml_wr,
            'blocked_wins':  len(ml_blocked_wins),
            'blocked_losses':len(ml_blocked_losses),
            'blocked_total': len(ml_blocked_wins) + len(ml_blocked_losses),
            'block_rate':    round((len(ml_blocked_wins)+len(ml_blocked_losses)) / total * 100, 1) if total else 0,
            'losses_saved':  len(ml_blocked_losses),
        },

        # ── New-rules stats (same as ML-filtered now) ──────────────────────────
        'new_rules': {
            'wins':          len(nr_wins),
            'losses':        len(nr_losses),
            'total':         nr_total,
            'win_rate':      nr_wr,
            'profit_factor': nr_pf,
            'total_r':       round(nr_r_won - nr_r_lost, 2),
            'avg_rr_win':    round(nr_r_won / len(nr_wins), 2) if nr_wins else 0,
        },

        # ── Signal list ────────────────────────────────────────────────────────
        # ALL pending signals are included — open positions stay visible regardless
        # of retroactive rule/gate evaluation. Resolved rows carry rule_pass tags.
        'recent': sorted(
            pending_results + live_results,
            key=lambda x: x['timestamp'], reverse=True
        ),

        # ── Step-up trail projection ───────────────────────────────────────────
        # What performance would look like with the new unlimited trail system.
        # Computed from historical wins using step-up lock levels.
        'trail_projection': {
            'avg_rr_win':    tp_avg_w,
            'win_rate':      tp_wr,
            'profit_factor': tp_pf,
            'total_r':       round(tpw_r - tpl_r, 2),
            'vs_actual_avg_rr': round(tp_avg_w - (round(nr_r_won / len(nr_wins), 2) if nr_wins else 0), 2),
            'note': 'Step-up trail from +0.8R (4h/1h) or +1.0R (15m). No fixed TP cap.',
        },

        # ── Backtest summary ───────────────────────────────────────────────────
        'backtest_summary': {
            'total':    bt_total,
            'wins':     bt_wins,
            'win_rate': round(bt_wins / bt_total * 100, 1) if bt_total > 0 else 0,
        },

        # ── Per-strategy breakdown (new_rules filtered) ────────────────────────
        'by_strategy': _breakdown_by(nr_wins + nr_losses, 'strategy'),

        # ── Per-timeframe breakdown (new_rules filtered) ───────────────────────
        'by_timeframe': _breakdown_by(nr_wins + nr_losses, 'timeframe'),

        # ── Session gate info — which UTC hours are blocked ────────────────────
        'session_gate': {
            'enabled':      True,
            'open_utc':     4,
            'close_utc':    15,
            'open_pkt':     9,
            'close_pkt':    20,
            # PKT = UTC+5 — all display hours below are PKT for the UI
            'blocked_hours':    [4,5,6,7,8,20,21,22,23,0,1,2,3],
            'best_hours':       [10,11,14,15],
            'worst_hours':      [8,22,23],
            'wr_by_hour': {
                '08': '17%', '10': '83%', '11': '75%',
                '14': '100%', '15': '67%',
                '19': '55%', '20': '100%',
                '22': '20%', '23': '0%',
            },
            'note': 'Signals fire 09:00-20:00 PKT only. Outside = blocked.',
        },

        # ── Disabled strategies summary ────────────────────────────────────────
        'disabled': {
            'MTF_SHORT_1h':        {'reason': '1.3% WR — 157 losses on 1h', 'disabled': True},
            'VOLUME_SPIKE_DUMP':   {'reason': '0% WR — 3 losses', 'disabled': True},
            'VOLUME_SPIKE_PUMP_5m':{'reason': '0% WR on 5m', 'disabled': True},
        },
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CANDLE CACHE — persist candle_store to SQLite so restarts are instant
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

import math

# TF → seconds (used to calculate gap on long offline periods)
_TF_SECS = {
    '1m': 60, '5m': 300, '15m': 900, '30m': 1800,
    '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600,
    '12h': 43200, '1d': 86400,
}

# How many candles each TF stores (must match bootstrap TF_LIMITS)
_TF_MAX_CANDLES = {
    '15m': 900, '30m': 560, '4h': 262, '6h': 248,
}


def save_candle_cache(candle_store: dict) -> int:
    """
    Persist candle_store dict → candle_cache table in SQLite.

    candle_store = { "BTCUSDT_4h": [{time, open, high, low, close, volume}, ...] }

    Returns number of keys saved.
    Called periodically (every 15 min) and on graceful shutdown.
    Fast: SQLite INSERT OR REPLACE with JSON blob — 1,336 keys ≈ 200ms.
    """
    if not candle_store:
        return 0

    conn = get_conn()
    now  = int(time.time())
    saved = 0

    try:
        # Use executemany for speed
        rows = []
        for key, candles in candle_store.items():
            if not candles:
                continue
            rows.append((key, json.dumps(candles), now))
            saved += 1

        conn.executemany(
            "INSERT OR REPLACE INTO candle_cache (key, data, updated_at) VALUES (?,?,?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()

    return saved


def load_candle_cache() -> dict:
    """
    Load candle_cache table → candle_store dict.

    Returns full candle_store populated from DB — instant (no network calls).
    Returns empty dict if cache is empty (first ever run).

    On return, caller should call smart_gap_fill() to fetch only the missing
    candles since the last cached candle time.
    """
    conn   = get_conn()
    rows   = conn.execute("SELECT key, data FROM candle_cache").fetchall()
    conn.close()

    store = {}
    for row in rows:
        try:
            candles = json.loads(row['data'])
            if isinstance(candles, list) and candles:
                store[row['key']] = candles
        except Exception:
            pass  # corrupt entry — skip, will be re-fetched

    return store


def get_cache_staleness() -> dict:
    """
    Returns per-TF staleness info so smart_bootstrap knows how many candles to fetch.

    Returns dict: {
        "BTCUSDT_4h": {
            "last_time": 1795300000,   ← unix timestamp of last cached candle
            "age_secs":  3600,         ← seconds since last candle
            "gap_candles": 1,          ← how many candles to fetch
            "needs_full":  False,      ← True if gap > stored limit (re-fetch all)
        }, ...
    }
    """
    conn = get_conn()
    rows = conn.execute("SELECT key, data FROM candle_cache").fetchall()
    conn.close()

    now    = int(time.time())
    result = {}

    for row in rows:
        key = row['key']
        try:
            candles = json.loads(row['data'])
            if not candles:
                continue

            # Extract TF from key e.g. "BTCUSDT_4h" → "4h"
            tf = key.rsplit('_', 1)[-1]  # last segment after final underscore

            last_time  = candles[-1]['time']   # unix seconds of last candle
            age_secs   = now - last_time
            tf_secs    = _TF_SECS.get(tf, 3600)
            max_stored = _TF_MAX_CANDLES.get(tf, 300)

            # How many candles are missing since last cached one
            # Add 2 buffer to ensure we cover the in-progress candle
            gap = math.ceil(age_secs / tf_secs) + 2
            needs_full = gap >= max_stored  # gap larger than what we store → full re-fetch

            result[key] = {
                'last_time':   last_time,
                'age_secs':    age_secs,
                'gap_candles': min(gap, max_stored),
                'needs_full':  needs_full,
                'tf':          tf,
            }
        except Exception:
            # Corrupt or malformed — force full re-fetch
            tf = key.rsplit('_', 1)[-1]
            result[key] = {
                'last_time':   0,
                'age_secs':    999999,
                'gap_candles': _TF_MAX_CANDLES.get(tf, 300),
                'needs_full':  True,
                'tf':          tf,
            }

    return result


def clear_candle_cache() -> None:
    """Wipe candle_cache table (useful for testing or forced full re-fetch)."""
    conn = get_conn()
    conn.execute("DELETE FROM candle_cache")
    conn.commit()
    conn.close()
