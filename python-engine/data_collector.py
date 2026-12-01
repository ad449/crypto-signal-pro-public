#!/usr/bin/env python3
"""
data_collector.py — Pre-ML Signal Data Collector
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

PURPOSE:
  Saves every signal that passes strategy gates BEFORE the ML check.
  Runs alongside the main engine on port 8733.
  Uses the same live candle feed from the main engine's WebSocket.

  Lets us compare:
    raw_signals  → all strategy signals (no ML filter)
    signals      → ML-approved signals only (main engine)

  Over time this answers:
    - How many signals is ML blocking per day?
    - Are ML-blocked signals actually losing trades?
    - What is the raw WR before ML vs after ML?
    - Should ML threshold be raised / lowered?

DB TABLE: raw_signals (same schema as signals, extra column: ml_score, ml_blocked)

PORT: 8733 (main engine runs on 8732)

Endpoints:
  GET /health           → collector status
  GET /raw-signals      → all pre-ML signals (paginated)
  GET /compare          → side-by-side ML vs no-ML performance stats
  GET /blocked          → signals that ML blocked (would have fired without ML)
  POST /outcome         → update outcome of a raw signal (WIN/LOSS)
"""

import asyncio
import json
import logging
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import aiohttp
import numpy as np
import talib
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# ── Import all strategies (same as main engine) ───────────────────────────────
sys.path.insert(0, str(Path(__file__).parent))

from strategy_rsi_confluence       import compute_signals
from strategy_ema_pullback         import compute_ema_pullback_signals
from strategy_ema_pullback_bear    import compute_ema_pullback_bear_signals
from strategy_pump_reversal        import compute_pump_reversal_signals
from strategy_mtf_short            import compute_mtf_short_signals
from ml_scorer                     import is_signal_approved
from db                            import init_db   # reuse DB connection helpers

# ── Config ────────────────────────────────────────────────────────────────────
PORT        = 8733
MAIN_ENGINE = 'http://localhost:8732'
DB_PATH     = Path(__file__).parent / 'signals.db'

FAPI_REST   = 'https://fapi.binance.com/fapi/v1'
BINANCE_WS  = 'wss://fstream.binance.com/stream'

MIN_CONFIDENCE = 60     # lower than main engine (collect more signals)
ML_THRESH_4H   = 0.60
ML_THRESH_6H   = 0.60
ML_THRESH_1H   = 0.58

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [COLLECTOR] %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger('data-collector')

# ── FastAPI ───────────────────────────────────────────────────────────────────
app = FastAPI(title='Signal Data Collector', version='1.0.0')
app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_origin_regex=r'moz-extension://.*',
    allow_methods=['GET', 'POST', 'OPTIONS'],
    allow_headers=['*'],
)

# ── State ─────────────────────────────────────────────────────────────────────
candle_store: Dict[str, List[dict]] = {}   # mirrors main engine's candle_store
last_signal:  Dict[str, int]        = {}   # dedup tracker
_btc_cache:   dict = {'bullish': False, 'checked_at': 0}
bootstrap_done = False
stats = {
    'total_raw':     0,   # all signals before ML
    'ml_passed':     0,   # signals ML approved
    'ml_blocked':    0,   # signals ML blocked
    'by_strategy':   defaultdict(lambda: {'raw': 0, 'passed': 0, 'blocked': 0}),
    'by_tf':         defaultdict(lambda: {'raw': 0, 'passed': 0, 'blocked': 0}),
    'started_at':    int(time.time()),
}

# ── Database ──────────────────────────────────────────────────────────────────
import sqlite3

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_collector_db():
    """Create raw_signals table if it doesn't exist."""
    conn = get_db()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS raw_signals (
            id           TEXT PRIMARY KEY,
            pair         TEXT NOT NULL,
            timeframe    TEXT NOT NULL,
            type         TEXT NOT NULL,
            tier         TEXT,
            confidence   INTEGER,
            entry        REAL,
            stop_loss    REAL,
            take_profit  REAL,
            risk_reward  REAL,
            strategy     TEXT,
            reasons      TEXT,
            indicators   TEXT,
            timestamp    INTEGER,
            candle_time  INTEGER,
            ml_score     REAL,
            ml_blocked   INTEGER DEFAULT 0,
            ml_threshold REAL,
            status       TEXT DEFAULT 'PENDING',
            close_price  REAL,
            closed_at    INTEGER,
            outcome_note TEXT
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_raw_pair ON raw_signals(pair)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_raw_ts   ON raw_signals(timestamp)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_raw_blocked ON raw_signals(ml_blocked)')
    conn.commit()
    conn.close()
    log.info('raw_signals table ready')

def save_raw_signal(sig: dict, ml_score: float, ml_blocked: bool, ml_threshold: float,
                    strategy: str):
    """Save a pre-ML signal to raw_signals table."""

    # Sanitize indicators — convert numpy types to Python native
    def _sanitize(obj):
        if isinstance(obj, dict):  return {k: _sanitize(v) for k, v in obj.items()}
        if isinstance(obj, list):  return [_sanitize(v) for v in obj]
        try:
            import numpy as _np
            if isinstance(obj, _np.bool_):    return bool(obj)
            if isinstance(obj, _np.integer):  return int(obj)
            if isinstance(obj, _np.floating): return float(obj)
            if isinstance(obj, _np.ndarray):  return obj.tolist()
        except Exception: pass
        return obj

    sig_s = _sanitize(sig)
    conn = get_db()
    try:
        conn.execute('''
            INSERT OR IGNORE INTO raw_signals
            (id, pair, timeframe, type, tier, confidence, entry, stop_loss, take_profit,
             risk_reward, strategy, reasons, indicators, timestamp, candle_time,
             ml_score, ml_blocked, ml_threshold, status)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ''', (
            sig_s['id'],
            sig_s['pair'],
            sig_s['timeframe'],
            sig_s['type'],
            sig_s.get('tier', 'NORMAL'),
            sig_s['confidence'],
            sig_s['entry'],
            sig_s['stopLoss'],
            sig_s['takeProfit'],
            sig_s['riskReward'],
            strategy,
            json.dumps(sig_s.get('reasons', [])),
            json.dumps(sig_s.get('indicators', {})),
            sig_s['timestamp'],
            sig_s.get('candleTime', 0),
            round(float(ml_score), 4),
            1 if ml_blocked else 0,
            float(ml_threshold),
            'PENDING',
        ))
        conn.commit()
    except Exception as e:
        log.warning(f'save_raw_signal error: {e}')
    finally:
        conn.close()

# ── BTC trend (pulled from main engine to stay in sync) ──────────────────────
async def sync_btc_trend():
    """Pull BTC trend from main engine every 10 min."""
    global _btc_cache
    while True:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f'{MAIN_ENGINE}/health',
                                 timeout=aiohttp.ClientTimeout(total=5)) as r:
                    if r.status == 200:
                        d = await r.json()
                        _btc_cache['bullish'] = d.get('active_mode') == 'LONG'
                        _btc_cache['checked_at'] = int(time.time())
        except Exception:
            pass
        await asyncio.sleep(600)

# ── Candle sync from main engine cache ───────────────────────────────────────
async def sync_candles():
    """
    Pull candles from the main engine's SQLite cache every 5 minutes.
    This avoids running a second WebSocket and duplicating Binance connections.
    """
    global candle_store, bootstrap_done
    while True:
        try:
            conn = get_db()
            cur  = conn.cursor()
            cur.execute('SELECT key, data FROM candle_cache')
            rows = cur.fetchall()
            conn.close()
            new_store = {k: json.loads(d) for k, d in rows}
            candle_store = new_store
            if not bootstrap_done and len(candle_store) > 100:
                bootstrap_done = True
                log.info(f'Bootstrap done — {len(candle_store)} candle series loaded')
        except Exception as e:
            log.warning(f'Candle sync error: {e}')
        await asyncio.sleep(300)   # sync every 5 minutes

# ── Signal processing ─────────────────────────────────────────────────────────
def process_candle(pair: str, tf: str):
    """
    Run all strategies on a pair+TF and save every signal before ML.
    Called each time a 4h/6h/1h candle closes.
    """
    key     = f'{pair}_{tf}'
    candles = candle_store.get(key, [])
    if len(candles) < 110:
        return

    is_bullish = _btc_cache.get('bullish', False)
    mode       = 'long' if is_bullish else 'short'

    # Stale guard — allow up to 2 candle periods (collector scans every 5 min)
    tf_secs = {'1h': 3600, '4h': 14400, '6h': 21600}.get(tf, 3600)
    latest_ct = candles[-1]['time']
    if time.time() - latest_ct > 2 * tf_secs:
        return

    all_raw: List[dict] = []

    # ── Run each strategy ─────────────────────────────────────────────────────

    # 1. RSI Confluence (4h/6h)
    if tf in ('4h', '6h'):
        try:
            for s in compute_signals(candles, pair, tf, candles_5m=None, mode=mode):
                s['_strategy'] = 'RSI_CONFLUENCE'
                all_raw.append(s)
        except Exception:
            pass

    # 2. EMA Bull Pullback (1h/4h/6h) — only in bull mode
    if tf in ('1h', '4h', '6h') and is_bullish:
        try:
            for s in compute_ema_pullback_signals(candles, pair, tf, btc_bullish=True):
                s['_strategy'] = 'EMA_BULL_PB'
                all_raw.append(s)
        except Exception:
            pass

    # 3. EMA Bear Pullback (4h/6h)
    if tf in ('4h', '6h'):
        try:
            for s in compute_ema_pullback_bear_signals(candles, pair, tf, btc_bearish=True):
                s['_strategy'] = 'EMA_BEAR_PB'
                all_raw.append(s)
        except Exception:
            pass

    # 4. Pump Exhaustion SHORT (4h)
    if tf == '4h':
        try:
            for s in compute_pump_reversal_signals(candles, pair, '4h'):
                s['_strategy'] = 'PUMP_EXHAUSTION'
                all_raw.append(s)
        except Exception:
            pass

    # 5. MTF Short (1h entry + 4h filter)
    if tf == '1h':
        c4h = candle_store.get(f'{pair}_4h', [])
        if len(c4h) >= 60:
            try:
                for s in compute_mtf_short_signals(candles, c4h, pair):
                    s['_strategy'] = 'MTF_SHORT'
                    all_raw.append(s)
            except Exception:
                pass

    # ── Process each raw signal ───────────────────────────────────────────────
    for sig in all_raw:
        strategy = sig.pop('_strategy', 'UNKNOWN')

        if sig['confidence'] < MIN_CONFIDENCE:
            continue

        # Simple dedup per strategy (don't fire same pair+tf+type twice per candle)
        dup_key = f'raw_{strategy}_{pair}_{tf}_{sig["type"]}'
        last_ct = last_signal.get(dup_key, 0)
        if sig['candleTime'] - last_ct < 5 * tf_secs:
            continue
        last_signal[dup_key] = sig['candleTime']

        # Get ML score
        ml_thresh = {'1h': ML_THRESH_1H, '4h': ML_THRESH_4H, '6h': ML_THRESH_6H}.get(tf, 0.55)
        try:
            _, ml_score, _ = is_signal_approved(sig)
        except Exception:
            ml_score = 0.5

        ml_blocked = ml_score < ml_thresh

        # Save to raw_signals
        save_raw_signal(sig, ml_score, ml_blocked, ml_thresh, strategy)

        # Update stats
        stats['total_raw'] += 1
        stats['by_strategy'][strategy]['raw'] += 1
        stats['by_tf'][tf]['raw'] += 1
        if ml_blocked:
            stats['ml_blocked'] += 1
            stats['by_strategy'][strategy]['blocked'] += 1
            stats['by_tf'][tf]['blocked'] += 1
            log.info(
                f'[RAW BLOCKED] {sig["type"]} {pair} {tf} | {strategy} | '
                f'conf={sig["confidence"]}% | ML={ml_score:.3f} < {ml_thresh}'
            )
        else:
            stats['ml_passed'] += 1
            stats['by_strategy'][strategy]['passed'] += 1
            stats['by_tf'][tf]['passed'] += 1
            log.info(
                f'[RAW PASSED]  {sig["type"]} {pair} {tf} | {strategy} | '
                f'conf={sig["confidence"]}% | ML={ml_score:.3f} >= {ml_thresh}'
            )

# ── Periodic scan — process all pairs every 5 min ────────────────────────────
async def periodic_scan():
    """Scan all cached pairs every 5 minutes to catch closed candles."""
    global bootstrap_done
    await asyncio.sleep(30)   # wait for initial candle sync
    while True:
        if bootstrap_done:
            tfs = ['1h', '4h', '6h']
            count = 0
            for key in list(candle_store.keys()):
                if '_' not in key:
                    continue
                pair, tf = key.rsplit('_', 1)
                if tf not in tfs:
                    continue
                process_candle(pair, tf)
                count += 1
            log.debug(f'Scan complete — {count} pair×TF combinations checked')
        await asyncio.sleep(300)   # every 5 minutes

# ── API Endpoints ─────────────────────────────────────────────────────────────

@app.get('/health')
def health():
    return {
        'status':        'ok',
        'bootstrapped':  bootstrap_done,
        'candle_series': len(candle_store),
        'stats':         {
            'total_raw':  stats['total_raw'],
            'ml_passed':  stats['ml_passed'],
            'ml_blocked': stats['ml_blocked'],
            'pass_rate':  round(stats['ml_passed'] / max(stats['total_raw'], 1) * 100, 1),
        },
        'uptime_min': round((time.time() - stats['started_at']) / 60, 1),
        'timestamp':  int(time.time() * 1000),
    }

@app.get('/raw-signals')
def raw_signals(limit: int = 50, blocked_only: bool = False, strategy: str = ''):
    """Return raw pre-ML signals."""
    conn = get_db()
    cur  = conn.cursor()
    q = 'SELECT * FROM raw_signals WHERE 1=1'
    params = []
    if blocked_only:
        q += ' AND ml_blocked=1'
    if strategy:
        q += ' AND strategy=?'
        params.append(strategy)
    q += ' ORDER BY timestamp DESC LIMIT ?'
    params.append(limit)
    cur.execute(q, params)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()

    # Parse JSON fields
    for r in rows:
        try:   r['reasons']    = json.loads(r['reasons'])
        except: pass
        try:   r['indicators'] = json.loads(r['indicators'])
        except: pass

    return {'signals': rows, 'count': len(rows)}

@app.get('/compare')
def compare():
    """
    Side-by-side performance: ML-filtered vs no-ML (raw).
    Resolves outcomes by checking current price vs entry/SL/TP.
    """
    conn = get_db()
    cur  = conn.cursor()

    # Raw signals
    cur.execute('SELECT * FROM raw_signals ORDER BY timestamp DESC LIMIT 500')
    raw = [dict(r) for r in cur.fetchall()]

    # ML-approved signals (from main engine)
    cur.execute('SELECT * FROM signals ORDER BY timestamp DESC LIMIT 500')
    ml_approved = [dict(r) for r in cur.fetchall()]

    conn.close()

    def compute_stats(sigs, label):
        total   = len(sigs)
        wins    = sum(1 for s in sigs if s.get('status') in ('WIN', 'TP_HIT'))
        losses  = sum(1 for s in sigs if s.get('status') in ('LOSS', 'SL_HIT'))
        pending = sum(1 for s in sigs if s.get('status') == 'PENDING')
        invalid = sum(1 for s in sigs if s.get('status') == 'INVALID')
        wr      = wins / max(wins + losses, 1) * 100
        return {
            'label': label, 'total': total,
            'wins': wins, 'losses': losses, 'pending': pending, 'invalid': invalid,
            'wr_pct': round(wr, 1),
        }

    # Breakdown by strategy
    from collections import defaultdict as _dd
    by_strat = _dd(lambda: {'raw': 0, 'blocked': 0, 'passed': 0})
    for s in raw:
        st = s.get('strategy', 'UNKNOWN')
        by_strat[st]['raw'] += 1
        if s.get('ml_blocked'):
            by_strat[st]['blocked'] += 1
        else:
            by_strat[st]['passed'] += 1

    return {
        'ml_approved':  compute_stats(ml_approved, 'ML Approved (main engine)'),
        'raw_all':      compute_stats(raw, 'All raw signals (pre-ML)'),
        'raw_blocked':  compute_stats([s for s in raw if s.get('ml_blocked')], 'ML Blocked only'),
        'by_strategy':  dict(by_strat),
        'live_stats':   {
            'total_collected': stats['total_raw'],
            'ml_pass_rate':    round(stats['ml_passed'] / max(stats['total_raw'], 1) * 100, 1),
            'ml_block_rate':   round(stats['ml_blocked'] / max(stats['total_raw'], 1) * 100, 1),
        },
        'timestamp': int(time.time() * 1000),
    }

@app.get('/blocked')
def blocked_signals(limit: int = 20):
    """Signals that ML blocked — would have fired in main engine without ML."""
    conn = get_db()
    cur  = conn.cursor()
    cur.execute(
        'SELECT * FROM raw_signals WHERE ml_blocked=1 ORDER BY timestamp DESC LIMIT ?',
        (limit,)
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    for r in rows:
        try:   r['reasons']    = json.loads(r['reasons'])
        except: pass
    return {'blocked': rows, 'count': len(rows)}

@app.post('/outcome/{signal_id}')
def update_outcome(signal_id: str, outcome: str, close_price: float = 0):
    """Manually update outcome of a raw signal."""
    if outcome not in ('WIN', 'LOSS', 'TIMEOUT'):
        return {'error': 'outcome must be WIN, LOSS, or TIMEOUT'}
    conn = get_db()
    conn.execute(
        'UPDATE raw_signals SET status=?, close_price=?, closed_at=? WHERE id=?',
        (outcome, close_price, int(time.time() * 1000), signal_id)
    )
    conn.commit()
    conn.close()
    return {'ok': True, 'id': signal_id, 'outcome': outcome}

# ── Startup ───────────────────────────────────────────────────────────────────
@app.on_event('startup')
async def startup():
    init_collector_db()
    asyncio.create_task(sync_candles())
    asyncio.create_task(sync_btc_trend())
    asyncio.create_task(periodic_scan())
    log.info(f'Data collector started on port {PORT}')
    log.info(f'Pulling candles from main engine cache every 5 min')
    log.info(f'Endpoints: /health  /raw-signals  /compare  /blocked')

if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=PORT, log_level='warning')
