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
                get_pending_signals, update_signal_outcome, get_performance_stats,
                cleanup_duplicates)
from strategy_rsi_confluence import compute_signals, TRAIL_ACTIVATE_R, TRAIL_DISTANCE_R
from strategy_ema_pullback import compute_ema_pullback_signals
from strategy_ema_pullback_bear import compute_ema_pullback_bear_signals
from strategy_candle_reversal import compute_candle_reversal
from trader import (execute_trade, test_connection, get_balance,
                    get_open_positions, cancel_all_orders)
from ml_scorer import is_signal_approved, init_scorer, get_ml_stats
from pattern_engine import detect_patterns, PatternSignal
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
# Drop 1h (58.8%) and 1d (33%)
TIMEFRAMES = ['15m', '30m', '1h', '4h', '6h']  # 15m scalping + 1h EMA PB (56.5% WR) + 4h/6h highest WR

# Minimum confidence — live data proves two distinct dead zones:
# 65-70%:  0% WR (0W/2L)   — too low confidence
# 80-85%: 26% WR (6W/17L)  — marginally better but still losing
# 85-90%: 13% WR (4W/27L)  — DEAD ZONE — worse than random
# Good zones: 70-80% (63.6% WR) and 90%+ (22% WR — small sample but better)
MIN_CONFIDENCE    = 70   # raised from 65 — sub-70 has 0% WR

# Block two dead zones proven by live signal data:
# Zone 1: 80-90 for RSI on 1h (too noisy on small TF)
# Zone 2: 85-90 across all strategies (12.9% WR — worse than coin flip)
BLOCK_CONF_LO     = 85   # updated from 75 — 75-84 now ALLOWED (63.6% WR)
BLOCK_CONF_HI     = 90   # block 85-89% dead zone (12.9% WR live data)

# Per-TF ML thresholds — RAISED based on live signal performance:
# ML 0.40-0.55 = 18.2% WR (dead zone) → raise minimum to 0.56
# ML 0.55-0.60 = 37.5% WR             → acceptable
# ML 0.60-0.70 = 50.0% WR             → good
# ML 0.70+     = 40.0% WR             → good (small sample)
ML_THRESH = {'15m': 0.58, '30m': 0.57, '1h': 0.57, '4h': 0.56, '6h': 0.56}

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
        "btc_trend_reason": _btc_trend_cache.get('reason', 'Checking BTC trend…'),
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
    result = []
    # Must match TIMEFRAMES exactly — heatmap reads from candle_store which only has these TFs
    tf_priority = ['15m', '30m', '4h', '6h']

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
        "market_trend":  "bullish" if _btc_trend_cache.get('bullish', True) else "bearish",
        "active_mode":   "LONG"    if _btc_trend_cache.get('bullish', True) else "SHORT",
        "btc_trend_reason": _btc_trend_cache.get('reason', 'Checking BTC trend…'),
        "timestamp":   int(__import__('time').time() * 1000),
    }

# ── Trading endpoints (Binance Futures via python-binance) ─────────────────────

@app.post("/trade")
def trade(req: TradeRequest):
    """Execute a full trade: entry + SL + TP + trailing stop."""
    return execute_trade(req.signal, req.config)


@app.post("/auto-trade")
def auto_trade(req: AutoTradeRequest):
    """
    Auto-trade endpoint — called from the Trader Dashboard.
    1. Executes MARKET entry via trader.py
    2. Immediately registers position with guard (no 15s wait)
    3. Guard software-monitors SL/TP/trail every 3s
    4. Paper mode: simulate only, return mock result

    This bypasses Binance -4120 (algo order permission) by using
    MARKET entry + software SL/TP via guard polling.
    """
    import threading

    sig = req.signal
    cfg = req.config

    if not cfg.get("apiKey") or not cfg.get("apiSecret"):
        return {"success": False, "error": "API keys not configured"}

    if req.paper_mode:
        # Paper mode — return mock result
        import time as _time
        return {
            "success":     True,
            "paper_mode":  True,
            "orderId":     f"PAPER_{int(_time.time())}",
            "filledPrice": float(sig.get("entry", 0)),
            "qty":         0.01,
            "notional":    float(cfg.get("capitalPerTrade", 10)) * float(cfg.get("leverage", 5)),
            "marginUsed":  float(cfg.get("capitalPerTrade", 10)),
            "sl":          float(sig.get("stopLoss", 0)),
            "tp":          float(sig.get("takeProfit", 0)),
            "trailActivate": float(sig.get("trailActivate", 0)),
            "monitor":     "paper",
            "message":     "Paper trade — no real order placed",
        }

    # Real trade
    result = execute_trade(sig, cfg)
    if not result.get("success"):
        return result

    # Immediately register the filled position with guard
    # so it starts monitoring without waiting for the 15s scan
    try:
        from guard import register_position_direct
        pos = {
            "symbol":    sig["pair"],
            "side":      sig["type"],
            "qty":       result.get("qty", 0),
            "entry":     result.get("filledPrice", float(sig["entry"])),
            "mark":      result.get("filledPrice", float(sig["entry"])),
            "pnl":       0.0,
            "leverage":  int(cfg.get("leverage", 5)),
            "margin_type": cfg.get("marginType", "ISOLATED"),
            "opened_at": __import__("time").time(),
        }
        levels = {
            "sl":        result.get("sl",  float(sig.get("stopLoss",  0))),
            "tp":        result.get("tp",  float(sig.get("takeProfit", 0))),
            "trail_act": result.get("trailActivate", float(sig.get("trailActivate", 0))),
            "trail_gap": result.get("trailDistance", float(sig.get("trailDistance", 0))),
            "source":    f"auto-trade signal {sig.get('id','?')}",
        }
        threading.Thread(
            target=register_position_direct,
            args=(pos, levels),
            daemon=True
        ).start()
        result["guard"] = "registered"
    except Exception as e:
        log.warning(f"Guard registration failed: {e} — guard will pick up on next scan")
        result["guard"] = "pending-scan"

    result["message"] = "Trade placed. Guard monitoring SL/TP/trail in software."
    return result


@app.get("/guard-status")
def guard_status():
    """Return all positions currently monitored by guard."""
    try:
        from guard import get_guard_status
        return get_guard_status()
    except Exception as e:
        return {"error": str(e), "guards": [], "running": False}


@app.post("/close-position")
def close_pos(body: dict):
    """
    Manually close a position immediately.
    Body: { "symbol": "BTCUSDT", "apiKey": "...", "apiSecret": "..." }
    """
    from trader import _signed_post, _signed_get
    symbol     = body.get("symbol", "")
    api_key    = body.get("apiKey", "")
    api_secret = body.get("apiSecret", "")
    if not symbol or not api_key or not api_secret:
        return {"success": False, "error": "symbol, apiKey, apiSecret required"}
    try:
        # Get current position qty
        pos_data = _signed_get(api_key, api_secret, "/fapi/v2/positionRisk",
                               {"symbol": symbol})
        pos = next((p for p in (pos_data if isinstance(pos_data, list) else [])
                    if float(p.get("positionAmt", 0)) != 0), None)
        if not pos:
            return {"success": False, "error": "No open position found"}
        qty       = abs(float(pos["positionAmt"]))
        is_long   = float(pos["positionAmt"]) > 0
        close_side = "SELL" if is_long else "BUY"
        r = _signed_post(api_key, api_secret, "/fapi/v1/order", {
            "symbol":     symbol,
            "side":       close_side,
            "type":       "MARKET",
            "quantity":   str(qty),
            "reduceOnly": "true",
            "timestamp":  int(__import__("time").time() * 1000),
            "recvWindow": 5000,
        })
        if "orderId" in r:
            # Stop guard for this symbol
            try:
                from guard import stop_guard_for
                stop_guard_for(symbol)
            except Exception: pass
            return {"success": True, "orderId": str(r["orderId"]),
                    "message": f"Closed {symbol} {close_side} {qty}"}
        return {"success": False, "error": f"{r.get('code')}: {r.get('msg')}"}
    except Exception as e:
        return {"success": False, "error": str(e)}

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
    1. Fetch live Binance Futures universe (all active USDT perps).
    2. EMA200-screen them: keep only pairs whose price is above EMA200
       and whose EMA200 slope is not declining > 0.5% over 20 bars.
    """
    global _futures_universe

    # Step 1 — get live futures universe
    _futures_universe = await fetch_futures_universe(session)
    if not _futures_universe:
        log.warning("Futures universe empty — falling back to PROFITABLE_PAIRS")
        _futures_universe = PROFITABLE_PAIRS[:]

    log.info(f"EMA200 screening {len(_futures_universe)} futures pairs…")
    qualified: List[str] = []

    for i in range(0, len(_futures_universe), 5):
        batch = _futures_universe[i:i+5]
        coros = [_fetch_raw(session, p, '1h', 250) for p in batch]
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

    log.info(f"EMA200 screen: {len(qualified)}/{len(_futures_universe or PROFITABLE_PAIRS)} pairs qualified")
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
_BTC_TREND_TTL     = 2 * 3600   # re-check every 2 hours (was 4h — too slow to react)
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
            status = '🟢 BULLISH — LONG signals ENABLED' if bullish else '🔴 BEARISH — LONG signals PAUSED'
            log.info(f"[BTC TREND] Changed: {status}")
            log.info(f"[BTC TREND] {reason}")
        else:
            log.debug(f"[BTC TREND] Regime={regime} {'🟢' if bullish else '🔴'} | {reason}")

    except Exception as e:
        log.warning(f"BTC trend check failed: {e}")


def _alert_signal(sig: dict, pair: str, tf: str):
    """Voice + desktop notification for any signal type. Uses espeak-ng + notify-send."""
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
        uid  = _os.getuid()
        env  = _os.environ.copy()
        env.setdefault('PULSE_SERVER',  f'unix:/run/user/{uid}/pulse/native')
        env.setdefault('XDG_RUNTIME_DIR', f'/run/user/{uid}')
        env.setdefault('DISPLAY', ':1')
        env.setdefault('DBUS_SESSION_BUS_ADDRESS',
                       f'unix:path=/run/user/{uid}/bus')

        # Layer 1: voice — try spd-say first (reliable), fallback to espeak→pw-play
        try:
            # spd-say uses speech-dispatcher which handles audio routing automatically
            _sp.Popen(['spd-say', '-r', '-10', '-p', '10', msg],
                      stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, env=env)
        except FileNotFoundError:
            try:
                # Fallback: espeak --stdout | pw-play (PipeWire direct)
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

        # Layer 2: desktop notification
        icon    = '🚨' if is_urgent else ('📈' if sig['type']=='LONG' else '📉')
        title   = f'{icon} {sig["type"]} — {pair_clean} {tf} ({tier})'
        body    = f'{conf}% conf | RR 1:{rr} | {strat_name}\nEntry ${sig["entry"]} → TP ${sig["takeProfit"]}'
        urgency = 'critical' if is_urgent else 'normal'
        _sp.Popen(['notify-send', title, body, f'--urgency={urgency}', '--expire-time=20000'],
                  stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, env=env)

        # Layer 3: terminal bell
        _sp.Popen(['bash', '-c', 'printf "\\a"'],
                  stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    except Exception:
        pass


async def run_analysis(pair: str, tf: str):
    """Run RSI confluence strategy on the latest candles for a pair/TF."""
    candles = candle_store.get(f"{pair}_{tf}", [])
    if len(candles) < 220:
        return

    # ── Replay-burst guard ────────────────────────────────────────────────────
    # When WebSocket reconnects it replays recently closed candles at once.
    # Allow up to 4 candle periods old — signals 2-4 candles back are still valid.
    tf_secs_check = {'15m':900,'30m':1800,'1h':3600,'4h':14400,'6h':21600}.get(tf,3600)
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

            # ── ML scorer — per-TF thresholds based on historical WR ──────────
            # 4h/6h: 62% WR → lower bar (0.44); 15m/30m: 43% WR → higher bar (blocked above)
            ml_thresh = ML_THRESH.get(tf, 0.48)
            _, ml_score, _ = is_signal_approved(sig)
            sig['ml_score'] = round(ml_score, 3)
            sig['indicators']['ml_score'] = round(ml_score, 3)

            if ml_score < ml_thresh:
                log.info(
                    f"[ML BLOCK] {sig['type']} {pair} {tf} | "
                    f"score={ml_score:.3f} < {ml_thresh} — signal blocked"
                )
                continue   # ML says low probability — skip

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

            save_signal(sig)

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

                # Save to DB
                save_signal(pd)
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
        # Live data: 4h=66.7% WR ✅  6h=50% ✅  1h=16.7% ⚠️  15m/30m BLOCKED
        regime = _btc_trend_cache.get('regime', 'UNKNOWN')
        adx_4h = _btc_trend_cache.get('adx', 0.0)

        # Only fire EMA PB LONGs when market is confirmed TRENDING_BULL
        # RANGING_BULL = ADX too low = pullbacks don't bounce, they keep drifting
        ema_pb_allowed = is_bullish and regime == 'TRENDING_BULL' and tf in ('1h', '4h', '6h')

        if not ema_pb_allowed and is_bullish and tf in ('1h', '4h', '6h'):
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

                    # Replay-burst guard: 4 candle periods
                    tf_secs_pb = {'1h':3600,'4h':14400,'6h':21600}.get(tf, 3600)
                    if time.time() - pb['candleTime'] > 4 * tf_secs_pb:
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
                    _, ml_score, _ = is_signal_approved(pb)
                    pb['ml_score'] = round(ml_score, 3)
                    pb['indicators']['ml_score'] = round(ml_score, 3)
                    pb_ml_thresh = 0.56   # raised from 0.52 — live data: ML 0.50-0.55 = 11.1% WR
                    if ml_score < pb_ml_thresh:
                        log.info(f"[ML BLOCK] EMA PB {pair} {tf} score={ml_score:.3f} < {pb_ml_thresh}")
                        continue

                    save_signal(pb)
                    _notify_bot(pb)
                    _alert_signal(pb, pair, tf)   # ← voice + desktop alert
                    log.info(
                        f"[EMA PB] LONG {pair} {tf} | "
                        f"Setup:{pb.get('setup_type')} | Conf:{pb['confidence']}% {pb['tier']} | "
                        f"Entry:${pb['entry']:,.4f} | R:R 1:{pb['riskReward']}"
                    )
            except Exception as pe2:
                log.debug(f"EMA pullback error {pair} {tf}: {pe2}")

        # ── Candle Reversal — bullish patterns in oversold zone ───────────────
        # RSI 28-38 + PKT 19-23 + Bear/Mixed EMA + Hammer/Engulfing etc.
        # Backtest: 63.6% WR | +101R | 5 signals/day in PKT window
        # Only fires on 1h/4h/6h (same as EMA Pullback — small TFs too noisy)
        if tf in ('1h', '4h', '6h'):
            try:
                cr_sigs = compute_candle_reversal(candles, pair, tf, btc_mode=mode)
                for cr in cr_sigs:
                    # Dedup: 6-hour window per pair+TF
                    six_h   = cr['candleTime'] // (6 * 3600)
                    cr_key  = f"cr_{pair}_{tf}_{six_h}"
                    if cr_key in last_signal:
                        continue
                    last_signal[cr_key] = cr['candleTime']

                    # Stale guard — 4 candle periods (same as RSI guard)
                    tf_secs_cr = {'1h':3600,'4h':14400,'6h':21600}.get(tf, 3600)
                    if time.time() - cr['candleTime'] > 4 * tf_secs_cr:
                        continue

                    # Mutual exclusion — same TF only, 12h window
                    opp_key = f"{pair}_{tf}_SHORT"
                    if cr['candleTime'] - last_signal.get(opp_key, 0) < 12 * 3600:
                        continue

                    # ML score
                    _, ml_score, _ = is_signal_approved(cr)
                    cr['ml_score'] = round(ml_score, 3)
                    cr['indicators']['ml_score'] = round(ml_score, 3)
                    if ml_score < 0.44:
                        log.debug(f"[ML BLOCK] Candle Rev {pair} {tf} score={ml_score:.3f}")
                        continue

                    save_signal(cr)
                    _notify_bot(cr)
                    _alert_signal(cr, pair, tf)
                    log.info(
                        f"[CANDLE REV] LONG {pair} {tf} | "
                        f"Conf:{cr['confidence']}% {cr['tier']} | "
                        f"Entry:${cr['entry']:,.4f} | R:R 1:{cr['riskReward']} | "
                        f"Patterns:{cr['indicators'].get('patterns',[][:2])}"
                    )
            except Exception as ce:
                log.debug(f"Candle reversal error {pair} {tf}: {ce}")

        # ── EMA Bear Pullback — SHORT signals in trending bear markets (6h only) ──
        # Backtest: 77.1% WR on EMA21 touch + full bear stack + MACD neg (6h)
        # Only fires when BTC is bearish AND EMA20 is declining (trending, not ranging)
        if not is_bullish and tf in ('4h', '6h'):
            try:
                bear_sigs = compute_ema_pullback_bear_signals(candles, pair, tf, btc_bearish=True)
                for bs in bear_sigs:
                    if bs.get('confidence', 0) < MIN_CONFIDENCE: continue
                    # Dedup: 6h window
                    six_h   = bs['candleTime'] // (6 * 3600)
                    bear_key = f"bear_{pair}_{tf}_{six_h}"
                    if bear_key in last_signal: continue
                    last_signal[bear_key] = bs['candleTime']
                    # Stale guard
                    tf_s_b = {'4h': 14400, '6h': 21600}[tf]
                    if time.time() - bs['candleTime'] > 4 * tf_s_b: continue
                    # ML score
                    ml_thresh_b = ML_THRESH.get(tf, 0.56)   # Bear PB: same raised threshold
                    _, ml_score_b, _ = is_signal_approved(bs)
                    bs['ml_score'] = round(ml_score_b, 3)
                    bs['indicators']['ml_score'] = round(ml_score_b, 3)
                    if ml_score_b < ml_thresh_b:
                        log.info(f"[ML BLOCK] BEAR PB {pair} {tf} score={ml_score_b:.3f}")
                        continue
                    bs['indicators']['strategy'] = f'EMA_BEAR_{bs.get("setup_type","BOUNCE")}'
                    bs['indicators']['strategy_reason'] = (
                        f"EMA Bear Pullback — price bounced to EMA21/50 in downtrend ({tf}). "
                        f"Setup: {bs.get('setup_type')}. BTC bearish ✅"
                    )
                    save_signal(bs)
                    _notify_bot(bs)
                    _alert_signal(bs, pair, tf)
                    log.info(
                        f"[BEAR PB] SHORT {pair} {tf} | "
                        f"Setup:{bs.get('setup_type')} | Conf:{bs['confidence']}% {bs['tier']} | "
                        f"Entry:${bs['entry']:,.4f} | R:R 1:{bs['riskReward']}"
                    )
            except Exception as bpe:
                log.debug(f"Bear pullback error {pair} {tf}: {bpe}")

    except Exception as e:
        log.error(f"Analysis error {pair} {tf}: {e}")

# ── Binance WebSocket ─────────────────────────────────────────────────────────

async def binance_websocket():
    """
    Binance WebSocket — splits into multiple connections of MAX_STREAMS each.
    Binance rejects URLs with >200 streams (HTTP 414 Too Long).
    We spawn one connection per chunk and run them all concurrently.
    """
    import websockets

    MAX_STREAMS = 180   # stay well under Binance's 200-stream limit per connection

    async def _connect_chunk(stream_list: list, chunk_idx: int):
        """Maintain a single WebSocket connection for a slice of streams."""
        while True:
            url = "wss://stream.binance.com:9443/stream?streams=" + "/".join(stream_list)
            try:
                log.info(f"WebSocket chunk-{chunk_idx} connecting: {len(stream_list)} streams")
                async with websockets.connect(
                    url,
                    ping_interval=30,
                    ping_timeout=10,
                    max_size=10 * 1024 * 1024,   # 10 MB — large candle bursts
                ) as ws:
                    log.info(f"WebSocket chunk-{chunk_idx} connected ✓")
                    async for message in ws:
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

                        except Exception as e:
                            log.debug(f"WS chunk-{chunk_idx} message error: {e}")

            except Exception as e:
                log.error(f"WebSocket chunk-{chunk_idx} error: {e} — reconnecting in 10s")
                await asyncio.sleep(10)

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
                        # Set cooldown = 2× candle period so we don't re-enter same
                        # downtrending pair immediately after a loss
                        # 4h TF → 8h cooldown | 6h TF → 12h cooldown
                        tf_secs_cd = {'1h':3600,'4h':14400,'6h':21600}.get(row['timeframe'], 14400)
                        cooldown_key = f"cooldown_{row['pair']}_{row['timeframe']}"
                        last_signal[cooldown_key] = time.time() + 2 * tf_secs_cd
                        log.info(f"[COOLDOWN] {row['pair']} {row['timeframe']} locked for {2*tf_secs_cd//3600}h after LOSS")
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

                # Step 2: EMA200 screen in batches of 10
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
                                if closes[-1] >= e200[-1] * 0.98 and slope >= -0.5:
                                    new_qualified.append(pair)
                    await asyncio.sleep(0.05)

                # Step 3: update PAIRS
                global PAIRS
                old_set = set(PAIRS)
                new_set = set(new_qualified)
                removed = old_set - new_set
                added   = new_set - old_set
                PAIRS   = new_qualified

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
    if pair not in PAIRS and pair in _futures_universe and last_close > last_e200 * 1.005:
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
    init_scorer()   # ML scorer: load saved model or start collecting data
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
        log.warning(f"EMA200 screen failed/timed out ({e}) — using futures universe as fallback")
        PAIRS = _futures_universe[:] or PROFITABLE_PAIRS[:]

    if not PAIRS:
        log.warning("No pairs passed EMA200 — using fallback list")
        PAIRS = _futures_universe[:] or PROFITABLE_PAIRS[:]

    try:
        await asyncio.wait_for(bootstrap_data(), timeout=300)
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
