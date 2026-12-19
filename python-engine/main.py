#!/usr/bin/env python3
"""
main.py — Crypto Signal Pro Python Engine  (v3 — Full Market Scanner)

Changes from v2:
  • 140 backtest-proven profitable pairs (WR≥70%, ≥5 resolved signals)
  • Timeframes: 15m, 30m, 4h, 6h  (best from 7-day backtest across 636 pairs)
  • Confidence threshold: ≥60% (optimal from analysis)
  • 15-minute full market scanner: re-screens ALL Binance USDT pairs every 15 min
    → finds new coins that become oversold + above EMA200
    → removes coins that fall below EMA200 or lose edge
  • Trailing stop: activates +0.5R, trails 0.35R below peak (75% WR proven)

Usage:
  python3 main.py              # Start
  python3 main.py --debug      # Debug logging
"""
import asyncio
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import aiohttp
from aiohttp.resolver import ThreadedResolver
import numpy as np
import talib
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import uvicorn

from db import (init_db, save_signal, get_recent_signals,
                get_pending_signals, update_signal_outcome, get_performance_stats,
                cleanup_duplicates)
from strategy_rsi_confluence import compute_signals, TRAIL_ACTIVATE_R, TRAIL_DISTANCE_R
from strategy_ema_pullback import compute_ema_pullback_signals
from strategy_ema_pullback_bear import compute_ema_pullback_bear_signals
from strategy_gold             import compute_gold_signals, clear_cooldowns as _clear_gold_cooldowns
from strategy_trend_rider      import compute_trend_rider_signals, clear_cooldowns as _clear_tr_cooldowns
from strategy_pump_reversal import compute_pump_reversal_signals
from strategy_bb_range      import compute_bb_range_signals
from strategy_volume_spike  import check_volume_spike, check_volume_dump, clear_cooldowns as _clear_spike_cooldowns
from strategy_mtf_short import compute_mtf_short_signals
from strategy_breakout_long import check_breakout_long, clear_cooldowns as _clear_breakout_cooldowns
from strategy_pdh_pdl import check_pdh_pdl, clear_cooldowns as _clear_pdh_cooldowns
from strategy_peak_reversal import compute_peak_reversal_signals, clear_cooldowns as _clear_peak_cooldowns
from strategy_fvg           import compute_fvg_signals,           clear_cooldowns as _clear_fvg_cooldowns
from strategy_vwap_rejection  import compute_vwap_rejection_signals,  clear_cooldowns as _clear_vwap_cooldowns
from strategy_rsi_divergence  import compute_rsi_divergence_signals,  clear_cooldowns as _clear_div_cooldowns
from strategy_ema_crossover   import compute_ema_crossover_signals,   clear_cooldowns as _clear_xo_cooldowns
from strategy_liquidity_grab  import compute_liquidity_grab_signals,  clear_cooldowns as _clear_liq_cooldowns
# ── DEMO TRADING ──────────────────────────────────────────────────────────────
# ── DEMO TRADING ──────────────────────────────────────────────────────────────
# $200 paper account with real Binance prices, $10 margin × 5x leverage per trade.
from demo_trader import (init_demo, open_position as demo_open,
                         close_manual_async as demo_close,
                         get_account_snapshot as demo_snapshot,
                         reset_account as demo_reset,
                         demo_position_checker)
'''
from trader import (execute_trade, test_connection, get_balance,
                    get_open_positions, cancel_all_orders)
'''
from ml_scorer import is_signal_approved, init_scorer, get_ml_stats, inject_btc_context
from pattern_engine import (detect_patterns, PatternSignal,
                           evaluate_conflict, detect_forming_patterns)
from pydantic import BaseModel

# ── Bot callback — called by engine when a signal fires ───────────────────────
# bot.py registers itself here so it gets notified instantly (no polling delay)
_bot_signal_callbacks: list = []

def register_bot_callback(fn):
    """Called by bot.py to subscribe to signal events."""
    _bot_signal_callbacks.append(fn)


# ── Save ML-blocked signal to raw_signals table ───────────────────────────────
def _btc_crash_active() -> bool:
    """True when BTC 4h candle dropped > 1.5% — blocks all new LONG entries."""
    try:
        b4 = candle_store.get('BTCUSDT_4h', [])
        if len(b4) >= 2:
            chg = (b4[-1]['close'] - b4[-2]['close']) / b4[-2]['close'] * 100
            return chg <= -1.5
    except Exception:
        pass
    return False


def _save_pre_ml(sig: dict, strategy: str = '', ml_score: float = 0.0,
                 ml_threshold: float = 0.44, ml_blocked: int = 0,
                 candles: list = None):
    """
    Save every signal to raw_signals BEFORE ML decision.
    ml_blocked = 0  → passed ML, also saved to signals table
    ml_blocked = 1  → blocked by ML, only here
    ml_blocked = 2  → blocked by non-ML gate (BTC regime, fill depth, etc.)

    This gives us a complete pre-ML dataset for future retraining.
    """
    try:
        import sqlite3 as _sq, json as _json
        from pathlib import Path as _Path

        DB = _Path(__file__).parent / 'signals.db'
        conn = _sq.connect(str(DB))

        conn.execute('''
            CREATE TABLE IF NOT EXISTS raw_signals (
                id TEXT PRIMARY KEY, pair TEXT NOT NULL, timeframe TEXT NOT NULL,
                type TEXT NOT NULL, tier TEXT, confidence INTEGER,
                entry REAL, stop_loss REAL, take_profit REAL, risk_reward REAL,
                strategy TEXT, reasons TEXT, indicators TEXT,
                timestamp INTEGER, candle_time INTEGER,
                ml_score REAL, ml_blocked INTEGER DEFAULT 0, ml_threshold REAL,
                status TEXT DEFAULT 'PENDING',
                close_price REAL, closed_at INTEGER, outcome_note TEXT
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_raw_pair    ON raw_signals(pair)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_raw_ts      ON raw_signals(timestamp)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_raw_blocked ON raw_signals(ml_blocked)')
        # v5 training-grade columns — CREATE TABLE IF NOT EXISTS does not migrate
        # existing installs, so each ALTER runs in its own try/except pass.
        for _col, _typ in (('candle_features', 'TEXT'), ('hour_utc', 'INTEGER'),
                           ('outcome', 'TEXT'), ('rr_achieved', 'REAL'),
                           ('mfe_r', 'REAL'), ('mae_r', 'REAL'),
                           ('resolved_at', 'INTEGER'), ('label_source', 'TEXT')):
            try:
                conn.execute(f'ALTER TABLE raw_signals ADD COLUMN {_col} {_typ}')
            except _sq.OperationalError:
                pass
        ind = sig.get('indicators', {})
        strat = strategy or (ind.get('setup_type') or ind.get('strategy') or '')

        cdls = candles if candles is not None else (sig.get('candles') or [])
        try:
            cdls = cdls[-60:]
        except Exception:
            cdls = []
        candle_feats = None
        try:
            from ml_scorer import _extract_candle_features as _cff
            candle_feats = _json.dumps([round(float(x), 6) for x in _cff(cdls)])
        except Exception:
            candle_feats = None
        hour_utc = None
        try:
            _ct = int(sig.get('candleTime') or sig.get('candle_time') or 0)
            if _ct > 0:
                hour_utc = (_ct // 3600) % 24
        except Exception:
            hour_utc = None
        conn.execute('''
            INSERT OR IGNORE INTO raw_signals
            (id, pair, timeframe, type, tier, confidence,
             entry, stop_loss, take_profit, risk_reward,
             strategy, reasons, indicators, timestamp, candle_time,
             ml_score, ml_blocked, ml_threshold, status,
             candle_features, hour_utc, outcome, rr_achieved,
             mfe_r, mae_r, resolved_at, label_source)
            VALUES (?,?,?,?,?,?, ?,?,?,?, ?,?,?,?,?, ?,?,?,? ,?,?,?,?,?,?,?,?)
        ''', (
            sig.get('id') or f"{sig.get('pair','')}_{sig.get('candleTime',0)}_{strat}",
            sig.get('pair',''), sig.get('timeframe',''), sig.get('type',''),
            sig.get('tier','NORMAL'), int(sig.get('confidence', 0)),
            float(sig.get('entry', 0)), float(sig.get('stop_loss') or sig.get('stopLoss') or 0),
            float(sig.get('take_profit') or sig.get('takeProfit') or 0),
            float(sig.get('risk_reward') or sig.get('riskReward') or 0),
            strat,
            _json.dumps(sig.get('reasons', [])),
            _json.dumps(ind) if isinstance(ind, dict) else str(ind),
            int(sig.get('timestamp', 0)),
            int(sig.get('candleTime') or sig.get('candle_time') or 0),
            round(float(ml_score), 4),
            int(ml_blocked),
            round(float(ml_threshold), 4),
            'PENDING',
            candle_feats, hour_utc,
            None, None, None, None, None, None,
        ))
        conn.commit()
        conn.close()
    except Exception as e:
        log.debug(f'_save_pre_ml failed: {e}')


def _save_blocked(sig: dict, ml_score: float, ml_threshold: float, strategy: str = '',
                   candles: list = None):
    """Backwards-compat wrapper — blocked by ML (ml_blocked=1)."""
    _save_pre_ml(sig, strategy=strategy, ml_score=ml_score,
                 ml_threshold=ml_threshold, ml_blocked=1, candles=candles)


def _in_session() -> bool:
    """
    Session time gate — only fire signals during high-WR UTC hours.
    Live data: 05-14 UTC = 75-100% WR | 16-20 UTC = 0-20% WR.
    Returns True if current UTC hour is within the allowed window.
    """
    if not SESSION_GATE_ENABLED:
        return True
    hour = __import__('datetime').datetime.utcnow().hour
    return SESSION_OPEN_UTC <= hour < SESSION_CLOSE_UTC


def _ml_in_range(ml_score: float, low: float) -> bool:
    """
    ML sweet-spot check — passes only when low <= ml_score <= ML_UPPER_CAP.
    Live data: ML 0.60-0.75 → 79% WR | ML 0.75+ → 26% WR (overfit).
    ml_score=0 means ML exempt strategy → always passes.
    """
    if ml_score == 0:
        return True
    return low <= ml_score <= ML_UPPER_CAP


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CENTRAL SIGNAL GUARD — every signal passes here before save_signal is called
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _signal_guard(sig: dict, pair: str, tf: str, strategy: str,
                  candles: list = None) -> tuple:
    """
    Final verification gate applied to EVERY signal before it fires.
    Returns (passes: bool, reason: str).

    Checks (in order):
    1. Confidence >= MIN_CONFIDENCE
    2. Entry, SL, TP all present and valid
    3. SL distance > 0 (not degenerate)
    4. R:R >= 1.0 (minimum viable trade)
    5. Session time gate (04:00-14:59 UTC)
    6. BTC aligned (strategy's btc_aligned indicator)
    7. First-candle viability — if candles available, the CURRENT price
       must not already be beyond SL (prevents firing into an already-broken move)
    8. Stale candle guard — signal must not be older than 2× its TF
    """
    # 1. Confidence
    conf = float(sig.get('confidence', 0))
    if conf < MIN_CONFIDENCE:
        return False, f'conf={conf:.0f}% < {MIN_CONFIDENCE}'

    # 2. Entry / SL / TP present
    entry = float(sig.get('entry') or sig.get('entry') or 0)
    sl    = float(sig.get('stop_loss') or sig.get('stopLoss') or 0)
    tp    = float(sig.get('take_profit') or sig.get('takeProfit') or 0)
    if not entry or not sl or not tp:
        return False, f'missing entry/sl/tp (entry={entry} sl={sl} tp={tp})'

    # 3. SL distance > 0
    sl_dist = abs(entry - sl)
    if sl_dist <= 0:
        return False, 'sl_dist=0 (degenerate signal)'

    # 4. R:R >= 1.0
    rr = float(sig.get('risk_reward') or sig.get('riskReward') or 0)
    if rr < 1.0:
        rr_calc = abs(tp - entry) / sl_dist
        if rr_calc < 1.0:
            return False, f'rr={rr_calc:.2f} < 1.0'

    # 5. Session time gate
    if not _in_session():
        import datetime as _dt
        h = _dt.datetime.utcnow().hour
        return False, f'session_blocked UTC {h:02d}:xx (window 04-14 UTC)'

    # 6. BTC aligned (advisory — only hard-block when btc_mode is strict)
    ind = sig.get('indicators', {}) or {}
    if isinstance(ind, str):
        try: ind = __import__('json').loads(ind)
        except Exception: ind = {}
    btc_mode    = str(ind.get('btc_mode', 'any')).lower()
    btc_aligned = ind.get('btc_aligned', True)
    if btc_mode in ('long', 'short') and not btc_aligned:
        return False, f'btc_not_aligned (mode={btc_mode})'

    # 7. Current price viability — last candle close must not already be past SL
    # This catches signals fired into broken moves (COWUSDT closed below SL on candle 1,
    # DOLOUSDT was already -3R deep when signal fired at 00:00 UTC)
    # candles = current candle window from candle_store; last candle = latest price action
    if candles and len(candles) >= 1:
        last_close = float(candles[-1].get('close', entry))
        is_long = sig.get('type') == 'LONG'
        already_stopped = (last_close <= sl) if is_long else (last_close >= sl)
        if already_stopped:
            return False, f'price_already_past_sl (close={last_close:.6f} sl={sl:.6f})'
        # Also block if current price is more than 0.5R against us already
        # (signal fired but price already moved significantly against before we saved)
        sl_dist = abs(entry - sl)
        if sl_dist > 0:
            cur_r = ((last_close - entry) / sl_dist) if is_long else ((entry - last_close) / sl_dist)
            if cur_r < -0.5:
                return False, f'price_adverse_before_entry (R={cur_r:.2f} already against, close={last_close:.6f})'

    # 8. Stale candle guard
    ct = int(sig.get('candleTime') or sig.get('candle_time') or 0)
    if ct > 0:
        tf_secs = {'5m':300,'15m':900,'30m':1800,'1h':3600,'4h':14400,'6h':21600}.get(tf, 3600)
        age = time.time() - ct
        if age > 2 * tf_secs:
            return False, f'stale_signal age={age/3600:.1f}h > 2×{tf}'

    return True, 'ok'


def _notify_bot(sig: dict):
    """Fire all registered bot callbacks (non-blocking)."""
    for fn in _bot_signal_callbacks:
        try:
            fn(sig)
        except Exception as e:
            log.warning(f"Bot callback error: {e}")

    # ── Demo auto-trade: ML gate before opening any position ─────────────────
    # Strategies split into two groups:
    #
    #   ML-FILTERED (RSI, EMA PB, Bear PB, Pump Ex, MTF Short):
    #     ml_score is set and was already checked before _notify_bot was called.
    #     Only signals that passed the per-TF threshold reach here — allow demo.
    #
    #   NO-ML strategies (Volume Spike, Breakout LONG):
    #     Proven positive EV in backtest (66.7% WR / 55% WR) so they fire
    #     without an ML score. Allow demo only when confidence >= 75 —
    #     that's their own built-in quality gate.
    #
    #   Pattern engine: confidence gate already applied upstream — allow demo.
    #
    ind      = sig.get('indicators') or {}
    if isinstance(ind, str):
        try:    ind = __import__('json').loads(ind)
        except: ind = {}

    strategy   = ind.get('strategy', sig.get('setup_type', ''))
    ml_score   = ind.get('ml_score') or sig.get('ml_score')
    conf       = sig.get('confidence', 0)

    # Strategies that intentionally skip ML (proven by backtest)
    NO_ML_STRATEGIES = {'VOLUME_SPIKE_PUMP', 'BREAKOUT_LONG', 'VWAP_REJECTION',
                        'RSI_DIVERGENCE', 'EMA_CROSSOVER', 'LIQUIDITY_GRAB'}

    is_no_ml = strategy in NO_ML_STRATEGIES or (not ml_score and not strategy)

    if is_no_ml:
        # For no-ML strategies use confidence as the demo quality gate
        demo_ok = conf >= 75
    else:
        # For ML-filtered strategies: ml_score was already enforced upstream,
        # just verify it's present and positive (sanity check)
        demo_ok = (ml_score is None) or (float(ml_score) > 0)

    if not demo_ok:
        log.debug(
            f"[DEMO SKIP] {sig.get('pair')} {sig.get('timeframe')} "
            f"strategy={strategy} conf={conf}% ml={ml_score} — below demo threshold"
        )
        return

    try:
        result = demo_open(sig)
        if result.get("success"):
            log.info(f"[DEMO AUTO] {sig['type']} {sig['pair']} {sig.get('timeframe','?')} "
                     f"strategy={strategy} conf={conf}% → opened")
        elif result.get("error"):
            log.debug(f"[DEMO AUTO] {sig['pair']} skipped: {result['error']}")
    except Exception as e:
        log.debug(f"[DEMO AUTO] Error: {e}")

class TradeRequest(BaseModel):
    signal: dict
    config: dict

class AutoTradeRequest(BaseModel):
    signal:     dict
    config:     dict
    paper_mode: bool = False   # if True — simulate only, no real orders

class ConnectionTestRequest(BaseModel):
    apiKey:    str
    apiSecret: str
    testnet:   bool = False

# ── Config ────────────────────────────────────────────────────────────────────

DEBUG = '--debug' in sys.argv

logging.basicConfig(
    level=logging.DEBUG if DEBUG else logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger('signal-engine')

# ── 140 backtest-proven profitable pairs (WR≥70%, ≥5 signals in 7-day test) ──
# ── Futures Pair Universe ─────────────────────────────────────────────────────
# Fetched live from Binance Futures at startup and refreshed every 15 min.
# Only USDT-margined perpetual futures with sufficient volume are included.
# This replaces the old hardcoded PROFITABLE_PAIRS list.

FAPI_REST = 'https://fapi.binance.com/fapi/v1'

# Stablecoins / leveraged tokens / non-tradeable to exclude
_FUTURES_EXCL = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT',
    'DAIUSDT','FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT',
    'PAXGUSDT','XAUTUSDT','UUSDT','AUDUSDT','BRLLUSDT',
    'USDCUSDT','PYUSDUSDT','XUSDUSDT','EURIUSDT',
}

# Cached futures universe — updated every 15 min by periodic_pair_screening
_futures_universe: List[str] = []

async def fetch_futures_universe(session: aiohttp.ClientSession) -> List[str]:
    """
    Fetch all active USDT-margined perpetual futures from Binance.
    Returns list of symbols like ['BTCUSDT', 'ETHUSDT', ...].
    Filters out: non-PERPETUAL, non-USDT pairs, stables, and low-volume pairs.
    """
    try:
        # exchangeInfo gives all contracts — no volume filter needed, just status
        async with session.get(
            f'{FAPI_REST}/exchangeInfo',
            timeout=aiohttp.ClientTimeout(total=15)
        ) as r:
            if r.status != 200:
                raise Exception(f'HTTP {r.status}')
            data = await r.json()

        symbols = [
            s['symbol'] for s in data.get('symbols', [])
            if s.get('status') == 'TRADING'
            and s.get('contractType') == 'PERPETUAL'
            and s.get('quoteAsset') == 'USDT'
            and s['symbol'] not in _FUTURES_EXCL
        ]

        # Also filter by 24h volume to avoid micro-cap illiquid pairs
        try:
            async with session.get(
                f'{FAPI_REST}/ticker/24hr',
                timeout=aiohttp.ClientTimeout(total=15)
            ) as r:
                tickers = await r.json() if r.status == 200 else []
            vol_map = {t['symbol']: float(t.get('quoteVolume', 0)) for t in tickers}
            # Require at least $500k 24h volume on futures
            symbols = [s for s in symbols if vol_map.get(s, 0) >= 500_000]
        except Exception:
            pass  # volume filter optional — use all if ticker fails

        symbols.sort()
        log.info(f"[Futures] Fetched {len(symbols)} active USDT perpetual futures")
        return symbols

    except Exception as e:
        log.warning(f"[Futures] Failed to fetch universe: {e} — using fallback")
        return []

# Fallback list used only if Futures API is unreachable at startup
PROFITABLE_PAIRS = [
    'BTCUSDT','ETHUSDT','BNBUSDT','SOLUSDT','XRPUSDT','AVAXUSDT',
    'LINKUSDT','DOTUSDT','UNIUSDT','AAVEUSDT','LTCUSDT','INJUSDT',
    'RUNEUSDT','AXSUSDT','MANAUSDT','GRTUSDT','KAVAUSDT','SNTUSDT',
    'BANDUSDT','HBARUSDT','ENJUSDT','CRVUSDT','STXUSDT','MKRUSDT',
    'XLMUSDT','NEOUSDT','BATUSDT','ANKRUSDT','IOTAUSDT','BCHUSDT',
    'OPUSDT','ARKMUSDT','OMUSDT','SNXUSDT','SUSHIUSDT','GMTUSDT',
    'CHZUSDT','RAYUSDT','FRONTUSDT','ACXUSDT','SENTUSDT','GMEBUSDT',
    'TRXUSDT','TONUSDT','SOLUSDT','PEPEUSDT','FLUXUSDT','KSMUSDT',
    'COMPUSDT','YFIUSDT','SANDUSDT','ONEUSDT','SKLUSDT','RLCUSDT',
]

# Active pairs after EMA200 screening (dynamically updated every 15 min)
PAIRS: List[str] = []

# Best timeframes from 7-day backtest (4h=82% WR, 6h=80.5%, 15m=71%, 30m=66%)
# 1h added back for Pump Reversal strategy only (not for EMA pullback/RSI)
TIMEFRAMES = ['5m', '15m', '1h', '4h', '6h']  # 5m added for faster spike/PDH signals; 30m removed (19% WR)

# Minimum confidence — live data proves two distinct dead zones:
# 65-70%:  0% WR (0W/2L)   — too low confidence
# 80-85%: 26% WR (6W/17L)  — marginally better but still losing
# 85-90%: 13% WR (4W/27L)  — DEAD ZONE — worse than random
# Good zones: 70-80% (63.6% WR) and 90%+ (22% WR — small sample but better)
MIN_CONFIDENCE    = 70   # raised from 65 — sub-70 has 0% WR

# Block two dead zones proven by live signal data:
# Zone 1: 80-90 for RSI on 1h (too noisy on small TF)
# Zone 2: 85-90 across all strategies (12.9% WR — worse than coin flip)
BLOCK_CONF_LO     = 80   # block 80-84% dead zone (live data: 34.6% WR, -3.8R net)
BLOCK_CONF_HI     = 85   # unblocked 85-89% (live data: 55.6% WR, +1.9R net)

# Per-TF ML thresholds — RAISED based on live signal performance:
# Live backtest: ML 0.60-0.75 = 79% WR (sweet spot), ML 0.75+ = 26% WR (overfit)
# ML upper cap 0.75 applied globally — above that model is overconfident
ML_THRESH     = {'15m': 0.40, '30m': 0.56, '1h': 0.55, '4h': 0.55, '6h': 0.55}
ML_UPPER_CAP  = 0.80   # widened from 0.75 — replay-verified: band must pass ~5-10% of candidates
#   DB backtest: ML 0.60-0.75 → 100% WR but ~3% pass-rate (too few signals).
#   0.55-0.80 keeps the sweet spot while restoring workable signal flow.

# Session time gate — UTC hours when signals fire best
# 05:00-14:00 UTC = 75-100% WR | 16:00-20:00 UTC = 0-20% WR
SESSION_OPEN_UTC  = 4    # start allowing signals (04:00 UTC = 09:00 PKT)
SESSION_CLOSE_UTC = 15   # stop allowing signals (15:00 UTC = 20:00 PKT)
SESSION_GATE_ENABLED = True  # flip False to disable

TF_TO_BINANCE = {
    '1m':'1m','5m':'5m','15m':'15m','30m':'30m',
    '1h':'1h','2h':'2h','4h':'4h','6h':'6h','12h':'12h','1d':'1d',
}

BINANCE_REST = 'https://api.binance.com/api/v3'

# ── Pattern-conflict gate (FEAT-004, Task 6 enable-or-hold decision) ────────────
# Backtest over all 1208 resolved signals (backtest_pattern_gates.py, 2026-12-15):
#   ALL-RESOLVED : pass WR 15.3% | blocked 99W/303L | save rate 75.4% | net +77.90R
#                  (inflated by the 7.2%-WR MTF_SHORT backtest population — not usable alone)
#   LIVE-ONLY    : WR before gate 57.3% (43W/32L) → after gate 61.5% (24W/15L),
#                  blocked 19W/17L, live save rate 47.2%, wins lost 19 (=52% of blocked),
#                  blocked-R lost +22.31R vs blocked-R saved +17.00R → net -5.31R.
# Enable thresholds (save rate >= 60% AND wins lost <= 15% of blocked) FAIL on the
# live set: 47.2% < 60% and 52% >> 15%. The gate raises live WR but costs more R
# than it saves because LONG-side blockers are anti-correlated live (Bear Flag
# blocked 10 live LONGs, 0 went on to lose; Double Top 5/11 correct) while
# SHORT-side blockers are historically 73.8-86.4% correct. Held OFF until a
# pattern-scoped variant is backtested. The wiring stays armed: flipping this
# flag to True activates [PATTERN GATE] blocking + raw_signals audit trail.
PATTERN_GATE_ENABLED = False

# Per scan-pass pattern context cache: {'<PAIR>_<tf>': (last_candle_time, ctx)}
# where ctx = {'conflict': {'LONG': name|None, 'SHORT': name|None}, 'forming': [pattern dicts]}
_pattern_ctx_cache: Dict[str, tuple] = {}

# Candle store: {pair_tf: list of OHLCV dicts}
candle_store: Dict[str, List[dict]] = {}
_ip_cache: dict = {"ip": "", "ts": 0}  # cache public IP — refreshed every 5 min
# Signal dedup: {pair_tf_type: last_candle_time}
last_signal: Dict[str, int] = {}

# Pair-removal cooldown: {pair: last_removal_timestamp}
# Prevents flapping when a pair briefly crosses below EMA200 and back
_pair_removal_time: Dict[str, float] = {}

# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="Crypto Signal Pro Engine", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_origin_regex=r"moz-extension://.*",
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    allow_credentials=False,
)

# ── camelCase converter ───────────────────────────────────────────────────────

def _to_camel(row: dict) -> dict:
    """
    Convert DB snake_case row into the camelCase Signal shape the
    TypeScript extension expects.  Extra trailing-stop fields are
    passed through so the popup can display them.
    """
    indicators = row.get('indicators', {})
    if isinstance(indicators, str):
        try:    indicators = json.loads(indicators)
        except: indicators = {}

    reasons = row.get('reasons', [])
    if isinstance(reasons, str):
        try:    reasons = json.loads(reasons)
        except: reasons = []

    return {
        'id':            row['id'],
        'pair':          row['pair'],
        'timeframe':     row['timeframe'],
        'type':          row['type'],
        'tier':          row['tier'],
        'confidence':    row['confidence'],
        'reasons':       reasons,
        'entry':         row['entry'],
        'stopLoss':      row['stop_loss'],
        'takeProfit':    row['take_profit'],
        'riskReward':    row['risk_reward'],
        'trailActivate': row.get('trail_activate') or 0.0,
        'trailDistance': row.get('trail_distance') or 0.0,
        'trailActivateR':TRAIL_ACTIVATE_R,
        'trailDistanceR':TRAIL_DISTANCE_R,
        'timestamp':     row['timestamp'],
        'candleTime':    row['candle_time'],
        'indicators':    indicators,
        'status':        row.get('status', 'PENDING'),
    }

# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page():
    """Serve the RSI heatmap dashboard as a regular webpage."""
    import os as _os
    # Look for dashboard.html next to main.py or in dist/
    search = [
        _os.path.join(_os.path.dirname(__file__), "dashboard.html"),
        _os.path.join(_os.path.dirname(__file__), "..", "dist", "dashboard.html"),
        _os.path.join(_os.path.dirname(__file__), "..", "src", "dashboard.html"),
    ]
    for path in search:
        if _os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return HTMLResponse(content=f.read())
    return HTMLResponse("<h2 style='font-family:sans-serif;color:#f85149'>dashboard.html not found</h2>", status_code=404)

@app.get("/")
def root():
    return {"status": "running", "version": "3.0.0", "engine": "rsi-confluence-fullscan",
            "strategy": "RSI Extreme + Patterns + FVG + EMA200 + Trailing Stop + 15-min Scanner",
            "active_pairs": len(PAIRS),
            "timeframes": TIMEFRAMES,
            "min_confidence": MIN_CONFIDENCE,
            "dashboard": "http://127.0.0.1:8732/dashboard"}

@app.get("/prices")
def get_prices(pairs: str = ""):
    """
    Returns latest price for requested pairs from the in-memory candle store.
    Query: /prices?pairs=BTCUSDT,ETHUSDT,SOLUSDT
    Returns: {"BTCUSDT": 53129.4, "ETHUSDT": 2301.0, ...}
    Uses 15m candles (most frequently updated), fallback to 1h or 4h.
    """
    requested = [p.strip().upper() for p in pairs.split(",") if p.strip()] if pairs else []
    result: dict = {}
    for pair in requested:
        price = None
        for tf in ('15m', '1h', '4h'):
            key = f"{pair}_{tf}"
            if key in candle_store and candle_store[key]:
                price = float(candle_store[key][-1]['close'])
                break
        if price is not None:
            result[pair] = price
    return result

@app.get("/candles")
def get_candles(pair: str, tf: str, limit: int = 150):
    """
    Returns last `limit` candles for a given pair and timeframe.
    Falls back to Binance REST API if candle_store data is stale (> 2 candle periods old).
    """
    import time as _time, requests as _req

    key = f"{pair.upper()}_{tf}"
    store_candles = candle_store.get(key, [])

    # Check freshness — if last candle is older than 2× the timeframe, fetch fresh from Binance
    tf_seconds = {'1m':60,'3m':180,'5m':300,'15m':900,'30m':1800,
                  '1h':3600,'2h':7200,'4h':14400,'6h':21600,'1d':86400}.get(tf, 3600)
    stale = True
    if store_candles:
        last_ts = int(store_candles[-1].get('time', 0))
        if last_ts > 9_999_999_999: last_ts = last_ts // 1000
        stale = (_time.time() - last_ts) > tf_seconds * 2

    if stale:
        # Fetch fresh from Binance Futures REST
        try:
            r = _req.get(
                'https://fapi.binance.com/fapi/v1/klines',
                params={'symbol': pair.upper(), 'interval': tf, 'limit': min(limit, 500)},
                timeout=8
            )
            if r.status_code == 200:
                fresh = []
                for k in r.json():
                    fresh.append({
                        'time':   int(k[0]) // 1000,
                        'open':   float(k[1]), 'high': float(k[2]),
                        'low':    float(k[3]), 'close': float(k[4]),
                        'volume': float(k[5]),
                    })
                return {'pair': pair.upper(), 'tf': tf, 'candles': fresh[-limit:], 'source': 'binance_rest'}
        except Exception as _e:
            pass   # fall through to stale store data

    last_n = store_candles[-limit:] if store_candles else []
    result = []
    for c in last_n:
        result.append({
            "time":   int(c.get("time",   c.get("open_time", 0))) // 1000 if int(c.get("time", c.get("open_time", 0))) > 9_999_999_999 else int(c.get("time", c.get("open_time", 0))),
            "open":   float(c["open"]),
            "high":   float(c["high"]),
            "low":    float(c["low"]),
            "close":  float(c["close"]),
            "volume": float(c.get("volume", 0)),
        })
    return {"pair": pair.upper(), "tf": tf, "candles": result, "source": "candle_store"}

@app.get("/plan")
async def plan_page():
    """Serve the professional trading plan page."""
    from fastapi.responses import FileResponse as _FR
    from pathlib import Path as _P
    plan_path = _P(__file__).parent / 'plan.html'
    return _FR(str(plan_path), media_type='text/html')


@app.get("/chart")
async def chart_page():
    """Serve the standalone candlestick chart page for open signals."""
    from fastapi.responses import FileResponse as _FR
    from pathlib import Path as _P
    chart_path = _P(__file__).parent / 'chart.html'
    return _FR(str(chart_path), media_type='text/html')


@app.get("/health")
def health():
    return {
        "status":           "ok",
        "bootstrapping":    not bootstrap_state["done"],
        "pairs_monitored":  len(PAIRS),
        "pairs_list":       PAIRS,
        "timeframes":       TIMEFRAMES,
        "candle_keys":      len(candle_store),
        "trail_activate_r": TRAIL_ACTIVATE_R,
        "trail_distance_r": TRAIL_DISTANCE_R,
        "market_trend":     "bullish" if _btc_trend_cache.get('bullish', True) else "bearish",
        "active_mode":      "LONG"    if _btc_trend_cache.get('bullish', True) else "SHORT",
        "btc_trend_reason": _btc_trend_cache.get('reason', 'Checking BTC trend…'),
        "rally_override":   _btc_trend_cache.get('rally_override', False),
        "timestamp":        int(time.time() * 1000),
    }

@app.get("/market")
def market_pulse():
    """
    Current market regime — computed by market_classifier.py.
    Returns regime, confidence, signal bias, key indicators, and plain-English meaning.
    Cached for 30 minutes; invalidated automatically when BTC trend updates.
    """
    from market_classifier import classify_market
    return classify_market(_btc_trend_cache, candle_store)


@app.get("/near-signals")
def near_signals(limit: int = 5):
    """
    Returns the top N pairs closest to triggering a signal right now.

    For each pair × timeframe in the candle store, scores how close it is
    to meeting the entry gates:
      • Price distance from EMA21 (the key resistance/support level)
      • RSI proximity to the bounce zone (42-58)
      • EMA slope starting to decline (SHORT) or flatten (early LONG)
      • ADX showing trend strength

    Returns a ranked list — most ready first — so users know which pairs
    to watch even when no signal has officially fired yet.
    """
    import numpy as np

    results = []
    bearish = not _btc_trend_cache.get('bullish', True)
    checked = 0

    # Only scan 4h and 6h — same TFs the strategies fire on
    SCAN_TFS = {'4h', '6h'}

    for key, candles in candle_store.items():
        if len(candles) < 60:
            continue

        try:
            pair, tf = key.rsplit('_', 1)
        except ValueError:
            continue

        if tf not in SCAN_TFS:
            continue

        # Skip stablecoins and low-interest pairs
        if any(s in pair for s in ['BUSD', 'USDC', 'TUSD', 'DAI', 'USD1', 'FDUSD', 'PYUSD']):
            continue

        checked += 1

        try:
            closes = np.array([c['close'] for c in candles], dtype=np.float64)
            highs  = np.array([c['high']  for c in candles], dtype=np.float64)
            lows   = np.array([c['low']   for c in candles], dtype=np.float64)

            e21_arr = talib.EMA(closes, 21)
            e50_arr = talib.EMA(closes, 50)
            e20_arr = talib.EMA(closes, 20)
            rsi_arr = talib.RSI(closes, 14)
            adx_arr = talib.ADX(highs, lows, closes, 14)
            _, _, macd_hist = talib.MACD(closes, 12, 26, 9)

            i = len(candles) - 1
            if any(np.isnan(v) for v in [e21_arr[i], e50_arr[i], rsi_arr[i], adx_arr[i]]):
                continue

            price   = float(closes[i])
            e21     = float(e21_arr[i])
            e50     = float(e50_arr[i])
            cur_rsi = float(rsi_arr[i])
            cur_adx = float(adx_arr[i])
            mh      = float(macd_hist[i]) if not np.isnan(macd_hist[i]) else 0.0

            # EMA20 slope over last 5 candles
            slope = 0.0
            if i >= 5 and not np.isnan(e20_arr[i-5]) and e20_arr[i-5] > 0:
                slope = (float(e20_arr[i]) - float(e20_arr[i-5])) / float(e20_arr[i-5]) * 100

            # ── Proximity scoring (0-100, higher = closer to signal) ──────
            score = 0
            reasons = []

            if bearish:
                # SHORT setup proximity
                # 1. Price near EMA21 from below (ideal: 0-3% above)
                pct_above_e21 = (price - e21) / e21 * 100
                if 0 <= pct_above_e21 <= 1.0:
                    score += 40; reasons.append(f"ON EMA21 (+{pct_above_e21:.1f}%)")
                elif 1.0 < pct_above_e21 <= 3.0:
                    score += 25; reasons.append(f"Near EMA21 (+{pct_above_e21:.1f}%)")
                elif -1.0 <= pct_above_e21 < 0:
                    score += 20; reasons.append(f"Just below EMA21 ({pct_above_e21:.1f}%)")
                elif 3.0 < pct_above_e21 <= 6.0:
                    score += 10; reasons.append(f"Approaching EMA21 (+{pct_above_e21:.1f}%)")
                else:
                    score -= 10

                # 2. RSI proximity to 42-58 zone
                if 48 <= cur_rsi <= 58:
                    score += 35; reasons.append(f"RSI {cur_rsi:.0f} in zone")
                elif 42 <= cur_rsi < 48:
                    score += 20; reasons.append(f"RSI {cur_rsi:.0f} entering zone")
                elif 58 < cur_rsi <= 65:
                    score += 15; reasons.append(f"RSI {cur_rsi:.0f} near zone")
                elif 38 <= cur_rsi < 42:
                    score += 5;  reasons.append(f"RSI {cur_rsi:.0f} below zone")
                else:
                    score -= 10

                # 3. EMA slope starting to decline
                if -2.0 <= slope <= -0.3:
                    score += 20; reasons.append(f"EMA slope {slope:.2f}%")
                elif -0.3 < slope <= 0:
                    score += 8;  reasons.append(f"EMA flattening")

                # 4. Price below EMA50 (trend confirmation)
                if price < e50:
                    score += 10; reasons.append("Below EMA50")

                # 5. ADX showing trend
                if cur_adx >= 25:
                    score += 10; reasons.append(f"ADX {cur_adx:.0f}")
                elif cur_adx >= 20:
                    score += 5

                # 6. MACD starting negative
                if mh < 0:
                    score += 5; reasons.append("MACD neg")

                signal_type = 'SHORT'

            else:
                # LONG setup proximity
                pct_below_e21 = (e21 - price) / e21 * 100
                if 0 <= pct_below_e21 <= 1.0:
                    score += 40; reasons.append(f"ON EMA21 (-{pct_below_e21:.1f}%)")
                elif 1.0 < pct_below_e21 <= 3.0:
                    score += 25; reasons.append(f"Near EMA21 (-{pct_below_e21:.1f}%)")
                elif -1.0 <= pct_below_e21 < 0:
                    score += 20; reasons.append(f"Just above EMA21 (+{abs(pct_below_e21):.1f}%)")
                elif 3.0 < pct_below_e21 <= 6.0:
                    score += 10; reasons.append(f"Approaching EMA21 (-{pct_below_e21:.1f}%)")
                else:
                    score -= 10

                if 42 <= cur_rsi <= 52:
                    score += 35; reasons.append(f"RSI {cur_rsi:.0f} in zone")
                elif 35 <= cur_rsi < 42:
                    score += 20; reasons.append(f"RSI {cur_rsi:.0f} entering zone")
                elif 52 < cur_rsi <= 58:
                    score += 15; reasons.append(f"RSI {cur_rsi:.0f} near zone")
                else:
                    score -= 10

                if 0.3 <= slope <= 2.0:
                    score += 20; reasons.append(f"EMA slope +{slope:.2f}%")
                elif 0 < slope < 0.3:
                    score += 8;  reasons.append("EMA flattening up")

                if price > e50:
                    score += 10; reasons.append("Above EMA50")

                if cur_adx >= 25:
                    score += 10; reasons.append(f"ADX {cur_adx:.0f}")
                elif cur_adx >= 20:
                    score += 5

                if mh > 0:
                    score += 5; reasons.append("MACD pos")

                signal_type = 'LONG'

            if score < 20:
                continue

            # Format price nicely
            if price >= 1000:
                price_str = f"${price:,.0f}"
            elif price >= 1:
                price_str = f"${price:.3f}"
            else:
                price_str = f"${price:.5f}"

            results.append({
                'pair':         pair,
                'timeframe':    tf,
                'type':         signal_type,
                'score':        min(int(score), 100),
                'price':        float(round(price, 8)),
                'price_str':    price_str,
                'rsi':          float(round(cur_rsi, 1)),
                'adx':          float(round(cur_adx, 1)),
                'ema21':        float(round(e21, 6)),
                'slope':        float(round(slope, 3)),
                'pct_to_ema21': float(round(abs((price - e21) / e21 * 100), 2)),
                'reasons':      reasons[:3],
            })

        except Exception:
            continue

    # Sort by score descending, deduplicate by pair (keep best TF per pair)
    results.sort(key=lambda x: x['score'], reverse=True)
    seen_pairs: set = set()
    deduped = []
    for r in results:
        if r['pair'] not in seen_pairs:
            seen_pairs.add(r['pair'])
            deduped.append(r)
        if len(deduped) >= limit:
            break

    return {
        'pairs':     deduped,
        'mode':      'SHORT' if bearish else 'LONG',
        'checked':   checked,
        'timestamp': int(time.time() * 1000),
    }


@app.get("/signals")
def get_signals(limit: int = 50, all: bool = False):
    """Return signals polled by extension every 5s.
    Default: PENDING only (active signals for the signal panel).
    all=true: include resolved (used by performance sync).
    """
    rows = get_recent_signals(limit)
    if not all:
        rows = [r for r in rows if r.get('status') == 'PENDING']
    return {"signals": [_to_camel(r) for r in rows]}

@app.get("/signals/{signal_id}")
def get_signal(signal_id: str):
    for row in get_recent_signals(200):
        if row['id'] == signal_id:
            sig = _to_camel(row)
            candles = candle_store.get(f"{row['pair']}_{row['timeframe']}", [])
            return {"signal": sig, "candles": candles[-100:], "indicators": None}
    return {"error": "not found"}, 404

@app.get("/performance")
def get_performance():
    return get_performance_stats()


@app.get("/square-queue")
def get_square_queue():
    """
    Pending Binance Square Write-to-Earn posts.
    Formatted with cashtags + referral link, ready to copy-paste.
    """
    try:
        from square_poster import get_queue
        return {'posts': get_queue(), 'count': len(get_queue())}
    except Exception as e:
        return {'posts': [], 'count': 0, 'error': str(e)}


@app.post("/square-queue/{post_id}/mark-posted")
def mark_square_posted(post_id: str):
    """Mark a Square post as done so it clears from the queue."""
    try:
        from square_poster import mark_posted
        mark_posted(post_id)
        return {'ok': True}
    except Exception as e:
        return {'ok': False, 'error': str(e)}


@app.get("/ai-status")
def get_ai_status():
    """Latest AI watchdog report — polled by the performance board.
    Written by ai_watchdog.py every 15 min to ai_status.json.
    Returns empty structure when watchdog hasn't run yet.
    """
    import json as _json
    from pathlib import Path as _P
    status_file = _P(__file__).parent / 'ai_status.json'
    empty = {
        'ts': None, 'regime': None, 'summary': None,
        'alerts': [], 'recommendations': [], 'notable': '',
        'hard_alerts': [], 'open_count': 0, 'wr_pct': None,
    }
    if not status_file.exists():
        return empty
    try:
        return _json.loads(status_file.read_text())
    except Exception:
        return empty


@app.get("/config")
def get_config():
    """
    Single source of truth for all extension UI config.
    Extension reads this once on startup — no hardcoding needed.
    Change anything here and the extension picks it up on next reload,
    zero rebuild required.
    """
    from ml_scorer import get_ml_stats
    ml = get_ml_stats()

    return {
        # ── ML thresholds ────────────────────────────────────────────────────
        "ml": {
            "threshold":          0.55,   # blended model threshold
            "threshold_spike":    0.70,   # Vol Spike PUMP — advisory while v5 trains
            "threshold_fvg":      0.55,   # FVG fill — hard band low (band 0.55-0.80)
            "band_fvg_low":       0.55,   # FVG 1h SHORT hard ML band low
            "band_fvg_high":      0.80,   # FVG 1h SHORT hard ML band high (overfit cap)
            "threshold_ema_pb":   0.0,    # EMA pullback — ML advisory while v5 trains
            "threshold_peak":     0.0,    # Peak reversal — ML advisory while v5 trains
            "advisory_strategies": ["PEAK_REVERSAL_SHORT", "EMA_BEAR_PB", "EMA_BULL_PB",
                                    "RSI_CONFLUENCE", "PATTERN", "BB_RANGE",
                                    "VOLUME_SPIKE_PUMP", "BREAKOUT_LONG",
                                    "PDH_PDL_REJECTION"],
            "model_samples":      ml.get("training_samples", 0),
            "model_wr":           ml.get("oob_score", 0),
            "model_status":       ml.get("status", "unknown"),
        },

        # ── Active strategies ────────────────────────────────────────────────
        "strategies": {
            "VOLUME_SPIKE_PUMP":    {"active": True,  "timeframes": ["15m"],       "min_conf": 70,  "wr": 83.3, "note": "15m only — 5m disabled (0% WR)"},
            "FVG_FILL":             {"active": True,  "timeframes": ["1h"],        "min_conf": 70,  "wr": 88.9, "note": "SHORT-only 1h — conf≥70 + fill≥50% + RSI<55 + size≤2.5ATR + hard ML band 0.55-0.80; 4h disabled (raw 41% WR), LONG disabled (24-28% WR)"},
            "GOLD_EMA":             {"active": True,  "timeframes": ["4h"],        "min_conf": 70,  "wr": 100.0,"note": "XAUUSDT only — Gold-specific: 2×ATR SL, no BTC gate, EMA200 confirm, NY open (12-16 UTC). Backtest: 2W/0L"},
            "PEAK_REVERSAL_SHORT":  {"active": True,  "timeframes": ["4h"],        "min_conf": 70,  "wr": 80.0, "note": "ML v5 HARD band 0.65-0.70 (backtest 180 pairs: 80% WR at band, 72% deployed) — replay-verified RSI 40-52 / ADX<30 / EMA-stack gates + 24h loss cooldown"},
            "BREAKOUT_LONG":        {"active": True,  "timeframes": ["15m"],       "min_conf": 70,  "wr": 100.0,"note": ""},
            "EMA_BEAR_PB":          {"active": True,  "timeframes": ["4h","6h"],   "min_conf": 70,  "wr": 72.0, "note": "ML advisory — EMA21/EMA50 touch-reject subtypes on 4h/6h"},
            "RSI_CONFLUENCE":       {"active": True,  "timeframes": ["4h","6h"],   "min_conf": 70,  "wr": 75.0, "note": ""},
            "EMA_BULL_PB":          {"active": True,  "timeframes": ["4h","6h"],   "min_conf": 70,  "wr": 50.0, "note": "monitoring"},
            "BB_RANGE":             {"active": True,  "timeframes": ["4h"],        "min_conf": 70,  "wr": 69.0, "note": "ADX<22 squeeze + band-touch reversion"},
            "VWAP_REJECTION":       {"active": False, "timeframes": ["1h","4h"],   "min_conf": 65,  "wr": 0.0,  "note": "DISABLED — 0W/1L live, needs backtest before re-enable"},
            "RSI_DIVERGENCE":       {"active": False, "timeframes": ["4h"],        "min_conf": 65,  "wr": 0.0,  "note": "DISABLED — untested, no live data yet"},
            "EMA_CROSSOVER":        {"active": False, "timeframes": ["4h"],        "min_conf": 65,  "wr": 0.0,  "note": "DISABLED — 0W/3L live, fires late in trends"},
            "LIQUIDITY_GRAB":       {"active": False, "timeframes": ["4h"],        "min_conf": 65,  "wr": 0.0,  "note": "DISABLED — untested, no live data yet"},
            "MTF_SHORT":            {"active": False, "timeframes": [],            "min_conf": 0,   "wr": 1.3,  "note": "DISABLED — 1.3% WR on 1h, 157 losses"},
            "PUMP_EXHAUSTION_SHORT":{"active": False, "timeframes": [],            "min_conf": 0,   "wr": 52.0, "note": "DISABLED — 27L/29W barely 52%, all recent are losses"},
            "VOLUME_SPIKE_DUMP":    {"active": False, "timeframes": [],            "min_conf": 0,   "wr": 0.0,  "note": "DISABLED — 0% WR, 3 losses"},
            "VOLUME_SPIKE_PUMP_5m": {"active": False, "timeframes": [],            "min_conf": 0,   "wr": 0.0,  "note": "DISABLED — 0% WR on 5m"},
        },

        # ── Signal display rules ─────────────────────────────────────────────
        "signal_display": {
            "ml_color_high":    0.70,   # green above this
            "ml_color_mid":     0.55,   # yellow above this
            "conf_dead_zone_lo": 80,    # dead zone low (orange)
            "conf_dead_zone_hi": 85,    # dead zone high (orange)
            "no_ml_strategies": ["VOLUME_SPIKE_PUMP", "BREAKOUT_LONG"],
        },

        # ── Position sizing ──────────────────────────────────────────────────
        "trading": {
            "capital":        70,
            "leverage":       10,
            "margin_pct":     5,       # 5% of capital per trade
            "max_concurrent": 3,
            "daily_loss_pct": 7.5,
            "daily_tp_pct":   5.0,
            "paper_mode":     True,    # flip to False for live
        },

        # ── UI labels (change without rebuild) ───────────────────────────────
        "ui": {
            "app_name":    "Crypto Signal Pro",
            "version_note":"Dec 2026 — 50 live signals, 84.6% WR",
            "engine_url":  "http://localhost:8732",
        },

        # ── Feature flags (toggle features without rebuild) ──────────────────
        "features": {
            "show_strategy_breakdown": True,
            "show_tf_breakdown":       True,
            "show_disabled_strategies":True,
            "show_ml_score_on_card":   True,
            "sound_alerts":            True,
            "telegram_bot":            True,
            "pre_ml_logging":          True,
        },
    }


# ── Data Collector proxy endpoints ────────────────────────────────────────────
# These forward to the data collector (port 8733) so the extension only needs
# to know about port 8732.  Falls back to local DB query if collector is down.

@app.get("/raw-signals")
async def proxy_raw_signals(limit: int = 50, blocked_only: bool = False, strategy: str = ''):
    """
    Pre-ML signals from the data collector.
    Shows every signal that passed strategy gates regardless of ML score.
    """
    import sqlite3 as _sq
    DB = Path(__file__).parent / 'signals.db'
    try:
        conn = _sq.connect(DB)
        conn.row_factory = _sq.Row
        q = 'SELECT * FROM raw_signals WHERE 1=1'
        params: list = []
        if blocked_only:
            q += ' AND ml_blocked=1'
        if strategy:
            q += ' AND strategy=?'
            params.append(strategy)
        q += ' ORDER BY timestamp DESC LIMIT ?'
        params.append(limit)
        rows = [dict(r) for r in conn.execute(q, params).fetchall()]
        conn.close()
        for r in rows:
            try:   r['reasons']    = json.loads(r['reasons'])
            except: pass
            try:   r['indicators'] = json.loads(r['indicators'])
            except: pass
        return {'signals': rows, 'count': len(rows), 'source': 'raw_signals'}
    except Exception as e:
        return {'signals': [], 'count': 0, 'error': str(e), 'note': 'raw_signals table not yet created — start the data collector first'}

@app.get("/spikes")
def get_spikes(limit: int = 20):
    """
    Recent Volume Spike LONG signals (body ≥ 2.5%, vol ≥ 7×).
    Backtest: 66.7% WR | +0.907% EV per trade (381 signals, 44 days).
    No ML filter — fires directly on candle close.
    Returns the same schema as /signals for extension compatibility.
    """
    import sqlite3 as _sq
    from pathlib import Path as _P
    DB = _P(__file__).parent / 'signals.db'
    try:
        conn = _sq.connect(DB)
        conn.row_factory = _sq.Row
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM signals "
            "WHERE setup_type = 'VOLUME_SPIKE_PUMP' "
            "ORDER BY timestamp DESC LIMIT ?", (limit,)
        ).fetchall()]
        conn.close()
        return {
            'signals': [_to_camel(r) for r in rows],
            'count':   len(rows),
            'strategy': 'VOLUME_SPIKE_PUMP',
            'backtest': {'wr': 66.7, 'ev': '+0.907%', 'signals': 381, 'days': 44},
        }
    except Exception as e:
        return {'signals': [], 'count': 0, 'error': str(e),
                'strategy': 'VOLUME_SPIKE_PUMP',
                'backtest': {'wr': 66.7, 'ev': '+0.907%', 'signals': 381, 'days': 44}}

@app.get("/compare")
async def proxy_compare():
    """
    Side-by-side ML vs no-ML performance.
    Shows how many signals ML is blocking and what their outcomes are.
    """
    import sqlite3 as _sq
    DB = Path(__file__).parent / 'signals.db'

    def stats(rows, label):
        wins    = sum(1 for r in rows if r.get('status') in ('WIN',  'TP_HIT'))
        losses  = sum(1 for r in rows if r.get('status') in ('LOSS', 'SL_HIT'))
        pending = sum(1 for r in rows if r.get('status') == 'PENDING')
        invalid = sum(1 for r in rows if r.get('status') == 'INVALID')
        total   = len(rows)
        wr      = wins / max(wins + losses, 1) * 100
        return {
            'label': label, 'total': total,
            'wins': wins, 'losses': losses, 'pending': pending, 'invalid': invalid,
            'wr_pct': round(wr, 1),
        }

    result = {
        'ml_approved':   {'label': 'ML Approved', 'total': 0},
        'raw_all':       {'label': 'All pre-ML',  'total': 0},
        'raw_blocked':   {'label': 'ML Blocked',  'total': 0},
        'raw_passed':    {'label': 'ML Passed',   'total': 0},
        'by_strategy':   {},
        'ml_block_rate': 0,
        'note':          '',
    }

    try:
        conn = _sq.connect(DB)
        conn.row_factory = _sq.Row

        # Main engine signals (ML approved)
        ml_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM signals WHERE status != 'INVALID' ORDER BY timestamp DESC LIMIT 500"
        ).fetchall()]
        result['ml_approved'] = stats(ml_rows, 'ML Approved (main engine)')

        # Raw signals table
        try:
            raw_rows = [dict(r) for r in conn.execute(
                'SELECT * FROM raw_signals ORDER BY timestamp DESC LIMIT 1000'
            ).fetchall()]
            blocked = [r for r in raw_rows if r.get('ml_blocked')]
            passed  = [r for r in raw_rows if not r.get('ml_blocked')]
            result['raw_all']     = stats(raw_rows, 'All pre-ML signals')
            result['raw_blocked'] = stats(blocked,  'ML Blocked signals')
            result['raw_passed']  = stats(passed,   'ML Passed signals')

            # Block rate
            total_raw = len(raw_rows)
            result['ml_block_rate'] = round(len(blocked) / max(total_raw, 1) * 100, 1)
            result['ml_pass_rate']  = round(len(passed)  / max(total_raw, 1) * 100, 1)

            # By strategy breakdown
            from collections import defaultdict as _dd
            by_strat = _dd(lambda: {'raw': 0, 'blocked': 0, 'passed': 0})
            for r in raw_rows:
                st = r.get('strategy', 'UNKNOWN')
                by_strat[st]['raw'] += 1
                if r.get('ml_blocked'):
                    by_strat[st]['blocked'] += 1
                else:
                    by_strat[st]['passed'] += 1
            result['by_strategy'] = dict(by_strat)

        except _sq.OperationalError:
            result['note'] = 'raw_signals table not yet created — start the data collector first'

        conn.close()

    except Exception as e:
        result['error'] = str(e)

    result['timestamp'] = int(time.time() * 1000)
    return result


@app.post("/cleanup")
def cleanup():
    """Remove duplicate PENDING signals and test signals from the DB."""
    deleted = cleanup_duplicates()
    return {"deleted": deleted, "message": f"Removed {deleted} duplicate/test signals"}


@app.get("/ml-stats")
def ml_stats():
    """Return ML scorer status — training progress, accuracy, feature importance."""
    return get_ml_stats()


# ── ML dashboard cache — computed once in background, served instantly ────────



@app.get("/pattern-signals")
def pattern_signals_endpoint(limit: int = 20):
    """
    Return recent pattern-based signals (triangles, flags, H&S, double top/bottom, wedges).
    These are separate from RSI signals — both appear in the popup.
    """
    try:
        conn = __import__('sqlite3').connect(str(__import__('pathlib').Path(__file__).parent / 'signals.db'))
        rows = conn.execute("""
            SELECT id, pair, timeframe, type, tier, confidence,
                   entry, stop_loss, take_profit, risk_reward,
                   trail_activate, trail_distance,
                   reasons, indicators, timestamp, candle_time, status
            FROM signals
            WHERE source = 'pattern' AND status = 'PENDING'
            ORDER BY timestamp DESC LIMIT ?
        """, (limit,)).fetchall()
        conn.close()

        signals = []
        for r in rows:
            import json as _j
            reasons = _j.loads(r[12]) if r[12] else []
            ind     = _j.loads(r[13]) if r[13] else {}
            signals.append({
                'id': r[0], 'pair': r[1], 'timeframe': r[2],
                'type': r[3], 'tier': r[4], 'confidence': r[5],
                'entry': r[6], 'stopLoss': r[7], 'takeProfit': r[8],
                'riskReward': r[9], 'trailActivate': r[10] or 0,
                'trailDistance': r[11] or 0,
                'reasons': reasons, 'indicators': ind,
                'timestamp': r[14], 'candleTime': r[15],
                'status': r[16], 'source': 'pattern',
                'pattern': ind.get('pattern_name', 'Unknown'),
            })
        return {'signals': signals, 'total': len(signals)}
    except Exception as e:
        return {'signals': [], 'error': str(e)}


@app.get("/pattern-scan")
async def pattern_scan_now():
    """
    Trigger an immediate pattern scan across all monitored pairs.
    Returns results without waiting for the WebSocket candle cycle.
    """
    results = []
    scanned = 0
    for pair in PAIRS[:30]:   # scan top 30 pairs on demand
        for tf in TIMEFRAMES:
            candles = candle_store.get(f'{pair}_{tf}', [])
            if len(candles) < 50:
                continue
            scanned += 1
            try:
                sigs = detect_patterns(candles, pair, tf, btc_mode=mode if (mode:=('long' if _btc_trend_cache.get('bullish',True) else 'short')) else 'both')
                results.extend([s.to_dict() for s in sigs])
            except:
                pass
    results.sort(key=lambda x: -x['confidence'])
    return {
        'signals':  results,
        'total':    len(results),
        'scanned':  scanned,
        'pairs':    len(PAIRS[:30]),
    }

@app.get("/rsi-heatmap")
async def rsi_heatmap():
    """Return RSI values for all monitored pairs across timeframes for the dashboard."""
    import talib as _ta
    import numpy as _np
    result = []
    tf_priority = ['4h', '6h', '1h', '15m', '30m']

    # Use ALL pairs in candle_store, not just PAIRS (which may be filtered down)
    # This gives heatmap coverage even when active pairs are few due to EMA200 screening
    all_store_pairs = set()
    for key in candle_store.keys():
        parts = key.rsplit('_', 1)
        if len(parts) == 2:
            all_store_pairs.add(parts[0])

    scan_pairs = sorted(all_store_pairs) if all_store_pairs else PAIRS

    for pair in scan_pairs:
        entry = {"pair": pair, "rsi": {}}
        for tf in tf_priority:
            key = f"{pair}_{tf}"
            candles = candle_store.get(key, [])
            if len(candles) < 15:
                continue
            try:
                closes = [c['close'] for c in candles[-200:]]
                arr = _np.array(closes, dtype=_np.float64)
                rsi_arr = _ta.RSI(arr, timeperiod=14)
                rsi_val = float(rsi_arr[-1]) if not _np.isnan(rsi_arr[-1]) else None
                if rsi_val is not None:
                    entry["rsi"][tf] = round(rsi_val, 1)
            except Exception:
                pass

        # Primary RSI = 4h preferred (highest quality TF), fallback to first available
        primary = None
        for tf in tf_priority:
            if tf in entry["rsi"]:
                primary = entry["rsi"][tf]
                break
        if primary is None:
            continue

        entry["rsi_primary"] = primary
        entry["primary_tf"]  = next((tf for tf in tf_priority if tf in entry["rsi"]), "4h")

        # Zone classification
        if primary >= 75:   entry["zone"] = "OVERBOUGHT"
        elif primary >= 62: entry["zone"] = "STRONG"
        elif primary >= 45: entry["zone"] = "NEUTRAL"
        elif primary >= 33: entry["zone"] = "WEAK"
        else:               entry["zone"] = "OVERSOLD"

        entry["dist_os"] = round(primary - 33, 1)
        entry["dist_ob"] = round(75 - primary, 1)

        if primary > 33:
            candles_needed = max(1, int((primary - 33) / 2))
            entry["eta_candles"] = candles_needed
            entry["eta_minutes"] = candles_needed * 15
        else:
            entry["eta_candles"] = 0
            entry["eta_minutes"] = 0

        result.append(entry)

    # Sort: oversold first (LONG candidates), then overbought (SHORT candidates)
    result.sort(key=lambda x: x["rsi_primary"])

    # Also return nearest signal candidates
    near_long  = [r for r in result if r["rsi_primary"] <= 40][:10]
    near_short = [r for r in result if r["rsi_primary"] >= 68][:10]

    # Next signal ETA
    closest = min((r["eta_minutes"] for r in result if r["eta_minutes"] > 0), default=None)

    return {
        "pairs":       result,
        "near_long":   near_long,
        "near_short":  near_short,
        "total_pairs": len(result),
        "avg_rsi":     round(sum(r["rsi_primary"] for r in result) / max(len(result),1), 1),
        "next_signal_eta_minutes": closest,
        "market_trend":  "bullish" if _btc_trend_cache.get('bullish', True) else "bearish",
        "active_mode":   "LONG"    if _btc_trend_cache.get('bullish', True) else "SHORT",
        "btc_trend_reason": _btc_trend_cache.get('reason', 'Checking BTC trend…'),
        "timestamp":   int(__import__('time').time() * 1000),
    }

# ── Trading endpoints (DEMO MODE) ──────────────────────────────────────────────
# Binance trading is disabled. trader.py / guard.py preserved for future use.
# All trades go through demo_trader.py — $200 paper account, $10×5x per position.

@app.post("/trade")
def trade(req: AutoTradeRequest):
    """Open a demo trade from a signal."""
    return demo_open(req.signal)


@app.post("/auto-trade")
async def auto_trade(req: AutoTradeRequest):
    """
    Auto-trade endpoint — opens a DEMO position.
    $10 margin × 5x leverage = $50 notional per trade.
    No Binance API keys needed — uses public prices for P&L tracking.
    """
    return demo_open(req.signal)


@app.get("/guard-status")
async def guard_status():
    """Return demo positions status (alias for live-account positions)."""
    snap = await demo_snapshot()
    guards = []
    for p in snap["open_positions"]:
        guards.append({
            "symbol":        p["symbol"],
            "side":          p["side"],
            "qty":           p["qty"],
            "entry":         p["entry"],
            "mark":          p["mark"],
            "pnl":           p["pnl"],
            "sl":            p["sl"],
            "tp":            p["tp"],
            "trail_act":     p["trailAct"],
            "trail_active":  p["trail_active"],
            "trail_sl":      p["sl"],
            "peak":          p["mark"],
        })
    return {"running": len(guards) > 0, "guards": guards, "count": len(guards)}


@app.post("/close-position")
async def close_pos(body: dict):
    """Close a demo position manually at current market price."""
    symbol = body.get("symbol", "")
    if not symbol:
        return {"success": False, "error": "symbol required"}
    return await demo_close(symbol)

# ── Binance endpoints (commented out — preserved for future re-enablement) ────
'''
@app.post("/test-connection")
def test_conn(req: ConnectionTestRequest):
    return test_connection(req.apiKey, req.apiSecret, req.testnet)

@app.get("/balance")
def account_balance(apiKey: str, apiSecret: str, testnet: bool = False):
    return get_balance(apiKey, apiSecret, testnet)

@app.get("/positions")
def open_positions(apiKey: str, apiSecret: str, testnet: bool = False):
    return get_open_positions(apiKey, apiSecret, testnet)

@app.delete("/orders/{symbol}")
def cancel_orders(symbol: str, apiKey: str, apiSecret: str, testnet: bool = False):
    return cancel_all_orders(apiKey, apiSecret, symbol, testnet)
'''

@app.post("/reset-demo")
def reset_demo():
    """Reset demo account to $200 starting balance."""
    return demo_reset()

@app.get("/live-account")
async def live_account():
    """Demo account status — $200 paper trading with real prices."""
    try:
        import asyncio as _asyncio
        # Timeout the snapshot — Binance price fetch can hang on DNS failures
        snap = await _asyncio.wait_for(demo_snapshot(), timeout=6.0)
        # Add engine state for the frontend
        snap["guard_running"]   = True
        snap["engine_status"]   = "ok"
        snap["pairs_monitored"] = len(PAIRS)
        snap["bootstrapping"]   = not bootstrap_state["done"]
        snap["market_trend"]    = "bearish" if not _btc_trend_cache.get('bullish', True) else "bullish"
        snap["active_mode"]     = "SHORT"   if not _btc_trend_cache.get('bullish', True) else "LONG"
        snap["btc_trend_reason"]= _btc_trend_cache.get('reason', '')
        return snap
    except Exception as e:
        # Return what we can even if price fetch failed
        from demo_trader import _account
        acct = dict(_account)
        return {
            "balance":        acct.get("balance", 200.0),
            "total_pnl":      sum(t.get("pnl",0) for t in acct.get("trade_history",[])),
            "open_positions": acct.get("open_positions", []),
            "trade_history":  acct.get("trade_history", [])[:20],
            "stats":          {"wins": sum(1 for t in acct.get("trade_history",[]) if t.get("result")=="WIN"),
                               "losses": sum(1 for t in acct.get("trade_history",[]) if t.get("result")=="LOSS"),
                               "win_rate": 0, "total_trades": len(acct.get("trade_history",[]))},
            "guard_running":   True,
            "engine_status":   "ok",
            "pairs_monitored": len(PAIRS),
            "error":           str(e),
            "demo_mode":       True,
        }

@app.get("/status")
def get_status():
    return {
        "candidate_pairs": PROFITABLE_PAIRS,
        "active_pairs":    PAIRS,
        "timeframes":      TIMEFRAMES,
        "candle_keys":     list(candle_store.keys()),
        "candle_counts":   {k: len(v) for k, v in candle_store.items()},
        "last_signals":    last_signal,
        "trail_activate_r":TRAIL_ACTIVATE_R,
        "trail_distance_r":TRAIL_DISTANCE_R,
    }

# ── EMA200 Screening ──────────────────────────────────────────────────────────

async def screen_pairs_by_ema200(session: aiohttp.ClientSession) -> List[str]:
    """
    1. Fetch live Binance Futures universe (all active USDT perps).
    2. Screen for liquid, actively traded pairs with enough volatility.
       - In BULL market: keep pairs above EMA200 (long bias)
       - In BEAR market: keep pairs below EMA200 with declining slope (short bias)
       - Always: remove dead/stable coins (ATR too low) and stablecoin pairs
    """
    global _futures_universe

    # Step 1 — get live futures universe
    _futures_universe = await fetch_futures_universe(session)
    if not _futures_universe:
        # DNS failed — use pairs from the candle cache as the universe
        db_pairs = []
        try:
            import sqlite3 as _sq
            _conn = _sq.connect(str(Path(__file__).parent / 'signals.db'))
            _rows = _conn.execute("SELECT DISTINCT SUBSTR(key, 1, LENGTH(key)-4) FROM candle_cache WHERE key LIKE '%_4h'").fetchall()
            _conn.close()
            db_pairs = [r[0] for r in _rows if r[0] and 'USDC' not in r[0] and 'BUSD' not in r[0] and 'USD1' not in r[0]]
        except Exception:
            pass
        if db_pairs:
            log.warning(f"Futures universe empty — falling back to {len(db_pairs)} cached DB pairs")
            _futures_universe = db_pairs
        else:
            log.warning("Futures universe empty — falling back to PROFITABLE_PAIRS")
            _futures_universe = PROFITABLE_PAIRS[:]

    # Get current market regime to decide which direction to screen
    is_bear = not _btc_trend_cache.get('bullish', True)
    regime  = _btc_trend_cache.get('regime', 'UNKNOWN')

    log.info(f"Pair screening {len(_futures_universe)} futures pairs… (regime={regime}, bear={is_bear})")
    qualified: List[str] = []

    for i in range(0, len(_futures_universe), 5):
        batch = _futures_universe[i:i+5]
        coros = [_fetch_raw(session, p, '1h', 250) for p in batch]
        results = await asyncio.gather(*coros, return_exceptions=True)

        for pair, candles in zip(batch, results):
            if isinstance(candles, Exception) or not candles or len(candles) < 205:
                log.debug(f"  ✗ {pair} — insufficient data")
                continue

            closes  = np.array([c['close'] for c in candles], dtype=np.float64)
            highs   = np.array([c['high']  for c in candles], dtype=np.float64)
            lows    = np.array([c['low']   for c in candles], dtype=np.float64)
            ema200  = talib.EMA(closes, timeperiod=200)
            atr_arr = talib.ATR(highs, lows, closes, timeperiod=14)

            last_close = closes[-1]
            last_e200  = ema200[-1]
            last_atr   = atr_arr[-1]

            if np.isnan(last_e200) or last_e200 <= 0:
                log.debug(f"  ✗ {pair} — EMA200 NaN")
                continue

            # Dead/stable coin guard — ATR < 0.1% of price = no volatility
            if not np.isnan(last_atr) and last_atr / last_close < 0.001:
                log.debug(f"  ✗ {pair} — dead market (ATR={last_atr/last_close*100:.3f}%)")
                continue

            # EMA200 slope
            e200_20ago = ema200[-21] if len(ema200) > 21 and not np.isnan(ema200[-21]) else last_e200
            slope = (last_e200 - e200_20ago) / e200_20ago * 100 if e200_20ago > 0 else 0.0

            pct_vs_e200 = (last_close - last_e200) / last_e200 * 100

            if is_bear:
                # BEAR market: want pairs that are BELOW EMA200 (bear candidates)
                # Only exclude pairs still far above EMA200 (not yet in downtrend)
                if last_close > last_e200 * 1.10:   # more than 10% above = not bear yet
                    log.debug(f"  ✗ {pair:<14} too far above EMA200 ({pct_vs_e200:+.1f}%) in bear mode")
                    continue
                log.info(f"  ✓ {pair:<14} {pct_vs_e200:+.1f}% vs EMA200, slope={slope:+.2f}% [BEAR]")
            else:
                # BULL market: want pairs above EMA200 (long candidates)
                # Hard reject: more than 3% below EMA200
                if last_close < last_e200 * 0.97:
                    log.info(f"  ✗ {pair:<14} below EMA200 ({pct_vs_e200:+.1f}%)")
                    continue
                # Slope check: EMA200 must not be collapsing (> -1% over 20 bars)
                if slope < -1.0:
                    log.info(f"  ✗ {pair:<14} EMA200 collapsing ({slope:.2f}%)")
                    continue
                log.info(f"  ✓ {pair:<14} {pct_vs_e200:+.1f}% vs EMA200, slope={slope:+.2f}% [BULL]")

            qualified.append(pair)

        await asyncio.sleep(0.2)

    log.info(f"Pair screen: {len(qualified)}/{len(_futures_universe)} pairs qualified (regime={regime})")

    # ── Crash guard: if everything got wiped, use the cached candle pairs ─────
    # This happens when BTC dumps hard and all coins cross below EMA200.
    # Without this guard, engine ends up with 0 pairs and goes silent.
    if len(qualified) == 0:
        # Try in-memory store first, then DB cache
        cached_pairs = list({k.rsplit('_',1)[0] for k in candle_store if '_' in k})
        if not cached_pairs:
            try:
                import sqlite3 as _sq2
                _conn2 = _sq2.connect(str(Path(__file__).parent / 'signals.db'))
                _rows2 = _conn2.execute("SELECT DISTINCT SUBSTR(key,1,LENGTH(key)-4) FROM candle_cache WHERE key LIKE '%_4h'").fetchall()
                _conn2.close()
                cached_pairs = [r[0] for r in _rows2 if r[0]]
            except Exception:
                pass
        cached_pairs = [p for p in cached_pairs
                        if not any(s in p for s in ['USDC','TUSD','BUSD','USD1','FDUSD','DAI'])]
        if cached_pairs:
            log.warning(f"[PAIR SCREEN] 0 pairs qualified — using {len(cached_pairs)} cached pairs as fallback (crash/DNS mode)")
            return cached_pairs[:350]
        else:
            log.warning("[PAIR SCREEN] 0 pairs qualified AND no cache — using PROFITABLE_PAIRS")
            return PROFITABLE_PAIRS[:]

    return qualified

# ── Data Fetching ─────────────────────────────────────────────────────────────

async def _fetch_raw(session: aiohttp.ClientSession,
                     pair: str, tf: str, limit: int) -> List[dict]:
    url = f"{BINANCE_REST}/klines?symbol={pair}&interval={TF_TO_BINANCE[tf]}&limit={limit}"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as r:
            if r.status != 200:
                return []
            data = await r.json()
        return [{
            'time':   int(c[0]) // 1000,
            'open':   float(c[1]),
            'high':   float(c[2]),
            'low':    float(c[3]),
            'close':  float(c[4]),
            'volume': float(c[5]),
        } for c in data]
    except Exception as e:
        log.debug(f"fetch error {pair} {tf}: {e}")
        return []

async def bootstrap_data():
    """Load historical candles for all PAIRS × TIMEFRAMES with correct per-TF limits."""
    TF_LIMITS = {'5m': 576, '15m': 900, '1h': 500, '30m': 560, '4h': 262, '6h': 248, '2h': 304, '12h': 234}
    log.info(f"Bootstrapping {len(PAIRS)} pairs × {len(TIMEFRAMES)} TFs…")
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=30, ttl_dns_cache=300)
    ) as session:
        tasks = [(p, tf) for p in PAIRS for tf in TIMEFRAMES]
        # Batch of 20 (was 5) with 0.1s sleep (was 0.4s) = 8× faster bootstrap
        for i in range(0, len(tasks), 20):
            batch = tasks[i:i+20]
            coros = [_fetch_raw(session, p, tf, TF_LIMITS.get(tf, 400)) for p, tf in batch]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for (pair, tf), candles in zip(batch, results):
                if isinstance(candles, list) and candles:
                    candle_store[f"{pair}_{tf}"] = candles
            await asyncio.sleep(0.1)
    log.info(f"Bootstrap complete — {len(candle_store)} streams loaded")


async def smart_bootstrap():
    """
    Smart startup — loads cached candles from DB instantly, then fills only
    the GAP since the last cached candle via REST.  Handles three cases:

    Case 1 — Normal restart (seconds/minutes offline):
        Cache is fresh → gap = 0-2 candles → REST fetch is tiny → done in <5s

    Case 2 — Medium offline (hours offline):
        Cache is stale by N hours → gap = N*candles → REST fetch of gap only
        e.g. 8h offline on 4h TF = 2 missing candles → trivial fetch

    Case 3 — Long offline (7-10+ days):
        gap > stored_limit (e.g. >262 candles on 4h) → full re-fetch
        Same as old bootstrap_data() but only for the stale pairs
        e.g. 10 days on 4h = 60 candles needed — still much less than 262

    Case 4 — First ever run (empty cache):
        Falls through to full bootstrap_data() — same as before

    After this returns, candle_store has ≥220 candles for all pairs → signals
    fire on the VERY FIRST WebSocket candle close, not hours later.
    """
    from db import (load_candle_cache, save_candle_cache,
                    get_cache_staleness, _TF_MAX_CANDLES)

    TF_LIMITS = {'5m': 576, '15m': 900, '1h': 500, '30m': 560,
                 '4h': 262, '6h': 248, '2h': 304, '12h': 234}

    # ── Step 1: Load cache from DB into candle_store (instant — no network) ──
    log.info("smart_bootstrap: loading candle cache from DB…")
    cached = load_candle_cache()

    if not cached:
        # First ever run — no cache yet, fall back to full bootstrap
        log.info("smart_bootstrap: cache empty — running full bootstrap_data()")
        await bootstrap_data()
        # Save result to cache for next restart
        saved = save_candle_cache(candle_store)
        log.info(f"smart_bootstrap: saved {saved} keys to candle_cache for next restart")
        return

    # Populate candle_store from cache
    candle_store.update(cached)
    log.info(f"smart_bootstrap: loaded {len(cached)} cached streams instantly ✓")

    # ── Step 2: Calculate gaps — how stale is each cached stream? ─────────────
    staleness = get_cache_staleness()

    # Group tasks: full re-fetch vs gap-fill
    full_fetch_tasks  = []   # (pair, tf, limit) — cache too stale, re-fetch all
    gap_fill_tasks    = []   # (pair, tf, limit) — fetch only missing candles

    for pair in PAIRS:
        for tf in TIMEFRAMES:
            key      = f"{pair}_{tf}"
            limit    = TF_LIMITS.get(tf, 300)
            info     = staleness.get(key)

            if info is None:
                # This pair/TF not in cache (new pair added since last run)
                full_fetch_tasks.append((pair, tf, limit))
            elif info['needs_full']:
                # Gap is larger than what we store → just re-fetch full limit
                full_fetch_tasks.append((pair, tf, limit))
                log.debug(f"smart_bootstrap: {key} stale {info['age_secs']//3600}h → full re-fetch")
            elif info['gap_candles'] > 2:
                # Need a few candles to fill the gap
                gap_fill_tasks.append((pair, tf, info['gap_candles']))
            # else: gap ≤ 2 candles — WebSocket will fill it naturally, skip

    total = len(full_fetch_tasks) + len(gap_fill_tasks)
    log.info(
        f"smart_bootstrap: {len(cached)} from cache | "
        f"{len(full_fetch_tasks)} full re-fetch | "
        f"{len(gap_fill_tasks)} gap-fill | "
        f"{len(PAIRS)*len(TIMEFRAMES) - total} already fresh"
    )

    # ── Step 3: Fetch in parallel batches (same pattern as bootstrap_data) ────
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=30, ttl_dns_cache=300)
    ) as session:

        all_tasks = full_fetch_tasks + gap_fill_tasks

        for i in range(0, len(all_tasks), 20):
            batch  = all_tasks[i:i + 20]
            coros  = [_fetch_raw(session, p, tf, lim) for p, tf, lim in batch]
            results = await asyncio.gather(*coros, return_exceptions=True)

            for (pair, tf, lim), new_candles in zip(batch, results):
                if not isinstance(new_candles, list) or not new_candles:
                    continue

                key = f"{pair}_{tf}"

                if (pair, tf, lim) in full_fetch_tasks:
                    # Full re-fetch — replace entirely
                    candle_store[key] = new_candles
                else:
                    # Gap-fill — merge new candles into existing cache
                    existing = candle_store.get(key, [])
                    existing_times = {c['time'] for c in existing}

                    for c in new_candles:
                        if c['time'] not in existing_times:
                            existing.append(c)

                    # Sort by time, keep last MAX candles
                    existing.sort(key=lambda x: x['time'])
                    max_keep = TF_LIMITS.get(tf, 300)
                    candle_store[key] = existing[-max_keep:]

            await asyncio.sleep(0.1)

    # ── Step 4: Save updated candle_store back to cache ───────────────────────
    saved = save_candle_cache(candle_store)
    log.info(
        f"smart_bootstrap: done ✓ | "
        f"{len(candle_store)} streams ready | "
        f"{saved} keys saved to cache"
    )


# ── Candle Updates ────────────────────────────────────────────────────────────

def update_candle(pair: str, tf: str, candle: dict) -> bool:
    """Returns True when a new (closed) candle is added."""
    key   = f"{pair}_{tf}"
    store = candle_store.get(key, [])
    if store and store[-1]['time'] == candle['time']:
        store[-1] = candle
        return False
    store.append(candle)
    if len(store) > 1000:
        store.pop(0)
    candle_store[key] = store
    return True

# ── Signal Analysis ───────────────────────────────────────────────────────────

# ── BTC Market Trend Filter ───────────────────────────────────────────────────
# Check BTC daily trend every 4 hours.
# If BTC is below daily EMA20 → market is in downtrend → block ALL signals.
_btc_trend_cache   = {'bullish': True, 'checked_at': 0, 'btc_price': 0,
                       'ema20': 0, 'ema50': 0, 'reason': 'Not checked yet',
                       'ema200_slope': 0.0, 'adx': 0.0, 'regime': 'UNKNOWN'}
_BTC_TREND_TTL     = 30 * 60   # re-check every 30 min (was 2h — too stale for regime detection)
_BTC_MARGIN        = 0.015       # price must be 1.5% above EMA20 (raised from 1% — tighter gate)

async def update_btc_trend():
    """
    Fetch BTC 4h + daily candles and determine market regime.

    Bullish criteria (ALL must pass — tightened from 3 → 5 checks):
      1. Price > Daily EMA20 × 1.015   (1.5% margin — not just barely above)
      2. Price > Daily EMA50           (macro uptrend)
      3. Price > 4H EMA20 × 1.015     (medium-term structure)
      4. Price > 4H EMA50             (4h trend — was missing, caused Oct-5 disaster)
      5. Daily EMA200 slope ≥ -0.3%   (not in macro collapse)

    Additional regime score stored in cache for EMA PB gate:
      - adx_4h: ADX on 4h — if < 20, market is ranging (no trend, no pullbacks)
      - ema200_slope: rate of change of daily EMA200 over 10 bars
    """
    global _btc_trend_cache
    now = time.time()
    if now - _btc_trend_cache['checked_at'] < _BTC_TREND_TTL:
        return  # still cached

    try:
        async with aiohttp.ClientSession() as session:
            url_d  = 'https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=60'
            url_4h = 'https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=4h&limit=100'
            async with session.get(url_d,  timeout=aiohttp.ClientTimeout(total=8)) as r1:
                d_data  = await r1.json() if r1.status == 200 else []
            async with session.get(url_4h, timeout=aiohttp.ClientTimeout(total=8)) as r2:
                h4_data = await r2.json() if r2.status == 200 else []

        if not d_data or not h4_data:
            return

        closes_d   = np.array([float(c[4]) for c in d_data],  dtype=np.float64)
        highs_4h   = np.array([float(c[2]) for c in h4_data], dtype=np.float64)
        lows_4h    = np.array([float(c[3]) for c in h4_data], dtype=np.float64)
        closes_4h  = np.array([float(c[4]) for c in h4_data], dtype=np.float64)

        ema20_d    = talib.EMA(closes_d,  20)[-1]
        ema50_d    = talib.EMA(closes_d,  50)[-1]
        ema200_d_arr = talib.EMA(closes_d, 200)
        ema200_d   = ema200_d_arr[-1]
        ema20_4h   = talib.EMA(closes_4h, 20)[-1]
        ema50_4h   = talib.EMA(closes_4h, 50)[-1]
        btc_price  = float(closes_4h[-1])   # use latest 4h close (more current than daily)

        # ADX on 4h — measures trend strength (>25 = trending, <20 = ranging)
        adx_4h_arr = talib.ADX(highs_4h, lows_4h, closes_4h, timeperiod=14)
        adx_4h     = float(adx_4h_arr[-1]) if not np.isnan(adx_4h_arr[-1]) else 20.0

        # EMA200 slope on daily (10-bar rate of change)
        ema200_slope = 0.0
        if len(ema200_d_arr) >= 12 and not np.isnan(ema200_d_arr[-11]):
            ema200_slope = (ema200_d - ema200_d_arr[-11]) / ema200_d_arr[-11]  # % change

        # ── Gate checks ──────────────────────────────────────────────────────
        above_daily_ema20  = btc_price > ema20_d  * (1 + _BTC_MARGIN)  # check 1
        above_daily_ema50  = btc_price > ema50_d                         # check 2
        above_4h_ema20     = btc_price > ema20_4h * (1 + _BTC_MARGIN)  # check 3
        above_4h_ema50     = btc_price > ema50_4h                        # check 4 (NEW)
        ema200_not_crashing= ema200_slope >= -0.003                       # check 5 (NEW)

        # Bullish = ALL 5 checks pass
        bullish = (above_daily_ema20 and above_daily_ema50 and
                   above_4h_ema20    and above_4h_ema50    and
                   ema200_not_crashing)

        # ── BROAD RALLY OVERRIDE ──────────────────────────────────────────────
        # When 60+ pairs are up 5%+ in one day, the market clearly flipped
        # bullish regardless of what BTC daily EMA says.
        # In this case we temporarily enable LONG strategies even if macro is BEAR.
        # This catches broad recovery rallies like today (99 coins up 5%+).
        rally_override = False
        try:
            async with aiohttp.ClientSession() as _sess:
                async with _sess.get(
                    'https://api.binance.com/api/v3/ticker/24hr',
                    timeout=aiohttp.ClientTimeout(total=8)
                ) as _r:
                    if _r.status == 200:
                        _all = await _r.json()
                        _EXCL = {'USDCUSDT','BUSDUSDT','TUSDUSDT','USDPUSDT',
                                 'FDUSDUSDT','DAIUSDT','EURUSDT','UUSDT'}
                        _up5  = sum(1 for t in _all
                                   if t['symbol'].endswith('USDT')
                                   and t['symbol'] not in _EXCL
                                   and float(t.get('priceChangePercent', 0)) >= 5)
                        _up10 = sum(1 for t in _all
                                   if t['symbol'].endswith('USDT')
                                   and t['symbol'] not in _EXCL
                                   and float(t.get('priceChangePercent', 0)) >= 10)
                        # Trigger: >60 coins up 5%+ OR >20 coins up 10%+ in 24h
                        rally_override = _up5 >= 60 or _up10 >= 20
                        if rally_override:
                            log.info(f"[RALLY OVERRIDE] 🚀 {_up5} pairs up 5%+, {_up10} up 10%+ — enabling LONG mode")
                            bullish = True
                            regime  = 'TRENDING_BULL'
        except Exception as _e:
            log.debug(f"Rally check failed: {_e}")

        # Regime label (used in EMA PB gate)
        if bullish and adx_4h >= 22:
            regime = 'TRENDING_BULL'
        elif bullish:
            regime = 'RANGING_BULL'   # bull but no strong trend = risky for PB longs
        elif above_daily_ema20 or above_daily_ema50:
            regime = 'WEAK_BULL'      # borderline — don't fire PB longs
        else:
            regime = 'BEAR'

        reason = (
            f"BTC ${btc_price:,.0f} | "
            f"D/EMA20=${ema20_d:,.0f}{'✅' if above_daily_ema20 else '❌'} | "
            f"D/EMA50=${ema50_d:,.0f}{'✅' if above_daily_ema50 else '❌'} | "
            f"4H/EMA20=${ema20_4h:,.0f}{'✅' if above_4h_ema20 else '❌'} | "
            f"4H/EMA50=${ema50_4h:,.0f}{'✅' if above_4h_ema50 else '❌'} | "
            f"EMA200slope={ema200_slope*100:.2f}%{'✅' if ema200_not_crashing else '❌'} | "
            f"ADX={adx_4h:.1f} | Regime={regime}"
            + (" | 🚀 RALLY_OVERRIDE" if rally_override else "")
        )

        prev = _btc_trend_cache['bullish']
        _btc_trend_cache = {
            'bullish':        bullish,
            'checked_at':     now,
            'btc_price':      btc_price,
            'ema20':          ema20_d,
            'ema50':          ema50_d,
            'ema200_slope':   ema200_slope,
            'adx':            adx_4h,
            'regime':         regime,
            'reason':         reason,
            'rally_override': rally_override,
        }

        if bullish != prev:
            status = '🟢 BULLISH — LONG signals ENABLED' if bullish else '🔴 BEARISH — LONG signals PAUSED'
            log.info(f"[BTC TREND] Changed: {status}")
            log.info(f"[BTC TREND] {reason}")
            # Invalidate market classifier cache
            try:
                from market_classifier import invalidate_cache as _mc_invalidate
                _mc_invalidate()
            except Exception:
                pass
            # Send Telegram alert on regime flip
            try:
                from tg_sender import send_telegram as _tg
                if bullish:
                    _tg(
                        f"🟢 <b>BTC TREND FLIP — BULL MODE</b>\n\n"
                        f"BTC crossed above EMA20 — LONG signals re-enabled!\n"
                        f"<code>{reason}</code>\n\n"
                        f"Volume Spike + Breakout Long now active 📈"
                    )
                else:
                    _tg(
                        f"🔴 <b>BTC TREND FLIP — BEAR MODE</b>\n\n"
                        f"BTC dropped below EMA20 — LONG signals paused!\n"
                        f"<code>{reason}</code>\n\n"
                        f"Only SHORT strategies active 📉"
                    )
            except Exception as _te:
                log.debug(f"[BTC TREND] Telegram alert failed: {_te}")
        else:
            log.debug(f"[BTC TREND] Regime={regime} {'🟢' if bullish else '🔴'} | {reason}")

        # ── Inject BTC context into ML scorer ────────────────────────────────
        try:
            # 4h momentum: last closed candle vs one before it
            btc_4h_chg = 0.0
            btc_1h_chg = 0.0
            btc_atr_ratio = 1.0
            if len(closes_4h) >= 2:
                btc_4h_chg = (closes_4h[-1] - closes_4h[-2]) / closes_4h[-2] * 100
            # 1h candles from candle_store
            btc_1h = candle_store.get('BTCUSDT_1h', [])
            if len(btc_1h) >= 2:
                btc_1h_chg = (btc_1h[-1]['close'] - btc_1h[-2]['close']) / btc_1h[-2]['close'] * 100
            # ATR ratio: current ATR vs 20-period average
            if len(closes_4h) >= 20:
                _atr = talib.ATR(highs_4h, lows_4h, closes_4h, timeperiod=14)
                _atr_now = float(_atr[-1]) if not np.isnan(_atr[-1]) else 0
                _atr_avg = float(np.nanmean(_atr[-20:])) if len(_atr) >= 20 else _atr_now
                btc_atr_ratio = _atr_now / _atr_avg if _atr_avg > 0 else 1.0
            # Regime score: 0=crash → 100=strong bull
            regime_score = {'TRENDING_BULL':85,'RANGING_BULL':65,'WEAK_BULL':45,'BEAR':20,'UNKNOWN':50}.get(regime, 50)
            if rally_override: regime_score = max(regime_score, 70)
            # BTC vs EMA20
            btc_vs_ema20 = (btc_price - ema20_4h) / ema20_4h * 100 if ema20_4h > 0 else 0.0

            inject_btc_context({
                'btc_4h_chg':    round(btc_4h_chg, 3),
                'btc_1h_chg':    round(btc_1h_chg, 3),
                'btc_vs_ema20':  round(btc_vs_ema20, 3),
                'btc_atr_ratio': round(btc_atr_ratio, 3),
                'btc_regime':    float(regime_score),
            })
            log.debug(f"[ML CTX] BTC 4h={btc_4h_chg:+.2f}% 1h={btc_1h_chg:+.2f}% vs_ema20={btc_vs_ema20:+.2f}% atr_ratio={btc_atr_ratio:.2f} regime={regime_score}")
        except Exception as _ce:
            log.debug(f"[ML CTX] inject failed: {_ce}")

    except Exception as e:
        log.warning(f"BTC trend check failed: {e!r}")
        # Attempt offline fallback using cached BTCUSDT_4h candles
        try:
            btc4h = candle_store.get('BTCUSDT_4h', [])
            if len(btc4h) >= 60:
                _c4h = np.array([c['close'] for c in btc4h], dtype=np.float64)
                _h4h = np.array([c['high']  for c in btc4h], dtype=np.float64)
                _l4h = np.array([c['low']   for c in btc4h], dtype=np.float64)
                _e20_offline = talib.EMA(_c4h, 20)[-1]
                _e50_offline = talib.EMA(_c4h, 50)[-1]
                _btc_now_offline = float(_c4h[-1])
                _offline_bullish = (_btc_now_offline > _e20_offline * 1.015 and
                                    _btc_now_offline > _e50_offline)
                # Extend TTL so engine does not spin on network failure
                # but retry live data in 2 min (not 5) so fallback clears quickly
                _btc_trend_cache['checked_at'] = time.time() - _BTC_TREND_TTL + 120  # re-check in 2 min
                _btc_trend_cache['bullish']    = _offline_bullish
                _btc_trend_cache['reason']     = (
                    f"OFFLINE FALLBACK: BTC ${_btc_now_offline:,.0f} vs "
                    f"EMA20=${_e20_offline:,.0f} EMA50=${_e50_offline:,.0f} "
                    f"({'bullish' if _offline_bullish else 'bearish'}) — using cached candles"
                )
                log.warning(
                    f"[BTC TREND] Network failed — using cached BTCUSDT_4h candles: "
                    f"{_btc_trend_cache['reason']}"
                )
            else:
                # Not enough cached candles — retry in 2 min
                _btc_trend_cache['checked_at'] = time.time() - _BTC_TREND_TTL + 120
                log.warning(
                    f"[BTC TREND] Network failed and no BTCUSDT_4h cache — "
                    f"extending TTL, keeping last known state: "
                    f"bullish={_btc_trend_cache.get('bullish','unknown')}"
                )
        except Exception as _offline_e:
            log.warning(f"[BTC TREND] Offline fallback also failed: {_offline_e!r}")
            _btc_trend_cache['checked_at'] = time.time() - _BTC_TREND_TTL + 300


def _alert_signal(sig: dict, pair: str, tf: str):
    """Voice + desktop notification for any signal type. Uses espeak-ng + notify-send.
    All subprocess calls are fire-and-forget (Popen, not run) so this never blocks.
    """
    try:
        import subprocess as _sp, os as _os
        direction  = 'Buy' if sig['type'] == 'LONG' else 'Sell'
        pair_clean = pair.replace('USDT', '')
        tier       = sig.get('tier', 'SILVER')
        conf       = sig.get('confidence', 70)
        rr         = sig.get('riskReward', 0)
        is_urgent  = (tier == 'GOLDEN' and conf >= 85)
        strat      = sig.get('indicators', {}).get('strategy', 'RSI_REVERSAL')
        strat_name = 'EMA Pullback' if 'EMA' in strat else ('Pattern' if 'PAT' in strat.upper() else 'RSI Reversal')

        if is_urgent:
            msg = f"Urgent! {direction} signal! {pair_clean} {tf}, {conf} percent confidence, Golden tier!"
        else:
            msg = f"Alert. {direction} signal. {pair_clean} {tf}, {conf} percent. {strat_name}."

        # PulseAudio / PipeWire env — needed when running under systemd
        uid = _os.getuid()
        env = _os.environ.copy()
        env.setdefault('PULSE_SERVER',        f'unix:/run/user/{uid}/pulse/native')
        env.setdefault('XDG_RUNTIME_DIR',     f'/run/user/{uid}')
        env.setdefault('DISPLAY',             ':1')
        env.setdefault('DBUS_SESSION_BUS_ADDRESS', f'unix:path=/run/user/{uid}/bus')

        # Layer 1: voice (non-blocking Popen)
        try:
            _sp.Popen(['spd-say', '-r', '-10', '-p', '10', msg],
                      stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, env=env)
        except FileNotFoundError:
            try:
                espeak = _sp.Popen(
                    ['espeak-ng', '-s', '140', '-p', '60', '--stdout', msg],
                    stdout=_sp.PIPE, stderr=_sp.DEVNULL, env=env
                )
                _sp.Popen(['pw-play', '-'],
                          stdin=espeak.stdout, stdout=_sp.DEVNULL,
                          stderr=_sp.DEVNULL, env=env)
                if espeak.stdout: espeak.stdout.close()
            except Exception:
                pass

        # Layer 2: desktop popup — use gdbus directly to bypass notify-send startup lag.
        # notify-send spawns a new DBus connection each call which adds ~200ms.
        # gdbus call is instant when DBus is already running.
        icon    = '🚨' if is_urgent else ('📈' if sig['type'] == 'LONG' else '📉')
        title   = f'{icon} {sig["type"]} — {pair_clean} {tf} ({tier})'
        body    = f'{conf}% conf | RR 1:{rr}\nEntry ${sig["entry"]} → TP ${sig["takeProfit"]}'
        urgency_int = 2 if is_urgent else 1    # 0=low 1=normal 2=critical

        # gdbus is instant — fires directly on the existing DBus session
        gdbus_cmd = [
            'gdbus', 'call', '--session',
            '--dest', 'org.freedesktop.Notifications',
            '--object-path', '/org/freedesktop/Notifications',
            '--method', 'org.freedesktop.Notifications.Notify',
            'Crypto Signal Pro',   # app_name
            '0',                   # replaces_id
            'dialog-warning' if is_urgent else 'dialog-information',  # icon
            title,
            body,
            '[]',                  # actions
            f'{{"urgency": <byte {urgency_int}>}}',  # hints
            '15000',               # expire_timeout ms
        ]
        _sp.Popen(gdbus_cmd, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, env=env)

        # Layer 3: terminal bell (instant)
        print('\a', end='', flush=True)

    except Exception:
        pass

def _get_pattern_ctx(pair: str, tf: str, candles: list) -> dict:
    """Compute (and cache per scan pass) forming patterns + per-side conflicts.

    Cached under f'{pair}_{tf}' and recomputed only when the latest candle time
    changes, so forming patterns are evaluated once per pair+tf per scan pass.
    Any detector error degrades to a neutral empty context — the gate must
    never crash the scanner.
    """
    key = f"{pair}_{tf}"
    if len(candles) < 40:
        cached = _pattern_ctx_cache.get(key)
        return cached[1] if cached else {'conflict': {'LONG': None, 'SHORT': None}, 'forming': []}
    try:
        last_ct = candles[-1]['time']
        cached = _pattern_ctx_cache.get(key)
        if cached and cached[0] == last_ct:
            return cached[1]
        ctx = {'conflict': {'LONG': None, 'SHORT': None}, 'forming': []}
        try:
            ctx['forming'] = detect_forming_patterns(candles)
        except Exception:
            ctx['forming'] = []
        try:
            ctx['conflict']['LONG']  = evaluate_conflict('LONG', candles)
            ctx['conflict']['SHORT'] = evaluate_conflict('SHORT', candles)
        except Exception:
            ctx['conflict'] = {'LONG': None, 'SHORT': None}
        _pattern_ctx_cache[key] = (last_ct, ctx)
        return ctx
    except Exception:
        return {'conflict': {'LONG': None, 'SHORT': None}, 'forming': []}


def _pattern_conflict(sig_type: str, pair: str, tf: str, candles: list) -> Optional[str]:
    """Return the pattern name that blocks this signal side, or None.

    Resolves candles from the passed list, falling back to candle_store key
    f'{pair}_{tf}'. Returns None whenever the gate is disabled, candles are
    missing or shorter than the ~40-candle window the forming detectors need,
    or no conflicting pattern exists — so it can never hard-block a strategy
    on thin data (e.g. short 5m histories simply never block).
    """
    if not PATTERN_GATE_ENABLED:
        return None
    if sig_type not in ('LONG', 'SHORT'):
        return None
    try:
        cs = candles or candle_store.get(f"{pair}_{tf}", [])
        if len(cs) < 40:
            return None
        ctx = _get_pattern_ctx(pair, tf, cs)
        return ctx['conflict'].get(sig_type)
    except Exception:
        return None


def _gate_save(sig: dict, pair: str, tf: str, strategy_label: str) -> bool:
    """Central save path for every ACTIVE strategy.

    Replaces bare save_signal(sig) at each active strategy site:
      1. Pattern-conflict gate — when a forming/confirmed pattern opposes the
         signal's direction, the signal is NOT written to signals; it is
         recorded in raw_signals with ml_blocked=2 and strategy
         '<LABEL>|PATTERN_CONFLICT_<pattern>', and '[PATTERN GATE] pair tf side
         blocked by <pattern>' is logged. No bot notify / desktop alert runs.
      2. Otherwise, if a FORMING pattern aligned with the signal's own direction
         exists, indicators['forming_pattern'] = '<name>' is attached (never
         overwriting an existing key) for later ML feature use, then
         save_signal(sig) runs as before.

    Candle lookup goes through candle_store[f'{pair}_{tf}']; series shorter than
    the detectors' 40-candle window (e.g. freshly bootstrapped 5m streams)
    simply never block — see _pattern_conflict.

    Session time gate removed (FEAT-001): signals save at every UTC hour so
    raw candidate collection continues around the clock for v5 retraining.
    """
    try:
        sig_type = sig.get('type', '')

        # ── CENTRAL SIGNAL GUARD — verify every condition before saving ────────
        # Runs before pattern-conflict, before session check, before everything.
        # Catches: missing entry/SL/TP, degenerate R:R, outside session window,
        # price already past SL (the COWUSDT problem), stale signals.
        _candles = candle_store.get(f"{pair}_{tf}", [])
        guard_ok, guard_reason = _signal_guard(sig, pair, tf, strategy_label, _candles)
        if not guard_ok:
            log.info(f'[GUARD BLOCK] {pair} {tf} {sig_type} [{strategy_label}] — {guard_reason}')
            _save_pre_ml(sig, strategy=f'{strategy_label}|GUARD_{guard_reason[:30]}',
                         ml_score=sig.get("ml_score", 0.0), ml_threshold=0.0, ml_blocked=2)
            return False
        pattern = _pattern_conflict(sig_type, pair, tf, [])
        if pattern:
            log.info(f'[PATTERN GATE] {pair} {tf} {sig_type} blocked by {pattern}')
            _save_pre_ml(sig, strategy=f'{strategy_label}|PATTERN_CONFLICT_{pattern}',
                         ml_score=0.0, ml_threshold=0.0, ml_blocked=2,
                         candles=candle_store.get(f"{pair}_{tf}", [])[-60:])
            return False

        try:
            ctx = _get_pattern_ctx(pair, tf, candle_store.get(f"{pair}_{tf}", []))
            forming = ctx.get('forming') or []
            ind = sig.get('indicators') or {}
            if isinstance(ind, dict) and 'forming_pattern' not in ind:
                for f in forming:
                    if f.get('direction') == sig_type:
                        sig['indicators']['forming_pattern'] = f.get('pattern', '')
                        break
        except Exception:
            pass
        save_signal(sig)
        return True
    except Exception as e:
        log.debug(f'_gate_save failed for {pair} {tf}: {e}')
        return False


async def run_analysis(pair: str, tf: str):
    """Run RSI confluence strategy on the latest candles for a pair/TF."""
    candles = candle_store.get(f"{pair}_{tf}", [])
    if len(candles) < 220:
        return

    # ── Session time gate removed — signals save at every UTC hour ──────────
    # Strategies run and save raw candidates around the clock for v5 retraining.

    # ── Replay-burst guard ────────────────────────────────────────────────────
    # When WebSocket reconnects it replays recently closed candles at once.
    # Allow up to 4 candle periods old — signals 2-4 candles back are still valid.
    tf_secs_check = {'5m':300,'15m':900,'30m':1800,'1h':3600,'4h':14400,'6h':21600}.get(tf,3600)
    latest_ct = candles[-1]['time']
    if time.time() - latest_ct > 4 * tf_secs_check:
        log.debug(f"[STALE] {pair} {tf} candle age={(time.time()-latest_ct)/60:.0f}min — skip replay burst")
        return

    try:
        # ── BTC MACRO TREND — confidence modifier, NOT a hard block ──────────
        # Both LONG and SHORT signals fire regardless of BTC direction.
        # BTC trend is passed as 'mode' so each signal gets a +8/-8 confidence
        # adjustment and a btc_aligned tag. This trains ML on all conditions.
        await update_btc_trend()
        is_bullish = _btc_trend_cache['bullish']
        mode = 'long' if is_bullish else 'short'  # used for confidence only

        # Get 5m candles for 15m entry confirmation
        candles_5m = None  # 5m timeframe removed from engine

        # RSI Reversal: only run on 4h/6h — live data:
        # 1h = 25.0% WR (2W/6L)  — losing, not worth the risk
        # 4h = 62.5% WR (10W/6L) — strong ✅
        # 6h = 50.0% WR (3W/3L)  — acceptable ✅
        # 15m/30m already blocked above
        RSI_ALLOWED_TF = {'4h', '6h'}
        if tf not in RSI_ALLOWED_TF:
            signals = []
        else:
            signals = compute_signals(candles, pair, tf, candles_5m=candles_5m, mode=mode)
        for sig in signals:
            if sig['confidence'] < MIN_CONFIDENCE:
                continue
            # Block the 75-85% dead zone (1108-signal analysis: 46-48% WR)
            if BLOCK_CONF_LO <= sig['confidence'] <= BLOCK_CONF_HI:
                log.debug(f"[CONF BLOCK] {sig['type']} {pair} {tf} conf={sig['confidence']}% in dead zone")
                continue
            # (kept as no-op so dedup/cooldown logic below is unchanged)

            # Dedup: don't re-emit same direction within N candle periods
            # 5m uses 10× period (extra strict — very fast candles, lots of noise)
            dup_key  = f"{pair}_{tf}_{sig['type']}"
            last_ct  = last_signal.get(dup_key, 0)
            tf_secs  = {'1m':60,'5m':300,'15m':900,'30m':1800,
                        '1h':3600,'2h':7200,'4h':14400,'6h':21600,
                        '12h':43200,'1d':86400}.get(tf, 3600)
            dedup_periods = 10 if tf == '5m' else 5   # 5m: 10 candles = 50min cooldown
            if sig['candleTime'] - last_ct < dedup_periods * tf_secs:
                continue

            # ── Mutual exclusion: if SAME TF fired opposite direction today, skip ──
            # Only block same pair+TF — different TFs can both fire (15m and 1h are independent)
            opposite = 'SHORT' if sig['type'] == 'LONG' else 'LONG'
            opp_key  = f"{pair}_{tf}_{opposite}"
            opp_ct   = last_signal.get(opp_key, 0)
            if sig['candleTime'] - opp_ct < 12 * 3600:  # within 12h on SAME TF
                continue

            # Cooldown: skip pair for 4h after a recent LOSS on same pair+TF
            # Prevents re-entering a downtrending coin repeatedly
            cooldown_key  = f"cooldown_{pair}_{tf}"
            cooldown_until = last_signal.get(cooldown_key, 0)
            if time.time() < cooldown_until:
                log.debug(f"[SKIP] {pair} {tf} in cooldown for {round((cooldown_until - time.time())/60)}min")
                continue

            last_signal[dup_key] = sig['candleTime']

            # ── Attach candles for ML v4 candle-pattern features ──────────────
            sig['candles'] = candles[-60:] if len(candles) >= 20 else []

            # ── ML scorer — per-TF thresholds based on historical WR ──────────
            ml_thresh = ML_THRESH.get(tf, 0.48)
            _save_pre_ml(sig, strategy='RSI_REVERSAL', ml_threshold=ml_thresh, candles=candles[-60:])
            _, ml_score, _ = is_signal_approved(sig)
            sig['ml_score'] = round(ml_score, 3)
            sig['indicators']['ml_score'] = round(ml_score, 3)

            # ML advisory while v5 trains — raw_signals still captures every candidate
            sig['ml_passed'] = 1
            if ml_score < ml_thresh:
                log.info(f"[ML ADVISORY] RSI REV {sig['type']} {pair} {tf} | score={ml_score:.3f} < {ml_thresh} — advisory pass")

            if ml_score > ML_UPPER_CAP:
                log.info(f"[ML ADVISORY] RSI REV {sig['type']} {pair} {tf} | score={ml_score:.3f} > {ML_UPPER_CAP} — advisory pass")

            # ── Tag strategy source (shown in popup) ──────────────────────────
            rsi_depth  = sig['indicators'].get('rsi', 50)
            direction_lbl = 'oversold' if sig['type'] == 'LONG' else 'overbought'
            sig['indicators']['strategy']        = 'RSI_REVERSAL'
            sig['indicators']['strategy_reason'] = (
                f"RSI Reversal — RSI reached {direction_lbl} zone ({rsi_depth:.1f}) on {tf}. "
                f"Waiting for reversal candle + HTF confluence. "
                f"BTC trend: {'bullish ✅' if is_bullish else 'bearish — counter-trend ⚠️'}"
            )
            if f'🟣 Strategy: RSI Reversal' not in sig['reasons']:
                sig['reasons'].insert(0, f'🟣 Strategy: RSI Reversal ({sig["type"]}) — {tf} extreme zone')

            _gate_save(sig, pair, tf, 'RSI_REVERSAL')

            # ── Voice + Desktop alert ──────────────────────────────────
            _alert_signal(sig, pair, tf)

            # ── Notify bot (if running) ────────────────────────────────────
            _notify_bot(sig)

            pats = ', '.join(sig['indicators'].get('patterns', [])[:2]) or '—'
            fvg  = ' +FVG' if sig['indicators'].get('fvg') else ''
            log.info(
                f"[SIGNAL] {sig['type']} {pair} {tf} | "
                f"Tier:{sig['tier']} | Conf:{sig['confidence']}% | "
                f"Entry:${sig['entry']:,.4f} | R:R 1:{sig['riskReward']} | "
                f"Trail activates @ ${sig['trailActivate']:,.4f} | "
                f"Patterns: {pats}{fvg}"
            )

        # ── Pattern engine — run after RSI signals ────────────────────────────
        try:
            pat_sigs = detect_patterns(candles, pair, tf, btc_mode=mode)
            for psig in pat_sigs:
                pd = psig.to_dict()

                # Regime gate for pattern LONGs on small TFs
                # APTUSDT 15m Bull Flag in WEAK_BULL/BEAR = loss (data: Oct-10 23:45)
                # Block bullish patterns on 15m/30m unless market is TRENDING_BULL
                _pat_regime = _btc_trend_cache.get('regime', 'UNKNOWN')
                if (psig.direction == 'LONG' and tf in ('15m', '30m')
                        and _pat_regime != 'TRENDING_BULL'):
                    log.debug(f"[PAT SKIP] {pair} {tf} {psig.pattern} LONG blocked — regime={_pat_regime}")
                    continue

                # Dedup: same pair+pattern+direction — once per 6 HOURS globally
                # Root cause: VELODROME fired 3x same day causing 3 identical losses
                # TF is intentionally excluded — if Inv H&S fires on 15m, block 30m too
                six_hour_bucket = psig.candle_time // (6 * 3600)
                dup_key_p = f"pat_{pair}_{psig.pattern}_{psig.direction}_{six_hour_bucket}"
                if dup_key_p in last_signal:
                    log.debug(f'[PAT DEDUP] {pair} {psig.pattern} already fired this 6h window')
                    continue
                last_signal[dup_key_p] = psig.candle_time

                # Tag strategy source
                pd['indicators']['strategy']        = f'PATTERN_{psig.pattern.upper().replace(" ","_")}'
                pd['indicators']['strategy_reason'] = (
                    f"Pattern Engine — {psig.pattern} detected on {tf}. "
                    f"Direction: {psig.direction}. Breakout/reversal confirmed by structure + volume. "
                    f"BTC trend: {'bullish ✅' if mode=='long' else 'bearish ⚠️ (counter-trend)'}"
                )
                if f'🟠 Strategy: Pattern ({psig.pattern})' not in pd['reasons']:
                    pd['reasons'].insert(0, f'🟠 Strategy: Pattern ({psig.pattern}) — {tf} breakout')

                # PATTERN_BULL_FLAG disabled — live data: 1W/5L = 16.7% WR, -0.75R avg
                # Too many false breakouts in choppy market; re-enable after 20+ sample retest
                if psig.pattern.upper().replace(' ', '_') == 'BULL_FLAG':
                    log.debug(f'[PAT DISABLED] {pair} {tf} Bull Flag — 16.7% WR live, disabled Dec 2026')
                    continue

                # Apply same confidence dead-zone block as RSI signals
                # 80-85% dead zone proven by live data: 34.6% WR, -3.8R net
                pat_conf = pd.get('confidence', 0)
                if pat_conf < MIN_CONFIDENCE:
                    log.debug(f"[PAT CONF] {pair} {tf} {psig.pattern} conf={pat_conf}% below minimum")
                    continue
                if BLOCK_CONF_LO <= pat_conf <= BLOCK_CONF_HI:
                    log.debug(f"[PAT CONF BLOCK] {pair} {tf} {psig.pattern} conf={pat_conf}% in dead zone ({BLOCK_CONF_LO}-{BLOCK_CONF_HI}%)")
                    continue

                # ── ML gate — pattern engine uses v5 hard band ───────────────
                # Pattern engine was advisory-only → fired COW/DOLO at night with
                # ML 0.47-0.50 (below v5 band 0.65-0.70). Make it a hard gate.
                # FVG 1h SHORT band 0.55-0.80 is different; pattern uses 0.60-0.80.
                _save_pre_ml(pd, strategy='PATTERN', ml_threshold=0.60, candles=candles[-60:])
                _, ml_score_pat, _ = is_signal_approved(pd)
                pd['ml_score'] = round(ml_score_pat, 3)
                pd['indicators']['ml_score'] = round(ml_score_pat, 3)
                pd['ml_passed'] = 1 if 0.60 <= ml_score_pat <= ML_UPPER_CAP else 0
                if not pd['ml_passed']:
                    log.info(f'[ML BLOCK] PATTERN {pair} {tf} {psig.pattern} score={ml_score_pat:.3f} — blocked (need 0.60-{ML_UPPER_CAP})')
                    _save_blocked(pd, ml_score_pat, 0.60, 'PATTERN')
                    continue

                # Save to DB
                _gate_save(pd, pair, tf, 'PATTERN')
                _notify_bot(pd)
                _alert_signal(pd, pair, tf)   # ← voice + desktop alert

                log.info(
                    f"[PATTERN] {pd['type']} {pair} {tf} | "
                    f"{psig.pattern} | conf:{pd['confidence']}% {pd['tier']} | "
                    f"Entry:${pd['entry']:,.4f} | R:R 1:{pd['riskReward']}"
                )
        except Exception as pe:
            log.debug(f"Pattern engine error {pair} {tf}: {pe}")

        # ── EMA Pullback strategy — bull market LONGs (1h/4h/6h ONLY) ──────────
        # Fires ONLY when market regime is TRENDING_BULL.
        # RANGING_BULL / WEAK_BULL / BEAR = no EMA PB LONGs (data: 18% WR in non-trending)
        # Live data: 4h=66.7% WR ✅  6h=50% ✅  1h=16.7% ❌ BLOCKED
        regime = _btc_trend_cache.get('regime', 'UNKNOWN')
        adx_4h = _btc_trend_cache.get('adx', 0.0)

        # Only fire EMA PB LONGs when market is confirmed TRENDING_BULL
        # 1h blocked: 16.7% WR live data — same as 15m/30m noise
        ema_pb_allowed = is_bullish and regime == 'TRENDING_BULL' and tf in ('4h', '6h')

        if not ema_pb_allowed and is_bullish and tf in ('4h', '6h'):
            log.debug(f"[EMA PB SKIP] {pair} {tf} — regime={regime} ADX={adx_4h:.1f} (need TRENDING_BULL)")

        if ema_pb_allowed:
            try:
                pb_sigs = compute_ema_pullback_signals(candles, pair, tf, btc_bullish=True)
                for pb in pb_sigs:
                    # Dedup: 6-hour window per pair+TF+setup_type
                    setup    = pb.get('setup_type', 'EMA_PB')
                    six_h    = pb['candleTime'] // (6 * 3600)
                    pb_key   = f"pb_{pair}_{tf}_{setup}_{six_h}"
                    if pb_key in last_signal:
                        continue
                    last_signal[pb_key] = pb['candleTime']

                    # Stale guard: max 1 candle period — no stale signals
                    tf_secs_pb = {'1h':3600,'4h':14400,'6h':21600}.get(tf, 3600)
                    if time.time() - pb['candleTime'] > 1 * tf_secs_pb:
                        log.debug(f"[EMA PB STALE] {pair} {tf} candle {pb['candleTime']} is old — skip replay burst")
                        continue

                    # Same mutual exclusion as RSI signals — same TF, 12h window
                    opp_key = f"{pair}_{tf}_SHORT"
                    if pb['candleTime'] - last_signal.get(opp_key, 0) < 12 * 3600:
                        continue

                    # Tag strategy source in reasons and indicators
                    pb['source'] = 'live'
                    pb['indicators']['strategy'] = f'EMA_PULLBACK_{setup}'
                    pb['indicators']['strategy_reason'] = (
                        f"EMA Pullback — price dipped to EMA21/50 in bull trend ({tf}). "
                        f"Setup: {setup}. RSI={pb['indicators'].get('rsi',0):.1f} in pullback zone (35-52). "
                        f"Regime: {regime} | ADX={adx_4h:.1f} | BTC trend: TRENDING BULL ✅"
                    )
                    if f'🔵 Strategy: EMA Pullback ({setup})' not in pb['reasons']:
                        pb['reasons'].insert(0, f'🔵 Strategy: EMA Pullback ({setup}) — {tf} bull dip')

                    # ML score — raised threshold from 0.46 → 0.52 for EMA PB
                    # EMA PB has worst ML accuracy, need higher bar to filter bad setups
                    _save_pre_ml(pb, strategy=f'EMA_PULLBACK_{pb.get("setup_type","EMA_PB")}', ml_threshold=0.56, candles=candles[-60:])
                    _, ml_score, _ = is_signal_approved(pb)
                    pb['ml_score'] = round(ml_score, 3)
                    pb['indicators']['ml_score'] = round(ml_score, 3)
                    pb_ml_thresh = 0.56   # advisory while v5 trains
                    pb['ml_passed'] = 1
                    if ml_score < pb_ml_thresh:
                        log.info(f"[ML ADVISORY] EMA PB {pair} {tf} score={ml_score:.3f} < {pb_ml_thresh} — advisory pass")

                    _gate_save(pb, pair, tf, f'EMA_PULLBACK_{setup}')
                    _notify_bot(pb)
                    _alert_signal(pb, pair, tf)   # ← voice + desktop alert
                    log.info(
                        f"[EMA PB] LONG {pair} {tf} | "
                        f"Setup:{pb.get('setup_type')} | Conf:{pb['confidence']}% {pb['tier']} | "
                        f"Entry:${pb['entry']:,.4f} | R:R 1:{pb['riskReward']}"
                    )
            except Exception as pe2:
                log.debug(f"EMA pullback error {pair} {tf}: {pe2}")

        # ── Candle Reversal — DISABLED ────────────────────────────────────────
        # 3-month backtest: 12% WR, -0.64R EV on 4h/6h (528 signals, Oct-Nov)
        # Fired incorrectly: RSI=50 (outside 25-45), volume 0.19×, stale candles
        # Removed 2026-11-30

        # ── EMA Bear Pullback — SHORT signals in trending bear markets (6h only) ──
        # Backtest: 77.1% WR on EMA21 touch + full bear stack + MACD neg (6h)
        # Only fires when BTC is bearish AND EMA20 is declining (trending, not ranging)
        if not is_bullish and tf in ('4h', '6h'):
            try:
                # Hour-of-day filter removed — raw candidates are gathered at every
                # UTC hour for v5 retraining; per-hour WR stays visible on the
                # performance board (db.py session_gate payload unchanged).
                bear_sigs = compute_ema_pullback_bear_signals(candles, pair, tf, btc_bearish=True)
                for bs in bear_sigs:
                    if bs.get('confidence', 0) < MIN_CONFIDENCE: continue
                    # Dedup: 6h window
                    six_h   = bs['candleTime'] // (6 * 3600)
                    bear_key = f"bear_{pair}_{tf}_{six_h}"
                    if bear_key in last_signal: continue
                    last_signal[bear_key] = bs['candleTime']
                    # Stale guard: max 1 candle period
                    tf_s_b = {'4h': 14400, '6h': 21600}[tf]
                    if time.time() - bs['candleTime'] > 1 * tf_s_b: continue
                    # EMA21: 32% WR deployed, 0.042 E(R) — DISABLED Dec 2026 (full backtest 180 pairs)
                    # EMA50 stays active (45% WR deployed, +0.50R E(R), positive total)
                    _setup = bs.get('setup_type', '')
                    if 'EMA21' in _setup:
                        log.debug(f'[EMA21 DISABLED] {pair} {tf} — 32% deployed WR, full backtest Dec 2026')
                        continue
                    ml_thresh_b = 0.60
                    bs['candles'] = candles[-60:] if len(candles) >= 20 else []
                    _save_pre_ml(bs, strategy=f'EMA_BEAR_{bs.get("setup_type","BEAR_PB")}', ml_threshold=ml_thresh_b, candles=candles[-60:])
                    _, ml_score_b, _ = is_signal_approved(bs)
                    bs['ml_score'] = round(ml_score_b, 3)
                    bs['indicators']['ml_score'] = round(ml_score_b, 3)
                    bs['ml_passed'] = 1 if ml_score_b >= ml_thresh_b else 0
                    if not bs['ml_passed']:
                        log.info(f"[ML BLOCK] BEAR PB {pair} {tf} score={ml_score_b:.3f} < {ml_thresh_b} — blocked")
                        continue
                    bs['indicators']['strategy'] = f'EMA_BEAR_{bs.get("setup_type","BOUNCE")}'
                    bs['indicators']['strategy_reason'] = (
                        f"EMA Bear Pullback — price bounced to EMA21/50 in downtrend ({tf}). "
                        f"Setup: {bs.get('setup_type')}. BTC bearish ✅"
                    )
                    _gate_save(bs, pair, tf, f'EMA_BEAR_{bs.get("setup_type","BEAR_PB")}')
                    _notify_bot(bs)
                    _alert_signal(bs, pair, tf)
                    log.info(
                        f"[BEAR PB] SHORT {pair} {tf} | "
                        f"Setup:{bs.get('setup_type')} | Conf:{bs['confidence']}% {bs['tier']} | "
                        f"Entry:${bs['entry']:,.4f} | R:R 1:{bs['riskReward']}"
                    )
            except Exception as bpe:
                log.debug(f"Bear pullback error {pair} {tf}: {bpe}")

        # ── BB_RANGE — Bollinger Band Squeeze Range Strategy ─────────────────────
        # Backtest (4h, 1000 candles × 44 pairs): 69% WR, +0.176R EV ✅
        # Fires when BB bandwidth narrows (squeeze) + ADX<22 (true ranging market)
        # + price at band edge + RSI neutral — reverting to midline
        if tf == '4h':
            try:
                # Pass live BTC 4h change for the momentum gate
                btc_4h_chg = 0.0
                try:
                    btc4h = candle_store.get('BTCUSDT_4h', [])
                    if len(btc4h) >= 2:
                        btc_4h_chg = (btc4h[-1]['close']-btc4h[-2]['close'])/btc4h[-2]['close']*100
                except Exception:
                    pass

                bb_sigs = compute_bb_range_signals(candles, pair, tf, btc_4h_change_pct=btc_4h_chg)
                for bs in bb_sigs:
                    if bs.get('confidence', 0) < MIN_CONFIDENCE: continue
                    # BTC trend gate: block BB_RANGE LONGs when BTC is falling hard
                    # (range trade thesis breaks down in strong directional moves)
                    if bs.get('type') == 'LONG' and btc_4h_chg < -1.0:
                        log.debug(f"[BB RANGE SKIP] {pair} LONG blocked — BTC 4h={btc_4h_chg:.1f}% (falling)")
                        continue
                    if bs.get('type') == 'SHORT' and btc_4h_chg > 1.0:
                        log.debug(f"[BB RANGE SKIP] {pair} SHORT blocked — BTC 4h={btc_4h_chg:.1f}% (rising)")
                        continue
                    # Dedup: once per 4h window per pair
                    bb_key = f"bb_{pair}_{tf}_{bs['candleTime'] // 14400}"
                    if bb_key in last_signal: continue
                    last_signal[bb_key] = bs['candleTime']
                    # Stale guard: max 1 candle period (4h)
                    if time.time() - bs['candleTime'] > 1 * 14400: continue
                    # ML + save
                    _save_pre_ml(bs, strategy='BB_RANGE', ml_threshold=0.0, candles=candles[-60:])
                    _, ml_score_bb, _ = is_signal_approved(bs)
                    bs['ml_score'] = round(ml_score_bb, 3)
                    bs['indicators']['ml_score'] = round(ml_score_bb, 3)
                    # ML advisory only (like FVG/EMA_BEAR) — strategy gates are the filter
                    _gate_save(bs, pair, tf, 'BB_RANGE')
                    _notify_bot(bs)
                    _alert_signal(bs, pair, tf)
                    log.info(
                        f"[BB RANGE] {bs['type']} {pair} 4h | "
                        f"BW={bs['indicators'].get('bb_bandwidth_pct','?'):.2f}% | "
                        f"ADX={bs['indicators'].get('adx','?'):.1f} | "
                        f"RSI={bs['indicators'].get('rsi','?'):.1f} | "
                        f"conf={bs['confidence']}% {bs['tier']}"
                    )
            except Exception as ebb:
                log.debug(f"BB Range error {pair} {tf}: {ebb}")
        # ── Pump Exhaustion SHORT — DISABLED ────────────────────────────────────
        # Lifetime record: 0W/6L — consistently loses regardless of ML threshold.
        # Strategy fires on first red 4h candle after pump, but in a volatile market
        # the pump often resumes before reversing. Disabled Dec 2026.
        # Re-enable only after 20+ signal backtest on new data with WR > 55%.
        if False and tf == '4h':  # ← DISABLED
            try:
                pump_sigs = compute_pump_reversal_signals(candles, pair, '4h')
                for ps in pump_sigs:
                    if ps.get('confidence', 0) < MIN_CONFIDENCE: continue
                    # Dedup: once per 24h window
                    day_bkt  = ps['candleTime'] // (24 * 3600)
                    pump_key = f"pump_{pair}_{day_bkt}"
                    if pump_key in last_signal: continue
                    last_signal[pump_key] = ps['candleTime']
                    # Stale guard: max 1 candle period (4h signal)
                    if time.time() - ps['candleTime'] > 1 * 14400: continue
                    # ML score
                    _save_pre_ml(ps, strategy='PUMP_EXHAUSTION_SHORT', ml_threshold=0.44, candles=candles[-60:])
                    _, ml_score_p, _ = is_signal_approved(ps)
                    ps['ml_score'] = round(ml_score_p, 3)
                    ps['indicators']['ml_score'] = round(ml_score_p, 3)
                    if ml_score_p < 0.44:
                        log.debug(f"[ML BLOCK] PUMP EX {pair} score={ml_score_p:.3f}")
                        _save_blocked(ps, ml_score_p, 0.44, 'PUMP_EXHAUSTION_SHORT', candles=candles[-60:])
                        continue
                    save_signal(ps)
                    _notify_bot(ps)
                    _alert_signal(ps, pair, tf)
                    log.info(
                        f"[PUMP EX] SHORT {pair} 4h | "
                        f"Pump:{ps['indicators']['pump_pct_24h']:+.0f}% | "
                        f"Body:{ps['indicators']['body_pct']:.1f}% | "
                        f"Conf:{ps['confidence']}% {ps['tier']} | "
                        f"Entry:${ps['entry']:,.4f} | R:R 1:{ps['riskReward']}"
                    )
            except Exception as epe:
                log.debug(f"Pump exhaustion error {pair} {tf}: {epe}")

        # ── Peak Reversal SHORT — shooting-star top + red reversal candle ──────
        # Backtest (44 days, 353 pairs, 4h): 122 signals, 60.3% WR, +0.508R EV
        # Catches smaller pumps (10-30%) that Pump Exhaustion misses.
        # Key gate: previous candle upper wick ≥ 3% + RSI ≥ 65 at peak
        if tf == '4h':
            try:
                peak_sigs = compute_peak_reversal_signals(candles, pair, '4h')
                for ps in peak_sigs:
                    if ps.get('confidence', 0) < MIN_CONFIDENCE: continue
                    # Dedup: once per 24h window
                    day_bkt   = ps['candleTime'] // (24 * 3600)
                    peak_key  = f"peak_{pair}_{day_bkt}"
                    if peak_key in last_signal: continue
                    last_signal[peak_key] = ps['candleTime']
                    # Stale guard: max 1 candle period
                    if time.time() - ps['candleTime'] > 1 * 14400: continue

                    # ── Gate: EMA stack — block counter-trend SHORTs ─────────
                    # Data: PEAK_REV losses have bullish EMA, wins have Mixed/Bear.
                    _ema_stk = ps['indicators'].get('emaStack', 'N/A')
                    if 'Full Bull' in _ema_stk:
                        log.debug(f"[PEAK EMA] {pair} emaStack={_ema_stk} — Full Bull, skipping SHORT")
                        continue
                    if 'Bull' in _ema_stk:
                        # Partial bull — only allow if extreme exhaustion
                        _peak_rsi_v = ps['indicators'].get('peak_rsi', 0)
                        if _peak_rsi_v < 75:
                            log.debug(f"[PEAK EMA] {pair} emaStack={_ema_stk} peakRSI={_peak_rsi_v:.0f} < 75 — skipping SHORT")
                            continue

                    # ── Gate: RSI at entry must be ≤ 52 ─────────────────────
                    # Data: PEAK_REV wins avg rsi_entry ~43, losses avg ~55.
                    # Price must have already fallen meaningfully from peak.
                    _rsi_entry = ps['indicators'].get('rsi', 100)
                    if _rsi_entry > 52:
                        log.debug(f"[PEAK RSI] {pair} rsi_entry={_rsi_entry:.1f} > 52 — price not fallen enough, skipping")
                        continue
                    # ── Gate: RSI at entry >= 40 ─────────────────────────────
                    # Data: EDENUSDT loss had rsi=35 — already oversold, bounce likely
                    # SHORT reversals need RSI between 40-52 at entry for the right setup
                    if _rsi_entry < 40:
                        log.debug(f"[PEAK RSI] {pair} rsi_entry={_rsi_entry:.1f} < 40 — already oversold, skip SHORT")
                        continue

                    # ── Gate: ADX < 30 ───────────────────────────────────────
                    # Relaxed from 25 — live replay raw WR 68% shows module gates suffice
                    _adx_pk = float(ps['indicators'].get('adx') or 0)
                    if _adx_pk >= 30:
                        log.debug(f"[PEAK ADX] {pair} ADX={_adx_pk:.1f} >= 25 — strong trend, reversal unlikely")
                        continue

                    # ── Gate: 24h cooldown per pair after a PEAK_REVERSAL loss ─
                    # Data: KATUSDT fired twice in 12h, both lost. No re-entry allowed.
                    try:
                        import sqlite3 as _sq_pk; from pathlib import Path as _Ppk
                        _ck = _sq_pk.connect(str(_Ppk(__file__).parent/'signals.db'))
                        _recent_loss = _ck.execute("""
                            SELECT COUNT(*) FROM signals
                            WHERE pair=? AND status='LOSS'
                              AND indicators LIKE '%PEAK_REVERSAL%'
                              AND timestamp > ?
                        """, (pair, int((time.time()-86400)*1000))).fetchone()[0]
                        _ck.close()
                        if _recent_loss > 0:
                            log.debug(f"[PEAK COOL] {pair} — loss within 24h, skipping re-entry")
                            continue
                    except Exception: pass
                    # ML score — HARD gate using v5 band [0.65-0.70]
                    # Full backtest 180 pairs: v5 band → 32W/8L = 80% WR
                    # Advisory was 72% — hard gate adds +8pp WR
                    ml_thresh_pk = 0.65
                    ML_UPPER_PK  = 0.70
                    ps['candles'] = candles[-60:] if len(candles) >= 20 else []
                    _save_pre_ml(ps, strategy='PEAK_REVERSAL_SHORT', ml_threshold=ml_thresh_pk, candles=candles[-60:])
                    _, ml_score_pk, _ = is_signal_approved(ps)
                    ps['ml_score'] = round(ml_score_pk, 3)
                    ps['indicators']['ml_score'] = round(ml_score_pk, 3)
                    ps['ml_passed'] = 1 if ml_thresh_pk <= ml_score_pk <= ML_UPPER_PK else 0
                    if not ps['ml_passed']:
                        log.info(f"[ML BLOCK] PEAK REV {pair} 4h score={ml_score_pk:.3f} outside [{ml_thresh_pk},{ML_UPPER_PK}] — blocked")
                        _save_blocked(ps, ml_score_pk, ml_thresh_pk, 'PEAK_REVERSAL_SHORT')
                        continue
                    _gate_save(ps, pair, '4h', 'PEAK_REVERSAL_SHORT')
                    # Update ml_score + ml_passed in DB
                    try:
                        import sqlite3 as _sq3; from pathlib import Path as _P
                        _c = _sq3.connect(str(_P(__file__).parent/'signals.db'))
                        _c.execute("UPDATE signals SET ml_score=?, ml_passed=? WHERE id=?",
                                   (round(ml_score_pk,4), 1, ps['id']))
                        _c.commit(); _c.close()
                    except Exception: pass
                    _notify_bot(ps)
                    _alert_signal(ps, pair, '4h')
                    log.info(
                        f"[PEAK REV] SHORT {pair} 4h | "
                        f"drop={ps['indicators']['drop_from_peak_pct']:.1f}% | "
                        f"wick={ps['indicators']['prev_wick_pct']:.1f}% | "
                        f"peakRSI={ps['indicators']['peak_rsi']:.0f} | "
                        f"body={ps['indicators']['body_pct']:.1f}% | "
                        f"vol={ps['indicators']['vol_ratio']:.1f}× | "
                        f"conf={ps['confidence']}% {ps['tier']} | "
                        f"Entry:${ps['entry']:,.4f} | R:R 1:{ps['riskReward']}"
                    )
            except Exception as epk:
                log.debug(f"Peak reversal error {pair} {tf}: {epk}")

        # ── Gold (XAUUSDT) — dedicated Gold strategy ────────────────────────
        # ── Trend Rider LONG (15m/1h) ────────────────────────────────────────
        # Catches trending coins: LISTAUSDT +41%, MMTUSDT +24%
        # Backtest 30 pairs: 61W/42L = 59% WR, +98.3R, +0.95R/signal
        # 24h per-pair cooldown prevents bootstrap flooding (was the flood bug)
        # BTC bull regime required
        # Gate: slope≥0.5 + conf≥75 enforced inside strategy_trend_rider.py
        # Backtest Dec 2026: 8W/3L 72.7% with those gates (vs 17W/52L 24.6% ungated)
        if tf in ('5m', '15m', '1h', '4h') and is_bullish:
            try:
                tr_sigs = compute_trend_rider_signals(candles, pair, tf, btc_bullish=is_bullish)
                for ts in tr_sigs:
                    if ts.get('confidence', 0) < MIN_CONFIDENCE: continue
                    tr_key = f"tr_{pair}_{tf}_{ts['candleTime'] // (6*3600)}"
                    if tr_key in last_signal: continue
                    last_signal[tr_key] = ts['candleTime']
                    tf_s = {'5m':300,'15m':900,'1h':3600,'4h':14400}.get(tf, 900)
                    if time.time() - ts['candleTime'] > 2 * tf_s: continue
                    ts['candles'] = candles[-60:]
                    setup_lbl = f"TREND_RIDER_{ts['indicators'].get('setup_type','')}"
                    _save_pre_ml(ts, strategy=setup_lbl, ml_threshold=0.55, candles=candles[-60:])
                    _, ml_score_tr, _ = is_signal_approved(ts)
                    ts['ml_score'] = round(ml_score_tr, 3)
                    ts['indicators']['ml_score'] = round(ml_score_tr, 3)
                    # 5m is ML advisory — no training data yet, hard gate would block everything
                    # 15m/1h/4h use hard gate 0.55-0.80 (retrained Dec 19, clean separation)
                    if tf == '5m':
                        ts['ml_passed'] = 1
                        if ml_score_tr < 0.44:
                            log.info(f"[ML ADVISORY] TR 5m {pair} score={ml_score_tr:.3f} — advisory pass (no 5m training data yet)")
                    else:
                        ts['ml_passed'] = 1 if (0.55 <= ml_score_tr <= ML_UPPER_CAP) else 0
                        if not ts['ml_passed']:
                            log.info(f"[ML BLOCK] TREND RIDER {pair} {tf} score={ml_score_tr:.3f} outside [0.55,{ML_UPPER_CAP}] — blocked")
                            continue
                    _gate_save(ts, pair, tf, setup_lbl)
                    _notify_bot(ts)
                    _alert_signal(ts, pair, tf)
                    log.info(
                        f"[TREND RIDER] LONG {pair} {tf} | "
                        f"{ts['indicators'].get('setup_type','?')} | "
                        f"conf={ts['confidence']}% {ts['tier']} | "
                        f"Entry:${ts['entry']:,.6g} | R:R 1:{ts['riskReward']}"
                    )
            except Exception as etr:
                log.debug(f"Trend Rider error {pair} {tf}: {etr}")

        # ── Gold (XAUUSDT) — dedicated Gold strategy ─────────────────────────
        # Only fires on XAUUSDT, 4h timeframe.
        # Gold-specific: no BTC gate, 2×ATR SL, EMA200 confirmation.
        # Backtest Dec 2026: 2W/0L = 100% WR (small sample, accumulating live data).
        # Session gate: 12:00-16:00 UTC (NY open) or 01:00-03:00 UTC (Asia open).
        if pair == 'XAUUSDT' and tf == '4h':
            try:
                gold_sigs = compute_gold_signals(candles)
                for gs in gold_sigs:
                    if gs.get('confidence', 0) < MIN_CONFIDENCE: continue
                    gold_key = f"gold_{pair}_{gs['candleTime'] // 14400}"
                    if gold_key in last_signal: continue
                    last_signal[gold_key] = gs['candleTime']
                    if time.time() - gs['candleTime'] > 14400: continue
                    _save_pre_ml(gs, strategy=f'GOLD_{gs["indicators"].get("setup_type","EMA")}',
                                 ml_threshold=0.0, candles=candles[-60:])
                    _, ml_score_g, _ = is_signal_approved(gs)
                    gs['ml_score'] = round(ml_score_g, 3)
                    gs['indicators']['ml_score'] = round(ml_score_g, 3)
                    gs['ml_passed'] = 1   # ML advisory — not enough Gold data yet
                    _gate_save(gs, pair, tf, f'GOLD_{gs["indicators"].get("setup_type","EMA")}')
                    _notify_bot(gs)
                    _alert_signal(gs, pair, tf)
                    log.info(
                        f"[GOLD] {gs['type']} {pair} 4h | "
                        f"{gs['indicators'].get('setup_type','?')} | "
                        f"conf={gs['confidence']}% {gs['tier']} | "
                        f"Entry:${gs['entry']:,.2f} | SL:${gs['stopLoss']:,.2f} | "
                        f"TP:${gs['takeProfit']:,.2f} | R:R 1:{gs['riskReward']} | "
                        f"ATR=${gs['indicators'].get('atr_4h',0):.2f} (2×ATR SL)"
                    )
            except Exception as egold:
                log.debug(f"Gold strategy error {pair} {tf}: {egold}")

        # ── FVG Fill — 1h SHORT only ─────────────────────────────────────────
        # 4h DISABLED — raw FVG on 4h runs 41% WR; the scanner below only runs on 1h.
        # LONG DISABLED — live replay Dec 2026: 24-28% WR, −31R combined over 141 candidates.
        # SHORT fires freely (bearish FVG fills work in any regime)
        if tf == '1h':
            try:
                fvg_sigs = compute_fvg_signals(candles, pair, tf)
                for fs in fvg_sigs:
                    if fs.get('confidence', 0) < MIN_CONFIDENCE: continue

                    ind_fs = fs.get('indicators', {})
                    fs_type = fs.get('type', 'LONG')

                    # ── Gate 1: confidence ≥70 (replay-verified Dec 2026) ────
                    # Old DB rows said 77; live replay showed conf-70 signals perform
                    if fs.get('confidence', 0) < 70:
                        log.debug(f"[FVG CONF] {pair} conf={fs.get('confidence')}% < 70 — blocked")
                        _save_blocked(fs, 0.0, 0.0, 'FVG_FILL', candles=candles[-60:])
                        continue

                    # ── Gate 0: FVG LONG disabled — live replay Dec 2026 ────
                    # 141 replay candidates: 24-28% WR, -31R combined. SHORT only.
                    if fs_type == 'LONG':
                        log.debug(f"[FVG LONG OFF] {pair} — FVG LONG disabled (28% WR on live replay)")
                        _save_blocked(fs, 0.0, 0.0, 'FVG_FILL_LONG_OFF')
                        continue

                    # ── Gate 2: RSI < 55 for LONG entries ───────────────────
                    # Data: FVG LONG losses avg RSI 50.8, wins avg RSI 46
                    # RSI > 55 = price already recovered too far, no edge
                    if fs_type == 'LONG':
                        rsi_fs = float(ind_fs.get('rsi') or 0)
                        if rsi_fs > 55:
                            log.debug(f"[FVG RSI] {pair} RSI={rsi_fs:.1f} > 55 — blocked")
                            _save_blocked(fs, 0.0, 0.0, 'FVG_FILL', candles=candles[-60:])
                            continue

                    # ── Gate 3: fvg_size_atr ≤ 2.5 ──────────────────────────
                    # Data: losses avg 2.23 ATR, wins avg 1.69 ATR
                    # Gap > 2.5 = too wide, unstable, price can whipsaw inside
                    fvg_sz = float(ind_fs.get('fvg_size_atr') or 0)
                    if fvg_sz > 2.5:
                        log.debug(f"[FVG SIZE] {pair} fvg_size={fvg_sz:.2f} > 2.5 ATR — blocked")
                        _save_blocked(fs, 0.0, 0.0, 'FVG_FILL', candles=candles[-60:])

                    # ── Gate 4: ADX < 20 (ranging market) ───────────────────
                    # Data: WIN avg ADX=0 (ranging), LOSS avg ADX=21.4 (trending)
                    # FVG fills work in ranges — in a trending market gap never fills
                    adx_fs = float(ind_fs.get('adx') or 0)
                    if adx_fs > 20:
                        log.debug(f"[FVG ADX] {pair} ADX={adx_fs:.1f} > 20 — trending, FVG fill unreliable")
                        _save_blocked(fs, 0.0, 0.0, 'FVG_FILL', candles=candles[-60:])
                        continue

                    # ── Gate 5: vol_ratio >= 0.3 ────────────────────────────
                    # Data: ETHFIUSDT loss had vol_ratio=0.0 — zero volume fills are traps
                    vol_fs = float(ind_fs.get('vol_ratio') or 0)
                    if vol_fs < 0.3 and vol_fs != 0.0:
                        log.debug(f"[FVG VOL] {pair} vol_ratio={vol_fs:.2f} < 0.3 — no conviction")
                        _save_blocked(fs, 0.0, 0.0, 'FVG_FILL', candles=candles[-60:])
                        continue
                        continue

                    # ── Gate 4: BTC 4h momentum — block LONG if BTC dropping ─
                    # Data: Dec 10 BTC −2.1% → 7 FVG LONGs all hit SL
                    # Block new FVG LONGs when BTC 4h candle < −1.5%
                    if fs_type == 'LONG':
                        try:
                            btc_4h = candle_store.get('BTCUSDT_4h', [])
                            if len(btc_4h) >= 2:
                                btc_chg = (btc_4h[-1]['close'] - btc_4h[-2]['close']) / btc_4h[-2]['close'] * 100
                                if btc_chg <= -1.5:
                                    log.debug(f"[FVG BTC] {pair} BTC 4h={btc_chg:.2f}% — blocking FVG LONG")
                                    _save_blocked(fs, 0.0, 0.0, 'FVG_FILL', candles=candles[-60:])
                                    continue
                        except Exception:
                            pass

                    # ── Gate 5: block LONG FVG in BEAR regime ───────────────
                    if fs_type == 'LONG' and not _btc_trend_cache.get('bullish', True):
                        log.debug(f"[FVG SKIP] LONG {pair} — BTC BEAR mode, FVG LONGs blocked")
                        _save_blocked(fs, 0.0, 0.44, 'FVG_FILL', candles=candles[-60:])
                        continue

                    # Dedup: once per 4h window per pair
                    fvg_key = f"fvg_{pair}_{tf}_{fs['candleTime'] // 14400}"
                    if fvg_key in last_signal: continue
                    last_signal[fvg_key] = fs['candleTime']
                    # Stale guard
                    if time.time() - fs['candleTime'] > 1 * 3600: continue
                    fs['candles'] = candles[-60:] if len(candles) >= 20 else []
                    _save_pre_ml(fs, strategy='FVG_FILL', ml_threshold=0.55, candles=candles[-60:])
                    _, ml_score_fvg, _ = is_signal_approved(fs)
                    fs['ml_score'] = round(ml_score_fvg, 3)
                    fs['indicators']['ml_score'] = round(ml_score_fvg, 3)
                    # ML hard band 0.55-0.80 — only remaining hard ML gate in the engine
                    fs['ml_passed'] = 1 if (0.55 <= ml_score_fvg <= ML_UPPER_CAP) else 0
                    if not (0.55 <= ml_score_fvg <= ML_UPPER_CAP):
                        log.debug(f"[ML BLOCK] FVG {pair} score={ml_score_fvg:.3f} outside band 0.55-{ML_UPPER_CAP}")
                        _save_blocked(fs, ml_score_fvg, 0.55, 'FVG_FILL', candles=candles[-60:])
                        continue
                    _gate_save(fs, pair, tf, 'FVG_FILL')
                    # Update ml_score + ml_passed in DB (save_signal doesn't do this yet)
                    try:
                        import sqlite3 as _sq3
                        from pathlib import Path as _P
                        _c = _sq3.connect(str(_P(__file__).parent/'signals.db'))
                        _c.execute("UPDATE signals SET ml_score=?, ml_passed=? WHERE id=?",
                                   (round(ml_score_fvg,4), 1 if (0.55 <= ml_score_fvg <= ML_UPPER_CAP) else 0, fs['id']))
                        _c.commit(); _c.close()
                    except Exception: pass
                    _notify_bot(fs)
                    _alert_signal(fs, pair, tf)
                    log.info(
                        f"[FVG] {fs['type']} {pair} {tf} | "
                        f"fvg={fs['indicators']['fvg_top']:.6g}-{fs['indicators']['fvg_bot']:.6g} | "
                        f"fill={fs['indicators']['fill_depth_pct']:.0f}% | "
                        f"size={fs['indicators']['fvg_size_atr']:.1f}×ATR | "
                        f"conf={fs['confidence']}% {fs['tier']} | "
                        f"Entry:${fs['entry']:,.4f} | R:R 1:{fs['riskReward']}"
                    )
            except Exception as efvg:
                log.debug(f"FVG error {pair} {tf}: {efvg}")

        # ── MTF SHORT — 4h bear trend + 1h EMA21 bounce entry ────────────────
        # DISABLED on 1h — live backtest Dec 2026: 160 signals, 1.3% WR, −$256.95
        # Root cause: fires SHORT on 1h pullbacks inside a bull market → gets squeezed
        # Re-enable only after full strategy rewrite with BTC BEAR regime gate
        if False and tf == '1h':  # ← DISABLED
            try:
                candles_4h = candle_store.get(f"{pair}_4h", [])
                if len(candles_4h) >= 60:
                    mtf_sigs = compute_mtf_short_signals(candles, candles_4h, pair)
                    for ms in mtf_sigs:
                        conf = ms.get('confidence', 0)
                        if conf < MIN_CONFIDENCE: continue
                        # Block ≥95% — 3-month backtest: WR collapses to 11-17% above 95
                        if conf >= 95:
                            log.debug(f"[CONF BLOCK] MTF SHORT {pair} conf={conf}% ≥95 — blocked")
                            continue
                        # Dedup: once per 4h window
                        four_h   = ms['candleTime'] // (4 * 3600)
                        mtf_key  = f"mtf_{pair}_{four_h}"
                        if mtf_key in last_signal: continue
                        last_signal[mtf_key] = ms['candleTime']
                        # Stale guard: max 1 candle period (1h signal)
                        if time.time() - ms['candleTime'] > 1 * 3600: continue
                        # ML score
                        _save_pre_ml(ms, strategy='MTF_SHORT', ml_threshold=0.44, candles=candles[-60:])
                        _, ml_score_m, _ = is_signal_approved(ms)
                        ms['ml_score'] = round(ml_score_m, 3)
                        ms['indicators']['ml_score'] = round(ml_score_m, 3)
                        if ml_score_m < 0.44:
                            log.debug(f"[ML BLOCK] MTF SHORT {pair} score={ml_score_m:.3f}")
                            _save_blocked(ms, ml_score_m, 0.44, 'MTF_SHORT', candles=candles[-60:])
                            continue
                        save_signal(ms)
                        _notify_bot(ms)
                        _alert_signal(ms, pair, tf)
                        log.info(
                            f"[MTF SHORT] {pair} 1h|4h | "
                            f"RSI1h:{ms['indicators']['rsi_1h']:.0f} "
                            f"RSI4h:{ms['indicators']['rsi_4h_val']:.0f} "
                            f"ADX:{ms['indicators']['adx_4h']:.0f} | "
                            f"Conf:{ms['confidence']}% {ms['tier']} | "
                            f"Entry:${ms['entry']:,.4f} | R:R 1:{ms['riskReward']}"
                        )
            except Exception as emtf:
                log.debug(f"MTF short error {pair} {tf}: {emtf}")

        # ── Breakout LONG (1h) — resistance break + volume ────────────────────
        # Backtest: 52.0% WR, +0.387R EV (RSI 55-70, vol≥2.5×, body≥2%)
        # Fires on 1h close — no ML filter
        if tf == '1h':
            try:
                bk1h = check_breakout_long(candles, pair, '1h')
                if bk1h:
                    # Dedup: once per 2h window
                    bk_key = f"bk1h_{pair}_{bk1h['candleTime'] // 7200}"
                    if bk_key not in last_signal:
                        last_signal[bk_key] = bk1h['candleTime']
                        # Stale guard: max 1 candle period (1h)
                        if time.time() - bk1h['candleTime'] <= 3600:
                            _save_pre_ml(bk1h, strategy='BREAKOUT_1H', ml_threshold=0.0, candles=candles[-60:])
                            _gate_save(bk1h, pair, '1h', 'BREAKOUT_1H')
                            _notify_bot(bk1h)
                            _alert_signal(bk1h, pair, '1h')
                            log.info(
                                f"[BK LONG] {pair} 1h | "
                                f"brk={bk1h['indicators']['breakout_pct']:+.2f}% | "
                                f"vol={bk1h['indicators']['vol_mult']:.1f}× | "
                                f"RSI={bk1h['indicators']['rsi']:.0f} | "
                                f"conf={bk1h['confidence']}% {bk1h['tier']} | "
                                f"Entry:${bk1h['entry']:,.4f} | R:R 1:{bk1h['riskReward']}"
                            )
            except Exception as ebk:
                log.debug(f"Breakout long 1h error {pair} {tf}: {ebk}")

        # ── VWAP Rejection — DISABLED: untested live, 0W/1L, needs proper backtest
        if False and tf in ('1h', '4h'):
            try:
                vwap_sigs = compute_vwap_rejection_signals(
                    candles, pair, tf, btc_trend_cache=_btc_trend_cache
                )
                for vs in vwap_sigs:
                    if vs.get('confidence', 0) < MIN_CONFIDENCE: continue
                    vwap_key = f"vwap_{pair}_{tf}_{vs['candleTime'] // 14400}"
                    if vwap_key in last_signal: continue
                    last_signal[vwap_key] = vs['candleTime']
                    stale_secs = 3600 if tf == '1h' else 14400
                    if time.time() - vs['candleTime'] > stale_secs: continue
                    _save_pre_ml(vs, strategy='VWAP_REJECTION', ml_threshold=0.0, candles=candles[-60:])
                    save_signal(vs)
                    _notify_bot(vs)
                    _alert_signal(vs, pair, tf)
                    log.info(
                        f"[VWAP REJ] {vs['type']} {pair} {tf} | "
                        f"spike={vs['indicators']['spike_pct']:.1f}% | "
                        f"vol={vs['indicators']['vol_ratio']:.1f}× | "
                        f"RSI={vs['indicators']['rsi']:.0f} | "
                        f"ADX={vs['indicators']['adx']:.0f} | "
                        f"conf={vs['confidence']}% {vs['tier']} | "
                        f"Entry:${vs['entry']:,.4f} | R:R 1:{vs['riskReward']}"
                    )
            except Exception as evwap:
                log.debug(f"VWAP rejection error {pair} {tf}: {evwap}")

        # ── RSI Divergence — DISABLED: untested live, needs proper backtest
        if False and tf == '4h':
            try:
                div_sigs = compute_rsi_divergence_signals(
                    candles, pair, tf, btc_trend_cache=_btc_trend_cache
                )
                for ds in div_sigs:
                    if ds.get('confidence', 0) < MIN_CONFIDENCE: continue
                    div_key = f"div_{pair}_{tf}_{ds['candleTime'] // 14400}"
                    if div_key in last_signal: continue
                    last_signal[div_key] = ds['candleTime']
                    if time.time() - ds['candleTime'] > 14400: continue
                    _save_pre_ml(ds, strategy='RSI_DIVERGENCE', ml_threshold=0.0, candles=candles[-60:])
                    save_signal(ds)
                    _notify_bot(ds)
                    _alert_signal(ds, pair, tf)
                    log.info(
                        f"[RSI DIV] {ds['type']} {pair} {tf} | "
                        f"rsiDiff={ds['indicators']['rsi_diff']:.1f}pt | "
                        f"priceDiff={ds['indicators']['price_diff']:.1f}% | "
                        f"span={ds['indicators']['span_bars']}bars | "
                        f"ADX={ds['indicators']['adx']:.0f} | "
                        f"conf={ds['confidence']}% {ds['tier']} | "
                        f"Entry:${ds['entry']:,.4f} | R:R 1:{ds['riskReward']}"
                    )
            except Exception as ediv:
                log.debug(f"RSI divergence error {pair} {tf}: {ediv}")

        # ── EMA Crossover — DISABLED: 0W/3L live, fires late in trends, needs rework
        if False and tf == '4h':
            try:
                xo_sigs = compute_ema_crossover_signals(
                    candles, pair, tf, btc_trend_cache=_btc_trend_cache
                )
                for xs in xo_sigs:
                    if xs.get('confidence', 0) < MIN_CONFIDENCE: continue
                    xo_key = f"xo_{pair}_{tf}_{xs['candleTime'] // 14400}"
                    if xo_key in last_signal: continue
                    last_signal[xo_key] = xs['candleTime']
                    if time.time() - xs['candleTime'] > 14400: continue
                    _save_pre_ml(xs, strategy='EMA_CROSSOVER', ml_threshold=0.0, candles=candles[-60:])
                    save_signal(xs)
                    _notify_bot(xs)
                    _alert_signal(xs, pair, tf)
                    log.info(
                        f"[EMA XO] {xs['type']} {pair} {tf} | "
                        f"EMA9={xs['indicators']['ema9']:.6g} "
                        f"EMA21={xs['indicators']['ema21']:.6g} "
                        f"EMA50={xs['indicators']['ema50']:.6g} | "
                        f"vol={xs['indicators']['vol_ratio']:.1f}× | "
                        f"ADX={xs['indicators']['adx']:.0f} | "
                        f"conf={xs['confidence']}% {xs['tier']} | "
                        f"Entry:${xs['entry']:,.4f} | R:R 1:{xs['riskReward']}"
                    )
            except Exception as exo:
                log.debug(f"EMA crossover error {pair} {tf}: {exo}")

        # ── Liquidity Grab — DISABLED: untested live, needs proper backtest
        if False and tf == '4h':
            try:
                liq_sigs = compute_liquidity_grab_signals(
                    candles, pair, tf, btc_trend_cache=_btc_trend_cache
                )
                for ls in liq_sigs:
                    if ls.get('confidence', 0) < MIN_CONFIDENCE: continue
                    liq_key = f"liq_{pair}_{tf}_{ls['candleTime'] // 14400}"
                    if liq_key in last_signal: continue
                    last_signal[liq_key] = ls['candleTime']
                    if time.time() - ls['candleTime'] > 14400: continue
                    _save_pre_ml(ls, strategy='LIQUIDITY_GRAB', ml_threshold=0.0, candles=candles[-60:])
                    save_signal(ls)
                    _notify_bot(ls)
                    _alert_signal(ls, pair, tf)
                    log.info(
                        f"[LIQ GRAB] {ls['type']} {pair} {tf} | "
                        f"sweep={ls['indicators']['sweep_pct']:.1f}% | "
                        f"wick={ls['indicators']['wick_size_pct']:.1f}% | "
                        f"vol={ls['indicators']['vol_ratio']:.1f}× | "
                        f"RSI={ls['indicators']['rsi']:.0f} | "
                        f"conf={ls['confidence']}% {ls['tier']} | "
                        f"Entry:${ls['entry']:,.4f} | R:R 1:{ls['riskReward']}"
                    )
            except Exception as eliq:
                log.debug(f"Liquidity grab error {pair} {tf}: {eliq}")

    except Exception as e:
        log.error(f"Analysis error {pair} {tf}: {e}")

# ── Binance WebSocket ─────────────────────────────────────────────────────────

async def binance_websocket():
    """
    Binance WebSocket — splits into multiple connections of MAX_STREAMS each.
    Binance rejects URLs with >200 streams (HTTP 414 Too Long).
    We spawn one connection per chunk and run them all concurrently.

    Improvements over v1:
      • Exponential backoff on reconnect (10s → 20s → 40s → max 120s)
      • Longer ping_timeout (20s) — Binance sometimes slow to pong
      • Missed-candle recovery via REST on reconnect — fetches last 3 candles
        to fill any gap caused by the outage
      • Per-chunk failure counter logged for visibility
    """
    import websockets

    MAX_STREAMS = 180   # stay well under Binance's 200-stream limit per connection

    async def _fetch_missed_candles(session, pair: str, tf: str):
        """Fetch last 3 candles via REST to fill any gap from WS outage."""
        try:
            url = f"{BINANCE_REST}/klines?symbol={pair}&interval={TF_TO_BINANCE[tf]}&limit=3"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=6)) as r:
                if r.status != 200:
                    return
                data = await r.json()
            for c in data:
                candle = {
                    'time':   int(c[0]) // 1000,
                    'open':   float(c[1]),
                    'high':   float(c[2]),
                    'low':    float(c[3]),
                    'close':  float(c[4]),
                    'volume': float(c[5]),
                }
                is_new = update_candle(pair, tf, candle)
                if is_new:
                    asyncio.create_task(run_analysis(pair, tf))
        except Exception:
            pass

    async def _connect_chunk(stream_list: list, chunk_idx: int):
        """Maintain a single WebSocket connection for a slice of streams."""
        fail_count   = 0
        last_msg_time = [time.time()]  # mutable container for closure sharing with health checker

        while True:
            url = "wss://stream.binance.com:9443/stream?streams=" + "/".join(stream_list)
            backoff = min(10 * (2 ** min(fail_count, 4)), 120)  # 10→20→40→80→120s max

            try:
                log.info(f"WebSocket chunk-{chunk_idx} connecting: {len(stream_list)} streams")
                async with websockets.connect(
                    url,
                    ping_interval=20,     # send ping every 20s
                    ping_timeout=20,      # wait up to 20s for pong (was 10s — too short)
                    close_timeout=10,
                    max_size=10 * 1024 * 1024,
                    open_timeout=30,      # connection timeout
                ) as ws:
                    log.info(f"WebSocket chunk-{chunk_idx} connected ✓")
                    fail_count  = 0       # reset on successful connect
                    last_msg_time[0] = time.time()

                    # On reconnect: fetch missed candles for all pairs in this chunk
                    if fail_count == 0:
                        # Extract unique pair/tf combos from this chunk's streams
                        missed_pairs = set()
                        for stream in stream_list:
                            # format: btcusdt@kline_4h
                            parts = stream.split('@kline_')
                            if len(parts) == 2:
                                sym = parts[0].upper()
                                tf  = next((t for t, b in TF_TO_BINANCE.items() if b == parts[1] and t in TIMEFRAMES), None)
                                if tf:
                                    missed_pairs.add((sym, tf))
                        if missed_pairs:
                            async with aiohttp.ClientSession() as session:
                                tasks_rc = [_fetch_missed_candles(session, p, t) for p, t in missed_pairs]
                                await asyncio.gather(*tasks_rc, return_exceptions=True)

                    # Health checker: detects stall if no message for 30 min.
                    # Accepts the live ws connection so it can close it on stall
                    # (raising inside a Task would be silently dropped and never
                    #  interrupt the outer async-for loop).
                    async def _chunk_health_checker(ws_conn):
                        min_period_secs = 900  # 15m is the shortest TF we subscribe to
                        stall_threshold = 2 * min_period_secs  # 30 minutes without a message = stalled
                        while True:
                            await asyncio.sleep(300)  # check every 5 minutes
                            idle_secs = time.time() - last_msg_time[0]
                            if idle_secs > stall_threshold:
                                log.warning(
                                    f"[WS Health] chunk-{chunk_idx} stalled: no message for "
                                    f"{idle_secs/60:.1f}min — closing connection to force reconnect"
                                )
                                await ws_conn.close()  # ends the async-for loop; outer except handles reconnect
                                return
                            else:
                                log.debug(f"[WS Health] chunk-{chunk_idx} alive: last msg {idle_secs:.0f}s ago")

                    health_task = asyncio.create_task(_chunk_health_checker(ws))
                    try:
                        async for message in ws:
                            last_msg_time[0] = time.time()
                            try:
                                msg  = json.loads(message)
                                k    = msg['data']['k']
                                pair     = k['s']
                                interval = k['i']
                                tf = next((t for t, b in TF_TO_BINANCE.items()
                                           if b == interval and t in TIMEFRAMES), None)
                                if not tf:
                                    continue

                                candle = {
                                    'time':   int(k['t']) // 1000,
                                    'open':   float(k['o']),
                                    'high':   float(k['h']),
                                    'low':    float(k['l']),
                                    'close':  float(k['c']),
                                    'volume': float(k['v']),
                                }
                                is_new = update_candle(pair, tf, candle)

                                if k['x'] or is_new:
                                    asyncio.create_task(run_analysis(pair, tf))
                                    if k['x']:
                                        realtime_ema200_check(pair, tf)
                                        # ── BTC macro gate for LONG strategies ──────────────
                                        # Volume Spike and Breakout LONG are blocked when BTC
                                        # is in confirmed BEAR/CRASH mode. These are momentum
                                        # LONG strategies — altcoin pumps have no sustained bid
                                        # during a BTC waterfall. Root-cause: 10 consecutive
                                        # losses all fired into the Dec 3–5 BTC $60K→$42K crash.
                                        # SHORT strategies (PDH/PDL) remain ungated.
                                        _btc_regime  = _btc_trend_cache.get('regime', 'UNKNOWN')
                                        _btc_bull    = _btc_trend_cache.get('bullish', True)
                                        _long_allowed = _btc_bull or _btc_regime not in ('BEAR', 'CRASH', 'UNKNOWN')

                                        # ── Volume Spike LONG — fires on 15m AND 5m close ──
                                        # 5m fires 3× faster — catches spikes before the 15m candle closes
                                        # Backtest: 66.7% WR, +0.907% EV (body≥2.5%, vol≥7×)
                                        # 5m disabled — live data shows 0% WR on 5m (too noisy, no follow-through)
                                        # 15m: 83.3% WR ✅  5m: 0% WR ❌
                                        if tf in ('15m',):
                                            try:
                                                if _long_allowed:
                                                    _candles = candle_store.get(f"{pair}_{tf}", [])
                                                    spike = check_volume_spike(_candles, pair, tf)
                                                    if spike and not _btc_crash_active():
                                                        # ── ML gate (v3: now includes vol spike) ──
                                                        _save_pre_ml(spike, strategy='VOLUME_SPIKE_PUMP', ml_threshold=_ML_THRESH_SPIKE, candles=_candles[-60:])
                                                        _, _ml_sp, _ = is_signal_approved(spike)
                                                        spike['ml_score'] = round(_ml_sp, 3)
                                                        spike['indicators']['ml_score'] = round(_ml_sp, 3)
                                                        # Vol Spike: ML lower bound 0.70, NO upper cap
                                                        # v4 backtest: avg WIN score=0.90, all 24 signals
                                                        # would be blocked by 0.75 upper cap — exempt it
                                                        _ML_THRESH_SPIKE = 0.70
                                                        spike['ml_passed'] = 1
                                                        if _ml_sp < _ML_THRESH_SPIKE:
                                                            log.info(
                                                                f"[ML ADVISORY] VOL SPIKE {pair} {tf} "
                                                                f"score={_ml_sp:.3f} < {_ML_THRESH_SPIKE} — advisory pass"
                                                            )
                                                        _gate_save(spike, pair, tf, 'VOLUME_SPIKE_PUMP')
                                                        _notify_bot(spike)
                                                        _alert_signal(spike, pair, tf)
                                                        log.info(
                                                            f"[VOL SPIKE] LONG {pair} {tf} | "
                                                            f"body={spike['indicators']['body_pct']:+.1f}% | "
                                                            f"vol={spike['indicators']['vol_mult']:.1f}× | "
                                                            f"ML={_ml_sp:.3f} | "
                                                            f"conf={spike['confidence']}% | "
                                                            f"entry=${spike['entry']:.4g} "
                                                            f"TP=${spike['takeProfit']:.4g} "
                                                            f"SL=${spike['stopLoss']:.4g}"
                                                        )
                                                else:
                                                    log.debug(
                                                        f"[VOL SPIKE SKIP] {pair} {tf} — BTC regime={_btc_regime} "
                                                        f"(LONG spikes blocked in BEAR/CRASH market)"
                                                    )
                                            except Exception as _se:
                                                log.debug(f"Vol spike error {pair}: {_se}")

                                        # ── Volume Spike DUMP SHORT — fires in BEAR market on 15m/5m close ──
                                        # Mirror of PUMP: strong red candles with 7×+ volume in bear regime
                                        # VOLUME_SPIKE_DUMP — DISABLED
                                        # Live data: 0% WR (0W/3L) on 5m/15m — dead cat bounce in bull market
                                        # Re-enable only after confirmed BTC BEAR + 4h/6h timeframe rewrite
                                        if False and tf in ('15m', '5m') and not _long_allowed:
                                            try:
                                                _dump_candles = candle_store.get(f"{pair}_{tf}", [])
                                                dump = check_volume_dump(_dump_candles, pair, tf)
                                                if dump:
                                                    _save_pre_ml(dump, strategy='VOLUME_SPIKE_DUMP', ml_threshold=_ML_THRESH_DUMP, candles=_dump_candles[-60:])
                                                    _, _ml_dump, _ = is_signal_approved(dump)
                                                    dump['ml_score'] = round(_ml_dump, 3)
                                                    dump['indicators']['ml_score'] = round(_ml_dump, 3)
                                                    _ML_THRESH_DUMP = 0.65
                                                    dump['ml_passed'] = 1 if _ml_dump >= _ML_THRESH_DUMP else 0
                                                    if _ml_dump < _ML_THRESH_DUMP:
                                                        log.debug(
                                                            f"[ML BLOCK] VOL DUMP {pair} {tf} "
                                                            f"score={_ml_dump:.3f} < {_ML_THRESH_DUMP}"
                                                        )
                                                        _save_blocked(dump, _ml_dump, _ML_THRESH_DUMP, 'VOLUME_SPIKE_DUMP', candles=_dump_candles[-60:])
                                                    else:
                                                        save_signal(dump)
                                                        _notify_bot(dump)
                                                        _alert_signal(dump, pair, tf)
                                                        log.info(
                                                            f"[VOL DUMP] SHORT {pair} {tf} | "
                                                            f"body={dump['indicators']['body_pct']:+.1f}% | "
                                                            f"vol={dump['indicators']['vol_mult']:.1f}× | "
                                                            f"ML={_ml_dump:.3f} | "
                                                            f"conf={dump['confidence']}% | "
                                                            f"entry=${dump['entry']:.4g} "
                                                            f"TP=${dump['takeProfit']:.4g} "
                                                            f"SL=${dump['stopLoss']:.4g}"
                                                        )
                                            except Exception as _de:
                                                log.debug(f"Vol dump error {pair}: {_de}")
                                        if tf == '15m':
                                            try:
                                                if _long_allowed:
                                                    _bk_candles = candle_store.get(f"{pair}_15m", [])
                                                    bk = check_breakout_long(_bk_candles, pair, '15m')
                                                    if bk:
                                                        _save_pre_ml(bk, strategy='BREAKOUT_LONG', ml_threshold=_ML_THRESH_BK, candles=_bk_candles[-60:])
                                                        if _btc_crash_active():
                                                            _save_blocked(bk, 0.0, 0.0, 'BREAKOUT_LONG', candles=_bk_candles[-60:])
                                                        else:
                                                            _, _ml_bk, _ = is_signal_approved(bk)
                                                        bk['ml_score'] = round(_ml_bk, 3)
                                                        bk['indicators']['ml_score'] = round(_ml_bk, 3)
                                                        _ML_THRESH_BK = 0.65
                                                        bk['ml_passed'] = 1
                                                        if _ml_bk < _ML_THRESH_BK:
                                                            log.info(
                                                                f"[ML ADVISORY] BK LONG {pair} "
                                                                f"score={_ml_bk:.3f} < {_ML_THRESH_BK} — advisory pass"
                                                            )
                                                        _gate_save(bk, pair, '15m', 'BREAKOUT_LONG')
                                                        _notify_bot(bk)
                                                        _alert_signal(bk, pair, '15m')
                                                        log.info(
                                                            f"[BK LONG] {pair} 15m | "
                                                            f"brk={bk['indicators']['breakout_pct']:+.2f}% | "
                                                            f"vol={bk['indicators']['vol_mult']:.1f}× | "
                                                            f"RSI={bk['indicators']['rsi']:.0f} | "
                                                            f"ML={_ml_bk:.3f} | "
                                                            f"conf={bk['confidence']}% | "
                                                            f"entry=${bk['entry']:.4g} "
                                                            f"TP=${bk['takeProfit']:.4g} "
                                                            f"SL=${bk['stopLoss']:.4g}"
                                                        )
                                                else:
                                                    log.debug(
                                                        f"[BK LONG SKIP] {pair} — BTC regime={_btc_regime} "
                                                        f"(LONG breakouts blocked in BEAR/CRASH market)"
                                                    )
                                            except Exception as _bke:
                                                log.debug(f"Breakout long 15m error {pair}: {_bke}")

                                        # ── PDH/PDL Rejection — 15m AND 5m
                                        # SHORT: fired when price reaches previous session high
                                        # Backtest: SHORT WR=50.0% / EV=+0.281R (zone=0.3% body≥1.5%)
                                        # Gate: SHORT blocked when BTC is in strong bounce
                                        # (bounce = BTC recovering in bullish regime — alts break above PSH instead of rejecting)
                                        if tf in ('15m', '5m'):
                                            try:
                                                _c_tf  = candle_store.get(f"{pair}_{tf}", [])
                                                _c4h   = candle_store.get(f"{pair}_4h", [])
                                                pdh_sig = check_pdh_pdl(_c_tf, _c4h, pair)
                                                if pdh_sig:
                                                    # Gate PDH/PDL SHORT: block during BTC strong bounce
                                                    # In a BTC recovery, PSH levels get broken, not rejected
                                                    _pdh_type = pdh_sig.get('type', '')
                                                    _btc_regime_pdh = _btc_trend_cache.get('regime', 'UNKNOWN')
                                                    _btc_bull_pdh   = _btc_trend_cache.get('bullish', False)
                                                    _short_blocked = (
                                                        _pdh_type == 'SHORT' and
                                                        _btc_bull_pdh and
                                                        _btc_regime_pdh in ('TRENDING_BULL', 'WEAK_BULL')
                                                    )
                                                    if _short_blocked:
                                                        log.debug(
                                                            f"[PDH/PDL SKIP] SHORT {pair} — BTC regime={_btc_regime_pdh} "
                                                            f"(SHORT blocked during BTC bull — PSH levels tend to break, not reject)"
                                                        )
                                                    else:
                                                        _save_pre_ml(pdh_sig, strategy='PDH_PDL_REJECTION', ml_threshold=_ML_THRESH_PDH, candles=_c_tf[-60:])
                                                        _, _ml_pdh, _ = is_signal_approved(pdh_sig)
                                                        pdh_sig['ml_score'] = round(_ml_pdh, 3)
                                                        pdh_sig['indicators']['ml_score'] = round(_ml_pdh, 3)
                                                        _ML_THRESH_PDH = 0.65
                                                        pdh_sig['ml_passed'] = 1
                                                        if _ml_pdh < _ML_THRESH_PDH:
                                                            log.info(
                                                                f"[ML ADVISORY] PDH/PDL {pair} {tf} "
                                                                f"score={_ml_pdh:.3f} < {_ML_THRESH_PDH} — advisory pass"
                                                            )
                                                        _gate_save(pdh_sig, pair, tf, 'PDH_PDL_REJECTION')
                                                        _notify_bot(pdh_sig)
                                                        _alert_signal(pdh_sig, pair, tf)
                                                        log.info(
                                                            f"[PDH/PDL] {pdh_sig['type']} {pair} {tf} | "
                                                            f"level=${pdh_sig['indicators']['level_price']:.6g} "
                                                            f"({pdh_sig['indicators']['level_label']}) | "
                                                            f"dist={pdh_sig['indicators']['dist_to_level']:+.2f}% | "
                                                            f"body={pdh_sig['indicators']['body_pct']:.1f}% | "
                                                            f"ML={_ml_pdh:.3f} | "
                                                            f"conf={pdh_sig['confidence']}% | "
                                                            f"entry=${pdh_sig['entry']:.4g} "
                                                            f"TP=${pdh_sig['takeProfit']:.4g} "
                                                            f"SL=${pdh_sig['stopLoss']:.4g}"
                                                        )
                                            except Exception as _pdhe:
                                                log.debug(f"PDH/PDL error {pair}: {_pdhe}")

                            except Exception as e:
                                log.debug(f"WS chunk-{chunk_idx} message error: {e}")
                    finally:
                        health_task.cancel()
                        try:
                            await health_task
                        except (asyncio.CancelledError, Exception):
                            pass

            except Exception as e:
                fail_count += 1
                log.error(f"WebSocket chunk-{chunk_idx} error (#{fail_count}): {e} — reconnecting in {backoff}s")
                await asyncio.sleep(backoff)

    while True:
        if not PAIRS:
            await asyncio.sleep(5)
            continue

        # Build full stream list
        all_streams = [
            f"{p.lower()}@kline_{TF_TO_BINANCE[tf]}"
            for p in PAIRS for tf in TIMEFRAMES
        ]

        # Split into chunks of MAX_STREAMS
        chunks = [all_streams[i:i + MAX_STREAMS]
                  for i in range(0, len(all_streams), MAX_STREAMS)]

        log.info(f"WebSocket: {len(PAIRS)} pairs × {len(TIMEFRAMES)} TFs = "
                 f"{len(all_streams)} streams → {len(chunks)} connections")

        # Run all chunks concurrently — if PAIRS changes (15-min rescan),
        # cancel tasks and rebuild
        tasks = [
            asyncio.create_task(_connect_chunk(chunk, i))
            for i, chunk in enumerate(chunks)
        ]

        # Wait until PAIRS changes, then cancel and rebuild
        snapshot = list(PAIRS)
        while PAIRS == snapshot:
            await asyncio.sleep(30)

        log.info("WebSocket: PAIRS changed — rebuilding connections")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(2)   # brief pause before reconnect

# ── Outcome Checker (Trailing Stop) ──────────────────────────────────────────

async def check_outcomes():
    """
    Every 5 minutes: walk pending signals against latest candles and
    resolve WIN / LOSS / EXPIRED using trailing stop logic.

      • Trailing activates once price moves +TRAIL_ACTIVATE_R × SL-dist above entry
      • Trailing SL trails TRAIL_DISTANCE_R × SL-dist below the running peak
      • Expired after 30 days
    """
    while True:
        await asyncio.sleep(300)
        pending = get_pending_signals()
        if not pending:
            continue

        now_ms = int(time.time() * 1000)

        for row in pending:
            # Expire signals > 30 days old
            if now_ms - row['timestamp'] > 30 * 24 * 3600 * 1000:
                update_signal_outcome(row['id'], 'EXPIRED', 0.0, 0.0)
                continue

            # ── Stale position sweeper: expire if open > 48h with no trail ───
            # A signal 48h old that hasn't resolved means price is stuck in
            # no-man's-land — capital is tied up with no edge. Expire it cleanly.
            # Exception: if trail was activated (TP already cleared), let it run.
            age_h = (now_ms - row['timestamp']) / 3600000
            if age_h > 48:
                log.info(f"[STALE] {row['pair']} {row['timeframe']} open {age_h:.0f}h — expiring")
                update_signal_outcome(row['id'], 'EXPIRED', 0.0, 0.0)
                continue

            key     = f"{row['pair']}_{row['timeframe']}"
            candles = candle_store.get(key, []) or []

            entry      = row['entry']
            tp         = row['take_profit']
            sl_orig    = row['stop_loss']
            sl_dist    = abs(entry - sl_orig)
            is_long    = row['type'] == 'LONG'

            # ── Use signal FIRE TIME as entry_time, not candle_time ───────────
            # candle_time = when the trigger candle OPENED (e.g. 20:15 for 15m).
            # That candle closes at 20:30, signal fires at 20:30:02.
            # The very next candle starts at 20:30:00 — exactly when signal fired.
            # Using candle_time (20:15) would allow that next candle immediately,
            # and its high/low can be above TP within seconds (gap-open).
            # Using signal fire time (20:30:02) skips the first partial candle
            # that was already open when we entered, ensuring we only evaluate
            # candles that opened AFTER the signal was actually emitted.
            entry_time = row['timestamp'] / 1000.0   # ms → seconds

            if sl_dist == 0:
                continue

            # Trailing parameters — use stored values if present, else defaults
            # Trail now activates at TP (not before) — step-up trail engine then
            # locks profit in 0.5R increments as price continues beyond TP.
            trail_activate = row.get('trail_activate') or (entry + TRAIL_ACTIVATE_R * sl_dist)
            trail_gap      = row.get('trail_distance') or (TRAIL_DISTANCE_R * sl_dist)

            trailing_active  = False
            trailing_sl      = sl_orig
            peak             = entry
            resolved         = False
            tp_already_hit   = False      # True once price clears TP
            last_step_logged = -1         # track which step-up was last Telegrammed

            # Step-up trail steps (from trail_engine.py):
            # Once TP is hit, SL steps up every 0.5R beyond TP to lock profit
            # and send Telegram alerts so you always know where the trade stands.
            from trail_engine import STEP_UP_TRAIL

            # ── Candle walk (primary path: in-memory candle_store) ────────────
            # Walks all candles that opened after signal fire time, applying
            # step-up trailing-stop logic after TP is cleared.
            def _walk(cs):
                nonlocal trailing_active, trailing_sl, peak, resolved
                nonlocal tp_already_hit, last_step_logged
                for c in cs:
                    if c['time'] <= entry_time:
                        continue

                    # Update peak
                    if is_long and c['high'] > peak:
                        peak = c['high']
                    elif not is_long and c['low'] < peak:
                        peak = c['low']

                    # ── Phase 1: Step-up trail — strategy-specific activation ──
                    # 4h/1h strategies: activate at +0.8R (confirmed +7-10R moves)
                    # 15m Vol Spike: activate at +1.0R (avoids premature exit on retracement)
                    # Once active: steps lock profit every 0.5R, runs to 20R+
                    if not tp_already_hit:
                        # Candle-close SL check
                        sl_hit = (c['close'] <= sl_orig) if is_long else (c['close'] >= sl_orig)
                        if sl_hit:
                            rr = -1.0
                            tf_secs_cd = {'1h':3600,'4h':14400,'6h':21600}.get(row['timeframe'], 14400)
                            last_signal[f"cooldown_{row['pair']}_{row['timeframe']}"] = \
                                time.time() + 2 * tf_secs_cd
                            log.info(f"[OUTCOME] LOSS {row['pair']} {row['type']} R:{rr} (SL confirmed on candle close)")
                            update_signal_outcome(row['id'], 'LOSS', sl_orig, rr)
                            resolved = True; break

                        # Strategy-specific activation threshold
                        try:
                            _ind = json.loads(row.get('indicators','{}')) if isinstance(row.get('indicators'),str) else {}
                            _strat = _ind.get('setup_type') or _ind.get('strategy','')
                        except Exception:
                            _strat = ''
                        # 15m Vol Spike retraces heavily → need +1.0R before trail locks in
                        _trail_thresh = 1.0 if (row['timeframe']=='15m' and 'VOLUME_SPIKE' in _strat.upper()) else 0.8

                        cur_r = ((peak-entry)/sl_dist if is_long else (entry-peak)/sl_dist)
                        if cur_r >= _trail_thresh:
                            tp_already_hit  = True
                            trailing_active = True
                            trailing_sl     = sl_orig
                            log.info(f"[TRAIL] {row['pair']} +{_trail_thresh}R reached — step-up trail active (runs unlimited)")
                            try:
                                from tg_sender import send_telegram as _tg
                                import json as _j
                                _cfg = _j.load(open('bot_config.json'))
                                if _cfg['telegram'].get('enabled', True):
                                    _tg(
                                        f"🎯 <b>Trail Activated +{_trail_thresh}R</b>\n"
                                        f"📌 {row['pair']} {row['type']} | {row['timeframe']}\n"
                                        f"🛡 Breakeven locked — SL at entry\n"
                                        f"🚀 Step-up trail running — no fixed TP cap\n"
                                        f"📊 #{row['id'][:8]}"
                                    )
                            except Exception as _te:
                                log.debug(f"[TRAIL] alert failed: {_te}")

                    # ── Phase 2: after TP — step-up trail ────────────────────
                    if tp_already_hit and trailing_active:
                        # Current profit in R
                        cur_profit_r = ((peak - entry) / sl_dist) if is_long \
                                       else ((entry - peak) / sl_dist)

                        # Apply all step-up steps that have been reached
                        new_step_idx = -1
                        for step_i, (thresh_r, lock_r) in enumerate(STEP_UP_TRAIL):
                            if cur_profit_r >= thresh_r:
                                new_tsl = (entry + lock_r * sl_dist) if is_long \
                                          else (entry - lock_r * sl_dist)
                                if is_long and new_tsl > trailing_sl:
                                    trailing_sl = new_tsl
                                    new_step_idx = step_i
                                elif not is_long and new_tsl < trailing_sl:
                                    trailing_sl = new_tsl
                                    new_step_idx = step_i

                        # Telegram alert when a NEW step is reached
                        if new_step_idx > last_step_logged:
                            last_step_logged = new_step_idx
                            thresh_r, lock_r = STEP_UP_TRAIL[new_step_idx]
                            locked_usd = lock_r * sl_dist * (10 * 10 / entry) if entry > 0 else 0
                            # Telegram step-up alert
                            try:
                                from tg_sender import send_telegram as _tg
                                import json as _j
                                _cfg = _j.load(open('bot_config.json'))
                                if _cfg['telegram'].get('enabled', True):
                                    step_emoji = ["1️⃣","2️⃣","3️⃣","4️⃣","5️⃣","6️⃣","7️⃣","8️⃣"][min(new_step_idx,7)]
                                    lock_emoji = "🔒" if lock_r > 0 else "⚖️"
                                    locked_usd = lock_r * sl_dist * (10 * 10 / entry) if entry > 0 else 0
                                    _tg(
                                        f"{step_emoji} <b>Trail Step-Up — {row['pair']}</b>\n"
                                        f"📌 {row['type']} | {row['timeframe']}\n"
                                        f"📈 Peak profit: <b>+{cur_profit_r:.2f}R</b>\n"
                                        f"{lock_emoji} SL locked at: <b>+{lock_r:.1f}R</b> "
                                        f"= <code>${trailing_sl:.6g}</code>\n"
                                        f"{'💵 Locked ~$' + f'{locked_usd:.2f}' if lock_r > 0 else '⚖️ At breakeven'}\n"
                                        f"🎯 Next step at +{STEP_UP_TRAIL[min(new_step_idx+1,len(STEP_UP_TRAIL)-1)][0]:.1f}R"
                                    )
                                log.info(f"[TRAIL] {row['pair']} step-up → SL locked at +{lock_r}R "
                                         f"(${trailing_sl:.6g}), peak +{cur_profit_r:.2f}R")
                            except Exception as _te:
                                log.debug(f"[TRAIL] Telegram step alert failed: {_te}")

                        # Check if trail SL is hit
                        effective_sl = (max(trailing_sl, sl_orig) if is_long
                                        else min(trailing_sl, sl_orig))
                        trail_hit = (c['low'] <= effective_sl) if is_long \
                                    else (c['high'] >= effective_sl)

                        if trail_hit:
                            rr = round(abs(effective_sl - entry) / sl_dist, 2)
                            status = 'WIN' if effective_sl > entry else 'LOSS'
                            rr_signed = rr if status == 'WIN' else -1.0
                            update_signal_outcome(row['id'], status, effective_sl, rr_signed)
                            log.info(f"[OUTCOME] {status} {row['pair']} {row['type']} "
                                     f"R:{rr_signed:.2f} (trail exit @ ${effective_sl:.6g})")
                            # Final Telegram: trade closed
                            try:
                                from tg_sender import send_telegram as _tg
                                import json as _j
                                _cfg = _j.load(open('bot_config.json'))
                                if _cfg['telegram'].get('enabled', True):
                                    close_emoji = "🏆" if rr > 1.5 else ("✅" if status == 'WIN' else "❌")
                                    _tg(
                                        f"{close_emoji} <b>Trail Closed — {row['pair']}</b>\n"
                                        f"📌 {row['type']} | {row['timeframe']} | {status}\n"
                                        f"💰 Exit: <code>${effective_sl:.6g}</code>\n"
                                        f"📊 R achieved: <b>{rr_signed:+.2f}R</b>\n"
                                        f"📈 Peak was: <code>${peak:.6g}</code> (+{cur_profit_r:.2f}R)"
                                    )
                            except Exception as _te:
                                log.debug(f"[TRAIL] Telegram close alert failed: {_te}")
                            resolved = True; break

            # Primary walk against in-memory candles
            _walk(candles)

            # ── Binance klines recovery (fallback) ───────────────────────────
            # candle_store is in-memory and gets wiped on restart. If the
            # local walk couldn't cover recent price action (candles missing
            # or stale) and the signal is > 1h old, fetch klines from
            # Binance since the signal fire time and walk those with the
            # exact same TP/SL trail logic. As a last resort, do a
            # point-in-time live price check against TP/SL.
            tf_secs_map = {'15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '6h': 21600}
            tf_s        = tf_secs_map.get(row['timeframe'], 3600)
            latest_walked = max((c['time'] for c in candles
                                 if c['time'] > entry_time), default=0)
            candles_current = (latest_walked > 0 and
                               (now_ms / 1000.0 - latest_walked) < 3 * tf_s)

            if (not resolved
                    and (now_ms / 1000.0 - entry_time) > 3600
                    and not candles_current):
                try:
                    # Explicit ThreadedResolver: the default AsyncResolver
                    # (aiodns/c-ares) cannot resolve DNS on this host, which
                    # would silently break every recovery fetch.
                    _conn = aiohttp.TCPConnector(resolver=ThreadedResolver())
                    async with aiohttp.ClientSession(connector=_conn) as sess:
                        kurl = (f"https://api.binance.com/api/v3/klines?symbol={row['pair']}"
                                f"&interval={row['timeframe']}"
                                f"&startTime={int(row['timestamp'])}&limit=200")
                        async with sess.get(kurl,
                                            timeout=aiohttp.ClientTimeout(total=25)) as resp:
                            if resp.status == 200:
                                kdata = await resp.json()
                                kcandles = [{'time': int(c[0]) // 1000,
                                             'high': float(c[2]),
                                             'low':  float(c[3]),
                                             'close': float(c[4])} for c in kdata]
                                # The time-based skip inside _walk drops the
                                # entry candle (open at/before signal fire
                                # time), so pass all recovered klines
                                _walk(kcandles)
                                log.info(f"[OUTCOME-RECOVERY] {row['pair']} {row['timeframe']} "
                                         f"walked {len(kcandles)} Binance klines "
                                         f"(resolved={resolved})")

                        if not resolved:
                            # Last resort: point-in-time live price check
                            purl = f"https://api.binance.com/api/v3/ticker/price?symbol={row['pair']}"
                            async with sess.get(purl,
                                                timeout=aiohttp.ClientTimeout(total=10)) as presp:
                                if presp.status == 200:
                                    price = float((await presp.json())['price'])
                                    if (is_long and price >= tp) or \
                                       (not is_long and price <= tp):
                                        rr = round(abs(tp - entry) / sl_dist, 2)
                                        update_signal_outcome(row['id'], 'WIN', tp, rr)
                                        log.info(f"[OUTCOME] WIN  {row['pair']} {row['type']} "
                                                 f"R:{rr} (recovery live price ≥ TP)")
                                        resolved = True
                                    elif (is_long and price <= sl_orig) or \
                                         (not is_long and price >= sl_orig):
                                        tf_secs_cd = {'1h':3600,'4h':14400,'6h':21600}.get(
                                            row['timeframe'], 14400)
                                        last_signal[f"cooldown_{row['pair']}_{row['timeframe']}"] = \
                                            time.time() + 2 * tf_secs_cd
                                        update_signal_outcome(row['id'], 'LOSS', sl_orig, -1.0)
                                        log.info(f"[OUTCOME] LOSS {row['pair']} {row['type']} "
                                                 f"R:-1.0 (recovery live price ≤ SL)")
                                        resolved = True
                except Exception as ke:
                    log.warning(f"Klines recovery failed for {row['pair']}: {ke!r}")

            # If trail was active at end of candle history with SL above entry → lock as WIN
            if not resolved and tp_already_hit and trailing_sl > entry and is_long:
                rr = round(abs(trailing_sl - entry) / sl_dist, 2)
                update_signal_outcome(row['id'], 'WIN', trailing_sl, rr)
                log.info(f"[OUTCOME] WIN  {row['pair']} {row['type']} R:{rr} (trail locked at expiry)")
            elif not resolved and tp_already_hit and trailing_sl < entry and not is_long:
                rr = round(abs(entry - trailing_sl) / sl_dist, 2)
                update_signal_outcome(row['id'], 'WIN', trailing_sl, rr)
                log.info(f"[OUTCOME] WIN  {row['pair']} {row['type']} R:{rr} (trail locked at expiry)")

# ── Periodic Candle Cache Save ────────────────────────────────────────────────

async def periodic_candle_cache_save():
    """
    Save candle_store → SQLite candle_cache every 15 minutes.

    Why 15 min:
      - Short enough that a crash/restart loses at most 15 min of candles
      - Long enough to not thrash the DB
      - Aligns with periodic_pair_screening() so cache is always current

    On a 10-day offline restart: last save was ≤15 min before shutdown,
    so gap = 10 days + ≤15 min → smart_bootstrap() handles this correctly.
    """
    from db import save_candle_cache as _save_cache

    # First save: wait 5 min so bootstrap fully completes before writing
    await asyncio.sleep(5 * 60)

    SAVE_INTERVAL = 15 * 60   # every 15 minutes thereafter

    while True:
        try:
            if candle_store:
                saved = _save_cache(candle_store)
                log.debug(f"[CandleCache] 💾 Saved {saved} streams to DB")
        except Exception as e:
            log.warning(f"[CandleCache] Save failed: {e}")
        await asyncio.sleep(SAVE_INTERVAL)


# ── Memory Pressure Guard ─────────────────────────────────────────────────────

async def memory_pressure_guard():
    """
    Monitor RSS memory every 60s.
    >800MB: trim candle_store to 300 candles per series.
    >850MB: trim to 200 candles per series.
    Prevents OOM kill (systemd MemoryMax=850M).
    """
    import resource as _resource
    TRIM_THRESHOLD_1 = 1600 * 1024 * 1024  # 1.6 GB — start trimming (MemoryMax=2G)
    TRIM_THRESHOLD_2 = 1800 * 1024 * 1024  # 1.8 GB — aggressive trim
    CANDLES_TRIM_1   = 500   # keep more candles — we have headroom now
    CANDLES_TRIM_2   = 300
    while True:
        await asyncio.sleep(60)
        try:
            rss = _resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss * 1024  # Linux: KB → bytes
            rss_mb = rss / 1024 / 1024
            if rss > TRIM_THRESHOLD_2:
                keep = CANDLES_TRIM_2
                level = 'CRITICAL'
            elif rss > TRIM_THRESHOLD_1:
                keep = CANDLES_TRIM_1
                level = 'WARNING'
            else:
                if rss_mb > 700:
                    log.debug(f"[MemGuard] RSS={rss_mb:.0f}MB — OK")
                continue
            keys = list(candle_store.keys())
            trimmed = 0
            for k in keys:
                if len(candle_store.get(k, [])) > keep:
                    candle_store[k] = candle_store[k][-keep:]
                    trimmed += 1
            log.warning(
                f"[MemGuard] {level}: RSS={rss_mb:.0f}MB — trimmed {trimmed} series "
                f"to last {keep} candles to prevent OOM kill"
            )
        except Exception as _mge:
            log.debug(f"[MemGuard] Error: {_mge!r}")


# ── Periodic EMA200 Re-Screen ─────────────────────────────────────────────────

# ── Periodic EMA200 Re-Screen ─────────────────────────────────────────────────

async def periodic_pair_screening():
    """
    15-MINUTE FUTURES UNIVERSE SCANNER
    ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    Every 15 minutes:
    1. Re-fetches live Binance Futures universe (all active USDT perps)
    2. EMA200-screens them — only keeps pairs above EMA200 with rising slope
    3. Updates PAIRS live — adds newly qualifying, removes fallen ones
    Only futures-listed pairs are ever monitored.
    """
    SCAN_INTERVAL = 15 * 60  # 15 minutes

    while True:
        await asyncio.sleep(SCAN_INTERVAL)
        log.info(f"[Scanner] 🔍 15-min futures universe scan...")
        t0 = time.time()

        try:
            async with aiohttp.ClientSession() as session:

                # Step 1: refresh futures universe
                new_universe = await fetch_futures_universe(session)
                if new_universe:
                    global _futures_universe
                    _futures_universe = new_universe
                else:
                    new_universe = _futures_universe or PROFITABLE_PAIRS[:]

                # Step 2: EMA200 screen in batches of 10 (regime-aware)
                is_bear_scan = not _btc_trend_cache.get('bullish', True)
                new_qualified: List[str] = []
                for bi in range(0, len(new_universe), 10):
                    batch = new_universe[bi:bi+10]
                    coros = [_fetch_raw(session, p, '1h', 250) for p in batch]
                    results = await asyncio.gather(*coros, return_exceptions=True)
                    for pair, candles in zip(batch, results):
                        if isinstance(candles, list) and len(candles) >= 205:
                            closes = np.array([c['close'] for c in candles], dtype=np.float64)
                            e200   = talib.EMA(closes, timeperiod=200)
                            if not np.isnan(e200[-1]) and e200[-1] > 0:
                                e20   = e200[-21] if len(e200) > 21 else e200[0]
                                slope = (e200[-1] - e20) / e20 * 100 if not np.isnan(e20) and e20 > 0 else 0
                                if is_bear_scan:
                                    # BEAR: keep pairs below or near EMA200 (short candidates)
                                    # Only exclude pairs far above EMA200 (not yet in downtrend)
                                    if closes[-1] <= e200[-1] * 1.10:
                                        new_qualified.append(pair)
                                else:
                                    # BULL: keep pairs above EMA200 with non-collapsing slope
                                    if closes[-1] >= e200[-1] * 0.98 and slope >= -0.5:
                                        new_qualified.append(pair)
                    await asyncio.sleep(0.05)

                # Step 3: update PAIRS
                global PAIRS
                old_set = set(PAIRS)
                new_set = set(new_qualified)
                removed = old_set - new_set
                added   = new_set - old_set

                # ── Crash guard: never wipe to 0 pairs ───────────────────────
                # During a market crash ALL coins cross below EMA200 and 0 qualify.
                # Setting PAIRS=[] would silence the engine. Keep current pairs
                # (or fall back to cached DB pairs) rather than going dark.
                if len(new_qualified) == 0:
                    log.warning(
                        f"[Scanner] ⚠️  0 pairs qualified — market crash or DNS down. "
                        f"Keeping existing {len(PAIRS)} pairs active."
                    )
                    # Keep existing PAIRS — do not update old_set/added/removed for log
                    added   = set()
                    removed = set()

                else:
                    # ── Mass-removal guard: if >30% of current pairs would be removed
                    # in one cycle, trigger a full rescan instead of accepting the removal.
                    if len(PAIRS) > 0:
                        removal_pct = (len(old_set - new_set)) / len(old_set)
                        if removal_pct > 0.30 and len(new_qualified) < 50:
                            log.warning(
                                f"[Scanner] ⚠️  MASS REMOVAL GUARD: {removal_pct*100:.0f}% of pairs would be removed "
                                f"({len(old_set)} → {len(new_qualified)}). Keeping current PAIRS and scheduling rescan."
                            )
                            # Keep existing pairs — the market is in a crash/correction.
                            # The next 15-min cycle will retry with updated BTC trend.
                            # Switch to SHORT-only mode if BTC dropped >8% in 4h (crash mode)
                            try:
                                btc_candles_4h = candle_store.get('BTCUSDT_4h', [])
                                if len(btc_candles_4h) >= 2:
                                    btc_now  = btc_candles_4h[-1]['close']
                                    # find candle ~4h ago (up to 4 candles back)
                                    btc_prev = btc_candles_4h[-5]['close'] if len(btc_candles_4h) >= 5 else btc_candles_4h[0]['close']
                                    btc_4h_drop = (btc_now - btc_prev) / btc_prev * 100
                                    if btc_4h_drop <= -8.0:
                                        log.warning(
                                            f"[Scanner] 🔴 MARKET CRASH MODE: BTC dropped {btc_4h_drop:.1f}% in 4h — "
                                            f"switching to SHORT-only mode"
                                        )
                                        _btc_trend_cache['bullish']  = False
                                        _btc_trend_cache['regime']   = 'BEAR'
                                        _btc_trend_cache['reason']   = (
                                            f"CRASH MODE: BTC {btc_4h_drop:.1f}% in 4h — auto-set to BEAR"
                                        )
                                # Keep at least current PAIRS; fallback to cached DB pairs if empty
                                if not PAIRS:
                                    cached_crash = list({k.rsplit('_',1)[0] for k in candle_store if '_' in k})
                                    cached_crash = [p for p in cached_crash
                                                    if not any(s in p for s in ['USDC','TUSD','BUSD','USD1','FDUSD','DAI'])]
                                    if cached_crash:
                                        PAIRS = cached_crash[:350]
                                        log.warning(f"[Scanner] CRASH fallback: set {len(PAIRS)} pairs from candle_store")
                            except Exception as _cmge:
                                log.debug(f"[Scanner] Crash mode detection failed: {_cmge!r}")

                            # Step 4 still runs for newly added pairs (there may be some)
                            added   = new_set - old_set
                            removed = set()  # guard blocked removals
                        else:
                            PAIRS   = new_qualified
                            removed = old_set - new_set
                            added   = new_set - old_set

                elapsed = round(time.time() - t0, 1)
                log.info(
                    f"[Scanner] ✅ {elapsed}s | Futures:{len(new_universe)} "
                    f"Qualified:{len(new_qualified)} Active:{len(PAIRS)} "
                    f"+{len(added)}added -{len(removed)}removed"
                )
                if added:   log.info(f"[Scanner] ➕ {sorted(added)}")
                if removed: log.info(f"[Scanner] ➖ {sorted(removed)}")

                # Step 4: bootstrap newly added pairs
                if added:
                    for pair in sorted(added):
                        for tf in TIMEFRAMES:
                            lim = {'15m':900,'30m':560,'1h':500,'4h':262,'6h':248}.get(tf, 400)
                            candles = await _fetch_raw(session, pair, tf, lim)
                            if candles:
                                candle_store[f"{pair}_{tf}"] = candles

        except Exception as e:
            log.error(f"[Scanner] Error: {e}")


def realtime_ema200_check(pair: str, tf: str):
    """
    Called after every new candle lands for an active pair.
    Regime-aware: in bull market, adds pairs rising above EMA200, removes pairs falling below.
    In bear market, adds pairs falling below EMA200, removes pairs rising far above.
    Uses existing candle_store data — no extra HTTP call needed.
    """
    global PAIRS

    candles = candle_store.get(f"{pair}_{tf}", [])
    if len(candles) < 205:
        return

    import numpy as np
    import talib as _talib

    closes  = np.array([c['close'] for c in candles], dtype=np.float64)
    ema200  = _talib.EMA(closes, timeperiod=200)
    last_close = closes[-1]
    last_e200  = ema200[-1]

    if np.isnan(last_e200) or last_e200 <= 0:
        return

    pct = (last_close - last_e200) / last_e200 * 100
    is_bear_rt = not _btc_trend_cache.get('bullish', True)

    if is_bear_rt:
        # ── BEAR: remove pairs that rose far above EMA200 (no longer bear candidate) ──
        if pair in PAIRS and last_close > last_e200 * 1.10:
            PAIRS = [p for p in PAIRS if p != pair]
            log.warning(
                f"[Screener] ⚠️  REAL-TIME REMOVE: {pair} rose too far above EMA200 "
                f"({pct:+.1f}%) in bear mode — stopped monitoring"
            )
            return

        # ── BEAR: add candidate pairs that are below EMA200 ─────────────────────
        if pair not in PAIRS and pair in _futures_universe and last_close < last_e200 * 0.98:
            PAIRS.append(pair)
            log.info(
                f"[Screener] ✅ REAL-TIME ADD: {pair} below EMA200 "
                f"({pct:+.1f}%) in bear mode — now monitoring"
            )
    else:
        # ── BULL: remove pairs that dropped more than 2.5% below EMA200 ────────
        if pair in PAIRS and last_close < last_e200 * 0.975:
            # ── Pair-removal cooldown: 8h minimum between removals of same pair ──
            # Prevents flapping when price oscillates around EMA200.
            _now_rt = time.time()
            if _pair_removal_time.get(pair, 0) > _now_rt - 2 * 14400:  # 2 × 4h candle period = 8h cooldown
                log.debug(f"[Screener] SKIP remove {pair} — removal cooldown active")
                return
            _pair_removal_time[pair] = _now_rt
            # ── Crash guard: never drop below 50 active pairs ─────────────────
            # During a flash crash, all coins briefly cross below EMA200.
            # Removing everything leaves the engine blind — keep a minimum floor.
            if len(PAIRS) <= 50:
                log.debug(f"[Screener] SKIP remove {pair} — already at minimum floor ({len(PAIRS)} pairs)")
                return
            PAIRS = [p for p in PAIRS if p != pair]
            log.warning(
                f"[Screener] ⚠️  REAL-TIME REMOVE: {pair} crossed below EMA200 "
                f"({pct:+.1f}%) — stopped monitoring immediately"
            )
            return

        # ── BULL: add candidate pair crossed above EMA200 ──────────────────────
        if pair not in PAIRS and pair in _futures_universe and last_close > last_e200 * 1.005:
            e200_20ago = ema200[-21] if len(ema200) > 21 else ema200[0]
            if not np.isnan(e200_20ago) and e200_20ago > 0:
                slope = (last_e200 - e200_20ago) / e200_20ago * 100
                if slope >= -0.5:   # not declining
                    PAIRS.append(pair)
                    log.info(
                        f"[Screener] ✅ REAL-TIME ADD: {pair} rose above EMA200 "
                        f"({pct:+.1f}%, slope {slope:+.2f}%) — now monitoring"
                    )

# ── Startup ───────────────────────────────────────────────────────────────────

# Track bootstrap state so /health can report it
bootstrap_state = {"done": False, "streams": 0}

# Tracks restart count per task name: {name: [(restart_time, ...), ...]}
_task_restart_log: Dict[str, list] = {}

async def supervised_task(name: str, coro_fn, *args):
    """
    Wraps a long-running coroutine in a supervisor that catches all exceptions,
    logs full tracebacks, restarts with backoff, and alerts on excessive restarts.
    Backoff: 5s, 15s, 30s max.
    Alert threshold: >10 restarts in 1 hour → log CRITICAL.
    """
    import traceback
    backoff_seq = [5, 15, 30]
    restart_count = 0
    while True:
        try:
            await coro_fn(*args)
            # If coroutine returns normally (should never happen for infinite loops)
            log.warning(f"[Supervisor] Task '{name}' exited normally — restarting in 5s")
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            log.info(f"[Supervisor] Task '{name}' cancelled — not restarting")
            raise
        except Exception:
            restart_count += 1
            backoff = backoff_seq[min(restart_count - 1, len(backoff_seq) - 1)]
            tb = traceback.format_exc()
            log.error(
                f"[Supervisor] Task '{name}' crashed (restart #{restart_count}) — "
                f"restarting in {backoff}s\n{tb}"
            )
            # Track restart times for rate-of-failure alerting
            now_sv = time.time()
            _task_restart_log.setdefault(name, []).append(now_sv)
            # Keep only last hour
            _task_restart_log[name] = [t for t in _task_restart_log[name] if now_sv - t < 3600]
            if len(_task_restart_log[name]) > 10:
                log.critical(
                    f"[Supervisor] 🚨 CRITICAL: Task '{name}' has restarted "
                    f"{len(_task_restart_log[name])} times in the last hour — "
                    f"possible permanent failure. Manual inspection required."
                )
            await asyncio.sleep(backoff)

@app.on_event("startup")
async def startup():
    """Start the server immediately — run heavy bootstrap in background task."""
    init_db()
    log.info("Database initialized")
    init_scorer()   # ML scorer: load saved model or start collecting data
    log.info(f"Engine v3 listening on http://localhost:8732 — bootstrap starting in background…")
    # Kick off bootstrap as a background task so HTTP server is ready instantly
    asyncio.create_task(_background_startup())

async def _background_startup():
    """EMA200 screen + bootstrap + websocket — all in background after server is live."""
    global PAIRS

    # ── Step 0: Load pairs from DB candle cache instantly — no network required ──
    try:
        import sqlite3 as _sq_startup
        _conn_s = _sq_startup.connect('/media/adveeha/ad2/extention/python-engine/signals.db')
        _rows_s = _conn_s.execute(
            "SELECT DISTINCT SUBSTR(key,1,LENGTH(key)-4) FROM candle_cache WHERE key LIKE '%_4h'"
        ).fetchall()
        _conn_s.close()
        _cached_startup_pairs = [
            r[0] for r in _rows_s
            if r[0] and not any(s in r[0] for s in ['USDC','TUSD','BUSD','USD1','FDUSD','DAI','PYUSD'])
        ]
        if _cached_startup_pairs:
            PAIRS = _cached_startup_pairs
            log.info(f"[Startup] Loaded {len(PAIRS)} pairs from DB candle cache instantly (offline-safe)")
    except Exception as _e_startup:
        log.warning(f"[Startup] DB cache pre-load failed: {_e_startup!r}")

    # ── Step 1: smart_bootstrap() starts immediately using DB-loaded pairs ───
    async def _run_bootstrap():
        try:
            await asyncio.wait_for(smart_bootstrap(), timeout=300)
        except asyncio.TimeoutError:
            log.warning("smart_bootstrap timed out — marking done with partial data")
        bootstrap_state["done"]    = True
        bootstrap_state["streams"] = len(candle_store)

    asyncio.create_task(_run_bootstrap())

    # ── Step 2: EMA200 screen runs in background, updates PAIRS when done ────
    async def _deferred_ema_screen():
        global PAIRS
        # First update BTC trend so regime-aware filtering works
        try:
            await update_btc_trend()
            log.info(f"Pre-screen BTC trend: {_btc_trend_cache.get('regime','?')} "
                     f"bullish={_btc_trend_cache.get('bullish','?')}")
        except Exception as e:
            log.warning(f"Pre-screen BTC trend update failed: {e}")

        try:
            async with aiohttp.ClientSession() as session:
                screened = await asyncio.wait_for(screen_pairs_by_ema200(session), timeout=120)
            if screened:
                PAIRS = screened
                log.info(f"[Startup] Deferred EMA200 screen complete — {len(PAIRS)} pairs active")
            else:
                log.warning("[Startup] EMA200 screen returned 0 pairs — keeping DB-cached pairs")
                if not PAIRS:
                    PAIRS = _futures_universe[:] or PROFITABLE_PAIRS[:]
        except (asyncio.TimeoutError, Exception) as e:
            log.warning(f"[Startup] EMA200 screen failed/timed out ({e}) — keeping DB-cached pairs")
            if not PAIRS:
                PAIRS = _futures_universe[:] or PROFITABLE_PAIRS[:]

    asyncio.create_task(_deferred_ema_screen())

    # ── Demo trading: init account + start position checker ──────────────────
    init_demo()
    asyncio.create_task(demo_position_checker())

    # ── Telegram bot ──────────────────────────────────────────────────────────
    try:
        from telegram_bot import init_telegram_bot
        init_telegram_bot(asyncio.get_event_loop())
    except Exception as e:
        log.warning(f"Telegram bot not started: {e}")

    _clear_spike_cooldowns()      # reset volume spike dedup on restart
    _clear_breakout_cooldowns()   # reset breakout LONG dedup on restart
    _clear_peak_cooldowns()       # reset peak reversal SHORT dedup on restart
    _clear_pdh_cooldowns()        # reset PDH/PDL rejection dedup on restart
    _clear_gold_cooldowns()       # reset Gold EMA dedup on restart
    _clear_tr_cooldowns()         # reset Trend Rider dedup on restart
    _clear_fvg_cooldowns()        # reset FVG fill dedup on restart
    _clear_vwap_cooldowns()       # reset VWAP rejection dedup on restart
    _clear_div_cooldowns()        # reset RSI divergence dedup on restart
    _clear_xo_cooldowns()         # reset EMA crossover dedup on restart
    _clear_liq_cooldowns()        # reset liquidity grab dedup on restart

    # ── Long-running tasks wrapped in supervisor for auto-restart ─────────────
    asyncio.create_task(supervised_task('binance_websocket',    binance_websocket))
    asyncio.create_task(supervised_task('check_outcomes',       check_outcomes))
    asyncio.create_task(supervised_task('periodic_pair_screening', periodic_pair_screening))
    asyncio.create_task(supervised_task('periodic_candle_cache_save', periodic_candle_cache_save))
    asyncio.create_task(supervised_task('memory_pressure_guard', memory_pressure_guard))

    log.info(f"Engine v3 started on http://localhost:8732 | "
             f"Pairs:{len(PAIRS)} | TFs:{TIMEFRAMES} | "
             f"MinConf:{MIN_CONFIDENCE}% | DEMO TRADING ($200, $10×5x)")

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8732,
        log_level="debug" if DEBUG else "info",
        reload=False,
    )
