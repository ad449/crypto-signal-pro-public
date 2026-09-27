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
from typing import Dict, List, Optional

import aiohttp
import numpy as np
import talib
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import uvicorn

from db import (init_db, save_signal, get_recent_signals,
                get_pending_signals, update_signal_outcome, get_performance_stats)
from strategy_rsi_confluence import compute_signals, TRAIL_ACTIVATE_R, TRAIL_DISTANCE_R
from trader import (execute_trade, test_connection, get_balance,
                    get_open_positions, cancel_all_orders)
from pydantic import BaseModel

# ── Bot callback — called by engine when a signal fires ───────────────────────
# bot.py registers itself here so it gets notified instantly (no polling delay)
_bot_signal_callbacks: list = []

def register_bot_callback(fn):
    """Called by bot.py to subscribe to signal events."""
    _bot_signal_callbacks.append(fn)

def _notify_bot(sig: dict):
    """Fire all registered bot callbacks (non-blocking)."""
    for fn in _bot_signal_callbacks:
        try:
            fn(sig)
        except Exception as e:
            log.warning(f"Bot callback error: {e}")

class TradeRequest(BaseModel):
    signal: dict
    config: dict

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
# Source: backtest_full.py across 636 pairs × 8 timeframes
PROFITABLE_PAIRS = [
    'STOUSDT',    'PUNDIXUSDT',  'ADXUSDT',    'VTHOUSDT',   '1000CHEEMSUSDT',
    'UMAUSDT',    'THETAUSDT',   'FRONTUSDT',  'TUSDT',      'ALTUSDT',
    'RKLBBUSDT',  'AXLUSDT',     'ACHUSDT',    'MINAUSDT',   'METISUSDT',
    'GENIUSUSDT', 'PEPEUSDT',    'VELODROMEUSDT','BELUSDT',  'JSTUSDT',
    'POLYUSDT',   'OPENUSDT',    'STEEMUSDT',  'WBTCUSDT',   'NOTUSDT',
    'BALUSDT',    'USTCUSDT',    'GLMUSDT',    'KAVAUSDT',   'SOLUSDT',
    'ERAUSDT',    'HUMAUSDT',    'GMEBUSDT',   'FLUXUSDT',   'MATICUSDT',
    'ACXUSDT',    'ZILUSDT',     'TNSRUSDT',   'BNSOLUSDT',  'RIFUSDT',
    '1INCHUSDT',  'ANTUSDT',     'AUDIOUSDT',  'RAYUSDT',    'API3USDT',
    'AAVEUSDT',   'TONUSDT',     'GALUSDT',    'ARPAUSDT',   'MANAUSDT',
    'ENSOUSDT',   'POWRUSDT',    '1000CATUSDT','STPTUSDT',   'WALUSDT',
    'HBARUSDT',   'PENDLEUSDT',  'ORDIUSDT',   'BLURUSDT',   '0GUSDT',
    'LAUSDT',     'STMXUSDT',    'MFTUSDT',    'CVCUSDT',    'COWUSDT',
    'CHRUSDT',    'SSVUSDT',     'CELOUSDT',   'GASUSDT',    'AEROUSDT',
    'EULUSDT',    'AGLDUSDT',    'TRXUSDT',    'FXSUSDT',    'LOOMUSDT',
    'AXSUSDT',    'ILVUSDT',     'GRTUSDT',    'IQUSDT',     'SUNUSDT',
    'KERNELUSDT', 'XECUSDT',     'CTSIUSDT',   'DODOUSDT',   'XLMUSDT',
    'OMUSDT',     'POLYXUSDT',   'SOMIUSDT',   'OPUSDT',     'ROSEUSDT',
    'ONEUSDT',    'ARKMUSDT',    'DASHUSDT',   'RUNEUSDT',   'LAZIOUSDT',
    'PSGUSDT',    'HIVEUSDT',    'THEUSDT',    'BIOUSDT',    'ZROUSDT',
    'PORTALUSDT', 'TRIBEUSDT',   'UNIUSDT',    'IOTAUSDT',   'BERAUSDT',
    'SNTUSDT',    'MEMEUSDT',    'SENTUSDT',   'WLFIUSDT',   'AVAXUSDT',
    'PHAUSDT',    'ETHUSDT',     'SUSHIUSDT',  'SNXUSDT',    'MOVRUSDT',
    'GHSTUSDT',   'SCUSDT',      'PIXELUSDT',  'WBETHUSDT',  'MKRUSDT',
    'HEIUSDT',    'YGGUSDT',     'CHZUSDT',    'FIDAUSDT',   'GMTUSDT',
    'BTCUSDT',    'BNBUSDT',     'NEARUSDT',   'ARBUSDT',    'CAKEUSDT',
    'ZECUSDT',    'COTIUSDT',    'LTCUSDT',    'LSKUSDT',    'ZENUSDT',
    'REZUSDT',    'NVDABUSDT',   'QQQBUSDT',   'ZAMAUSDT',   'GOOGLBUSDT',
]

# Active pairs after EMA200 screening (dynamically updated every 15 min)
PAIRS: List[str] = []

# Best timeframes from 7-day backtest (4h=82% WR, 6h=80.5%, 15m=71%, 30m=66%)
# Drop 1h (58.8%) and 1d (33%)
TIMEFRAMES = ['5m', '15m', '1h', '4h', '6h']  # 5m included as signal TF

# Minimum confidence — 60% is optimal (best EV from analysis)
MIN_CONFIDENCE = 70  # minimum confidence for all signals

TF_TO_BINANCE = {
    '1m':'1m','5m':'5m','15m':'15m','30m':'30m',
    '1h':'1h','2h':'2h','4h':'4h','6h':'6h','12h':'12h','1d':'1d',
}

BINANCE_REST = 'https://api.binance.com/api/v3'

# Candle store: {pair_tf: list of OHLCV dicts}
candle_store: Dict[str, List[dict]] = {}
_ip_cache: dict = {"ip": "", "ts": 0}  # cache public IP — refreshed every 5 min
# Signal dedup: {pair_tf_type: last_candle_time}
last_signal: Dict[str, int] = {}

# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="Crypto Signal Pro Engine", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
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
        "btc_trend_reason": _btc_trend_cache.get('reason', ''),
        "timestamp":        int(time.time() * 1000),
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

@app.get("/rsi-heatmap")
async def rsi_heatmap():
    """Return RSI values for all monitored pairs across timeframes for the dashboard."""
    import talib as _ta
    result = []
    tf_priority = ['15m', '1h', '4h', '6h']

    for pair in PAIRS:
        entry = {"pair": pair, "rsi": {}}
        for tf in tf_priority:
            key = f"{pair}_{tf}"
            candles = candle_store.get(key, [])
            if len(candles) < 15:
                continue
            try:
                closes = [c['close'] for c in candles[-200:]]
                import numpy as _np
                arr = _np.array(closes, dtype=_np.float64)
                rsi_arr = _ta.RSI(arr, timeperiod=14)
                rsi_val = float(rsi_arr[-1]) if not _np.isnan(rsi_arr[-1]) else None
                if rsi_val is not None:
                    entry["rsi"][tf] = round(rsi_val, 1)
            except Exception:
                pass

        # Primary RSI = 15m, fallback to first available
        primary = None
        for tf in tf_priority:
            if tf in entry["rsi"]:
                primary = entry["rsi"][tf]
                break
        if primary is None:
            continue

        entry["rsi_primary"] = primary
        entry["primary_tf"]  = next((tf for tf in tf_priority if tf in entry["rsi"]), "15m")

        # Zone classification
        if primary >= 75:   entry["zone"] = "OVERBOUGHT"
        elif primary >= 62: entry["zone"] = "STRONG"
        elif primary >= 45: entry["zone"] = "NEUTRAL"
        elif primary >= 33: entry["zone"] = "WEAK"
        else:               entry["zone"] = "OVERSOLD"

        # Distance to oversold/overbought (how close to signal)
        entry["dist_os"] = round(primary - 33, 1)   # <0 = already oversold
        entry["dist_ob"] = round(75 - primary, 1)   # <0 = already overbought

        # Estimate candles until signal (rough: 1 candle = 15m = 900s)
        if primary > 33:
            candles_needed = max(1, int((primary - 33) / 2))  # ~2 RSI per candle avg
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
        "timestamp":   int(__import__('time').time() * 1000),
    }

# ── Trading endpoints (Binance Futures via python-binance) ─────────────────────

@app.post("/trade")
def trade(req: TradeRequest):
    """Execute a full trade: entry + SL + TP + trailing stop."""
    return execute_trade(req.signal, req.config)

@app.post("/test-connection")
def test_conn(req: ConnectionTestRequest):
    """Validate API keys and return balance."""
    return test_connection(req.apiKey, req.apiSecret, req.testnet)

@app.get("/balance")
def account_balance(apiKey: str, apiSecret: str, testnet: bool = False):
    """Get available USDT futures balance."""
    return get_balance(apiKey, apiSecret, testnet)

@app.get("/positions")
def open_positions(apiKey: str, apiSecret: str, testnet: bool = False):
    """Get all open futures positions."""
    return get_open_positions(apiKey, apiSecret, testnet)

@app.delete("/orders/{symbol}")
def cancel_orders(symbol: str, apiKey: str, apiSecret: str, testnet: bool = False):
    """Cancel all open orders for a symbol."""
    return cancel_all_orders(apiKey, apiSecret, symbol, testnet)

@app.get("/live-account")
async def live_account(apiKey: str = "", apiSecret: str = ""):
    """Live account status — fully async, non-blocking."""
    import json as _json, os as _os, re as _re, concurrent.futures as _cf
    try:
        # ── Keys ──────────────────────────────────────────────────────────────
        cfg_path = _os.path.join(_os.path.dirname(__file__), "bot_config.json")
        cfg = {}
        if _os.path.exists(cfg_path):
            with open(cfg_path) as f: cfg = _json.load(f)
        bcfg   = cfg.get("binance", cfg)
        key    = apiKey    or bcfg.get("api_key",    cfg.get("api_key",    ""))
        secret = apiSecret or bcfg.get("api_secret", cfg.get("api_secret", ""))

        # ── Public IP (cached 5 min, async) ───────────────────────────────────
        global _ip_cache
        _now = time.time()
        if _now - _ip_cache.get("ts", 0) > 300 or not _ip_cache.get("ip"):
            try:
                async with aiohttp.ClientSession() as _s:
                    async with _s.get("https://api.ipify.org",
                                      timeout=aiohttp.ClientTimeout(total=3)) as _r:
                        _ip_cache = {"ip": (await _r.text()).strip(), "ts": _now}
            except Exception:
                _ip_cache = {"ip": "unavailable", "ts": _now}
        current_ip = _ip_cache.get("ip", "")

        # ── Binance (run blocking calls in thread) ────────────────────────────
        balance = {}; positions = []; conn_error = ""
        if key and secret:
            loop = asyncio.get_event_loop()
            try:
                with _cf.ThreadPoolExecutor(max_workers=2) as ex:
                    b_f = loop.run_in_executor(ex, get_balance, key, secret, False)
                    p_f = loop.run_in_executor(ex, get_open_positions, key, secret, False)
                    b_r, p_r = await asyncio.gather(b_f, p_f, return_exceptions=True)
                if isinstance(b_r, Exception): conn_error = str(b_r)
                else: balance = b_r or {}
                if not isinstance(p_r, Exception):
                    positions = p_r if isinstance(p_r, list) else p_r.get("positions", [])
            except Exception as ex: conn_error = str(ex)
        else:
            conn_error = "No API keys configured"

        # ── Guard status ───────────────────────────────────────────────────────
        guard_running = False
        try:
            import subprocess as _sp
            rr = _sp.run(["systemctl","is-active","crypto-signal-guard"],
                         capture_output=True, text=True, timeout=2)
            guard_running = rr.stdout.strip() == "active"
        except Exception: pass

        # ── Parse guard log ────────────────────────────────────────────────────
        recent_trades = []; wins = 0; losses = 0; total_pnl = 0.0
        log_path = _os.path.join(_os.path.dirname(__file__), "guard_trades.log")
        if _os.path.exists(log_path):
            try:
                with open(log_path) as f: lines = f.readlines()[-40:]
                for line in lines:
                    line = line.strip()
                    if not line: continue
                    try:
                        sm = _re.search(r'\b([A-Z]{2,10}USDT)\b', line)
                        rm = _re.search(r'\b(WIN|LOSS)\b', line)
                        em = _re.search(r'entry[=:]\s*([\d.]+)', line, _re.I)
                        xm = _re.search(r'exit[=:]\s*([\d.]+)', line, _re.I)
                        pm = _re.search(r'pnl[=:]\s*([+-]?[\d.]+)', line, _re.I)
                        if sm and rm:
                            res = rm.group(1); pv = float(pm.group(1)) if pm else 0.0
                            if res == "WIN": wins += 1
                            else: losses += 1
                            total_pnl += pv
                            recent_trades.append({"symbol": sm.group(1), "result": res,
                                "entry": float(em.group(1)) if em else 0.0,
                                "exit":  float(xm.group(1)) if xm else 0.0,
                                "pnl":   pv, "time": line[:19]})
                    except Exception: continue
            except Exception: pass

        # ── Map positions ──────────────────────────────────────────────────────
        mapped = []
        for p in (positions if isinstance(positions, list) else []):
            try:
                mapped.append({
                    "symbol":      p.get("symbol",""),
                    "side":        "LONG" if float(p.get("positionAmt", p.get("qty",0))) > 0 else "SHORT",
                    "qty":         abs(float(p.get("positionAmt", p.get("qty",0)))),
                    "entry":       float(p.get("entryPrice",    p.get("entry",0))),
                    "mark":        float(p.get("markPrice",     p.get("mark",0))),
                    "pnl":         float(p.get("unrealizedPnl", p.get("pnl",0))),
                    "leverage":    int(float(p.get("leverage",1))),
                    "marginType":  p.get("marginType","ISOLATED"),
                    "sl":          float(p.get("sl",0)),
                    "tp":          float(p.get("tp",0)),
                    "trailAct":    float(p.get("trailAct",0)),
                    "guardActive": p.get("guardActive",False),
                })
            except Exception: continue

        total = wins + losses
        wr    = round(wins/total*100, 1) if total > 0 else 0.0
        bal   = float(balance.get("availableBalance", balance.get("balance", balance.get("available",0)))) if isinstance(balance,dict) else 0.0

        return {
            "guard_running":   guard_running,
            "connected":       bool(key and secret and not conn_error),
            "current_ip":      current_ip,
            "conn_error":      conn_error,
            "balance":         bal,
            "open_positions":  mapped,
            "trade_history":   list(reversed(recent_trades))[:10],
            "stats":           {"wins":wins,"losses":losses,"total_pnl":round(total_pnl,4),"win_rate":wr},
            "engine_status":   "ok",
            "pairs_monitored": len(PAIRS),
            "bootstrapping":   not bootstrap_state["done"],
        }
    except Exception as e:
        return {"error":str(e),"engine_status":"ok","guard_running":False,
                "connected":False,"current_ip":"","conn_error":str(e),
                "balance":0,"open_positions":[],"trade_history":[],
                "stats":{"wins":0,"losses":0,"total_pnl":0.0,"win_rate":0},
                "bootstrapping":not bootstrap_state["done"]}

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
    Fetch 250 × 1h candles for each candidate pair and keep only those
    whose last close is above their EMA200 (with max 2% slack) and whose
    EMA200 is not declining more than 0.5% over the last 20 bars.
    """
    log.info(f"EMA200 screening {len(PROFITABLE_PAIRS)} profitable pairs…")
    qualified: List[str] = []

    for i in range(0, len(PROFITABLE_PAIRS), 5):
        batch = PROFITABLE_PAIRS[i:i+5]
        coros = [
            _fetch_raw(session, p, '1h', 250)
            for p in batch
        ]
        results = await asyncio.gather(*coros, return_exceptions=True)

        for pair, candles in zip(batch, results):
            if isinstance(candles, Exception) or not candles or len(candles) < 205:
                log.debug(f"  ✗ {pair} — insufficient data")
                continue

            closes = np.array([c['close'] for c in candles], dtype=np.float64)
            ema200 = talib.EMA(closes, timeperiod=200)

            last_close = closes[-1]
            last_e200  = ema200[-1]

            if np.isnan(last_e200) or last_e200 <= 0:
                log.debug(f"  ✗ {pair} — EMA200 NaN")
                continue

            # Hard reject: more than 2% below EMA200
            if last_close < last_e200 * 0.98:
                pct = (last_close - last_e200) / last_e200 * 100
                log.info(f"  ✗ {pair:<14} below EMA200 ({pct:+.1f}%)")
                continue

            # Slope check: EMA200 must not be falling > 0.5% over 20 bars
            e200_20ago = ema200[-21] if len(ema200) > 21 else ema200[0]
            slope = 0.0
            if not np.isnan(e200_20ago) and e200_20ago > 0:
                slope = (last_e200 - e200_20ago) / e200_20ago * 100
            if slope < -0.5:
                log.info(f"  ✗ {pair:<14} EMA200 declining ({slope:.2f}%)")
                continue

            pct_above = (last_close - last_e200) / last_e200 * 100
            log.info(f"  ✓ {pair:<14} above EMA200 (+{pct_above:.1f}%, slope {slope:+.2f}%)")
            qualified.append(pair)

        await asyncio.sleep(0.2)

    log.info(f"EMA200 screen: {len(qualified)}/{len(PROFITABLE_PAIRS)} pairs qualified")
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
    TF_LIMITS = {'5m': 576, '15m': 900, '1h': 400, '30m': 560, '4h': 262, '6h': 248, '2h': 304, '12h': 234}
    log.info(f"Bootstrapping {len(PAIRS)} pairs × {len(TIMEFRAMES)} TFs…")
    async with aiohttp.ClientSession() as session:
        tasks = [(p, tf) for p in PAIRS for tf in TIMEFRAMES]
        for i in range(0, len(tasks), 5):
            batch = tasks[i:i+5]
            coros = [_fetch_raw(session, p, tf, TF_LIMITS.get(tf, 400)) for p, tf in batch]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for (pair, tf), candles in zip(batch, results):
                if isinstance(candles, list) and candles:
                    candle_store[f"{pair}_{tf}"] = candles
            await asyncio.sleep(0.4)
    log.info(f"Bootstrap complete — {len(candle_store)} streams loaded")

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
                       'ema20': 0, 'ema50': 0, 'reason': 'Not checked yet'}
_BTC_TREND_TTL     = 4 * 3600   # re-check every 4 hours
_BTC_MARGIN        = 0.01        # price must be 1% above EMA20 (not just barely above)

async def update_btc_trend():
    """Fetch BTC daily candles and check trend. Cache result for 4h."""
    global _btc_trend_cache
    now = time.time()
    if now - _btc_trend_cache['checked_at'] < _BTC_TREND_TTL:
        return  # still cached

    try:
        async with aiohttp.ClientSession() as session:
            # Daily candles for long-term trend
            url_d = 'https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=60'
            # 4h candles for medium-term trend
            url_4h= 'https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=4h&limit=60'
            async with session.get(url_d,  timeout=aiohttp.ClientTimeout(total=8)) as r1:
                d_data  = await r1.json() if r1.status==200 else []
            async with session.get(url_4h, timeout=aiohttp.ClientTimeout(total=8)) as r2:
                h4_data = await r2.json() if r2.status==200 else []

        if not d_data or not h4_data:
            return

        closes_d  = np.array([float(c[4]) for c in d_data],  dtype=np.float64)
        closes_4h = np.array([float(c[4]) for c in h4_data], dtype=np.float64)

        ema20_d   = talib.EMA(closes_d,  20)[-1]
        ema50_d   = talib.EMA(closes_d,  50)[-1]
        ema20_4h  = talib.EMA(closes_4h, 20)[-1]
        ema50_4h  = talib.EMA(closes_4h, 50)[-1]
        btc_price = float(closes_d[-1])

        # Require price > EMA20 daily by 1% margin (not just barely above)
        above_daily_ema20 = btc_price > ema20_d * (1 + _BTC_MARGIN)
        above_daily_ema50 = btc_price > ema50_d
        above_4h_ema20    = btc_price > ema20_4h * (1 + _BTC_MARGIN)

        # Bullish: must be above ALL three
        bullish = above_daily_ema20 and above_daily_ema50 and above_4h_ema20

        reason = (
            f"BTC ${btc_price:,.0f} | "
            f"Daily EMA20=${ema20_d:,.0f} {'✅' if above_daily_ema20 else '❌'} | "
            f"Daily EMA50=${ema50_d:,.0f} {'✅' if above_daily_ema50 else '❌'} | "
            f"4H EMA20=${ema20_4h:,.0f} {'✅' if above_4h_ema20 else '❌'}"
        )

        prev = _btc_trend_cache['bullish']
        _btc_trend_cache = {
            'bullish':    bullish,
            'checked_at': now,
            'btc_price':  btc_price,
            'ema20':      ema20_d,
            'ema50':      ema50_d,
            'reason':     reason,
        }

        if bullish != prev:
            status = '🟢 BULLISH — signals ENABLED' if bullish else '🔴 BEARISH — signals BLOCKED'
            log.info(f"[BTC TREND] Changed: {status}")
            log.info(f"[BTC TREND] {reason}")
        else:
            log.debug(f"[BTC TREND] {'🟢 BULLISH' if bullish else '🔴 BEARISH'} | {reason}")

    except Exception as e:
        log.warning(f"BTC trend check failed: {e}")


async def run_analysis(pair: str, tf: str):
    """Run RSI confluence strategy on the latest candles for a pair/TF."""
    candles = candle_store.get(f"{pair}_{tf}", [])
    if len(candles) < 220:
        return
    try:
        # ── Auto-switch: LONG in bull market, SHORT in bear market ────────────
        await update_btc_trend()
        is_bullish = _btc_trend_cache['bullish']

        # ── BTC momentum check — don't LONG when BTC actively dropping ────────
        # Even in LONG mode, if BTC dropped >1.5% in the last 4H candle, skip LONGs.
        # This prevents catching falling knives during BTC corrections.
        if is_bullish:
            btc_candles = candle_store.get('BTCUSDT_4h', [])
            if len(btc_candles) >= 2:
                btc_last  = btc_candles[-1]['close']
                btc_prev  = btc_candles[-2]['close']
                btc_chg   = (btc_last - btc_prev) / btc_prev
                if btc_chg < -0.015:   # BTC fell >1.5% in last 4H bar
                    return  # skip this pair's signals — BTC actively dropping

        # mode='long' when BTC trend is bullish → fire LONG signals only
        # mode='short' when BTC trend is bearish → fire SHORT signals only
        mode = 'long' if is_bullish else 'short'

        # Get 5m candles for LONG confirmation (15m TF only)
        candles_5m = candle_store.get(f'{pair}_5m', []) if (tf == '15m' and mode == 'long') else None

        signals = compute_signals(candles, pair, tf, candles_5m=candles_5m, mode=mode)
        for sig in signals:
            if sig['confidence'] < MIN_CONFIDENCE:
                continue

            # Dedup: don't re-emit same direction within 5 candle periods
            dup_key  = f"{pair}_{tf}_{sig['type']}"
            last_ct  = last_signal.get(dup_key, 0)
            tf_secs  = {'1m':60,'5m':300,'15m':900,'30m':1800,
                        '1h':3600,'2h':7200,'4h':14400,'6h':21600,
                        '12h':43200,'1d':86400}.get(tf, 3600)
            if sig['candleTime'] - last_ct < 5 * tf_secs:
                continue

            # ── Mutual exclusion: if opposite direction fired today, skip ──
            # Prevents LONG+SHORT on same pair same day (contradictory signals)
            opposite = 'SHORT' if sig['type'] == 'LONG' else 'LONG'
            opp_key  = f"{pair}_{tf}_{opposite}"
            opp_ct   = last_signal.get(opp_key, 0)
            if sig['candleTime'] - opp_ct < 24 * 3600:  # within 24h
                # Keep only the higher-confidence one
                # Since signals are processed in order, the first one wins
                # If opposite already fired, skip this one
                continue

            # Cooldown: skip pair for 4h after a recent LOSS on same pair+TF
            # Prevents re-entering a downtrending coin repeatedly
            cooldown_key  = f"cooldown_{pair}_{tf}"
            cooldown_until = last_signal.get(cooldown_key, 0)
            if time.time() < cooldown_until:
                log.debug(f"[SKIP] {pair} {tf} in cooldown for {round((cooldown_until - time.time())/60)}min")
                continue

            last_signal[dup_key] = sig['candleTime']
            save_signal(sig)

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
    except Exception as e:
        log.error(f"Analysis error {pair} {tf}: {e}")

# ── Binance WebSocket ─────────────────────────────────────────────────────────

async def binance_websocket():
    import websockets

    while True:
        if not PAIRS:
            await asyncio.sleep(5)
            continue

        streams = '/'.join(
            f"{p.lower()}@kline_{TF_TO_BINANCE[tf]}"
            for p in PAIRS for tf in TIMEFRAMES
        )
        url = f"wss://stream.binance.com:9443/stream?streams={streams}"

        try:
            log.info(f"WebSocket connecting: {len(PAIRS)} pairs × {len(TIMEFRAMES)} TFs")
            async with websockets.connect(url, ping_interval=30, ping_timeout=10) as ws:
                log.info("WebSocket connected ✓")
                async for message in ws:
                    try:
                        msg = json.loads(message)
                        k        = msg['data']['k']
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

                        # Only analyse on closed candles (k['x'] = is_closed)
                        if k['x'] or is_new:
                            asyncio.create_task(run_analysis(pair, tf))
                            # Real-time EMA200 guard: remove/add pairs instantly
                            if k['x']:   # only on fully closed candles
                                realtime_ema200_check(pair, tf)

                    except Exception as e:
                        log.debug(f"WS message error: {e}")

        except Exception as e:
            log.error(f"WebSocket error: {e} — reconnecting in 10s")
            await asyncio.sleep(10)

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
            # Expire old signals (30 days)
            if now_ms - row['timestamp'] > 30 * 24 * 3600 * 1000:
                update_signal_outcome(row['id'], 'EXPIRED', 0.0, 0.0)
                continue

            key     = f"{row['pair']}_{row['timeframe']}"
            candles = candle_store.get(key, [])
            if not candles:
                continue

            entry      = row['entry']
            tp         = row['take_profit']
            sl_orig    = row['stop_loss']
            sl_dist    = abs(entry - sl_orig)
            entry_time = row['candle_time']
            is_long    = row['type'] == 'LONG'

            if sl_dist == 0:
                continue

            # Trailing parameters — use stored values if present, else defaults
            trail_activate = row.get('trail_activate') or (entry + TRAIL_ACTIVATE_R * sl_dist)
            trail_gap      = row.get('trail_distance') or (TRAIL_DISTANCE_R * sl_dist)

            trailing_active = False
            trailing_sl     = sl_orig
            peak            = entry
            resolved        = False

            for c in candles:
                if c['time'] < entry_time:
                    continue

                # Update peak and trailing SL
                if is_long and c['high'] > peak:
                    peak = c['high']
                elif not is_long and c['low'] < peak:
                    peak = c['low']

                # Activate trailing stop
                if not trailing_active:
                    if (is_long  and peak >= trail_activate) or \
                       (not is_long and peak <= trail_activate):
                        trailing_active = True

                # Move trailing SL (only in the protective direction)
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

                tp_hit = (c['high'] >= tp) if is_long else (c['low']  <= tp)
                sl_hit = (c['low']  <= effective_sl) if is_long else (c['high'] >= effective_sl)

                if tp_hit:
                    rr = round(abs(tp - entry) / sl_dist, 2)
                    update_signal_outcome(row['id'], 'WIN', tp, rr)
                    log.info(f"[OUTCOME] WIN  {row['pair']} {row['type']} R:{rr} (TP hit)")
                    resolved = True; break

                if sl_hit:
                    rr = round((effective_sl - entry) / sl_dist, 2) if is_long \
                         else round((entry - effective_sl) / sl_dist, 2)
                    if rr > 0:
                        status = 'WIN'
                        log.info(f"[OUTCOME] WIN  {row['pair']} {row['type']} R:{rr} (trail locked)")
                    else:
                        status = 'LOSS'
                        rr = abs(rr) * -1
                        log.info(f"[OUTCOME] LOSS {row['pair']} {row['type']} R:{rr}")
                        # Set 4-hour cooldown so we don't re-enter same downtrending pair
                        cooldown_key = f"cooldown_{row['pair']}_{row['timeframe']}"
                        last_signal[cooldown_key] = time.time() + 4 * 3600
                        log.info(f"[COOLDOWN] {row['pair']} {row['timeframe']} locked for 4h after LOSS")
                    update_signal_outcome(row['id'], status, effective_sl, rr)
                    resolved = True; break

            # If trailing was active at end of candle history, lock in trailing SL as win
            if not resolved and trailing_active:
                if (is_long and trailing_sl > entry) or (not is_long and trailing_sl < entry):
                    rr = round(abs(trailing_sl - entry) / sl_dist, 2)
                    update_signal_outcome(row['id'], 'WIN', trailing_sl, rr)
                    log.info(f"[OUTCOME] WIN  {row['pair']} {row['type']} R:{rr} (trail locked at expiry)")

# ── Periodic EMA200 Re-Screen ─────────────────────────────────────────────────

# ── Periodic EMA200 Re-Screen ─────────────────────────────────────────────────

async def periodic_pair_screening():
    """
    15-MINUTE FULL MARKET SCANNER
    ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    Every 15 minutes scans ALL Binance USDT pairs, EMA200-screens them,
    prioritises the 140 backtest-proven pairs, adds new qualifying coins,
    removes coins that fell below EMA200. Runs entirely in background.
    """
    SCAN_INTERVAL = 15 * 60  # 15 minutes

    STABLE = {'USDT','USDC','BUSD','TUSD','FDUSD','DAI','USDP',
              'EUR','GBP','SUSD','PYUSD','XAUT','PAXG'}
    EXCL   = {
        'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT',
        'DAIUSDT','FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT',
        'PAXGUSDT','XAUTUSDT','UUSDT','AUDUSDT','BRLLUSDT',
        'USDCUSDT','PYUSDUSDT','XUSDUSDT','EURIUSDT',
    }

    while True:
        await asyncio.sleep(SCAN_INTERVAL)
        log.info(f"[Scanner] 🔍 15-min full market scan...")
        t0 = time.time()

        try:
            async with aiohttp.ClientSession() as session:

                # Step 1: get full universe
                try:
                    async with session.get(
                        f'{BINANCE_REST}/ticker/24hr',
                        timeout=aiohttp.ClientTimeout(total=15)
                    ) as r:
                        tickers = await r.json()
                    universe = [
                        d['symbol'] for d in tickers
                        if d['symbol'].endswith('USDT')
                        and d['symbol'].replace('USDT','') not in STABLE
                        and d['symbol'] not in EXCL
                        and float(d.get('quoteVolume', 0)) > 50_000
                    ]
                except Exception as e:
                    log.warning(f"[Scanner] Ticker failed: {e} — using profitable list")
                    universe = PROFITABLE_PAIRS[:]

                # Step 2: EMA200 screen in batches of 10
                new_qualified: List[str] = []
                for bi in range(0, len(universe), 10):
                    batch = universe[bi:bi+10]
                    coros = [_fetch_raw(session, p, '1h', 250) for p in batch]
                    results = await asyncio.gather(*coros, return_exceptions=True)
                    for pair, candles in zip(batch, results):
                        if isinstance(candles, list) and len(candles) >= 205:
                            closes = np.array([c['close'] for c in candles], dtype=np.float64)
                            e200   = talib.EMA(closes, timeperiod=200)
                            if not np.isnan(e200[-1]) and e200[-1] > 0:
                                pct   = (closes[-1] - e200[-1]) / e200[-1] * 100
                                e20   = e200[-21] if len(e200) > 21 else e200[0]
                                slope = (e200[-1] - e20) / e20 * 100 if not np.isnan(e20) and e20 > 0 else 0
                                if closes[-1] >= e200[-1] * 0.98 and slope >= -0.5:
                                    new_qualified.append(pair)
                    await asyncio.sleep(0.05)

                # Step 3: prioritise proven profitable pairs
                proven_ok  = [p for p in PROFITABLE_PAIRS if p in new_qualified]
                new_discov = [p for p in new_qualified if p not in PROFITABLE_PAIRS]
                combined   = proven_ok + new_discov[:60]  # cap at ~200 total

                # Step 4: compute diff and update PAIRS
                global PAIRS
                old_set = set(PAIRS)
                new_set = set(combined)
                removed = old_set - new_set
                added   = new_set - old_set
                PAIRS   = combined

                elapsed = round(time.time() - t0, 1)
                log.info(
                    f"[Scanner] ✅ {elapsed}s | Universe:{len(universe)} "
                    f"Qualified:{len(new_qualified)} Active:{len(PAIRS)} "
                    f"+{len(added)}added -{len(removed)}removed"
                )
                if added:   log.info(f"[Scanner] ➕ {sorted(added)}")
                if removed: log.info(f"[Scanner] ➖ {sorted(removed)}")

                # Step 5: bootstrap new pairs
                if added:
                    for pair in sorted(added):
                        for tf in TIMEFRAMES:
                            lim = {'15m':900,'30m':560,'4h':262,'6h':248}.get(tf, 400)
                            candles = await _fetch_raw(session, pair, tf, lim)
                            if candles:
                                candle_store[f"{pair}_{tf}"] = candles

        except Exception as e:
            log.error(f"[Scanner] Error: {e}")


def realtime_ema200_check(pair: str, tf: str):
    """
    Called after every new candle lands for an active pair.
    If price crosses below EMA200 (more than 2% under), remove it immediately.
    If a CANDIDATE pair crosses above EMA200, add it immediately.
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

    # ── Remove: price dropped more than 2.5% below EMA200 ──────────────────
    if pair in PAIRS and last_close < last_e200 * 0.975:
        PAIRS = [p for p in PAIRS if p != pair]
        log.warning(
            f"[Screener] ⚠️  REAL-TIME REMOVE: {pair} crossed below EMA200 "
            f"({pct:+.1f}%) — stopped monitoring immediately"
        )
        return

    # ── Add: candidate pair crossed above EMA200 ────────────────────────────
    if pair not in PAIRS and pair in PROFITABLE_PAIRS and last_close > last_e200 * 1.005:
        # Also check slope — EMA200 should not be declining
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

@app.on_event("startup")
async def startup():
    """Start the server immediately — run heavy bootstrap in background task."""
    init_db()
    log.info("Database initialized")
    log.info(f"Engine v3 listening on http://localhost:8732 — bootstrap starting in background…")
    # Kick off bootstrap as a background task so HTTP server is ready instantly
    asyncio.create_task(_background_startup())

async def _background_startup():
    """EMA200 screen + bootstrap + websocket — all in background after server is live."""
    global PAIRS

    try:
        async with aiohttp.ClientSession() as session:
            PAIRS = await asyncio.wait_for(screen_pairs_by_ema200(session), timeout=60)
    except (asyncio.TimeoutError, Exception) as e:
        log.warning(f"EMA200 screen failed/timed out ({e}) — using profitable list as fallback")
        PAIRS = PROFITABLE_PAIRS[:]

    if not PAIRS:
        log.warning("No pairs passed EMA200 — using profitable list as fallback")
        PAIRS = PROFITABLE_PAIRS[:]

    try:
        await asyncio.wait_for(bootstrap_data(), timeout=120)
    except asyncio.TimeoutError:
        log.warning("Bootstrap timed out — marking done with partial data")

    bootstrap_state["done"]    = True
    bootstrap_state["streams"] = len(candle_store)

    asyncio.create_task(binance_websocket())
    asyncio.create_task(check_outcomes())
    asyncio.create_task(periodic_pair_screening())

    log.info(f"Engine v3 started on http://localhost:8732 | "
             f"Pairs:{len(PAIRS)} | TFs:{TIMEFRAMES} | "
             f"MinConf:{MIN_CONFIDENCE}% | 15-min scanner active")

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=8732,
        log_level="debug" if DEBUG else "info",
        reload=False,
    )
