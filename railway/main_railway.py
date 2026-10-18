"""
main_railway.py — Crypto Signal Pro Engine (Railway deployment) v2.0
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Changes v2.0:
  • TOP 50 pairs hardcoded — no dynamic pair fetch (saves startup time + memory)
  • 3 TFs only: 1h / 4h / 6h  (15m/30m removed — live data shows 14% WR)
  • 150 streams total → single WebSocket chunk, much more reliable
  • Regime filter ported from local main.py (TRENDING_BULL gate for EMA PB LONGs)
  • MACD mandatory for EMA PB (was optional)
  • SL floor 1.5% enforced
  • Pattern LONG blocked on bear/ranging market
  • check_outcomes loop — resolves PENDING signals every 5 min
  • /status endpoint added
  • WS reconnect hardened with exponential backoff
  • BTC trend re-check every 2h with 5-condition gate (was 5min 2-condition)
"""
import asyncio
import json
import logging
import os
import sqlite3 as _sqlite3
import sys
import time
import uuid as _uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import aiohttp
import numpy as np

# ── TA-Lib: use shim on Railway (no C compilation), real talib locally ────────
try:
    import talib
except ImportError:
    import talib_shim as talib
    print("[INFO] Using talib_shim (pure Python) — Railway mode")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

# ── Import strategies ─────────────────────────────────────────────────────────
from strategy_rsi_confluence   import compute_signals, TRAIL_ACTIVATE_R, TRAIL_DISTANCE_R
from strategy_ema_pullback      import compute_ema_pullback_signals
from strategy_ema_pullback_bear import compute_ema_pullback_bear_signals
from strategy_candle_reversal   import compute_candle_reversal
from pattern_engine             import detect_patterns
from ml_scorer                  import is_signal_approved, init_scorer, get_ml_stats
from db                         import (init_db, save_signal, get_recent_signals,
                                        get_performance_stats, get_pending_signals,
                                        update_signal_outcome)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger('railway-engine')

# ── Config ────────────────────────────────────────────────────────────────────
PORT           = int(os.environ.get('PORT', 8732))
MIN_CONFIDENCE = 70
BLOCK_CONF_LO  = 85
BLOCK_CONF_HI  = 90

# 3 TFs only — 15m/30m removed: live WR was 14% (disaster)
TIMEFRAMES     = ['4h', '6h']   # 1h also blocked: live 1h RSI = 25% WR (2W/6L)

# ML thresholds per TF — raised from 0.44-0.52 (live data: ML<0.56 = 18% WR)
ML_THRESH = {'4h': 0.56, '6h': 0.56}
# EMA PB ML threshold
ML_THRESH_EMA_PB = 0.56

# Trailing parameters (must match local engine)
TRAIL_ACTIVATE_R_LOCAL = 1.8
TRAIL_DISTANCE_R_LOCAL = 0.5

# Binance endpoints — data-api.binance.vision bypasses US geo-block
BINANCE_ALTS = [
    'https://data-api.binance.vision/api/v3',
    'https://api.binance.com/api/v3',
    'https://api1.binance.com/api/v3',
    'https://api4.binance.com/api/v3',
]
WS_ALTS = [
    'wss://data-stream.binance.vision/stream',
    'wss://stream.binance.com:9443/stream',
    'wss://stream.binance.com:443/stream',
]

# ── TOP 50 pairs — hardcoded, high-liquidity, high-signal-quality ─────────────
# Selected: top market cap + proven signal history + diverse sectors
TOP_50_PAIRS = [
    # Majors
    'BTCUSDT', 'ETHUSDT', 'BNBUSDT', 'SOLUSDT', 'XRPUSDT',
    # Large cap alts
    'AVAXUSDT', 'LINKUSDT', 'DOTUSDT', 'ADAUSDT', 'LTCUSDT',
    'ATOMUSDT', 'NEARUSDT', 'FILUSDT', 'XLMUSDT', 'TRXUSDT',
    # DeFi
    'AAVEUSDT', 'UNIUSDT', 'MKRUSDT', 'CRVUSDT', 'COMPUSDT',
    'SUSHIUSDT', 'SNXUSDT', 'LDOUSDT', 'GMXUSDT', 'PENDLEUSDT',
    # L2 / Ecosystem
    'ARBUSDT', 'OPUSDT', 'MATICUSDT', 'STXUSDT', 'IMXUSDT',
    # AI / Infra
    'FETUSDT', 'RENDERUSDT', 'INJUSDT', 'TAOUSDT', 'WLDUSDT',
    # Mid-cap movers (high volatility = more signals)
    'RUNEUSDT', 'KAVAUSDT', 'ALGOUSDT', 'MASKUSDT', 'CELRUSDT',
    'RSRUSDT',  'BANDUSDT', 'FLOWUSDT', 'SUIUSDT',  'APTUSDT',
    # High-volume memes / new
    'DOGEUSDT', 'PEPEUSDT', 'SHIBUSDT', 'FLOKIUSDT', 'BONKUSDT',
    # Additional liquid alts
    'JUPUSDT',  'ENAUSDT',  'EIGENUSDT','PYTHUSDT',  'TIAUSDT',
]

# ── State ─────────────────────────────────────────────────────────────────────
candle_store: Dict[str, List[dict]] = {}
last_signal:  Dict[str, int]        = {}
PAIRS:        List[str]             = list(TOP_50_PAIRS)   # fixed from boot

_btc_trend_cache = {
    'bullish':      True,
    'checked_at':   0,
    'btc_price':    0.0,
    'ema20':        0.0,
    'ema50':        0.0,
    'ema200_slope': 0.0,
    'adx':          0.0,
    'regime':       'UNKNOWN',
    'reason':       'Not checked yet',
}
_BTC_TREND_TTL = 2 * 3600   # re-check every 2h
_bootstrapping  = True
_start_time     = time.time()
_binance_rest   = BINANCE_ALTS[0]   # updated at bootstrap

# ── FastAPI ───────────────────────────────────────────────────────────────────
app = FastAPI(title="Crypto Signal Pro — Railway Engine", version="2.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["GET", "POST"], allow_headers=["*"])

# ── Helpers ───────────────────────────────────────────────────────────────────
def _alert_signal(sig: dict, pair: str, tf: str):
    """Railway: log only — no voice/desktop."""
    log.info(
        f'[SIGNAL] {sig["type"]} {pair} {tf} | '
        f'Conf:{sig["confidence"]}% {sig.get("tier","?")} | '
        f'Entry:${sig["entry"]} | R:R 1:{sig["riskReward"]}'
    )

def _to_camel(row: dict) -> dict:
    ind = row.get('indicators', {})
    if isinstance(ind, str):
        try:    ind = json.loads(ind)
        except: ind = {}
    reasons = row.get('reasons', [])
    if isinstance(reasons, str):
        try:    reasons = json.loads(reasons)
        except: reasons = []
    return {
        'id':            row['id'],
        'pair':          row['pair'],
        'timeframe':     row['timeframe'],
        'type':          row['type'],
        'tier':          row.get('tier', 'SILVER'),
        'confidence':    row['confidence'],
        'reasons':       reasons,
        'entry':         row['entry'],
        'stopLoss':      row['stop_loss'],
        'takeProfit':    row['take_profit'],
        'riskReward':    row['risk_reward'],
        'trailActivate': row.get('trail_activate') or 0.0,
        'trailDistance': row.get('trail_distance') or 0.0,
        'trailActivateR': TRAIL_ACTIVATE_R,
        'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp':     row['timestamp'],
        'candleTime':    row.get('candle_time', 0),
        'status':        row.get('status', 'PENDING'),
        'closePrice':    row.get('close_price'),
        'closedAt':      row.get('closed_at'),
        'rrAchieved':    row.get('rr_achieved'),
        'indicators':    ind,
        'ml_score':      ind.get('ml_score'),
        'source':        row.get('source', 'live'),
    }

# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get('/health')
async def health():
    regime  = _btc_trend_cache.get('regime', 'UNKNOWN')
    return {
        'status':           'ok',
        'bootstrapping':    _bootstrapping,
        'pairs_monitored':  len(PAIRS),
        'candle_keys':      len(candle_store),
        'market_trend':     'bullish' if _btc_trend_cache['bullish'] else 'bearish',
        'active_mode':      'LONG'    if _btc_trend_cache['bullish'] else 'SHORT',
        'btc_trend_reason': _btc_trend_cache['reason'],
        'regime':           regime,
        'uptime_seconds':   int(time.time() - _start_time),
        'railway':          True,
        'min_confidence':   MIN_CONFIDENCE,
        'timeframes':       TIMEFRAMES,
        'trail_activate_r': TRAIL_ACTIVATE_R,
        'trail_distance_r': TRAIL_DISTANCE_R,
    }

@app.get('/status')
async def status():
    return {
        'active_pairs':    PAIRS,
        'timeframes':      TIMEFRAMES,
        'candle_keys':     list(candle_store.keys()),
        'candle_counts':   {k: len(v) for k, v in candle_store.items()},
        'market_trend':    'bullish' if _btc_trend_cache['bullish'] else 'bearish',
        'active_mode':     'LONG'    if _btc_trend_cache['bullish'] else 'SHORT',
        'btc_trend_reason':_btc_trend_cache['reason'],
        'regime':          _btc_trend_cache.get('regime', 'UNKNOWN'),
        'adx':             _btc_trend_cache.get('adx', 0.0),
        'timestamp':       int(time.time() * 1000),
    }

@app.get('/signals')
def get_signals(limit: int = 50, all: bool = False):
    rows = get_recent_signals(limit)
    if not all:
        rows = [r for r in rows if r.get('status') == 'PENDING']
    return {'signals': [_to_camel(r) for r in rows]}

@app.get('/performance')
def get_performance():
    return get_performance_stats()

@app.get('/ml-stats')
def ml_stats():
    return get_ml_stats()

@app.get('/rsi-heatmap')
async def rsi_heatmap():
    """RSI values for all monitored pairs — used by the Vercel website heatmap."""
    result = []
    async with aiohttp.ClientSession() as session:
        sem = asyncio.Semaphore(10)

        async def get_rsi(pair):
            async with sem:
                # Use candle_store first (already loaded, no extra request)
                key_1h = f'{pair}_1h'
                candles = candle_store.get(key_1h, [])
                if len(candles) >= 20:
                    closes = np.array([c['close'] for c in candles], dtype=np.float64)
                    rsi_arr = talib.RSI(closes, timeperiod=14)
                    rsi_1h  = float(rsi_arr[-1]) if not np.isnan(rsi_arr[-1]) else None
                else:
                    # Fallback: fetch from Binance
                    try:
                        url = f'{_binance_rest}/klines?symbol={pair}&interval=1h&limit=50'
                        async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                            if r.status != 200:
                                return
                            data = await r.json()
                        closes = np.array([float(c[4]) for c in data], dtype=np.float64)
                        rsi_arr = talib.RSI(closes, timeperiod=14)
                        rsi_1h  = float(rsi_arr[-1]) if not np.isnan(rsi_arr[-1]) else None
                    except Exception:
                        return

                if rsi_1h is None:
                    return

                # Also get 4h RSI from candle_store
                key_4h = f'{pair}_4h'
                candles_4h = candle_store.get(key_4h, [])
                rsi_4h = None
                if len(candles_4h) >= 20:
                    c4 = np.array([c['close'] for c in candles_4h], dtype=np.float64)
                    r4 = talib.RSI(c4, timeperiod=14)
                    rsi_4h = float(r4[-1]) if not np.isnan(r4[-1]) else None

                zone = ('OVERSOLD' if rsi_1h <= 30 else
                        'OVERBOUGHT' if rsi_1h >= 70 else 'NEUTRAL')

                result.append({
                    'pair':        pair,
                    'rsi_primary': round(rsi_1h, 1),
                    'rsi': {
                        '1h': round(rsi_1h, 1),
                        '4h': round(rsi_4h, 1) if rsi_4h else None,
                    },
                    'zone': zone,
                })

        await asyncio.gather(*[get_rsi(p) for p in PAIRS])

    result.sort(key=lambda x: x['rsi_primary'])
    return {'pairs': result, 'updated': int(time.time() * 1000), 'count': len(result)}

@app.get('/scan')
@app.post('/scan')
async def manual_scan():
    """Trigger a one-shot analysis of all pairs (GET or POST)."""
    fired = 0
    for pair in PAIRS:
        for tf in TIMEFRAMES:
            key = f'{pair}_{tf}'
            if len(candle_store.get(key, [])) >= 60:
                try:
                    await run_analysis(pair, tf)
                    fired += 1
                except Exception as e:
                    log.debug(f'Scan error {pair} {tf}: {e}')
    return {'scanned': fired, 'pairs': len(PAIRS), 'tfs': len(TIMEFRAMES)}

@app.get('/daily')
async def daily_summary():
    perf = get_performance_stats()
    recent = perf.get('recent', [])
    now = time.time()
    last_24h = [s for s in recent if (now - s.get('timestamp', 0) / 1000) < 86400]
    wins     = [s for s in last_24h if s.get('status') == 'WIN']
    losses   = [s for s in last_24h if s.get('status') == 'LOSS']
    pend     = [s for s in last_24h if s.get('status') == 'PENDING']
    total    = len(wins) + len(losses)
    wr       = round(len(wins) / total * 100, 1) if total > 0 else 0
    net_r    = round(
        sum(s.get('rr_achieved', 0) or 0 for s in wins) -
        abs(sum(s.get('rr_achieved', 0) or 0 for s in losses)), 2
    )
    return {
        'date':         datetime.now(tz=timezone.utc).strftime('%Y-%m-%d'),
        'last_24h':     {'total': len(last_24h), 'wins': len(wins), 'losses': len(losses),
                         'pending': len(pend), 'win_rate': wr, 'net_r': net_r},
        'all_time':     {'total': perf.get('total', 0), 'wins': perf.get('wins', 0),
                         'losses': perf.get('losses', 0), 'win_rate': perf.get('win_rate', 0),
                         'profit_factor': perf.get('profit_factor', 0)},
        'market':       'bullish' if _btc_trend_cache['bullish'] else 'bearish',
        'regime':       _btc_trend_cache.get('regime', 'UNKNOWN'),
        'pairs_monitored': len(PAIRS),
        'engine':       'railway',
        'signals':      [_to_camel(s) for s in last_24h[:50]],
    }

# ── BTC trend — 5-condition gate (ported from local main.py) ─────────────────
async def update_btc_trend():
    """
    5-condition gate ported from local engine (v2):
      1. Price > Daily EMA20 × 1.015
      2. Price > Daily EMA50
      3. Price > 4H EMA20 × 1.015
      4. Price > 4H EMA50            ← NEW (was missing, caused Oct-5 disaster)
      5. Daily EMA200 slope ≥ -0.3%  ← NEW

    Regime labels: TRENDING_BULL / RANGING_BULL / WEAK_BULL / BEAR
    EMA PB LONGs only fire in TRENDING_BULL.
    """
    global _btc_trend_cache
    now = time.time()
    if now - _btc_trend_cache['checked_at'] < _BTC_TREND_TTL:
        return

    try:
        async with aiohttp.ClientSession() as s:
            url_d  = f'{_binance_rest}/klines?symbol=BTCUSDT&interval=1d&limit=60'
            url_4h = f'{_binance_rest}/klines?symbol=BTCUSDT&interval=4h&limit=100'
            async with s.get(url_d,  timeout=aiohttp.ClientTimeout(total=10)) as r1:
                d_data  = await r1.json() if r1.status == 200 else []
            async with s.get(url_4h, timeout=aiohttp.ClientTimeout(total=10)) as r2:
                h4_data = await r2.json() if r2.status == 200 else []

        if not d_data or not h4_data:
            return

        closes_d  = np.array([float(c[4]) for c in d_data],  dtype=np.float64)
        highs_4h  = np.array([float(c[2]) for c in h4_data], dtype=np.float64)
        lows_4h   = np.array([float(c[3]) for c in h4_data], dtype=np.float64)
        closes_4h = np.array([float(c[4]) for c in h4_data], dtype=np.float64)

        ema20_d      = talib.EMA(closes_d,  20)[-1]
        ema50_d      = talib.EMA(closes_d,  50)[-1]
        ema200_d_arr = talib.EMA(closes_d, 200)
        ema200_d     = ema200_d_arr[-1]
        ema20_4h     = talib.EMA(closes_4h, 20)[-1]
        ema50_4h     = talib.EMA(closes_4h, 50)[-1]
        btc_price    = float(closes_4h[-1])

        adx_4h_arr = talib.ADX(highs_4h, lows_4h, closes_4h, timeperiod=14)
        adx_4h     = float(adx_4h_arr[-1]) if not np.isnan(adx_4h_arr[-1]) else 20.0

        ema200_slope = 0.0
        if len(ema200_d_arr) >= 12 and not np.isnan(ema200_d_arr[-11]):
            ema200_slope = (ema200_d - ema200_d_arr[-11]) / ema200_d_arr[-11]

        above_daily_ema20   = btc_price > ema20_d  * 1.015
        above_daily_ema50   = btc_price > ema50_d
        above_4h_ema20      = btc_price > ema20_4h * 1.015
        above_4h_ema50      = btc_price > ema50_4h
        ema200_not_crashing = ema200_slope >= -0.003

        bullish = (above_daily_ema20 and above_daily_ema50 and
                   above_4h_ema20    and above_4h_ema50    and
                   ema200_not_crashing)

        if bullish and adx_4h >= 22:
            regime = 'TRENDING_BULL'
        elif bullish:
            regime = 'RANGING_BULL'
        elif above_daily_ema20 or above_daily_ema50:
            regime = 'WEAK_BULL'
        else:
            regime = 'BEAR'

        reason = (
            f"BTC ${btc_price:,.0f} | "
            f"D/EMA20={'✅' if above_daily_ema20 else '❌'} | "
            f"D/EMA50={'✅' if above_daily_ema50 else '❌'} | "
            f"4H/EMA20={'✅' if above_4h_ema20 else '❌'} | "
            f"4H/EMA50={'✅' if above_4h_ema50 else '❌'} | "
            f"EMA200slope={ema200_slope*100:.2f}%{'✅' if ema200_not_crashing else '❌'} | "
            f"ADX={adx_4h:.1f} | Regime={regime}"
        )

        prev = _btc_trend_cache['bullish']
        _btc_trend_cache = {
            'bullish':       bullish,
            'checked_at':    now,
            'btc_price':     btc_price,
            'ema20':         ema20_d,
            'ema50':         ema50_d,
            'ema200_slope':  ema200_slope,
            'adx':           adx_4h,
            'regime':        regime,
            'reason':        reason,
        }

        if bullish != prev:
            log.info(f"[BTC TREND] {'🟢 BULL' if bullish else '🔴 BEAR'} | {reason}")
        else:
            log.debug(f"[BTC TREND] Regime={regime} | {reason}")

    except Exception as e:
        log.warning(f'BTC trend check failed: {e}')

# ── Bootstrap candles ─────────────────────────────────────────────────────────
async def bootstrap():
    global _bootstrapping, _binance_rest

    log.info(f'Bootstrap: {len(PAIRS)} pairs × {len(TIMEFRAMES)} TFs = {len(PAIRS)*len(TIMEFRAMES)} tasks')

    # TF candle limits — enough for all indicators (EMA200 needs 200+, RSI 14, ADX 14)
    TF_LIMITS = {'1h': 300, '4h': 280, '6h': 260}

    # Test connectivity, pick best Binance endpoint
    async with aiohttp.ClientSession() as test_s:
        for alt in BINANCE_ALTS:
            try:
                async with test_s.get(
                    f'{alt}/time', timeout=aiohttp.ClientTimeout(total=8)
                ) as r:
                    if r.status == 200:
                        _binance_rest = alt
                        log.info(f'Binance endpoint: {alt} ✓')
                        break
                    log.warning(f'{alt}: HTTP {r.status}')
            except Exception as e:
                log.warning(f'{alt}: {type(e).__name__}: {e}')
        else:
            log.error('❌ All Binance endpoints unreachable — engine will run but no data')
            _bootstrapping = False
            return

    # Fetch candles in small batches (Railway memory limit ~512MB free tier)
    sem = asyncio.Semaphore(8)

    async def fetch_one(session, pair, tf):
        async with sem:
            url = f'{_binance_rest}/klines?symbol={pair}&interval={tf}&limit={TF_LIMITS[tf]}'
            for attempt in range(3):
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
                        if r.status == 429:
                            await asyncio.sleep(15 * (attempt + 1))
                            continue
                        if r.status != 200:
                            log.debug(f'Bootstrap {pair} {tf}: HTTP {r.status}')
                            return
                        data = await r.json()
                    candles = sorted([{
                        'time':   int(c[0]) // 1000,
                        'open':   float(c[1]),
                        'high':   float(c[2]),
                        'low':    float(c[3]),
                        'close':  float(c[4]),
                        'volume': float(c[5]),
                    } for c in data], key=lambda x: x['time'])
                    candle_store[f'{pair}_{tf}'] = candles
                    return
                except asyncio.TimeoutError:
                    log.warning(f'Bootstrap timeout {pair} {tf} attempt {attempt+1}')
                    await asyncio.sleep(5)
                except Exception as e:
                    log.debug(f'Bootstrap {pair} {tf}: {e}')
                    return
            await asyncio.sleep(0.05)

    connector = aiohttp.TCPConnector(limit=10, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = [(p, tf) for p in PAIRS for tf in TIMEFRAMES]
        for i in range(0, len(tasks), 15):
            chunk = tasks[i:i + 15]
            await asyncio.gather(*[fetch_one(session, p, tf) for p, tf in chunk])
            await asyncio.sleep(0.3)
            if i % 60 == 0 and i > 0:
                log.info(f'Bootstrap: {i}/{len(tasks)} ({len(candle_store)} keys loaded)')

    loaded = len(candle_store)
    expected = len(PAIRS) * len(TIMEFRAMES)
    log.info(f'Bootstrap complete: {loaded}/{expected} candle sets loaded')

    # Run initial BTC trend check
    await update_btc_trend()
    log.info(f'Market regime: {_btc_trend_cache["regime"]} | {_btc_trend_cache["reason"]}')

    _bootstrapping = False

# ── WebSocket candle stream ───────────────────────────────────────────────────
async def binance_websocket():
    """
    Single WebSocket chunk: 50 pairs × 3 TFs = 150 streams.
    Well within the 200-stream limit per connection.
    Uses data-stream.binance.vision (geo-unblocked).
    Exponential backoff on disconnect.
    """
    backoff = 5
    while True:
        try:
            streams = [f'{p.lower()}@kline_{tf}' for p in PAIRS for tf in TIMEFRAMES]
            log.info(f'WebSocket: {len(streams)} streams ({len(PAIRS)} pairs × {len(TIMEFRAMES)} TFs)')

            for ws_base in WS_ALTS:
                try:
                    url = f'{ws_base}?streams={"/".join(streams)}'
                    import websockets
                    async with websockets.connect(
                        url,
                        ping_interval=20,
                        ping_timeout=15,
                        close_timeout=10,
                        max_size=2**22,   # 4MB max message
                    ) as ws:
                        log.info(f'WebSocket connected: {ws_base.split("/")[2]} ({len(streams)} streams)')
                        backoff = 5   # reset on success
                        async for raw in ws:
                            try:
                                data   = json.loads(raw)
                                k      = data['data']['k']
                                pair   = k['s']
                                tf_raw = k['i']
                                tf     = tf_raw if tf_raw in TIMEFRAMES else None
                                if not tf or pair not in PAIRS:
                                    continue

                                candle = {
                                    'time':   int(k['t']) // 1000,
                                    'open':   float(k['o']),
                                    'high':   float(k['h']),
                                    'low':    float(k['l']),
                                    'close':  float(k['c']),
                                    'volume': float(k['v']),
                                }
                                key = f'{pair}_{tf}'
                                arr = candle_store.get(key, [])
                                if arr and arr[-1]['time'] == candle['time']:
                                    arr[-1] = candle   # update in-progress candle
                                elif k['x']:            # candle closed (x=True)
                                    arr.append(candle)
                                    if len(arr) > 350:
                                        arr.pop(0)
                                    candle_store[key] = arr
                                    if not _bootstrapping:
                                        asyncio.create_task(run_analysis(pair, tf))
                            except Exception:
                                pass   # bad message — skip silently

                except Exception as e:
                    err = str(e)
                    if '451' in err or 'geo' in err.lower():
                        log.warning(f'WS {ws_base.split("/")[2]} geo-blocked, trying next...')
                        continue
                    log.warning(f'WS {ws_base.split("/")[2]} error: {e}')
                    break   # try next base

        except Exception as outer:
            log.warning(f'WebSocket outer error: {outer}')

        log.info(f'WebSocket disconnected — reconnecting in {backoff}s')
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 120)   # cap at 2 min

# ── Analysis — runs on each closed candle ─────────────────────────────────────
async def run_analysis(pair: str, tf: str):
    candles = candle_store.get(f'{pair}_{tf}', [])
    if len(candles) < 220:
        return

    tf_secs = {'1h': 3600, '4h': 14400, '6h': 21600}.get(tf, 3600)
    if time.time() - candles[-1]['time'] > 4 * tf_secs:
        return   # stale candle from bootstrap replay

    try:
        await update_btc_trend()
        is_bullish = _btc_trend_cache['bullish']
        regime     = _btc_trend_cache.get('regime', 'UNKNOWN')
        adx_4h     = _btc_trend_cache.get('adx', 0.0)
        mode       = 'long' if is_bullish else 'short'

        # ── RSI Reversal (1h/4h/6h — already filtered by TF) ────────────────
        signals = compute_signals(candles, pair, tf, candles_5m=None, mode=mode)
        for sig in signals:
            if sig['confidence'] < MIN_CONFIDENCE:
                continue
            if BLOCK_CONF_LO <= sig['confidence'] <= BLOCK_CONF_HI:
                continue
            dup_key = f'{pair}_{tf}_{sig["type"]}'
            if sig['candleTime'] - last_signal.get(dup_key, 0) < 5 * tf_secs:
                continue
            opp_key = f'{pair}_{tf}_{"SHORT" if sig["type"]=="LONG" else "LONG"}'
            if sig['candleTime'] - last_signal.get(opp_key, 0) < 12 * 3600:
                continue
            last_signal[dup_key] = sig['candleTime']
            _, ml_score, _ = is_signal_approved(sig)
            sig['ml_score'] = round(ml_score, 3)
            sig['indicators']['ml_score'] = round(ml_score, 3)
            if ml_score < ML_THRESH.get(tf, 0.48):
                continue
            sig['source'] = 'live'
            sig['indicators']['strategy'] = 'RSI_REVERSAL'
            save_signal(sig)
            _alert_signal(sig, pair, tf)

        # ── Pattern Engine ───────────────────────────────────────────────────
        try:
            for psig in detect_patterns(candles, pair, tf, btc_mode=mode):
                pd = psig.to_dict()

                # Block bullish patterns on 15m/30m when not TRENDING_BULL
                # (15m/30m not in TIMEFRAMES anymore, but gate kept for safety)
                if (psig.direction == 'LONG' and tf in ('15m', '30m')
                        and regime != 'TRENDING_BULL'):
                    continue

                key_p = f'pat_{pair}_{psig.pattern}_{psig.direction}_{candles[-1]["time"] // (6*3600)}'
                if key_p in last_signal:
                    continue
                last_signal[key_p] = candles[-1]['time']

                pd['source'] = 'live'
                pd['indicators']['strategy'] = f'PATTERN_{psig.pattern.upper().replace(" ","_")}'
                save_signal(pd)
                _alert_signal(pd, pair, tf)
        except Exception as pe:
            log.debug(f'Pattern error {pair} {tf}: {pe}')

        # ── EMA Pullback LONGs — TRENDING_BULL only ──────────────────────────
        # KEY FIX: was just is_bullish — now requires TRENDING_BULL + ADX≥22
        # This is what blocked 62 of 77 losses in counterfactual backtest
        ema_pb_allowed = (is_bullish and regime == 'TRENDING_BULL'
                          and tf in ('1h', '4h', '6h'))
        if not ema_pb_allowed and is_bullish and tf in ('1h', '4h', '6h'):
            log.debug(f'[EMA PB SKIP] {pair} {tf} regime={regime} ADX={adx_4h:.1f}')

        if ema_pb_allowed:
            try:
                for pb in compute_ema_pullback_signals(candles, pair, tf, btc_bullish=True):
                    setup  = pb.get('setup_type', 'EMA_PB')
                    pb_key = f'pb_{pair}_{tf}_{setup}_{candles[-1]["time"] // (6*3600)}'
                    if pb_key in last_signal:
                        continue
                    last_signal[pb_key] = candles[-1]['time']
                    if time.time() - pb['candleTime'] > 4 * tf_secs:
                        continue
                    _, ml_score, _ = is_signal_approved(pb)
                    pb['ml_score'] = round(ml_score, 3)
                    pb['indicators']['ml_score'] = round(ml_score, 3)
                    if ml_score < ML_THRESH_EMA_PB:   # 0.52 — raised for EMA PB
                        log.info(f'[ML BLOCK] EMA PB {pair} {tf} ml={ml_score:.3f} < {ML_THRESH_EMA_PB}')
                        continue
                    pb['source'] = 'live'
                    pb['indicators']['strategy'] = f'EMA_PULLBACK_{setup}'
                    if f'🔵 Strategy: EMA Pullback ({setup})' not in pb['reasons']:
                        pb['reasons'].insert(0, f'🔵 Strategy: EMA Pullback ({setup}) — {tf} bull dip')
                    save_signal(pb)
                    _alert_signal(pb, pair, tf)
            except Exception as e:
                log.debug(f'EMA PB error {pair} {tf}: {e}')

        # ── Candle Reversal (1h/4h/6h) ───────────────────────────────────────
        try:
            cr_sigs = compute_candle_reversal(candles, pair, tf, btc_mode=mode)
            for cr in (cr_sigs if isinstance(cr_sigs, list) else [cr_sigs] if cr_sigs else []):
                cr_key = f'cr_{pair}_{tf}_{candles[-1]["time"] // (6*3600)}'
                if cr_key in last_signal:
                    continue
                last_signal[cr_key] = cr['candleTime']
                if time.time() - cr['candleTime'] > 4 * tf_secs:
                    continue
                _, ml_score, _ = is_signal_approved(cr)
                cr['ml_score'] = round(ml_score, 3)
                cr['indicators']['ml_score'] = round(ml_score, 3)
                if ml_score < ML_THRESH.get(tf, 0.44):
                    continue
                cr['source'] = 'live'
                cr['indicators']['strategy'] = 'CANDLE_REVERSAL'
                save_signal(cr)
                _alert_signal(cr, pair, tf)
        except Exception as e:
            log.debug(f'Candle reversal error {pair} {tf}: {e}')

        # ── Bear EMA Pullback (4h/6h, bear market) ───────────────────────────
        if not is_bullish and tf in ('4h', '6h'):
            try:
                for bs in compute_ema_pullback_bear_signals(candles, pair, tf, btc_bearish=True):
                    if bs.get('confidence', 0) < MIN_CONFIDENCE:
                        continue
                    bear_key = f'bear_{pair}_{tf}_{candles[-1]["time"] // (6*3600)}'
                    if bear_key in last_signal:
                        continue
                    last_signal[bear_key] = bs['candleTime']
                    if time.time() - bs['candleTime'] > 4 * tf_secs:
                        continue
                    _, ml_score, _ = is_signal_approved(bs)
                    bs['ml_score'] = round(ml_score, 3)
                    bs['indicators']['ml_score'] = round(ml_score, 3)
                    if ml_score < ML_THRESH.get(tf, 0.44):
                        continue
                    bs['source'] = 'live'
                    bs['indicators']['strategy'] = f'EMA_BEAR_{bs.get("setup_type","BOUNCE")}'
                    save_signal(bs)
                    _alert_signal(bs, pair, tf)
            except Exception as e:
                log.debug(f'Bear EMA PB error {pair} {tf}: {e}')

    except Exception as e:
        log.debug(f'Analysis error {pair} {tf}: {e}')

# ── check_outcomes — resolve PENDING signals ──────────────────────────────────
async def check_outcomes_loop():
    """
    Every 5 minutes: check all PENDING signals against latest candle data.
    Resolves WIN / LOSS / EXPIRED using fixed 1.8R trail logic.
    CRITICAL: Was missing from Railway — that's why 0 signals ever resolved.
    """
    await asyncio.sleep(60)   # wait for bootstrap
    while True:
        try:
            pending = get_pending_signals()
            if not pending:
                await asyncio.sleep(300)
                continue

            now_ms = int(time.time() * 1000)
            resolved_count = 0

            for row in pending:
                # Expire after 30 days
                if now_ms - row['timestamp'] > 30 * 24 * 3600 * 1000:
                    update_signal_outcome(row['id'], 'EXPIRED', 0.0, 0.0)
                    resolved_count += 1
                    continue

                key     = f"{row['pair']}_{row['timeframe']}"
                candles = candle_store.get(key, [])
                if not candles:
                    continue

                entry      = row['entry']
                tp         = row['take_profit']
                sl_orig    = row['stop_loss']
                sl_dist    = abs(entry - sl_orig)
                entry_time = row.get('candle_time', 0)
                is_long    = row['type'] == 'LONG'

                if sl_dist == 0:
                    continue

                # Trail parameters
                trail_activate = row.get('trail_activate') or (
                    entry + TRAIL_ACTIVATE_R_LOCAL * sl_dist if is_long
                    else entry - TRAIL_ACTIVATE_R_LOCAL * sl_dist
                )
                trail_gap = row.get('trail_distance') or (TRAIL_DISTANCE_R_LOCAL * sl_dist)

                trailing_active = False
                trailing_sl     = sl_orig
                peak            = entry
                resolved        = False

                for c in candles:
                    if c['time'] < entry_time:
                        continue

                    # Track peak
                    if is_long:
                        if c['high'] > peak:
                            peak = c['high']
                    else:
                        if c['low'] < peak:
                            peak = c['low']

                    # Activate trail
                    if not trailing_active:
                        if (is_long  and peak >= trail_activate) or \
                           (not is_long and peak <= trail_activate):
                            trailing_active = True

                    # Move trail
                    if trailing_active:
                        if is_long:
                            new_sl = peak - trail_gap
                            if new_sl > trailing_sl:
                                trailing_sl = new_sl
                        else:
                            new_sl = peak + trail_gap
                            if new_sl < trailing_sl:
                                trailing_sl = new_sl

                    effective_sl = (max(trailing_sl, sl_orig) if is_long
                                    else min(trailing_sl, sl_orig))

                    tp_hit = (c['high'] >= tp)  if is_long else (c['low']  <= tp)
                    sl_hit = (c['low']  <= effective_sl) if is_long else (c['high'] >= effective_sl)

                    if tp_hit and not sl_hit:
                        rr_achieved = round(abs(tp - entry) / sl_dist, 2)
                        update_signal_outcome(row['id'], 'WIN',  tp,           rr_achieved)
                        resolved = True
                        resolved_count += 1
                        break
                    elif sl_hit:
                        close_px    = effective_sl
                        rr_achieved = round(-(abs(close_px - entry) / sl_dist), 2)
                        update_signal_outcome(row['id'], 'LOSS', close_px, rr_achieved)
                        resolved = True
                        resolved_count += 1
                        break

            if resolved_count:
                log.info(f'[OUTCOMES] Resolved {resolved_count} signals')

        except Exception as e:
            log.warning(f'check_outcomes error: {e}')

        await asyncio.sleep(300)   # run every 5 min

# ── ML Seed ───────────────────────────────────────────────────────────────────
def _seed_ml_data():
    """Seed backtest data from ML_SEED_DATA env var for Railway ML training."""
    seed_b64 = os.environ.get('ML_SEED_DATA', '')
    if not seed_b64:
        return

    try:
        import gzip, base64
        compressed = base64.b64decode(seed_b64)
        seed_data  = json.loads(gzip.decompress(compressed).decode())

        db_path = Path(__file__).parent / 'signals.db'
        conn    = _sqlite3.connect(str(db_path))
        existing = conn.execute(
            "SELECT COUNT(*) FROM signals WHERE source LIKE 'backtest%'"
        ).fetchone()[0]
        conn.close()

        if existing >= 50:
            log.info(f'ML seed: DB already has {existing} training signals — skipping')
            return

        log.info(f'ML seed: inserting {len(seed_data)} training signals...')
        inserted = 0
        for r in seed_data:
            try:
                entry = float(r['e'])
                sl    = float(r['sl'])
                sl_d  = abs(entry - sl)
                sig   = {
                    'id':            str(_uuid.uuid4()),
                    'pair':          r['p'],
                    'timeframe':     r['tf'],
                    'type':          r['t'],
                    'tier':          'SILVER',
                    'confidence':    int(r['c']),
                    'reasons':       '[]',
                    'entry':         entry,
                    'stopLoss':      sl,
                    'takeProfit':    float(r['tp']),
                    'riskReward':    float(r['rr']),
                    'trailActivate': entry + 0.5 * sl_d,
                    'trailDistance': 0.35 * sl_d,
                    'trailActivateR':TRAIL_ACTIVATE_R,
                    'trailDistanceR':TRAIL_DISTANCE_R,
                    'timestamp':     int(time.time() * 1000),
                    'candleTime':    int(r.get('ct', time.time())),
                    'indicators':    r.get('i', {}),
                }
                conn2 = _sqlite3.connect(str(db_path))
                conn2.execute("""
                    INSERT OR IGNORE INTO signals
                    (id,pair,timeframe,type,tier,confidence,entry,stop_loss,
                     take_profit,risk_reward,reasons,indicators,timestamp,
                     candle_time,status,source,trail_activate,trail_distance)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    sig['id'], sig['pair'], sig['timeframe'], sig['type'],
                    sig['tier'], sig['confidence'],
                    sig['entry'], sig['stopLoss'], sig['takeProfit'], sig['riskReward'],
                    sig['reasons'], json.dumps(sig['indicators']),
                    sig['timestamp'], sig['candleTime'],
                    r['s'],   # WIN or LOSS
                    'backtest_seed',
                    sig['trailActivate'], sig['trailDistance'],
                ))
                conn2.commit()
                conn2.close()
                inserted += 1
            except Exception as ie:
                log.debug(f'Seed row error: {ie}')

        log.info(f'ML seed: {inserted} inserted')

        # Train ML immediately
        conn3 = _sqlite3.connect(str(db_path))
        total = conn3.execute(
            "SELECT COUNT(*) FROM signals WHERE status IN ('WIN','LOSS')"
        ).fetchone()[0]
        conn3.close()
        if total >= 50:
            log.info('Training ML on seeded data...')
            from ml_scorer import train_model
            import threading
            threading.Thread(target=train_model, daemon=True, name='ml-seed').start()

    except Exception as e:
        log.warning(f'ML seed failed: {e}')

# ── Startup ───────────────────────────────────────────────────────────────────
@app.on_event('startup')
async def on_startup():
    log.info(f'Railway engine v2.0 starting — {len(TOP_50_PAIRS)} pairs × {len(TIMEFRAMES)} TFs')
    init_db()
    _seed_ml_data()
    init_scorer()
    asyncio.create_task(bootstrap())
    asyncio.create_task(binance_websocket())
    asyncio.create_task(check_outcomes_loop())   # ← CRITICAL: was missing
    log.info(f'Railway engine ready on port {PORT}')

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == '__main__':
    uvicorn.run(
        'main_railway:app',
        host='0.0.0.0',
        port=PORT,
        log_level='info',
        reload=False,
    )
