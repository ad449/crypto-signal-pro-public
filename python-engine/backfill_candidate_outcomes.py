#!/usr/bin/env python3
"""
backfill_candidate_outcomes.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
FEAT-003 — Backfill outcome labels for existing raw_signals candidates and
persist the validated replay-walk candidates into raw_signals.

Run:
    cd /media/adveeha/ad2/extention/python-engine
    python3 backfill_candidate_outcomes.py

What it does:
  1. Fetches fresh candles (top-40 USDT perps by volume) and merges into
     candles_cache.json atomically.
  2. Labels existing raw_signals rows whose outcome IS NULL via trail-aware
     simulation on cached candles.
  3. Walks the full candle windows calling FVG (1h), PEAK (4h), EMA_BEAR
     (4h + 6h) and INSERTs OR IGNOREs new candidate rows, then labels them.
  4. Back-fills candle_features / hour_utc for ACTIVE rows where those are NULL.

Never imports main.py (FastAPI/WS side effects).
"""

import sys
import os
import json
import sqlite3
import time
import requests
import logging
from pathlib import Path
from typing import Optional

# ── Add engine dir to sys.path so strategy_* and ml_scorer are importable ─────
ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import numpy as np

import strategy_fvg
import strategy_peak_reversal
import strategy_ema_pullback_bear
import ml_scorer
from trail_engine import STEP_UP_TRAIL

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('backfill')

# ── Paths ──────────────────────────────────────────────────────────────────────
DB_PATH    = ENGINE_DIR / 'signals.db'
CACHE_PATH = ENGINE_DIR / 'candles_cache.json'

# ── Active / dead label sets ──────────────────────────────────────────────────
ACTIVE_LABELS = {
    'FVG_FILL',                       # SHORT rows only
    'PEAK_REVERSAL_SHORT',
    'EMA_BEAR_EMA21_TOUCH_REJECT',
    'EMA_BEAR_EMA50_TOUCH_REJECT',
}

DEAD_LABELS = {
    'MTF_SHORT', 'VOLUME_SPIKE_DUMP', 'VOLUME_SPIKE_PUMP', 'BREAKOUT_LONG',
    'PUMP_EXHAUSTION', 'PUMP_EXHAUSTION_SHORT', 'EMA_BEAR_RSI_PEAK_TURN',
    'EMA_CROSSOVER', 'VWAP_REJECTION', 'RSI_DIVERGENCE', 'LIQUIDITY_GRAB',
    'BB_RANGE',
}

# Stablecoins to skip during fresh fetch
STABLECOINS = {
    'RLUSDUSDT', 'USD1USDT', 'TUSDUSDT', 'USDPUSDT', 'SUSDUSDT', 'DAIUSDT',
    'FDUSDUSDT', 'BUSDUSDT', 'EURUSDT', 'GBPUSDT', 'PAXGUSDT', 'XAUTUSDT',
    'UUSDT', 'USDCUSDT', 'PYUSDUSDT', 'AUDUSDT', 'BRLLUSDT', 'XUSDUSDT',
}

BINANCE_FUTURES = 'https://fapi.binance.com/fapi/v1'
FETCH_INTERVALS = ('1h', '4h', '6h')
TOP_N_SYMBOLS   = 40


# ════════════════════════════════════════════════════════════════════════════════
# Helpers
# ════════════════════════════════════════════════════════════════════════════════

def _norm_time(t) -> int:
    """Return candle timestamp in seconds; divide by 1000 if >1e12."""
    t = int(t)
    return t // 1000 if t > 1_000_000_000_000 else t


def load_candles_cache() -> dict:
    """Load candles_cache.json; skip __meta__ key."""
    with open(CACHE_PATH, 'r') as f:
        raw = json.load(f)
    out = {}
    for k, v in raw.items():
        if k == '__meta__':
            continue
        # Normalize timestamps in-place
        normalized = []
        for row in v:
            r = list(row)
            r[0] = _norm_time(r[0])
            normalized.append(r)
        out[k] = normalized
    return out


def save_candles_cache(cache: dict, meta: dict) -> None:
    """Atomically write cache dict back to candles_cache.json."""
    out = {'__meta__': meta}
    out.update(cache)
    tmp = str(CACHE_PATH) + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(out, f)
    os.replace(tmp, str(CACHE_PATH))


def to_dicts(rows: list) -> list:
    """Convert [[time, o, h, l, c, v], ...] to [{time,open,...}, ...]."""
    return [
        {'time': r[0], 'open': r[1], 'high': r[2],
         'low': r[3], 'close': r[4], 'volume': r[5]}
        for r in rows
    ]


def strip_label(strategy: str) -> str:
    """Remove '|SESSION_BLOCKED_*' and '|PATTERN_CONFLICT_*' suffixes."""
    if '|SESSION_BLOCKED_' in strategy:
        strategy = strategy.split('|SESSION_BLOCKED_')[0]
    if '|PATTERN_CONFLICT_' in strategy:
        strategy = strategy.split('|PATTERN_CONFLICT_')[0]
    return strategy


def resolve_label(strategy: str, sig_type: str, indicators_json: str) -> Optional[str]:
    """
    Map a raw strategy string to a training label or None (excluded).
    Returns one of ACTIVE_LABELS, or None to skip.
    """
    base = strip_label(strategy)

    # FVG_FILL_LONG_OFF is the LONG side — excluded
    if base == 'FVG_FILL_LONG_OFF':
        return None
    # FVG_FILL: only SHORT rows are ACTIVE
    if base == 'FVG_FILL':
        return 'FVG_FILL' if sig_type == 'SHORT' else None

    if base in ('PEAK_REVERSAL_SHORT',
                'EMA_BEAR_EMA21_TOUCH_REJECT',
                'EMA_BEAR_EMA50_TOUCH_REJECT'):
        return base

    # Legacy EMA_BEAR_PB — map to subtype via indicators JSON
    if base == 'EMA_BEAR_PB':
        try:
            ind = json.loads(indicators_json) if isinstance(indicators_json, str) else (indicators_json or {})
        except Exception:
            ind = {}
        st = ind.get('setup_type', '')
        if st == 'EMA21_TOUCH_REJECT':
            return 'EMA_BEAR_EMA21_TOUCH_REJECT'
        if st == 'EMA50_TOUCH_REJECT':
            return 'EMA_BEAR_EMA50_TOUCH_REJECT'
        return None  # RSI_PEAK_TURN or unknown — excluded

    if base in DEAD_LABELS:
        return None  # explicitly dead — skip

    return None  # anything else excluded


# ════════════════════════════════════════════════════════════════════════════════
# Trail-aware simulator
# ════════════════════════════════════════════════════════════════════════════════

def simulate(candles_after: list, entry: float, sl: float, tp: float,
             is_long: bool) -> dict:
    """
    Trail-aware outcome simulator.

    - Entry at the signal candle close (candles_after starts AFTER signal candle).
    - TP: later candle high (LONG) / low (SHORT) touches TP.
    - SL: only on a candle CLOSE beyond SL.
    - Cap: 60 bars.
    - rr = |TP-entry|/|entry-SL| on TP, -1.0 on SL.
    - Step-up locks applied on CLOSE progression once MFE >= 0.8R.

    Returns:
        outcome      : 'WIN' | 'LOSS' | 'OPEN'
        rr_achieved  : float
        mfe_r        : float (maximum favourable excursion in R)
        mae_r        : float (maximum adverse excursion in R, positive = against us)
    """
    sl_dist = abs(entry - sl)
    if sl_dist == 0:
        return {'outcome': 'OPEN', 'rr_achieved': 0.0, 'mfe_r': 0.0, 'mae_r': 0.0}

    cap = candles_after[:60]
    if not cap:
        return {'outcome': 'OPEN', 'rr_achieved': 0.0, 'mfe_r': 0.0, 'mae_r': 0.0}

    locked_sl = sl          # current locked SL level (step-up trail)
    next_step = 0           # index into STEP_UP_TRAIL
    mfe_r = 0.0
    mae_r = 0.0

    for c in cap:
        h = c['high']
        l = c['low']
        close = c['close']

        # Update MFE / MAE using intra-candle extremes
        if is_long:
            fav_r = (h - entry) / sl_dist
            adv_r = (entry - l) / sl_dist
        else:
            fav_r = (entry - l) / sl_dist
            adv_r = (h - entry) / sl_dist
        mfe_r = max(mfe_r, fav_r)
        mae_r = max(mae_r, adv_r)

        # ── Step-up trail: advance locked SL on CLOSE progression ──────────
        if mfe_r >= 0.8:
            while next_step < len(STEP_UP_TRAIL):
                thresh_r, lock_r = STEP_UP_TRAIL[next_step]
                # Use close-based profit for lock advancement
                close_r = (close - entry) / sl_dist if is_long else (entry - close) / sl_dist
                if close_r >= thresh_r:
                    new_locked = (entry + lock_r * sl_dist) if is_long else (entry - lock_r * sl_dist)
                    if is_long:
                        locked_sl = max(locked_sl, new_locked)
                    else:
                        locked_sl = min(locked_sl, new_locked)
                    next_step += 1
                else:
                    break

        eff_sl = locked_sl

        # ── TP check: intra-candle high/low touch ───────────────────────────
        tp_hit = (h >= tp) if is_long else (l <= tp)

        # ── SL check: only on candle CLOSE beyond SL ───────────────────────
        sl_hit = (close <= eff_sl) if is_long else (close >= eff_sl)

        if tp_hit:
            rr_tp = abs(tp - entry) / sl_dist
            # Check if the locked SL was tighter than TP rr (trail exit wins)
            if sl_hit:
                # Both hit same candle: if open already past TP, TP first
                if (is_long and c['open'] >= tp) or (not is_long and c['open'] <= tp):
                    return {'outcome': 'WIN', 'rr_achieved': round(rr_tp, 4),
                            'mfe_r': round(mfe_r, 4), 'mae_r': round(mae_r, 4)}
                # Otherwise trail stop hit
                lock_r_achieved = (eff_sl - entry) / sl_dist if is_long else (entry - eff_sl) / sl_dist
                o = 'WIN' if lock_r_achieved > 0 else 'LOSS'
                return {'outcome': o, 'rr_achieved': round(lock_r_achieved, 4),
                        'mfe_r': round(mfe_r, 4), 'mae_r': round(mae_r, 4)}
            return {'outcome': 'WIN', 'rr_achieved': round(rr_tp, 4),
                    'mfe_r': round(mfe_r, 4), 'mae_r': round(mae_r, 4)}

        if sl_hit:
            lock_r_achieved = (eff_sl - entry) / sl_dist if is_long else (entry - eff_sl) / sl_dist
            o = 'WIN' if lock_r_achieved > 0 else 'LOSS'
            return {'outcome': o, 'rr_achieved': round(lock_r_achieved, 4),
                    'mfe_r': round(mfe_r, 4), 'mae_r': round(mae_r, 4)}

    # Cap reached
    last_close = cap[-1]['close']
    running_r = (last_close - entry) / sl_dist if is_long else (entry - last_close) / sl_dist
    return {'outcome': 'OPEN', 'rr_achieved': round(running_r, 4),
            'mfe_r': round(mfe_r, 4), 'mae_r': round(mae_r, 4)}


# ════════════════════════════════════════════════════════════════════════════════
# Fresh candle fetch
# ════════════════════════════════════════════════════════════════════════════════

def fetch_top_symbols(session: requests.Session) -> list:
    """Return top-N liquid USDT perp symbols excluding stablecoins and EXCLUDED sets."""
    excluded = STABLECOINS | strategy_fvg.EXCLUDED | strategy_peak_reversal.EXCLUDED | strategy_ema_pullback_bear.EXCLUDED
    try:
        resp = session.get(f'{BINANCE_FUTURES}/ticker/24hr', timeout=15)
        resp.raise_for_status()
        tickers = resp.json()
    except Exception as e:
        log.warning(f'Failed to fetch tickers: {e}')
        return []
    usdt = [t for t in tickers
            if isinstance(t, dict)
            and t.get('symbol', '').endswith('USDT')
            and t.get('symbol', '') not in excluded]
    usdt.sort(key=lambda t: float(t.get('quoteVolume', 0)), reverse=True)
    return [t['symbol'] for t in usdt[:TOP_N_SYMBOLS]]


def fetch_klines_paged(session: requests.Session, symbol: str, interval: str,
                       existing_rows: list) -> list:
    """
    Fetch klines for symbol/interval via endTime paging.
    Returns list of [time_s, o, h, l, c, v] rows newer than existing data.
    """
    # Determine start: fetch data after the last cached candle
    if existing_rows:
        last_t = existing_rows[-1][0]  # already seconds
        start_ms = (last_t + 1) * 1000
    else:
        # 1500 hours / 375 4h / 250 6h bars back
        hours_back = {'1h': 1500, '4h': 1500, '6h': 1500}.get(interval, 1500)
        start_ms = int((time.time() - hours_back * 3600) * 1000)

    all_rows = []
    end_ms = None  # paging uses endTime going forward from start

    while True:
        params = {
            'symbol': symbol,
            'interval': interval,
            'limit': 500,
        }
        if end_ms is None:
            params['startTime'] = start_ms
        else:
            params['startTime'] = start_ms
            params['endTime'] = end_ms

        try:
            resp = session.get(f'{BINANCE_FUTURES}/klines', params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            log.warning(f'  klines fetch failed {symbol}/{interval}: {e}')
            break

        if not data or not isinstance(data, list):
            break

        new_rows = []
        for k in data:
            t_s = _norm_time(k[0])
            new_rows.append([t_s, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])])

        all_rows.extend(new_rows)

        if len(data) < 500:
            break  # last page

        # Next page starts after the last returned candle
        start_ms = new_rows[-1][0] * 1000 + 1
        time.sleep(0.2)

    return all_rows


def fetch_and_merge_candles(cache: dict) -> tuple:
    """
    Fetch fresh candles for top-40 symbols and merge into cache dict.
    Returns (updated_cache, fetch_counts_dict).
    """
    session = requests.Session()
    session.headers.update({'User-Agent': 'backfill/1.0'})

    symbols = fetch_top_symbols(session)
    if not symbols:
        log.warning('No symbols fetched — skipping network refresh')
        return cache, {}

    fetch_counts = {}
    for sym in symbols:
        for interval in FETCH_INTERVALS:
            key = f'{sym}_{interval}'
            existing = cache.get(key, [])
            time.sleep(0.2)
            new_rows = fetch_klines_paged(session, sym, interval, existing)
            if not new_rows:
                continue
            # Merge: combine existing + new, dedupe by time, sort
            combined = existing + new_rows
            seen = {}
            for r in combined:
                seen[r[0]] = r  # last write wins
            merged = sorted(seen.values(), key=lambda r: r[0])
            cache[key] = merged
            fetch_counts[key] = len(new_rows)

    total = sum(fetch_counts.values())
    log.info(f'Fetched {total} new candle rows across {len(fetch_counts)} keys')
    return cache, fetch_counts


# ════════════════════════════════════════════════════════════════════════════════
# DB helpers
# ════════════════════════════════════════════════════════════════════════════════

def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def ensure_columns(conn: sqlite3.Connection) -> None:
    """Ensure all v5 training columns exist (idempotent)."""
    for col, typ in (
        ('candle_features', 'TEXT'),
        ('hour_utc',        'INTEGER'),
        ('outcome',         'TEXT'),
        ('rr_achieved',     'REAL'),
        ('mfe_r',           'REAL'),
        ('mae_r',           'REAL'),
        ('resolved_at',     'INTEGER'),
        ('label_source',    'TEXT'),
    ):
        try:
            conn.execute(f'ALTER TABLE raw_signals ADD COLUMN {col} {typ}')
        except sqlite3.OperationalError:
            pass
    conn.commit()


# ════════════════════════════════════════════════════════════════════════════════
# Step A/B/C  — label existing raw_signals rows
# ════════════════════════════════════════════════════════════════════════════════

def backfill_existing(conn: sqlite3.Connection, cache: dict) -> dict:
    """
    Label existing raw_signals rows with outcome IS NULL.
    Returns per-strategy counts dict.
    """
    rows = conn.execute("""
        SELECT id, pair, timeframe, type, strategy, entry, stop_loss, take_profit,
               candle_time, indicators, reasons, candle_features
        FROM raw_signals
        WHERE candle_time > 0
          AND outcome IS NULL
          AND timeframe IN ('1h','4h','6h')
    """).fetchall()

    log.info(f'Backfill existing: found {len(rows)} unlabeled rows in 1h/4h/6h')

    updates = []
    skipped = 0
    for row in rows:
        label = resolve_label(row['strategy'], row['type'], row['indicators'] or '{}')
        if label is None:
            skipped += 1
            continue

        pair = row['pair']
        tf   = row['timeframe']
        ct   = int(row['candle_time'])
        key  = f'{pair}_{tf}'
        all_rows = cache.get(key, [])

        # Filter candles to those at or before candle_time
        window = [r for r in all_rows if r[0] <= ct]
        if len(window) < 2:
            skipped += 1
            continue

        # Candles for feature extraction: last 60 up to and including signal candle
        feat_rows  = window[-60:]
        # Candles after signal candle for simulation
        after_rows = [r for r in all_rows if r[0] > ct]

        is_long = (row['type'] == 'LONG')
        entry   = float(row['entry'])
        sl      = float(row['stop_loss'])
        tp      = float(row['take_profit'])

        result = simulate(to_dicts(after_rows), entry, sl, tp, is_long)

        # Candle features (backfill if NULL)
        cf_val = row['candle_features']
        if not cf_val:
            try:
                feats = ml_scorer._extract_candle_features(to_dicts(feat_rows))
                cf_val = json.dumps([round(float(x), 6) for x in feats])
            except Exception:
                cf_val = None

        # hour_utc
        hour_utc = (ct // 3600) % 24

        updates.append((
            result['outcome'],
            result['rr_achieved'],
            result['mfe_r'],
            result['mae_r'],
            int(time.time()),
            'trail_sim',
            cf_val,
            hour_utc,
            row['id'],
        ))

        if len(updates) % 500 == 0:
            _flush_updates(conn, updates)
            updates = []

    if updates:
        _flush_updates(conn, updates)

    log.info(f'Backfill existing: labeled {len(rows) - skipped}, skipped {skipped}')
    return {}


def _flush_updates(conn: sqlite3.Connection, updates: list) -> None:
    conn.executemany("""
        UPDATE raw_signals
        SET outcome=?, rr_achieved=?, mfe_r=?, mae_r=?,
            resolved_at=?, label_source=?,
            candle_features=COALESCE(candle_features, ?),
            hour_utc=COALESCE(hour_utc, ?)
        WHERE id=?
    """, updates)
    conn.commit()


# ════════════════════════════════════════════════════════════════════════════════
# Step D — replay walk + INSERT candidates
# ════════════════════════════════════════════════════════════════════════════════

def _build_id(pair: str, candle_time: int, strategy_label: str) -> str:
    return f'{pair}_{candle_time}_{strategy_label}'


def _row_exists(conn: sqlite3.Connection, pair: str, timeframe: str,
                strategy: str, sig_type: str, candle_time: int) -> bool:
    r = conn.execute("""
        SELECT 1 FROM raw_signals
        WHERE pair=? AND timeframe=? AND strategy=? AND type=? AND candle_time=?
        LIMIT 1
    """, (pair, timeframe, strategy, sig_type, candle_time)).fetchone()
    return r is not None


def insert_candidate(conn: sqlite3.Connection, sig: dict, strategy_label: str,
                     candles_window: list) -> bool:
    """
    INSERT OR IGNORE a replay candidate into raw_signals.
    Returns True if the row was newly inserted (not a dupe).
    """
    pair     = sig['pair']
    tf       = sig['timeframe']
    ct       = int(sig['candleTime'])
    sig_type = sig['type']

    if _row_exists(conn, pair, tf, strategy_label, sig_type, ct):
        return False

    row_id = _build_id(pair, ct, strategy_label)

    feat_rows = candles_window[-60:]
    cf_val = None
    try:
        feats = ml_scorer._extract_candle_features(to_dicts(feat_rows))
        cf_val = json.dumps([round(float(x), 6) for x in feats])
    except Exception:
        pass

    hour_utc = (ct // 3600) % 24

    ind = sig.get('indicators', {})

    conn.execute("""
        INSERT OR IGNORE INTO raw_signals
        (id, pair, timeframe, type, tier, confidence,
         entry, stop_loss, take_profit, risk_reward,
         strategy, reasons, indicators, timestamp, candle_time,
         ml_score, ml_blocked, ml_threshold, status,
         candle_features, hour_utc,
         outcome, rr_achieved, mfe_r, mae_r, resolved_at, label_source)
        VALUES (?,?,?,?,?,?, ?,?,?,?, ?,?,?,?,?, ?,?,?,?, ?,?, ?,?,?,?,?,?)
    """, (
        row_id,
        pair, tf, sig_type,
        sig.get('tier', 'NORMAL'), int(sig.get('confidence', 0)),
        float(sig.get('entry', 0)),
        float(sig.get('stopLoss') or sig.get('stop_loss') or 0),
        float(sig.get('takeProfit') or sig.get('take_profit') or 0),
        float(sig.get('riskReward') or sig.get('risk_reward') or 0),
        strategy_label,
        json.dumps(sig.get('reasons', [])),
        json.dumps(ind) if isinstance(ind, dict) else str(ind),
        int(sig.get('timestamp', int(time.time() * 1000))),
        ct,
        0.0, 0, 0.0, 'PENDING',
        cf_val, hour_utc,
        None, None, None, None, None, None,
    ))
    return True


def replay_walk(conn: sqlite3.Connection, cache: dict) -> dict:
    """
    Walk cached windows calling strategy compute functions.
    INSERTs new candidates, then labels them.
    Returns per-strategy inserted counts.
    """
    # ── Neutralize FVG wall-clock cooldown ───────────────────────────────────
    strategy_fvg.COOLDOWN_SECS['1h'] = 0
    strategy_fvg.COOLDOWN_SECS['4h'] = 0
    strategy_fvg._last_fire.clear()

    inserted_ids: dict[str, list] = {
        'FVG_FILL': [],
        'PEAK_REVERSAL_SHORT': [],
        'EMA_BEAR_EMA21_TOUCH_REJECT': [],
        'EMA_BEAR_EMA50_TOUCH_REJECT': [],
    }

    keys_1h = sorted(k for k in cache if k.endswith('_1h'))
    keys_4h = sorted(k for k in cache if k.endswith('_4h'))
    keys_6h = sorted(k for k in cache if k.endswith('_6h'))

    total_checked = 0

    # ── 1h FVG walk ──────────────────────────────────────────────────────────
    log.info(f'FVG 1h walk over {len(keys_1h)} pairs ...')
    for key in keys_1h:
        pair = key[:-3]  # strip '_1h'
        rows = cache[key]
        # Reset per-pair cooldown so every pair fires independently
        strategy_fvg._last_fire.clear()

        for i in range(50, len(rows), 2):
            window = rows[:i + 1]
            dicts  = to_dicts(window)
            try:
                sigs = strategy_fvg.compute_fvg_signals(dicts, pair, '1h')
            except Exception:
                continue
            # Update cooldown timestamp so next window checks fresh
            strategy_fvg._last_fire.clear()

            for sig in sigs:
                if sig.get('type') != 'SHORT':
                    continue
                total_checked += 1
                strat_lbl = 'FVG_FILL'
                if insert_candidate(conn, sig, strat_lbl, window):
                    ct = int(sig['candleTime'])
                    row_id = _build_id(pair, ct, strat_lbl)
                    inserted_ids[strat_lbl].append(row_id)

        if len(inserted_ids['FVG_FILL']) % 50 == 0 and inserted_ids['FVG_FILL']:
            conn.commit()

    conn.commit()
    log.info(f'FVG 1h: checked {total_checked} candidates, inserted {len(inserted_ids["FVG_FILL"])} new rows')

    # ── 4h PEAK + EMA_BEAR walk ───────────────────────────────────────────────
    log.info(f'PEAK+EMA_BEAR 4h walk over {len(keys_4h)} pairs ...')
    peak_count = 0
    ema_21_count = 0
    ema_50_count = 0
    for key in keys_4h:
        pair = key[:-3]
        rows = cache[key]

        for i in range(50, len(rows), 1):
            window = rows[:i + 1]
            dicts  = to_dicts(window)

            # PEAK_REVERSAL_SHORT
            try:
                sigs = strategy_peak_reversal.compute_peak_reversal_signals(dicts, pair, '4h')
            except Exception:
                sigs = []
            for sig in sigs:
                strat_lbl = 'PEAK_REVERSAL_SHORT'
                if insert_candidate(conn, sig, strat_lbl, window):
                    ct = int(sig['candleTime'])
                    inserted_ids[strat_lbl].append(_build_id(pair, ct, strat_lbl))
                    peak_count += 1

            # EMA_BEAR 4h
            try:
                sigs = strategy_ema_pullback_bear.compute_ema_pullback_bear_signals(
                    dicts, pair, '4h', btc_bearish=True)
            except Exception:
                sigs = []
            for sig in sigs:
                st = sig.get('indicators', {}).get('setup_type', '')
                if st == 'EMA21_TOUCH_REJECT':
                    strat_lbl = 'EMA_BEAR_EMA21_TOUCH_REJECT'
                    ema_21_count += 1
                elif st == 'EMA50_TOUCH_REJECT':
                    strat_lbl = 'EMA_BEAR_EMA50_TOUCH_REJECT'
                    ema_50_count += 1
                else:
                    continue  # RSI_PEAK_TURN excluded
                if insert_candidate(conn, sig, strat_lbl, window):
                    ct = int(sig['candleTime'])
                    inserted_ids[strat_lbl].append(_build_id(pair, ct, strat_lbl))

        if (peak_count + ema_21_count + ema_50_count) % 100 == 0:
            conn.commit()

    conn.commit()

    # ── 6h EMA_BEAR walk ─────────────────────────────────────────────────────
    log.info(f'EMA_BEAR 6h walk over {len(keys_6h)} pairs ...')
    for key in keys_6h:
        pair = key[:-3]
        rows = cache[key]

        for i in range(50, len(rows), 1):
            window = rows[:i + 1]
            dicts  = to_dicts(window)
            try:
                sigs = strategy_ema_pullback_bear.compute_ema_pullback_bear_signals(
                    dicts, pair, '6h', btc_bearish=True)
            except Exception:
                sigs = []
            for sig in sigs:
                st = sig.get('indicators', {}).get('setup_type', '')
                if st == 'EMA21_TOUCH_REJECT':
                    strat_lbl = 'EMA_BEAR_EMA21_TOUCH_REJECT'
                elif st == 'EMA50_TOUCH_REJECT':
                    strat_lbl = 'EMA_BEAR_EMA50_TOUCH_REJECT'
                else:
                    continue
                if insert_candidate(conn, sig, strat_lbl, window):
                    ct = int(sig['candleTime'])
                    inserted_ids[strat_lbl].append(_build_id(pair, ct, strat_lbl))

    conn.commit()

    # Summarise
    for lbl, ids in inserted_ids.items():
        log.info(f'  Inserted {len(ids)} {lbl} rows')

    # ── Label all newly inserted rows ─────────────────────────────────────────
    log.info('Labeling newly inserted replay rows ...')
    for strat_lbl, ids in inserted_ids.items():
        if not ids:
            continue
        # Fetch in batches of 500
        for batch_start in range(0, len(ids), 500):
            batch_ids = ids[batch_start:batch_start + 500]
            placeholders = ','.join('?' * len(batch_ids))
            new_rows = conn.execute(f"""
                SELECT id, pair, timeframe, type, entry, stop_loss, take_profit,
                       candle_time, candle_features
                FROM raw_signals
                WHERE id IN ({placeholders}) AND outcome IS NULL
            """, batch_ids).fetchall()

            updates = []
            for row in new_rows:
                pair = row['pair']
                tf   = row['timeframe']
                ct   = int(row['candle_time'])
                key  = f'{pair}_{tf}'
                all_rows = cache.get(key, [])
                after_rows = [r for r in all_rows if r[0] > ct]
                is_long = (row['type'] == 'LONG')
                result  = simulate(to_dicts(after_rows),
                                   float(row['entry']),
                                   float(row['stop_loss']),
                                   float(row['take_profit']),
                                   is_long)
                cf_val  = row['candle_features']
                if not cf_val:
                    feat_rows = [r for r in all_rows if r[0] <= ct][-60:]
                    try:
                        feats = ml_scorer._extract_candle_features(to_dicts(feat_rows))
                        cf_val = json.dumps([round(float(x), 6) for x in feats])
                    except Exception:
                        cf_val = None
                hour_utc = (ct // 3600) % 24
                updates.append((
                    result['outcome'], result['rr_achieved'],
                    result['mfe_r'], result['mae_r'],
                    int(time.time()), 'trail_sim',
                    cf_val, hour_utc,
                    row['id'],
                ))
            if updates:
                _flush_updates(conn, updates)

    return {k: len(v) for k, v in inserted_ids.items()}


# ════════════════════════════════════════════════════════════════════════════════
# Step E — backfill candle_features / hour_utc for ACTIVE rows where NULL
# ════════════════════════════════════════════════════════════════════════════════

def backfill_missing_features(conn: sqlite3.Connection, cache: dict) -> int:
    """
    For every ACTIVE resolved row still missing candle_features or hour_utc,
    compute and fill them from the cache.
    """
    rows = conn.execute("""
        SELECT id, pair, timeframe, candle_time
        FROM raw_signals
        WHERE outcome IS NOT NULL
          AND strategy IN (
            'FVG_FILL','PEAK_REVERSAL_SHORT',
            'EMA_BEAR_EMA21_TOUCH_REJECT','EMA_BEAR_EMA50_TOUCH_REJECT',
            'EMA_BEAR_PB'
          )
          AND (candle_features IS NULL OR hour_utc IS NULL)
    """).fetchall()

    if not rows:
        return 0

    updates = []
    for row in rows:
        ct  = int(row['candle_time'])
        key = f"{row['pair']}_{row['timeframe']}"
        all_rows  = cache.get(key, [])
        feat_rows = [r for r in all_rows if r[0] <= ct][-60:]
        cf_val = None
        try:
            feats = ml_scorer._extract_candle_features(to_dicts(feat_rows))
            cf_val = json.dumps([round(float(x), 6) for x in feats])
        except Exception:
            pass
        hour_utc = (ct // 3600) % 24
        updates.append((cf_val, hour_utc, row['id']))

    conn.executemany("""
        UPDATE raw_signals
        SET candle_features=COALESCE(candle_features, ?),
            hour_utc=COALESCE(hour_utc, ?)
        WHERE id=?
    """, updates)
    conn.commit()
    log.info(f'Backfilled candle_features/hour_utc for {len(updates)} rows')
    return len(updates)


# ════════════════════════════════════════════════════════════════════════════════
# Reporting
# ════════════════════════════════════════════════════════════════════════════════

def print_report(conn: sqlite3.Connection, count_before: int,
                 fetch_counts: dict) -> None:
    count_after = conn.execute('SELECT COUNT(*) FROM raw_signals').fetchone()[0]
    labeled = conn.execute(
        "SELECT COUNT(*) FROM raw_signals WHERE outcome IS NOT NULL"
    ).fetchone()[0]
    open_ct = conn.execute(
        "SELECT COUNT(*) FROM raw_signals WHERE outcome='OPEN'"
    ).fetchone()[0]

    print('\n' + '=' * 60)
    print(f'raw_signals rows  BEFORE : {count_before}')
    print(f'raw_signals rows  AFTER  : {count_after}')
    print(f'  new rows inserted      : {count_after - count_before}')
    print(f'  labeled (outcome set)  : {labeled}')
    print(f'  OPEN (cap reached)     : {open_ct}')
    print()

    rows = conn.execute("""
        SELECT strategy, outcome, COUNT(*) AS n
        FROM raw_signals
        WHERE outcome IS NOT NULL
          AND strategy IN (
            'FVG_FILL','PEAK_REVERSAL_SHORT',
            'EMA_BEAR_EMA21_TOUCH_REJECT','EMA_BEAR_EMA50_TOUCH_REJECT'
          )
        GROUP BY strategy, outcome
        ORDER BY strategy, outcome
    """).fetchall()

    per_strat: dict = {}
    for r in rows:
        s = r[0]; o = r[1]; n = r[2]
        per_strat.setdefault(s, {})
        per_strat[s][o] = n

    print('Per-strategy labeled counts (ACTIVE strategies only):')
    total_active_labeled = 0
    for strat, counts in sorted(per_strat.items()):
        w = counts.get('WIN', 0)
        l = counts.get('LOSS', 0)
        op = counts.get('OPEN', 0)
        total = w + l + op
        total_active_labeled += w + l  # OPEN excluded from acceptance count
        wr = f'{w/(w+l)*100:.1f}%' if (w + l) > 0 else 'N/A'
        print(f'  {strat:<40} WIN={w} LOSS={l} OPEN={op}  WR={wr}  total={total}')

    print(f'\nActive strategy labeled rows (WIN+LOSS): {total_active_labeled}')
    if total_active_labeled >= 900:
        print('  ✅ Target >= 900 met')
    else:
        print(f'  ⚠️  Below target 900 — shortfall {900 - total_active_labeled} rows')

    if fetch_counts:
        print(f'\nFresh candle rows fetched: {sum(fetch_counts.values())} across {len(fetch_counts)} keys')
    else:
        print('\nFresh candle fetch: skipped or failed — cached data only')
    print('=' * 60)


# ════════════════════════════════════════════════════════════════════════════════
# Main
# ════════════════════════════════════════════════════════════════════════════════

def main():
    log.info('=== backfill_candidate_outcomes.py starting ===')

    # ── Load cache ────────────────────────────────────────────────────────────
    with open(CACHE_PATH, 'r') as f:
        raw_cache_full = json.load(f)
    meta = raw_cache_full.get('__meta__', {})
    cache = load_candles_cache()
    log.info(f'Cache loaded: {len(cache)} keys')

    # ── Fetch fresh candles ───────────────────────────────────────────────────
    try:
        cache, fetch_counts = fetch_and_merge_candles(cache)
        save_candles_cache(cache, meta)
        log.info('candles_cache.json updated atomically')
    except Exception as e:
        fetch_counts = {}
        log.warning(f'Fresh fetch failed ({e}) — continuing with cached data only')

    # ── Open DB ───────────────────────────────────────────────────────────────
    conn = get_conn()
    ensure_columns(conn)

    count_before = conn.execute('SELECT COUNT(*) FROM raw_signals').fetchone()[0]
    log.info(f'raw_signals rows before: {count_before}')

    # ── Backfill existing unlabeled rows ─────────────────────────────────────
    backfill_existing(conn, cache)

    # ── Replay walk + insert new candidates ──────────────────────────────────
    replay_walk(conn, cache)

    # ── Backfill missing candle_features / hour_utc ───────────────────────────
    backfill_missing_features(conn, cache)

    # ── Print report ──────────────────────────────────────────────────────────
    print_report(conn, count_before, fetch_counts)

    conn.close()
    log.info('=== backfill_candidate_outcomes.py done ===')


if __name__ == '__main__':
    main()
